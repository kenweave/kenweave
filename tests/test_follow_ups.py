"""The follow-up plan (docs/plans/done/follow-ups-plan.md): a follow-up is a note with a
due date. `add_note` gets the inputs `due` and `closes`, the due list gets the kinds
`follow_up_due` and `follow_up_overdue`, and `get_person` and `get_project` get the
field `follow_ups`.

The service tests run on the shared test database of the seed, each in a transaction
that rolls back. The tool and the web tests run in their own committed database, as
test_web.py does. The tests run through the tool functions and the web routes, not
through the inner functions.
"""

import asyncio
import threading
import uuid
from datetime import timedelta

import psycopg
import pytest
from psycopg.rows import dict_row

from kenweave import compliance, merge, periods, seed, service
from kenweave.db import make_pool
from kenweave.errors import StoreError
from kenweave.migrate import migrate
from kenweave.scope import authenticate
from kenweave.seed import DEV_KEYS
from kenweave.server import build_server, current_scope

from .conftest import World, _fresh_database
from .test_web import make_client, post

NOT_FOUND_TEXT = "No entity with this ID is visible to this key."
CHECK3_TEXT = "The note with this ID has no due date. Use 'closes' only for a note with a due date."
CHECK4_WITH_DATE = (
    "This follow-up already has a closing note. Its date is {day}. Do not close it "
    "again. To open a new follow-up, give 'due' and 'linked_ids', and no 'closes'."
)
CHECK4_NO_DATE = (
    "This follow-up already has a closing note. Do not close it again. To open a new "
    "follow-up, give 'due' and 'linked_ids', and no 'closes'."
)
CHECK5_TEXT = (
    "The 'due' is before the date of the note. Give a 'due' on or after the date of the note."
)
CHECK6_TEXT = "A follow-up needs a person or a project. Add the ID to 'linked_ids'."
ERASURE_TEXT = (
    "There is an open erasure request for this person. A person must resolve it on the "
    "review page before the store writes about the person again."
)


def code_of(func, *args, **kw) -> str:
    """The error code of a call that must fail."""
    with pytest.raises(StoreError) as error:
        func(*args, **kw)
    return error.value.code


def message_of(func, *args, **kw) -> str:
    with pytest.raises(StoreError) as error:
        func(*args, **kw)
    return error.value.message


def due_of(items: list[dict], prefix: str) -> list[dict]:
    return [i for i in items if i["kind"].startswith(prefix)]


def _follow_up_ids(items: list[dict]) -> list[str]:
    return [i["note"]["id"] for i in due_of(items, "follow_up")]


def _make_person(conn, ids: dict, label: str, name: str | None = None) -> tuple[str, str]:
    """A new person with one label, without a relation or a note."""
    name = name or f"Follow-up person {uuid.uuid4().hex[:6]}"
    row = conn.execute(
        "INSERT INTO entities (type, display_name) VALUES ('person', %s) RETURNING id",
        (name,),
    ).fetchone()
    conn.execute(
        "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
        (row["id"], ids[f"label:{label}"]),
    )
    return str(row["id"]), name


# --- the tool and the web: a committed database of their own ----------------------------


@pytest.fixture(scope="module")
def fu_world():
    url = _fresh_database("people_followup_test")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        ids = seed.load(conn)
    return World(url, ids)


@pytest.fixture(scope="module")
def fu_pool(fu_world):
    pool = make_pool(fu_world.conninfo)
    yield pool
    pool.close()


@pytest.fixture(scope="module")
def fu_client(fu_pool):
    return make_client(fu_pool)


@pytest.fixture(scope="module")
def fu_server(fu_pool):
    return build_server(fu_pool)


def _call_tool(fu_world, fu_server, name: str, args: dict, key: str = "family-bot"):
    """One call of the MCP server against the committed database, with the dev key."""
    with psycopg.connect(fu_world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS[key])
    tok = current_scope.set(scope)
    try:
        return asyncio.run(fu_server.call_tool(name, args))
    finally:
        current_scope.reset(tok)


def _ok(result) -> dict:
    assert not result.is_error, result.structured_content
    return result.structured_content


def _error_code(result) -> str:
    assert result.is_error, result.structured_content
    return result.structured_content["error"]["code"]


def _error_message(result) -> str:
    assert result.is_error, result.structured_content
    return result.structured_content["error"]["message"]


def test_a_full_work_session_with_follow_ups(fu_world, fu_pool, fu_server):
    """The work session of a network bot, in order. The state of one call is the start
    of the next call (the follow-up plan, section 12)."""
    jan = fu_world.ids["jan"]
    today = periods.today()
    # 1. The bot writes a follow-up.
    result = _call_tool(
        fu_world,
        fu_server,
        "add_note",
        {
            "text": "Send Jan the slides of the NBN talk.",
            "linked_ids": [jan],
            "due": (today + timedelta(days=1)).isoformat(),
            "audience": "work",
        },
        key="network-bot",
    )
    data = _ok(result)
    fu1 = data["note"]["id"]
    # The answer shows the due the call saved.
    assert data["note"]["due"] == (today + timedelta(days=1)).isoformat()
    # 2. get_person of Jan gives the follow-up in follow_ups, with the due date.
    result = _call_tool(fu_world, fu_server, "get_person", {"person_id": jan}, key="network-bot")
    data = _ok(result)
    assert [n["id"] for n in data["follow_ups"]] == [fu1]
    assert data["follow_ups"][0]["due"] == (today + timedelta(days=1)).isoformat()
    # 3. review_due with the kind gives one item, with the name, the date and the note.
    result = _call_tool(
        fu_world, fu_server, "review_due", {"kind": "follow_up_due"}, key="network-bot"
    )
    data = _ok(result)
    items = due_of(data["items"], "follow_up")
    assert [i["note"]["id"] for i in items] == [fu1]
    assert items[0]["name"] == "Jan Vos"
    assert items[0]["date"] == (today + timedelta(days=1)).isoformat()
    # 4. The bot moves it: closes the old note, a new due, no linked_ids. The plan
    # scenario gives a due eight days out, outside the window of seven days of section 6;
    # the test keeps the due inside the window, so step 5 lists the moved follow-up.
    result = _call_tool(
        fu_world,
        fu_server,
        "add_note",
        {
            "text": "Jan did not answer. I check again.",
            "closes": fu1,
            "due": (today + timedelta(days=3)).isoformat(),
        },
        key="network-bot",
    )
    data = _ok(result)
    fu2 = data["note"]["id"]
    assert fu2 != fu1
    # 5. The due list gives one item with the new due date.
    result = _call_tool(
        fu_world, fu_server, "review_due", {"kind": "follow_up_due"}, key="network-bot"
    )
    data = _ok(result)
    items = due_of(data["items"], "follow_up")
    assert [i["note"]["id"] for i in items] == [fu2]
    assert items[0]["date"] == (today + timedelta(days=3)).isoformat()
    # 6. The bot closes it.
    result = _call_tool(
        fu_world,
        fu_server,
        "add_note",
        {"text": "Sent the slides.", "closes": fu2},
        key="network-bot",
    )
    assert not result.is_error
    # 7. The due list gives no follow-up item.
    result = _call_tool(fu_world, fu_server, "review_due", {}, key="network-bot")
    data = _ok(result)
    assert due_of(data["items"], "follow_up") == []
    # 8. get_person gives an empty follow_ups, and the closing note shows in the notes.
    result = _call_tool(
        fu_world,
        fu_server,
        "get_person",
        {"person_id": jan, "include": ["notes"]},
        key="network-bot",
    )
    data = _ok(result)
    assert data["follow_ups"] == []
    assert "Sent the slides." in [n["text"] for n in data["notes"]]


# --- the checks of add_note ----------------------------------------------------------------


def test_add_note_checks(conn, ids, scope_of):
    """The table of cases of the plan (section 12): the inputs, the expected code and
    the expected text."""
    today = periods.today()
    fam, net = scope_of("family-bot"), scope_of("network-bot")
    jan = ids["jan"]
    # A note the work key can read, without a due date, for the case 3.
    work_normal = service.add_note(conn, net, "A work note.", linked_ids=[jan])["note"]["id"]
    hidden = service.add_note(conn, fam, "A family note.", linked_ids=[ids["els"]])["note"]["id"]
    fu_old = service.add_note(
        conn,
        net,
        "An old follow-up.",
        linked_ids=[jan],
        date=today - timedelta(days=3),
        due=today - timedelta(days=2),
    )["note"]["id"]
    # The closing note gets the label of the follow-up: network-bot reads it.
    service.add_note(conn, net, "Done.", closes=fu_old)
    cases = [
        # 5. The due is before the date of the note.
        (
            net,
            {"linked_ids": [jan], "date": today, "due": today - timedelta(days=1)},
            "invalid_input",
            CHECK5_TEXT,
        ),
        # 6. The due, a link to a place only, and no closes.
        (fam, {"linked_ids": [ids["gym"]], "due": today}, "invalid_input", CHECK6_TEXT),
        # 1. The closes holds no valid UUID string.
        (net, {"closes": "no-uuid"}, "not_found", NOT_FOUND_TEXT),
        # 2. The closes names a visible person, not a note.
        (net, {"closes": jan}, "not_found", NOT_FOUND_TEXT),
        # 2. The closes names a UUID no note holds.
        (net, {"closes": str(uuid.uuid4())}, "not_found", NOT_FOUND_TEXT),
        # 2. The closes names a note the key cannot see: the same text as the unknown.
        (net, {"closes": hidden}, "not_found", NOT_FOUND_TEXT),
        # 3. The closes names a visible note without a due date.
        (net, {"closes": work_normal}, "invalid_input", CHECK3_TEXT),
        # 4. The closes names a closed follow-up: the text names the day of the closing
        #    note, as the key reads it.
        (net, {"closes": fu_old}, "invalid_input", CHECK4_WITH_DATE.format(day=today.isoformat())),
        # 4. A move of a closed follow-up is refused with the same text.
        (
            net,
            {"closes": fu_old, "due": today + timedelta(days=7)},
            "invalid_input",
            CHECK4_WITH_DATE.format(day=today.isoformat()),
        ),
    ]
    for scope, args, code, text in cases:
        kwargs = dict(args)
        kwargs["text"] = kwargs.pop("text", "A note for the check.")
        got_code = code_of(service.add_note, conn, scope, **kwargs)
        got_text = message_of(service.add_note, conn, scope, **kwargs)
        assert got_code == code, (args, got_code)
        assert got_text == text, (args, got_text)
    # Fixed bug (gateway check of v0.40.0): the text of the case 4 told the bot to give
    # 'closes' with a new 'due', and the store refused that call too. The call that the
    # text names now opens a new follow-up.
    again = service.add_note(
        conn, net, "Check again.", linked_ids=[jan], due=today + timedelta(days=7)
    )
    assert again["note"]["due"] == (today + timedelta(days=7)).isoformat()
    # The due equal to the date of the note: the call succeeds.
    out = service.add_note(conn, net, "On time.", linked_ids=[jan], date=today, due=today)
    assert out["note"]["due"] == today.isoformat()


def test_closes_with_due_moves_the_follow_up(conn, ids, scope_of):
    """The move of section 3, in detail: one transaction, the old note closed and the
    new note open, the copied links, the label of the follow-up on the new note, and the
    audit row of the close."""
    today = periods.today()
    fam = scope_of("family-bot")
    jan, gym = ids["jan"], ids["gym"]
    # The follow-up: a person and a place link, the default label of the key.
    fu = service.add_note(conn, fam, "Send the report.", linked_ids=[jan, gym], due=today)["note"][
        "id"
    ]
    out = service.add_note(
        conn, fam, "Not answered. I check again.", closes=fu, due=today + timedelta(days=7)
    )
    new_id = out["note"]["id"]
    # The old note is closed, and it keeps its due date. The new note is open.
    old = conn.execute("SELECT closed_by, due_on FROM notes WHERE entity_id = %s", (fu,)).fetchone()
    assert str(old["closed_by"]) == new_id
    assert old["due_on"] == today
    new = conn.execute(
        "SELECT closed_by, due_on FROM notes WHERE entity_id = %s", (new_id,)
    ).fetchone()
    assert new["closed_by"] is None
    assert new["due_on"] == today + timedelta(days=7)
    # The copy of the links: the person and the place.
    links = {
        str(r["entity_id"])
        for r in conn.execute("SELECT entity_id FROM note_links WHERE note_id = %s", (new_id,))
    }
    assert links == {jan, gym}
    # The new note gets the label of the follow-up.
    labels = {
        str(r["label_id"])
        for r in conn.execute("SELECT label_id FROM entity_labels WHERE entity_id = %s", (new_id,))
    }
    assert labels == {ids["label:family"]}
    # The audit row of the close: the tool add_note, the action update, the target the
    # follow-up, the old value null and the new value the ID of the closing note.
    row = conn.execute(
        "SELECT target_id, action, old_values, new_values FROM audit_log"
        " WHERE tool = 'add_note' AND action = 'update' ORDER BY at DESC LIMIT 1"
    ).fetchone()
    assert str(row["target_id"]) == fu
    assert row["old_values"] == {"closed_by": None}
    assert row["new_values"] == {"closed_by": new_id}


def test_copies_the_links_when_no_linked_ids(conn, ids, scope_of):
    """The copy of section 4: without linked_ids the new note gets the links of the
    follow-up, and with linked_ids it gets only the given links."""
    today = periods.today()
    fam = scope_of("family-bot")
    jan, gym = ids["jan"], ids["gym"]
    fu = service.add_note(conn, fam, "One.", linked_ids=[jan, gym], due=today)["note"]["id"]
    out = service.add_note(conn, fam, "Two.", closes=fu, due=today + timedelta(days=1))
    fu2 = out["note"]["id"]
    links = {
        str(r["entity_id"])
        for r in conn.execute("SELECT entity_id FROM note_links WHERE note_id = %s", (fu2,))
    }
    assert links == {jan, gym}
    out = service.add_note(conn, fam, "Three.", closes=fu2, linked_ids=[gym])
    fu3 = out["note"]["id"]
    links = {
        str(r["entity_id"])
        for r in conn.execute("SELECT entity_id FROM note_links WHERE note_id = %s", (fu3,))
    }
    assert links == {gym}


def test_a_follow_up_note_does_not_move_last_contact(conn, ids, scope_of):
    """The rule of section 5: a note with a due date and the person as source is not a
    contact. The closing note with the person as source counts, as each other note."""
    today = periods.today()
    fam = scope_of("family-bot")
    jan = ids["jan"]

    def last_contact() -> str:
        return service.get_person(conn, fam, jan, [])["person"]["properties"]["last_contact"]

    # The baseline: a note with the person as source, the day before.
    service.add_note(
        conn, fam, "Talked.", linked_ids=[jan], source_id=jan, date=today - timedelta(days=1)
    )
    assert last_contact() == (today - timedelta(days=1)).isoformat()
    # The follow-up with the person as source does not move the day.
    fu = service.add_note(conn, fam, "I will call.", linked_ids=[jan], source_id=jan, due=today)[
        "note"
    ]["id"]
    assert last_contact() == (today - timedelta(days=1)).isoformat()
    # The closing note with the person as source moves it.
    service.add_note(conn, fam, "Called.", linked_ids=[jan], source_id=jan, closes=fu)
    assert last_contact() == today.isoformat()


def test_add_note_closes_is_refused_while_an_erasure_request_is_open(fu_world, fu_pool, fu_server):
    """The erasure case of section 9: the check covers the people of the follow-up in
    all calls with closes, also when the call gives other linked_ids."""
    jan, dana = fu_world.ids["jan"], fu_world.ids["dana"]
    today = periods.today()
    # The bot writes a follow-up that links Jan, and then sends the erasure request.
    result = _call_tool(
        fu_world,
        fu_server,
        "add_note",
        {
            "text": "Check with Jan.",
            "linked_ids": [jan],
            "due": (today + timedelta(days=1)).isoformat(),
        },
        key="network-bot",
    )
    fu = _ok(result)["note"]["id"]
    result = _call_tool(
        fu_world,
        fu_server,
        "suggest",
        {"type": "erasure_request", "text": "Delete my record", "linked_ids": [jan]},
        key="network-bot",
    )
    rid = _ok(result)["suggestion"]["id"]
    # The closes without other linked_ids gives the erasure error.
    result = _call_tool(
        fu_world, fu_server, "add_note", {"text": "Closed.", "closes": fu}, key="network-bot"
    )
    assert _error_code(result) == "forbidden"
    assert _error_message(result) == ERASURE_TEXT
    # The closes with other linked_ids gives the same error, as the check covers the
    # people of the follow-up.
    result = _call_tool(
        fu_world,
        fu_server,
        "add_note",
        {"text": "Closed.", "closes": fu, "linked_ids": [dana]},
        key="network-bot",
    )
    assert _error_code(result) == "forbidden"
    # The store writes nothing for a refused call: the follow-up stays open.
    with psycopg.connect(fu_world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute("SELECT closed_by FROM notes WHERE entity_id = %s", (fu,)).fetchone()
        assert row["closed_by"] is None
        # The test closes the request, as the next tests write about Jan again.
        conn.execute("UPDATE proposals SET status = 'closed' WHERE id = %s", (rid,))
    # After the request is resolved, the store writes about Jan again, and the
    # closes works.
    result = _call_tool(
        fu_world, fu_server, "add_note", {"text": "Closed.", "closes": fu}, key="network-bot"
    )
    assert not result.is_error


def test_merge_person_keeps_the_follow_up(conn, ids, scope_of):
    """The merge of section 9: the follow-up links both people, the merge moves the
    links, and the follow-up stays open in the due list and the closes works on it."""
    today = periods.today()
    fam = scope_of("family-bot")
    jan = ids["jan"]
    # A second person of the family, and a follow-up that links both people.
    out = service.add_note(
        conn, fam, "A note.", linked_ids=[jan], new_people=[{"name": "Merge Test Person"}]
    )
    p2 = out["created_people"][0]["id"]
    fu = service.add_note(conn, fam, "Check the report.", linked_ids=[jan, p2], due=today)["note"][
        "id"
    ]
    # The merge: the second person goes away, and Jan stays. The names differ, so the
    # resolve keeps the name of the person that stays.
    merge.merge_person(conn, fam, jan, p2, resolve={"name": "keep"})
    # The note links only the person that stays, and the follow-up stays open.
    links = {
        str(r["entity_id"])
        for r in conn.execute("SELECT entity_id FROM note_links WHERE note_id = %s", (fu,))
    }
    assert links == {jan}
    row = conn.execute("SELECT closed_by, due_on FROM notes WHERE entity_id = %s", (fu,)).fetchone()
    assert row["closed_by"] is None
    # The due list gives the follow-up, with the name of the person that stays.
    items = due_of(compliance.due_items(conn, fam), "follow_up")
    assert [i["note"]["id"] for i in items] == [fu]
    assert items[0]["name"] == "Jan Vos"
    # The closes works on the merged follow-up.
    out = service.add_note(conn, fam, "Done.", closes=fu)
    assert out["note"]["id"]
    row = conn.execute("SELECT closed_by FROM notes WHERE entity_id = %s", (fu,)).fetchone()
    assert str(row["closed_by"]) == out["note"]["id"]


def test_delete_of_the_closing_note_reopens_the_follow_up(conn, ids, scope_of):
    """The case of section 9: the delete of a closing note re-opens the follow-up, with
    the audit row. The rule on the foreign key works as a safety net."""
    today = periods.today()
    fam = scope_of("family-bot")
    jan = ids["jan"]
    fu = service.add_note(conn, fam, "Check the report.", linked_ids=[jan], due=today)["note"]["id"]
    closing = service.add_note(conn, fam, "Done.", closes=fu)["note"]["id"]
    row = conn.execute("SELECT closed_by FROM notes WHERE entity_id = %s", (fu,)).fetchone()
    assert str(row["closed_by"]) == closing
    # The delete of the closing note: the follow-up is open again.
    service.delete_note(conn, fam, closing)
    row = conn.execute("SELECT closed_by FROM notes WHERE entity_id = %s", (fu,)).fetchone()
    assert row["closed_by"] is None
    # The follow-up is back in the due list.
    items = due_of(compliance.due_items(conn, fam), "follow_up")
    assert [i["note"]["id"] for i in items] == [fu]
    # The audit row of the re-open: the tool delete_note, the action update, the old
    # value the ID of the closing note and the new value null.
    row = conn.execute(
        "SELECT target_id, action, old_values, new_values FROM audit_log"
        " WHERE tool = 'delete_note' AND action = 'update' ORDER BY at DESC LIMIT 1"
    ).fetchone()
    assert str(row["target_id"]) == fu
    assert row["old_values"] == {"closed_by": closing}
    assert row["new_values"] == {"closed_by": None}


# --- the order and the limit of the due list -----------------------------------------------


def test_the_due_list_gives_the_oldest_date_first(conn, ids, scope_of):
    """The new order of section 6: the oldest date first, for all kinds."""
    today = periods.today()
    net = scope_of("network-bot")
    # Two follow-ups and a review item, each with a different date.
    service.add_note(
        conn,
        net,
        "Old.",
        linked_ids=[ids["jan"]],
        date=today - timedelta(days=11),
        due=today - timedelta(days=10),
    )
    service.add_note(
        conn,
        net,
        "Soon.",
        linked_ids=[ids["jan"]],
        date=today,
        due=today + timedelta(days=2),
    )
    service.set_label_policy(conn, None, ids["label:work"], review_no_contact_days=30)
    pid, name = _make_person(conn, ids, "work")
    conn.execute(
        "UPDATE entities SET contacted_on = %s WHERE id = %s", (today - timedelta(days=40), pid)
    )
    items = compliance.due_items(conn, net)
    mine = [i for i in items if i["kind"].startswith("follow_up") or i["name"] == name]
    assert [i["date"] for i in mine] == [
        (today - timedelta(days=40)).isoformat(),
        (today - timedelta(days=10)).isoformat(),
        (today + timedelta(days=2)).isoformat(),
    ]
    # The kinds sit next to each other in the one order, not in two groups.
    kinds = [i["kind"] for i in mine]
    assert kinds == ["review_no_contact", "follow_up_overdue", "follow_up_due"]


def test_the_due_list_limit_keeps_the_most_overdue_item(conn, ids, scope_of):
    """The limit keeps the first items of the order: with more items than the limit,
    the most overdue item stays in the list."""
    today = periods.today()
    net = scope_of("network-bot")
    for offset in (30, 10, 5):
        service.add_note(
            conn,
            net,
            f"Overdue {offset}.",
            linked_ids=[ids["jan"]],
            date=today - timedelta(days=offset + 1),
            due=today - timedelta(days=offset),
        )
    items = compliance.due_items(conn, net, kind="follow_up_overdue", limit=2)
    assert [i["date"] for i in items] == [
        (today - timedelta(days=30)).isoformat(),
        (today - timedelta(days=10)).isoformat(),
    ]


# --- the leak rule (section 8) ---------------------------------------------------------------


def test_review_due_gives_no_item_or_count_for_a_hidden_follow_up(conn, ids, scope_of):
    """A follow-up with the label family: the key network-bot holds only work, and the
    call gives no item and a count without it."""
    today = periods.today()
    net = scope_of("network-bot")
    # The items of the network key before the hidden follow-up, for the comparison.
    before = compliance.due_items(conn, net)
    service.add_note(
        conn, scope_of("family-bot"), "A family follow-up.", linked_ids=[ids["jan"]], due=today
    )
    # The family key sees the item, as the label is the label of the key.
    fam_items = compliance.due_items(conn, scope_of("family-bot"))
    assert due_of(fam_items, "follow_up")
    # The work key sees the same list as before the follow-up: no new item, and the
    # count is the number of the items the key sees, not the number with the hidden one.
    after = compliance.due_items(conn, net)
    assert after == before
    assert len(after) == len(before)


def test_review_due_gives_no_follow_up_item_to_a_key_without_the_notes_group(conn, ids, scope_of):
    """A key without the field group `notes` gets no follow-up item and no count of it,
    as the notes of get_person (the field group rule of the follow-up plan). The key
    reader holds the label daycare, but it holds no field group."""
    today = periods.today()
    reader = scope_of("reader")
    assert not reader.can_see("notes")
    before = compliance.due_items(conn, reader)
    # A follow-up on a daycare person, with the audience daycare. The key reads the
    # note, through the label, but it holds no field group.
    fu = service.add_note(
        conn,
        scope_of("family-bot"),
        "A daycare follow-up.",
        linked_ids=[ids["dana"]],
        audience="daycare",
        due=today,
    )["note"]["id"]
    # A key with the field group sees the item, as the group is the rule, not the label.
    fam_items = compliance.due_items(conn, scope_of("family-bot"))
    assert fu in _follow_up_ids(fam_items)
    # The key without the group sees the list as before: the follow-up is not in it,
    # and the count does not change.
    after = compliance.due_items(conn, reader)
    assert fu not in _follow_up_ids(after)
    assert len(after) == len(before)


def test_review_due_names_a_person_without_a_name_by_the_description(conn, ids, scope_of):
    """A follow-up on a person without a name gives the description of the person as
    the name, as the person loop of due_items (the follow-up plan)."""
    today = periods.today()
    service.add_note(
        conn,
        scope_of("family-bot"),
        "A follow-up for the father.",
        linked_ids=[ids["unnamed"]],
        due=today,
    )
    items = due_of(compliance.due_items(conn, scope_of("family-bot")), "follow_up")
    named = [i for i in items if i["name"] == "the father from the daycare"]
    assert len(named) == 1


def test_add_note_closes_gives_not_found_for_a_hidden_note_with_an_open_erasure_request(
    fu_world, fu_pool, fu_server
):
    """A family note links a person with the labels work and family, and the person
    has an open erasure request. The closes call of the network key gives not_found,
    the same as an unknown ID (the leak rule of the follow-up plan): the people of the
    hidden note must not reach the erasure check, or the answer names the note the key
    cannot see."""
    jan = fu_world.ids["jan"]
    # The family note links Jan, who has the labels family and work.
    result = _call_tool(
        fu_world,
        fu_server,
        "add_note",
        {"text": "A family note.", "linked_ids": [jan], "audience": "family"},
    )
    hidden = _ok(result)["note"]["id"]
    # The open erasure request of Jan.
    result = _call_tool(
        fu_world,
        fu_server,
        "suggest",
        {"type": "erasure_request", "text": "Delete my record", "linked_ids": [jan]},
        key="network-bot",
    )
    rid = _ok(result)["suggestion"]["id"]
    try:
        # The network key reads the label work, but it does not read the family note.
        result = _call_tool(
            fu_world,
            fu_server,
            "add_note",
            {"text": "Close it.", "closes": hidden},
            key="network-bot",
        )
        hidden_code = _error_code(result)
        hidden_message = _error_message(result)
        # The call with an unknown ID, for the comparison.
        result = _call_tool(
            fu_world,
            fu_server,
            "add_note",
            {"text": "Close it.", "closes": str(uuid.uuid4())},
            key="network-bot",
        )
        # The hidden note gives the same answer as the unknown ID: not_found, and no
        # erasure error, as the people of the hidden note do not reach the check.
        assert hidden_code == "not_found" == _error_code(result)
        assert hidden_message == _error_message(result)
        assert hidden_message.startswith(NOT_FOUND_TEXT)
    finally:
        with psycopg.connect(fu_world.conninfo, row_factory=dict_row) as conn:
            conn.execute("UPDATE proposals SET status = 'closed' WHERE id = %s", (rid,))


PAGE = "https://harbor-bridge.example.org"


def test_add_note_closes_checks_the_purpose_on_the_copied_people(conn, ids, scope_of):
    """A closes call without linked_ids copies the links of the follow-up, and the
    purpose check covers the copied people (the follow-up plan, point 5 of the
    review)."""
    today = periods.today()
    fam = scope_of("family-bot")
    service.set_label_policy(conn, None, ids["label:work"], lookup_needs_purpose=True)
    # The follow-up links Jan (the labels family and work) with the audience family.
    fu = service.add_note(
        conn,
        fam,
        "A family follow-up.",
        linked_ids=[ids["jan"]],
        audience="family",
        source={"kind": "web", "url": PAGE, "purpose": "the lookup"},
        due=today,
    )["note"]["id"]
    # The closes copies the link to Jan. The source without a purpose fails the check
    # on Jan, as the policy of the label work of Jan needs a purpose.
    error = message_of(
        service.add_note, conn, fam, "Done.", closes=fu, source={"kind": "web", "url": PAGE}
    )
    assert "purpose" in error
    # The same call with a purpose goes through.
    service.add_note(
        conn, fam, "Done.", closes=fu, source={"kind": "web", "url": PAGE, "purpose": "the lookup"}
    )


def test_two_calls_cannot_close_the_same_follow_up_twice(fu_world, fu_pool):
    """Two concurrent calls close the same follow-up: one closes it, and the other gets
    the error of check 4. The guarded update of the close gives no double close (the
    follow-up plan, point 6 of the review)."""
    jan = fu_world.ids["jan"]
    today = periods.today()
    with psycopg.connect(fu_world.conninfo, row_factory=dict_row) as conn, conn.transaction():
        scope = authenticate(conn, DEV_KEYS["network-bot"])
        assert scope is not None
        fu = service.add_note(conn, scope, "A racing follow-up.", linked_ids=[jan], due=today)[
            "note"
        ]["id"]

    results: list[tuple] = []
    lock = threading.Lock()

    def close_in_thread() -> None:
        with psycopg.connect(fu_world.conninfo, row_factory=dict_row) as conn:
            scope = authenticate(conn, DEV_KEYS["network-bot"])
            assert scope is not None
            try:
                with conn.transaction():
                    out = service.add_note(conn, scope, "Done.", closes=fu)
                with lock:
                    results.append(("ok", out["note"]["id"]))
            except StoreError as exc:
                with lock:
                    results.append((exc.code, exc.message))

    threads = [threading.Thread(target=close_in_thread) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    ok = [r for r in results if r[0] == "ok"]
    errors = [r for r in results if r[0] != "ok"]
    # One call closes the follow-up, and the other gets the error of check 4.
    assert len(ok) == 1 and len(errors) == 1
    assert errors[0][0] == "invalid_input"
    assert errors[0][1].startswith("This follow-up already has a closing note.")
    with psycopg.connect(fu_world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute("SELECT closed_by FROM notes WHERE entity_id = %s", (fu,)).fetchone()
        assert str(row["closed_by"]) == ok[0][1]


def test_review_due_gives_no_item_for_a_follow_up_with_a_hidden_link(conn, ids, scope_of):
    """A follow-up that links a hidden person gives no item, as the note rule hides
    the full note. The follow-up has the label family: the key family-bot sees it, and
    the key cos-bot reads the label and sees Jan, but it does not see Dana (daycare)."""
    today = periods.today()
    service.add_note(
        conn,
        scope_of("family-bot"),
        "A family follow-up.",
        linked_ids=[ids["jan"], ids["dana"]],
        due=today,
    )
    # The key that sees both people gets the item.
    fam_items = compliance.due_items(conn, scope_of("family-bot"))
    assert due_of(fam_items, "follow_up")
    # The key that does not see Dana gets no item.
    cos_items = compliance.due_items(conn, scope_of("cos-bot"))
    assert due_of(cos_items, "follow_up") == []


def test_get_person_follow_ups_hides_a_follow_up_with_a_hidden_link(conn, ids, scope_of):
    """A follow-up that links the person and a hidden person is absent from the list.
    The list holds no count, so it gives no sign of it."""
    today = periods.today()
    service.add_note(
        conn,
        scope_of("family-bot"),
        "A family follow-up.",
        linked_ids=[ids["jan"], ids["dana"]],
        due=today,
    )
    # The key that sees both people gets the follow-up.
    fam = service.get_person(conn, scope_of("family-bot"), ids["jan"], [])
    assert len(fam["follow_ups"]) == 1
    # The key that does not see Dana gets an empty list.
    out = service.get_person(conn, scope_of("cos-bot"), ids["jan"], [])
    assert out["follow_ups"] == []


def test_get_project_follow_ups_hides_a_follow_up_with_a_hidden_link(conn, ids, scope_of):
    """A follow-up that links the project and a hidden person is absent from the list.
    The setup writes the project and the note by hand, as no tool makes a project."""
    today = periods.today()
    pid = conn.execute(
        "INSERT INTO entities (type, display_name) VALUES ('project', 'Family Project')"
        " RETURNING id"
    ).fetchone()["id"]
    conn.execute(
        "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
        (pid, ids["label:family"]),
    )
    nid = conn.execute("INSERT INTO entities (type) VALUES ('note') RETURNING id").fetchone()["id"]
    conn.execute(
        "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
        (nid, ids["label:family"]),
    )
    conn.execute(
        "INSERT INTO notes (entity_id, date, text, due_on) VALUES (%s, %s, %s, %s)",
        (nid, today, "A project follow-up.", today),
    )
    conn.execute("INSERT INTO note_links (note_id, entity_id) VALUES (%s, %s)", (nid, pid))
    conn.execute("INSERT INTO note_links (note_id, entity_id) VALUES (%s, %s)", (nid, ids["dana"]))
    # The key that sees both entities gets the follow-up.
    fam = service.get_project(conn, scope_of("family-bot"), str(pid))
    assert len(fam["follow_ups"]) == 1
    # The key that does not see Dana gets an empty list.
    out = service.get_project(conn, scope_of("cos-bot"), str(pid))
    assert out["follow_ups"] == []


def test_add_note_closes_gives_not_found_for_a_hidden_or_unknown_note(conn, ids, scope_of):
    """The closes with a hidden or an unknown note gives not_found, the same text for
    both cases."""
    fam, net = scope_of("family-bot"), scope_of("network-bot")
    hidden = service.add_note(conn, fam, "A family note.", linked_ids=[ids["jan"]])["note"]["id"]
    for value in (hidden, str(uuid.uuid4())):
        assert code_of(service.add_note, conn, net, "Close it.", closes=value) == "not_found"
        assert message_of(service.add_note, conn, net, "Close it.", closes=value) == NOT_FOUND_TEXT


def test_check_4_names_no_date_for_a_hidden_closing_note(conn, ids, scope_of):
    """The key reads the closed follow-up, but the key does not read the closing note:
    the error names no date."""
    today = periods.today()
    net = scope_of("network-bot")
    # The follow-up has the label work, and the key reads it.
    fu = service.add_note(
        conn,
        net,
        "A work follow-up.",
        linked_ids=[ids["jan"]],
        date=today - timedelta(days=2),
        due=today - timedelta(days=1),
    )["note"]["id"]
    # The closing note has the label family: the key does not read it.
    closing = service.add_note(conn, scope_of("family-bot"), "Done.", linked_ids=[ids["jan"]])[
        "note"
    ]["id"]
    conn.execute("UPDATE notes SET closed_by = %s WHERE entity_id = %s", (closing, fu))
    error = message_of(service.add_note, conn, net, "Close it again.", closes=fu)
    assert error == CHECK4_NO_DATE
    assert "Its date is" not in error


def test_review_page_shows_no_hidden_follow_up(fu_world, fu_pool, fu_client, fu_server):
    """The review page calls the same function as the tool: a follow-up the key of the
    page cannot read gives no row and no count. The ui key holds no work label."""
    jan = fu_world.ids["jan"]
    today = periods.today()
    # A follow-up with the label work, as the ui key does not hold it.
    result = _call_tool(
        fu_world,
        fu_server,
        "add_note",
        {"text": "A work follow-up.", "linked_ids": [jan], "due": today.isoformat()},
        key="network-bot",
    )
    fu = _ok(result)["note"]["id"]
    # The network bot sees the item in the tool.
    result = _call_tool(
        fu_world, fu_server, "review_due", {"kind": "follow_up_due"}, key="network-bot"
    )
    items = due_of(_ok(result)["items"], "follow_up")
    assert [i["note"]["id"] for i in items] == [fu]
    # The review page of the ui key gives no row of the hidden follow-up.
    r = fu_client.get("/review")
    assert r.status_code == 200
    assert fu not in r.text
    assert "A work follow-up." not in r.text


# --- the web app (section 10) ------------------------------------------------------------------


def test_person_page_shows_the_follow_up_and_done_closes_it(
    fu_world, fu_pool, fu_client, fu_server
):
    """The person page shows the follow-up with the due date, and the form of the Done
    button closes it, with the label of the follow-up on the new note."""
    jan = fu_world.ids["jan"]
    today = periods.today()
    result = _call_tool(
        fu_world,
        fu_server,
        "add_note",
        {"text": "Call Jan back.", "linked_ids": [jan], "due": today.isoformat()},
    )
    fu = _ok(result)["note"]["id"]
    # The page shows the due date and the text of the note.
    html = fu_client.get(f"/people/{jan}").text
    assert "Follow-ups" in html
    assert "Call Jan back." in html
    assert today.isoformat() in html
    # The Done button closes the follow-up.
    r = post(fu_client, f"/notes/{fu}/done", {"next": f"/people/{jan}"})
    assert r.status_code == 303
    assert "done=follow_up_done" in r.headers["location"]
    with psycopg.connect(fu_world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute("SELECT closed_by FROM notes WHERE entity_id = %s", (fu,)).fetchone()
        assert row["closed_by"] is not None
        # The new note has the text Done. and the label of the follow-up.
        cid = row["closed_by"]
        note = conn.execute("SELECT text FROM notes WHERE entity_id = %s", (cid,)).fetchone()
        assert note["text"] == "Done."
        new_labels = {
            str(r2["label_id"])
            for r2 in conn.execute(
                "SELECT label_id FROM entity_labels WHERE entity_id = %s", (cid,)
            )
        }
        old_labels = {
            str(r2["label_id"])
            for r2 in conn.execute("SELECT label_id FROM entity_labels WHERE entity_id = %s", (fu,))
        }
        assert new_labels == old_labels == {fu_world.ids["label:family"]}


def test_project_page_shows_the_follow_up_and_done_closes_it(fu_world, fu_pool, fu_server):
    """The project page shows the follow-up, and the Done button closes it (section 10
    of the follow-up plan). The key network-bot reads the label work of the project."""
    harbor = fu_world.ids["project_harbor"]
    today = periods.today()
    result = _call_tool(
        fu_world,
        fu_server,
        "add_note",
        {"text": "Ship the harbor report.", "linked_ids": [harbor], "due": today.isoformat()},
        key="network-bot",
    )
    fu = _ok(result)["note"]["id"]
    client = make_client(fu_pool, key=DEV_KEYS["network-bot"])
    # The page shows the due date and the text of the note.
    html = client.get(f"/projects/{harbor}").text
    assert "Follow-ups" in html
    assert "Ship the harbor report." in html
    assert today.isoformat() in html
    # The Done button closes the follow-up.
    r = post(client, f"/notes/{fu}/done", {"next": f"/projects/{harbor}"})
    assert r.status_code == 303
    assert "done=follow_up_done" in r.headers["location"]
    with psycopg.connect(fu_world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute("SELECT closed_by FROM notes WHERE entity_id = %s", (fu,)).fetchone()
        assert row["closed_by"] is not None


def test_review_page_shows_the_follow_up_kinds(fu_world, fu_pool, fu_client, fu_server):
    """The review page shows the two kinds with the text of the note, and the name
    links to the page of the person, where the Done button sits."""
    jan = fu_world.ids["jan"]
    today = periods.today()
    for text, due, date in (
        ("An old job.", today - timedelta(days=1), today - timedelta(days=2)),
        ("A new job.", today, today),
    ):
        result = _call_tool(
            fu_world,
            fu_server,
            "add_note",
            {"text": text, "linked_ids": [jan], "due": due.isoformat(), "date": date.isoformat()},
        )
        assert not result.is_error
    html = fu_client.get("/review").text
    assert "follow_up_overdue" in html and "follow_up_due" in html
    # The note text shows in the row of the item.
    assert "An old job." in html and "A new job." in html
    # The name links to the page of the person, not to the review page of the person.
    assert f'href="/people/{jan}"' in html


def test_note_form_with_due_date(fu_world, fu_pool, fu_client):
    """The note form of the person page with the due date makes a follow-up, and
    without it makes a normal note."""
    jan = fu_world.ids["jan"]
    due_day = periods.today() + timedelta(days=2)
    r = post(fu_client, f"/people/{jan}/notes", {"text": "With a due.", "due": due_day.isoformat()})
    assert r.status_code == 303
    r = post(fu_client, f"/people/{jan}/notes", {"text": "Without a due."})
    assert r.status_code == 303
    with psycopg.connect(fu_world.conninfo, row_factory=dict_row) as conn:
        with_due = conn.execute("SELECT due_on FROM notes WHERE text = 'With a due.'").fetchone()
        assert with_due["due_on"] == due_day
        without = conn.execute("SELECT due_on FROM notes WHERE text = 'Without a due.'").fetchone()
        assert without["due_on"] is None
