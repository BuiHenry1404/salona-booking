import asyncio
import weakref
from typing import Literal, Optional

import httpx
from langchain_openai import AzureChatOpenAI, ChatOpenAI

from app.core.config import settings

SUPPORTED_CHAT_PROVIDERS = ("azure", "openai", "openai_compatible")

# Default per-call HTTP timeout (A-04); callers like the verifier can pass a shorter value.
LLM_TIMEOUT_SECONDS = 20

_AZURE_CONTENT_FILTER_MSG = (
    "Azure has not provided the response due to a content filter being triggered"
)

# Per-event-loop keep-alive pool shared across orchestrator, subagents, verifier, summary, and memory
# so subagent/verifier calls reuse warm TCP+TLS sockets instead of handshaking per invocation.
_ASYNC_HTTP_CLIENTS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient] = (
    weakref.WeakKeyDictionary()
)


def _shared_async_http_client() -> Optional[httpx.AsyncClient]:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    client = _ASYNC_HTTP_CLIENTS.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            limits=httpx.Limits(
                max_connections=32,
                max_keepalive_connections=16,
                keepalive_expiry=60.0,
            ),
        )
        _ASYNC_HTTP_CLIENTS[loop] = client
    return client


async def close_http_clients() -> None:
    """Close the shared async HTTP client for the current event loop (called on shutdown)."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    client = _ASYNC_HTTP_CLIENTS.pop(loop, None)
    if client is not None and not client.is_closed:
        await client.aclose()


def _raise_if_content_filter(raw: dict) -> None:
    """Raise ValueError with preserved Azure filter metadata when a choice was filtered."""
    nested = raw.get("chunk")
    nested_dict = nested if isinstance(nested, dict) else {}
    choices = raw.get("choices") or nested_dict.get("choices") or ()
    prompt_filter_results = raw.get("prompt_filter_results")
    if prompt_filter_results is None:
        prompt_filter_results = nested_dict.get("prompt_filter_results")
    for choice in choices:
        if isinstance(choice, dict) and choice.get("finish_reason") == "content_filter":
            exc = ValueError(_AZURE_CONTENT_FILTER_MSG)
            exc._salon_response_metadata = {  # type: ignore[attr-defined]
                "finish_reason": "content_filter",
                "content_filter_results": choice.get("content_filter_results"),
                "prompt_filter_results": prompt_filter_results,
            }
            raise exc


class _SalonAzureChatOpenAI(AzureChatOpenAI):
    """Preserve Azure `content_filter_results` before langchain_openai raises ValueError.

    Stateless across invocations so a process-shared singleton can serve concurrent turns.
    """

    def _create_chat_result(self, response, generation_info=None):
        if isinstance(response, dict):
            raw = response
        elif hasattr(response, "model_dump"):
            raw = response.model_dump(warnings=False)
        else:
            raw = None
        if isinstance(raw, dict):
            _raise_if_content_filter(raw)
        return super()._create_chat_result(response, generation_info)

    def _convert_chunk_to_generation_chunk(
        self,
        chunk: dict,
        default_chunk_class: type,
        base_generation_info: Optional[dict],
    ):
        # Inspect before super(): Azure sends delta=None on filtered chunks (which super()
        # drops as None) and empty choices on chunk 0 / final stream_usage chunks.
        if isinstance(chunk, dict):
            _raise_if_content_filter(chunk)
        return super()._convert_chunk_to_generation_chunk(
            chunk, default_chunk_class, base_generation_info
        )


def model_kwargs(
    temperature: float,
    streaming: bool,
    timeout: float,
    max_retries: Optional[int],
    reasoning_effort: Optional[Literal["none", "low", "medium", "high"]],
    stream_usage: Optional[bool] = None,
) -> dict:
    """Shared kwargs across providers. Drops `temperature` when `reasoning_effort` is set
    because Azure gpt-5.4-mini returns HTTP 400 if both are sent together."""
    kwargs: dict = {"streaming": streaming, "timeout": timeout}
    if stream_usage is not None:
        kwargs["stream_usage"] = stream_usage
    if max_retries is not None:
        kwargs["max_retries"] = max_retries
    if reasoning_effort is not None:
        kwargs["reasoning_effort"] = reasoning_effort
    else:
        kwargs["temperature"] = temperature
    return kwargs


def build_chat_model(
    tags: Optional[list[str]] = None,
    temperature: float = 0.0,
    streaming: bool = True,
    timeout: float = LLM_TIMEOUT_SECONDS,
    max_retries: Optional[int] = None,
    reasoning_effort: Optional[Literal["none", "low", "medium", "high"]] = None,
    stream_usage: Optional[bool] = None,
):
    """Build a chat model according to `LLM_PROVIDER` (azure, openai, openai_compatible).

    Subagent, summary, and memory callers pass `streaming=False`; the Orchestrator
    passes `streaming=True, stream_usage=True`. Agent callers pass `max_retries=0`
    so `ModelRetryMiddleware` owns transient retries within turn budgets.
    Missing configuration raises `RuntimeError` naming only the missing env vars (never secrets).
    """
    provider = settings.llm_provider
    kw = model_kwargs(
        temperature,
        streaming,
        timeout,
        max_retries,
        reasoning_effort,
        stream_usage=stream_usage,
    )
    http_async_client = _shared_async_http_client()
    if http_async_client is not None:
        kw["http_async_client"] = http_async_client

    if provider == "azure":
        missing = [
            name for name, value in (
                ("AZURE_OPENAI_API_KEY", settings.azure_openai_api_key),
                ("AZURE_OPENAI_ENDPOINT", settings.azure_openai_endpoint),
            ) if not value
        ]
        if missing:
            raise RuntimeError(f"Thiếu {', '.join(missing)} cho provider azure")

        return _SalonAzureChatOpenAI(
            azure_endpoint=settings.azure_openai_endpoint,
            api_key=settings.azure_openai_api_key.get_secret_value(),
            azure_deployment=settings.azure_openai_deployment or settings.azure_openai_model,
            api_version=settings.azure_openai_api_version,
            tags=tags or [],
            **kw,
        )

    if provider in ("openai_compatible", "openai"):
        if provider == "openai_compatible":
            checks = (
                ("OPENAI_COMPATIBLE_BASE_URL", settings.openai_compatible_base_url),
                ("OPENAI_COMPATIBLE_API_KEY", settings.openai_compatible_api_key),
                ("OPENAI_COMPATIBLE_MODEL", settings.openai_compatible_model),
            )
            base_url = settings.openai_compatible_base_url
            api_key = settings.openai_compatible_api_key
            model = settings.openai_compatible_model
        else:
            checks = (
                ("OPENAI_API_KEY", settings.openai_api_key),
                ("OPENAI_MODEL", settings.openai_model),
            )
            base_url = None
            api_key = settings.openai_api_key
            model = settings.openai_model

        missing = [name for name, value in checks if not value]
        if missing:
            raise RuntimeError(f"Thiếu {', '.join(missing)} cho provider {provider}")

        return ChatOpenAI(
            model=model,
            api_key=api_key.get_secret_value(),
            base_url=base_url,
            tags=tags or [],
            **kw,
        )

    raise RuntimeError(
        f"Provider '{provider}' chưa được hỗ trợ ở luồng chat. "
        f"Hỗ trợ: {', '.join(SUPPORTED_CHAT_PROVIDERS)}"
    )
