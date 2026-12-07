"""The people-requester plugin (docs/plans/done/key-kind-requester-plan.md, part 3).

The model does not set the requester. This plugin sets it from the session of the
gateway, after the model wrote the tool call, and signs it with the private key of
the bot. So a prompt injection or a pasted text cannot change it, and the store
knows that the gateway, and not a model, set the requester.

The config of the plugin, in the settings of hermes under
``plugins.entries.people-requester.settings``:

- ``people_prefix``: the prefix of the tool names of a people server, for example
  ``mcp__walrox__people_family_``. The part after the prefix is the name of the
  tool in the store. A list of prefixes names more than one server.
- ``private_key``: the path of the file with the private key, the base64 of the raw
  Ed25519 key, as ``make_keypair.py`` of this folder makes it.

Without the private key, the plugin deletes the requester inputs and signs nothing:
a model can never put a requester of its own into a call. The plugin fails closed.
Its logs hold no ID of a person: the tool_call_id and the turn_id stand in.
"""

from __future__ import annotations

import base64
import json
import logging
import secrets
import time
from typing import Any

logger = logging.getLogger("people_requester")

# The two inputs of the write tools of the store. The plugin sets them; the model
# may not.
REQUESTER_INPUTS = ("requester", "requester_proof")

# The write tools of the store (the ten tools of part 3 and the review tool of part
# 4). The read tools take no requester input, and a call to one with it would fail
# the unknown-argument check of the store.
WRITE_TOOLS = frozenset(
    {
        "set_person",
        "set_place",
        "set_project",
        "add_relation",
        "add_note",
        "add_event",
        "record_notice",
        "suggest",
        "merge_person",
        "review_action",
    }
)


def _canonical_json(args: dict) -> str:
    """The canonical JSON of the arguments, without the two requester inputs.

    The store signs over the same text, so the two sides must agree on every byte:
    the keys sorted, the separators compact, the non-ASCII escaped.
    """
    plain = {key: value for key, value in args.items() if key not in REQUESTER_INPUTS}
    return json.dumps(plain, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _prefixes(ctx) -> list[str]:
    """The configured prefixes of the tool names of the people servers."""
    value = ctx.get_config("people_prefix")
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, list):
        return [str(item) for item in value if isinstance(item, str) and item]
    return []


def _private_key(ctx):
    """The Ed25519 private key of the bot from the config, or None.

    The key stays on the bot host, in a file outside the reach of the model. A
    missing or unreadable file is no key: the plugin fails closed, and the call
    goes on without a requester.
    """
    path = ctx.get_config("private_key")
    if not isinstance(path, str) or not path:
        return None
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        with open(path, "rb") as f:
            key_bytes = base64.b64decode(f.read().strip())
        return Ed25519PrivateKey.from_private_bytes(key_bytes)
    except Exception:
        return None


def _session_env(name: str) -> str:
    """The session var of the turn that runs now. The gateway sets the vars per
    turn; outside a turn the value is empty."""
    from gateway.session_context import get_session_env

    return get_session_env(name, "")


def _requester_of(ctx) -> str | None:
    """The requester of the turn, in the order of the plan (step 5):

    the cron run first, then Telegram with an actor, then A2A with an actor. A turn
    without a single sender, and another platform such as ``local``, give no
    requester. The actor of an A2A call is the name of the peer.
    """
    cron = ctx.current_cron_execution()
    if cron is not None:
        return f"schedule:{cron.job_id}"
    platform = _session_env("HERMES_SESSION_PLATFORM").strip().lower()
    actor = _session_env("HERMES_SESSION_ACTOR_ID").strip()
    if platform == "telegram" and actor:
        return f"telegram:{actor}"
    if platform == "a2a" and actor:
        return f"bot:{actor}"
    return None


def _sign(private_key, tool_name: str, requester: str, args: dict) -> str:
    """The proof ``<time>.<nonce>.<signature>``.

    The signature covers the tool name in the store, the requester, the time, the
    nonce and the canonical JSON of the arguments without the two requester inputs.
    """
    time_text = str(int(time.time()))
    nonce = secrets.token_hex(16)
    payload = f"{tool_name}\n{requester}\n{time_text}\n{nonce}\n{_canonical_json(args)}".encode()
    signature = base64.b64encode(private_key.sign(payload)).decode("ascii")
    return f"{time_text}.{nonce}.{signature}"


def register(ctx) -> None:
    """Register the one tool_request middleware of the plugin."""
    prefixes = _prefixes(ctx)
    key = _private_key(ctx)

    def middleware(**kwargs: Any) -> dict | None:
        tool_name = str(kwargs.get("tool_name") or "")
        args = kwargs.get("args")
        if not prefixes or not isinstance(args, dict):
            return None
        store_tool = None
        for prefix in prefixes:
            if tool_name.startswith(prefix):
                store_tool = tool_name[len(prefix) :]
                break
        if store_tool is None:
            return None
        # Step 1 of the plan: delete the inputs that the model wrote, always.
        if any(key_ in args for key_ in REQUESTER_INPUTS):
            args = {k: v for k, v in args.items() if k not in REQUESTER_INPUTS}
        if store_tool not in WRITE_TOOLS:
            # The read tools take no requester input.
            return {"args": args}
        requester = _requester_of(ctx)
        if requester is None:
            # The call goes on without a requester: a turn without a single sender,
            # or a platform the plugin does not set for.
            return {"args": args}
        if key is None:
            # Fail closed: the inputs are deleted, and nothing is signed. The log
            # holds no ID of a person: the tool_call_id and the turn_id stand in.
            logger.warning(
                "people-requester: the call %s of %s goes on without a requester: "
                "the private key is missing or unreadable.",
                kwargs.get("tool_call_id"),
                kwargs.get("turn_id"),
            )
            return {"args": args}
        proof = _sign(key, store_tool, requester, args)
        return {"args": {**args, "requester": requester, "requester_proof": proof}}

    ctx.register_middleware("tool_request", middleware)
