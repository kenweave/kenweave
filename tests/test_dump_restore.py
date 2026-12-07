"""A pg_dump of the database restores into a new database (`./stack.sh backup` uses pg_dump).

A restore runs with an empty search_path. The indexes of migration 0002 call `people_norm`,
which calls `unaccent`. Both need a schema in every name, or the restore fails.
"""

import os
import shutil
import subprocess

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from kenweave import service
from kenweave.scope import authenticate
from kenweave.seed import DEV_KEYS

from .conftest import _fresh_database

pytestmark = pytest.mark.skipif(
    shutil.which("pg_dump") is None or shutil.which("psql") is None,
    reason="pg_dump and psql are not installed",
)


def _pg_env(conninfo: str) -> dict[str, str]:
    """The PG settings of the connection for the pg_dump and psql subprocesses. The
    password goes to PGPASSWORD, as its own setting, and never to a URL."""
    val = conninfo_to_dict(conninfo)
    env = {
        "PGHOST": val["host"],
        "PGPORT": val["port"],
        "PGUSER": val["user"],
    }
    if "password" in val:
        env["PGPASSWORD"] = val["password"]
    return {**os.environ, **env}


def test_a_dump_restores_and_the_search_still_works(world, tmp_path):
    dump = tmp_path / "people.sql"
    dbname = conninfo_to_dict(world.conninfo)["dbname"]
    subprocess.run(  # noqa: S603 (fixed arguments)
        ["pg_dump", "--no-owner", "--file", str(dump), dbname],  # noqa: S607
        check=True,
        env=_pg_env(world.conninfo),
        capture_output=True,
    )
    restored_conninfo = _fresh_database("people_restore_test")
    restored = conninfo_to_dict(restored_conninfo)["dbname"]
    result = subprocess.run(  # noqa: S603
        ["psql", "--set", "ON_ERROR_STOP=1", "--quiet", "--file", str(dump), restored],  # noqa: S607
        env=_pg_env(restored_conninfo),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    with psycopg.connect(restored_conninfo, row_factory=dict_row) as conn:
        indexes = {
            r["indexname"]
            for r in conn.execute("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
        }
        assert {
            "entities_name_norm_trgm_idx",
            "names_name_fts_idx",
            "notes_tsv_idx",
            "vocabulary_terms_scheme_idx",
            "vocabulary_term_labels_preferred_idx",
            "vocabulary_term_labels_norm_idx",
        } <= indexes
        scope = authenticate(conn, DEV_KEYS["family-bot"])
        assert scope is not None
        assert service.find_person(conn, scope, query="dana haddad")[0]["person"]["name"]
        assert service.search_notes(conn, scope, query="trainers at the gym")
        assert conn.execute("SELECT public.people_norm('Zoë') AS n").fetchone()["n"] == "zoe"
        # A Hebrew word with the vowel marks loses the marks (the plan, section 4).
        milah = "\u05de\u0598\u05dc\u05b7\u05d4"  # mem, zarqa, lamed, patah, he
        plain = conn.execute("SELECT public.people_norm(%s) AS n", (milah,)).fetchone()["n"]
        assert plain == "\u05de\u05dc\u05d4"
        # A maqaf between two words becomes a space, so the two words stay two words.
        joined = "\u05d0\u05be\u05d1"  # alef, maqaf, bet
        n = conn.execute("SELECT public.people_norm(%s) AS n", (joined,)).fetchone()["n"]
        assert n == "\u05d0 \u05d1"
