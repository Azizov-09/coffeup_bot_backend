from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    environment: Literal["development", "test", "production"] = "development"
    database_url: str = "postgresql+asyncpg://coffeeup@127.0.0.1:55432/coffeeup_dev"
    test_database_url: str = ""
    migration_database_url: str = ""
    app_database_password: SecretStr | None = None
    cookie_secure: bool = False
    allowed_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    bot_token: str = ""
    tesseract_cmd: str = ""
    storage_path: Path = Path("storage/private")
    session_hours: int = Field(default=12, ge=1, le=168)
    login_attempts: int = Field(default=5, ge=1, le=20)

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
