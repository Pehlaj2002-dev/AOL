"""Apply SQL migrations in order and record them in schema_migrations.

Usage: uv run python scripts/migrate.py            (uses DATABASE_URL from .env)
       uv run python scripts/migrate.py --status
"""

import argparse
import sys
from pathlib import Path

import psycopg

from aol.config import get_settings

MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "db" / "migrations"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--status", action="store_true", help="List applied and pending migrations")
    args = parser.parse_args()

    url = get_settings().database_url.get_secret_value()
    if not url:
        print("DATABASE_URL is not set", file=sys.stderr)
        return 1

    files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    try:
        conn = psycopg.connect(url, autocommit=True)
    except psycopg.OperationalError as exc:
        lines = [line.strip() for line in str(exc).splitlines() if line.strip()]
        failed = [line for line in lines if "failed" in line]
        reason = (failed or lines or ["unknown error"])[-1]
        print(f"cannot connect to DATABASE_URL: {reason}", file=sys.stderr)
        print("start Postgres first, e.g. `docker compose up -d`", file=sys.stderr)
        return 1
    with conn:
        conn.execute(
            "create table if not exists schema_migrations "
            "(name text primary key, applied_at timestamptz not null default now())"
        )
        applied = {row[0] for row in conn.execute("select name from schema_migrations")}
        pending = [f for f in files if f.name not in applied]

        if args.status:
            for f in files:
                print(("applied  " if f.name in applied else "pending  ") + f.name)
            return 0

        for f in pending:
            print(f"applying {f.name}")
            with conn.transaction():
                conn.execute(f.read_text(encoding="utf-8"))  # type: ignore[arg-type]
                conn.execute("insert into schema_migrations (name) values (%s)", (f.name,))
        print("up to date" if not pending else f"applied {len(pending)} migration(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
