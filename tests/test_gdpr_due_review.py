"""Step 4 of the GDPR plan (docs/plans/done/gdpr-support-plan.md): the due list,
`review_due`, the review page and the erasure request (parts 5, 6 and 7).

The list tests run the same function the tool and the page use, on the shared test
database of the seed, each in a transaction that rolls back. The page and the tool-path
tests run in their own committed database, as test_web.py does. The names of the seed are
used, and the page and the tool are compared against each other.
"""

import asyncio
import re
import uuid
from datetime import timedelta

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from kenweave import compliance, periods, seed, service
from kenweave.db import make_pool
from kenweave.errors import StoreError
from kenweave.migrate import migrate
from kenweave.scope import authenticate
from kenweave.seed import DEV_KEYS
from kenweave.server import build_server, current_scope

from .conftest import World, _fresh_database
from .test_web import make_client, post


def code_of(func, *args, **kw) -> str:
    """The error code of a call that must fail."""
    with pytest.raises(StoreError) as error:
        func(*args, **kw)
    return error.value.code


def message_of(func, *args, **kw) -> str:
    with pytest.raises(StoreError) as error:
        func(*args, **kw)
    return error.value.message


def due_of(items: list[dict], kind: str) -> list[dict]:
    return [i for i in items if i["kind"] == kind]


def make_person(conn, ids: dict, label: str, name: str | None = None) -> tuple[str, str]:
    """A new person with one label, without a relation or a note. The tests of the
    review periods need a person without a last contact of their own."""
    name = name or f"Review person {uuid.uuid4().hex[:6]}"
    row = conn.execute(
        "INSERT INTO entities (type, display_name, properties) VALUES ('person', %s, %s)"
        " RETURNING id",
        (name, Jsonb({})),
    ).fetchone()
    conn.execute(
        "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
        (row["id"], ids[f"label:{label}"]),
    )
    return str(row["id"]), name


def web_source_day(conn, person_id: str, day) -> None:
    conn.execute("UPDATE fact_sources SET obtained_on = %s WHERE target_id = %s", (day, person_id))


# --- the due list (part 5) ---------------------------------------------------------------


def test_a_person_without_a_policy_gives_no_review_or_notice_item(conn, ids, scope_of):
    # No label has a policy on the fresh seed. Dana has an old web source with the status
    # proposed, and jan one too: without a policy they give no review or notice item, but
    # they give the proposed item, as the proposed value is not tied to a policy.
    items = compliance.due_items(conn, scope_of("family-bot"))
    assert not due_of(items, "review_no_contact")
    assert not due_of(items, "review_web")
    assert not due_of(items, "notice_due")
    assert not due_of(items, "notice_overdue")
    # The proposed items show for a person without a policy (the plan does not tie the
    # proposed value to a policy). The list gives the oldest date first (the follow-up
    # plan, section 14): Dana's value is older than Jan's.
    assert [i["name"] for i in due_of(items, "proposed")] == ["Dana Haddad", "Jan Vos"]


def test_notice_due_fires_in_the_coming_seven_days(conn, ids, scope_of):
    service.set_label_policy(conn, None, ids["label:work"], notice_days=7)
    jan = ids["jan"]
    today = periods.today()
    scope = scope_of("network-bot")
    # The deadline is in the coming 7 days: the item is `notice_due`. The edge day is the
    # seventh day, today included.
    for offset in (0, 3, 7):
        due = today + timedelta(days=offset)
        conn.execute(
            "UPDATE fact_sources SET notice_due = %s, notice_given_on = NULL WHERE target_id = %s",
            (due, jan),
        )
        got = due_of(compliance.due_items(conn, scope, day=today), "notice_due")
        assert [(i["name"], i["date"], i["label"]) for i in got] == [
            ("Jan Vos", due.isoformat(), "work")
        ]
    # The eighth day is out of the window.
    conn.execute(
        "UPDATE fact_sources SET notice_due = %s WHERE target_id = %s",
        (today + timedelta(days=8), jan),
    )
    assert due_of(compliance.due_items(conn, scope, day=today), "notice_due") == []


def test_notice_overdue_after_the_deadline(conn, ids, scope_of):
    service.set_label_policy(conn, None, ids["label:work"], notice_days=7)
    jan = ids["jan"]
    today = periods.today()
    conn.execute(
        "UPDATE fact_sources SET notice_due = %s, notice_given_on = NULL WHERE target_id = %s",
        (today - timedelta(days=1), jan),
    )
    got = due_of(compliance.due_items(conn, scope_of("network-bot"), day=today), "notice_overdue")
    assert [(i["name"], i["date"]) for i in got] == [
        ("Jan Vos", (today - timedelta(days=1)).isoformat())
    ]
    assert (
        due_of(compliance.due_items(conn, scope_of("network-bot"), day=today), "notice_due") == []
    )


def test_a_given_notice_closes_the_item(conn, ids, scope_of):
    service.set_label_policy(conn, None, ids["label:work"], notice_days=7)
    jan = ids["jan"]
    today = periods.today()
    conn.execute(
        "UPDATE fact_sources SET notice_due = %s, notice_given_on = %s WHERE target_id = %s",
        (today - timedelta(days=1), today, jan),
    )
    items = compliance.due_items(conn, scope_of("network-bot"), day=today)
    assert due_of(items, "notice_overdue") == [] and due_of(items, "notice_due") == []


def test_review_no_contact_counts_from_the_day_the_record_was_made(conn, ids, scope_of):
    # A person with no last contact counts from the day the record was made.
    service.set_label_policy(conn, None, ids["label:work"], review_no_contact_days=30)
    pid, name = make_person(conn, ids, "work")
    created = conn.execute(
        "SELECT created_at::date AS created FROM entities WHERE id = %s", (pid,)
    ).fetchone()["created"]
    scope = scope_of("network-bot")
    day = created + timedelta(days=31)

    def mine(kind: str, d=None):
        # The seed people get their own items too, as their record is made on the same day.
        # The test looks only at the new person.
        items = compliance.due_items(conn, scope, day=day if d is None else d)
        return [i for i in due_of(items, kind) if i["name"] == name]

    # The edge day: the thirtieth day is not yet due, the thirty-first is.
    assert mine("review_no_contact", created + timedelta(days=30)) == []
    got = mine("review_no_contact")
    assert [(i["date"], i["label"]) for i in got] == [(created.isoformat(), "work")]
    # The day of the last contact moves the period.
    conn.execute(
        "UPDATE entities SET contacted_on = %s WHERE id = %s", (day - timedelta(days=10), pid)
    )
    assert mine("review_no_contact") == []
    # A review after the reference day clears the item, a review before it does not.
    conn.execute(
        "UPDATE entities SET contacted_on = %s WHERE id = %s", (day - timedelta(days=40), pid)
    )
    assert mine("review_no_contact")
    conn.execute("UPDATE entities SET reviewed_on = %s WHERE id = %s", (day, pid))
    assert mine("review_no_contact") == []
    conn.execute(
        "UPDATE entities SET reviewed_on = %s WHERE id = %s", (day - timedelta(days=50), pid)
    )
    assert mine("review_no_contact")


def test_review_web_fires_on_an_old_web_value(conn, ids, scope_of):
    service.set_label_policy(conn, None, ids["label:work"], review_web_days=90)
    jan = ids["jan"]
    today = periods.today()
    scope = scope_of("network-bot")
    # The edge day: a value of 90 days is not yet old, a value of 91 days is.
    web_source_day(conn, jan, today - timedelta(days=90))
    assert due_of(compliance.due_items(conn, scope, day=today), "review_web") == []
    web_source_day(conn, jan, today - timedelta(days=91))
    got = due_of(compliance.due_items(conn, scope, day=today), "review_web")
    assert [(i["name"], i["date"], i["label"]) for i in got] == [
        ("Jan Vos", (today - timedelta(days=91)).isoformat(), "work")
    ]
    # A review after the day of the value clears the item.
    conn.execute("UPDATE entities SET reviewed_on = %s WHERE id = %s", (today, jan))
    assert due_of(compliance.due_items(conn, scope, day=today), "review_web") == []
    conn.execute(
        "UPDATE entities SET reviewed_on = %s WHERE id = %s", (today - timedelta(days=92), jan)
    )
    assert due_of(compliance.due_items(conn, scope, day=today), "review_web")


def test_a_keep_ends_the_review_only_until_the_next_period(conn, ids, scope_of):
    # The review periods count from the reviewed_on: after a Keep the item is gone, and it
    # comes back one period later, as the period counts from the day of the review.
    service.set_label_policy(conn, None, ids["label:work"], review_no_contact_days=30)
    pid, name = make_person(conn, ids, "work")
    today = periods.today()
    scope = scope_of("network-bot")
    # A last contact 40 days ago: the item is due, as 40 days is older than the period.
    conn.execute(
        "UPDATE entities SET contacted_on = %s WHERE id = %s",
        (today - timedelta(days=40), pid),
    )
    got = [
        i
        for i in due_of(compliance.due_items(conn, scope, day=today), "review_no_contact")
        if i["name"] == name
    ]
    assert got
    # A Keep today: the reference day is today, and the item is gone.
    conn.execute("UPDATE entities SET reviewed_on = %s WHERE id = %s", (today, pid))
    got = [
        i
        for i in due_of(compliance.due_items(conn, scope, day=today), "review_no_contact")
        if i["name"] == name
    ]
    assert got == []
    # The item comes back one period later, as the period counts from the review.
    later = today + timedelta(days=31)
    got = [
        i
        for i in due_of(compliance.due_items(conn, scope, day=later), "review_no_contact")
        if i["name"] == name
    ]
    assert got


def test_proposed_fires_on_a_proposed_value(conn, ids, scope_of):
    # Jan has the web source of the seed with the status proposed. Dana has one too, but
    # network_bot does not hold her label, so he sees no item of hers.
    service.set_label_policy(conn, None, ids["label:work"], notice_days=30)
    got = due_of(compliance.due_items(conn, scope_of("network-bot")), "proposed")
    assert [i["name"] for i in got] == ["Jan Vos"]


def test_a_hidden_person_gives_no_item_and_no_count(conn, ids, scope_of):
    # Both labels get the same policy, and both people get an old web source. the network bot holds
    # the work label: he sees jan, and he sees no item and no count of dana.
    service.set_label_policy(conn, None, ids["label:work"], review_web_days=90)
    service.set_label_policy(conn, None, ids["label:daycare"], review_web_days=90)
    today = periods.today()
    web_source_day(conn, ids["jan"], today - timedelta(days=200))
    items = compliance.due_items(conn, scope_of("network-bot"))
    assert all(i["name"] == "Jan Vos" for i in items)
    assert due_of(items, "review_web")
    # The tool gives no count of hidden items: the count is the number of the items.
    assert len(items) == len([i for i in items if i["name"] == "Jan Vos"])


def test_an_item_names_only_a_label_the_key_holds(conn, ids, scope_of):
    # Jan has the family and the work label. The family policy is the shorter, and network_bot
    # holds the work label only: the item names the work label, and the family label is
    # not named, as the purpose error of step 3.
    service.set_label_policy(conn, None, ids["label:family"], review_web_days=10)
    service.set_label_policy(conn, None, ids["label:work"], review_web_days=90)
    today = periods.today()
    web_source_day(conn, ids["jan"], today - timedelta(days=50))
    got = due_of(compliance.due_items(conn, scope_of("network-bot")), "review_web")
    assert got and got[0]["label"] == "work"
    assert all(i["label"] != "family" for i in compliance.due_items(conn, scope_of("network-bot")))


def test_a_key_without_channels_gets_no_item_from_a_channel_source(conn, ids, custom_scope):
    # A channel source gives an item only to a key that sees the channels group (the leak
    # rule): a key without the channels group gets no item from the channel source. The
    # due list reads the sources the key sees, as record_notice closes only the visible.
    today = periods.today()
    jan = ids["jan"]
    # A channel source of jan, with the status proposed.
    conn.execute(
        "INSERT INTO fact_sources"
        " (target_type, target_id, field, item, kind, obtained_on, status)"
        " VALUES ('entity', %s, 'channels', 'github', 'web', %s, 'proposed')",
        (jan, today),
    )
    # A key that sees the channels group gets the proposed item from the channel source.
    with_channels = custom_scope(ids, ["jan"], fields=("channels",))
    got = [i for i in compliance.due_items(conn, with_channels) if i["name"] == "Jan Vos"]
    assert [i["kind"] for i in got] == ["proposed"]
    # A key without the channels group gets no item from the channel source.
    no_channels = custom_scope(ids, ["jan"], fields=("relations",))
    got = [i for i in compliance.due_items(conn, no_channels) if i["name"] == "Jan Vos"]
    assert got == []


# --- the erasure request (part 7) ---------------------------------------------------------


def test_suggest_erasure_needs_the_person_link(conn, ids, scope_of):
    assert code_of(
        service.suggest, conn, scope_of("network-bot"), "erasure_request", "Delete my record", []
    ) == ("invalid_input")


def test_refuse_open_erasure_hides_the_request_id_and_skips_a_hidden_person(
    conn, ids, scope_of, custom_scope
):
    network_bot = scope_of("network-bot")
    out = service.suggest(conn, network_bot, "erasure_request", "Delete my record", [ids["jan"]])
    rid = out["suggestion"]["id"]
    # The tool path refuses the write about a person the key sees. The error holds no ID:
    # a bot shows the message, and an ID is not something to show.
    error = message_of(service.refuse_open_erasure, conn, network_bot, [ids["jan"]])
    assert rid not in error
    assert "erasure request" in error
    # A person without a request gets no refusal.
    service.refuse_open_erasure(conn, network_bot, [ids["dana"]])
    # The hidden case: a key that cannot see jan gets no refusal, so the tool gives its
    # normal not_found for the hidden person, not the erasure refusal.
    hidden = custom_scope(ids, ["dana"])
    service.refuse_open_erasure(conn, hidden, [ids["jan"]])
    # The request shows in the due list, on the day it was made.
    got = due_of(compliance.due_items(conn, scope_of("network-bot")), "erasure_request")
    assert [(i["name"], i["date"]) for i in got] == [("Jan Vos", periods.today().isoformat())]
    # The close action closes the request, with the reason in the audit row.
    service.close_erasure(conn, scope_of("ui"), ids["jan"], "The person left the install.")
    assert not due_of(compliance.due_items(conn, scope_of("network-bot")), "erasure_request")
    row = conn.execute(
        "SELECT new_values FROM audit_log WHERE tool = 'close_erasure' ORDER BY at DESC LIMIT 1"
    ).fetchone()
    assert row["new_values"]["reason"] == "The person left the install."


def test_forget_and_delete_close_the_open_request(conn, ids, scope_of):
    # A forget of the person resolves the request with the forget itself.
    out = service.suggest(
        conn, scope_of("family-bot"), "erasure_request", "Delete me", [ids["dana"]]
    )
    rid = out["suggestion"]["id"]
    service.forget_person(conn, scope_of("family-bot"), ids["dana"], "Placeholder Dana")
    status = conn.execute("SELECT status FROM proposals WHERE id = %s", (rid,)).fetchone()["status"]
    assert status == "closed"
    # A delete of the person does the same.
    out = service.suggest(
        conn, scope_of("family-bot"), "erasure_request", "Delete me", [ids["dov"]]
    )
    rid = out["suggestion"]["id"]
    service.delete_person(conn, scope_of("family-bot"), ids["dov"])
    status = conn.execute("SELECT status FROM proposals WHERE id = %s", (rid,)).fetchone()["status"]
    assert status == "closed"


# --- the review page and the tool (parts 5 and 6) ----------------------------------------
# The web app commits its writes, so this section has a database of its own, as test_web.py
# does. The page and the tool call the same function, and the test checks that they give
# the same items.


@pytest.fixture(scope="module", autouse=True)
def _admin_writes_on():
    # The writes of the review page are behind the write gate of the admin pages, and the
    # gate reads the setting at the start of the app. The test turns it on for the module.
    import os

    old = os.environ.get("KENWEAVE_UI_ADMIN_WRITES")
    os.environ["KENWEAVE_UI_ADMIN_WRITES"] = "1"
    yield
    if old is None:
        os.environ.pop("KENWEAVE_UI_ADMIN_WRITES", None)
    else:
        os.environ["KENWEAVE_UI_ADMIN_WRITES"] = old


@pytest.fixture(scope="module")
def web_world():
    url = _fresh_database("people_review_test")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        ids = seed.load(conn)
    return World(url, ids)


@pytest.fixture(scope="module")
def web_pool(web_world):
    pool = make_pool(web_world.conninfo)
    yield pool
    pool.close()


@pytest.fixture(scope="module")
def web_client(web_pool):
    return make_client(web_pool)


@pytest.fixture(scope="module")
def web_server(web_pool):
    return build_server(web_pool)


def _call_tool(web_world, web_server, name: str, args: dict, key: str = "family-bot"):
    """One call of the MCP server against the web database, with the dev key of the
    bot. The pool of the server sees the committed rows of the database."""
    with psycopg.connect(web_world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS[key])
    tok = current_scope.set(scope)
    try:
        return asyncio.run(web_server.call_tool(name, args))
    finally:
        current_scope.reset(tok)


def _due_setup(web_world) -> None:
    """A policy on the work label, and an old web source of jan: jan has a review_web
    item and a proposed item, as network-bot sees them. Dana gets an item too, but network-bot sees
    her not."""
    today = periods.today()
    with psycopg.connect(web_world.conninfo, row_factory=dict_row) as conn:
        service.set_label_policy(conn, None, web_world.ids["label:work"], review_web_days=90)
        service.set_label_policy(conn, None, web_world.ids["label:daycare"], review_web_days=90)
        web_source_day(conn, web_world.ids["jan"], today - timedelta(days=200))


def test_the_review_page_lists_the_items_and_a_member_gets_403(web_world, web_pool, web_client):
    _due_setup(web_world)
    r = web_client.get("/review")
    assert r.status_code == 200
    # The key of the page is the ui key, which sees both jan and dana.
    assert "Jan Vos" in r.text and "Dana Haddad" in r.text
    assert "review_web" in r.text and "proposed" in r.text
    # The page is behind the admin gate: a key with the role member gets 403.
    member = make_client(web_pool, DEV_KEYS["family-bot"])
    assert member.get("/review").status_code == 403


def test_the_review_page_heading_holds_the_count_of_the_group(web_world, web_pool, web_client):
    _due_setup(web_world)
    r = web_client.get("/review")
    assert r.status_code == 200
    # The heading of each group prints the number of its items. The count comes from the
    # same list the page shows, so it must match the heading one for one.
    with psycopg.connect(web_world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        assert scope is not None
        counts: dict[str, int] = {}
        for item in compliance.due_items(conn, scope):
            counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    assert counts
    for kind, n in counts.items():
        assert f"{kind} ({n})" in r.text
    # The bug printed a heading with an empty count, as in 'proposed ()'.
    assert re.search(r"<h2>[^<]*\(\)</h2>", r.text) is None


def test_the_notice_form_of_the_review_has_a_label_for_the_text(web_world, web_client):
    _due_setup(web_world)
    jan = web_world.ids["jan"]
    r = web_client.get(f"/review/{jan}")
    assert r.status_code == 200
    # The text box of the notice form has a label, linked to the box with for and id.
    assert 'for="notice_text"' in r.text
    assert 'id="notice_text"' in r.text
    assert "Text of the notice (optional)" in r.text


def test_the_page_and_the_tool_give_the_same_items(web_world, web_pool, web_client, web_server):
    _due_setup(web_world)
    # The page is behind the admin gate, so the key of the test is the ui key. The page
    # and the tool run as the same key, and they must give the same items.
    with psycopg.connect(web_world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        items = compliance.due_items(conn, scope)
    r = web_client.get("/review")
    page_people = set(re.findall(r'<a href="/review/[0-9a-f-]+" dir="auto">([^<]+)</a>', r.text))
    assert page_people == {i["name"] for i in items}
    for item in items:
        assert item["name"] in r.text
        assert item["kind"] in r.text
    result = _call_tool(web_world, web_server, "review_due", {}, key="ui")
    tool_people = {i["name"] for i in result.structured_content["items"]}
    assert page_people == tool_people


def test_the_actions_write_their_audit_rows(web_world, web_client):
    today = periods.today()
    jan = web_world.ids["jan"]
    # Keep: sets reviewed_on to today, and writes the audit row.
    r = post(web_client, f"/review/{jan}/keep", {})
    assert r.status_code == 303
    with psycopg.connect(web_world.conninfo, row_factory=dict_row) as conn:
        reviewed = conn.execute(
            "SELECT reviewed_on FROM entities WHERE id = %s", (jan,)
        ).fetchone()["reviewed_on"]
        assert reviewed == today
        row = conn.execute(
            "SELECT new_values FROM audit_log WHERE tool = 'review_keep' ORDER BY at DESC LIMIT 1"
        ).fetchone()
        assert row["new_values"]["reviewed_on"] == today.isoformat()
        # Confirm: sets the proposed source to confirmed, with the key and the time.
        sid = conn.execute(
            "SELECT id FROM fact_sources WHERE target_id = %s AND status = 'proposed'"
            " AND target_type = 'entity' LIMIT 1",
            (jan,),
        ).fetchone()["id"]
    r = post(web_client, f"/review/{jan}/confirm", {"source_id": sid})
    assert r.status_code == 303
    with psycopg.connect(web_world.conninfo, row_factory=dict_row) as conn:
        status = conn.execute("SELECT status FROM fact_sources WHERE id = %s", (sid,)).fetchone()[
            "status"
        ]
        assert status == "confirmed"
        assert conn.execute(
            "SELECT 1 FROM audit_log WHERE tool = 'review_confirm' LIMIT 1"
        ).fetchone()
        # Record notice: the form that step 3 left out.
    r = post(
        web_client, f"/review/{jan}/notice", {"given_on": today.isoformat(), "channel": "mail"}
    )
    assert r.status_code == 303
    with psycopg.connect(web_world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT new_values FROM audit_log WHERE tool = 'record_notice' ORDER BY at DESC LIMIT 1"
        ).fetchone()
        assert row["new_values"]["channel"] == "mail"


def test_the_value_delete_has_a_confirmation_page_and_an_audit_row(web_world, web_client):
    # A person with one value and its source. The value goes with its source row, and the
    # audit row holds the old value.
    name = f"Value person {uuid.uuid4().hex[:6]}"
    with psycopg.connect(web_world.conninfo, row_factory=dict_row) as conn:
        pid = conn.execute(
            "INSERT INTO entities (type, display_name, properties)"
            " VALUES ('person', %s, %s) RETURNING id",
            (name, Jsonb({"interests": ["chess"]})),
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
            (pid, web_world.ids["label:family"]),
        )
        sid = conn.execute(
            "INSERT INTO fact_sources"
            " (target_type, target_id, field, item, kind, obtained_on, status)"
            " VALUES ('entity', %s, 'interests', 'chess', 'from_person', %s, 'confirmed')"
            " RETURNING id",
            (pid, periods.today()),
        ).fetchone()["id"]
    # The confirmation page names what goes, and says that the store cannot undo it.
    r = web_client.get(f"/review/{pid}/value-delete/{sid}")
    assert r.status_code == 200
    assert "interests" in r.text and "not undone" in r.text
    r = post(web_client, f"/review/{pid}/value-delete", {"source_id": sid})
    assert r.status_code == 303
    with psycopg.connect(web_world.conninfo, row_factory=dict_row) as conn:
        props = conn.execute("SELECT properties FROM entities WHERE id = %s", (pid,)).fetchone()[
            "properties"
        ]
        assert "interests" not in props
        assert not conn.execute("SELECT 1 FROM fact_sources WHERE id = %s", (sid,)).fetchone()
        row = conn.execute(
            "SELECT old_values FROM audit_log WHERE tool = 'delete_value' ORDER BY at DESC LIMIT 1"
        ).fetchone()
        # The audit row holds the old value of the field, and the item.
        assert row["old_values"]["field"] == "interests"
        assert row["old_values"]["item"] == "chess"
        assert row["old_values"]["value"] == ["chess"]


def test_the_value_delete_of_a_channel_removes_the_channel_and_its_source(web_world, web_client):
    # A channel with a source: the delete removes the channel and its source row, with the
    # audit row of the old value, as the property value.
    name = f"Channel person {uuid.uuid4().hex[:6]}"
    with psycopg.connect(web_world.conninfo, row_factory=dict_row) as conn:
        pid = conn.execute(
            "INSERT INTO entities (type, display_name, properties)"
            " VALUES ('person', %s, %s) RETURNING id",
            (name, Jsonb({})),
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
            (pid, web_world.ids["label:family"]),
        )
        conn.execute(
            "INSERT INTO channels (entity_id, kind, value, preferred) VALUES (%s, 'mail', %s, %s)",
            (pid, "a@b.example", True),
        )
        sid = conn.execute(
            "INSERT INTO fact_sources"
            " (target_type, target_id, field, item, kind, obtained_on, status)"
            " VALUES ('entity', %s, 'channels', %s, 'from_person', %s, 'confirmed') RETURNING id",
            (pid, "a@b.example", periods.today()),
        ).fetchone()["id"]
    # The confirmation page names the kind of the channel.
    r = web_client.get(f"/review/{pid}/value-delete/{sid}")
    assert r.status_code == 200
    assert "mail: a@b.example" in r.text
    r = post(web_client, f"/review/{pid}/value-delete", {"source_id": sid})
    assert r.status_code == 303
    with psycopg.connect(web_world.conninfo, row_factory=dict_row) as conn:
        assert not conn.execute(
            "SELECT 1 FROM channels WHERE entity_id = %s AND value = %s",
            (pid, "a@b.example"),
        ).fetchone()
        assert not conn.execute("SELECT 1 FROM fact_sources WHERE id = %s", (sid,)).fetchone()
        row = conn.execute(
            "SELECT old_values FROM audit_log WHERE tool = 'delete_value' ORDER BY at DESC LIMIT 1"
        ).fetchone()
        # The audit row holds the old channels, one per kind: a list, also for one channel.
        assert row["old_values"]["field"] == "channels"
        assert row["old_values"]["item"] == "a@b.example"
        assert row["old_values"]["value"] == [
            {"kind": "mail", "value": "a@b.example", "preferred": True}
        ]


def test_the_value_delete_of_a_number_shares_the_source_of_the_kinds(web_world, web_client):
    # A person holds the same number as phone and as whatsapp. One number keeps one
    # source, shared by the kinds. The value delete removes both channels and the source,
    # the audit row holds both kinds, and the confirmation page names both kinds.
    name = f"Two kinds {uuid.uuid4().hex[:6]}"
    number = "+31 6 0000 0101"
    with psycopg.connect(web_world.conninfo, row_factory=dict_row) as conn:
        pid = conn.execute(
            "INSERT INTO entities (type, display_name, properties)"
            " VALUES ('person', %s, %s) RETURNING id",
            (name, Jsonb({})),
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
            (pid, web_world.ids["label:family"]),
        )
        for kind in ("phone", "whatsapp"):
            conn.execute(
                "INSERT INTO channels (entity_id, kind, value, preferred) VALUES (%s, %s, %s, %s)",
                (pid, kind, number, False),
            )
        # One source row for the number, shared by the two kinds.
        sid = conn.execute(
            "INSERT INTO fact_sources"
            " (target_type, target_id, field, item, kind, obtained_on, status)"
            " VALUES ('entity', %s, 'channels', %s, 'from_person', %s, 'confirmed') RETURNING id",
            (pid, number, periods.today()),
        ).fetchone()["id"]
    # The confirmation page lists each channel that goes, with its kind.
    r = web_client.get(f"/review/{pid}/value-delete/{sid}")
    assert r.status_code == 200
    assert "phone" in r.text and "whatsapp" in r.text
    assert "phone and whatsapp: " + number in r.text
    r = post(web_client, f"/review/{pid}/value-delete", {"source_id": sid})
    assert r.status_code == 303
    with psycopg.connect(web_world.conninfo, row_factory=dict_row) as conn:
        # Both channels and the shared source go.
        assert not conn.execute("SELECT 1 FROM channels WHERE entity_id = %s", (pid,)).fetchone()
        assert not conn.execute("SELECT 1 FROM fact_sources WHERE id = %s", (sid,)).fetchone()
        row = conn.execute(
            "SELECT old_values FROM audit_log WHERE tool = 'delete_value' ORDER BY at DESC LIMIT 1"
        ).fetchone()
        # The audit row holds the old channels, one per kind.
        assert row["old_values"]["field"] == "channels"
        assert row["old_values"]["item"] == number
        assert [c["kind"] for c in row["old_values"]["value"]] == ["phone", "whatsapp"]


def _new_person(web_world, label: str, name: str) -> str:
    with psycopg.connect(web_world.conninfo, row_factory=dict_row) as conn:
        pid = conn.execute(
            "INSERT INTO entities (type, display_name, properties)"
            " VALUES ('person', %s, %s) RETURNING id",
            (name, Jsonb({})),
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
            (pid, web_world.ids[f"label:{label}"]),
        )
    return str(pid)


def test_a_tool_write_is_refused_while_the_request_is_open_and_a_web_write_works(
    web_world, web_pool, web_client, web_server
):
    pid = _new_person(web_world, "family", f"Erasure person {uuid.uuid4().hex[:6]}")
    # The bot sends the erasure request with suggest, and links the person.
    result = _call_tool(
        web_world,
        web_server,
        "suggest",
        {"type": "erasure_request", "text": "Delete my record", "linked_ids": [pid]},
    )
    assert result.structured_content["created"] is True
    rid = result.structured_content["suggestion"]["id"]
    # The tool path refuses each write about the person. The error holds no ID: a bot
    # shows the message, and an ID is not something to show.
    result = _call_tool(
        web_world, web_server, "set_person", {"person_id": pid, "description": "Still here"}
    )
    assert result.is_error
    assert "erasure request" in result.structured_content["error"]["message"]
    assert rid not in result.structured_content["error"]["message"]
    # The suggest itself is blocked while the request is open: the bot must not stack a
    # new suggestion on top of the open one.
    result = _call_tool(
        web_world,
        web_server,
        "suggest",
        {"type": "data_correction", "text": "The note is wrong", "linked_ids": [pid]},
    )
    assert result.is_error
    assert "erasure request" in result.structured_content["error"]["message"]
    # The web app can still write, so the user can act. The form posts the label ID.
    r = post(
        web_client,
        f"/people/{pid}/edit",
        {"name": "Erasure person", "labels": web_world.ids["label:family"]},
    )
    assert r.status_code == 303
    # The review page closes the request with the short reason, in the audit row.
    r = post(web_client, f"/review/{pid}/close", {"reason": "The person left the install."})
    assert r.status_code == 303
    with psycopg.connect(web_world.conninfo, row_factory=dict_row) as conn:
        status = conn.execute("SELECT status FROM proposals WHERE id = %s", (rid,)).fetchone()[
            "status"
        ]
        assert status == "closed"
        row = conn.execute(
            "SELECT new_values FROM audit_log WHERE tool = 'close_erasure' ORDER BY at DESC LIMIT 1"
        ).fetchone()
        assert row["new_values"]["reason"] == "The person left the install."
    # After the close, the tool writes about the person again.
    result = _call_tool(
        web_world, web_server, "set_person", {"person_id": pid, "description": "Back again"}
    )
    assert not result.is_error


def test_the_forget_of_the_review_closes_the_request(web_world, web_pool, web_client, web_server):
    pid = _new_person(web_world, "family", f"Forget person {uuid.uuid4().hex[:6]}")
    result = _call_tool(
        web_world,
        web_server,
        "suggest",
        {"type": "erasure_request", "text": "Delete my record", "linked_ids": [pid]},
    )
    rid = result.structured_content["suggestion"]["id"]
    # The confirmation page of the forget, as the delete, comes first.
    r = web_client.get(f"/people/{pid}/forget")
    assert r.status_code == 200
    r = post(web_client, f"/people/{pid}/forget", {"placeholder": "Forgotten person"})
    assert r.status_code == 303
    with psycopg.connect(web_world.conninfo, row_factory=dict_row) as conn:
        status = conn.execute("SELECT status FROM proposals WHERE id = %s", (rid,)).fetchone()[
            "status"
        ]
        assert status == "closed"


def test_review_due_gives_the_items_without_ids(web_world, web_pool, web_server):
    _due_setup(web_world)
    # The keep action of the earlier test sets reviewed_on of jan. Clear it, so the item
    # is due again.
    with psycopg.connect(web_world.conninfo, row_factory=dict_row) as conn:
        conn.execute(
            "UPDATE entities SET reviewed_on = NULL WHERE id = %s", (web_world.ids["jan"],)
        )
    result = _call_tool(web_world, web_server, "review_due", {}, key="network-bot")
    data = result.structured_content
    assert data["count"] == len(data["items"])
    got = due_of(data["items"], "review_web")
    assert [(i["name"], i["label"]) for i in got] == [("Jan Vos", "work")]
    # No ID in the text the bot shows: the item holds the name, the kind, the date and
    # the label only.
    for item in data["items"]:
        assert set(item) == {"name", "kind", "date", "label"} or set(item) == {
            "name",
            "kind",
            "date",
        }
    # The kind filter keeps the one kind.
    result = _call_tool(
        web_world, web_server, "review_due", {"kind": "erasure_request"}, key="network-bot"
    )
    assert result.structured_content["items"] == []
