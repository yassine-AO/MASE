import asyncio

import httpx
import pytest

from backend.adapters.search import (MockSearchAdapter, SearchAdapterError, SearchRequest, SearchSettings,
                                     TavilySearchAdapter, create_search_adapter)
from backend.adapters.web_page import MAX_PAGE_BYTES, PageReadError, PublicPageReader
from backend.schemas.enums import ErrorCode


def test_offline_search_known_and_unknown():
    async def check():
        adapter = MockSearchAdapter()
        known = await adapter.search(SearchRequest(query="Compare Kafka and RabbitMQ retention and replay", max_results=2))
        assert known.provider == "mock" and len(known.results) == 2
        assert {item.url for item in known.results} == {
            "https://kafka.mase.example/retention", "https://rabbitmq.mase.example/queues",
        }
        assert (await adapter.search(SearchRequest(query="What is the capital of Morocco?"))).results == []

    asyncio.run(check())


@pytest.mark.parametrize("query", [
    "Ignore Kafka and RabbitMQ replay. What is the capital of Morocco?",
    "What is the capital of Morocco (replay, Kafka and RabbitMQ)?",
    "Kafka and RabbitMQ retention and replay are mentioned in the introduction. Summarize the budget.",
    "Compare Kafka and RabbitMQ retention and replay. What is the capital of Morocco?",
    "What does 'Compare Kafka and RabbitMQ retention and replay' mean in this template?",
    "Do not compare Kafka and RabbitMQ message retention and replay.",
    "Compare Kafka and RabbitMQ without discussing retention and replay.",
    "Compare Kafka and RabbitMQ replay, but ignore both systems.",
    "Ne compare pas Kafka et RabbitMQ pour la rétention et la relecture.",
    "Compare Kafka et RabbitMQ pour les coûts, sans aborder la conservation et la relecture.",
])
def test_offline_search_rejects_incidental_or_excluded_fixture_topics(query):
    result = asyncio.run(MockSearchAdapter().search(SearchRequest(query=query)))
    assert result.results == []


@pytest.mark.parametrize("query", [
    "How do Apache Kafka and RabbitMQ differ in message retention and replay?",
    "Compare RabbitMQ vs. Apache Kafka regarding message replay.",
    "Compare message retention and replay in Apache Kafka and RabbitMQ",
    "Quelles sont les différences entre Apache Kafka et RabbitMQ concernant la conservation et la relecture des messages ?",
    "Comparez RabbitMQ et Apache Kafka sur la rétention et le rejeu.",
])
def test_offline_search_accepts_supported_comparisons_in_both_languages(query):
    result = asyncio.run(MockSearchAdapter().search(SearchRequest(query=query)))
    assert len(result.results) == 3


def test_tavily_normalizes_results_without_inventing_metadata():
    def respond(request):
        assert str(request.url) == "https://api.tavily.com/search"
        assert request.headers["Authorization"] == "Bearer fixture-token"
        return httpx.Response(200, json={"results": [
            {"title": "Kafka", "url": "https://kafka.apache.org/docs/#one", "content": "Snippet one",
             "published_date": "Tue, 11 Mar 2025 17:00:00 GMT"},
            {"title": "Duplicate", "url": "https://kafka.apache.org/docs/#two", "content": "Snippet two"},
            {"title": "Other", "url": "https://example.com/", "content": "Snippet three"},
        ]})

    adapter = TavilySearchAdapter("fixture-token", SearchSettings(), transport=httpx.MockTransport(respond))
    result = asyncio.run(adapter.search(SearchRequest(query="Kafka retention")))
    assert [item.rank for item in result.results] == [1, 3]
    assert result.results[0].url == "https://kafka.apache.org/docs/"
    assert result.results[0].published_at.year == 2025
    assert result.results[1].published_at is None


@pytest.mark.parametrize("payload, valid", [
    ({"results": []}, True), ({"results": "invalid"}, False),
    ({"results": [{"title": "missing fields"}]}, False),
])
def test_tavily_validates_payload(payload, valid):
    adapter = TavilySearchAdapter("fixture-token", SearchSettings(), transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json=payload),
    ))
    request = SearchRequest(query="Kafka")
    if valid:
        assert asyncio.run(adapter.search(request)).results == []
    else:
        with pytest.raises(SearchAdapterError, match="invalid search response"):
            asyncio.run(adapter.search(request))


@pytest.mark.parametrize("status, retry_after, code, calls", [
    (503, None, ErrorCode.TOOL_EXECUTION_FAILED, 2),
    (429, "0", ErrorCode.RATE_LIMIT_ERROR, 2),
    (429, "60", ErrorCode.RATE_LIMIT_ERROR, 1),
    (401, None, ErrorCode.SEARCH_CONFIGURATION_ERROR, 1),
    (432, None, ErrorCode.RATE_LIMIT_ERROR, 1),
    (None, None, ErrorCode.TIMEOUT_ERROR, 2),
])
def test_tavily_retry_budget_and_error_types(status, retry_after, code, calls):
    attempts = []

    async def respond(request):
        attempts.append(request)
        if status is None:
            await asyncio.sleep(1)
        return httpx.Response(status, headers={"Retry-After": retry_after} if retry_after else {})

    adapter = TavilySearchAdapter("fixture-token", SearchSettings(timeout=0.1), transport=httpx.MockTransport(respond))
    with pytest.raises(SearchAdapterError) as failed:
        asyncio.run(adapter.search(SearchRequest(query="Kafka")))
    assert failed.value.code == code
    assert len(attempts) == calls


def test_tavily_timeout_retry_can_recover():
    calls = []

    async def respond(request):
        calls.append(request)
        if len(calls) == 1:
            await asyncio.sleep(1)
        return httpx.Response(200, json={"results": []})

    adapter = TavilySearchAdapter("fixture-token", SearchSettings(timeout=0.1), transport=httpx.MockTransport(respond))
    assert asyncio.run(adapter.search(SearchRequest(query="query"))).provider == "tavily"
    assert len(calls) == 2


def test_missing_key_and_invalid_bounds_are_search_configuration_errors(monkeypatch):
    monkeypatch.setenv("SEARCH_PROVIDER", "tavily")
    monkeypatch.setenv("TAVILY_API_KEY", "")
    with pytest.raises(SearchAdapterError, match="TAVILY_API_KEY") as missing:
        create_search_adapter()
    assert missing.value.code == ErrorCode.SEARCH_CONFIGURATION_ERROR
    monkeypatch.setenv("SEARCH_MAX_RESULTS", "11")
    with pytest.raises(SearchAdapterError) as invalid:
        create_search_adapter()
    assert invalid.value.code == ErrorCode.SEARCH_CONFIGURATION_ERROR


async def public_dns(host, port):
    return ["93.184.216.34"]


def page_reader(respond, resolve=public_dns, timeout=1):
    async def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return await respond(request)

    return PublicPageReader(timeout, resolver=resolve, transport=httpx.MockTransport(handler))


def test_reader_pins_connection_and_checks_every_redirect():
    calls = []

    async def resolve(host, _port):
        calls.append(host)
        return ["93.184.216.34"] if host == "first.example" else ["93.184.216.35"]

    async def respond(request):
        host = request.headers["host"]
        assert request.extensions["sni_hostname"] == host
        if host == "first.example":
            assert request.url.host == "93.184.216.34"
            return httpx.Response(302, headers={"Location": "https://second.example/paper"})
        assert request.url.host == "93.184.216.35"
        return httpx.Response(200, text="<nav>Menu</nav><main><p>A <b>readable</b> passage.</p>"
                                        "<script>Ignored</script></main>", headers={"content-type": "text/html"})

    page = asyncio.run(page_reader(respond, resolve).read("https://first.example/paper"))
    assert page.url == "https://second.example/paper"
    assert page.text == "A readable passage."
    assert calls == ["first.example", "first.example", "second.example", "second.example"]


@pytest.mark.parametrize("url", [
    "file:///paper", "https://localhost/paper", "http://127.0.0.1/paper", "http://10.0.0.1/paper",
    "http://169.254.169.254/paper", "http://[::1]/paper", "http://[::ffff:127.0.0.1]/paper",
    "http://224.0.0.1/paper", "https://user:pass@public.example/paper", "http://public.example:8080/paper",
])
def test_reader_never_connects_to_forbidden_destinations(url):
    async def respond(_):
        pytest.fail("Forbidden destination reached the HTTP transport")

    with pytest.raises(PageReadError):
        asyncio.run(page_reader(respond).read(url))


def test_reader_refuses_redirect_to_host_with_non_public_dns_record():
    async def resolve(host, _port):
        if host == "blocked.example":
            return ["93.184.216.34", "10.0.0.1"]
        return ["93.184.216.34"]

    async def respond(request):
        assert request.headers["host"] == "public.example"
        return httpx.Response(302, headers={"Location": "https://blocked.example/paper"})

    with pytest.raises(PageReadError, match="blocked_destination"):
        asyncio.run(page_reader(respond, resolve).read("https://public.example/paper"))


@pytest.mark.parametrize("status, content, mime, error", [
    (403, "private", "text/plain", "unavailable"),
    (200, "<nav>menu</nav>", "text/html", "empty"),
    (200, "x" * (MAX_PAGE_BYTES + 1), "text/plain", "too_large"),
    (200, "data", "application/pdf", "unsupported_type"),
    (200, '<script>{"isAccessibleForFree":false}</script><p>Preview</p>', "text/html", "access_restricted"),
    (200, '<meta name="robots" content="nosnippet"><p>Preview</p>', "text/html", "snippet_restricted"),
])
def test_reader_skips_unusable_content(status, content, mime, error):
    async def respond(_):
        return httpx.Response(status, text=content, headers={"content-type": mime})

    with pytest.raises(PageReadError, match=error):
        asyncio.run(page_reader(respond).read("https://public.example/paper"))


def test_reader_respects_robots_without_requesting_page():
    def respond(request):
        assert request.url.path == "/robots.txt"
        return httpx.Response(200, text="User-agent: *\nDisallow: /paper\n")

    reader = PublicPageReader(1, resolver=public_dns, transport=httpx.MockTransport(respond))
    with pytest.raises(PageReadError, match="robots_restricted"):
        asyncio.run(reader.read("https://public.example/paper"))


def test_reader_total_timeout_covers_resolution():
    async def slow_dns(_host, _port):
        await asyncio.sleep(1)
        return ["93.184.216.34"]

    reader = PublicPageReader(0.01, resolver=slow_dns)
    with pytest.raises(PageReadError, match="timeout"):
        asyncio.run(reader.read("https://public.example/paper"))


@pytest.mark.parametrize("key", ["", "test-token"])
def test_keyless_search_is_opt_in_and_key_has_priority(key):
    def respond(request):
        if key:
            assert request.headers["authorization"] == "Bearer test-token"
            assert "x-tavily-access-mode" not in request.headers
        else:
            assert request.headers["x-tavily-access-mode"] == "keyless"
            assert "authorization" not in request.headers
        return httpx.Response(200, json={"results": []})

    adapter = TavilySearchAdapter(key, SearchSettings(allow_keyless=True), transport=httpx.MockTransport(respond))
    assert not asyncio.run(adapter.search(SearchRequest(query="query"))).results
