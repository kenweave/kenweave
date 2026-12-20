"""The text edit of a note (the open question of 2026-12-18, option C).

The web app gets an edit of the text, and a bot changes the text with add_note and
the note_id of the note. The audit row keeps the old and the new text.

The tool tests run through the tool functions of the MCP server, and the web tests
through the web routes, on a committed database of their own, as test_follow_ups.py
does. The scenario is the real case of 2026-12-18: the network bot wrote a note with
"March 2025" for "last March", and the right year was 2026. The names are the seed
family of the test, not the names of the live install.
"""

import asyncio

import psycopg
import pytest
from psycopg.rows import dict_row

from kenweave import seed
from kenweave.db import make_pool
from kenweave.migrate import migrate
from kenweave.scope import authenticate
from kenweave.seed import DEV_KEYS
from kenweave.server import build_server, current_scope
from kenweave.tool_errors import UUID_EXAMPLE

from .conftest import World, _fresh_database
from .test_web import make_client, post

NOT_FOUND_TEXT = "No entity with this ID is visible to this key."
# The answer of the tool holds the not_found hint of add_note (tool_errors.py), so
# the tool text is the plain text plus the hint. The web route shows the plain text.
TOOL_NOT_FOUND_TEXT = NOT_FOUND_TEXT + " Check the ID. Get the ID from an earlier answer."
ERASURE_TEXT = (
    "There is an open erasure request for this person. A person must resolve it on the "
    "review page before the store writes about the person again."
)
# The text of the narrow rule (the answer of 2026-12-18): a key changes only the
# text of a note its own key wrote.
WRITER_TEXT = (
    "This key did not write the note. Only the key that wrote a note can change its "
    "text. Change the text in the web app."
)
EMPTY_TEXT = "The note text is empty."
EDIT_INPUTS = "Give only 'note_id' and 'text' with a change of the text."
READ_ONLY_TEXT = "This key has read access only."
FIELD_TEXT = "This key cannot read the field group 'notes'."

# The case of 2026-12-18: the wrong year and the right year.
WRONG_TEXT = "Met Jan in March 2025 at the Fit Gym."
RIGHT_TEXT = "Met Jan in March 2026 at the Fit Gym."
CASE_DATE = "2026-12-18"


@pytest.fixture(scope="module")
def nt_world():
    url = _fresh_database("people_note_text_test")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        ids = seed.load(conn)
    return World(url, ids)


@pytest.fixture(scope="module")
def nt_pool(nt_world):
    pool = make_pool(nt_world.conninfo)
    yield pool
    pool.close()


@pytest.fixture(scope="module")
def nt_server(nt_pool):
    return build_server(nt_pool)


@pytest.fixture(scope="module")
def nt_client(nt_pool):
    return make_client(nt_pool)


def _rows(world, sql, params=()):
    """The rows of one query on the committed database of the module."""
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        return conn.execute(sql, params).fetchall()


def _audit_rows(world, note_id):
    """The audit rows of one note, in the order of the writes."""
    return _rows(
        world,
        "SELECT tool, action, old_values, new_values FROM audit_log"
        " WHERE target_type = 'entity' AND target_id = %s ORDER BY id",
        (note_id,),
    )


def _audience(world, note_id):
    """The label names of one note."""
    return {
        r["name"]
        for r in _rows(
            world,
            "SELECT e.display_name AS name FROM entity_labels l"
            " JOIN entities e ON e.id = l.label_id WHERE l.entity_id = %s",
            (note_id,),
        )
    }


def _note(world, note_id):
    """The row of one note: date, text, source_id."""
    return _rows(world, "SELECT date, text, source_id FROM notes WHERE entity_id = %s", (note_id,))[
        0
    ]


def _note_source(world, note_id):
    """The source row of one note (field 'note'), or None."""
    rows = _rows(
        world,
        "SELECT kind, url, purpose, status FROM fact_sources"
        " WHERE target_type = 'entity' AND field = 'note' AND target_id = %s",
        (note_id,),
    )
    return rows[0] if rows else None


def _call_tool(world, server, name, args, key="ui"):
    """One call of the MCP server against the committed database, with the dev key."""
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS[key])
    tok = current_scope.set(scope)
    try:
        return asyncio.run(server.call_tool(name, args))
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


def _close_request(world, request_id):
    """Close an erasure request, so the later tests of the module work as they stand."""
    with psycopg.connect(world.conninfo, autocommit=True) as conn:
        conn.execute("UPDATE proposals SET status = 'closed' WHERE id = %s", (request_id,))


# --- the tool path -----------------------------------------------------------------------


def test_a_note_with_a_wrong_year_and_its_fix(nt_world, nt_server):
    """The scenario of the case of 2026-12-18, through the tool.

    The network bot wrote a note with "March 2025" for "last March", and the right
    year was 2026. It changes the text with add_note and the note_id of the note,
    and it does not add a second note for the correction.
    """
    jan = nt_world.ids["jan"]
    # 1. The note with the wrong year: a work note about Jan, with a source.
    result = _call_tool(
        nt_world,
        nt_server,
        "add_note",
        {
            "text": WRONG_TEXT,
            "linked_ids": [jan],
            "audience": "work",
            "source": {"kind": "from_person", "purpose": "Jan told it."},
            "date": CASE_DATE,
        },
        key="network-bot",
    )
    note_id = _ok(result)["note"]["id"]
    # 2. The fix: the same key, the note_id and the new text only. The narrow rule
    # (the answer of 2026-12-18): the key changes the text of its own note.
    result = _call_tool(
        nt_world,
        nt_server,
        "add_note",
        {"note_id": note_id, "text": RIGHT_TEXT},
        key="network-bot",
    )
    data = _ok(result)
    # The answer holds the note after the change, and no new person.
    assert data["note"]["text"] == RIGHT_TEXT
    assert data["note"]["date"] == CASE_DATE
    assert data["created_people"] == []
    # 3. Read the note: search_notes gives the new text and the old date.
    items = _ok(
        _call_tool(nt_world, nt_server, "search_notes", {"about_id": jan}, key="network-bot")
    )["items"]
    found = [i for i in items if i["id"] == note_id]
    assert found, "the note is in search_notes"
    assert found[0]["text"] == RIGHT_TEXT
    assert found[0]["date"] == CASE_DATE
    # The rule of the change: a change of the text changes only the text. The date,
    # the audience and the source stay.
    assert _note(nt_world, note_id)["date"].isoformat() == CASE_DATE
    assert _audience(nt_world, note_id) == {"work"}
    source = _note_source(nt_world, note_id)
    assert source["kind"] == "from_person" and source["status"] == "confirmed"
    # The audit rule: one row for the change, with the old and the new text, and
    # the tool name of the caller (add_note, the answer of 2026-12-18). The note
    # holds two create rows: the note itself and its source (the GDPR plan).
    rows = _audit_rows(nt_world, note_id)
    assert len([r for r in rows if r["action"] == "create"]) == 2
    updates = [r for r in rows if r["action"] == "update"]
    assert [(r["tool"], r["action"]) for r in updates] == [("add_note", "update")]
    assert updates[0]["old_values"] == {"text": WRONG_TEXT}
    assert updates[0]["new_values"] == {"text": RIGHT_TEXT}


def test_a_second_key_gets_forbidden_from_the_tool(nt_world, nt_server):
    """The narrow rule of the tool path (the answer of 2026-12-18).

    The key that wrote the note changes it (the test above). A second key that sees
    the note gets forbidden: the tools change only the notes of their own key. The
    web app keeps the wide rule (the test of the web route below).
    """
    els = nt_world.ids["els"]
    text = "Els asked for the family photos."
    result = _call_tool(
        nt_world, nt_server, "add_note", {"text": text, "linked_ids": [els]}, key="family-bot"
    )
    note_id = _ok(result)["note"]["id"]
    # The ui key sees the note: it holds the family label of the note, and it sees
    # Els. It did not write the note, so it gets forbidden, and the text says what
    # to do. This is no leak: the key already sees the note.
    result = _call_tool(
        nt_world,
        nt_server,
        "add_note",
        {"note_id": note_id, "text": text + " (fixed)."},
        key="ui",
    )
    assert _error_code(result) == "forbidden"
    assert _error_message(result) == WRITER_TEXT
    # The failed call changed nothing: the text stays, and no audit row.
    assert _note(nt_world, note_id)["text"] == text
    assert len(_audit_rows(nt_world, note_id)) == 1


def test_a_key_that_cannot_see_the_note_gets_not_found(nt_world, nt_server):
    """The leak rule on the tool path.

    A note the key cannot see and an unknown ID give the same not_found. The hidden
    note does not give forbidden: the visibility check comes before the narrow rule.
    """
    jan = nt_world.ids["jan"]
    result = _call_tool(
        nt_world,
        nt_server,
        "add_note",
        {"text": "Jan holds the work photos.", "linked_ids": [jan], "audience": "work"},
        key="network-bot",
    )
    note_id = _ok(result)["note"]["id"]
    # The family-bot key holds no work label: it cannot see the note.
    hidden = _call_tool(
        nt_world,
        nt_server,
        "add_note",
        {"note_id": note_id, "text": "Jan holds the work photos (fixed)."},
        key="family-bot",
    )
    assert _error_code(hidden) == "not_found"
    unknown = _call_tool(
        nt_world,
        nt_server,
        "add_note",
        {"note_id": UUID_EXAMPLE, "text": "A text."},
        key="family-bot",
    )
    assert _error_code(unknown) == "not_found"
    # The same text for the hidden note and the unknown ID (the leak rule).
    assert _error_message(hidden) == _error_message(unknown) == TOOL_NOT_FOUND_TEXT


def test_a_read_only_key_gets_the_write_error(nt_world, nt_server):
    # The write rule: the key needs write access. The check comes before every
    # other check, so the reader gets the write error for any note_id.
    result = _call_tool(
        nt_world,
        nt_server,
        "add_note",
        {"note_id": UUID_EXAMPLE, "text": "A text."},
        key="reader",
    )
    assert _error_code(result) == "read_only"
    assert _error_message(result) == READ_ONLY_TEXT


def test_a_key_without_the_notes_field_gets_the_field_error(nt_world, nt_server):
    # The field rule: the key needs the field group `notes`. The leak key has write
    # access but holds only the fields relations and gender.
    result = _call_tool(
        nt_world,
        nt_server,
        "add_note",
        {"note_id": UUID_EXAMPLE, "text": "A text."},
        key="leak",
    )
    assert _error_code(result) == "forbidden_field"
    assert _error_message(result) == FIELD_TEXT


def test_an_open_erasure_request_blocks_the_change(nt_world, nt_server, nt_client):
    """The erasure rule of the tool path, and the rule of the web app.

    While an erasure request is open, the store refuses the change through the tool,
    as each other write about the person does. The web app does not refuse: the user
    can still write and act on the request (the design of refuse_open_erasure).
    """
    els = nt_world.ids["els"]
    result = _call_tool(
        nt_world,
        nt_server,
        "add_note",
        {"text": "Els got the family photos.", "linked_ids": [els]},
        key="ui",
    )
    note_id = _ok(result)["note"]["id"]
    result = _call_tool(
        nt_world,
        nt_server,
        "suggest",
        {"type": "erasure_request", "text": "Delete my record.", "linked_ids": [els]},
        key="ui",
    )
    request_id = _ok(result)["suggestion"]["id"]
    # The tool refuses the change: the erasure text, and the name of no ID.
    result = _call_tool(
        nt_world,
        nt_server,
        "add_note",
        {"note_id": note_id, "text": "Els got the family photos (fixed)."},
        key="ui",
    )
    assert _error_code(result) == "forbidden"
    assert _error_message(result) == ERASURE_TEXT
    # The web app allows the change: the user acts on the request herself.
    r = post(
        nt_client,
        f"/notes/{note_id}/text",
        {"text": "Els got the family photos (fixed).", "next": f"/people/{els}"},
    )
    assert r.status_code == 303
    assert _note(nt_world, note_id)["text"] == "Els got the family photos (fixed)."
    _close_request(nt_world, request_id)


def test_the_people_of_a_hidden_note_do_not_reach_the_erasure_check(nt_world, nt_server):
    """The leak rule inside the erasure resolver (the follow-up plan, section 9).

    A note the key cannot see gives no people to the erasure check. The person of
    the note stays out of the check, so the hidden note gives not_found, and not
    the erasure refusal.
    """
    jan = nt_world.ids["jan"]
    result = _call_tool(
        nt_world,
        nt_server,
        "add_note",
        {"text": "Jan holds the work photos.", "linked_ids": [jan], "audience": "work"},
        key="network-bot",
    )
    note_id = _ok(result)["note"]["id"]
    result = _call_tool(
        nt_world,
        nt_server,
        "suggest",
        {"type": "erasure_request", "text": "Delete my record.", "linked_ids": [jan]},
        key="family-bot",
    )
    request_id = _ok(result)["suggestion"]["id"]
    # The family-bot key sees Jan, but it cannot see the work note. The people of
    # the hidden note must not reach the erasure check (the leak rule).
    result = _call_tool(
        nt_world,
        nt_server,
        "add_note",
        {"note_id": note_id, "text": "Jan holds the work photos (fixed)."},
        key="family-bot",
    )
    assert _error_code(result) == "not_found"
    assert _error_message(result) == TOOL_NOT_FOUND_TEXT
    _close_request(nt_world, request_id)


def test_a_repeat_with_the_same_text_changes_nothing(nt_world, nt_server):
    # The same-text rule, as set_note_audience does: a repeat call changes nothing
    # and writes no audit row.
    els = nt_world.ids["els"]
    text = "Els called about the family photos."
    result = _call_tool(
        nt_world, nt_server, "add_note", {"text": text, "linked_ids": [els]}, key="family-bot"
    )
    note_id = _ok(result)["note"]["id"]
    result = _call_tool(
        nt_world, nt_server, "add_note", {"note_id": note_id, "text": text}, key="family-bot"
    )
    assert _ok(result)["note"]["text"] == text
    assert _note(nt_world, note_id)["text"] == text
    # One row only: the create of the note. The repeat wrote no row.
    assert len(_audit_rows(nt_world, note_id)) == 1


def test_two_changes_write_two_audit_rows(nt_world, nt_server):
    # The audit rule: one audit row for each change, with the old and the new text.
    els = nt_world.ids["els"]
    result = _call_tool(
        nt_world,
        nt_server,
        "add_note",
        {"text": "Els called about the photos.", "linked_ids": [els]},
        key="family-bot",
    )
    note_id = _ok(result)["note"]["id"]
    for text in ("Els called about the album.", "Els called about the family album."):
        result = _call_tool(
            nt_world, nt_server, "add_note", {"note_id": note_id, "text": text}, key="family-bot"
        )
        assert not result.is_error
    updates = [r for r in _audit_rows(nt_world, note_id) if r["action"] == "update"]
    assert len(updates) == 2
    assert updates[0]["old_values"] == {"text": "Els called about the photos."}
    assert updates[0]["new_values"] == {"text": "Els called about the album."}
    assert updates[1]["old_values"] == {"text": "Els called about the album."}
    assert updates[1]["new_values"] == {"text": "Els called about the family album."}


def test_a_note_id_with_another_input_gives_invalid_input(nt_world, nt_server):
    # The call-shape rule: a change of the text changes only the text. Another
    # write input with note_id gives invalid_input, and the message names it.
    els = nt_world.ids["els"]
    result = _call_tool(
        nt_world,
        nt_server,
        "add_note",
        {"text": "Els called about the photos.", "linked_ids": [els]},
        key="family-bot",
    )
    note_id = _ok(result)["note"]["id"]
    result = _call_tool(
        nt_world,
        nt_server,
        "add_note",
        {
            "note_id": note_id,
            "text": "Els called about the photos (fixed).",
            "date": CASE_DATE,
            "audience": "family",
        },
        key="family-bot",
    )
    assert _error_code(result) == "invalid_input"
    message = _error_message(result)
    assert message.startswith(EDIT_INPUTS)
    assert "'date', 'audience'" in message
    # The example shows the shape of a right call.
    assert UUID_EXAMPLE in message


def test_an_empty_text_gives_the_error_of_add_note(nt_world, nt_server):
    # The text rule: the text follows the checks of add_note. A whitespace-only
    # text gives the same error as an empty one.
    els = nt_world.ids["els"]
    text = "Els called about the photos."
    result = _call_tool(
        nt_world, nt_server, "add_note", {"text": text, "linked_ids": [els]}, key="family-bot"
    )
    note_id = _ok(result)["note"]["id"]
    result = _call_tool(
        nt_world, nt_server, "add_note", {"note_id": note_id, "text": "   "}, key="family-bot"
    )
    assert _error_code(result) == "invalid_input"
    assert _error_message(result) == EMPTY_TEXT
    assert _note(nt_world, note_id)["text"] == text


# --- the web route -----------------------------------------------------------------------


def test_the_web_app_edits_the_text_of_a_note(nt_world, nt_server, nt_client):
    """The scenario of the case of 2026-12-18, through the web route.

    The family bot wrote a note with the wrong year. The web user of the ui key
    changes the text: the web app keeps the wide rule, so a key that sees the note
    may change it, also when it did not write it.
    """
    jan = nt_world.ids["jan"]
    wrong = "Jan said the photos are from March 2025."
    right = "Jan said the photos are from March 2026."
    result = _call_tool(
        nt_world,
        nt_server,
        "add_note",
        {
            "text": wrong,
            "linked_ids": [jan],
            "source": {"kind": "from_person", "purpose": "Jan told it."},
            "date": CASE_DATE,
        },
        key="family-bot",
    )
    note_id = _ok(result)["note"]["id"]
    r = post(nt_client, f"/notes/{note_id}/text", {"text": right, "next": f"/people/{jan}"})
    assert r.status_code == 303
    assert "done=text_edited" in r.headers["location"]
    # The read: the person page and search_notes show the new text.
    html = nt_client.get(f"/people/{jan}").text
    assert right in html and wrong not in html
    items = _ok(_call_tool(nt_world, nt_server, "search_notes", {"about_id": jan}, key="ui"))[
        "items"
    ]
    found = [i for i in items if i["id"] == note_id]
    assert found, "the note is in search_notes"
    assert found[0]["text"] == right
    # The rule of the change: a change of the text changes only the text. The date,
    # the audience and the source stay.
    assert _note(nt_world, note_id)["date"].isoformat() == CASE_DATE
    assert _audience(nt_world, note_id) == {"family"}
    source = _note_source(nt_world, note_id)
    assert source["kind"] == "from_person"
    # The audit rule, and the tool name of the web route (the answer of 2026-12-18):
    # the web route writes update_note, as the audience change does.
    updates = [r for r in _audit_rows(nt_world, note_id) if r["action"] == "update"]
    assert len(updates) == 1
    assert updates[0]["tool"] == "update_note"
    assert updates[0]["old_values"] == {"text": wrong}
    assert updates[0]["new_values"] == {"text": right}


def test_the_web_route_of_a_hidden_note_gives_not_found(nt_world, nt_server, nt_pool):
    """The leak rule on the web route.

    A key that cannot see the note gets the not_found of the store, and an unknown
    ID gives the same text. The web user of the network-bot key holds no family
    label: it cannot see the family note of the family bot.
    """
    els = nt_world.ids["els"]
    text = "Els asked for the family photos."
    result = _call_tool(
        nt_world, nt_server, "add_note", {"text": text, "linked_ids": [els]}, key="family-bot"
    )
    note_id = _ok(result)["note"]["id"]
    hidden_client = make_client(nt_pool, key=DEV_KEYS["network-bot"])
    hidden = post(hidden_client, f"/notes/{note_id}/text", {"text": text + " (fixed)."})
    assert hidden.status_code == 404
    assert NOT_FOUND_TEXT in hidden.text
    unknown = post(hidden_client, f"/notes/{UUID_EXAMPLE}/text", {"text": text + " (fixed)."})
    assert unknown.status_code == 404
    assert NOT_FOUND_TEXT in unknown.text


def test_a_read_only_web_user_cannot_edit(nt_world, nt_server, nt_pool, nt_client):
    """The write rule and the form rule on the web app.

    The form shows only for a key with write access. A read-only key gets the write
    error when it posts, as the service rule says.
    """
    jan = nt_world.ids["jan"]
    text = "Jan called about the family photos."
    result = _call_tool(
        nt_world, nt_server, "add_note", {"text": text, "linked_ids": [jan]}, key="family-bot"
    )
    note_id = _ok(result)["note"]["id"]
    # The cos-bot key reads the notes but holds no write access: the note shows on
    # the page, and the edit form does not.
    reader = make_client(nt_pool, key=DEV_KEYS["cos-bot"])
    html = reader.get(f"/people/{jan}").text
    assert text in html
    assert "Edit text…" not in html
    r = post(reader, f"/notes/{note_id}/text", {"text": text + " (fixed)."})
    assert r.status_code == 400
    assert READ_ONLY_TEXT in r.text
    # The ui key holds write access: the form shows.
    assert "Edit text…" in nt_client.get(f"/people/{jan}").text


def test_an_empty_text_in_the_web_form_gives_the_error(nt_world, nt_server, nt_client):
    # The text rule on the web route: the same checks as add_note.
    els = nt_world.ids["els"]
    text = "Els asked for the family photos."
    result = _call_tool(
        nt_world, nt_server, "add_note", {"text": text, "linked_ids": [els]}, key="family-bot"
    )
    note_id = _ok(result)["note"]["id"]
    r = post(nt_client, f"/notes/{note_id}/text", {"text": "   ", "next": f"/people/{els}"})
    assert r.status_code == 400
    assert EMPTY_TEXT in r.text
    assert _note(nt_world, note_id)["text"] == text


def test_a_repeat_with_the_same_text_in_the_web_writes_no_row(nt_world, nt_server, nt_client):
    # The same-text rule on the web route, as set_note_audience does.
    els = nt_world.ids["els"]
    text = "Els asked for the family album."
    result = _call_tool(
        nt_world, nt_server, "add_note", {"text": text, "linked_ids": [els]}, key="family-bot"
    )
    note_id = _ok(result)["note"]["id"]
    r = post(nt_client, f"/notes/{note_id}/text", {"text": text, "next": f"/people/{els}"})
    assert r.status_code == 303
    assert len(_audit_rows(nt_world, note_id)) == 1
