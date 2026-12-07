"""add_event and find_event (docs/plans/done/phase-1-plan.md, section 5)."""

import datetime as dt

import pytest

from kenweave import events, service

D = dt.date


def code_of(call, *args, **kw):
    with pytest.raises(service.StoreError) as error:
        call(*args, **kw)
    return error.value.code


def audit(conn, target_id):
    rows = conn.execute(
        "SELECT tool, action, target_type FROM audit_log WHERE target_id = %s ORDER BY id",
        (target_id,),
    ).fetchall()
    return [(r["tool"], r["action"], r["target_type"]) for r in rows]


def test_add_event_with_place_and_people(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    out = events.add_event(
        conn,
        family_bot,
        "Spring picnic",
        date=D(2027, 4, 10),
        description="At the park",
        place_id=ids["gym"],
        people_ids=[ids["dana"], ids["yara"]],
    )
    ev = out["event"]
    assert out["created"] and ev["name"] == "Spring picnic" and ev["date"] == "2027-04-10"
    assert ev["description"] == "At the park" and ev["end_date"] is None
    assert ev["place"]["id"] == ids["gym"]
    assert {p["id"] for p in ev["people"]} == {ids["dana"], ids["yara"]}
    # The default label of the key applies, and each write has an audit row.
    labels = conn.execute(
        "SELECT label_id FROM entity_labels WHERE entity_id = %s", (ev["id"],)
    ).fetchall()
    assert [str(r["label_id"]) for r in labels] == [family_bot.default_label_id]
    assert audit(conn, ev["id"]) == [("add_event", "create", "entity")]
    rels = conn.execute(
        "SELECT predicate FROM relations WHERE object_id = %s OR subject_id = %s",
        (ev["id"], ev["id"]),
    ).fetchall()
    assert sorted(r["predicate"] for r in rels) == ["attends", "attends", "held_at"]
    assert conn.execute(
        "SELECT count(*) AS n FROM audit_log WHERE tool = 'add_relation' AND target_id IN"
        " (SELECT id FROM relations WHERE object_id = %s OR subject_id = %s)",
        (ev["id"], ev["id"]),
    ).fetchone() == {"n": 3}


def test_a_repeat_call_adds_only_new_people_and_keeps_the_rest(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    first = events.add_event(
        conn, family_bot, "Repeat Party", date=D(2027, 5, 1), people_ids=[ids["dana"]]
    )
    again = events.add_event(
        conn,
        family_bot,
        "repeat   party".replace("   ", " "),
        date=D(2027, 5, 1),
        description="ignored",
        place_id=ids["gym"],
        people_ids=[ids["dana"], ids["dov"]],
    )
    assert not again["created"] and again["event"]["id"] == first["event"]["id"]
    assert {p["id"] for p in again["event"]["people"]} == {ids["dana"], ids["dov"]}
    assert again["event"]["place"]["id"] == ids["gym"]
    assert again["event"]["description"] is None and again["event"]["name"] == "Repeat Party"
    # The same name with another date, or with no date, is a new event.
    other = events.add_event(conn, family_bot, "Repeat Party", date=D(2027, 5, 2))
    nodate = events.add_event(conn, family_bot, "Repeat Party")
    assert other["created"] and nodate["created"]
    assert not events.add_event(conn, family_bot, "Repeat Party")["created"]


def test_add_event_refusals(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    assert code_of(events.add_event, conn, family_bot, "  ") == "invalid_input"
    assert (
        code_of(events.add_event, conn, family_bot, "X", end_date=D(2027, 1, 1)) == "invalid_input"
    )
    assert (
        code_of(events.add_event, conn, family_bot, "X", date=D(2027, 2, 1), end_date=D(2027, 1, 1))
        == "invalid_input"
    )
    assert (
        code_of(events.add_event, conn, family_bot, "X", people_ids=[ids["gym"]]) == "invalid_input"
    )
    assert code_of(events.add_event, conn, family_bot, "X", place_id=ids["dana"]) == "invalid_input"
    assert code_of(events.add_event, conn, scope_of("cos-bot"), "X") == "read_only"
    no_rel = custom_scope(ids, ["dana"], fields=("gender",), write=True)
    assert code_of(events.add_event, conn, no_rel, "X") == "forbidden_field"
    narrow = custom_scope(ids, ["dana"], write=True)
    assert code_of(events.add_event, conn, narrow, "X", people_ids=[ids["jan"]]) == "not_found"
    assert code_of(events.add_event, conn, narrow, "X", place_id=ids["gym"]) == "not_found"
    n = conn.execute("SELECT count(*) AS n FROM entities WHERE display_name = 'X'").fetchone()
    assert n["n"] == 0


def test_the_source_note_goes_into_the_audit_rows(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    note = service.add_note(conn, family_bot, "Dana told me about the picnic.")["note"]
    ev = events.add_event(
        conn, family_bot, "Note Picnic", people_ids=[ids["dana"]], source_id=note["id"]
    )["event"]
    row = conn.execute(
        "SELECT note_id FROM audit_log WHERE target_id = %s AND tool = 'add_event'", (ev["id"],)
    ).fetchone()
    assert str(row["note_id"]) == note["id"]


def test_find_event_by_name_date_place_and_person(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    a = events.add_event(
        conn,
        family_bot,
        "Alpha Fair",
        date=D(2027, 6, 1),
        place_id=ids["gym"],
        people_ids=[ids["dana"]],
    )["event"]
    b = events.add_event(conn, family_bot, "Beta Fair", date=D(2027, 8, 1))["event"]
    c = events.add_event(conn, family_bot, "Gamma Fair")["event"]
    found = events.find_event(conn, family_bot, query="fair")
    # Equal scores: the newest date first, and an event with no date last.
    assert [e["event"]["id"] for e in found] == [b["id"], a["id"], c["id"]]
    assert events.find_event(conn, family_bot, query="Alpha Far")[0]["event"]["id"] == a["id"]
    assert events.find_event(conn, family_bot, query="Alpha Fair")[0]["score"] == 1.0
    in_june = events.find_event(conn, family_bot, date_from=D(2027, 6, 1), date_to=D(2027, 7, 1))
    assert [e["event"]["id"] for e in in_june] == [a["id"]]
    assert [e["event"]["id"] for e in events.find_event(conn, family_bot, place_id=ids["gym"])] == [
        a["id"]
    ]
    by_person = events.find_event(conn, family_bot, person_id=ids["dana"])
    assert [e["event"]["id"] for e in by_person] == [a["id"]]


def test_find_event_order_and_events_without_a_date(conn, scope_of):
    family_bot = scope_of("family-bot")
    old = events.add_event(conn, family_bot, "Order Show", date=D(2027, 1, 1))["event"]
    new = events.add_event(conn, family_bot, "Order Show", date=D(2027, 9, 1))["event"]
    none = events.add_event(conn, family_bot, "Order Show")["event"]
    out = events.find_event(conn, family_bot, query="Order Show")
    assert [e["event"]["id"] for e in out] == [new["id"], old["id"], none["id"]]
    newest = events.find_event(conn, family_bot, limit=50)
    dates = [e["event"]["date"] for e in newest]
    dated = [d for d in dates if d]
    assert dated == sorted(dated, reverse=True)
    assert dates.index(None) >= len(dated)


def test_find_event_finds_the_seed_party_by_description_and_name(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    assert (
        events.find_event(conn, family_bot, query="summer party")[0]["event"]["id"] == ids["party"]
    )
    assert events.find_event(conn, family_bot, query="summer party")[0]["event"]["people"] == []
    # Dana met someone at the party. She has no `attends` link to it.
    assert events.find_event(conn, family_bot, person_id=ids["dana"]) == []


def test_hidden_people_and_places_are_absent(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    ev = events.add_event(
        conn,
        family_bot,
        "Mixed Guests",
        place_id=ids["gym"],
        people_ids=[ids["dana"], ids["jan"]],
    )["event"]
    # The new event has the label of the family bot, which is family.
    wide = custom_scope(ids, ["dana"], fields=("relations",))
    assert events.find_event(conn, wide, query="Mixed Guests") == []
    cos_bot = scope_of("cos-bot")
    seen = events.find_event(conn, cos_bot, query="Mixed Guests")[0]["event"]
    assert seen["id"] == ev["id"]
    assert seen["place"] is None
    assert {p["id"] for p in seen["people"]} == {ids["jan"]}


def test_without_relations_only_the_core_fields_show(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    ev = events.add_event(
        conn,
        family_bot,
        "Core Fields",
        date=D(2027, 3, 3),
        place_id=ids["gym"],
        people_ids=[ids["jan"]],
    )["event"]
    label = conn.execute(
        "SELECT label_id FROM entity_labels WHERE entity_id = %s", (ev["id"],)
    ).fetchone()["label_id"]
    plain = custom_scope(ids, [], fields=("gender",))
    conn.execute("INSERT INTO key_labels (key_id, label_id) VALUES (%s, %s)", (plain.key_id, label))
    plain = type(plain)(**{**plain.__dict__, "label_ids": (*plain.label_ids, str(label))})
    out = events.find_event(conn, plain, query="Core Fields")
    inner = out[0]["event"]
    assert inner["name"] == "Core Fields" and inner["date"] == "2027-03-03"
    assert "place" not in inner and "people" not in inner
    assert code_of(events.find_event, conn, plain, place_id=ids["gym"]) == "forbidden_field"
    assert code_of(events.find_event, conn, plain, person_id=ids["jan"]) == "forbidden_field"


def test_find_event_filters_must_be_visible_and_valid(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    assert code_of(events.find_event, conn, family_bot, place_id=ids["dana"]) == "invalid_input"
    assert code_of(events.find_event, conn, family_bot, person_id=ids["gym"]) == "not_found"
    narrow = custom_scope(ids, ["dana"], fields=("relations",))
    assert code_of(events.find_event, conn, narrow, person_id=ids["jan"]) == "not_found"
    assert (
        code_of(events.find_event, conn, family_bot, date_from=D(2027, 2, 1), date_to=D(2027, 1, 1))
        == "invalid_input"
    )


def test_find_event_logs_a_miss_only_for_a_text_query(conn, scope_of):
    family_bot = scope_of("family-bot")

    def count():
        return conn.execute("SELECT count(*) AS n FROM search_misses").fetchone()["n"]

    before = count()
    events.find_event(conn, family_bot, date_from=D(2100, 1, 1), log_miss=True)
    assert count() == before
    events.find_event(
        conn, family_bot, query="Nonexistent Gala", date_from=D(2100, 1, 1), log_miss=True
    )
    last = conn.execute("SELECT * FROM search_misses ORDER BY id DESC LIMIT 1").fetchone()
    assert (last["tool"], last["query"]) == ("find_event", "Nonexistent Gala")
    assert last["filters"] == {"date_from": "2100-01-01"}


def test_the_database_refuses_a_bad_event_date(conn):
    with pytest.raises(Exception, match="entities_event_dates_check"):
        conn.execute(
            "INSERT INTO entities (type, display_name, properties)"
            " VALUES ('event', 'Bad', '{\"date\": \"tomorrow\"}')"
        )


def test_a_hidden_place_does_not_block_a_visible_place(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    ev = events.add_event(conn, family_bot, "Hall Night", date=D(2027, 9, 9), place_id=ids["gym"])
    hall = service.create_household(conn, family_bot, name="Other Hall")["place"]["id"]
    own = {"ev": ev["event"]["id"], "hall": hall}
    narrow = custom_scope(own, ["ev", "hall"], fields=("relations",), write=True)
    out = events.add_event(conn, narrow, "Hall Night", date=D(2027, 9, 9), place_id=hall)
    # The key cannot see the gym. It gets its own place and learns nothing about the gym.
    assert not out["created"] and out["event"]["place"]["id"] == hall
    top = events.find_event(conn, family_bot, query="Hall Night")[0]["event"]
    assert top["place"]["id"] == ids["gym"]
