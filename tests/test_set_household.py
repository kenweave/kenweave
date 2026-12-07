"""The household through set_place (v0.21.0: a household is a category of the place, B1)."""

import datetime as dt

import pytest

from kenweave import service

D = dt.date
ADDR = {"street": "Plan Road 7", "postal_code": "1234 AB", "city": "Delft", "country": "NL"}
# The store adds the name of the country to the address that it shows.
ADDR_OUT = {**ADDR, "country_name": "Netherlands"}


def code_of(*args, **kw):
    with pytest.raises(service.StoreError) as error:
        service.set_place(*args, category="household", **kw)
    return error.value.code


def place_code(*args, **kw):
    with pytest.raises(service.StoreError) as error:
        service.set_place(*args, category="gym", **kw)
    return error.value.code


def household(conn, scope, **kw):
    return service.set_place(conn, scope, category="household", **kw)


def person(conn, scope, name):
    return service.create_person(conn, scope, name=name)["person"]["id"]


def tools_of(conn, target_id):
    rows = conn.execute("SELECT tool FROM audit_log WHERE target_id = %s ORDER BY id", (target_id,))
    return [r["tool"] for r in rows]


def test_make_a_household_with_members(conn, scope_of):
    family_bot = scope_of("family-bot")
    a, b = person(conn, family_bot, "Anna Plan"), person(conn, family_bot, "Bram Plan")
    out = household(
        conn,
        family_bot,
        address=ADDR,
        add_members=[{"person_id": a, "start_date": D(2026, 1, 1)}, {"person_id": b}],
    )
    assert out["created"]
    assert out["place"]["name"] == "Plan Road 7, Delft" and out["place"]["address"] == ADDR_OUT
    assert {m["person"]["id"] for m in out["members"]} == {a, b}
    assert all(m["role"] is None for m in out["members"])
    assert {p["id"] for p in out["added"]} == {a, b} and out["ended"] == []
    assert tools_of(conn, out["place"]["id"]) == ["set_place"]
    # The default label of the key applies.
    labels = conn.execute(
        "SELECT label_id FROM entity_labels WHERE entity_id = %s", (out["place"]["id"],)
    )
    assert [str(r["label_id"]) for r in labels] == [family_bot.default_label_id]


def test_a_second_household_with_the_same_name_is_refused(conn, scope_of):
    family_bot = scope_of("family-bot")
    first = household(conn, family_bot, address=ADDR)["place"]["id"]
    # A part that the call leaves out is no difference: a small model often gives only the
    # street and the city. The derived name is the same, so the call is refused.
    with pytest.raises(service.StoreError) as error:
        household(conn, family_bot, address={"street": "plan road 7", "city": "DELFT"})
    assert error.value.code == "invalid_input" and first in error.value.message
    # A household with its own name is a household of its own.
    second = household(conn, family_bot, name="The second floor", address={**ADDR, "unit": "301"})
    assert second["place"]["id"] != first


def test_change_the_name_and_the_address_but_keep_what_is_not_given(conn, scope_of):
    family_bot = scope_of("family-bot")
    hid = household(conn, family_bot, name="Home", address=ADDR)["place"]["id"]
    out = household(conn, family_bot, place_id=hid, name="New Home")
    assert out["place"]["name"] == "New Home" and out["place"]["address"] == ADDR_OUT
    assert not out["created"]
    moved = {"street": "Other Lane 2", "city": "Leiden"}
    out = household(conn, family_bot, place_id=hid, address=moved)
    assert out["place"]["address"] == moved and out["place"]["name"] == "New Home"
    assert tools_of(conn, hid) == ["set_place", "set_place", "set_place"]


def test_add_and_end_members_in_one_call_and_a_repeat_does_nothing(conn, scope_of):
    family_bot = scope_of("family-bot")
    a, b, c = (person(conn, family_bot, n) for n in ("Ann Mem", "Ben Mem", "Cas Mem"))
    hid = household(conn, family_bot, address=ADDR, add_members=[{"person_id": a}])["place"]["id"]
    out = household(
        conn,
        family_bot,
        place_id=hid,
        add_members=[{"person_id": b}, {"person_id": c, "start_date": D(2026, 3, 1)}],
        end_members=[{"person_id": a, "end_date": D(2026, 2, 1)}],
    )
    assert {p["id"] for p in out["added"]} == {b, c} and [p["id"] for p in out["ended"]] == [a]
    by_person = {m["person"]["id"]: m for m in out["members"]}
    assert by_person[a]["end_date"] == "2026-02-01" and by_person[c]["start_date"] == "2026-03-01"
    again = household(conn, family_bot, place_id=hid, add_members=[{"person_id": b}])
    assert again["added"] == [] and again["ended"] == []
    rows = conn.execute(
        "SELECT count(*) AS n FROM relations WHERE predicate = 'lives_at' AND object_id = %s",
        (hid,),
    ).fetchone()
    assert rows["n"] == 3
    # Ending a member writes the audit row of the link.
    link = conn.execute(
        "SELECT id FROM relations WHERE predicate = 'lives_at' AND object_id = %s"
        " AND subject_id = %s",
        (hid, a),
    ).fetchone()["id"]
    row = conn.execute(
        "SELECT tool, target_type, new_values FROM audit_log WHERE target_id = %s ORDER BY id DESC",
        (link,),
    ).fetchone()
    assert (row["tool"], row["target_type"]) == ("end_relation", "relation")
    assert row["new_values"] == {"end_date": "2026-02-01"}


def test_a_second_household_keeps_the_first_link(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    out = household(
        conn, family_bot, address={"street": "Second Home 1", "city": "Gouda"},
        add_members=[{"person_id": ids["mila"]}],
    )  # fmt: skip
    assert [p["id"] for p in out["added"]] == [ids["mila"]]
    homes = service.get_person(conn, family_bot, ids["mila"], ["household"])["households"]
    assert len(homes) == 3 and sum(1 for h in homes if h["end_date"] is None) == 3


def test_end_without_an_open_link_and_bad_dates_fail(conn, scope_of):
    family_bot = scope_of("family-bot")
    a = person(conn, family_bot, "Dan Link")
    hid = household(conn, family_bot, address=ADDR)["place"]["id"]
    assert (
        code_of(conn, family_bot, place_id=hid, end_members=[{"person_id": a}]) == "invalid_input"
    )
    household(
        conn, family_bot, place_id=hid, add_members=[{"person_id": a, "start_date": D(2026, 5, 1)}]
    )
    assert (
        code_of(
            conn,
            family_bot,
            place_id=hid,
            end_members=[{"person_id": a, "end_date": D(2026, 1, 1)}],
        )
        == "invalid_input"
    )
    assert (
        code_of(conn, family_bot, place_id=hid, add_members=[{"person_id": a}],
                end_members=[{"person_id": a}])
        == "invalid_input"
    )  # fmt: skip


def test_input_that_is_not_enough(conn, scope_of):
    family_bot = scope_of("family-bot")
    assert code_of(conn, family_bot) == "invalid_input"
    n = conn.execute("SELECT count(*) AS n FROM entities WHERE type = 'place'").fetchone()["n"]
    assert code_of(conn, family_bot, add_members=[{"person_id": "x"}]) == "not_found"
    after = conn.execute("SELECT count(*) AS n FROM entities WHERE type = 'place'").fetchone()
    assert after["n"] == n


def test_hidden_or_wrong_entities_give_not_found(conn, scope_of, ids, custom_scope):
    narrow = custom_scope(
        ids, ["dana", "h_vos", "daycare"], fields=("address", "relations"), write=True
    )
    assert (
        code_of(conn, narrow, address=ADDR, add_members=[{"person_id": ids["jan"]}]) == "not_found"
    )
    assert code_of(conn, narrow, place_id=ids["h_linden"]) == "not_found"
    # A person is not a place.
    assert code_of(conn, narrow, place_id=ids["dana"]) == "not_found"
    out = household(conn, narrow, place_id=ids["h_vos"], add_members=[
        {"person_id": ids["dana"]}])  # fmt: skip
    assert [p["id"] for p in out["added"]] == [ids["dana"]]


def test_field_groups_and_write_access(conn, scope_of, ids, custom_scope):
    assert code_of(conn, scope_of("cos-bot"), address=ADDR) == "read_only"
    no_addr = custom_scope(ids, ["dana"], fields=("relations",), write=True)
    assert code_of(conn, no_addr, address=ADDR) == "forbidden_field"
    no_rel = custom_scope(ids, ["dana"], fields=("address",), write=True)
    assert code_of(conn, no_rel, add_members=[{"person_id": ids["dana"]}]) == "forbidden_field"


def test_a_new_link_with_the_start_date_of_an_ended_link_is_refused(conn, scope_of):
    family_bot = scope_of("family-bot")
    a = person(conn, family_bot, "Anna Back")
    start = D(2026, 1, 1)
    hid = household(
        conn, family_bot, address=ADDR, add_members=[{"person_id": a, "start_date": start}]
    )["place"]["id"]
    household(
        conn, family_bot, place_id=hid, end_members=[{"person_id": a, "end_date": D(2026, 3, 1)}]
    )
    again = [{"person_id": a, "start_date": start}]
    assert code_of(conn, family_bot, place_id=hid, add_members=again) == "invalid_input"
    # Another start date makes a second link.
    out = household(
        conn, family_bot, place_id=hid, add_members=[{"person_id": a, "start_date": D(2026, 5, 1)}]
    )
    assert [p["id"] for p in out["added"]] == [a]


# --- add_members with an end date (v0.21.1) -------------------------------------------------


def test_add_members_with_an_end_date_makes_a_past_link(conn, scope_of):
    family_bot = scope_of("family-bot")
    a = person(conn, family_bot, "Pia Past")
    out = service.set_place(
        conn,
        family_bot,
        name="Old Gym",
        category="gym",
        add_members=[
            {
                "person_id": a,
                "role": "trainer",
                "start_date": D(2020, 1, 1),
                "end_date": D(2024, 12, 31),
            }
        ],
    )
    # The answer names the link as ended, and the person is in the added list.
    member = {m["person"]["id"]: m for m in out["members"]}[a]
    assert member["role"] == "trainer" and member["start_date"] == "2020-01-01"
    assert member["end_date"] == "2024-12-31" and member["current"] is False
    assert [p["id"] for p in out["added"]] == [a]
    # get_place without include_ended shows the current members only.
    data = service.get_place(conn, family_bot, out["place"]["id"])
    assert data["members"] == []
    data = service.get_place(conn, family_bot, out["place"]["id"], include_ended=True)
    assert len(data["members"]) == 1 and data["members"][0]["current"] is False


def test_a_past_link_keeps_the_open_link_of_the_same_person(conn, scope_of):
    family_bot = scope_of("family-bot")
    a = person(conn, family_bot, "Old Job")
    out = service.set_place(
        conn,
        family_bot,
        name="Two Links Gym",
        category="gym",
        add_members=[{"person_id": a, "role": "trainer", "start_date": D(2024, 1, 1)}],
    )
    link = conn.execute(
        "SELECT id FROM relations WHERE predicate = 'member_of' AND subject_id = %s"
        " AND object_id = %s AND end_date IS NULL",
        (a, out["place"]["id"]),
    ).fetchone()["id"]
    # The past link ends before the open link starts: it is a new link.
    out2 = service.set_place(
        conn,
        family_bot,
        place_id=out["place"]["id"],
        add_members=[
            {
                "person_id": a,
                "role": "member",
                "start_date": D(2020, 1, 1),
                "end_date": D(2023, 12, 31),
            }
        ],
    )
    # The open link stays as it was, and the person goes in the added list.
    now = conn.execute("SELECT * FROM relations WHERE id = %s", (link,)).fetchone()
    assert now["end_date"] is None and now["role"] == "trainer"
    assert now["start_date"] == D(2024, 1, 1)
    assert [p["id"] for p in out2["added"]] == [a]
    assert {m["end_date"] for m in out2["members"]} == {"2023-12-31", None}


def test_a_past_link_that_overlaps_the_open_link_fails(conn, scope_of):
    family_bot = scope_of("family-bot")
    a = person(conn, family_bot, "Overlap One")
    out = service.set_place(
        conn,
        family_bot,
        name="Overlap Gym",
        category="gym",
        add_members=[{"person_id": a, "role": "trainer", "start_date": D(2024, 1, 1)}],
    )
    pid = out["place"]["id"]
    # The end after the open start overlaps the open link.
    assert (
        place_code(
            conn,
            family_bot,
            place_id=pid,
            add_members=[{"person_id": a, "start_date": D(2020, 1, 1), "end_date": D(2024, 6, 1)}],
        )
        == "invalid_input"
    )
    # The end on the open start overlaps too.
    assert (
        place_code(
            conn,
            family_bot,
            place_id=pid,
            add_members=[{"person_id": a, "start_date": D(2020, 1, 1), "end_date": D(2024, 1, 1)}],
        )
        == "invalid_input"
    )
    # The open link stays as it was.
    link = conn.execute(
        "SELECT * FROM relations WHERE predicate = 'member_of' AND subject_id = %s"
        " AND object_id = %s AND end_date IS NULL",
        (a, pid),
    ).fetchone()
    assert link is not None and link["end_date"] is None


def test_a_past_link_with_the_end_before_the_start_fails(conn, scope_of):
    family_bot = scope_of("family-bot")
    a = person(conn, family_bot, "Bad Dates")
    assert (
        place_code(
            conn,
            family_bot,
            name="Bad Dates Gym",
            add_members=[{"person_id": a, "start_date": D(2024, 5, 1), "end_date": D(2024, 4, 1)}],
        )
        == "invalid_input"
    )


def test_a_household_member_with_an_end_date(conn, scope_of):
    family_bot = scope_of("family-bot")
    a, b = person(conn, family_bot, "Guest One"), person(conn, family_bot, "Guest Two")
    out = household(
        conn,
        family_bot,
        address=ADDR,
        add_members=[
            {"person_id": a, "start_date": D(2026, 3, 1)},
            {"person_id": b, "start_date": D(2020, 1, 1), "end_date": D(2020, 6, 1)},
        ],
    )
    by_person = {m["person"]["id"]: m for m in out["members"]}
    # A household link has no role, and the past link is in the answer.
    assert by_person[b]["role"] is None
    assert by_person[b]["end_date"] == "2020-06-01" and by_person[b]["current"] is False
    assert {p["id"] for p in out["added"]} == {a, b}
    # A past link cannot change or end the open link of the same person.
    assert (
        code_of(
            conn,
            family_bot,
            place_id=out["place"]["id"],
            add_members=[{"person_id": a, "end_date": D(2026, 1, 1)}],
        )
        == "invalid_input"
    )
