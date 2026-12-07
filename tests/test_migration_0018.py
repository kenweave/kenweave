"""Migration 0018 on a store that already has the place category `company`.

The web app adds terms to a scheme, so a live store can have `company` before 0018
runs. The migration must then keep that term, its definition and its labels, and
add only the labels that are missing. Before the fix, the UNIQUE rule of the term
stopped the migration, and with it the deploy of v0.23.0.
"""

import psycopg
from psycopg.rows import dict_row

from .conftest import _fresh_database, _migrate_upto

DEFINITION = "A business, made in the web app."


def _company(conn: psycopg.Connection) -> list[dict]:
    return conn.execute(
        "SELECT t.id, t.definition FROM vocabulary_terms t"
        " JOIN vocabulary_schemes s ON s.id = t.scheme_id"
        " WHERE s.code = 'place_category' AND t.code = 'company'"
    ).fetchall()


def _labels(conn: psycopg.Connection, term_id) -> dict[str, str]:
    rows = conn.execute(
        "SELECT language, label FROM vocabulary_term_labels"
        " WHERE term_id = %s AND kind = 'preferred'",
        (term_id,),
    ).fetchall()
    return {r["language"]: r["label"] for r in rows}


def test_migration_0018_keeps_an_existing_company_term(tmp_path):
    url = _fresh_database("people_mig18")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        _migrate_upto(conn, tmp_path, 17)
        term_id = conn.execute(
            "INSERT INTO vocabulary_terms (scheme_id, code, definition)"
            " SELECT id, 'company', %s FROM vocabulary_schemes WHERE code = 'place_category'"
            " RETURNING id",
            (DEFINITION,),
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO vocabulary_term_labels (term_id, language, label, kind)"
            " VALUES (%s, 'nl', 'onderneming', 'preferred')",
            (term_id,),
        )
        conn.commit()

        _migrate_upto(conn, tmp_path, 18)

        terms = _company(conn)
        assert [t["id"] for t in terms] == [term_id]
        assert terms[0]["definition"] == DEFINITION
        # The label that was there stays. The missing language gets the label of 0018.
        assert _labels(conn, term_id) == {"nl": "onderneming", "he": "חברה"}


def test_migration_0018_adds_the_term_to_a_new_store(tmp_path):
    url = _fresh_database("people_mig18_new")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        _migrate_upto(conn, tmp_path, 18)
        terms = _company(conn)
        assert len(terms) == 1
        assert _labels(conn, terms[0]["id"]) == {"nl": "bedrijf", "he": "חברה"}
