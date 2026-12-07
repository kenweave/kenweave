"""The audit table, and the migration runner."""

import datetime as dt
import hashlib

import psycopg
import pytest
from psycopg.rows import dict_row

from kenweave import service
from kenweave.migrate import migrate

from .conftest import _fresh_database


def audit_rows(conn, key_id):
    return conn.execute(
        "SELECT * FROM audit_log WHERE key_id = %s ORDER BY id", (key_id,)
    ).fetchall()


def test_add_note_writes_one_row_for_each_entity(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    before = len(audit_rows(conn, family_bot.key_id))
    made = service.add_note(
        conn,
        family_bot,
        "Dana has a new phone.",
        linked_ids=[ids["dana"]],
        new_people=[{"name": "Pim"}],
    )
    rows = audit_rows(conn, family_bot.key_id)[before:]
    assert [(r["tool"], r["action"], r["target_type"]) for r in rows] == [
        ("add_note", "create", "entity"),
        ("add_note", "create", "entity"),
    ]
    note_id = made["note"]["id"]
    assert str(rows[0]["target_id"]) == note_id
    assert str(rows[1]["target_id"]) == made["created_people"][0]["id"]
    # The new person points at the note that gave the fact.
    assert str(rows[1]["note_id"]) == note_id
    assert rows[1]["new_values"]["name"] == "Pim"
    assert rows[0]["at"] is not None


def test_add_relation_writes_a_row_with_the_old_and_new_values(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    note = service.add_note(conn, family_bot, "A source.")["note"]["id"]
    before = len(audit_rows(conn, family_bot.key_id))
    out = service.add_relation(
        conn,
        family_bot,
        ids["noa"],
        "knows",
        ids["mila"],
        source_id=note,
        start_date=dt.date(2020, 1, 1),
    )
    service.add_relation(
        conn, family_bot, ids["noa"], "knows", ids["mila"], end_date=dt.date(2024, 1, 1)
    )
    rows = audit_rows(conn, family_bot.key_id)[before:]
    assert [(r["action"], r["target_type"]) for r in rows] == [
        ("create", "relation"),
        ("update", "relation"),
    ]
    assert str(rows[0]["target_id"]) == out["relation"]["id"]
    assert str(rows[0]["note_id"]) == note
    assert rows[1]["old_values"] == {"end_date": None}
    assert rows[1]["new_values"] == {"end_date": "2024-01-01"}


# The write of set_person keeps the old value and the new value of each field, as the
# write of add_relation above does (the plan, section 3.1).
AUDIT_OLD_NEW = [
    # The list of interests is replaced.
    ({"interests": ["jazz"]}, {"interests": ["sailing"]}),
    # Two fields in one call.
    (
        {"skills": ["Sailing"], "location": {"city": "Haifa"}},
        {"skills": ["Chess"], "location": {"city": "Haifa", "country": "IL"}},
    ),
    # The list of profile links is replaced.
    (
        {"profiles": [{"site": "x", "url": "https://x.example"}]},
        {"profiles": [{"site": "y", "url": "https://y.example"}]},
    ),
]


@pytest.mark.parametrize(("first", "second"), AUDIT_OLD_NEW)
def test_a_set_person_write_keeps_the_old_and_new_values(conn, scope_of, ids, first, second):
    family_bot = scope_of("family-bot")
    jan = ids["jan"]
    service.set_person(conn, family_bot, jan, **first)
    service.set_person(conn, family_bot, jan, **second)
    rows = conn.execute(
        "SELECT old_values, new_values FROM audit_log"
        " WHERE target_id = %s AND tool = 'update_person' ORDER BY id",
        (jan,),
    ).fetchall()
    assert rows[-1]["old_values"] == first
    assert rows[-1]["new_values"] == second


def test_a_call_that_changes_nothing_writes_no_row(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    service.add_relation(conn, family_bot, ids["noa"], "knows", ids["mila"])
    before = len(audit_rows(conn, family_bot.key_id))
    again = service.add_relation(conn, family_bot, ids["noa"], "knows", ids["mila"])
    assert again["created"] is False
    assert len(audit_rows(conn, family_bot.key_id)) == before


def test_a_failed_write_writes_no_row(conn, scope_of, ids):
    leak = scope_of("leak")
    before = len(audit_rows(conn, leak.key_id))
    with pytest.raises(service.StoreError):
        service.add_note(conn, leak, "text", linked_ids=[ids["jan"]], new_people=[{"name": "X"}])
    with pytest.raises(service.StoreError):
        service.add_relation(conn, leak, ids["noa"], "knows", ids["jan"])
    assert len(audit_rows(conn, leak.key_id)) == before
    count = conn.execute("SELECT count(*) AS n FROM entities WHERE display_name = 'X'").fetchone()
    assert count["n"] == 0


def test_the_entity_remembers_the_key_that_made_it(conn, scope_of):
    family_bot = scope_of("family-bot")
    made = service.add_note(conn, family_bot, "text", new_people=[{"name": "Zed"}])
    row = conn.execute(
        "SELECT created_by FROM entities WHERE id = %s", (made["created_people"][0]["id"],)
    ).fetchone()
    assert str(row["created_by"]) == family_bot.key_id


# --- migrations -------------------------------------------------------------------------


def test_the_runner_applies_each_file_once_and_checks_the_checksum(tmp_path):
    url = _fresh_database("people_migrate_test")
    (tmp_path / "0001_a.sql").write_text("CREATE TABLE a (id int);")
    with psycopg.connect(url) as c:
        assert migrate(c, tmp_path) == ["0001_a"]
        assert migrate(c, tmp_path) == []
        (tmp_path / "0002_b.sql").write_text("CREATE TABLE b (id int);")
        assert migrate(c, tmp_path) == ["0002_b"]
        row = c.execute("SELECT checksum FROM schema_migrations WHERE version = '0001_a'")
        assert row.fetchone()[0] == hashlib.sha256(b"CREATE TABLE a (id int);").hexdigest()
        (tmp_path / "0001_a.sql").write_text("CREATE TABLE a (id bigint);")
        with pytest.raises(RuntimeError, match="changed after it was applied"):
            migrate(c, tmp_path)


def test_the_runner_reads_any_row_factory(tmp_path):
    """The runner works on a tuple-row connection and a dict-row connection, in any order."""
    url = _fresh_database("people_migrate_test")
    (tmp_path / "0001_a.sql").write_text("CREATE TABLE a (id int);")
    with psycopg.connect(url) as tuple_conn:
        assert migrate(tuple_conn, tmp_path) == ["0001_a"]
    with psycopg.connect(url, row_factory=dict_row) as dict_conn:
        assert migrate(dict_conn, tmp_path) == []
        row = dict_conn.execute("SELECT version FROM schema_migrations").fetchone()
        assert row["version"] == "0001_a"


def test_a_failed_migration_leaves_no_trace(tmp_path):
    url = _fresh_database("people_migrate_test")
    (tmp_path / "0001_bad.sql").write_text("CREATE TABLE c (id int); SELECT broken;")
    with psycopg.connect(url) as c:
        with pytest.raises(psycopg.errors.UndefinedColumn):
            migrate(c, tmp_path)
        c.rollback()
        assert c.execute("SELECT to_regclass('c')").fetchone()[0] is None
        assert c.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == 0
