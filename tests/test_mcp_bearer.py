"""Step 6 of the multi-user plan: the Bearer header and the Host check.

The tests run through the real HTTP app, as tests/test_http.py does. Fixture A
holds KENWEAVE_MCP_BEARER on and KENWEAVE_MCP_HOSTS set; fixture B holds the
Host check with the setting off; fixture C holds both settings empty, the
behaviour of today. The tests of test_http.py guard the setting off and stay
unchanged.
"""

import base64
import contextlib
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator

import httpx2
import psycopg
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from psycopg.rows import dict_row

from kenweave import seed
from kenweave.db import make_pool
from kenweave.migrate import migrate
from kenweave.seed import DEV_KEYS
from kenweave.server import _bearer_key, build_app

from .conftest import ROOT, World, _fresh_database


@pytest.fixture(scope="module")
def world():
    """A database of its own: one test disables a key and commits."""
    url = _fresh_database("people_mcp_bearer_test")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        ids = seed.load(conn)
    return World(url, ids)


@contextlib.contextmanager
def _env(**updates: str) -> Iterator[None]:
    """Set environment values for the app build, and restore them after.

    A module fixture cannot use the monkeypatch fixture, so the fixture saves
    and restores the values itself.
    """
    old = {name: os.environ.get(name) for name in updates}
    os.environ.update(updates)
    try:
        yield
    finally:
        for name, value in old.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@contextlib.contextmanager
def _serve(world: World, port: int, **env: str) -> Iterator[str]:
    """One HTTP app with the environment values, like the fixture of test_http."""
    pool = make_pool(world.conninfo)
    with _env(**env):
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


@pytest.fixture(scope="module")
def base_url_bearer(world) -> Iterator[str]:
    """The setting on and the Host check on: the real cloud-bot shape."""
    port = _free_port()
    with _serve(
        world, port, KENWEAVE_MCP_BEARER="1", KENWEAVE_MCP_HOSTS=f"127.0.0.1:{port}"
    ) as url:
        yield url


@pytest.fixture(scope="module")
def base_url_hosts(world) -> Iterator[str]:
    """The Host check on, the Bearer setting off."""
    port = _free_port()
    with _serve(world, port, KENWEAVE_MCP_BEARER="", KENWEAVE_MCP_HOSTS=f"127.0.0.1:{port}") as url:
        yield url


@pytest.fixture(scope="module")
def base_url_default(world) -> Iterator[str]:
    """Both settings empty: the behaviour of today, the gateway shape."""
    port = _free_port()
    with _serve(world, port, KENWEAVE_MCP_BEARER="", KENWEAVE_MCP_HOSTS="") as url:
        yield url


def _mcp_client(base_url: str, **headers) -> Client:
    """One MCP client with the given headers (the pattern of test_http)."""
    http = httpx2.AsyncClient(headers=headers)
    return Client(streamable_http_client(f"{base_url}/mcp", http_client=http))


async def _post_mcp(base_url: str, headers: list[tuple[str, str]]):
    """One POST to /mcp with a list of headers.

    A list of tuples sends duplicate header names: the store counts the headers
    on the raw list, not in a dict (step 6).
    """
    all_headers = [("accept", "application/json, text/event-stream"), *headers]
    http = httpx2.AsyncClient(headers=all_headers)
    return await http.post(
        f"{base_url}/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )


# --- the setting on: the Bearer header --------------------------------------------------


async def test_a_bearer_key_works_and_gets_the_scope_of_the_key(base_url_bearer, world):
    # Scenario: the tools list and one read with the Bearer header. The scope
    # comes from the key of the header (step 6).
    async with _mcp_client(
        base_url_bearer, authorization=f"Bearer {DEV_KEYS['family-bot']}"
    ) as client:
        tools = await client.list_tools()
        found = await client.call_tool("find_person", {"query": "Jan"})
    assert len(tools.tools) >= 1
    assert not found.is_error
    assert found.structured_content["count"] >= 1
    # The scope of the key: a read key gets the read_only error on a write,
    # as the key header does (the test of today).
    async with _mcp_client(
        base_url_bearer, authorization=f"Bearer {DEV_KEYS['cos-bot']}"
    ) as client:
        out = await client.call_tool("add_note", {"text": "x", "linked_ids": [world.ids["jan"]]})
    assert out.is_error
    assert out.structured_content["error"]["code"] == "read_only"


@pytest.mark.parametrize(
    "scheme",
    [
        pytest.param("bearer", id="lower"),
        pytest.param("BeArEr", id="mixed-case"),
        pytest.param("BEARER", id="upper"),
    ],
)
async def test_the_scheme_matches_without_case(base_url_bearer, scheme):
    # Step 6: the scheme name Bearer matches without case.
    async with _mcp_client(
        base_url_bearer, **{"Authorization": f"{scheme} {DEV_KEYS['family-bot']}"}
    ) as client:
        out = await client.call_tool("find_person", {"query": "Jan"})
    assert not out.is_error
    assert out.structured_content["count"] >= 1


async def test_authorization_with_a_key_header_gets_401(base_url_bearer):
    # The two-key rule (step 6): a request with Authorization and a key header
    # gets the one 401, also when both hold the same key. This is the shape of
    # a LiteLLM request with a client header (the test of 2026-11-17): the
    # gateway sends X-Kenweave-Key, and a client header adds Authorization.
    # Such a request gets the 401 with the setting on: an install that uses a
    # gateway keeps the setting off.
    key = DEV_KEYS["family-bot"]
    cases = [
        # The same key in both headers: without the rule the store would read
        # the key header and answer 200.
        [("authorization", f"Bearer {key}"), ("x-kenweave-key", key)],
        # Two different keys: the store reads no key of the two.
        [("authorization", f"Bearer {key}"), ("x-kenweave-key", "wrong-key-0000")],
        # The old key header counts as a key header.
        [("authorization", f"Bearer {key}"), ("x-people-key", key)],
    ]
    texts = set()
    for headers in cases:
        response = await _post_mcp(base_url_bearer, headers)
        assert response.status_code == 401
        texts.add(response.text)
    # The one text of the setting on, for every refusal case.
    assert len(texts) == 1
    text = texts.pop()
    assert "Authorization" in text
    assert "X-Kenweave-Key" in text


async def test_two_values_of_a_key_header_get_401(base_url_bearer):
    # The two-key rule (step 6): two values of the key headers get the one
    # 401. The store counts the headers on the raw list: the dict of today
    # keeps only the last value of a name. Each case below holds two valid
    # values, so the dict path would answer 200; the 401 proves the count.
    cases = [
        # Two values of one header: the dict keeps the last, valid one.
        [("x-kenweave-key", DEV_KEYS["reader"]), ("x-kenweave-key", DEV_KEYS["family-bot"])],
        # Two key header names: the mix of two keys.
        [("x-kenweave-key", DEV_KEYS["family-bot"]), ("x-people-key", DEV_KEYS["reader"])],
        # Two Authorization values: the store cannot pick one.
        [
            ("authorization", f"Bearer {DEV_KEYS['reader']}"),
            ("authorization", f"Bearer {DEV_KEYS['family-bot']}"),
        ],
    ]
    texts = set()
    for headers in cases:
        response = await _post_mcp(base_url_bearer, headers)
        assert response.status_code == 401
        texts.add(response.text)
    assert len(texts) == 1


async def test_a_disabled_key_in_authorization_gives_the_401_of_an_unknown_key(
    base_url_bearer, world
):
    # The leak rule (step 6): a disabled key in Authorization gives the same
    # 401 text as an unknown key and as a missing key. The text tells no one
    # which case it is, and it names both headers and no value.
    with psycopg.connect(world.conninfo) as conn:
        conn.execute("UPDATE keys SET active = false WHERE name = 'network-bot'")
        conn.commit()
    missing = await _post_mcp(base_url_bearer, [])
    unknown = await _post_mcp(base_url_bearer, [("authorization", "Bearer wrong-key-0000")])
    disabled = await _post_mcp(
        base_url_bearer, [("authorization", f"Bearer {DEV_KEYS['network-bot']}")]
    )
    for response in (missing, unknown, disabled):
        assert response.status_code == 401
    assert missing.text == unknown.text == disabled.text
    assert "Authorization" in missing.text
    assert "X-Kenweave-Key" in missing.text


# The Basic value of the wrong-form tests: built at run time from fixed parts,
# by the rule of the secret masking in AGENTS.md. The parts are fixed, so every
# xdist worker collects the same test id. A uuid at collection time gives every
# worker another id, and pytest-xdist refuses the run.
_BASIC_VALUE = "Basic " + base64.b64encode(("u:" + "wrong" + "-form-here").encode()).decode()


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(_BASIC_VALUE, id="basic-form"),
        pytest.param("", id="empty-value"),
        pytest.param("Bearer", id="scheme-only"),
        # Two spaces and a second token: the key holds one token only.
        pytest.param(f"Bearer  {DEV_KEYS['family-bot']}", id="two-spaces"),
        pytest.param(f"Bearer {DEV_KEYS['family-bot']} extra", id="second-token"),
        pytest.param("bearer", id="scheme-no-space"),
    ],
)
async def test_a_wrong_form_of_authorization_gets_401(base_url_bearer, value):
    # Step 6: any other form of Authorization gets the one 401, the same text
    # as a missing key. A valid key in a wrong form proves the form rule, not
    # the key rule.
    missing = await _post_mcp(base_url_bearer, [])
    refused = await _post_mcp(base_url_bearer, [("authorization", value)])
    assert refused.status_code == 401
    assert refused.text == missing.text


def test_the_parser_refuses_the_forms_no_client_can_send():
    # h11 forbids a trailing space or tab in a header value, also on the side
    # of the server, so no HTTP client can send "Bearer " with an empty key or
    # a tab after the scheme. The parser refuses these forms anyway.
    assert _bearer_key(b"Bearer ") is None
    assert _bearer_key(b"Bearer\tdev-key-family-bot") is None
    assert _bearer_key(b"Bearer  dev-key-family-bot") is None
    assert _bearer_key(b"bearer dev-key-family-bot") == b"dev-key-family-bot"


async def test_the_log_holds_no_key(base_url_bearer, caplog):
    # Step 6: the log never holds a key, also not a part of a key.
    key = DEV_KEYS["family-bot"]
    async with _mcp_client(base_url_bearer, authorization=f"Bearer {key}") as client:
        out = await client.call_tool("find_person", {"query": "Jan"})
    assert not out.is_error
    refused = await _post_mcp(base_url_bearer, [("authorization", "Bearer wrong-key-0000")])
    assert refused.status_code == 401
    assert key not in caplog.text


async def test_the_old_header_still_works_with_the_setting_on(base_url_bearer, caplog):
    # Step 6: X-People-Key alone still works with the setting on, with the one
    # warning of the old header. The warning names the new header and never the
    # key.
    key = DEV_KEYS["family-bot"]
    async with _mcp_client(base_url_bearer, **{"X-People-Key": key}) as client:
        out = await client.call_tool("find_person", {"query": "Jan"})
    assert not out.is_error
    assert out.structured_content["count"] >= 1
    log = caplog.text
    assert "X-People-Key" in log
    assert "X-Kenweave-Key" in log
    assert key not in log


# --- the Host check: KENWEAVE_MCP_HOSTS set --------------------------------------------


async def test_a_wrong_host_is_refused(base_url_hosts):
    # Step 6: with KENWEAVE_MCP_HOSTS set, the server refuses a request with a
    # Host that is not in the list, with the 421 of the SDK. The key stays
    # valid; the host of the list passes.
    refused = await _post_mcp(
        base_url_hosts, [("host", "evil.example"), ("x-kenweave-key", DEV_KEYS["family-bot"])]
    )
    assert refused.status_code == 421
    ok = await _post_mcp(base_url_hosts, [("x-kenweave-key", DEV_KEYS["family-bot"])])
    assert ok.status_code == 200


@pytest.mark.parametrize(
    "case",
    [
        pytest.param("wrong", id="wrong-origin"),
        pytest.param("listed", id="listed-origin"),
        pytest.param("none", id="no-origin"),
    ],
)
async def test_the_origin_check(base_url_hosts, case):
    # Step 6: the server refuses an Origin that is not http:// or https:// and
    # a host of the list. It accepts a request without Origin, because a cloud
    # client sends none.
    headers = [("x-kenweave-key", DEV_KEYS["family-bot"])]
    if case == "wrong":
        headers.append(("origin", "http://evil.example"))
        expected = 403
    elif case == "listed":
        headers.append(("origin", base_url_hosts))
        expected = 200
    else:
        expected = 200
    response = await _post_mcp(base_url_hosts, headers)
    assert response.status_code == expected


async def test_health_stays_open_with_hosts_set(base_url_hosts):
    # Step 6: /health stays open, as today: no key, and the SDK check runs
    # inside the /mcp route only.
    async with httpx2.AsyncClient(headers={"host": "evil.example"}) as http:
        response = await http.get(f"{base_url_hosts}/health")
    assert response.status_code == 200
    assert response.text == "ok"


# --- both settings empty: the behaviour of today ---------------------------------------


async def test_without_the_settings_any_host_passes(base_url_default):
    # Answer 1 of step 6: behind LiteLLM the setting stays off, and nothing
    # changes. The Host check stays off, because the gateway uses its own host
    # name (the comment of build_app).
    response = await _post_mcp(
        base_url_default, [("host", "evil.example"), ("x-kenweave-key", DEV_KEYS["family-bot"])]
    )
    assert response.status_code == 200


# --- the start refusal (the answer 1) ---------------------------------------------------


def test_the_store_refuses_to_start_with_bearer_and_no_hosts():
    # Answer 1 of step 6 (2026-12-17): KENWEAVE_MCP_BEARER on and
    # KENWEAVE_MCP_HOSTS empty: the store refuses to start, with an error that
    # names KENWEAVE_MCP_HOSTS. The check runs before the database connect, so
    # the run needs no database.
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(ROOT / "src"),
        "KENWEAVE_MCP_BEARER": "1",
    }
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "kenweave", "--transport", "http"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 1
    assert "KENWEAVE_MCP_HOSTS" in result.stderr
