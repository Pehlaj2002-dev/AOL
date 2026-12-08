import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest

from aol.config import get_settings


@pytest.fixture(autouse=True)
def no_real_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit tests never touch the developer's Postgres: DATABASE_URL is emptied for every test.
    The one real-database test opts in with AOL_TEST_DATABASE_URL (see tests/test_store_postgres.py)."""
    monkeypatch.setenv("DATABASE_URL", "")
    get_settings.cache_clear()
