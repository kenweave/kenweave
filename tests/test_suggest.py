"""The feedback flow: a bot sends a suggestion and the admin decides.

The service level of docs/plans/done/feedback-plan.md. The web level lives in
test_suggestions_web.py. Each test rolls back its writes.
"""

import datetime as dt

import pytest

from kenweave import service
from kenweave.errors import StoreError
from kenweave.merge import merge_person


def _audit_count(conn, target_id: str) -> int:
    return conn.execute(
        "SELECT count(*) AS n FROM audit_log WHERE target_id = %s", (target_id,)
    ).fetchone()["n"]


def _count(conn, table: str) -> int:
    return conn.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]  # noqa: S608


# --- the tool --------------------------------------------------------------------------


def test_a_call_makes_a_row_the_links_and_an_audit_row(conn, ids, scope_of):
    family_bot = scope_of("family-bot")
    out = service.suggest(
        conn, family_bot, "missing_tool", "A tool to call a person.", [ids["jan"]]
    )
    assert out["created"] is True
    s = out["suggestion"]
    assert s["type"] == "missing_tool"
    assert s["text"] == "A tool to call a person."
    assert s["status"] == "open"
    assert s["linked"] == [{"id": ids["jan"], "type": "person", "name": "Jan Vos"}]
    row = conn.execute(
        "SELECT kind, suggestion_type, status, label_id FROM proposals WHERE id = %s",
        (s["id"],),
    ).fetchone()
    assert (row["kind"], row["suggestion_type"], row["status"]) == (
        "suggestion",
        "missing_tool",
        "open",
    )
    assert str(row["label_id"]) == ids["label:family"]  # the default label of family_bot
    assert _audit_count(conn, s["id"]) == 1
    audit = conn.execute(
        "SELECT tool, action, target_type FROM audit_log WHERE target_id = %s", (s["id"],)
    ).fetchone()
    assert (audit["tool"], audit["action"], audit["target_type"]) == (
        "suggest",
        "create",
        "proposal",
    )


def test_a_read_only_key_cannot_suggest(conn, scope_of):
    with pytest.raises(StoreError) as exc:
        service.suggest(conn, scope_of("cos-bot"), "missing_tool", "A tool to call a person.")
    assert exc.value.code == "read_only"


def test_an_unknown_type_gives_invalid_input(conn, scope_of):
    with pytest.raises(StoreError) as exc:
        service.suggest(conn, scope_of("family-bot"), "weird_type", "A word.")
    assert exc.value.code == "invalid_input"


def test_a_category_text_outside_the_form_gives_invalid_input(conn, ids, scope_of):
    before = _count(conn, "proposals")
    with pytest.raises(StoreError) as exc:
        service.suggest(conn, scope_of("family-bot"), "category", "a swimming pool", [ids["gym"]])
    assert exc.value.code == "invalid_input"
    assert "swimming_school" in exc.value.message
    assert _count(conn, "proposals") == before


def test_the_category_word_is_stored_in_lower_case(conn, ids, scope_of):
    out = service.suggest(conn, scope_of("family-bot"), "category", "Swimming_Pool", [ids["gym"]])
    assert out["suggestion"]["text"] == "swimming_pool"
    row = conn.execute(
        "SELECT text FROM proposals WHERE id = %s", (out["suggestion"]["id"],)
    ).fetchone()
    assert row["text"] == "swimming_pool"


def test_a_text_of_more_than_1000_characters_gives_invalid_input(conn, scope_of):
    with pytest.raises(StoreError) as exc:
        service.suggest(conn, scope_of("family-bot"), "missing_tool", "x" * 1001)
    assert exc.value.code == "invalid_input"


# --- the leak rule -----------------------------------------------------------------------


def test_a_send_with_a_hidden_link_gives_not_found_and_no_row(conn, ids, custom_scope):
    # A key with a new label does not see jan.
    narrow = custom_scope(ids, ["els"], write=True)
    before = _count(conn, "proposals")
    with pytest.raises(StoreError) as exc:
        service.suggest(
            conn, narrow, "data_correction", "Fix the birthday of Jan Vos.", [ids["jan"]]
        )
    assert exc.value.code == "not_found"
    assert _count(conn, "proposals") == before


def test_a_narrow_key_never_sees_a_suggestion_with_a_hidden_link(conn, ids, scope_of, custom_scope):
    family_bot = scope_of("family-bot")
    out = service.suggest(
        conn, family_bot, "data_correction", "Fix the birthday of Jan Vos.", [ids["jan"]]
    )
    sid = out["suggestion"]["id"]
    # A key that sees jan gets the suggestion.
    wide = custom_scope(ids, ["jan"])
    listed = service.list_proposals(conn, wide, kind="suggestion")
    assert [p["id"] for p in listed] == [sid]
    assert listed[0]["key"] == "family-bot"
    # A key without jan sees nothing, and a decision on the ID gives not_found.
    narrow_read = custom_scope(ids, ["els"])
    assert service.list_proposals(conn, narrow_read, kind="suggestion") == []
    narrow_write = custom_scope(ids, ["els"], write=True)
    with pytest.raises(StoreError) as exc:
        service.resolve_proposal(conn, narrow_write, sid, "close")
    assert exc.value.code == "not_found"


def test_an_unlinked_suggestion_follows_its_label(conn, ids, scope_of, custom_scope):
    family_bot = scope_of("family-bot")  # default label: family
    out = service.suggest(conn, family_bot, "missing_tool", "A tool to call a person.")
    sid = out["suggestion"]["id"]
    # A key with the family label sees it. A key without it does not.
    assert [p["id"] for p in service.list_proposals(conn, scope_of("cos-bot"))] == [sid]
    assert service.list_proposals(conn, scope_of("reader")) == []
    # A write key without the label cannot decide it.
    narrow = custom_scope(ids, ["dana"], write=True)
    with pytest.raises(StoreError) as exc:
        service.resolve_proposal(conn, narrow, sid, "close")
    assert exc.value.code == "not_found"


def test_the_waiting_places_list_only_visible_places(conn, ids, scope_of, custom_scope):
    ui = scope_of("ui")
    p1 = service.set_place(conn, ui, name="Pool One", category="other")["place"]["id"]
    p2 = service.set_place(conn, ui, name="Pool Two", category="other")["place"]["id"]
    family_bot = scope_of("family-bot")
    service.suggest(conn, family_bot, "category", "swimming_pool", [p1])
    service.suggest(conn, family_bot, "category", "swimming_pool", [p2])
    # A key that sees only p1 lists only p1. The hidden row is not in the count.
    narrow = custom_scope({**ids, "pool_one": p1}, ["pool_one"])
    groups = service.list_category_suggestions(conn, narrow)
    assert len(groups) == 1
    assert groups[0]["word"] == "swimming_pool"
    assert groups[0]["count"] == 1
    assert [p["id"] for p in groups[0]["waiting"]] == [p1]
    # A key that sees both places lists both.
    wide = custom_scope({**ids, "pool_one": p1, "pool_two": p2}, ["pool_one", "pool_two"])
    groups = service.list_category_suggestions(conn, wide)
    assert groups[0]["count"] == 2
    assert {p["id"] for p in groups[0]["waiting"]} == {p1, p2}


# --- the repeat call ---------------------------------------------------------------------


def test_linked_ids_hold_people_places_and_events_only(conn, ids, scope_of):
    # A note that a bot deletes later would remove the link. The send refuses a note.
    before = _count(conn, "proposals")
    with pytest.raises(StoreError) as exc:
        service.suggest(
            conn,
            scope_of("family-bot"),
            "data_correction",
            "Fix the note of Jan Vos.",
            [ids["note_jan"]],
        )
    assert exc.value.code == "invalid_input"
    assert _count(conn, "proposals") == before


def test_a_merge_moves_the_proposal_links_of_the_merged_record(conn, ids, scope_of, custom_scope):
    # A suggestion linked to the record that merges away keeps its link on the record
    # that stays. It stays hidden from a key that cannot see that record.
    family_bot = scope_of("family-bot")
    stay = service.create_person(
        conn, family_bot, name="Femke de Vries", gender="female", birthday=dt.date(1990, 1, 1)
    )["person"]["id"]
    gone = service.create_person(
        conn, family_bot, name="Anke de Vries", gender="female", birthday=dt.date(1990, 1, 1)
    )["person"]["id"]
    out = service.suggest(
        conn, family_bot, "data_correction", "Fix the birthday of Anke de Vries.", [gone]
    )
    sid = out["suggestion"]["id"]
    merge_person(conn, family_bot, stay, gone, resolve={"name": "keep"})
    # The link now points to the record that stays.
    links = conn.execute(
        "SELECT entity_id FROM proposal_links WHERE proposal_id = %s", (sid,)
    ).fetchall()
    assert [str(row["entity_id"]) for row in links] == [stay]
    # A key that cannot see the record that stays still cannot see the suggestion.
    hidden = custom_scope(ids, ["dana"], write=True)
    assert service.list_proposals(conn, hidden, kind="suggestion") == []
    with pytest.raises(StoreError) as exc:
        service.resolve_proposal(conn, hidden, sid, "close")
    assert exc.value.code == "not_found"


def test_a_repeat_suggest_returns_the_open_row(conn, ids, scope_of):
    family_bot = scope_of("family-bot")
    first = service.suggest(
        conn, family_bot, "missing_tool", "A tool to call a person.", [ids["jan"]]
    )
    second = service.suggest(
        conn, family_bot, "missing_tool", "A tool to call a person.", [ids["jan"]]
    )
    assert first["created"] is True and second["created"] is False
    assert first["suggestion"]["id"] == second["suggestion"]["id"]
    # The repeat writes no audit row.
    assert _audit_count(conn, first["suggestion"]["id"]) == 1
    # A different link makes a new row.
    third = service.suggest(
        conn, family_bot, "missing_tool", "A tool to call a person.", [ids["els"]]
    )
    assert third["created"] is True
    assert third["suggestion"]["id"] != first["suggestion"]["id"]
    # A call after a decision makes a new row.
    service.resolve_proposal(conn, scope_of("ui"), first["suggestion"]["id"], "close")
    fourth = service.suggest(
        conn, family_bot, "missing_tool", "A tool to call a person.", [ids["jan"]]
    )
    assert fourth["created"] is True
    assert fourth["suggestion"]["id"] != first["suggestion"]["id"]


# --- the category flow -------------------------------------------------------------------


def test_an_accept_of_a_category_suggestion(conn, ids, scope_of):
    ui = scope_of("ui")
    place_id = service.set_place(conn, ui, name="Aquatic Center", category="other")["place"]["id"]
    out = service.suggest(conn, scope_of("family-bot"), "category", "swimming_pool", [place_id])
    sid = out["suggestion"]["id"]
    res = service.resolve_proposal(conn, ui, sid, "accept")
    assert res["status"] == "accepted"
    assert "swimming_pool" in service.list_categories(conn)
    assert service.get_place(conn, ui, place_id)["place"]["category"] == "swimming_pool"
    row = conn.execute("SELECT status, resolved_by FROM proposals WHERE id = %s", (sid,)).fetchone()
    assert row["status"] == "accepted" and row["resolved_by"]
    # The audit rows: the send, the word, the place and the decision.
    tools = {r["tool"] for r in conn.execute("SELECT tool FROM audit_log").fetchall()}
    assert {"suggest", "add_category", "set_place", "resolve_proposal"} <= tools


def test_the_accept_keeps_a_correct_category(conn, ids, scope_of):
    ui = scope_of("ui")
    place_id = service.set_place(conn, ui, name="Dance Studio", category="gym")["place"]["id"]
    out = service.suggest(conn, scope_of("family-bot"), "category", "dance_school", [place_id])
    service.resolve_proposal(conn, ui, out["suggestion"]["id"], "accept")
    # The place keeps its category. The word goes to the list.
    assert service.get_place(conn, ui, place_id)["place"]["category"] == "gym"
    assert "dance_school" in service.list_categories(conn)


def test_a_decline_changes_only_the_status(conn, ids, scope_of):
    ui = scope_of("ui")
    place_id = service.set_place(conn, ui, name="Ice Rink", category="other")["place"]["id"]
    out = service.suggest(conn, scope_of("family-bot"), "category", "ice_rink", [place_id])
    res = service.resolve_proposal(conn, ui, out["suggestion"]["id"], "decline")
    assert res["status"] == "declined"
    assert "ice_rink" not in service.list_categories(conn)
    assert service.get_place(conn, ui, place_id)["place"]["category"] == "other"
    row = conn.execute(
        "SELECT status FROM proposals WHERE id = %s", (out["suggestion"]["id"],)
    ).fetchone()
    assert row["status"] == "declined"
    # A second decision on a decided row fails.
    with pytest.raises(StoreError) as exc:
        service.resolve_proposal(conn, ui, out["suggestion"]["id"], "close")
    assert exc.value.code == "invalid_input"


def test_apply_category_word_handles_all_suggestions_of_the_word(conn, ids, scope_of):
    ui = scope_of("ui")
    p1 = service.set_place(conn, ui, name="Pool One", category="other")["place"]["id"]
    p2 = service.set_place(conn, ui, name="Pool Two")["place"]["id"]  # no category
    family_bot = scope_of("family-bot")
    a = service.suggest(conn, family_bot, "category", "swimming_pool", [p1])
    b = service.suggest(conn, family_bot, "category", "swimming_pool", [p2])
    res = service.apply_category_word(conn, ui, "swimming_pool")
    assert res == {"word": "swimming_pool", "accepted": 2, "places": 2}
    assert service.get_place(conn, ui, p1)["place"]["category"] == "swimming_pool"
    assert service.get_place(conn, ui, p2)["place"]["category"] == "swimming_pool"
    assert service.list_proposals(conn, ui, kind="suggestion") == []
    for sid in (a["suggestion"]["id"], b["suggestion"]["id"]):
        row = conn.execute("SELECT status FROM proposals WHERE id = %s", (sid,)).fetchone()
        assert row["status"] == "accepted"


# --- the audit ---------------------------------------------------------------------------


def test_a_failed_write_writes_nothing(conn, ids, scope_of):
    ui = scope_of("ui")
    place_id = service.set_place(conn, ui, name="Ice Rink", category="other")["place"]["id"]
    out = service.suggest(conn, scope_of("family-bot"), "category", "ice_rink", [place_id])
    sid = out["suggestion"]["id"]
    before = _count(conn, "audit_log")
    with pytest.raises(StoreError), conn.transaction():
        service.resolve_proposal(conn, ui, sid, "bogus")
    assert _count(conn, "audit_log") == before
