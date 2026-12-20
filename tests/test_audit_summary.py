"""The audit summary: the paid page and the CLI, over the rows of the audit log.

The module has a database of its own, as `test_web.py`: the writes commit, and the tests
share the 30-day window of the zone. The display zone is UTC in this module, as without
the setting KENWEAVE_UI_TZ.
"""

import contextlib
import datetime as dt
import html
import json
import re
import uuid

import psycopg
import pytest
from starlette.testclient import TestClient

from kenweave import admin_cli, keys, merge, service, users
from kenweave.db import make_pool
from kenweave.migrate import migrate
from kenweave.scope import FIELD_GROUPS, authenticate, hash_key
from kenweave.seed import DEV_KEYS, load
from kenweave.web.app import build_ui_app

from .conftest import ROOT, World, _fresh_database, login_as, make_key, set_db_settings, web_user

# The paid module of the folder ee (part 3 of the open-source release plan). The repo
# holds the folder, the public release does not. Skip the module only when the folder
# is absent; when it is present, the import is unguarded, so a broken import fails
# in the repo.
if (ROOT / "ee").is_dir():
    from kenweave_ee import audit_summary
else:
    audit_summary = None

pytestmark = pytest.mark.skipif(
    not (ROOT / "ee").is_dir(),
    reason="the audit summary is in the paid ee/ folder, which this build does not hold",
)

HOST = "127.0.0.1:8090"
ORIGIN = f"http://{HOST}"


@pytest.fixture(scope="module")
def world():
    url = _fresh_database("people_audit_test")
    with psycopg.connect(url, row_factory=psycopg.rows.dict_row) as conn:
        migrate(conn)
        ids = load(conn)
    return World(url, ids)


@pytest.fixture(scope="module")
def pool(world):
    pool = make_pool(world.conninfo)
    yield pool
    pool.close()


_SESSIONS: dict[str, tuple[str, str]] = {}


def make_client(pool, key=DEV_KEYS["ui"]):
    # Step 2: the web app acts through sessions. The client logs in as a user
    # whose web key copies the scope of the given key.
    app = build_ui_app(pool, hosts=(HOST, "localhost:8090"))
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    if key is not None:
        login_name, password = web_user(pool, key, _SESSIONS)
        login_as(client, login_name, password, ORIGIN)
    return client


def today_utc() -> dt.date:
    return dt.datetime.now(dt.UTC).date()


def line_of(lines, day, key):
    found = [line for line in lines if line["date"] == day and line["key"] == key]
    assert len(found) == 1
    return found[0]


def write_conn(world):
    return psycopg.connect(world.conninfo, row_factory=psycopg.rows.dict_row, autocommit=True)


@contextlib.contextmanager
def session(world):
    """A write connection in transaction mode, as the store runs a call.

    One commit ends one transaction, and `now()` gives one value for each transaction
    (the plan of the source rows). The tests commit after each call, as the MCP server
    and the web app do, so the rows of one call share one time and the merge of the
    source rows sees the same transaction as the store.
    """
    conn = psycopg.connect(world.conninfo, row_factory=psycopg.rows.dict_row)
    try:
        yield conn
    finally:
        conn.close()


# --- the zone ---------------------------------------------------------------------------


def test_the_zone_falls_back_to_utc(monkeypatch):
    monkeypatch.setenv("KENWEAVE_UI_TZ", "")
    assert audit_summary.display_zone() == ("UTC", dt.UTC)
    # A name that is not a known IANA name shows no wrong time.
    monkeypatch.setenv("KENWEAVE_UI_TZ", "Not/AZone")
    assert audit_summary.display_zone() == ("UTC", dt.UTC)


def test_the_zone_day_and_floor_follow_the_setting(monkeypatch):
    monkeypatch.setenv("KENWEAVE_UI_TZ", "Asia/Jerusalem")
    name, zone = audit_summary.display_zone()
    assert name == "Asia/Jerusalem"
    # In November the zone is UTC+02:00.
    assert audit_summary.zone_floor(dt.date(2026, 11, 29), zone) == dt.datetime(
        2026, 11, 28, 22, 0, tzinfo=dt.UTC
    )
    # In June the zone is UTC+03:00: 21:30 UTC is 00:30 there, the next day.
    assert audit_summary.zone_day(dt.datetime(2026, 6, 15, 21, 30, tzinfo=dt.UTC), zone) == dt.date(
        2026, 6, 16
    )


# --- the summary: a work session ---------------------------------------------------------


def test_the_summary_counts_a_work_session(world):
    with write_conn(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        p = service.create_person(conn, family_bot, "Bram audit")["person"]["id"]
        q = service.create_person(conn, family_bot, "Caro audit")["person"]["id"]
        service.add_relation(conn, family_bot, p, "friend", q)
        service.add_note(conn, family_bot, "Bram audit met Caro audit at the fair.", linked_ids=[p])
        day = today_utc()
        lines = audit_summary.summary_lines(conn, family_bot)
    line = line_of(lines, day, "family-bot")
    # The example line of the plan: new people, relations, notes.
    assert line["kinds"] == {"new people": 2, "relations": 1, "notes": 1}
    assert line["count"] == 4
    assert line["kinds_text"] == "2 new people, 1 relation, 1 note"
    # The rows are of the key that views the page: no flag.
    assert line["flags"] == []


def test_the_summary_shows_the_user_of_the_key(world):
    # Decision 3 of the build of step 1: key names are unique per user only, so the
    # summary shows the user of the key. Two keys of the name `family-bot` sit in two
    # lines, one per user. The test runs in one transaction and rolls it back, so the
    # shared world stays as the other tests find it.
    conn = psycopg.connect(world.conninfo, row_factory=psycopg.rows.dict_row)
    try:
        sole_login = str(conn.execute("SELECT login_name FROM users").fetchone()["login_name"])
        # A second user with a key of the same name, and a write of that key.
        dup = users.add_user(conn, "dup", full_name="Dup User")
        work = keys.add_label(conn, "work", dup)
        raw_dup = "ps_test_" + uuid.uuid4().hex
        make_key(
            conn,
            "family-bot",
            dup,
            access="write",
            key_hash=hash_key(raw_dup),
            fields=sorted(FIELD_GROUPS),
            default_label_id=work,
            labels=[work],
            kind="person",
        )
        scope_dup = authenticate(conn, raw_dup)
        assert scope_dup is not None
        service.create_person(conn, scope_dup, name="Dup audit")
        # A write of the family-bot key of the one user of the seed, in the same test.
        scope_sole = authenticate(conn, DEV_KEYS["family-bot"])
        assert scope_sole is not None
        service.create_person(conn, scope_sole, name="Sole audit")
        day = today_utc()
        lines = audit_summary.summary_lines(conn, None, days=7)
        mine = [line for line in lines if line["date"] == day and line["key"] == "family-bot"]
        assert {line["user"] for line in mine} == {sole_login, "dup"}
        assert len(mine) == 2
    finally:
        conn.rollback()
        conn.close()


def test_the_detail_shows_the_rows_with_the_old_and_new_values(world):
    with write_conn(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        p = service.create_person(conn, family_bot, "Dane audit")["person"]["id"]
        service.update_person(conn, family_bot, p, {"description": "the Dane of the audit"})
        day = today_utc()
        rows = audit_summary.day_rows(conn, family_bot, day, "family-bot")
    creates = [r for r in rows if r["tool"] == "create_person" and r["name"] == "Dane audit"]
    assert creates
    assert creates[0]["new"]["name"] == "Dane audit"
    assert creates[0]["link"] == f"/people/{p}"
    updates = [r for r in rows if r["tool"] == "update_person" and r["name"] == "Dane audit"]
    assert updates
    assert updates[0]["old"]["description"] is None
    assert updates[0]["new"]["description"] == "the Dane of the audit"
    assert updates[0]["kind"] == "changes"


# --- the flags, one case per rule ---------------------------------------------------------


def test_a_delete_row_flags_deletes(world):
    with write_conn(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        p = service.create_person(conn, family_bot, "Els audit")["person"]["id"]
        q = service.create_person(conn, family_bot, "Femke audit")["person"]["id"]
        r = service.add_relation(conn, family_bot, p, "friend", q)
        service.delete_relation(conn, family_bot, r["relation"]["id"])
        day = today_utc()
        lines = audit_summary.summary_lines(conn, family_bot)
    # The line of the day holds the delete of the relation, with the word.
    assert "deletes" in line_of(lines, day, "family-bot")["flags"]


def test_a_merge_row_flags_merges(world):
    with write_conn(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        p = service.create_person(conn, family_bot, "Gert audit")["person"]["id"]
        q = service.create_person(conn, family_bot, "Hans audit")["person"]["id"]
        # The names differ, so the merge keeps the name of the first record.
        result = merge.merge_person(conn, family_bot, p, q, resolve={"name": "keep"})
        assert result["status"] == "merged"
        day = today_utc()
        lines = audit_summary.summary_lines(conn, family_bot)
    flags = line_of(lines, day, "family-bot")["flags"]
    # The keep row flags the merge. The delete row of the merged person flags the delete.
    assert "merges" in flags
    assert "deletes" in flags


def test_a_new_record_of_another_key_flags(world):
    with write_conn(world) as conn:
        ui = authenticate(conn, DEV_KEYS["ui"])
        service.create_person(conn, ui, "Iris audit")
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        day = today_utc()
        lines = audit_summary.summary_lines(conn, family_bot)
        rows = audit_summary.day_rows(conn, family_bot, day, "ui")
    # the family bot sees the person (the label family), and the acting key is not the family bot.
    assert "new records" in line_of(lines, day, "ui")["flags"]
    # The detail shows the labels the record got, with the labels the family bot holds only.
    create = [r for r in rows if r["action"] == "create"][0]
    assert create["new"]["labels"] == ["family"]
    assert create["name"] == "Iris audit"


def test_a_death_flags_and_a_clear_does_not(world):
    with write_conn(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        p = service.create_person(conn, family_bot, "Joke audit")["person"]["id"]
        service.update_person(conn, family_bot, p, {"died": "2021"})
        day = today_utc()
        lines = audit_summary.summary_lines(conn, family_bot)
        assert "deaths" in line_of(lines, day, "family-bot")["flags"]
        # The clear of the death goes from a value to empty: no flag.
        service.update_person(conn, family_bot, p, {"died": None})
        lines = audit_summary.summary_lines(conn, family_bot)
        rows = audit_summary.day_rows(conn, family_bot, day, "family-bot")
    clears = [r for r in rows if r["tool"] == "update_person" and r["new"] and "died" in r["new"]]
    assert clears
    assert clears[-1]["flags"] == []


def test_a_phone_change_flags_and_a_mail_change_does_not(world):
    with write_conn(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        p = service.create_person(conn, family_bot, "Kim audit")["person"]["id"]
        service.set_channels(conn, family_bot, p, [{"kind": "phone", "value": "+31612345678"}])
        day = today_utc()
        lines = audit_summary.summary_lines(conn, family_bot)
        assert "phone numbers" in line_of(lines, day, "family-bot")["flags"]
        # A mail change touches no phone number: the row gets no word.
        service.set_channels(
            conn,
            family_bot,
            p,
            [{"kind": "phone", "value": "+31612345678"}, {"kind": "mail", "value": "k@e.x"}],
        )
        rows = audit_summary.day_rows(conn, family_bot, day, "family-bot")
    mails = [r for r in rows if r["tool"] == "set_channels"]
    assert mails
    assert mails[-1]["flags"] == []


def test_an_outside_write_flags_and_a_own_write_does_not(world):
    with write_conn(world) as conn:
        ui = authenticate(conn, DEV_KEYS["ui"])
        p = service.create_person(conn, ui, "Nina audit")["person"]["id"]
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        service.update_person(conn, family_bot, p, {"description": "written by family-bot"})
        service.update_person(conn, family_bot, p, {"description": "still by family-bot"})
        day = today_utc()
        lines = audit_summary.summary_lines(conn, family_bot)
        rows = audit_summary.day_rows(conn, family_bot, day, "family-bot")
    # The record is made by the ui key, and the acting key is the family bot: the flag.
    assert "outside writes" in line_of(lines, day, "family-bot")["flags"]
    updates = [r for r in rows if r["tool"] == "update_person" and r["name"] == "Nina audit"]
    assert len(updates) == 2
    # Both writes of the family bot to the record of the ui key flag, as created_by says.
    assert updates[0]["flags"] == ["outside writes"]
    assert updates[1]["flags"] == ["outside writes"]
    # The rows of the family bot about her own record do not flag, in the same window.
    own = [r for r in rows if r["tool"] == "update_person" and r["name"] == "Joke audit"]
    assert all("outside writes" not in r["flags"] for r in own)


# --- the leak rule ------------------------------------------------------------------------


def test_a_row_about_a_hidden_record_does_not_show_and_does_not_count(world):
    with write_conn(world) as conn:
        network_bot = authenticate(conn, DEV_KEYS["network-bot"])
        service.create_person(conn, network_bot, "Paul audit")  # the label work
        service.create_household(conn, network_bot, "Audit Street 1")  # the label work
        ui = authenticate(conn, DEV_KEYS["ui"])
        day = today_utc()
        # The ui key holds no work: the rows of the network bot show to no one, and do not count.
        lines_ui = audit_summary.summary_lines(conn, ui)
        for line in lines_ui:
            assert line["key"] != "network-bot"
        assert audit_summary.day_rows(conn, ui, day, "network-bot") == []
        before = [(line["date"].isoformat(), line["key"], line["count"]) for line in lines_ui]
    # A second connection without autocommit: the delete of the rows rolls back, and the
    # counts of the ui key do not change.
    conn = psycopg.connect(world.conninfo, row_factory=psycopg.rows.dict_row)
    conn.execute(
        "DELETE FROM audit_log WHERE key_id = %s AND at >= %s",
        (network_bot.key_id, audit_summary.zone_floor(day, dt.UTC)),
    )
    after = [
        (line["date"].isoformat(), line["key"], line["count"])
        for line in audit_summary.summary_lines(conn, ui)
    ]
    conn.rollback()
    assert before == after
    # The operator of the CLI sees the rows of the network bot.
    lines_all = audit_summary.summary_lines(conn, None)
    assert line_of(lines_all, day, "network-bot")["count"] >= 2
    conn.close()


def test_a_key_without_the_field_group_sees_no_value_and_no_flag(world):
    with write_conn(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        p = service.create_person(conn, family_bot, "Lotte audit")["person"]["id"]
        # The person gets the label of the leak key, so the key sees the record.
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id)"
            " SELECT %s, id FROM entities WHERE type = 'label' AND display_name = 'leak-test'",
            (p,),
        )
        service.update_person(conn, family_bot, p, {"died": "2022"})
        service.set_channels(conn, family_bot, p, [{"kind": "phone", "value": "+31687654321"}])
        leak = authenticate(conn, DEV_KEYS["leak"])  # the fields relations and gender
        ui = authenticate(conn, DEV_KEYS["ui"])
        day = today_utc()
        rows_leak = audit_summary.day_rows(conn, leak, day, "family-bot")
        rows_ui = audit_summary.day_rows(conn, ui, day, "family-bot")
    death_leak = [
        r for r in rows_leak if r["tool"] == "update_person" and r["name"] == "Lotte audit"
    ]
    phone_leak = [r for r in rows_leak if r["tool"] == "set_channels"]
    death_ui = [r for r in rows_ui if r["tool"] == "update_person" and r["name"] == "Lotte audit"]
    phone_ui = [r for r in rows_ui if r["tool"] == "set_channels"]
    # The ui key holds the groups: the flags fire, and the values show.
    assert "deaths" in death_ui[0]["flags"]
    assert death_ui[0]["new"]["died"] == "2022"
    assert "phone numbers" in phone_ui[0]["flags"]
    # The leak key holds neither group: no value, and no flag that needs the group.
    assert "died" not in (death_leak[0]["new"] or {})
    assert "deaths" not in death_leak[0]["flags"]
    assert "channels" not in (phone_leak[0]["new"] or {})
    assert "phone numbers" not in phone_leak[0]["flags"]


def test_the_labels_of_a_gone_record_come_from_the_row(world):
    with write_conn(world) as conn:
        network_bot = authenticate(conn, DEV_KEYS["network-bot"])
        place = service.create_household(conn, network_bot, "Ghost audit 1")["place"]["id"]
        service.delete_place(conn, network_bot, place)
        ui = authenticate(conn, DEV_KEYS["ui"])
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        day = today_utc()
        # The place is gone, and the label is work: the ui key and the family bot see no row.
        assert audit_summary.day_rows(conn, ui, day, "network-bot") == []
        assert audit_summary.day_rows(conn, family_bot, day, "network-bot") == []
        # the network bot holds work: the row of the gone place shows, with the name of the row.
        rows = audit_summary.day_rows(conn, network_bot, day, "network-bot")
    gone = [r for r in rows if r["action"] == "delete" and r["name"] == "Ghost audit 1"]
    assert gone
    assert gone[0]["link"] is None
    # The store shows the labels the viewer holds.
    assert gone[0]["old"]["labels"] == ["work"]


def test_a_relation_row_needs_both_ends_visible(world, pool, monkeypatch):
    # The leak rule of the plan (admin-roles-audit-plan.md): a relation row needs both
    # ends visible. The row names both ends, so one end the key cannot see is a leak,
    # for a live relation and for a gone one.
    with write_conn(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        network_bot = authenticate(conn, DEV_KEYS["network-bot"])
        fam = service.create_person(conn, family_bot, "Fenna bridge")["person"]["id"]  # family
        wk = service.create_person(conn, network_bot, "Wendy bridge")["person"]["id"]  # work
        # A key that holds family and work links the family person to the work person.
        # A write key needs a default label for the entities it makes.
        make_key(
            conn,
            "bridge",
            world.ids["user:owner"],
            access="write",
            key_hash=hash_key("bridge-key"),
            fields=["relations"],
            default_label_id=world.ids["label:family"],
            labels=[world.ids["label:family"], world.ids["label:work"]],
        )
        bridge = authenticate(conn, "bridge-key")
        service.add_relation(conn, bridge, fam, "friend", wk)
        ui = authenticate(conn, DEV_KEYS["ui"])
        day = today_utc()
        # The ui key holds no work: it sees no row and no count for the relation.
        assert audit_summary.day_rows(conn, ui, day, "bridge") == []
        for line in audit_summary.summary_lines(conn, ui):
            assert line["key"] != "bridge"
        # The key of the row sees it: the row counts as a relation.
        rows = audit_summary.day_rows(conn, bridge, day, "bridge")
        assert [r for r in rows if r["kind"] == "relations"]
    # No page of the ui key holds the name of the work person.
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    c = make_client(pool)
    assert "Wendy bridge" not in c.get("/audit").text
    assert "Wendy bridge" not in c.get(f"/audit/day/{today_utc().isoformat()}?key=bridge").text


def test_the_detail_hides_the_groups_the_key_does_not_hold(world):
    # The leak key holds the fields relations and gender, and the label leak-test. The
    # rows below are visible to the key (the leak-test label), and the detail must hold
    # no address, no note text, no place notes and no properties of a person or a place:
    # the groups address, notes and properties are not held by the key.
    with write_conn(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        leak = authenticate(conn, DEV_KEYS["leak"])
        p = service.create_person(conn, family_bot, "Nelly leak", skills=["swimming"])["person"][
            "id"
        ]
        place = service.create_household(
            conn, family_bot, "Leak House", address={"country": "IL", "city": "Amsterdam"}
        )["place"]["id"]
        for entity_id in (p, place):
            conn.execute(
                "INSERT INTO entity_labels (entity_id, label_id)"
                " SELECT %s, id FROM entities WHERE type = 'label' AND display_name = 'leak-test'",
                (entity_id,),
            )
        # The leak key makes the notes, so the rows are visible to it. The text of a
        # note shows in the delete row of the note. The leak key holds no notes group,
        # so it cannot delete the notes: the notes get the family label, and the family bot
        # deletes them.
        n_person = service.add_note(conn, leak, "A note about Nelly leak.", linked_ids=[p])["note"][
            "id"
        ]
        n_place = service.add_note(
            conn, leak, "A place note about Leak House.", linked_ids=[place]
        )["note"]["id"]
        for note_id in (n_person, n_place):
            conn.execute(
                "INSERT INTO entity_labels (entity_id, label_id)"
                " SELECT %s, id FROM entities WHERE type = 'label' AND display_name = 'family'",
                (note_id,),
            )
        service.delete_note(conn, family_bot, n_person)
        service.delete_note(conn, family_bot, n_place)
        day = today_utc()
        rows = audit_summary.day_rows(conn, leak, day, "family-bot")
    person_rows = rows
    note_rows = rows
    person_create = [
        r for r in person_rows if r["tool"] == "create_person" and r["name"] == "Nelly leak"
    ]
    place_create = [
        r for r in person_rows if r["tool"] == "create_household" and r["name"] == "Leak House"
    ]
    note_deletes = [r for r in note_rows if r["tool"] == "delete_note"]
    # The rows show: the records and the notes are visible to the key.
    assert person_create and place_create and len(note_deletes) == 2
    # The words show (no group), and the groups do not. The person holds no properties,
    # and the place holds no properties and no address.
    for r in person_create + place_create:
        assert "name" in r["new"]
    assert person_create[0]["new"].get("properties") == {}
    house = place_create[0]["new"].get("properties") or {}
    assert "address" not in house
    # The note text and the place notes stay out. The date of a note shows (no group).
    for r in note_deletes:
        assert r["old"]
        assert "text" not in r["old"]
        assert "date" in r["old"]
    # The text of a note is a value of the notes group: the name of the delete row is
    # the word of the kind, and it holds no note text.
    for r in note_deletes:
        assert r["name"] == "note"


def test_an_unmapped_value_key_stays_out_whatever_its_type(world):
    # Fail closed: a value key that is not in the map stays out for a scoped viewer,
    # whatever its type. The operator of the CLI sees both keys, with their values.
    with write_conn(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        leak = authenticate(conn, DEV_KEYS["leak"])  # the fields relations and gender
        p = service.create_person(conn, family_bot, "Faye audit")["person"]["id"]
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id)"
            " SELECT %s, id FROM entities WHERE type = 'label' AND display_name = 'leak-test'",
            (p,),
        )
        # A row with an unknown scalar key and an unknown list key. The row holds the
        # user of the key, as the writers of the store do (migration 0030): the
        # summary groups the lines by the user of the key (decision 3 of step 1).
        conn.execute(
            "INSERT INTO audit_log (key_id, user_id, tool, action, target_type, target_id,"
            " new_values) VALUES (%s, %s, 'update_person', 'update', 'entity', %s, %s)",
            (
                family_bot.key_id,
                family_bot.user_id,
                p,
                json.dumps({"mystery_word": "shh", "mystery_list": ["a", "b"]}),
            ),
        )
        day = today_utc()
        leak_rows = audit_summary.day_rows(conn, leak, day, "family-bot")
        op_rows = audit_summary.day_rows(conn, None, day, "family-bot")
    leak_row = [r for r in leak_rows if r["tool"] == "update_person" and r["name"] == "Faye audit"]
    op_row = [r for r in op_rows if r["tool"] == "update_person" and r["name"] == "Faye audit"]
    assert leak_row and op_row
    # The scoped viewer sees neither unknown key.
    assert "mystery_word" not in leak_row[0]["new"]
    assert "mystery_list" not in leak_row[0]["new"]
    # The operator sees both, with their values.
    assert op_row[0]["new"]["mystery_word"] == "shh"
    assert op_row[0]["new"]["mystery_list"] == ["a", "b"]


# --- the paid split ------------------------------------------------------------------------


def test_without_the_paid_setting_the_pages_are_not_registered(pool, monkeypatch):
    monkeypatch.delenv("KENWEAVE_PAID", raising=False)
    c = make_client(pool)
    # The route is not registered: the GET gives the normal 404 of an unknown path.
    assert c.get("/audit").status_code == 404
    assert c.get("/no-such-path").status_code == 404
    # The Settings menu holds no link to the summary (the menus build of
    # 2026-12-16: the page /admin is gone). The paid hints (step 7) keep the
    # item with the badge "Pro", and it links to the feature page, not to the
    # summary.
    home = c.get("/").text
    assert 'href="/audit"' not in home
    assert '<a href="/features/audit">Audit log <span class="badge">Pro</span></a>' in home


def test_with_the_paid_setting_the_pages_open(pool, monkeypatch, world):
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    c = make_client(pool)
    html = c.get("/audit").text
    assert "Audit log" in html
    assert "family-bot" in html
    # The Settings menu gets the link when the paid setting is on.
    assert "/audit" in c.get("/").text
    # The day page of the line opens, and an unknown day gives 404.
    assert c.get(f"/audit/day/{today_utc().isoformat()}?key=family-bot").status_code == 200
    assert c.get("/audit/day/not-a-day").status_code == 404


def test_the_audit_page_shows_its_card(pool, monkeypatch):
    # Step 3 of the help plan: the page of ee/ gets its card through the hook
    # (ee_hook.page_cards), as it gets its routes. The card holds two copies:
    # the aside at the right and the fold below the heading (the plan, part
    # 1). The day page is a drill-down of one line: it holds no card.
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    c = make_client(pool)
    html = c.get("/audit").text
    assert "A row about a record the key cannot see does not show." in html
    assert html.count('class="page-aside"') == 1
    assert html.count('class="page-fold"') == 1
    day = c.get(f"/audit/day/{today_utc().isoformat()}?key=family-bot").text
    assert 'class="page-aside"' not in day
    assert 'class="page-fold"' not in day


def test_the_audit_guide_shows_with_the_feature_on(pool, monkeypatch):
    # The plan, part 3: the paid guide The audit log shows with the audit
    # feature, and the card links to the heading of the guide (the test list
    # of the plan).
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    c = make_client(pool)
    index = c.get("/help").text
    assert "The audit log" in index
    assert 'href="/help/the-audit-log"' in index
    guide = c.get("/help/the-audit-log")
    assert guide.status_code == 200
    ids = set(re.findall(r'<h2 id="([^"]+)"', guide.text))
    assert {"read-the-summary", "open-a-day"} <= ids
    html = c.get("/audit").text
    aside = html[html.index('class="page-aside"') :]
    assert 'href="/help/the-audit-log#read-the-summary"' in aside


def test_the_pages_show_the_words_and_the_json(pool, monkeypatch, world):
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    with write_conn(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        p = service.create_person(conn, family_bot, "Joris display")["person"]["id"]
        service.set_channels(conn, family_bot, p, [{"kind": "mail", "value": "joris@example.org"}])
        ui = authenticate(conn, DEV_KEYS["ui"])
        lines = audit_summary.summary_lines(conn, ui)
    c = make_client(pool)
    page = html.unescape(c.get("/audit").text)
    # The kinds column uses the words of the module: "1 note", not "1 notes".
    for line in lines:
        assert line["kinds_text"] in page
    assert not re.search(
        r"\b1 (relations|notes|changes|deletes|merges|new people|new places)\b", page
    )
    # The detail shows the values as JSON, not as Python text.
    day = html.unescape(c.get(f"/audit/day/{today_utc().isoformat()}?key=family-bot").text)
    assert '"value": "joris@example.org"' in day
    assert "'value'" not in day and "True" not in day


def test_the_member_role_gets_no_audit_page(pool, monkeypatch, world):
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    with write_conn(world) as conn:
        # A key of the kind agent: its scope role is member, whatever the role of
        # its user is (migration 0030). The audit page is no page for the key.
        make_key(
            conn,
            "audit-member",
            world.ids["user:owner"],
            key_hash=hash_key("audit-member-key"),
            fields=["relations"],
            labels=[world.ids["label:family"]],
        )
    c = make_client(pool, key="audit-member-key")
    assert c.get("/audit").status_code == 403
    # The web key (the role admin) opens the page.
    assert make_client(pool).get("/audit").status_code == 200


def test_the_audit_rows_keep_coming_without_the_setting(pool, monkeypatch, world):
    monkeypatch.delenv("KENWEAVE_PAID", raising=False)
    with write_conn(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        before = conn.execute("SELECT count(*) AS n FROM audit_log").fetchone()["n"]
        service.create_person(conn, family_bot, "Olivia audit")
        after = conn.execute("SELECT count(*) AS n FROM audit_log").fetchone()["n"]
    assert after == before + 1


def test_no_page_holds_a_key_value(pool, monkeypatch, world):
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    value = "ps_audit_987654321"
    with write_conn(world) as conn:
        make_key(
            conn,
            "audit-leak",
            world.ids["user:owner"],
            key_hash=hash_key(value),
            fields=["relations"],
        )
    c = make_client(pool)
    # The page and the day page show no key value, as the data pages do.
    assert value not in c.get("/audit").text
    assert value not in c.get(f"/audit/day/{today_utc().isoformat()}?key=family-bot").text
    assert value not in c.get("/keys").text


# --- the CLI --------------------------------------------------------------------------------


def test_the_cli_summary_gives_the_same_counts_as_the_module(pool, monkeypatch, world, capsys):
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    set_db_settings(monkeypatch, world)
    code = admin_cli.run(["audit", "summary", "--days", "7"])
    out = capsys.readouterr().out.strip().splitlines()
    with write_conn(world) as conn:
        lines = audit_summary.summary_lines(conn, None, days=7)
    assert code == 0
    assert len(out) == len(lines)
    # The page and the command call the same functions: the counts are the same.
    for text, line in zip(out, lines, strict=True):
        day, key, user, kind, count, kinds, flags = text.split("\t")
        assert day == line["date"].isoformat()
        assert key == line["key"]
        assert user == (line["user"] or "-")
        assert kind == line["kind"]
        assert int(count) == line["count"]
        assert kinds == line["kinds_text"]
        assert flags == ", ".join(line["flags"])


def test_the_cli_rows_of_a_line(pool, monkeypatch, world, capsys):
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    set_db_settings(monkeypatch, world)
    with write_conn(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        service.create_person(conn, family_bot, "Rowan audit")
    code = admin_cli.run(["audit", "rows", "--day", today_utc().isoformat(), "--key", "family-bot"])
    out = capsys.readouterr().out
    assert code == 0
    row = [line for line in out.splitlines() if "Rowan audit" in line]
    assert row
    # The columns: the time, the key, the tool, the action, the name, the requester,
    # the flags, old, new.
    parts = row[0].split("\t")
    assert parts[1] == "family-bot"
    assert parts[2] == "create_person"
    assert parts[3] == "create"
    assert parts[4] == "Rowan audit"
    assert parts[5] == "not given"
    assert parts[8] != "-"  # the new values of the create row
    # The new values hold the labels the record got, as the store shows them.
    assert '"labels": ["family"]' in out


def test_the_rows_of_the_cli_sit_under_operator(monkeypatch, world, capsys):
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    set_db_settings(monkeypatch, world)
    with write_conn(world) as conn:
        # A row without a key: a write of the CLI, as the fix of channels makes it.
        p = conn.execute("SELECT id FROM entities WHERE display_name = 'Rowan audit'").fetchone()
        if p is None:
            # The test makes its own row: the suite distributes the tests over
            # the workers, and each worker holds its own world, so the row of
            # the test above may sit in another world. The row of the create
            # stays under family-bot: the summary of the operator does not hold
            # it, and the count "1 change" stays.
            family_bot = authenticate(conn, DEV_KEYS["family-bot"])
            service.create_person(conn, family_bot, "Rowan audit")
            p = conn.execute(
                "SELECT id FROM entities WHERE display_name = 'Rowan audit'"
            ).fetchone()
        conn.execute(
            "INSERT INTO audit_log (key_id, tool, action, target_type, target_id, new_values)"
            " VALUES (NULL, 'channels_fix', 'update', 'entity', %s, %s)",
            (p["id"], '{"channels": []}'),
        )
    code = admin_cli.run(["audit", "summary", "--days", "1", "--key", "operator"])
    out = capsys.readouterr().out
    assert code == 0
    assert "operator" in out
    assert "1 change" in out


def test_the_cli_refuses_the_group_without_the_setting(monkeypatch, world, capsys):
    monkeypatch.delenv("KENWEAVE_PAID", raising=False)
    set_db_settings(monkeypatch, world)
    # The parser registers no `audit` group: the command is no command of the parser.
    with pytest.raises(SystemExit) as exc:
        admin_cli.run(["audit", "summary"])
    assert exc.value.code == 2
    assert "audit" in capsys.readouterr().err


# --- the source rows on the day page (the plan of the source rows) -----------------------
#
# A write with a `source` makes two audit rows in one transaction: the row of the record
# and the row of the source, with the same time, key, target type and target ID. The day
# page and the summary merge the source row into the row of its record. The sessions
# below commit after each call, as the MCP server and the web app do: one call, one
# transaction, one value of `now()`.


def test_a_note_with_a_source_shows_one_line_with_the_source(world, pool, monkeypatch):
    # A work session of a bot key: the note with a source. The day page shows one line
    # with the source, and the summary counts the note once.
    with session(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        ui = authenticate(conn, DEV_KEYS["ui"])
        p = service.create_person(conn, family_bot, "Palm audit")["person"]["id"]
        conn.commit()
        day = today_utc()
        before = line_of(audit_summary.summary_lines(conn, ui), day, "family-bot")
        note = service.add_note(
            conn,
            family_bot,
            "A note of the palm audit.",
            linked_ids=[p],
            source={"kind": "from_person", "purpose": "Heard at the family visit."},
        )["note"]["id"]
        conn.commit()
        after = line_of(audit_summary.summary_lines(conn, ui), day, "family-bot")
        rows_ui = audit_summary.day_rows(conn, ui, day, "family-bot")
        rows_bot = audit_summary.day_rows(conn, family_bot, day, "family-bot")
    # The summary counts the note once: the source row does not count.
    assert after["count"] == before["count"] + 1
    assert after["kinds"].get("notes", 0) == before["kinds"].get("notes", 0) + 1
    # One line for the note, with the source after the labels, for the viewer of the
    # page and for the writer. The name of a note row is the ID of the note. The leak
    # rule of the sources (the GDPR plan, part 1): a key reads the group notes, so it
    # sees the kind of the source, and the purpose hides, as get_person hides it.
    for rows in (rows_ui, rows_bot):
        notes = [r for r in rows if r["tool"] == "add_note" and str(r["name"]) == str(note)]
        assert len(notes) == 1
        assert notes[0]["kind"] == "notes"
        assert notes[0]["new"]["source"] == ["from_person"]
    # The day page of the key holds no text of the purpose: one line, not two, and the
    # purpose of the source hides from the key.
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    c = make_client(pool)
    page = html.unescape(c.get(f"/audit/day/{day.isoformat()}?key=family-bot").text)
    assert "Heard at the family visit." not in page


def test_set_person_with_a_new_source_on_an_existing_person_shows_one_line(
    world, pool, monkeypatch
):
    # A work session of a bot key: a change with a new source on a person that exists.
    # One line with the source, 1 change in the summary, and no flag "new records".
    with session(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        ui = authenticate(conn, DEV_KEYS["ui"])
        p = service.create_person(conn, family_bot, "Quill audit")["person"]["id"]
        conn.commit()
        day = today_utc()
        before = line_of(audit_summary.summary_lines(conn, ui), day, "family-bot")
        service.set_person(
            conn,
            family_bot,
            p,
            skills=["Quill craft"],
            source={
                "kind": "web",
                "url": "https://example.invalid/quill",
                "purpose": "The quill call reported it.",
            },
        )
        conn.commit()
        after = line_of(audit_summary.summary_lines(conn, ui), day, "family-bot")
        rows = audit_summary.day_rows(conn, ui, day, "family-bot")
    # The summary counts the change once: the source row does not count.
    assert after["kinds"].get("changes", 0) == before["kinds"].get("changes", 0) + 1
    # One line: the row of the record shows the source, and no second line of the source
    # shows with the flag "new records". The leak rule of the sources (the GDPR plan,
    # part 1): a key sees the kind only; the url and the purpose hide.
    updates = [r for r in rows if r["tool"] == "update_person" and r["name"] == "Quill audit"]
    assert len(updates) == 1
    assert updates[0]["new"]["source"] == ["web"]
    assert "new records" not in updates[0]["flags"]
    assert not [r for r in rows if r["tool"] == "set_person" and r["name"] == "Quill audit"]
    # The day page of the key holds no text of the url and of the purpose.
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    c = make_client(pool)
    page = html.unescape(c.get(f"/audit/day/{day.isoformat()}?key=family-bot").text)
    assert "https://example.invalid/quill" not in page
    assert "The quill call reported it." not in page


def test_set_person_with_two_fields_and_two_sources_shows_both(world, pool, monkeypatch):
    # A work session of a bot key: one call with two new values. The call writes one
    # source row for each value, and one line shows both sources.
    with session(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        p = service.create_person(conn, family_bot, "Rill audit")["person"]["id"]
        conn.commit()
        service.set_person(
            conn,
            family_bot,
            p,
            skills=["Rill craft"],
            interests=["Rill games"],
            source={"kind": "from_person", "purpose": "Two values in one call."},
        )
        conn.commit()
        day = today_utc()
        rows = audit_summary.day_rows(conn, family_bot, day, "family-bot")
    updates = [r for r in rows if r["tool"] == "update_person" and r["name"] == "Rill audit"]
    assert len(updates) == 1
    # One line with both sources: the record row got two source rows of the call. The
    # leak rule of the sources (the GDPR plan, part 1): a key sees the kind only.
    assert updates[0]["new"]["source"] == ["from_person", "from_person"]
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    c = make_client(pool)
    page = html.unescape(c.get(f"/audit/day/{day.isoformat()}?key=family-bot").text)
    # The row of the record is the one row of the call, and the purpose of the source
    # hides from the key.
    assert "Two values in one call." not in page


def test_a_source_added_later_gets_its_own_line_with_the_word_source(world):
    # A work session of a bot key: a member_of link without a source, and a later call
    # that adds a source to the link that exists. The source row has no record row in
    # the same transaction: it gets its own line, with the word "source", and it counts
    # once as "changes". The line shows to the operator: a relation row needs both ends
    # in the row, and the source row holds no ends (the leak rule of the relation rows).
    with session(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        gym = str(
            conn.execute(
                "SELECT id FROM entities WHERE type = 'place' AND display_name = 'Fit Gym'"
            ).fetchone()["id"]
        )
        jan = service.create_person(conn, family_bot, "Sable audit")["person"]["id"]
        conn.commit()
        service.add_relation(conn, family_bot, jan, "member_of", gym)
        conn.commit()
        day = today_utc()
        before = line_of(
            audit_summary.summary_lines(conn, None, key_name="family-bot"), day, "family-bot"
        )
        service.add_relation(
            conn,
            family_bot,
            jan,
            "member_of",
            gym,
            source={"kind": "from_person", "purpose": "The later call said it."},
        )
        conn.commit()
        after = line_of(
            audit_summary.summary_lines(conn, None, key_name="family-bot"), day, "family-bot"
        )
        rows = audit_summary.day_rows(conn, None, day, "family-bot")
    # The source row alone counts once as "changes", and no longer as a relation.
    assert after["kinds"].get("changes", 0) == before["kinds"].get("changes", 0) + 1
    assert after["kinds"].get("relations", 0) == before["kinds"].get("relations", 0)
    # One line with the word "source", and no flag "new records", also for the operator.
    sources = [r for r in rows if r["tool"] == "add_relation" and (r["new"] or {}).get("source")]
    assert len(sources) == 1
    assert sources[0]["new"]["source"] == ["from_person, The later call said it."]
    assert sources[0]["kind"] == "changes"
    assert sources[0]["flags"] == []
    # The line of the first call stays a relation line, without a source.
    links = [
        r
        for r in rows
        if r["tool"] == "add_relation" and r["name"] == "Sable audit member_of Fit Gym"
    ]
    assert len(links) == 1
    assert links[0]["kind"] == "relations"


def test_a_note_without_a_source_stays_one_line(world):
    # A work session of a bot key: a note without a source. One line, as now, and no
    # source entry in the values.
    with session(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        p = service.create_person(conn, family_bot, "Tarn audit")["person"]["id"]
        conn.commit()
        note = service.add_note(conn, family_bot, "A note of the tarn audit.", linked_ids=[p])[
            "note"
        ]["id"]
        conn.commit()
        day = today_utc()
        rows = audit_summary.day_rows(conn, family_bot, day, "family-bot")
    notes = [r for r in rows if r["tool"] == "add_note" and str(r["name"]) == str(note)]
    assert len(notes) == 1
    assert notes[0]["kind"] == "notes"
    assert "source" not in (notes[0]["new"] or {})


def test_a_key_that_cannot_see_the_person_sees_no_source_and_no_count(world, pool, monkeypatch):
    # The leak rule (the rule of the audit page, and the GDPR plan, part 1): a source row
    # passes _row_visible before the merge, as each row does. A viewer key that cannot
    # see the person of the source sees no source and no count, also not in a merged
    # line. The leak rule of the sources (_source_rows_for of the core): a key that reads
    # the group of the source sees the kind only, and never the url and the purpose.
    with session(world) as conn:
        network_bot = authenticate(conn, DEV_KEYS["network-bot"])
        ui = authenticate(conn, DEV_KEYS["ui"])
        day = today_utc()
        p = service.create_person(conn, network_bot, "Vera work")["person"]["id"]
        conn.commit()
        service.set_person(
            conn,
            network_bot,
            p,
            skills=["Work craft"],
            source={"kind": "from_person", "purpose": "The work call said it."},
        )
        conn.commit()
        # The ui key holds no work: it sees no row and no count, the record row and the
        # source row together.
        assert audit_summary.day_rows(conn, ui, day, "network-bot") == []
        for line in audit_summary.summary_lines(conn, ui):
            assert line["key"] != "network-bot"
        # The writer sees the merged line: one line with the kind of the source, and no
        # text of the purpose.
        rows = audit_summary.day_rows(conn, network_bot, day, "network-bot")
        updates = [r for r in rows if r["tool"] == "update_person" and r["name"] == "Vera work"]
        assert len(updates) == 1
        assert updates[0]["new"]["source"] == ["from_person"]
    # The day page of the ui key holds no text of the source.
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    c = make_client(pool)
    page = html.unescape(c.get(f"/audit/day/{day.isoformat()}?key=network-bot").text)
    assert "The work call said it." not in page


def test_a_key_without_the_channels_group_sees_no_source(world, pool, monkeypatch):
    # The leak rule of the sources (the GDPR plan, part 1, as _source_rows_for of the
    # core decides it): a source shows only where its value shows. The source of the
    # field channels needs the group channels. A key that does not hold the group sees
    # no source: the merged line has no "source" entry, and the page holds no text of
    # the channel and of the source.
    with session(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        p = service.create_person(conn, family_bot, "Chan audit")["person"]["id"]
        conn.commit()
        # A key of the kind person that holds the family label and no channels: it
        # opens the audit page and sees the rows of the family bot. The user of the
        # key holds the role admin (migration 0030).
        label_id = conn.execute(
            "SELECT id FROM entities WHERE type = 'label' AND display_name = 'family'"
        ).fetchone()["id"]
        make_key(
            conn,
            "audit-nochan",
            world.ids["user:owner"],
            key_hash=hash_key("audit-nochan-key"),
            kind="person",
            fields=["relations"],
            default_label_id=label_id,
            labels=[label_id],
        )
        conn.commit()
        service.set_person(
            conn,
            family_bot,
            p,
            add_channels=[{"kind": "mail", "value": "chan@example.invalid"}],
            source={"kind": "from_person", "purpose": "The channel call said it."},
        )
        conn.commit()
        day = today_utc()
        nochan = authenticate(conn, "audit-nochan-key")
        rows = audit_summary.day_rows(conn, nochan, day, "family-bot")
    channels = [r for r in rows if r["tool"] == "set_channels" and r["name"] == "Chan audit"]
    assert len(channels) == 1
    # The merged line has no source entry, and the channels value stays out: the key
    # does not read the group channels.
    assert "source" not in (channels[0]["new"] or {})
    assert "channels" not in (channels[0]["new"] or {})
    # The page of the key holds no text of the channel and of the source.
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    c = make_client(pool, key="audit-nochan-key")
    page = html.unescape(c.get(f"/audit/day/{day.isoformat()}?key=family-bot").text)
    assert "chan@example.invalid" not in page
    assert "The channel call said it." not in page


def test_the_operator_sees_the_kind_the_url_and_the_purpose(world):
    # The leak rule of the sources (the GDPR plan, part 1): a key never sees the url and
    # the purpose of a source, as get_person gives them nowhere. The operator of the CLI
    # has no scope and sees the whole source: the kind, the url and the purpose.
    with session(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        p = service.create_person(conn, family_bot, "Omar audit")["person"]["id"]
        conn.commit()
        service.set_person(
            conn,
            family_bot,
            p,
            skills=["Omar craft"],
            source={
                "kind": "web",
                "url": "https://example.invalid/omar",
                "purpose": "The operator check.",
            },
        )
        conn.commit()
        day = today_utc()
        rows = audit_summary.day_rows(conn, None, day, "family-bot")
    updates = [r for r in rows if r["tool"] == "update_person" and r["name"] == "Omar audit"]
    assert len(updates) == 1
    assert updates[0]["new"]["source"] == ["web, https://example.invalid/omar, The operator check."]


def test_a_source_row_alone_that_the_viewer_cannot_read_shows_no_line_and_counts_nothing(world):
    # The leak rule of the sources (the GDPR plan, part 1, as _source_rows_for of the
    # core decides it): a source shows only where its value shows. The source of a
    # member_of link needs the group relations. A source row alone shows no line and
    # gives no count to a key that does not read the group relations.
    with session(world) as conn:
        family_bot = authenticate(conn, DEV_KEYS["family-bot"])
        gym = str(
            conn.execute(
                "SELECT id FROM entities WHERE type = 'place' AND display_name = 'Fit Gym'"
            ).fetchone()["id"]
        )
        nils = service.create_person(conn, family_bot, "Nils audit")["person"]["id"]
        conn.commit()
        service.add_relation(conn, family_bot, nils, "member_of", gym)
        conn.commit()
        # A key that sees the link (the labels family and daycare) and holds no
        # relations.
        label_ids = [
            str(r["id"])
            for r in conn.execute(
                "SELECT id FROM entities WHERE type = 'label' AND display_name = ANY(%s)",
                (["family", "daycare"],),
            ).fetchall()
        ]
        make_key(
            conn,
            "audit-norel",
            world.ids["user:owner"],
            key_hash=hash_key("audit-norel-key"),
            fields=["notes"],
            labels=label_ids,
        )
        conn.commit()
        viewer = authenticate(conn, "audit-norel-key")
        day = today_utc()
        before = line_of(
            audit_summary.summary_lines(conn, viewer, key_name="family-bot"), day, "family-bot"
        )
        service.add_relation(
            conn,
            family_bot,
            nils,
            "member_of",
            gym,
            source={"kind": "from_person", "purpose": "The hidden source."},
        )
        conn.commit()
        after = line_of(
            audit_summary.summary_lines(conn, viewer, key_name="family-bot"), day, "family-bot"
        )
        rows = audit_summary.day_rows(conn, viewer, day, "family-bot")
    # The counts stay: the source row alone gives no count to the viewer.
    assert after["kinds"] == before["kinds"]
    assert after["count"] == before["count"]
    # No line with the source: the source row of the link does not show.
    assert not [r for r in rows if r["tool"] == "add_relation" and (r["new"] or {}).get("source")]
    # The line of the link itself stays visible: the key sees both ends.
    links = [r for r in rows if r["tool"] == "add_relation" and "Nils audit" in str(r["name"])]
    assert len(links) == 1
