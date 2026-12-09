import os
import sys
from pathlib import Path

# No machine-wide model lock in unit tests (set before any module builds Settings): a running AOL job
# must not make the test suite wait. tests/test_model_lock.py uses its own lock files.
os.environ["AOL_MODEL_LOCK_FILE"] = ""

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
