"""Runtime configuration, read from ``FIREBREAK_*`` environment variables or ``.env``."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FIREBREAK_", env_file=".env", extra="ignore")

    # "offline" runs the built-in rule-based model. Anything else is handed to
    # LangChain's init_chat_model, e.g. "anthropic:claude-opus-5-6".
    model: str = "offline"
    max_tokens: int = 16_000

    # Seconds the offline model waits per call, so its runs are watchable in the UI.
    offline_think_time: float = 0.55

    data_dir: Path = Path(".firebreak")
    max_investigation_rounds: int = 3
    max_fix_attempts: int = 3
    specialist_model_calls: int = 8
    max_active_runs: int = 8


@lru_cache
def get_settings() -> Settings:
    return Settings()
