"""The people-requester plugin (docs/plans/done/key-kind-requester-plan.md, part 3).

The plugin registers one tool_request middleware. It deletes the requester inputs that
the model wrote, finds the requester in the order cron, Telegram, A2A, and signs it
with the private key of the bot. Without the private key, it deletes the inputs and
signs nothing: it fails closed. The store accepts the proof of the plugin.
"""

import base64
import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from psycopg.rows import dict_row

from kenweave.seed import DEV_KEYS

from .test_http import base_url, client_for, world  # noqa: F401  (module fixtures)

PLUGIN_DIR = Path(__file__).resolve().parents[1] / "integrations" / "hermes" / "people-requester"
PREFIX = "mcp__home__people_work_"
TOOL = PREFIX + "add_note"


def _load_plugin(monkeypatch):
    """The plugin module, and the session vars the stub gateway reads."""
    stub_context = types.ModuleType("gateway.session_context")
    session_vars: dict[str, str] = {}

    def get_session_env(name, default=""):
        return session_vars.get(name, default)

    stub_context.get_session_env = get_session_env
    stub_gateway = types.ModuleType("gateway")
    stub_gateway.session_context = stub_context
    monkeypatch.setitem(sys.modules, "gateway", stub_gateway)
    monkeypatch.setitem(sys.modules, "gateway.session_context", stub_context)
    spec = importlib.util.spec_from_file_location("people_requester", PLUGIN_DIR / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, session_vars


class _Ctx:
    """The plugin context: the config, the cron run, and the registered middleware."""

    def __init__(self, config, cron=None):
        self.config = config
        self.cron = cron
        self.middlewares = {}

    def get_config(self, key, default=None):
        return self.config.get(key, default)

    def current_cron_execution(self):
        return self.cron

    def register_middleware(self, kind, fn):
        self.middlewares[kind] = fn


@pytest.fixture(scope="module")
def pair(tmp_path_factory, world):
    """The key pair of the plugin, in a file, and the public key in the store."""
    private = Ed25519PrivateKey.generate()
    priv_path = tmp_path_factory.mktemp("pair") / "requester.key"
    priv_path.write_text(base64.b64encode(private.private_bytes_raw()).decode("ascii"))
    pub = base64.b64encode(private.public_key().public_bytes_raw()).decode("ascii")
    with psycopg.connect(world.conninfo, row_factory=dict_row, autocommit=True) as conn:
        from kenweave import keys

        keys.set_key_requester_key(conn, "family-bot", pub)
        conn.execute(
            "INSERT INTO channels (entity_id, kind, value) VALUES (%s, 'telegram', '424242')",
            (world.ids["jan"],),
        )
    return SimpleNamespace(private=private, priv_path=priv_path, pub=pub)


def _ctx(monkeypatch, pair, **session):
    module, session_vars = _load_plugin(monkeypatch)
    session_vars.update(session)
    ctx = _Ctx({"people_prefix": PREFIX, "private_key": str(pair.priv_path)})
    module.register(ctx)
    return module, ctx


def _call(ctx, tool_name, args, **context):
    fn = ctx.middlewares["tool_request"]
    return fn(tool_name=tool_name, args=dict(args), original_args=dict(args), **context)


# --- the steps of the plugin ----------------------------------------------------------------


def test_it_deletes_the_requester_that_the_model_wrote(monkeypatch, pair):
    _, ctx = _ctx(monkeypatch, pair, HERMES_SESSION_PLATFORM="local")
    out = _call(
        ctx, TOOL, {"text": "x", "requester": "telegram:123456", "requester_proof": "forged"}
    )
    assert out is not None
    assert "requester" not in out["args"] and "requester_proof" not in out["args"]
    assert out["args"] == {"text": "x"}


def test_it_sets_the_requester_for_telegram(monkeypatch, pair):
    _, ctx = _ctx(
        monkeypatch, pair, HERMES_SESSION_PLATFORM="telegram", HERMES_SESSION_ACTOR_ID="424242"
    )
    out = _call(ctx, TOOL, {"text": "x"})
    assert out["args"]["requester"] == "telegram:424242"
    assert out["args"]["requester_proof"].count(".") == 2


def test_it_sets_the_requester_for_a2a(monkeypatch, pair):
    _, ctx = _ctx(
        monkeypatch, pair, HERMES_SESSION_PLATFORM="a2a", HERMES_SESSION_ACTOR_ID="cos-bot"
    )
    out = _call(ctx, TOOL, {"text": "x"})
    assert out["args"]["requester"] == "bot:cos-bot"


def test_the_cron_run_comes_first(monkeypatch, pair):
    run = SimpleNamespace(job_id="01a1eae1-6a4e-7000-8000-db0acc63a7ef", job_name="the job")
    module, session_vars = _load_plugin(monkeypatch)
    session_vars.update(HERMES_SESSION_PLATFORM="telegram", HERMES_SESSION_ACTOR_ID="424242")
    ctx = _Ctx({"people_prefix": PREFIX, "private_key": str(pair.priv_path)}, cron=run)
    module.register(ctx)
    out = _call(ctx, TOOL, {"text": "x"})
    assert out["args"]["requester"] == "schedule:01a1eae1-6a4e-7000-8000-db0acc63a7ef"


def test_a_turn_without_a_single_sender_gets_no_requester(monkeypatch, pair):
    _, ctx = _ctx(monkeypatch, pair, HERMES_SESSION_PLATFORM="telegram")
    out = _call(ctx, TOOL, {"text": "x", "requester": "telegram:123456"})
    assert out is not None
    assert "requester" not in out["args"] and "requester_proof" not in out["args"]


def test_a_read_tool_gets_no_requester(monkeypatch, pair):
    _, ctx = _ctx(
        monkeypatch, pair, HERMES_SESSION_PLATFORM="telegram", HERMES_SESSION_ACTOR_ID="424242"
    )
    out = _call(ctx, PREFIX + "find_person", {"query": "x", "requester": "telegram:123456"})
    assert out is not None
    assert out["args"] == {"query": "x"}


def test_without_the_private_key_it_deletes_the_inputs_and_signs_nothing(monkeypatch, pair, caplog):
    module, session_vars = _load_plugin(monkeypatch)
    session_vars.update(HERMES_SESSION_PLATFORM="telegram", HERMES_SESSION_ACTOR_ID="424242")
    ctx = _Ctx({"people_prefix": PREFIX, "private_key": "/nonexistent/requester.key"})
    module.register(ctx)
    with caplog.at_level("WARNING", logger="people_requester"):
        out = _call(ctx, TOOL, {"text": "x", "requester": "telegram:123456"})
    assert out is not None
    assert "requester" not in out["args"] and "requester_proof" not in out["args"]
    # The warning holds no ID of a person: the tool_call_id and the turn_id stand in.
    assert caplog.records
    assert "424242" not in caplog.text
    assert "telegram:123456" not in caplog.text


def test_a_tool_of_another_server_is_left_alone(monkeypatch, pair):
    _, ctx = _ctx(
        monkeypatch, pair, HERMES_SESSION_PLATFORM="telegram", HERMES_SESSION_ACTOR_ID="424242"
    )
    out = _call(ctx, "mcp__other__find_person", {"query": "x"})
    assert out is None


# --- the store accepts its proof -------------------------------------------------------------


async def test_the_store_accepts_the_proof_of_the_plugin(monkeypatch, pair, world, base_url):
    _, ctx = _ctx(
        monkeypatch, pair, HERMES_SESSION_PLATFORM="telegram", HERMES_SESSION_ACTOR_ID="424242"
    )
    out = _call(ctx, TOOL, {"text": "The note of the plugin."})
    args = out["args"]
    assert args["requester"] == "telegram:424242"
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        result = await client.call_tool(
            "add_note",
            {
                "text": "The note of the plugin.",
                "requester": args["requester"],
                "requester_proof": args["requester_proof"],
            },
        )
    assert not result.is_error, result.structured_content
    with psycopg.connect(world.conninfo, row_factory=dict_row, autocommit=True) as conn:
        row = conn.execute(
            "SELECT on_behalf_of, requester_verified FROM audit_log WHERE tool = 'add_note'"
            " ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row["requester_verified"] is True
    assert row["on_behalf_of"]["person_id"] == world.ids["jan"]
