"""The runner accepts the old checksums of the rewritten migrations.

The open-source release (step 5) rewrote five migrations with neutral words. The installs
that ran the old text hold its checksum in schema_migrations, and the store starts without
a migration error. A new database runs the rewritten files. A changed file whose checksum
is not in the list still stops the store.
"""

import hashlib
import shutil

import psycopg
import pytest

from kenweave import migrate as migrate_module

from .conftest import _fresh_database


def test_a_database_that_ran_the_old_files_starts_without_an_error():
    # The live install ran the old text of the rewritten files. Its schema_migrations
    # holds the old checksums. The store starts without an error and runs no migration
    # again.
    url = _fresh_database("people_mig_old_checksums")
    with psycopg.connect(url, row_factory=psycopg.rows.dict_row, autocommit=True) as conn:
        migrate_module.migrate(conn)
        # Replace the checksums of the rewritten files with the old checksums, as a
        # database that ran the old files holds them.
        for name, old in migrate_module.REWRITTEN_MIGRATIONS.items():
            conn.execute(
                "UPDATE schema_migrations SET checksum = %s WHERE version = %s",
                (old, name[: name.rfind(".")]),
            )
        stored = {
            r["version"]: r["checksum"]
            for r in conn.execute("SELECT version, checksum FROM schema_migrations")
        }
    # Start again, as the server does: no error, and nothing is applied.
    with psycopg.connect(url, row_factory=psycopg.rows.dict_row) as conn:
        applied = migrate_module.migrate(conn)
    assert applied == []
    # The old checksums stay in the table: no migration ran, nothing was rewritten.
    with psycopg.connect(url, row_factory=psycopg.rows.dict_row) as conn:
        after = {
            r["version"]: r["checksum"]
            for r in conn.execute("SELECT version, checksum FROM schema_migrations")
        }
    assert after == stored


def test_a_new_database_runs_the_rewritten_files():
    # A new database runs every file, and the rewritten files hold the checksum of the
    # new text, not the old checksum from the list.
    url = _fresh_database("people_mig_new_files")
    files = sorted(migrate_module.migrations_dir().glob("[0-9]*.sql"))
    with psycopg.connect(url, row_factory=psycopg.rows.dict_row) as conn:
        applied = migrate_module.migrate(conn)
    assert set(applied) == {f.stem for f in files}
    with psycopg.connect(url, row_factory=psycopg.rows.dict_row) as conn:
        for name, old in migrate_module.REWRITTEN_MIGRATIONS.items():
            stored = conn.execute(
                "SELECT checksum FROM schema_migrations WHERE version = %s",
                (name[: name.rfind(".")],),
            ).fetchone()
            current = hashlib.sha256(
                (migrate_module.migrations_dir() / name).read_bytes()
            ).hexdigest()
            assert stored is not None
            assert stored["checksum"] == current
            assert stored["checksum"] != old


def test_a_changed_file_that_is_not_in_the_list_still_stops_the_store(tmp_path):
    # A changed file whose checksum is not in the list stops the store, as before.
    url = _fresh_database("people_mig_changed")
    with psycopg.connect(url, row_factory=psycopg.rows.dict_row) as conn:
        migrate_module.migrate(conn)
    folder = tmp_path / "changed"
    folder.mkdir()
    src = migrate_module.migrations_dir()
    for f in src.glob("[0-9]*.sql"):
        shutil.copy(f, folder / f.name)
    # Change a file that is not in the list.
    target = folder / "0027_requester.sql"
    assert target.name not in migrate_module.REWRITTEN_MIGRATIONS
    target.write_text(target.read_text() + "\n-- a change\n")
    with (
        pytest.raises(RuntimeError, match="changed after it was applied"),
        psycopg.connect(url, row_factory=psycopg.rows.dict_row) as conn,
    ):
        migrate_module.migrate(conn, folder)


class _UnlockSpy(psycopg.Connection):
    """A connection that looks at the database from a second connection at the unlock."""

    url = ""
    seen: list[set[str]] = []

    def execute(self, query, params=None, **kwargs):
        if "pg_advisory_unlock" in str(query):
            with psycopg.connect(self.url) as other:
                rows = other.execute("SELECT version FROM schema_migrations").fetchall()
            self.seen.append({r[0] for r in rows})
        return super().execute(query, params, **kwargs)


def _two_files(tmp_path, second_sql: str):
    folder = tmp_path / "lock"
    folder.mkdir()
    (folder / "0001_first.sql").write_text("CREATE TABLE lock_first (id int);\n")
    (folder / "0002_second.sql").write_text(second_sql)
    return folder


def test_a_second_server_sees_the_migrations_when_it_gets_the_lock(tmp_path):
    # Fixed bug (v0.40.0 deploy, 2026-12-09): the runner released the lock before it
    # committed. The second container got the lock, saw no row for 0028 and ran it again:
    # DuplicateColumn. At the unlock, another connection must see every applied file.
    url = _fresh_database("people_mig_lock_commit")
    folder = _two_files(tmp_path, "CREATE TABLE lock_second (id int);\n")
    _UnlockSpy.url = url
    _UnlockSpy.seen = []
    with _UnlockSpy.connect(url) as conn:
        applied = migrate_module.migrate(conn, folder)
    assert applied == ["0001_first", "0002_second"]
    assert _UnlockSpy.seen == [{"0001_first", "0002_second"}]


def test_a_failed_file_gives_its_own_error_and_frees_the_lock(tmp_path):
    # A failed file aborts its transaction. The runner must raise the SQL error of the
    # file, not an error of the unlock, and the next server must get the lock.
    url = _fresh_database("people_mig_lock_error")
    folder = _two_files(tmp_path, "ALTER TABLE no_such_table ADD COLUMN x int;\n")
    with psycopg.connect(url) as conn, pytest.raises(psycopg.errors.UndefinedTable):
        migrate_module.migrate(conn, folder)
    with psycopg.connect(url, autocommit=True) as other:
        got = other.execute("SELECT pg_try_advisory_lock(%s)", (migrate_module.LOCK_ID,))
        assert got.fetchone()[0] is True
        # The file before the failed one stays applied: each file is its own transaction.
        rows = other.execute("SELECT version FROM schema_migrations").fetchall()
        assert [r[0] for r in rows] == ["0001_first"]
