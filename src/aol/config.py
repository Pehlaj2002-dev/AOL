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

    aol_user_agent: str = "AOL-ResearchBot/1.0"
    aol_enable_render: bool = False
    aol_log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
