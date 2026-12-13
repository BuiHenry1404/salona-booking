"""Giới hạn LLM (A-04): timeout mỗi lần gọi, retry chỉ cho lỗi tạm thời.

Cấu hình `llm.build_chat_model`/`model_kwargs`, và bộ lọc `is_transient` mà
`ModelRetryMiddleware` của gói `salon` dùng (agent con và Orchestrator,
`app/agents/salon/subagents/dispatch.py`). Test lượt đầu-cuối (timeout, trần)
nằm ở `tests/salon/turn/test_run.py`.
"""
import asyncio

import pytest

from app.agents import llm
from app.agents.salon.subagents.dispatch import (
    extract_content_filter_info,
    is_content_filter,
    is_transient,
)
from app.core.config import settings


@pytest.fixture
def azure(monkeypatch):
    from pydantic import SecretStr
    monkeypatch.setattr(settings, "llm_provider", "azure")
    monkeypatch.setattr(settings, "azure_openai_api_key", SecretStr("khoa-gia"))
    monkeypatch.setattr(settings, "azure_openai_endpoint", "https://gia.openai.azure.com")


def test_chat_model_has_a_timeout_and_no_sdk_retries(azure):
    model = llm.build_chat_model(tags=["respond"], max_retries=0)
    assert model.request_timeout == llm.LLM_TIMEOUT_SECONDS == 20
    assert model.max_retries == 0


def test_reasoning_effort_drops_temperature():
    """Azure trả 400 nếu gửi `temperature` khác mặc định cùng `reasoning_effort`."""
    kw = llm.model_kwargs(temperature=0.0, streaming=False, timeout=8, max_retries=1,
                          reasoning_effort="low")
    assert kw["reasoning_effort"] == "low" and "temperature" not in kw


def test_without_reasoning_temperature_is_kept():
    kw = llm.model_kwargs(temperature=0.2, streaming=True, timeout=20, max_retries=0,
                          reasoning_effort=None)
    assert kw["temperature"] == 0.2 and "reasoning_effort" not in kw


def test_other_callers_keep_the_sdk_retries(azure):
    """F11: chỉ model agent (có `ModelRetryMiddleware` bọc) tắt retry SDK;
    orchestrator/rewrite/phrase/timeparse giữ mặc định của SDK như A."""
    model = llm.build_chat_model(tags=["supervisor"])
    assert model.request_timeout == llm.LLM_TIMEOUT_SECONDS
    assert model.max_retries is None
    assert model.root_async_client.max_retries == 2          # mặc định openai SDK


def api_error(status, message="azure"):
    """Lỗi openai SDK thật (cần httpx.Response) — retry chỉ nhận lỗi tạm thời."""
    import httpx
    import openai
    request = httpx.Request("POST", "https://gia.openai.azure.com/chat")
    if status == "timeout":
        return openai.APITimeoutError(request=request)
    if status == "connection":
        return openai.APIConnectionError(request=request)
    response = httpx.Response(status, request=request)
    classes = {400: openai.BadRequestError, 401: openai.AuthenticationError,
               403: openai.PermissionDeniedError, 404: openai.NotFoundError,
               429: openai.RateLimitError, 500: openai.InternalServerError}
    cls = classes.get(status, openai.APIStatusError)
    return cls(message, response=response, body=None)


@pytest.mark.parametrize("status", ["timeout", "connection", 429, 500, 502, 503])
def test_transient_errors_are_retried(status):
    assert is_transient(api_error(status))


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_deterministic_errors_are_not_retried(status):
    assert not is_transient(api_error(status))


def test_content_filter_and_unknown_errors_are_not_retried():
    assert not is_transient(api_error(400, "content_filter: ResponsibleAIPolicyViolation"))
    assert not is_transient(RuntimeError("lỗi lập trình"))
    assert not is_transient(ValueError("context length"))


def test_plain_timeouts_are_transient():
    import httpx
    assert is_transient(asyncio.TimeoutError())
    assert is_transient(httpx.ReadTimeout("chậm"))
    assert is_transient(httpx.ConnectError("mất mạng"))


async def test_shared_async_http_client_reuses_pool_and_preserves_per_model_timeout(azure):
    m1 = llm.build_chat_model(tags=["orchestrate"], streaming=False, timeout=20, max_retries=0)
    m2 = llm.build_chat_model(tags=["verifier"], streaming=False, timeout=8, max_retries=0)
    shared = m1.root_async_client._client
    assert shared is m2.root_async_client._client
    assert m1.request_timeout == 20.0
    assert m2.request_timeout == 8.0
    assert not shared.is_closed

    await llm.close_http_clients()
    assert shared.is_closed

    m3 = llm.build_chat_model(tags=["orchestrate"], streaming=False, timeout=20, max_retries=0)
    assert m3.root_async_client._client is not shared
    assert not m3.root_async_client._client.is_closed
    await llm.close_http_clients()


def test_model_kwargs_passes_stream_usage_when_specified():
    kw = llm.model_kwargs(0.0, True, 20, 0, "medium", stream_usage=True)
    assert kw["streaming"] is True
    assert kw["stream_usage"] is True
    assert "temperature" not in kw

    kw_false = llm.model_kwargs(0.0, True, 20, 0, None, stream_usage=False)
    assert kw_false["stream_usage"] is False

    kw_default = llm.model_kwargs(0.0, False, 20, 0, None)
    assert "stream_usage" not in kw_default


def test_salon_azure_convert_chunk_handles_empty_choices_and_content_filter_statelessly():
    from langchain_core.messages import AIMessageChunk

    model = llm._SalonAzureChatOpenAI(
        azure_endpoint="https://gia.openai.azure.com",
        api_key="khoa-gia",
        azure_deployment="dep",
        api_version="2024-10-21",
        streaming=True,
        stream_usage=True,
    )
    before_dict = dict(model.__dict__)
    before_extra = dict(model.__pydantic_extra__ or {})

    # 1. Chunk 0 with choices=[] and prompt_filter_results -> valid ChatGenerationChunk (no IndexError).
    c0 = model._convert_chunk_to_generation_chunk(
        {
            "id": "chatcmpl-1",
            "choices": [],
            "prompt_filter_results": [
                {"prompt_index": 0, "content_filter_results": {"hate": {"filtered": False, "severity": "safe"}}}
            ],
        },
        AIMessageChunk,
        None,
    )
    assert c0 is not None
    assert c0.message.content == ""

    # 2. Final stream_usage chunk with choices=[] and usage -> usage_metadata populated (no IndexError).
    usage_chunk = model._convert_chunk_to_generation_chunk(
        {
            "id": "chatcmpl-1",
            "choices": [],
            "usage": {"prompt_tokens": 14, "completion_tokens": 6, "total_tokens": 20},
        },
        AIMessageChunk,
        None,
    )
    assert usage_chunk is not None
    assert usage_chunk.message.usage_metadata is not None
    assert usage_chunk.message.usage_metadata["input_tokens"] == 14
    assert usage_chunk.message.usage_metadata["output_tokens"] == 6
    assert usage_chunk.message.usage_metadata["total_tokens"] == 20

    # Normal text delta chunk passes through cleanly.
    text_chunk = model._convert_chunk_to_generation_chunk(
        {"id": "chatcmpl-1", "choices": [{"index": 0, "delta": {"role": "assistant", "content": "Dạ "}, "finish_reason": None}]},
        AIMessageChunk,
        None,
    )
    assert text_chunk is not None and text_chunk.message.content == "Dạ "

    # Benign delta=None without content_filter passes through as None.
    assert model._convert_chunk_to_generation_chunk(
        {"id": "chatcmpl-1", "choices": [{"index": 0, "delta": None, "finish_reason": None}]},
        AIMessageChunk,
        None,
    ) is None

    # 3. Completion-filter chunk with delta=None -> raises ValueError with metadata and zero state on self.
    prompt_filters = [{"prompt_index": 0, "content_filter_results": {"hate": {"filtered": False}}}]
    with pytest.raises(ValueError, match="Azure has not provided the response due to a content filter") as exc_info:
        model._convert_chunk_to_generation_chunk(
            {
                "id": "chatcmpl-1",
                "prompt_filter_results": prompt_filters,
                "choices": [
                    {
                        "index": 0,
                        "delta": None,
                        "finish_reason": "content_filter",
                        "content_filter_results": {"hate": {"filtered": True}},
                    }
                ],
            },
            AIMessageChunk,
            None,
        )

    meta = getattr(exc_info.value, "_salon_response_metadata", None)
    assert meta == {
        "finish_reason": "content_filter",
        "content_filter_results": {"hate": {"filtered": True}},
        "prompt_filter_results": prompt_filters,
    }
    assert is_content_filter(exc_info.value)
    info = extract_content_filter_info(exc_info.value)
    assert info.stage == "completion" and info.triggers == ("hate",) and info.harm is True
    assert dict(model.__dict__) == before_dict
    assert dict(model.__pydantic_extra__ or {}) == before_extra

    # Subsequent turn on the same singleton processes normal chunks without leaked filter state.
    after_chunk = model._convert_chunk_to_generation_chunk(
        {"id": "chatcmpl-2", "choices": [{"index": 0, "delta": {"content": "Chào chị"}, "finish_reason": None}]},
        AIMessageChunk,
        None,
    )
    assert after_chunk is not None and after_chunk.message.content == "Chào chị"
    assert dict(model.__dict__) == before_dict


async def test_build_orchestrator_enables_streaming_and_stream_usage(monkeypatch, test_db, azure):
    from app.agents.salon.orchestrator import agent as agent_module

    calls: list[dict] = []
    built_models = []
    real_build = llm.build_chat_model

    def spy_build_chat_model(**kwargs):
        calls.append(kwargs)
        model = real_build(**kwargs)
        built_models.append(model)
        return model

    monkeypatch.setattr(agent_module, "build_chat_model", spy_build_chat_model)
    try:
        compiled = agent_module.build_orchestrator(test_db)
        assert compiled is not None
        assert len(calls) == 1
        assert calls[0]["tags"] == ["orchestrate"]
        assert calls[0]["streaming"] is True
        assert calls[0]["stream_usage"] is True
        assert calls[0]["max_retries"] == 0
        assert calls[0]["reasoning_effort"] == "medium"
        assert built_models[0].streaming is True
        assert built_models[0].stream_usage is True
    finally:
        await llm.close_http_clients()
