"""The four Research agents share a private, run-scoped evidence workspace."""

import asyncio
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from time import perf_counter
from typing import Protocol

import httpx
from pydantic import JsonValue, ValidationError

from backend.adapters.llm import BaseLLMAdapter, LLMAdapterError, MockLLMAdapter
from backend.adapters.search import (BaseSearchAdapter, SearchAdapterError, SearchRequest, SearchSettings,
                                     create_search_adapter, fixture_language, web_url)
from backend.adapters.web_page import MockPageReader, Page, PageReadError, PublicPageReader
from backend.agents.base import BaseAgent
from backend.core.message_bus import EventStream
from backend.schemas.agent import AgentContext, AgentDefinition, AgentResult, ExecutionMetrics
from backend.schemas.enums import AgentExecutionStatus, ErrorCode
from backend.schemas.errors import ErrorResponse
from backend.schemas.events import ToolCalledPayload, ToolCompletedPayload, ToolFailedPayload

from .evidence import (ClaimOrder, Supported, apply_review, fixture_proposals, propose, review_support,
                       structured, verify_provenance)
from .schemas import (Contradiction, ResearchCitation, ResearchMetrics, ResearchResult, ResearchSource,
                      SourcePassage, VerifiedClaim, render_summary)

SearchFactory = Callable[[SearchSettings], BaseSearchAdapter]


class PageReader(Protocol):
    async def read(self, url: str) -> Page: ...


@dataclass
class ResearchWork:
    sources: list[ResearchSource] = field(default_factory=list)
    passages: list[SourcePassage] = field(default_factory=list)
    supported: dict[str, Supported] = field(default_factory=dict)
    conflicts: list[tuple[str, str]] = field(default_factory=list)
    config: SearchSettings = field(default_factory=SearchSettings)
    language: str = "en"
    verification: str = "unavailable"
    proposed: int = 0
    citations_rejected: int = 0


def search_query(question: str) -> str:
    query = " ".join(question.split())
    if not any(character.isalnum() for character in query) or "\x00" in query:
        raise ValueError("Research requires a question containing letters or numbers.")
    try:
        return SearchRequest(query=query).query
    except ValidationError:
        raise ValueError("Research questions are limited to 400 characters after whitespace normalization.") from None


def _publisher_documentation(url: str) -> bool:
    parsed = httpx.URL(url)
    sections = parsed.path.strip("/").split("/")
    if parsed.host == "kafka.apache.org":
        if re.fullmatch(r"\d+(?:\.\d+)*", sections[0]) and len(sections) > 1:
            sections = sections[1:]
        return sections[0] in {"documentation", "documentation.html", "docs", "design", "configuration", "operations"}
    return parsed.host in {"rabbitmq.com", "www.rabbitmq.com"} and sections[0] == "docs"


def _reliability(provider: str, url: str) -> str:
    if provider == "mock":
        return "synthetic"
    return "publisher_documentation" if _publisher_documentation(url) else "unassessed"


class _ResearchAgent(BaseAgent):
    def __init__(self, definition: AgentDefinition, work: ResearchWork, stream: EventStream):
        self._definition = definition
        self.work = work
        self.stream = stream

    @property
    def definition(self) -> AgentDefinition:
        return self._definition

    async def execute(self, context: AgentContext) -> AgentResult:
        ids = dict(agent_id=self.agent_id, step_id=context.step_id)
        metrics = ExecutionMetrics()
        start = perf_counter()
        tools = self.definition.required_tools
        tool = dict(tool_name=tools[0], **ids) if tools else None
        if tool:
            self.stream.publish(ToolCalledPayload(**tool))
        try:
            output = await self.process(context, metrics)
        except (SearchAdapterError, LLMAdapterError) as exc:
            code = exc.code if isinstance(exc, SearchAdapterError) else exc.error_code
            message = str(exc) if isinstance(exc, SearchAdapterError) else "Research model response unavailable or invalid."
            error = ErrorResponse(**ids, run_id=context.run_id, error_code=code, message=message)
            metrics.duration_ms = (perf_counter() - start) * 1000
            if tool:
                self.stream.publish(ToolFailedPayload(**tool, error=error, metrics=metrics))
            return AgentResult(**ids, status=AgentExecutionStatus.FAILED, error=error, metrics=metrics)
        metrics.duration_ms = (perf_counter() - start) * 1000
        if tool:
            self.stream.publish(ToolCompletedPayload(**tool, result=output, metrics=metrics))
        return AgentResult(**ids, status=AgentExecutionStatus.SUCCESS, output=output, metrics=metrics)

    async def process(self, context: AgentContext, metrics: ExecutionMetrics) -> dict[str, JsonValue]:
        raise NotImplementedError


class SearchAgent(_ResearchAgent):
    def __init__(self, definition, work, stream, factory: SearchFactory = create_search_adapter):
        super().__init__(definition, work, stream)
        self._factory = factory

    async def process(self, context, metrics):
        try:
            query = search_query(context.user_input)
        except ValueError as exc:
            raise SearchAdapterError(str(exc), ErrorCode.VALIDATION_ERROR) from None
        config = SearchSettings.from_env()
        response = await self._factory(config).search(SearchRequest(query=query, max_results=config.max_results))
        if response.provider != config.provider:
            raise SearchAdapterError("Research provider returned an inconsistent provider label.")
        self.work.config = config
        self.work.language = fixture_language(context.user_input)
        ranked = sorted(response.results, key=lambda item: (not _publisher_documentation(item.url), item.rank))
        seen = set()
        for item in ranked:
            if item.url in seen:
                continue
            seen.add(item.url)
            self.work.sources.append(ResearchSource(
                **item.model_dump(), source_id=f"S{len(seen)}", domain=httpx.URL(item.url).host,
                retrieved_at=response.retrieved_at, provider=response.provider,
                reliability=_reliability(response.provider, item.url),
            ))
            if len(seen) == config.max_results:
                break
        return {"provider": response.provider, "sources_found": len(seen)}


def _passages(source: ResearchSource, text: str, question: str, limit: int = 2) -> list[SourcePassage]:
    chunks = []
    for paragraph in text[:24000].split("\n\n"):
        paragraph = " ".join(paragraph.split())
        while len(paragraph) > 900:
            split = paragraph.rfind(" ", 500, 900)
            split = 900 if split == -1 else split
            chunks.append(paragraph[:split])
            paragraph = paragraph[split:].lstrip()
        if len(paragraph) >= 40:
            chunks.append(paragraph)
    words = set(re.findall(r"\b\w{4,}\b", question.casefold()))
    ranked = sorted(enumerate(chunks, 1), key=lambda item: -len(words.intersection(
        re.findall(r"\b\w{4,}\b", item[1].casefold()),
    )))
    return [SourcePassage(source_id=source.source_id, passage_id=f"{source.source_id}-P{index}", text=chunk)
            for index, chunk in ranked[:limit]]


def _rerank(question: str, candidates: list[SourcePassage]) -> list[SourcePassage]:
    """Reorder a bounded lexical shortlist with local multilingual E5."""
    from backend.adapters.embeddings import embed

    query = embed([question], query=True)[0]
    vectors = embed([item.text for item in candidates])
    scores = [sum(a * b for a, b in zip(query, vec, strict=True)) for vec in vectors]
    selected = []
    counts: dict[str, int] = {}
    for index in sorted(range(len(scores)), key=scores.__getitem__, reverse=True):
        item = candidates[index]
        count = counts.get(item.source_id, 0)
        if count < 2:
            selected.append(item)
            counts[item.source_id] = count + 1
    return selected[:16]


class SourceReaderAgent(_ResearchAgent):
    def __init__(self, definition, work, stream, reader: PageReader | None = None):
        super().__init__(definition, work, stream)
        self._reader = reader

    async def process(self, context, metrics):
        config = self.work.config
        reader = self._reader or (MockPageReader() if config.provider == "mock" else PublicPageReader(config.read_timeout))
        available = asyncio.Semaphore(3)

        async def read(source: ResearchSource) -> Page | PageReadError:
            try:
                async with available:
                    return await reader.read(source.url)
            except PageReadError as exc:
                return exc

        seen = set()
        rerank = config.provider == "tavily" and os.getenv("RESEARCH_RERANK_E5") == "1"
        for index, (source, page) in enumerate(zip(self.work.sources, await asyncio.gather(
            *(read(source) for source in self.work.sources),
        ), strict=True)):
            if isinstance(page, PageReadError):
                self.work.sources[index] = source.model_copy(update={"read_error": str(page)})
                continue
            url = web_url(page.url)
            if url in seen:
                self.work.sources[index] = source.model_copy(update={"read_error": "duplicate_destination"})
                continue
            seen.add(url)
            read_source = source.model_copy(update={"consulted_url": url, "domain": httpx.URL(url).host,
                                                    "reliability": _reliability(source.provider, url)})
            self.work.sources[index] = read_source
            self.work.passages.extend(_passages(read_source, page.text, context.user_input, 5 if rerank else 2))
        if rerank and self.work.passages:
            self.work.passages = await asyncio.to_thread(_rerank, context.user_input, self.work.passages)
        else:
            self.work.passages = self.work.passages[:16]
        return {"sources_read": len(seen), "passages_retained": len(self.work.passages),
                "unread_sources": {source.source_id: source.read_error for source in self.work.sources if source.read_error}}


class EvidenceVerifierAgent(_ResearchAgent):
    def __init__(self, definition, work, stream, llm: BaseLLMAdapter):
        super().__init__(definition, work, stream)
        self._llm = llm

    async def process(self, context, metrics):
        work = self.work
        if work.config.provider == "mock":
            candidates = fixture_proposals(context.user_input, work.sources, work.passages)
            work.verification = "fixture"
        elif work.passages and not isinstance(self._llm, MockLLMAdapter):
            candidates = await propose(self._llm, context.user_input, work.passages, metrics)
            work.verification = "model_review"
        else:
            return {"claims_proposed": 0, "claims_verified": 0, "citations_rejected": 0}

        work.language = candidates.language
        work.proposed = len(candidates.claims)
        checked = verify_provenance(candidates, work.sources, work.passages)
        if checked and work.verification == "model_review":
            judgments = await review_support(self._llm, context.user_input, checked, work.passages, metrics)
            work.supported, work.conflicts = apply_review(checked, judgments)
        else:
            work.supported = checked
        valid = sum(len(item.evidence) for item in work.supported.values())
        work.citations_rejected = sum(len(item.citations) for item in candidates.claims) - valid
        return {"claims_proposed": work.proposed, "claims_verified": len(work.supported), "citations_valid": valid,
                "citations_rejected": work.citations_rejected, "contradictions": len(work.conflicts)}


class ResearchSynthesizerAgent(_ResearchAgent):
    def __init__(self, definition, work, stream, llm: BaseLLMAdapter):
        super().__init__(definition, work, stream)
        self._llm = llm

    async def process(self, context, metrics):
        work = self.work
        disputed = {claim_id for pair in work.conflicts for claim_id in pair}
        order = [claim_id for claim_id in work.supported if claim_id not in disputed]
        if len(order) > 1 and work.verification == "model_review":
            suggested = await structured(self._llm, ClaimOrder,
                "Order the supplied claim IDs by usefulness for answering the question. Return each ID exactly once.",
                {"question": context.user_input,
                 "claims": {claim_id: work.supported[claim_id].proposal.claim for claim_id in order}},
                metrics, self.agent_id, 160)
            if len(suggested.claim_ids) != len(order) or set(suggested.claim_ids) != set(order):
                raise LLMAdapterError("Invalid research synthesis references.")
            order = suggested.claim_ids
        report = _report(context.user_input, work, order)
        return report.model_dump(mode="json")


def _report(question: str, work: ResearchWork, order: list[str]) -> ResearchResult:
    claims = {}
    number = 0
    all_ids = dict.fromkeys(order + [claim_id for pair in work.conflicts for claim_id in pair])
    for claim_id in all_ids:
        item = work.supported[claim_id]
        citations = []
        for evidence in item.evidence:
            number += 1
            citations.append(ResearchCitation(**evidence.model_dump(), number=number))
        claims[claim_id] = VerifiedClaim(claim_id=claim_id, claim=item.proposal.claim,
                                         kind=item.proposal.kind, citations=citations)
    findings = [claims[claim_id] for claim_id in order]
    contradictions = [Contradiction(positions=(claims[first], claims[second])) for first, second in work.conflicts]
    passage_ids = {citation.passage_id for item in claims.values() for citation in item.citations}
    status = "conflicting_evidence" if contradictions else "supported" if findings else "insufficient_evidence"
    french = work.language == "fr"
    if work.config.provider == "mock":
        limitations = ["Démonstration sur des fixtures synthétiques hors ligne." if french else
                       "Demonstration using synthetic offline fixtures."]
    else:
        limitations = ["La vérification par modèle reste faillible et la recherche est limitée aux passages retenus."
                       if french else "Model review is fallible and the search is limited to the retained passages."]
        if work.verification == "unavailable" and work.passages:
            limitations.append("Configurez un fournisseur LLM réel pour évaluer le soutien sémantique." if french else
                               "Configure a real LLM provider to review semantic support.")
    unread = sum(source.read_error is not None for source in work.sources)
    if unread:
        limitations.append(f"Sources écartées à la lecture : {unread}." if french else f"Sources skipped during reading: {unread}.")
    if work.citations_rejected:
        limitations.append(f"Citations proposées écartées : {work.citations_rejected}." if french else
                           f"Proposed citations rejected: {work.citations_rejected}.")
    scores = ResearchMetrics(
        sources_found=len(work.sources), sources_read=sum(bool(source.consulted_url) for source in work.sources),
        passages_retained=len(work.passages), claims_proposed=work.proposed, claims_verified=len(claims),
        citations_valid=number, citations_rejected=work.citations_rejected,
    )
    return ResearchResult(
        question=question, provider=work.config.provider, language=work.language, verification=work.verification,
        status=status, summary=render_summary(work.language, findings, contradictions), findings=findings, sources=work.sources,
        passages=[item for item in work.passages if item.passage_id in passage_ids], limitations=limitations,
        contradictions=contradictions, metrics=scores, claim_coverage=scores.claim_coverage,
    )
