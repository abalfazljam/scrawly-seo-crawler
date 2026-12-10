"""AI provider failures surface the provider's own message, not a raw HTTP line."""
import httpx
import pytest
import respx

from sentinelseo.ai.provider import AIProviderError, ai_complete, ai_stream

CFG = {"kind": "openai", "base_url": "https://llm.test/v1", "model": "m", "api_key": "k"}


@respx.mock
def test_model_not_available_message() -> None:
    respx.post("https://llm.test/v1/chat/completions").mock(return_value=httpx.Response(
        400, json={"error": {"type": "bad_request", "message": "The requested model is not available."}}))
    with pytest.raises(AIProviderError, match="model is not available"):
        ai_complete(CFG, "system", "prompt")


@respx.mock
def test_credit_message_and_auth_hint() -> None:
    respx.post("https://llm.test/v1/chat/completions").mock(return_value=httpx.Response(
        402, json={"error": {"message": "Insufficient credits. Please top up your balance."}}))
    with pytest.raises(AIProviderError, match="Insufficient credits"):
        ai_complete(CFG, "system", "prompt")
    respx.post("https://llm.test/v1/chat/completions").mock(return_value=httpx.Response(401, text="nope"))
    with pytest.raises(AIProviderError, match="Check the API key"):
        ai_complete(CFG, "system", "prompt")


@respx.mock
def test_success_still_returns_text() -> None:
    respx.post("https://llm.test/v1/chat/completions").mock(return_value=httpx.Response(
        200, json={"choices": [{"message": {"content": " Hello "}}]}))
    assert ai_complete(CFG, "system", "prompt") == "Hello"


@respx.mock
def test_rate_limit_is_retried_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sentinelseo.ai.provider.time.sleep", lambda s: None)
    route = respx.post("https://llm.test/v1/chat/completions").mock(side_effect=[
        httpx.Response(429, headers={"retry-after": "1"}, json={"error": {
            "code": "model_concurrency", "message": "This model is at concurrency capacity."}}),
        httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]}),
    ])
    assert ai_complete(CFG, "system", "prompt") == "OK"
    assert route.call_count == 2


@respx.mock
def test_second_429_keeps_provider_message(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sentinelseo.ai.provider.time.sleep", lambda s: None)
    respx.post("https://llm.test/v1/chat/completions").mock(return_value=httpx.Response(
        429, headers={"retry-after": "0"},
        json={"error": {"message": "This model is at concurrency capacity."}}))
    with pytest.raises(AIProviderError, match="concurrency capacity.*free keys"):
        ai_complete(CFG, "system", "prompt")


@respx.mock
def test_stream_is_retried_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sentinelseo.ai.provider.time.sleep", lambda s: None)
    respx.post("https://llm.test/v1/chat/completions").mock(side_effect=[
        httpx.Response(503, json={"error": {"message": "all hosts are at capacity"}}),
        httpx.Response(200, headers={"content-type": "text/event-stream"}, text=(
            'data: {"choices":[{"delta":{"content":"O"}}]}\n\n'
            'data: {"choices":[{"delta":{"content":"K"}}]}\n\n'
            'data: [DONE]\n\n')),
    ])
    chunks = list(ai_stream(CFG, "system", [{"role": "user", "content": "hi"}]))
    assert "".join(chunks) == "OK"
