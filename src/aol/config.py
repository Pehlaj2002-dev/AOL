"""Settings loaded from the environment (.env in development)."""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    openrouter_api_key: SecretStr = SecretStr("")
    aol_model_cheap: str = ""
    aol_model_agent: str = ""
    aol_model_strong: str = ""
    aol_model_fallback: str = ""

    aol_search_provider: Literal["tavily", "brave"] = "tavily"
    aol_search_page_text: bool = True  # ask the provider for each result's full page text (ADR 0006)
    tavily_api_key: SecretStr = SecretStr("")
    brave_api_key: SecretStr = SecretStr("")

    database_url: SecretStr = SecretStr("")

    # ---- Caps (ADR 0008). Models run locally (Ollama), so there are no dollar caps. ----
    # Per job, by depth: agent rounds, pages fetched, searches.
    aol_quick_rounds: int = 4
    aol_quick_pages: int = 12
    aol_quick_searches: int = 8
    aol_standard_rounds: int = 8
    aol_standard_pages: int = 30
    aol_standard_searches: int = 20
    aol_deep_rounds: int = 14
    aol_deep_pages: int = 70
    aol_deep_searches: int = 40
    # Across all jobs and `aol tool call`, counted in Postgres (usage_log): Tavily's free plan is
    # 1,000 searches a month, so searches are capped per day.
    aol_daily_searches: int = 60  # 14 days x 60 = 840, inside Tavily's free 1,000 a month
    # Model call limits: keep local model calls short (used by the model adapter and extract_facts, day 3).
    aol_max_output_tokens: int = 2000
    aol_extract_max_input_tokens: int = 6000  # page text is cut to this before extract_facts

    aol_user_agent: str = "AOL-ResearchBot/1.0"
    aol_enable_render: bool = False
    aol_log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
