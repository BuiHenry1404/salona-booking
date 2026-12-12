from typing import Literal, Optional

from langchain_openai import AzureChatOpenAI, ChatOpenAI

from app.core.config import settings

SUPPORTED_CHAT_PROVIDERS = ("azure", "openai", "openai_compatible")

# Trần mỗi lần gọi LLM (A-04: A không có, Azure treo là lượt treo theo). Các
# node có `wait_for` 8 giây riêng (rewrite, phrase, analyze, timeparse — bẫy
# #10) vẫn giữ trần của mình; con số này là lưới cuối cho mọi lần gọi.
LLM_TIMEOUT_SECONDS = 20

_AZURE_CONTENT_FILTER_MSG = (
    "Azure has not provided the response due to a content filter being triggered"
)


class _SalonAzureChatOpenAI(AzureChatOpenAI):
    """Preserve Azure `content_filter_results` before langchain_openai raises ValueError."""

    def _create_chat_result(self, response, generation_info=None):
        if isinstance(response, dict):
            raw = response
        elif hasattr(response, "model_dump"):
            raw = response.model_dump(warnings=False)
        else:
            raw = None
        if isinstance(raw, dict):
            for choice in raw.get("choices") or ():
                if isinstance(choice, dict) and choice.get("finish_reason") == "content_filter":
                    exc = ValueError(_AZURE_CONTENT_FILTER_MSG)
                    exc._salon_response_metadata = {  # type: ignore[attr-defined]
                        "finish_reason": "content_filter",
                        "content_filter_results": choice.get("content_filter_results"),
                        "prompt_filter_results": raw.get("prompt_filter_results"),
                    }
                    raise exc
        return super()._create_chat_result(response, generation_info)


def _missing(names: list[str]) -> str:
    return ", ".join(names)


def _limits(timeout: float, max_retries: Optional[int]) -> dict:
    limits = {"timeout": timeout}
    if max_retries is not None:
        limits["max_retries"] = max_retries
    return limits


def model_kwargs(temperature: float, streaming: bool, timeout: float,
                 max_retries: Optional[int],
                 reasoning_effort: Optional[Literal["none", "low", "medium", "high"]]) -> dict:
    """Kwargs chung cho mọi provider. Bật `reasoning_effort` thì BỎ `temperature`:
    deployment gpt-5.4-mini trả 400 nếu gửi cả hai cùng lúc."""
    kwargs: dict = {"streaming": streaming, **_limits(timeout, max_retries)}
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
):
    """Model cho một node cụ thể, theo `LLM_PROVIDER` trong .env.

    `tags` là thứ cho phép lọc sự kiện stream: chỉ node respond được gắn
    tag "respond", và chỉ token mang tag đó mới được đẩy ra màn hình khách.
    Không có tags thì token JSON định tuyến của supervisor sẽ chạy ngang màn hình.

    `streaming=False` dành cho những lượt gọi sinh JSON chứ không sinh câu trả
    lời — parser thời gian ở task 4b là một. Không có gì để hiện dần cho khách xem.

    `max_retries=None` giữ retry mặc định của SDK (như A) cho rewrite,
    phrase, timeparse, analyze — cả bốn bọc `wait_for` 8 giây nên retry SDK
    không kéo dài được bước. Supervisor truyền 1 và cũng bọc `wait_for` 8 giây
    (review M4 I-1). Model agent truyền 0: ở đó
    `ModelRetryMiddleware` thử lại đúng một lần — SDK thử thêm nữa là nhân số
    lần gọi lên và vượt trần thời gian lượt (F11).

    `reasoning_effort` bật reasoning cho deployment gpt-5.4-mini (các bộ phân
    loại: supervisor, analyze, timeparse). Có giá trị thì KHÔNG gửi
    `temperature` — Azure trả 400 nếu gửi cả hai.

    Thiếu cấu hình thì ném lỗi nêu đúng TÊN BIẾN còn thiếu — không bao giờ kèm
    giá trị secret.
    """
    provider = settings.llm_provider
    kw = model_kwargs(temperature, streaming, timeout, max_retries, reasoning_effort)

    if provider == "azure":
        missing = [
            name for name, value in (
                ("AZURE_OPENAI_API_KEY", settings.azure_openai_api_key),
                ("AZURE_OPENAI_ENDPOINT", settings.azure_openai_endpoint),
            ) if not value
        ]
        if missing:
            raise RuntimeError(f"Thiếu {_missing(missing)} cho provider azure")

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
            raise RuntimeError(f"Thiếu {_missing(missing)} cho provider {provider}")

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
