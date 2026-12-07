"""Migration 0015 on an old database: the entity type project.

docs/plans/network-plan.md, the migration section. The test builds a database with
migrations 0001 to 0014, writes real-looking old data (people, a place, `member_of`
links, a note, an audit row, a miss row), applies 0015 and checks the four changes:
the type check, the predicate, the vocabulary definition and the miss check. The old
rows stay untouched.
"""

import datetime as dt

import psycopg
import pytest
from psycopg.rows import dict_row

from .conftest import _fresh_database, _migrate_upto


def test_migration_0015_adds_the_project_type(tmp_path):
    url = _fresh_database("people_mig15")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        # Step 1: an old database, with the old data.
        _migrate_upto(conn, tmp_path, 14)
        fam = conn.execute(
            "INSERT INTO entities (type, display_name) VALUES ('label', 'family') RETURNING id"
        ).fetchone()["id"]
        jan = conn.execute(
            "INSERT INTO entities (type, display_name) VALUES ('person', 'Jan') RETURNING id"
        ).fetchone()["id"]
        marina = conn.execute(
            "INSERT INTO entities (type, display_name) VALUES ('place', 'Marina') RETURNING id"
        ).fetchone()["id"]
        for entity in (fam, jan, marina):
            conn.execute(
                "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)", (entity, fam)
            )
        # The key for the audit row and the miss row.
        key = conn.execute(
            "INSERT INTO keys (name, key_hash, access, default_label_id, fields)"
            " VALUES ('old key', %s, 'write', %s, ARRAY['relations']) RETURNING id",
            ("0" * 64, fam),
        ).fetchone()["id"]
        conn.execute("INSERT INTO key_labels (key_id, label_id) VALUES (%s, %s)", (key, fam))
        conn.execute(
            "INSERT INTO relations (subject_id, predicate, object_id, role)"
            " VALUES (%s, %s, %s, %s)",
            (jan, "member_of", marina, "member"),
        )
        nid = conn.execute("INSERT INTO entities (type) VALUES ('note') RETURNING id").fetchone()[
            "id"
        ]
        conn.execute(
            "INSERT INTO notes (entity_id, date, text) VALUES (%s, %s, %s)",
            (nid, dt.date(2026, 1, 1), "An old note."),
        )
        conn.execute("INSERT INTO note_links (note_id, entity_id) VALUES (%s, %s)", (nid, jan))
        conn.execute("INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)", (nid, fam))
        conn.execute(
            "INSERT INTO audit_log (key_id, tool, action, target_type, target_id, new_values)"
            " VALUES (%s, 'set_person', 'create', 'entity', %s, %s)",
            (key, jan, '{"name": "Jan"}'),
        )
        conn.execute(
            "INSERT INTO search_misses (key_id, tool, query, filters)"
            " VALUES (%s, 'find_place', 'old query', '{}')",
            (key,),
        )
        conn.commit()

        # Step 2: the migration.
        _migrate_upto(conn, tmp_path, 15)

        # 1. The type check accepts a project row and refuses a type that is not in
        #    the list. The failed INSERT changes nothing.
        row = conn.execute(
            "INSERT INTO entities (type, display_name) VALUES ('project', 'Check Project')"
            " RETURNING id"
        ).fetchone()
        assert row is not None
        conn.execute("DELETE FROM entities WHERE id = %s", (row["id"],))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO entities (type) VALUES ('notatype')")
        conn.rollback()
        check = conn.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
            " WHERE conname = 'entities_type_check'"
        ).fetchone()["pg_get_constraintdef"]
        assert "'project'" in check

        # 2. The predicate takes the project.
        pair = conn.execute(
            "SELECT object_types FROM reverse_pairs WHERE predicate = 'member_of'"
        ).fetchone()
        assert set(pair["object_types"]) == {"place", "project"}

        # 3. The vocabulary definition names the project.
        term = conn.execute(
            "SELECT definition FROM vocabulary_terms WHERE code = 'member_of'"
            " AND scheme_id = (SELECT id FROM vocabulary_schemes WHERE code = 'relation_predicate')"
        ).fetchone()
        assert "project" in term["definition"]

        # 4. The miss check accepts find_project, and the old values stay refused.
        conn.execute(
            "INSERT INTO search_misses (key_id, tool, query, filters)"
            " VALUES (%s, 'find_project', 'check', '{}')",
            (key,),
        )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO search_misses (key_id, tool, query, filters)"
                " VALUES (%s, 'find_old', 'check', '{}')",
                (key,),
            )
        conn.rollback()

        # The old rows stay: the type, the links, the audit row and the miss row.
        assert (
            conn.execute("SELECT type FROM entities WHERE id = %s", (jan,)).fetchone()["type"]
            == "person"
        )
        link = conn.execute(
            "SELECT predicate, role FROM relations WHERE subject_id = %s AND object_id = %s",
            (jan, marina),
        ).fetchone()
        assert (link["predicate"], link["role"]) == ("member_of", "member")
        assert conn.execute("SELECT count(*) AS n FROM audit_log").fetchone()["n"] == 1
        miss = conn.execute(
            "SELECT tool, query FROM search_misses WHERE query = 'old query'"
        ).fetchone()
        assert (miss["tool"], miss["query"]) == ("find_place", "old query")
