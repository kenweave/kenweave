"""Migration 0029 on a fresh database: the name parts plan
(docs/plans/labels-and-name-parts-plan.md).

The migration adds `given_name`, `middle_name` and `family_name` to the table `entities`,
with the check that only a person has a value in one of the columns. The behavior of the
feature is in `test_set_person.py`, `test_merge.py` and the web tests.
"""

import psycopg
import pytest
from psycopg.rows import dict_row

from .conftest import _fresh_database, _migrate_upto


def test_migration_0029_applies(tmp_path):
    url = _fresh_database("people_mig0029")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        _migrate_upto(conn, tmp_path, 29)
        # The three columns exist and are plain text.
        cols = conn.execute(
            "SELECT column_name, data_type FROM information_schema.columns"
            " WHERE table_name = 'entities' AND column_name IN"
            " ('given_name', 'middle_name', 'family_name')"
        ).fetchall()
        assert {c["column_name"] for c in cols} == {"given_name", "middle_name", "family_name"}
        assert all(c["data_type"] == "text" for c in cols)
        # The columns are nullable: a person without a part has a NULL, as today's
        # `name` does for a person without a name.
        pid = conn.execute(
            "INSERT INTO entities (type, display_name) VALUES ('person', %s) RETURNING id",
            ("Een Persoon",),
        ).fetchone()["id"]
        row = conn.execute(
            "SELECT given_name, middle_name, family_name FROM entities WHERE id = %s", (pid,)
        ).fetchone()
        assert (row["given_name"], row["middle_name"], row["family_name"]) == (None, None, None)
        conn.execute("UPDATE entities SET middle_name = %s WHERE id = %s", ("Fokke", pid))
        # The check holds the parts for persons only, as the check of `display_name`.
        hid = conn.execute(
            "INSERT INTO entities (type, display_name) VALUES ('place', %s) RETURNING id",
            ("Een Plaats",),
        ).fetchone()["id"]
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("UPDATE entities SET family_name = %s WHERE id = %s", ("Vos", hid))
        conn.rollback()
