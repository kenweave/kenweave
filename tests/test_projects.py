"""The project entity and the tools set_project, find_project and get_project.

docs/plans/network-plan.md, item 3. A project is not a place: no address and no
category. The name is `display_name`, the goal is `properties.description`, the
status is `properties.status` and the links are `properties.links`. People link to
a project with `member_of` and a role.
"""

import dataclasses
import datetime as dt
import uuid

import pytest

from kenweave import service
from kenweave.errors import StoreError
from kenweave.scope import Scope

from .conftest import make_key

HARBOR = "Harbor Bridge"


def set_code(*args, **kw):
    with pytest.raises(StoreError) as error:
        service.set_project(*args, **kw)
    return error.value.code


def find_code(*args, **kw):
    with pytest.raises(StoreError) as error:
        service.find_project(*args, **kw)
    return error.value.code


def get_code(*args, **kw):
    with pytest.raises(StoreError) as error:
        service.get_project(*args, **kw)
    return error.value.code


def find_code_person(*args, **kw):
    with pytest.raises(StoreError) as error:
        service.find_person(*args, **kw)
    return error.value.code


def misses(conn):
    return conn.execute("SELECT * FROM search_misses ORDER BY id").fetchall()


def tag_work(conn, ids, short: str) -> None:
    """Give a person the label work, so the network-bot key can see the person."""
    conn.execute(
        "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
        (ids[short], ids["label:work"]),
    )


def audit_rows(conn, key_id, tool):
    return conn.execute(
        "SELECT * FROM audit_log WHERE key_id = %s AND tool = %s ORDER BY id",
        (key_id, tool),
    ).fetchall()


# --- find_project -----------------------------------------------------------------------


def test_find_project(conn, scope_of, ids, custom_scope):
    network_bot = scope_of("network-bot")
    # No input lists all the projects the key sees: the seed project, the only one so
    # far.
    out = service.find_project(conn, network_bot)
    assert [m["project"]["name"] for m in out] == [HARBOR]
    assert out[0]["project"]["status"] == "active"
    assert out[0]["project"]["links"] == [
        {"site": "website", "url": "https://harbor-bridge.example.org"}
    ]
    assert "score" not in out[0]
    # A name search ranks by score, and a part of the name finds the project.
    service.set_project(conn, network_bot, name="Harbor Works")
    out = service.find_project(conn, network_bot, query="harbor")
    assert [m["project"]["name"] for m in out] == [HARBOR, "Harbor Works"]
    assert out[0]["score"] >= out[1]["score"]  # a tie keeps the name order
    assert [
        m["project"]["name"] for m in service.find_project(conn, network_bot, query="ridge")
    ] == [HARBOR]
    # A part that matches no name gives nothing.
    assert service.find_project(conn, network_bot, query="lighthouse") == []
    # A status filter keeps only the status. Harbor Works has the default status, so
    # the active list holds the two projects.
    service.set_project(conn, network_bot, name="Old Project", status="ended")
    assert [
        m["project"]["name"] for m in service.find_project(conn, network_bot, status="ended")
    ] == ["Old Project"]
    assert [
        m["project"]["name"] for m in service.find_project(conn, network_bot, status="active")
    ] == [
        HARBOR,
        "Harbor Works",
    ]
    assert find_code(conn, network_bot, status="open") == "invalid_input"
    # A miss writes a row with the tool. The query matches no name of this store, so
    # the list is empty and the miss is written.
    before = len(misses(conn))
    assert service.find_project(conn, network_bot, query="Quantum Zebra", log_miss=True) == []
    rows = misses(conn)
    assert len(rows) == before + 1
    assert rows[-1]["tool"] == "find_project"
    assert rows[-1]["query"] == "Quantum Zebra"
    # A key without the properties group sees the project without the links.
    scope = custom_scope(ids, ["project_harbor"], fields=("relations", "gender"))
    out = service.find_project(conn, scope)
    assert len(out) == 1
    assert "links" not in out[0]["project"]


def test_find_person_at_a_project(conn, scope_of, ids):
    network_bot = scope_of("network-bot")
    # Without the work label, the network_bot key sees only jan of the three members.
    out = service.find_person(conn, network_bot, at={"entity_id": ids["project_harbor"]})
    assert {m["person"]["id"] for m in out} == {ids["jan"]}
    # With the labels, the list holds all the members, and the role filter works.
    tag_work(conn, ids, "dana")
    tag_work(conn, ids, "sophie")
    out = service.find_person(conn, network_bot, at={"entity_id": ids["project_harbor"]})
    assert {m["person"]["id"] for m in out} == {ids["jan"], ids["dana"], ids["sophie"]}
    # The role filter works on a project, as on a place.
    out = service.find_person(
        conn, network_bot, at={"entity_id": ids["project_harbor"], "role": "founder"}
    )
    assert {m["person"]["id"] for m in out} == {ids["jan"]}
    # Leak rule: the project is hidden, so the at is not_found.
    family_bot = scope_of("family-bot")
    assert (
        find_code_person(conn, family_bot, at={"entity_id": ids["project_harbor"]}) == "not_found"
    )
    # The error text names the project.
    with pytest.raises(StoreError) as error:
        service.find_person(conn, family_bot, at={"entity_id": ids["jan"]})
    assert "a place, an event or a project" in error.value.message
    assert "find_project" in error.value.message


# --- the leak rule (docs/plans/network-plan.md, the scope of a project) ------------------


def test_the_leak_key_sees_no_project(conn, scope_of, ids, custom_scope):
    leak = scope_of("leak")
    # No input: an empty list, as long as the key holds no project.
    assert service.find_project(conn, leak) == []
    # The name of the seeded project: an empty list, and a miss log row.
    before = len(misses(conn))
    assert service.find_project(conn, leak, query=HARBOR, log_miss=True) == []
    rows = misses(conn)
    assert len(rows) == before + 1
    assert rows[-1]["tool"] == "find_project"
    # get_project and set_project with the ID: not_found, the same as an unknown ID.
    unknown = "00000000-0000-0000-0000-000000000000"
    assert get_code(conn, leak, ids["project_harbor"]) == get_code(conn, leak, unknown)
    assert set_code(conn, leak, project_id=ids["project_harbor"]) == set_code(
        conn, leak, project_id=unknown
    )
    # A key that sees jan but not the project: the project link is absent from
    # relations, because both ends of an edge must be visible.
    scope = custom_scope(ids, ["jan"], fields=("relations",))
    data = service.get_person(conn, scope, ids["jan"], ["relations"])
    assert all(r["other"]["id"] != ids["project_harbor"] for r in data["relations"])
    # The same key with the project sees the link.
    scope = custom_scope(ids, ["jan", "project_harbor"], fields=("relations",))
    data = service.get_person(conn, scope, ids["jan"], ["relations"])
    assert any(r["other"]["id"] == ids["project_harbor"] for r in data["relations"])
    # The seed leak key sees noa, and noa holds no project link.
    data = service.get_person(conn, leak, ids["noa"], ["relations"])
    assert all(r["other"]["id"] != ids["project_harbor"] for r in data["relations"])
    # the network bot sees the project through work, and sees jan through work. the network bot sees
    # no family fact of jan: the household links and the family people stay outside the answer.
    network_bot = scope_of("network-bot")
    assert HARBOR in [m["project"]["name"] for m in service.find_project(conn, network_bot)]
    data = service.get_person(conn, network_bot, ids["jan"], ["relations"])
    assert all(r["other"]["type"] != "person" for r in data["relations"])
    # A note linked to the project is hidden until the key sees the project. the network bot
    # gets a label besides work, so the note can have its own label.
    x = conn.execute(
        "INSERT INTO entities (type, display_name) VALUES ('label', 'plan-note') RETURNING id"
    ).fetchone()["id"]
    # The label is a private label of the user of the network bot, as the store makes
    # it, so the guard on key_labels (migration 0032) accepts the link below and in
    # the make_key call further down.
    conn.execute(
        "INSERT INTO label_access (label_id, kind, owner_id) VALUES (%s, 'private', %s)",
        (x, network_bot.user_id),
    )
    conn.execute(
        "INSERT INTO key_labels (key_id, label_id) VALUES (%s, %s)", (network_bot.key_id, x)
    )
    network_bot = dataclasses.replace(network_bot, label_ids=network_bot.label_ids + (str(x),))
    note_id = service.add_note(
        conn,
        network_bot,
        "The harbor plan.",
        linked_ids=[ids["project_harbor"]],
        audience="plan-note",
    )["note"]["id"]
    # A read key that holds only the label of the note: the project is not visible,
    # so the note is hidden by the note rule.
    key = make_key(
        conn,
        "note key",
        key_hash=uuid.uuid4().hex,
        fields=["relations", "notes"],
        labels=[x],
    )
    scope = Scope(
        key_id=str(key),
        name="note key",
        can_write=False,
        default_label_id=None,
        label_ids=(str(x),),
        fields=frozenset({"relations", "notes"}),
    )
    assert service.notes_about(conn, scope, ids["project_harbor"]) == []
    # The key gets the label work: the project is visible, and the note is visible.
    conn.execute(
        "INSERT INTO key_labels (key_id, label_id) VALUES (%s, %s)", (key, ids["label:work"])
    )
    scope = dataclasses.replace(scope, label_ids=(str(x), ids["label:work"]))
    out = service.notes_about(conn, scope, ids["project_harbor"])
    assert any(n["id"] == note_id for n in out)


# --- set_project --------------------------------------------------------------------------


def test_set_project(conn, scope_of, ids, custom_scope):
    network_bot = scope_of("network-bot")
    # The create: the spaces of the description collapse, and the new project gets
    # the default label of the key, the label work.
    out = service.set_project(
        conn,
        network_bot,
        name="Lighthouse Plan",
        description="A plan  for the lighthouse.",
        status="active",
        links=[{"site": "website", "url": "https://lighthouse.example.org"}],
    )
    assert out["created"] is True
    p = out["project"]
    assert p["name"] == "Lighthouse Plan"
    assert p["description"] == "A plan for the lighthouse."  # the spaces collapse
    assert p["status"] == "active"
    assert p["links"] == [{"site": "website", "url": "https://lighthouse.example.org"}]
    labels = {
        str(r["label_id"])
        for r in conn.execute("SELECT label_id FROM entity_labels WHERE entity_id = %s", (p["id"],))
    }
    assert ids["label:work"] in labels
    # A new project needs a name, and a bad status fails with the list.
    assert set_code(conn, network_bot, description="A goal.") == "invalid_input"
    assert set_code(conn, network_bot, name="") == "invalid_input"
    with pytest.raises(StoreError) as error:
        service.set_project(conn, network_bot, name="Bad Status", status="open")
    assert error.value.code == "invalid_input"
    for word in ("active", "paused", "ended"):
        assert word in error.value.message
    # A repeated name gives the ID of the first.
    with pytest.raises(StoreError) as error:
        service.set_project(conn, network_bot, name="harbor bridge")
    assert error.value.code == "invalid_input"
    assert ids["project_harbor"] in error.value.message
    # The leak key cannot see the seeded project, so the name is free for it, and the
    # name check of network_bot ignores the hidden project.
    leak = scope_of("leak")
    out = service.set_project(conn, leak, name="Harbor Bridge")
    assert out["created"] is True
    assert out["project"]["id"] != ids["project_harbor"]
    # The seeded project is untouched, and the answer is the same as without it:
    # the refusal of network_bot names only the visible project.
    with pytest.raises(StoreError) as error:
        service.set_project(conn, network_bot, name="Harbor Bridge")
    assert ids["project_harbor"] in error.value.message
    assert out["project"]["id"] not in error.value.message
    # The update changes the name, the description and the status.
    pid = service.set_project(conn, network_bot, name="Bridge Two")["project"]["id"]
    out = service.set_project(
        conn,
        network_bot,
        project_id=pid,
        name="Bridge Three",
        description="A new goal.",
        status="paused",
    )
    assert out["created"] is False
    assert out["project"]["name"] == "Bridge Three"
    assert out["project"]["description"] == "A new goal."
    assert out["project"]["status"] == "paused"
    # An empty description clears it.
    out = service.set_project(conn, network_bot, project_id=pid, description="")
    assert out["project"]["description"] is None
    # A status that is left out stays.
    out = service.set_project(conn, network_bot, project_id=pid, name="Still")
    assert out["project"]["status"] == "paused"
    # The links replace, and an empty list clears.
    pid = service.set_project(conn, network_bot, name="Link Project", status="ended")["project"][
        "id"
    ]
    links = [
        {"site": "website", "url": "https://one.example.org"},
        {"site": "github", "url": "https://two.example.org"},
    ]
    out = service.set_project(conn, network_bot, project_id=pid, links=links)
    assert out["project"]["links"] == links
    out = service.set_project(conn, network_bot, project_id=pid, links=links[:1])
    assert out["project"]["links"] == links[:1]
    out = service.set_project(conn, network_bot, project_id=pid, links=[])
    assert out["project"]["links"] is None
    # A link that does not start with http:// or https:// fails.
    assert (
        set_code(conn, network_bot, project_id=pid, links=[{"site": "x", "url": "ftp://no"}])
        == "invalid_input"
    )
    # Field rule: a key without the properties group gets forbidden.
    scope = custom_scope(ids, ["jan"], fields=("relations", "gender"), write=True)
    assert set_code(conn, scope, name="No Group", links=[]) == "forbidden_field"
    # The members with roles and dates. Dana gets the label work, so the network_bot key
    # sees her.
    tag_work(conn, ids, "dana")
    out = service.set_project(
        conn,
        network_bot,
        name="Crew Project",
        add_members=[
            {"person_id": ids["jan"], "role": "founder"},
            {"person_id": ids["dana"], "role": "developer", "start_date": "2026-01-01"},
        ],
    )
    added = {m["id"] for m in out["added"]}
    assert added == {ids["jan"], ids["dana"]}
    roles = {m["person"]["id"]: m["role"] for m in out["members"]}
    assert roles == {ids["jan"]: "founder", ids["dana"]: "developer"}
    starts = {m["person"]["id"]: m["start_date"] for m in out["members"]}
    assert starts[ids["dana"]] == "2026-01-01"
    out = service.set_project(
        conn,
        network_bot,
        project_id=out["project"]["id"],
        end_members=[{"person_id": ids["dana"], "end_date": "2026-02-01"}],
    )
    assert {m["id"] for m in out["ended"]} == {ids["dana"]}
    left = {m["person"]["id"]: m for m in out["members"] if m["person"]["id"] == ids["dana"]}
    assert left[ids["dana"]]["end_date"] == "2026-02-01"
    # dana has no open link any more. Ending her again fails.
    assert (
        set_code(
            conn,
            network_bot,
            project_id=out["project"]["id"],
            end_members=[{"person_id": ids["dana"]}],
        )
        == "invalid_input"
    )
    # jan is still a member. Ending him works, and the date defaults to today.
    out = service.set_project(
        conn,
        network_bot,
        project_id=out["project"]["id"],
        end_members=[{"person_id": ids["jan"]}],
    )
    assert {m["id"] for m in out["ended"]} == {ids["jan"]}
    ended_jan = [m for m in out["members"] if m["person"]["id"] == ids["jan"]][0]
    assert ended_jan["end_date"] is not None
    # A member in both lists fails, and a person twice in one list fails.
    pid = service.set_project(conn, network_bot, name="Two Lists")["project"]["id"]
    assert (
        set_code(
            conn,
            network_bot,
            project_id=pid,
            add_members=[{"person_id": ids["jan"]}],
            end_members=[{"person_id": ids["jan"]}],
        )
        == "invalid_input"
    )
    assert (
        set_code(
            conn,
            network_bot,
            project_id=pid,
            add_members=[{"person_id": ids["jan"]}, {"person_id": ids["jan"]}],
        )
        == "invalid_input"
    )
    # Leak rule: a hidden person is not_found, the same as an unknown ID. The leak key
    # cannot see jan.
    pid = service.set_project(conn, leak, name="Leak Project")["project"]["id"]
    assert (
        set_code(conn, leak, project_id=pid, add_members=[{"person_id": ids["jan"]}]) == "not_found"
    )
    assert (
        set_code(conn, leak, project_id=pid, end_members=[{"person_id": ids["jan"]}]) == "not_found"
    )
    # A hidden project is not_found, the same as an unknown ID. The leak key cannot see
    # the seeded project.
    assert set_code(conn, leak, project_id=ids["project_harbor"], name="X") == "not_found"
    assert get_code(conn, leak, ids["project_harbor"]) == "not_found"
    # A key that sees the project but not a member: the member is absent, no error.
    partial = custom_scope(ids, ["project_harbor", "dana"], fields=("relations", "properties"))
    out = service.get_project(conn, partial, ids["project_harbor"], include_ended=True)
    assert {m["person"]["id"] for m in out["members"]} == {ids["dana"]}
    # A repeat call without a change writes no audit row.
    pid = service.set_project(conn, network_bot, name="Repeat Project")["project"]["id"]
    before = len(audit_rows(conn, network_bot.key_id, "set_project"))
    service.set_project(conn, network_bot, project_id=pid, name="Repeat Project", description="")
    assert len(audit_rows(conn, network_bot.key_id, "set_project")) == before
    # A member with an end date makes a past link, and the answer names the link as
    # ended.
    out = service.set_project(
        conn,
        network_bot,
        name="Past Crew",
        add_members=[
            {
                "person_id": ids["dana"],
                "role": "developer",
                "start_date": "2020-01-01",
                "end_date": "2023-06-30",
            }
        ],
    )
    member = {m["person"]["id"]: m for m in out["members"]}[ids["dana"]]
    assert member["role"] == "developer" and member["start_date"] == "2020-01-01"
    assert member["end_date"] == "2023-06-30" and member["current"] is False
    assert [p["id"] for p in out["added"]] == [ids["dana"]]
    # get_project without include_ended shows the current members only.
    data = service.get_project(conn, network_bot, out["project"]["id"])
    assert data["members"] == []
    data = service.get_project(conn, network_bot, out["project"]["id"], include_ended=True)
    assert len(data["members"]) == 1 and data["members"][0]["current"] is False
    # A past link that ends before the open link starts is a new link, and the open
    # link stays as it was.
    out = service.set_project(
        conn,
        network_bot,
        name="Two Links Project",
        add_members=[{"person_id": ids["jan"], "role": "founder", "start_date": "2024-01-01"}],
    )
    link = out["members"][0]["link_id"]
    out2 = service.set_project(
        conn,
        network_bot,
        project_id=out["project"]["id"],
        add_members=[
            {
                "person_id": ids["jan"],
                "role": "advisor",
                "start_date": "2020-01-01",
                "end_date": "2023-06-30",
            }
        ],
    )
    row = conn.execute("SELECT * FROM relations WHERE id = %s", (link,)).fetchone()
    assert row["end_date"] is None and row["role"] == "founder"
    assert row["start_date"] == dt.date(2024, 1, 1)
    assert [p["id"] for p in out2["added"]] == [ids["jan"]]
    assert {m["end_date"] for m in out2["members"]} == {"2023-06-30", None}
    # A past link that overlaps the open link, or that is bad, fails.
    out = service.set_project(
        conn,
        network_bot,
        name="Overlap Project",
        add_members=[{"person_id": ids["jan"], "role": "founder", "start_date": "2024-01-01"}],
    )
    pid = out["project"]["id"]
    # The end after the open start overlaps the open link.
    assert (
        set_code(
            conn,
            network_bot,
            project_id=pid,
            add_members=[
                {"person_id": ids["jan"], "start_date": "2020-01-01", "end_date": "2024-06-01"}
            ],
        )
        == "invalid_input"
    )
    # The end on the open start overlaps too.
    assert (
        set_code(
            conn,
            network_bot,
            project_id=pid,
            add_members=[
                {"person_id": ids["jan"], "start_date": "2020-01-01", "end_date": "2024-01-01"}
            ],
        )
        == "invalid_input"
    )
    # An end date before the start date fails.
    assert (
        set_code(
            conn,
            network_bot,
            project_id=pid,
            add_members=[
                {"person_id": ids["jan"], "start_date": "2025-05-01", "end_date": "2025-04-01"}
            ],
        )
        == "invalid_input"
    )
    # The open link stays as it was.
    row = conn.execute(
        "SELECT * FROM relations WHERE id = %s", (out["members"][0]["link_id"],)
    ).fetchone()
    assert row["end_date"] is None


# --- get_project ---------------------------------------------------------------------------


def test_get_project(conn, scope_of, ids, custom_scope):
    network_bot = scope_of("network-bot")
    # The current members, with the roles. Dana and Sophie get the label work, so the
    # network_bot key sees all three members.
    tag_work(conn, ids, "dana")
    tag_work(conn, ids, "sophie")
    out = service.get_project(conn, network_bot, ids["project_harbor"])
    names = {m["person"]["id"]: m for m in out["members"]}
    assert set(names) == {ids["jan"], ids["dana"], ids["sophie"]}
    assert all(m["current"] for m in out["members"])
    roles = {m["person"]["id"]: m["role"] for m in out["members"]}
    assert roles[ids["jan"]] == "founder"
    assert roles[ids["dana"]] == "developer"
    assert roles[ids["sophie"]] == "advisor"
    # A link that ended today is still current on the day it ended (periods.py). A
    # past end date takes the member out of the default list.
    out = service.set_project(
        conn, network_bot, name="Crew Two", add_members=[{"person_id": ids["jan"]}]
    )
    pid = out["project"]["id"]
    rel = out["members"][0]["link_id"]
    service.end_relation(conn, network_bot, rel, dt.date(2026, 1, 1))
    out = service.get_project(conn, network_bot, pid)
    assert out["members"] == []
    out = service.get_project(conn, network_bot, pid, include_ended=True)
    assert len(out["members"]) == 1
    assert out["members"][0]["current"] is False
    assert out["members"][0]["end_date"] == "2026-01-01"
    # A key without the properties group sees the project without the links. The name,
    # the description and the status stay visible.
    scope = custom_scope(ids, ["project_harbor"], fields=("relations", "gender"))
    out = service.get_project(conn, scope, ids["project_harbor"])
    assert "links" not in out["project"]
    assert out["project"]["name"] == HARBOR
    assert out["project"]["description"] == "A planning tool for the harbor club"
    assert out["project"]["status"] == "active"
    # Leak rule: a hidden project is not_found. family_bot and ui do not hold the label work.
    for name in ("family-bot", "ui"):
        scope = scope_of(name)
        assert get_code(conn, scope, ids["project_harbor"]) == "not_found"
