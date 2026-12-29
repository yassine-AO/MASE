"""Unit tests for the unified LLM adapter contracts, MockLLMAdapter, and OpenAICompatibleLLMAdapter."""

import asyncio
import json

import httpx
import pytest
from pydantic import BaseModel, ValidationError

from backend.adapters import (
    LLMAdapterError,
    LLMMessage,
    LLMRequest,
    LLMUsage,
    MockLLMAdapter,
    OpenAICompatibleLLMAdapter,
    create_llm_adapter,
)
from backend.schemas.enums import ErrorCode


class _SampleSchema(BaseModel):
    answer: str
    score: int


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=5))


def test_llm_usage_validates_token_sum():
    usage = LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    assert usage.total_tokens == 15

    with pytest.raises(ValidationError):
        LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=99)


def test_mock_adapter_returns_deterministic_structured_output():
    adapter = MockLLMAdapter(
        responses={"custom.role": {"answer": "ok", "score": 42}}
    )
    request = LLMRequest(
        messages=[LLMMessage(role="user", content="Hello")],
        metadata={"agent_id": "custom.role"},
    )
    parsed, response = _run(adapter.generate_structured(request, _SampleSchema))
    assert parsed == _SampleSchema(answer="ok", score=42)
    assert response.model == "mock-llm-v1"
    assert response.usage is not None
    assert len(adapter.calls) == 1


def test_mock_adapter_strips_markdown_json_fences():
    adapter = MockLLMAdapter(
        responses={"custom.role": '```json\n{"answer": "fenced", "score": 7}\n```'}
    )
    request = LLMRequest(
        messages=[LLMMessage(role="user", content="Hello")],
        metadata={"agent_id": "custom.role"},
    )
    parsed, _ = _run(adapter.generate_structured(request, _SampleSchema))
    assert parsed == _SampleSchema(answer="fenced", score=7)


def test_mock_adapter_raises_retryable_error_on_invalid_structured_json():
    adapter = MockLLMAdapter(responses={"custom.role": "not valid json"})
    request = LLMRequest(
        messages=[LLMMessage(role="user", content="Hello")],
        metadata={"agent_id": "custom.role"},
    )
    with pytest.raises(LLMAdapterError) as exc_info:
        _run(adapter.generate_structured(request, _SampleSchema))
    assert exc_info.value.error_code == ErrorCode.LLM_PROVIDER_ERROR
    assert exc_info.value.retryable is True


def test_openai_compatible_adapter_success_and_usage():
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "model": "gpt-4o-mini",
                "choices": [{"message": {"content": '{"answer": "yes", "score": 10}'}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
            },
        )

    adapter = OpenAICompatibleLLMAdapter(
        api_key="secret-test-key",
        base_url="https://api.example.test/v1",
        transport=httpx.MockTransport(handler),
    )
    request = LLMRequest(
        messages=[LLMMessage(role="user", content="Test")],
        json_mode=True,
    )
    parsed, response = _run(adapter.generate_structured(request, _SampleSchema))
    assert parsed == _SampleSchema(answer="yes", score=10)
    assert response.usage is not None
    assert response.usage.total_tokens == 20
    assert captured["url"] == "https://api.example.test/v1/chat/completions"
    assert captured["auth"] == "Bearer secret-test-key"
    assert captured["body"]["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize(
    "status_code, expected_code, expected_retryable",
    [
        (429, ErrorCode.RATE_LIMIT_ERROR, True),
        (503, ErrorCode.LLM_PROVIDER_ERROR, True),
        (401, ErrorCode.LLM_PROVIDER_ERROR, False),
    ],
)
def test_openai_compatible_adapter_maps_http_errors_without_leaking_secrets(
    status_code: int, expected_code: ErrorCode, expected_retryable: bool
):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code,
            headers={"Retry-After": "7"},
            json={"error": {"message": "secret-test-key rejected by upstream"}},
        )

    adapter = OpenAICompatibleLLMAdapter(
        api_key="secret-test-key",
        transport=httpx.MockTransport(handler),
    )
    request = LLMRequest(messages=[LLMMessage(role="user", content="Test")])
    with pytest.raises(LLMAdapterError) as exc_info:
        _run(adapter.generate(request))

    assert exc_info.value.error_code == expected_code
    assert exc_info.value.retryable is expected_retryable
    if status_code == 429:
        assert exc_info.value.details == {"retry_after_seconds": 7}
    assert "secret-test-key" not in str(exc_info.value)


def test_openai_compatible_adapter_maps_timeout_and_rejects_blank_key():
    with pytest.raises(ValueError):
        OpenAICompatibleLLMAdapter(api_key="   ")

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    adapter = OpenAICompatibleLLMAdapter(
        api_key="test-key",
        transport=httpx.MockTransport(timeout_handler),
    )
    request = LLMRequest(messages=[LLMMessage(role="user", content="Test")])
    with pytest.raises(LLMAdapterError) as exc_info:
        _run(adapter.generate(request))
    assert exc_info.value.error_code == ErrorCode.TIMEOUT_ERROR
    assert exc_info.value.retryable is True


def test_create_llm_adapter_factory(monkeypatch):
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    adapter = create_llm_adapter()
    assert isinstance(adapter, MockLLMAdapter)

    groq_adapter = create_llm_adapter(provider="groq", api_key="test-groq-key")
    assert isinstance(groq_adapter, OpenAICompatibleLLMAdapter)
    assert groq_adapter._base_url == "https://api.groq.com/openai/v1"
    assert groq_adapter._model == "openai/gpt-oss-20b"

    with pytest.raises(ValueError):
        create_llm_adapter(provider="unknown-provider")
