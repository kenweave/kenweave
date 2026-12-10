"""Migration 0028 on a fresh database: the follow-up plan (docs/plans/done/follow-ups-plan.md).

The migration adds `due_on` and `closed_by` to the table `notes`, with the check
that a note cannot close itself and the partial index on the open follow-ups.
The behavior of the feature is in `test_follow_ups.py`.
"""

import psycopg
import pytest
from psycopg.rows import dict_row

from kenweave import periods

from .conftest import _fresh_database, _migrate_upto


def test_migration_0028_applies(tmp_path):
    """A fresh database, all migrations, and the check of the columns and the index."""
    url = _fresh_database("people_mig0028")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        _migrate_upto(conn, tmp_path, 28)
        # The columns of the table.
        cols = conn.execute(
            "SELECT column_name, data_type FROM information_schema.columns"
            " WHERE table_name = 'notes' AND column_name IN ('due_on', 'closed_by')"
        ).fetchall()
        assert {c["column_name"]: c["data_type"] for c in cols} == {
            "due_on": "date",
            "closed_by": "uuid",
        }
        # A note cannot close itself.
        nid = conn.execute("INSERT INTO entities (type) VALUES ('note') RETURNING id").fetchone()[
            "id"
        ]
        conn.execute(
            "INSERT INTO notes (entity_id, date, text) VALUES (%s, %s, %s)",
            (nid, periods.today(), "A note."),
        )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("UPDATE notes SET closed_by = entity_id WHERE entity_id = %s", (nid,))
        conn.rollback()
        # The partial index holds the open follow-ups, on the due date.
        row = conn.execute(
            "SELECT pg_get_indexdef('notes_open_follow_up_idx'::regclass) AS definition"
        ).fetchone()
        assert row is not None
        assert "closed_by IS NULL" in row["definition"]
        assert "due_on" in row["definition"]
