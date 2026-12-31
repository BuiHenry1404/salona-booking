from typing import Literal, Optional, Union

from pydantic import AnyUrl, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource

# Chỉ tồn tại trong container (compose mount vào). Máy dev không có thì bỏ qua.
DOCKER_ENV_FILE = "/run/config/env.docker"


class Settings(BaseSettings):
    # Application
    app_name: str
    env: Literal["dev", "stg", "prod"]
    debug: bool

    # Database
    mongo_uri: AnyUrl
    mongo_db_name: str

    # Security
    jwt_secret: SecretStr
    jwt_algorithm: str
    jwt_expire_minutes: int
    refresh_token_days: int
    # Prod chạy HTTPS thì BẮT BUỘC true. Dev chạy HTTP nên phải tắt được,
    # vì trình duyệt không gửi cookie Secure qua http://.
    cookie_secure: bool
    login_max_attempts: int
    login_window_seconds: int

    # CORS
    allowed_origins: Union[str, list[str]]

    # Logging
    log_level: str

    # LLM Configuration
    llm_provider: Literal["openai", "azure", "openai_compatible"]

    # OpenAI-compatible — endpoint bất kỳ nói giao thức OpenAI: gateway tự dựng,
    # nhà cung cấp khác, hoặc gateway chạy local. URL/key/model chỉ đến từ .env,
    # không bao giờ hardcode trong code.
    openai_compatible_base_url: Optional[str] = None
    openai_compatible_api_key: Optional[SecretStr] = None
    openai_compatible_model: Optional[str] = None

    # Azure OpenAI
    azure_openai_api_key: Optional[SecretStr] = None
    azure_openai_endpoint: Optional[str] = None
    azure_openai_deployment: Optional[str] = None
    azure_openai_model: str
    azure_openai_api_version: str

    # OpenAI
    openai_api_key: Optional[SecretStr] = None
    openai_model: str

    # Booking
    booking_slot_minutes: int
    booking_max_per_hour: int

    # Trần chi phí LLM cho chat. CÓ mặc định (khác booking_max_per_hour) vì thêm
    # một biến bắt buộc sẽ làm hỏng mọi .env đang chạy.
    chat_max_per_hour: int = 30

    # Checkpoint của LangGraph (lịch sử model theo thread `<user>:<ngày VN>`)
    # tự xoá sau ngần này ngày. Chỉ là dọn rác: lịch sử model chỉ đọc trong ngày,
    # nhật ký hiển thị nằm ở `conversation_days`, không bị TTL này chạm tới.
    checkpoint_ttl_days: int = 7

    # Orchestrator: timeout (giây) của vòng orchestrate, của một task.
    orch_orchestrate_timeout_seconds: int = 110
    orch_task_timeout_seconds: int = 40
    # Orchestrator: trần số lượt gọi LLM mỗi khách mỗi giờ, và số ngày giữ sổ cái chi phí.
    orch_llm_calls_per_user_per_hour: int = 150
    orch_ledger_ttl_days: int = 7

    # Gói agent mới (app/agents/salon/) — trần theo lượt, tóm tắt
    # hội thoại dài, và bộ nhớ dài hạn (spec §12, giá trị do plan chọn).
    salon_model_calls_per_turn: int = 10
    salon_tool_calls_per_turn: int = 12
    salon_subagent_max_rounds: int = 4
    salon_summary_trigger_tokens: int = 6000
    salon_summary_keep_messages: int = 40
    salon_memory_max_chars: int = 1200
    salon_memory_timeout_seconds: int = 8
    timezone: str

    # SĐT tiệm — hiện lên khi máy chủ hỏng để khách còn gọi được người thật.
    # Bắt buộc có giá trị thật trước khi chạy production.
    shop_phone: str

    # Langfuse — để trống thì tắt trace
    langfuse_public_key: Optional[SecretStr] = None
    langfuse_secret_key: Optional[SecretStr] = None
    langfuse_host: Optional[str] = None

    # Telegram — để trống thì không chạy bot
    telegram_bot_token: Optional[SecretStr] = None
    telegram_admin_chat_ids: str

    # Redis cache danh mục dịch vụ, giờ/trạng thái tiệm, trí nhớ khách và bộ
    # đếm lời gọi AI. Để trống thì đọc trực tiếp Mongo fallback — đường mặc
    # định, không phải chế độ suy giảm.
    redis_url: Optional[str] = None

    @field_validator("allowed_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, v):
        if isinstance(v, str):
            # Split comma-separated string into list
            origins = [origin.strip() for origin in v.split(",") if origin.strip()]
            return origins
        return v if isinstance(v, list) else [str(v)]

    @model_validator(mode="before")
    @classmethod
    def _ignore_retired_session_ttl(cls, values):
        # Existing deployments may still carry this key in their strict dotenv file.
        if isinstance(values, dict):
            return {key: value for key, value in values.items() if key.lower() != "salon_session_ttl_minutes"}
        return values

    @model_validator(mode="after")
    def _validate_production(self):
        validate_production_settings(self)
        return self

    @model_validator(mode="after")
    def _summary_keep_covers_a_turn(self):
        """Ruling R11: `SummarizationMiddleware` giữ `salon_summary_keep_messages`
        message cuối — phải nhiều hơn số message tối đa của một lượt (mỗi tool
        call một AIMessage + một ToolMessage, mỗi lời gọi model một AIMessage,
        câu khách + lời nhắc guard), không thì bản tóm tắt cắt vào lượt đang chạy."""
        turn_max = 2 * self.salon_tool_calls_per_turn + self.salon_model_calls_per_turn + 2
        if self.salon_summary_keep_messages < turn_max:
            raise ValueError(
                f"salon_summary_keep_messages={self.salon_summary_keep_messages} must be >= "
                f"{turn_max} (2*salon_tool_calls_per_turn + salon_model_calls_per_turn + 2)")
        return self

    # File sau thắng file trước: `.env` là gốc, `DOCKER_ENV_FILE` chỉ đè vài
    # khoá khác biệt trong container.
    model_config = {
        "env_file": (".env", DOCKER_ENV_FILE),
        "case_sensitive": False,
        # `ValidationError` của pydantic tự in `input_value` khi validator ném lỗi —
        # tắt để JWT_SECRET/mật khẩu yếu không lọt ra message/log.
        "hide_input_in_errors": True,
    }

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls,
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Chỉ đọc file .env — bỏ qua biến môi trường của shell.

        Mặc định ngược lại: biến môi trường thắng file, nên một biến export sẵn
        từ dự án khác âm thầm đè lên `.env` mà không có lỗi nào để lần ra.

        Đánh đổi: `docker run -e` và biến của CI không đặt được cấu hình nữa;
        chỗ nào cần khác `.env` thì ghi vào `DOCKER_ENV_FILE`.
        """
        return (init_settings, dotenv_settings)


_WEAK_JWT_SECRETS = {"change-me", "changeme", "secret", "dev", "test", "your-secret-key"}


def validate_production_settings(cfg: Settings) -> None:
    """Chặn cấu hình yếu trước khi lên production (spec mục 3).

    `stg` xử sự như `dev` — quyết định của tác giả, đúng phạm vi brief.
    Gom hết vi phạm vào một `ValueError` duy nhất, nêu tên biến chứ không in
    giá trị, để JWT_SECRET/mật khẩu không lọt ra log hay báo lỗi.
    """
    if cfg.env != "prod":
        return

    errors = []

    secret = cfg.jwt_secret.get_secret_value()
    if not secret or len(secret) < 32 or secret.strip().lower() in _WEAK_JWT_SECRETS:
        errors.append("JWT_SECRET rỗng, quá ngắn, hoặc là giá trị mặc định yếu")

    if cfg.cookie_secure is not True:
        errors.append("COOKIE_SECURE phải bật (true) ở production")

    if cfg.debug:
        errors.append("DEBUG phải tắt (false) ở production")

    origins = cfg.allowed_origins
    if not origins or "*" in origins or any(not origin.startswith("https://") for origin in origins):
        errors.append("ALLOWED_ORIGINS phải là danh sách origin https:// cụ thể, không được rỗng hay \"*\"")

    if not cfg.shop_phone.strip():
        errors.append("SHOP_PHONE không được để trống ở production")

    if errors:
        raise ValueError("; ".join(errors))


settings = Settings()
