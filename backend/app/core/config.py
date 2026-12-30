from functools import lru_cache
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, StringConstraints, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AIModel = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$"
    ),
]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: str = "development"
    app_base_url: str = "http://localhost:3000"
    database_url: str = "sqlite+pysqlite:///./flow_ledger.db"
    secret_key: str = Field(default="development-secret-change-me-please")
    bootstrap_token: str = "development-bootstrap-token"
    base_currency: str = "CNY"
    currency_limit: int = 5
    fx_sync_time: str = "08:00"
    timezone: str = "Asia/Tokyo"
    backup_dir: str = "./backups"
    log_dir: str | None = None
    ai_provider: Literal["gemini", "openai"] = "gemini"
    ai_api_key: SecretStr = SecretStr("")
    ocr_model: AIModel = "gemini-3.8-flash"
    voice_correction_model: AIModel = "gemini-3.8-flash"
    receipt_timeout_seconds: float = Field(default=90, ge=1, le=180)
    receipt_requests_per_minute: int = Field(default=6, ge=1, le=30)
    auth_mode: Literal["local", "hybrid", "oidc"] = "local"
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: SecretStr = SecretStr("")
    oidc_redirect_uri: str = ""
    oidc_scopes: str = "openid profile email"
    oidc_provider_name: str = "Pocket ID"
    oidc_timeout_seconds: float = Field(default=10.0, ge=1, le=30)

    @property
    def oidc_enabled(self) -> bool:
        return self.auth_mode in ("hybrid", "oidc")

    @property
    def password_login_enabled(self) -> bool:
        return self.auth_mode in ("local", "hybrid")

    @model_validator(mode="after")
    def reject_unsafe_production_secrets(self) -> "Settings":
        if self.app_env.casefold() != "production":
            return self
        unsafe_markers = ("development", "replace-with", "change-me")
        secret_is_unsafe = len(self.secret_key) < 32 or any(
            marker in self.secret_key.casefold() for marker in unsafe_markers
        )
        token_is_unsafe = len(self.bootstrap_token) < 24 or any(
            marker in self.bootstrap_token.casefold() for marker in unsafe_markers
        )
        if secret_is_unsafe:
            raise ValueError(
                "production SECRET_KEY must be a random value of at least 32 characters"
            )
        if token_is_unsafe:
            raise ValueError(
                "production BOOTSTRAP_TOKEN must be a random value of at least 24 characters"
            )
        return self

    @model_validator(mode="after")
    def validate_oidc_settings(self) -> "Settings":
        self.oidc_issuer = self.oidc_issuer.strip().rstrip("/")
        self.oidc_client_id = self.oidc_client_id.strip()
        self.oidc_redirect_uri = self.oidc_redirect_uri.strip()
        self.oidc_provider_name = self.oidc_provider_name.strip() or "Pocket ID"
        self.oidc_scopes = " ".join(self.oidc_scopes.split()) or "openid profile email"

        if not self.oidc_enabled:
            return self

        if not self.oidc_issuer:
            raise ValueError("OIDC_ISSUER is required when AUTH_MODE enables OIDC")
        if not self.oidc_client_id:
            raise ValueError("OIDC_CLIENT_ID is required when AUTH_MODE enables OIDC")
        if not self.oidc_client_secret.get_secret_value().strip():
            raise ValueError("OIDC_CLIENT_SECRET is required when AUTH_MODE enables OIDC")

        is_prod = self.app_env.casefold() == "production"
        allowed_schemes = ("https",) if is_prod else ("http", "https")

        parsed_issuer = urlsplit(self.oidc_issuer)
        if (
            parsed_issuer.scheme not in allowed_schemes
            or not parsed_issuer.netloc
            or parsed_issuer.query
            or parsed_issuer.fragment
        ):
            raise ValueError("OIDC_ISSUER must be a valid HTTP(S) URL without query or fragment")

        if not self.oidc_redirect_uri:
            self.oidc_redirect_uri = f"{self.app_base_url.rstrip('/')}/api/v1/auth/oidc/callback"

        parsed_redirect = urlsplit(self.oidc_redirect_uri)
        if (
            parsed_redirect.scheme not in allowed_schemes
            or not parsed_redirect.netloc
            or parsed_redirect.query
            or parsed_redirect.fragment
        ):
            raise ValueError(
                "OIDC_REDIRECT_URI must be an exact HTTP(S) URL without query or fragment"
            )

        if "openid" not in self.oidc_scopes.split():
            raise ValueError("OIDC_SCOPES must include 'openid'")

        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
