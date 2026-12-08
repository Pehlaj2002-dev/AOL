import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest

from aol.config import get_settings


@pytest.fixture(autouse=True)
def no_real_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit tests never touch the developer's Postgres: DATABASE_URL is emptied for every test.
    Only tests/test_store_postgres.py uses Postgres: it reads DATABASE_URL from .env itself."""
    monkeypatch.setenv("DATABASE_URL", "")
    # ... and never call the local model server: a forgotten fake fails fast instead of calling Ollama.
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:9")
    get_settings.cache_clear()
