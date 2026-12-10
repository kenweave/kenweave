"""Apply the numbered SQL files in migrations/ that are not applied yet."""

import hashlib
import sys
from pathlib import Path

import psycopg

from .db import database_conninfo
from .settings import setting

# An arbitrary constant. Two servers that start together take turns.
LOCK_ID = 7_302_001

# The rewritten migrations, and the checksum of the old text, computed with the same
# function as the check below. Why the list exists: these files were rewritten in the
# open-source release (step 5), with neutral words. The installs that ran the old text
# hold its checksum in schema_migrations, and the store must start without a migration
# error. The runner accepts the old checksum of a file named here. Any other mismatch
# still stops the store.
REWRITTEN_MIGRATIONS = {
    "0014_friend.sql": "2009dc857f484d1fafdfd5cecf3bebfdda1d124579ffe6486f6b667dac54f84c",
    "0019_death_date.sql": "39a7e95683ee04714c9b5004c449290ab84526faced944e42c32b691c7599188",
    "0020_partner.sql": "41edb64ef40af65389baec43583b5174a1ecd46d8d02ac68acea402eb9a6c06a",
    "0024_label_policies.sql": "60576eb6e748bbb345758b36abea27afbdd21a6189c421130456741c056a8f80",
    "0026_key_kind_person.sql": "83773a648467cef342c2713c87e999ee8d160dc06d09f0da91cb61af0f3bb693",
}


def migrations_dir() -> Path:
    env = setting("KENWEAVE_MIGRATIONS_DIR", "PEOPLE_MIGRATIONS_DIR")
    if env:
        return Path(env)
    # The checkout: the repo root holds migrations/.
    repo = Path(__file__).resolve().parents[2] / "migrations"
    if repo.is_dir():
        return repo
    # The wheel install: the wheel ships the migrations in the package folder
    # (force-include in pyproject.toml).
    return Path(__file__).resolve().parent / "migrations"


def migrate(conn: psycopg.Connection, directory: Path | None = None) -> list[str]:
    """Apply the missing files. Return the versions that this call applied.

    The reads use a cursor with dict rows. The connection can use any row factory.
    """
    source = directory or migrations_dir()
    files = sorted(source.glob("[0-9]*.sql"))
    if not files:
        raise RuntimeError(
            f"No migration files in {source}. Check the setting KENWEAVE_MIGRATIONS_DIR."
        )
    applied_now: list[str] = []
    conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_ID,))
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version text PRIMARY KEY, checksum text NOT NULL,"
            " applied_at timestamptz NOT NULL DEFAULT now())"
        )
        conn.commit()
        cur = conn.cursor(row_factory=psycopg.rows.dict_row)
        done = {
            row["version"]: row["checksum"]
            for row in cur.execute("SELECT version, checksum FROM schema_migrations")
        }
        cur.close()
        # End the transaction of the SELECT. Then each "with conn.transaction()" below is
        # its own transaction, and it commits at its end. Inside an open transaction it is
        # only a savepoint, and nothing is committed before the unlock below.
        conn.commit()
        for path in files:
            sql = path.read_text()
            checksum = hashlib.sha256(sql.encode()).hexdigest()
            if path.stem in done:
                if done[path.stem] != checksum:
                    old = REWRITTEN_MIGRATIONS.get(path.name)
                    if old is None or done[path.stem] != old:
                        raise RuntimeError(f"Migration {path.name} changed after it was applied.")
                continue
            with conn.transaction():
                conn.execute(sql)
                conn.execute(
                    "INSERT INTO schema_migrations (version, checksum) VALUES (%s, %s)",
                    (path.stem, checksum),
                )
            applied_now.append(path.stem)
    finally:
        # Why the rollback comes first: a second server waits for this lock, and it must
        # see only committed migrations when it gets the lock. On success nothing is open
        # here. After an error the transaction is aborted, and the unlock fails in an
        # aborted transaction and hides the real error.
        conn.rollback()
        conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_ID,))
        conn.commit()
    return applied_now


def main() -> None:
    with psycopg.connect(database_conninfo()) as conn:
        applied = migrate(conn)
    print(f"Applied migrations: {', '.join(applied) if applied else 'none'}", file=sys.stderr)


if __name__ == "__main__":
    main()
