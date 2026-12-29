"""Public Research report and evidence contracts."""

from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from backend.adapters.search import Provider, web_url
from backend.schemas.enums import NonEmptyStr, UtcDatetime

SourceId = Annotated[str, StringConstraints(pattern=r"^S[1-9][0-9]*$")]
PassageId = Annotated[str, StringConstraints(pattern=r"^S[1-9][0-9]*-P[1-9][0-9]*$")]
ClaimId = Annotated[str, StringConstraints(pattern=r"^C[1-9][0-9]*$")]
ClaimKind = Literal["fact", "interpretation"]
Quote = Annotated[NonEmptyStr, Field(min_length=12, max_length=500)]


class ResearchModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ResearchSource(ResearchModel):
    source_id: SourceId
    title: NonEmptyStr
    url: str
    domain: NonEmptyStr
    snippet: str
    published_at: UtcDatetime | None = None
    retrieved_at: UtcDatetime
    provider: Provider
    rank: int = Field(ge=1)
    reliability: Literal["publisher_documentation", "unassessed", "synthetic"]
    consulted_url: str | None = None
    read_error: str | None = None

    @field_validator("url", "consulted_url")
    @classmethod
    def validate_url(cls, value: str | None) -> str | None:
        return web_url(value) if value is not None else None

    @model_validator(mode="after")
    def check_source(self):
        if httpx.URL(self.consulted_url or self.url).host != self.domain:
            raise ValueError("Source domain must match its recorded URL.")
        if self.consulted_url and self.read_error:
            raise ValueError("An unread source cannot have a consulted URL.")
        if (self.provider == "mock") != (self.reliability == "synthetic"):
            raise ValueError("Synthetic sources must carry the mock provider label.")
        return self


class SourcePassage(ResearchModel):
    source_id: SourceId
    passage_id: PassageId
    text: NonEmptyStr = Field(max_length=1000)

    @model_validator(mode="after")
    def check_owner(self):
        if self.passage_id.split("-", 1)[0] != self.source_id:
            raise ValueError("Passage ID must identify its source.")
        return self


class Evidence(ResearchModel):
    claim_id: ClaimId
    source_id: SourceId
    passage_id: PassageId
    quote: Quote
    url: str

    _validate_url = field_validator("url")(web_url)


class ResearchCitation(Evidence):
    number: int = Field(ge=1)


class VerifiedClaim(ResearchModel):
    claim_id: ClaimId
    claim: NonEmptyStr = Field(max_length=500)
    kind: ClaimKind
    citations: list[ResearchCitation] = Field(min_length=1, max_length=4)


class Contradiction(ResearchModel):
    positions: tuple[VerifiedClaim, VerifiedClaim]


def render_summary(language: str, findings: list[VerifiedClaim], conflicts: list[Contradiction]) -> str:
    french = language == "fr"
    sentences = [f"{item.claim} " + " ".join(f"[{citation.number}]" for citation in item.citations)
                 for item in findings]
    if conflicts:
        sentences.insert(0, "Les sources consultées présentent des positions contradictoires." if french else
                         "The consulted sources present conflicting positions.")
    elif not findings:
        sentences.append("Les sources consultées ne suffisent pas pour répondre à la question." if french else
                         "The consulted sources provide insufficient evidence to answer the question.")
    return " ".join(sentences)


class ResearchMetrics(ResearchModel):
    sources_found: int = Field(ge=0)
    sources_read: int = Field(ge=0)
    passages_retained: int = Field(ge=0)
    claims_proposed: int = Field(ge=0)
    claims_verified: int = Field(ge=0)
    citations_valid: int = Field(ge=0)
    citations_rejected: int = Field(ge=0)

    @property
    def claim_coverage(self) -> float | None:
        return self.claims_verified / self.claims_proposed if self.claims_proposed else None


class ResearchResult(ResearchModel):
    question: NonEmptyStr
    provider: Provider
    verification: Literal["fixture", "model_review", "unavailable"]
    status: Literal["supported", "insufficient_evidence", "conflicting_evidence"]
    language: str = Field(pattern=r"^[a-z]{2,3}$")
    summary: NonEmptyStr
    findings: list[VerifiedClaim]
    sources: list[ResearchSource]
    passages: list[SourcePassage]
    limitations: list[NonEmptyStr]
    contradictions: list[Contradiction]
    metrics: ResearchMetrics
    claim_coverage: float | None = Field(ge=0, le=1)

    @model_validator(mode="after")
    def check_references(self):
        sources = {source.source_id: source for source in self.sources}
        passages = {passage.passage_id: passage for passage in self.passages}
        read_urls = [source.consulted_url for source in self.sources if source.consulted_url]
        if (len(sources) != len(self.sources) or len({source.url for source in self.sources}) != len(sources)
                or len(read_urls) != len(set(read_urls)) or len(passages) != len(self.passages)
                or any(source.provider != self.provider for source in self.sources)):
            raise ValueError("Duplicate or inconsistent Research sources or passages.")
        positions = [claim for conflict in self.contradictions for claim in conflict.positions]
        claims = {claim.claim_id: claim for claim in self.findings + positions}
        finding_ids = {claim.claim_id for claim in self.findings}
        if len(finding_ids) != len(self.findings) or any(claim.claim_id in finding_ids for claim in positions):
            raise ValueError("A disputed claim cannot be an undisputed finding.")
        conflict_pairs = {frozenset(claim.claim_id for claim in conflict.positions) for conflict in self.contradictions}
        if len(conflict_pairs) != len(self.contradictions) or any(len(pair) != 2 for pair in conflict_pairs):
            raise ValueError("Duplicate or invalid Research contradiction.")
        if any(claim != claims[claim.claim_id] for claim in positions):
            raise ValueError("A repeated position must have identical evidence.")
        if any(len({citation.url for claim in conflict.positions for citation in claim.citations}) < 2
               for conflict in self.contradictions):
            raise ValueError("A contradiction requires distinct consulted sources.")

        cited = set()
        numbers = set()
        for claim in claims.values():
            seen_passages = set()
            for citation in claim.citations:
                passage = passages.get(citation.passage_id)
                source = sources.get(citation.source_id)
                if (citation.claim_id != claim.claim_id or not passage or not source
                        or passage.source_id != source.source_id or citation.quote not in passage.text
                        or citation.url != source.consulted_url or citation.number in numbers
                        or citation.passage_id in seen_passages):
                    raise ValueError("Research citation does not match its claim, passage and consulted source.")
                seen_passages.add(citation.passage_id)
                cited.add(citation.passage_id)
                numbers.add(citation.number)
        if cited != set(passages) or numbers != set(range(1, len(numbers) + 1)):
            raise ValueError("Orphaned passage or inconsistent Research citation numbering.")
        if self.summary != render_summary(self.language, self.findings, self.contradictions):
            raise ValueError("Research summary must be derived from the verified claims.")
        expected_status = ("conflicting_evidence" if positions else
                           "supported" if self.findings else "insufficient_evidence")
        if (self.status != expected_status or self.metrics.sources_found != len(sources)
                or self.metrics.sources_read != len(read_urls) or self.metrics.passages_retained < len(passages)
                or self.metrics.claims_verified != len(claims) or self.metrics.claims_proposed < len(claims)
                or self.metrics.citations_valid != len(numbers) or self.claim_coverage != self.metrics.claim_coverage):
            raise ValueError("Research report status or metrics do not match its evidence.")
        return self
