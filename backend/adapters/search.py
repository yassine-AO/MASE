"""Bounded search providers. Search results are discovery metadata, never evidence."""

import asyncio
import os
import re
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from backend.schemas.enums import ErrorCode, NonEmptyStr, UtcDatetime, utc_now

FIXTURE = Path(__file__).resolve().parents[1] / "services/research/fixtures/kafka_rabbitmq.json"
TAVILY_URL = "https://api.tavily.com/search"
MAX_QUERY_LENGTH = 400  # Tavily's documented query limit.
MAX_RESPONSE_BYTES = 512 * 1024
Provider = Literal["mock", "tavily"]


def web_url(value: str) -> str:
    """Normalize a URL for comparison before any network access is considered."""
    if len(value) > 2048 or re.search(r"[\s\x00-\x1f\x7f\\]", value):
        raise ValueError("Invalid web URL.")
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL:
        raise ValueError("Invalid web URL.") from None
    if (url.scheme, url.port) not in {("http", None), ("http", 80), ("https", None), ("https", 443)}:
        raise ValueError("Only HTTP(S) URLs on standard ports are supported.")
    if not url.host or url.userinfo or "@" in url.netloc.decode("ascii"):
        raise ValueError("A web URL must have a host and no credentials.")
    return str(url.copy_with(raw_path=url.raw_path, fragment=None))


class SearchRequest(BaseModel):
    query: NonEmptyStr = Field(max_length=MAX_QUERY_LENGTH)
    max_results: int = Field(default=5, ge=1, le=10)


class SearchResult(BaseModel):
    title: NonEmptyStr = Field(max_length=300)
    url: str
    snippet: str = Field(default="", max_length=1500)
    published_at: UtcDatetime | None = None
    rank: int = Field(ge=1)

    _validate_url = field_validator("url")(web_url)

    @field_validator("title", "snippet", mode="before")
    @classmethod
    def remove_nul(cls, value: str) -> str:
        return value.replace("\x00", "") if isinstance(value, str) else value


class SearchResponse(BaseModel):
    provider: Provider
    retrieved_at: UtcDatetime
    results: list[SearchResult] = Field(max_length=10)


class SearchAdapterError(Exception):
    def __init__(self, message: str, code: ErrorCode = ErrorCode.TOOL_EXECUTION_FAILED):
        super().__init__(message)
        self.code = code


class SearchSettings(BaseModel):
    """Loaded when Research is invoked so invalid search settings stay isolated."""

    model_config = ConfigDict(frozen=True, allow_inf_nan=False)
    provider: Provider = "mock"
    max_results: int = Field(default=5, ge=1, le=10)
    timeout: float = Field(default=10, ge=0.1, le=20)
    retries: int = Field(default=1, ge=0, le=2)
    allow_keyless: bool = False
    read_timeout: float = Field(default=8, ge=0.1, le=15)

    @classmethod
    def from_env(cls) -> "SearchSettings":
        try:
            return cls(
                allow_keyless=os.getenv("TAVILY_ALLOW_KEYLESS", "false"),
                provider=os.getenv("SEARCH_PROVIDER", "mock").strip().lower(),
                max_results=os.getenv("SEARCH_MAX_RESULTS", "5"),
                timeout=os.getenv("SEARCH_TIMEOUT_SECONDS", "10"),
                retries=os.getenv("SEARCH_MAX_RETRIES", "1"),
                read_timeout=os.getenv("SEARCH_READ_TIMEOUT_SECONDS", "8"),
            )
        except ValidationError:
            raise SearchAdapterError("Invalid Research settings. Check the SEARCH_* variables.",
                                     ErrorCode.SEARCH_CONFIGURATION_ERROR) from None


class BaseSearchAdapter(ABC):
    @abstractmethod
    async def search(self, request: SearchRequest) -> SearchResponse:
        """Return ranked source metadata for one query."""


class FixturePage(SearchResult):
    text: NonEmptyStr


class SearchFixture(BaseModel):
    synthetic: Literal[True]
    pages: list[FixturePage]


def load_fixture() -> SearchFixture:
    return SearchFixture.model_validate_json(FIXTURE.read_bytes())


def fixture_language(question: str) -> Literal["fr", "en"]:
    if re.search(r"\b(?:answer in English|réponds? en anglais)\b", question, re.I):
        return "en"
    french = re.search(r"\b(quelles?|quels?|pourquoi|comment|entre|les|des|conservation|rétention|relecture|rejeu|en français)\b",
                       question, re.I)
    return "fr" if french else "en"


_KAFKA = r"(?:apache )?kafka"
_EN_JOIN = r" (?:and|versus|vs\.?) "
_FR_JOIN = r" (?:et|ou|contre|vs\.?) "
_EN_PAIR = rf"(?:{_KAFKA}{_EN_JOIN}rabbitmq|rabbitmq{_EN_JOIN}{_KAFKA})"
_FR_PAIR = rf"(?:{_KAFKA}{_FR_JOIN}rabbitmq|rabbitmq{_FR_JOIN}{_KAFKA})"
_EN_TOPIC = r"(?:message )?(?:retention|replay)(?: and (?:message )?(?:retention|replay))?(?: of messages)?"
_FR_FEATURE = r"(?:(?:la|le) )?(?:conservation|r[ée]tention|relecture|rejeu)"
_FR_TOPIC = rf"{_FR_FEATURE}(?: et {_FR_FEATURE})?(?: (?:de|des) messages)?"
_FIXTURE_COMPARISONS = re.compile(
    rf"(?:"
    rf"(?:compare {_EN_PAIR}(?: (?:for|on|regarding|in terms of))? "
    rf"|how do {_EN_PAIR} differ (?:in|for|on|regarding) "
    rf"|what (?:are the differences|is the difference) between {_EN_PAIR} "
    rf"(?:in|for|on|regarding|in terms of) |{_EN_PAIR} *: *){_EN_TOPIC}"
    rf"|compare {_EN_TOPIC} (?:in|between) {_EN_PAIR}"
    rf"|(?:compare(?:z)? {_FR_PAIR}(?: (?:pour|sur|concernant|en matière de))? "
    rf"|quelles (?:sont les )?diff[ée]rences entre {_FR_PAIR} (?:pour|sur|concernant|en matière de) "
    rf"|{_FR_PAIR} *: *){_FR_TOPIC}"
    rf") *[?.!]?"
)


def fixture_matches(query: str) -> bool:
    """Select the demo only for a complete comparison matching its topic."""
    return _FIXTURE_COMPARISONS.fullmatch(" ".join(query.casefold().split())) is not None


class MockSearchAdapter(BaseSearchAdapter):
    async def search(self, request: SearchRequest) -> SearchResponse:
        pages = load_fixture().pages if fixture_matches(request.query) else []
        results = [SearchResult.model_validate(page.model_dump(exclude={"text"})) for page in pages]
        return SearchResponse(provider="mock", retrieved_at=utc_now(), results=results[:request.max_results])


class _TavilyHit(BaseModel):
    title: NonEmptyStr
    url: NonEmptyStr
    content: str
    published_date: str | None = None


class _TavilyPayload(BaseModel):
    results: list[_TavilyHit] = Field(max_length=20)


def _published_at(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        try:
            stamp = parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            return None
    return stamp.astimezone(timezone.utc) if stamp.tzinfo else None


def _normalize_hits(payload: _TavilyPayload, limit: int) -> list[SearchResult]:
    unique: dict[str, SearchResult] = {}
    for rank, hit in enumerate(payload.results, 1):
        try:
            result = SearchResult(title=hit.title[:300], url=hit.url, snippet=hit.content[:1500],
                                  published_at=_published_at(hit.published_date), rank=rank)
        except ValidationError:
            continue
        unique.setdefault(result.url, result)
    if payload.results and not unique:
        raise SearchAdapterError("Tavily returned no valid search records.")
    return list(unique.values())[:limit]


class TavilySearchAdapter(BaseSearchAdapter):
    def __init__(self, api_key: str, settings: SearchSettings, *, transport: httpx.AsyncBaseTransport | None = None):
        if not api_key.strip() and not settings.allow_keyless:
            raise SearchAdapterError("Set TAVILY_API_KEY to use the Tavily search provider.",
                                     ErrorCode.SEARCH_CONFIGURATION_ERROR)
        self._key = api_key.strip()
        self._settings = settings
        self._transport = transport

    async def search(self, request: SearchRequest) -> SearchResponse:
        headers = {"Accept-Encoding": "identity"}
        if self._key:
            headers["Authorization"] = f"Bearer {self._key}"
        else:
            headers["X-Tavily-Access-Mode"] = "keyless"
        body = {"query": request.query, "max_results": request.max_results, "search_depth": "basic",
                "auto_parameters": False, "include_answer": False, "include_raw_content": False,
                "include_published_date": True}
        async with httpx.AsyncClient(transport=self._transport, timeout=self._settings.timeout,
                                    trust_env=False, follow_redirects=False) as client:
            for attempt in range(self._settings.retries + 1):
                delay = 0.25 * 2**attempt
                try:
                    async with asyncio.timeout(self._settings.timeout):
                        async with client.stream("POST", TAVILY_URL, headers=headers, json=body) as response:
                            if response.status_code == 200:
                                payload = await self._read_payload(response)
                                return SearchResponse(provider="tavily", retrieved_at=utc_now(),
                                                      results=_normalize_hits(payload, request.max_results))
                            error, retry_delay = _http_error(response, delay)
                            if retry_delay is None:
                                raise error
                            delay = retry_delay
                except (TimeoutError, httpx.TimeoutException):
                    error = SearchAdapterError("Tavily search timed out.", ErrorCode.TIMEOUT_ERROR)
                except httpx.TransportError:
                    error = SearchAdapterError("Tavily search could not connect.")
                if attempt == self._settings.retries:
                    raise error
                await asyncio.sleep(delay)
        raise AssertionError("Search loop must return or raise.")

    @staticmethod
    async def _read_payload(response: httpx.Response) -> _TavilyPayload:
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise SearchAdapterError("Tavily returned an unsupported content encoding.")
        body = bytearray()
        async for chunk in response.aiter_bytes(chunk_size=16384):
            if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                raise SearchAdapterError("Tavily response exceeded the size limit.")
            body.extend(chunk)
        try:
            return _TavilyPayload.model_validate_json(body)
        except ValidationError:
            raise SearchAdapterError("Tavily returned an invalid search response.") from None


def _http_error(response: httpx.Response, delay: float) -> tuple[SearchAdapterError, float | None]:
    status = response.status_code
    if status == 429:
        error = SearchAdapterError("Tavily search rate limit reached.", ErrorCode.RATE_LIMIT_ERROR)
    elif status in {401, 403}:
        return SearchAdapterError("Tavily rejected the configured API key.", ErrorCode.SEARCH_CONFIGURATION_ERROR), None
    elif status in {408, 504}:
        error = SearchAdapterError("Tavily search timed out.", ErrorCode.TIMEOUT_ERROR)
    elif status in {432, 433}:
        return SearchAdapterError("Tavily account usage limit reached.", ErrorCode.RATE_LIMIT_ERROR), None
    else:
        error = SearchAdapterError(f"Tavily search failed (HTTP {status}).")
    if status not in {408, 429, 434, 500, 502, 503, 504}:
        return error, None
    retry_after = response.headers.get("retry-after")
    if retry_after:
        stamp = _published_at(retry_after)
        if retry_after.isascii() and retry_after.isdigit() and len(retry_after) <= 8:
            delay = float(retry_after)
        elif stamp:
            delay = max(0.0, (stamp - utc_now()).total_seconds())
        else:
            return error, None
    return error, delay if delay <= 2 else None


def create_search_adapter(settings: SearchSettings | None = None) -> BaseSearchAdapter:
    config = settings or SearchSettings.from_env()
    if config.provider == "tavily":
        return TavilySearchAdapter(os.getenv("TAVILY_API_KEY", ""), config)
    return MockSearchAdapter()
