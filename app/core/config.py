from pydantic import field_validator, Field, AliasChoices
from pydantic_settings import BaseSettings, SettingsConfigDict, PydanticBaseSettingsSource
from typing import Type, Tuple


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: Type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> Tuple[PydanticBaseSettingsSource, ...]:
        # OS env vars take priority (Docker/HuggingFace platform vars), then .env file as fallback
        return (init_settings, env_settings, dotenv_settings, file_secret_settings)

    supabase_url: str
    supabase_service_role_key: str
    telegram_webhook_secret: str = Field(
        ...,
        validation_alias=AliasChoices(
            "TELEGRAM_WEBHOOK_SECRET",
            "BACKEND_SECRET",
            "telegram_webhook_secret",
            "backend_secret",
        ),
    )
    groq_api_key: str
    groq_model: str
    environment: str = "development"
    sqlalchemy_database_url: str
    cors_allow_origins: list[str] = ["*"]

    rate_limit_requests: int = 60
    rate_limit_window_seconds: int = 60

    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_DB: int = 0
    REDIS_PASSWORD: str | None = None

    EXAM_GRACE_PERIOD_SECONDS: int = 600
    DEFAULT_EXAM_TTL_SECONDS: int = 7200
    DEFAULT_PRACTICE_TTL_SECONDS: int = 86400
    DEFAULT_QUIZ_TTL_SECONDS: int = 1800
    DEFAULT_QUIZ_QUESTION_COUNT: int = 5

    # Prices in Birr, set in .env (must match the bot's values).
    # PRO unlocks all features; the dual fee unlocks a second department for PRO users.
    PRO_PRICE_BIRR: int
    DUAL_DEPT_PRICE_BIRR: int
    # Payment receipt upload guards (protect storage and the server from upload spam)
    PAYMENT_MAX_UPLOAD_BYTES: int = 5 * 1024 * 1024
    PAYMENT_MAX_SUBMISSIONS_PER_DAY: int = 5
    DEFAULT_COMPLETED_SESSION_TTL_SECONDS: int = 3600

    QTOKEN_TTL_SECONDS: int = 300

    admin_jwt_secret: str
    admin_jwt_algorithm: str = "HS256"
    admin_jwt_ttl_minutes: int = 60

    
    superadmin_email: str
    superadmin_password: str

    telegram_bot_token: str | None = None  # Used for sending admin notifications to users
    # If set, notifications are relayed through the bot (e.g. https://<bot>/internal/notify)
    # instead of calling api.telegram.org directly — needed on Hugging Face, which blocks Telegram.
    bot_notify_url: str | None = None

    # Admin "System Health" page. Free-plan limits it compares usage against, and optional
    # API keys for the hosting providers (each card says what it needs when one is missing).
    supabase_db_limit_mb: int = 500
    supabase_storage_limit_mb: int = 1024
    render_free_hours: int = 750
    render_api_key: str | None = None
    upstash_email: str | None = None
    upstash_api_key: str | None = None
    upstash_free_monthly_commands: int = 500_000

    @property
    def telegram_bot_id(self) -> int | None:
        """Numeric id of this backend's bot (the part of TELEGRAM_BOT_TOKEN before ':')."""
        token = (self.telegram_bot_token or "").strip()
        bot_id = token.split(":", 1)[0]
        return int(bot_id) if bot_id.isdigit() else None

    @field_validator("bot_notify_url")
    @classmethod
    def _normalize_bot_notify_url(cls, v: str | None) -> str | None:
        """Accepts the URL pasted without https:// (or with quotes/spaces) instead of failing every call."""
        if v is None:
            return None
        v = v.strip().strip("'\"").strip()
        if not v:
            return None
        if not v.lower().startswith(("http://", "https://")):
            v = "https://" + v.lstrip("/")
        return v.rstrip("/")

    @field_validator("telegram_webhook_secret", "admin_jwt_secret")
    @classmethod
    def _require_strong_secret(cls, v: str) -> str:
        if not v or len(v.strip()) < 16:
            raise ValueError('secret is too short (minimum 16 characters required)')
        return v

settings = Settings()