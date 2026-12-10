"""End to end: the real HTTP server, the MCP client and the key header."""

import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx2
import psycopg
import pytest
import uvicorn
from mcp import Client, StdioServerParameters
from mcp.client.streamable_http import streamable_http_client
from psycopg.rows import dict_row

from kenweave import seed
from kenweave.db import make_pool
from kenweave.migrate import migrate
from kenweave.seed import DEV_KEYS
from kenweave.server import build_app

from .conftest import ROOT, World, _fresh_database


@pytest.fixture(scope="module")
def world():
    """A database of its own: the HTTP tests commit their writes."""
    url = _fresh_database("people_http_test")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        ids = seed.load(conn)
    return World(url, ids)


@pytest.fixture(scope="module")
def base_url(world):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    pool = make_pool(world.conninfo)
    config = uvicorn.Config(build_app(pool), host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)
    pool.close()


def client_for(base_url: str, key: str | None, **headers) -> Client:
    all_headers = dict(headers)
    if key:
        all_headers["X-Kenweave-Key"] = key
    http = httpx2.AsyncClient(headers=all_headers)
    return Client(streamable_http_client(f"{base_url}/mcp", http_client=http))


async def test_the_tools_and_their_schemas(base_url):
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == {
        "find_person",
        "get_person",
        "related",
        "add_relation",
        "add_note",
        "set_place",
        "find_place",
        "get_place",
        "set_project",
        "find_project",
        "get_project",
        "add_event",
        "find_event",
        "search_notes",
        "merge_person",
        "set_person",
        "how_related",
        "suggest",
        "record_notice",
        "review_due",
        "review_action",
        "vocabulary_list",
    }
    for tool in tools.values():
        assert tool.input_schema["type"] == "object"
        assert tool.output_schema is not None
    assert "grandparent" in tools["related"].input_schema["properties"]["relation"]["enum"]
    assert "sibling_in_law" in tools["related"].input_schema["properties"]["relation"]["enum"]
    step = tools["how_related"].output_schema["$defs"]["PathStep"]
    assert set(step["required"]) == {"from", "relation", "label", "to"}
    assert tools["add_relation"].input_schema["required"] == [
        "subject_id",
        "predicate",
        "object_id",
    ]


async def test_the_new_tools_work_over_http(base_url, world):
    ids = world.ids
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        made = await client.call_tool(
            "set_place",
            {
                "address": {"street": "E2E Street 1", "city": "Zwolle"},
                "add_members": [{"person_id": ids["dana"], "start_date": "2026-02-01"}],
            },
        )
        assert not made.is_error, made.content
        hh = made.structured_content["place"]
        assert (
            made.structured_content["created"]
            and made.structured_content["members"][0]["start_date"] == "2026-02-01"
        )
        ended = await client.call_tool(
            "set_place",
            {"place_id": hh["id"], "end_members": [{"person_id": ids["dana"]}]},
        )
        assert ended.structured_content["ended"][0]["id"] == ids["dana"]

        event = await client.call_tool(
            "add_event",
            {
                "name": "E2E Gala",
                "date": "2027-01-02",
                "place_id": ids["gym"],
                "people_ids": [ids["dana"]],
            },
        )
        assert not event.is_error, event.content
        assert event.structured_content["event"]["place"]["id"] == ids["gym"]
        found = await client.call_tool("find_event", {"query": "e2e gala"})
        assert found.structured_content["items"][0]["event"]["people"][0]["id"] == ids["dana"]
        notes = await client.call_tool("search_notes", {"query": "new trainers at the gym"})
        assert notes.structured_content["items"][0]["id"] == ids["note_gym"]

        a = await client.call_tool("add_note", {"text": "a", "new_people": [{"name": "Merge E2E"}]})
        b = await client.call_tool(
            "add_note", {"text": "b", "new_people": [{"name": "Merge E2E", "gender": "male"}]}
        )
        keep = a.structured_content["created_people"][0]["id"]
        gone = b.structured_content["created_people"][0]["id"]
        merged = await client.call_tool("merge_person", {"keep_id": keep, "merge_id": gone})
        assert merged.structured_content["status"] == "merged"
        again = await client.call_tool("merge_person", {"keep_id": keep, "merge_id": gone})
        assert again.structured_content["error"]["code"] == "not_found"
        bad = await client.call_tool(
            "merge_person", {"keep_id": keep, "merge_id": gone, "resolve": {"name": "both"}}
        )
        assert bad.is_error

        # how_related: the "from" key of a path step must pass the output schema.
        how = await client.call_tool("how_related", {"a_id": ids["els"], "b_id": ids["sanne"]})
        assert not how.is_error, how.content
        assert how.structured_content["label"] == "sister-in-law"
        assert how.structured_content["path"][0]["from"]["id"] == ids["els"]
    async with client_for(base_url, DEV_KEYS["cos-bot"]) as client:
        out = await client.call_tool("set_place", {"address": {"street": "X 1"}})
        assert out.structured_content["error"]["code"] in ("read_only", "forbidden_field")


async def test_the_project_tools_work_over_http(base_url, world):
    # The service tests call set_project directly. This test sends the same input as a bot,
    # so the input schema of each list must fit the service.
    jan = world.ids["jan"]
    async with client_for(base_url, DEV_KEYS["network-bot"]) as client:
        made = await client.call_tool(
            "set_project",
            {
                "name": "E2E Project",
                "description": "A test of the tools",
                "links": [{"site": "website", "url": "https://e2e.example.org"}],
                "add_members": [{"person_id": jan, "role": "advisor", "start_date": "2026-03-01"}],
            },
        )
        assert not made.is_error, made.content
        pid = made.structured_content["project"]["id"]
        assert made.structured_content["added"][0]["id"] == jan

        ended = await client.call_tool(
            "set_project",
            {"project_id": pid, "end_members": [{"person_id": jan, "end_date": "2026-10-01"}]},
        )
        assert not ended.is_error, ended.content
        assert ended.structured_content["ended"][0]["id"] == jan

        found = await client.call_tool("find_project", {"query": "e2e project"})
        assert found.structured_content["items"][0]["project"]["id"] == pid
        got = await client.call_tool("get_project", {"project_id": pid, "include_ended": True})
        member = got.structured_content["members"][0]
        assert member["role"] == "advisor" and member["end_date"] == "2026-10-01"
        assert not member["current"]


async def test_a_search_with_no_result_is_logged_for_each_search_tool(base_url, world):
    async with client_for(base_url, DEV_KEYS["cos-bot"]) as client:
        await client.call_tool("find_person", {"query": "Zzyzx Nobody"})
        await client.call_tool("search_notes", {"query": "zzyzx nobody"})
        await client.call_tool("find_event", {"query": "Zzyzx Nobody"})
        await client.call_tool("find_person", {"query": "Jan"})
    with psycopg.connect(world.conninfo) as conn:
        rows = conn.execute(
            "SELECT tool, query FROM search_misses WHERE lower(query) = 'zzyzx nobody'"
            " OR query = 'Jan' ORDER BY id"
        ).fetchall()
    assert [r[0] for r in rows if r[1].lower() == "zzyzx nobody"] == [
        "find_person",
        "search_notes",
        "find_event",
    ]
    assert not [r for r in rows if r[1] == "Jan"]


async def test_a_read_and_a_scoped_read(base_url, world):
    ids = world.ids
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        found = await client.call_tool("find_person", {"query": "Noa"})
        noa = found.structured_content["items"][0]["person"]["id"]
        assert noa == ids["noa"]
        out = await client.call_tool("related", {"person_id": noa, "relation": "grandparent"})
        assert not out.is_error
        labels = {r["label"] for r in out.structured_content["items"]}
        assert labels == {"grandfather", "grandmother"}
        assert json.loads(out.content[0].text) == out.structured_content
    # The same call with the leak key finds nobody.
    async with client_for(base_url, DEV_KEYS["leak"]) as client:
        out = await client.call_tool(
            "related", {"person_id": ids["noa"], "relation": "grandparent"}
        )
        assert out.structured_content["items"] == []


async def test_an_optional_field_is_absent_and_not_null(base_url, world):
    async with client_for(base_url, DEV_KEYS["cos-bot"]) as client:
        out = await client.call_tool("get_person", {"person_id": world.ids["jan"]})
    assert "gender" not in out.structured_content["person"]


async def test_a_write_commits_and_an_error_has_a_code(base_url, world):
    ids = world.ids
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        made = await client.call_tool(
            "add_note", {"text": "End to end.", "new_people": [{"description": "the e2e person"}]}
        )
        assert not made.is_error
        person = made.structured_content["created_people"][0]["id"]
        rel = await client.call_tool(
            "add_relation", {"subject_id": ids["noa"], "predicate": "knows", "object_id": person}
        )
        assert rel.structured_content["created"] is True
        missing = await client.call_tool(
            "get_person", {"person_id": "00000000-0000-7000-8000-000000000000"}
        )
    assert missing.is_error
    assert missing.structured_content["error"]["code"] == "not_found"
    with psycopg.connect(world.conninfo) as conn:
        row = conn.execute("SELECT count(*) FROM relations WHERE object_id = %s", (person,))
        assert row.fetchone()[0] == 1


async def test_a_read_key_gets_a_tool_error_on_a_write(base_url, world):
    async with client_for(base_url, DEV_KEYS["cos-bot"]) as client:
        out = await client.call_tool("add_note", {"text": "x", "linked_ids": [world.ids["jan"]]})
    assert out.is_error
    assert out.structured_content["error"]["code"] == "read_only"


async def test_bad_input_is_refused_by_the_schema(base_url):
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        out = await client.call_tool("related", {"person_id": "not-an-id", "relation": "cousin"})
        assert out.is_error
        out = await client.call_tool(
            "related", {"person_id": "00000000-0000-7000-8000-000000000000", "relation": "uncle"}
        )
        assert out.is_error


async def test_raw_pydantic_text_never_reaches_the_client(base_url):
    """The store answers the bad value with its own text and the code invalid_input."""
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        out = await client.call_tool("find_person", {"query": "x", "limit": "ten"})
    assert out.is_error
    error = out.structured_content["error"]
    assert error["code"] == "invalid_input"
    for raw in ("Error executing tool", "validation error", "Input should be", "pydantic"):
        assert raw not in error["message"]


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-Kenweave-Key": "wrong"},
        # The store ignores Authorization, also with a valid key in it.
        {"Authorization": f"Bearer {DEV_KEYS['family-bot']}"},
        {"Authorization": f"Bearer {DEV_KEYS['family-bot']}", "X-Kenweave-Key": "wrong"},
    ],
)
async def test_the_key_comes_only_from_x_kenweave_key(base_url, headers):
    async with httpx2.AsyncClient() as http:
        response = await http.post(
            f"{base_url}/mcp",
            headers={"Accept": "application/json, text/event-stream", **headers},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
    assert response.status_code == 401


async def test_another_header_cannot_replace_the_key(base_url, world):
    # A valid key in X-Kenweave-Key wins over an Authorization header with another key.
    async with client_for(
        base_url, DEV_KEYS["reader"], Authorization=f"Bearer {DEV_KEYS['family-bot']}"
    ) as client:
        out = await client.call_tool("find_person", {"query": "Jan"})
    assert out.structured_content["items"] == []


async def test_the_old_header_works_for_one_release_with_a_warning(base_url, world, caplog):
    # Part 4 of the open-source release plan: the store reads the old header for one
    # release, with a warning in the log. The warning names the new header and never
    # the key.
    key = DEV_KEYS["family-bot"]
    async with client_for(base_url, None, **{"X-People-Key": key}) as client:
        out = await client.call_tool("find_person", {"query": "Jan"})
    assert not out.is_error
    assert out.structured_content["count"] >= 1
    log = caplog.text
    assert "X-People-Key" in log
    assert "X-Kenweave-Key" in log
    assert key not in log


async def test_health_needs_no_key(base_url):
    async with httpx2.AsyncClient() as http:
        response = await http.get(f"{base_url}/health")
    assert response.status_code == 200
    assert response.text == "ok"


# --- stdio ------------------------------------------------------------------------------


def stdio_params(world, key: str) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "kenweave", "--transport", "stdio"],
        env={
            **world.db_settings,
            "KENWEAVE_KEY": key,
            "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
        },
    )


async def test_stdio_uses_the_key_from_the_environment(world):
    async with Client(stdio_params(world, DEV_KEYS["leak"])) as client:
        out = await client.call_tool(
            "related", {"person_id": world.ids["noa"], "relation": "grandparent"}
        )
        assert out.structured_content["items"] == []
    async with Client(stdio_params(world, DEV_KEYS["family-bot"])) as client:
        out = await client.call_tool(
            "related", {"person_id": world.ids["noa"], "relation": "grandparent"}
        )
        assert len(out.structured_content["items"]) == 3


def test_stdio_stops_without_a_valid_key(world):
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "kenweave", "--transport", "stdio"],
        env={
            **world.db_settings,
            "KENWEAVE_KEY": "wrong",
            "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
        },
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert result.returncode != 0
    assert b"KENWEAVE_KEY" in result.stderr


def test_the_old_module_works_for_one_release_with_a_warning():
    # Part 4 of the open-source release plan: the install starts the web app with
    # `python -m people_store --transport ui`. The module works for one release, with a
    # warning in the log that names the command kenweave.
    if not (ROOT / "src" / "people_store").is_dir():
        pytest.skip("the old people_store module is renamed to kenweave in this build")
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "people_store", "--help"],
        env={"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0
    assert b"usage: kenweave" in result.stdout
    assert b"kenweave" in result.stderr
    assert result.stderr.count(b"is a name of the old release") == 1


async def test_get_person_returns_the_id_of_each_relation(base_url, world):
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        out = await client.call_tool(
            "get_person",
            {"person_id": world.ids["jan"], "include": ["relations", "household"]},
        )
    assert not out.is_error
    assert all(r["link_id"] for r in out.structured_content["relations"])
    assert all(h["place"]["id"] for h in out.structured_content["households"])


async def test_set_person_over_http_and_a_failed_call_writes_nothing(base_url, world):
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        made = await client.call_tool(
            "set_person",
            {
                "name": "Http Person",
                "birthday": "--04-01",
                "add_channels": [{"kind": "phone", "value": "+31 6 9", "preferred": True}],
            },
        )
        assert not made.is_error, made.content
        pid = made.structured_content["person"]["id"]
        assert made.structured_content["person"]["birthday"] == "--04-01"
        out = await client.call_tool("set_person", {"person_id": pid, "clear": ["birthday"]})
        assert out.structured_content["changed"] == ["birthday"]
        # The bad mail address fails after the person is made. The rollback removes the person.
        bad = await client.call_tool(
            "set_person",
            {"name": "Http Rollback", "add_channels": [{"kind": "mail", "value": "broken"}]},
        )
        assert bad.structured_content["error"]["code"] == "invalid_input"
        wrong = await client.call_tool("set_person", {"person_id": pid, "birthday": "1 April"})
        assert wrong.is_error
    with psycopg.connect(world.conninfo) as conn:
        row = conn.execute(
            "SELECT count(*) FROM entities WHERE display_name = 'Http Rollback'"
        ).fetchone()
    assert row[0] == 0


async def test_get_person_without_include_returns_all_parts(base_url, world):
    # A small model left out `include` and missed the relations of a person (2026-11-18).
    # Since 2026-11-23 the default answer has no note text (X8 of the tool-surface review).
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        full = await client.call_tool("get_person", {"person_id": world.ids["jan"]})
        core = await client.call_tool("get_person", {"person_id": world.ids["jan"], "include": []})
    assert {"relations", "households", "channels", "notes_count"} <= set(full.structured_content)
    assert "notes" not in full.structured_content
    assert full.structured_content["notes_count"] == 2
    # The follow-up plan adds the field follow_ups to the person answer, as the count.
    assert set(core.structured_content) == {"person", "notes_count", "follow_ups", "sources"}


def test_a_new_word_reaches_the_vocabulary_answer(world):
    # A word added on the Vocabulary page must reach the tool answer. The words come
    # from the table at the call, so a new word shows after a restart of the server.
    from kenweave import vocabulary
    from kenweave.scope import authenticate

    pool = make_pool(world.conninfo)
    try:
        with pool.connection() as conn:
            scope = authenticate(conn, DEV_KEYS["ui"])
            assert scope is not None
            vocabulary.add_term(conn, scope, "place_category", "bakery", preferred={"en": "bakery"})
            conn.commit()
        with pool.connection() as conn:
            scope = authenticate(conn, DEV_KEYS["family-bot"])
            assert scope is not None
            out = vocabulary.get_scheme(conn, scope, "place_category")
    finally:
        pool.close()
    codes = {t["code"] for t in out["terms"]}
    assert "bakery" in codes and "kindergarten" in codes


# A small model reads a tool description. It must stay short and name the parts the
# model needs.
TOOL_DESCRIPTION_RULES = [
    # Raised from 350 to 460 on 2026-12-01: the GDPR plan (part 7) added the
    # 'erasure_request' type and one sentence about it, which made it 454 characters.
    (
        "suggest",
        460,
        ("category", "missing_tool", "data_correction", "unclear_description", "erasure_request"),
    ),
    # A small model answered "the child has no kindergarten" because it did not know that
    # a place link sits in 'relations', under 'member_of' (2026-11-22). Raised from 600 to
    # 700 on 2026-11-23: the note rule and the notes_count sentence made it 657 characters.
    ("get_person", 700, ("member_of", "lives_at")),
    ("vocabulary_list", 350, ("place categories", "roles", "labels", "scheme")),
]


@pytest.mark.parametrize(("tool", "limit", "words"), TOOL_DESCRIPTION_RULES)
def test_the_tool_description_stays_short_and_names_its_parts(world, tool, limit, words):
    import asyncio

    from kenweave.server import build_server

    pool = make_pool(world.conninfo)
    try:
        tools = asyncio.run(build_server(pool).list_tools())
    finally:
        pool.close()
    desc = next(t for t in tools if t.name == tool).description
    assert len(desc) <= limit
    for word in words:
        assert word in desc


async def test_suggest_makes_a_row_over_http(base_url, world):
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        first = await client.call_tool(
            "suggest",
            {
                "type": "missing_tool",
                "text": "A tool to call a person.",
                "linked_ids": [world.ids["jan"]],
            },
        )
        assert not first.is_error, first.content
        assert first.structured_content["created"] is True
        sid = first.structured_content["suggestion"]["id"]
        second = await client.call_tool(
            "suggest",
            {
                "type": "missing_tool",
                "text": "A tool to call a person.",
                "linked_ids": [world.ids["jan"]],
            },
        )
        assert second.structured_content["created"] is False
        assert second.structured_content["suggestion"]["id"] == sid
        # A read-only key gets a tool error.
        async with client_for(base_url, DEV_KEYS["cos-bot"]) as cos_bot:
            denied = await cos_bot.call_tool("suggest", {"type": "missing_tool", "text": "x"})
        assert denied.is_error
        assert "read access only" in str(denied.content)


async def test_vocabulary_list_with_a_scheme_works_over_http(base_url):
    # v0.11.0 sent the term IDs as UUID objects, and the output check of the MCP layer
    # refused the answer. The service tests did not see it.
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        out = await client.call_tool("vocabulary_list", {"scheme": "role"})
        assert not out.is_error, out.content
        codes = {t["code"] for t in out.structured_content["terms"]}
        assert "teacher" in codes
        assert all(isinstance(t["code"], str) for t in out.structured_content["terms"])
        schemes = await client.call_tool("vocabulary_list", {})
        assert not schemes.is_error, schemes.content
