import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import make_url

SSLMODE_TO_ASYNCPG = {
    "disable": "disable",
    "allow": "allow",
    "prefer": "prefer",
    "require": "require",
    "verify-ca": "verify-ca",
    "verify-full": "verify-full",
}


def normalize_postgres_url(value: str) -> str:
    """Convert standard Postgres URLs and sslmode query params for SQLAlchemy asyncpg."""
    if not value:
        return value
    url = make_url(value)
    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+asyncpg")
    if "sslmode" in url.query and "ssl" not in url.query:
        query = dict(url.query)
        mode = str(query.pop("sslmode")).lower()
        if mode in SSLMODE_TO_ASYNCPG:
            query["ssl"] = SSLMODE_TO_ASYNCPG[mode]
        url = url.set(query=query)
    return url.render_as_string(hide_password=False)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)
    environment: Literal["development", "test", "production"] = "development"
    database_url: str = "postgresql+asyncpg://coffeeup@127.0.0.1:55432/coffeeup_dev"
    test_database_url: str = ""
    migration_database_url: str = ""
    app_database_password: SecretStr | None = None
    cookie_secure: bool = False
    allowed_origins: Annotated[list[str], NoDecode] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    bot_token: str = ""
    public_frontend_url: str = ""
    seed_real_catalog: bool = False
    tesseract_cmd: str = ""
    storage_path: Path = Path("storage/private")
    session_hours: int = Field(default=12, ge=1, le=168)
    login_attempts: int = Field(default=5, ge=1, le=20)

    @field_validator("database_url", "migration_database_url", "test_database_url", mode="before")
    @classmethod
    def postgres_driver(cls, value: str) -> str:
        if isinstance(value, str):
            return normalize_postgres_url(value)
        return value

    @field_validator("allowed_origins", mode="before")
    @classmethod
    def parse_origins(cls, value: Any) -> Any:
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return []
            if text.startswith("["):
                return json.loads(text)
            return [item.strip() for item in text.split(",") if item.strip()]
        return value

    @model_validator(mode="after")
    def production_security(self) -> "Settings":
        if self.environment == "production" and not self.cookie_secure:
            raise ValueError("Production requires COOKIE_SECURE=true")
        if not self.database_url.startswith("postgresql+asyncpg://"):
            raise ValueError("PostgreSQL asyncpg database is required")
        return self


@lru_cache
def settings() -> Settings:
    return Settings()
