"""Application configuration via environment variables with Pydantic Settings."""

from __future__ import annotations

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """All config is pulled from environment or .env file."""

    # Auth
    api_key: str = "change-me-to-a-secure-key"

    # Ollama
    ollama_url: str = "http://localhost:11434"
    default_model: str = "qwen3:8b"

    # Queue
    max_queue_size: int = 5
    job_timeout: int = 300  # seconds

    # Resource thresholds (M1 16GB optimized)
    memory_pressure_threshold: float = 80.0  # percent used
    thermal_throttle_enabled: bool = True

    # Server
    host: str = "0.0.0.0"
    port: int = 8000

    # Database
    db_path: str = "locallmq.db"

    model_config = {
        "env_prefix": "LOCALLMQ_",
        "env_file": ".env",
        "env_file_encoding": "utf-8",
    }


settings = Settings()
