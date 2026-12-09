"""Settings loaded from the environment (.env in development)."""

import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # ---- Models: both run locally in Ollama (docs/implementation-plan.md, "Models for this sprint") ----
    ollama_url: str = "http://127.0.0.1:11434"
    aol_text_model: str = "qwen3:8b"  # every call that writes text (planner, sub-agents, extract, writer)
    aol_decision_model: str = "autotrust-jev:9b-nvfp4"  # typed decisions (coverage, judge, brief check)
    aol_num_ctx: int = 12288  # fixed model context: Ollama reloads the model when it changes
    aol_embed_model: str = "qwen3-embedding:0.6b"  # memory: facts and lookups (1024-dim vectors)
    aol_min_confidence: float = 0.6  # a Jev answer below this goes to the text model instead
    aol_model_timeout_s: float = 180.0  # per call; local models are slow, and the first call loads the model
    aol_model_keep_alive: str = "10m"  # how long Ollama keeps a model loaded after a call
    # One model call at a time on this machine, across jobs (harness/model_lock.py); "" turns the lock off
    aol_model_lock_file: str = str(Path(tempfile.gettempdir()) / "aol-model.lock")
    aol_model_wait_s: float = Field(default=1800.0, gt=0)  # longest wait for another job's model call
    openrouter_api_key: SecretStr = SecretStr("")  # optional backup, not wired yet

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
    aol_plan_max_output_tokens: int = 5000  # a plan with 8 angles is long
    aol_writer_max_output_tokens: int = 4000  # the report
    aol_min_angle_rounds: int = 3  # every angle gets at least this many rounds, whatever its share
    aol_gap_reserve: float = Field(
        default=0.2, ge=0, lt=1
    )  # share of pages and searches kept for the gap round
    aol_parallel_angles: int = 2  # angles researched at once; a local model answers one call at a time
    aol_extract_passage_tokens: int = 2500  # long pages: keep the passages closest to the question
    aol_extract_max_input_tokens: int = 6000  # page text is cut to this before extract_facts

    aol_user_agent: str = "AOL-ResearchBot/1.0"
    aol_enable_render: bool = False
    aol_log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
