from typing import List, Optional, Union

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    PROJECT_NAME: str = "QuantCopilot AI"
    VERSION: str = "1.0.0"
    API_V1_STR: str = "/api/v1"
    ENVIRONMENT: str = "development"
    DATA_STRICT_MODE: bool = False
    AUTH_REQUIRED: bool = False
    SECRET_KEY: str = "dev-only-insecure-secret-change-in-prod"

    POSTGRES_USER: str = "postgres"
    POSTGRES_PASSWORD: str = "postgres"
    POSTGRES_SERVER: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_DB: str = "quantcopilot"
    REDIS_URL: str = "redis://localhost:6379/0"
    CORS_ORIGINS: List[str] = [
        "http://localhost:3000",
        "http://localhost:8000",
        "http://localhost:8080",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:8000",
        "http://127.0.0.1:8080",
    ]

    # Stateless gateway -> ML worker RPC. When unset the gateway falls back to
    # in-process engines (single-process dev) if the optional ML packages exist.
    ML_WORKER_URL: Optional[str] = None
    ML_WORKER_TIMEOUT_SECS: float = 10.0

    GNN_MODEL_HIDDEN_DIM: int = 64
    GNN_ATTENTION_HEADS: int = 8
    GNN_LAYERS: int = 3

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors_origins(cls, v: Union[str, List[str]]) -> List[str]:
        if isinstance(v, str):
            return [origin.strip() for origin in v.split(",") if origin.strip()]
        return v

    @property
    def DATABASE_URL(self) -> str:
        return (
            f"postgresql://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
            f"@{self.POSTGRES_SERVER}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )

    def validate_production_settings(self) -> None:
        """Fail fast in production/staging when insecure defaults remain configured."""
        env = self.ENVIRONMENT.lower()
        if env in ("production", "staging"):
            if self.POSTGRES_PASSWORD == "postgres":
                raise RuntimeError("Insecure default POSTGRES_PASSWORD is not allowed outside development.")
            if "insecure" in self.SECRET_KEY or len(self.SECRET_KEY) < 32:
                raise RuntimeError("SECRET_KEY must be set to >=32 random chars outside development.")
            if not self.AUTH_REQUIRED:
                raise RuntimeError("AUTH_REQUIRED must be true in production/staging.")
            if not self.ML_WORKER_URL:
                raise RuntimeError("ML_WORKER_URL must point at the ML worker in production/staging.")
        if env == "production":
            if not self.DATA_STRICT_MODE:
                raise RuntimeError("DATA_STRICT_MODE must be true in production; synthesized fallback data is forbidden.")
        if env == "production" and "*" in self.CORS_ORIGINS:
            raise RuntimeError("Wildcard CORS_ORIGINS='*' is forbidden in production.")

    model_config = SettingsConfigDict(
        case_sensitive=True,
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings: Settings = Settings()
