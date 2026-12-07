"""The audit summary: the paid page and the CLI, over the rows of the audit log.

The module has a database of its own, as `test_web.py`: the writes commit, and the tests
share the 30-day window of the zone. The display zone is UTC in this module, as without
the setting KENWEAVE_UI_TZ.
"""

import datetime as dt
import html
import json
import re

import psycopg
import pytest
from starlette.testclient import TestClient

from kenweave import admin_cli, merge, service
from kenweave.db import make_pool
from kenweave.migrate import migrate
from kenweave.scope import authenticate, hash_key
from kenweave.seed import DEV_KEYS, load
from kenweave.web.app import build_ui_app

from .conftest import ROOT, World, _fresh_database, set_db_settings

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
        load(conn)
    return World(url, {})


@pytest.fixture(scope="module")
def pool(world):
    pool = make_pool(world.conninfo)
    yield pool
    pool.close()


def make_client(pool, key=DEV_KEYS["ui"]):
    app = build_ui_app(pool, key, hosts=(HOST, "localhost:8090"))
    return TestClient(app, base_url=ORIGIN, follow_redirects=False)


def today_utc() -> dt.date:
    return dt.datetime.now(dt.UTC).date()


def line_of(lines, day, key):
    found = [line for line in lines if line["date"] == day and line["key"] == key]
    assert len(found) == 1
    return found[0]


def write_conn(world):
    return psycopg.connect(world.conninfo, row_factory=psycopg.rows.dict_row, autocommit=True)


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
        default_label_id = conn.execute(
            "SELECT id FROM entities WHERE type = 'label' AND display_name = 'family'"
        ).fetchone()["id"]
        key_id = conn.execute(
            "INSERT INTO keys (name, key_hash, access, role, fields, default_label_id)"
            " VALUES ('bridge', %s, 'write', 'member', %s, %s) RETURNING id",
            (hash_key("bridge-key"), ["relations"], default_label_id),
        ).fetchone()["id"]
        for label in ("family", "work"):
            conn.execute(
                "INSERT INTO key_labels (key_id, label_id)"
                " SELECT %s, id FROM entities WHERE type = 'label' AND display_name = %s",
                (key_id, label),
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
        # A row with an unknown scalar key and an unknown list key.
        conn.execute(
            "INSERT INTO audit_log (key_id, tool, action, target_type, target_id, new_values)"
            " VALUES (%s, 'update_person', 'update', 'entity', %s, %s)",
            (family_bot.key_id, p, json.dumps({"mystery_word": "shh", "mystery_list": ["a", "b"]})),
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
    # The admin index holds no link to the summary.
    assert "/audit" not in c.get("/admin").text


def test_with_the_paid_setting_the_pages_open(pool, monkeypatch, world):
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    c = make_client(pool)
    html = c.get("/audit").text
    assert "Audit summary" in html
    assert "family-bot" in html
    # The admin index gets the link when the paid setting is on.
    assert "/audit" in c.get("/admin").text
    # The day page of the line opens, and an unknown day gives 404.
    assert c.get(f"/audit/day/{today_utc().isoformat()}?key=family-bot").status_code == 200
    assert c.get("/audit/day/not-a-day").status_code == 404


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
        # A key without the role admin: the audit page is no page for the key.
        conn.execute(
            "INSERT INTO keys (name, key_hash, access, role, fields)"
            " VALUES ('audit-member', %s, 'read', 'member', %s)",
            (hash_key("audit-member-key"), ["relations"]),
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
        conn.execute(
            "INSERT INTO keys (name, key_hash, access, role, fields)"
            " VALUES ('audit-leak', %s, 'read', 'member', %s)",
            (value, ["relations"]),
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
        day, key, kind, count, kinds, flags = text.split("\t")
        assert day == line["date"].isoformat()
        assert key == line["key"]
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
