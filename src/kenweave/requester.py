"""The requester of an agent call (docs/plans/done/key-kind-requester-plan.md, part 3).

The model does not set the requester. The plugin of the gateway sets it from the
session, after the model wrote the tool call, and signs it with the private key of
the bot. This module checks the form of the requester, verifies the proof and gives
the three audit columns of the call: `on_behalf_of`, `requester_verified` and
`requester_key`.

The check runs in the transaction of the call, so a failed call leaves no nonce
behind, and the audit row of the call gets the columns in the same write. A key of
the kind person never names a requester, and a write without a requester works as
today (decision 1 of the plan).
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
from contextvars import ContextVar

import psycopg
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .errors import invalid
from .scope import Scope

# The time of a proof is fresh when it is less than five minutes old.
PROOF_MAX_AGE = dt.timedelta(minutes=5)
# The used nonces live this long, so a proof may not run two times.
NONCE_KEEP = dt.timedelta(minutes=10)

# The two inputs of the write tools. The gateway sets them; the model may not.
REQUESTER_INPUTS = ("requester", "requester_proof")

# The form error names the input and the forms, as the other form errors do.
FORM_ERROR = (
    "The 'requester' has a wrong form. Use 'telegram:<id>', 'bot:<name>' or 'schedule:<job id>'."
)
# The proof error, the text of the plan (part 3).
PROOF_ERROR = (
    "The requester has no valid proof. "
    "Make sure that the people-requester plugin of this bot works."
)

# The raw arguments of the MCP call that runs now, as they came over the wire. The
# server wrapper of the store sets it; the check reads it for the canonical JSON, so
# the store signs over the same text the plugin of the bot signs over.
raw_arguments: ContextVar[dict | None] = ContextVar("raw_arguments", default=None)

# The three audit columns of the call that runs now, or None for a call without a
# requester. The tool path sets it in the transaction of the call; the audit write
# of the call reads it. The web and the CLI set no requester, so their rows get
# no columns.
current_requester: ContextVar[dict | None] = ContextVar("requester_info", default=None)


def canonical_json(args: dict) -> str:
    """The canonical JSON of the arguments of a call.

    The plugin of the bot signs over the same text, so the two sides must agree on
    every byte. The arguments hold JSON-native values only: the wire gives them, and
    nothing in between changes them.
    """
    return json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _signing_text(
    tool_name: str, requester: str, time_text: str, nonce: str, plain_args: dict
) -> bytes:
    """The text the bot signs: the tool name, the requester, the time, the nonce and
    the canonical JSON of the arguments without the two requester inputs."""
    text = f"{tool_name}\n{requester}\n{time_text}\n{nonce}\n{canonical_json(plain_args)}"
    return text.encode()


def _form(requester: str) -> tuple[str, str]:
    """Split the requester into the kind and the value. A wrong form raises."""
    kind, _, value = requester.partition(":")
    if kind == "telegram":
        if not value or not value.isascii() or not value.isdigit():
            raise invalid(FORM_ERROR)
    elif kind in ("bot", "schedule"):
        if not value:
            raise invalid(FORM_ERROR)
    else:
        raise invalid(FORM_ERROR)
    return kind, value


def _matched_person(conn: psycopg.Connection, scope: Scope, kind: str, value: str) -> str | None:
    """The person the requester asks for, or None.

    `telegram:<id>` matches through a channel of the kind telegram, over all records:
    it answers "who asked", not "what does the key sees" (part 3 of the plan). An ID
    that more than one person holds matches no one, so the store never guesses which
    of them asked. `bot:<name>` matches the person of a key with that name: the
    person for whom the bot acts by default (part 2 of the plan). The name resolves
    among the keys of the user of the calling key (migration 0030): a key name is
    unique for each user only. A name that no key of the user holds, and a name that
    more than one key of the user holds, match no one, as the telegram case does.
    `schedule:<job id>` matches no person: the store holds no job.
    """
    if kind == "telegram":
        rows = conn.execute(
            "SELECT DISTINCT c.entity_id FROM channels c"
            " JOIN entities e ON e.id = c.entity_id AND e.type = 'person'"
            " WHERE c.kind = 'telegram' AND c.value = %s",
            (value,),
        ).fetchall()
        if len(rows) != 1:
            return None
        return str(rows[0]["entity_id"])
    if kind == "bot":
        rows = conn.execute(
            "SELECT person_id FROM keys WHERE name = %s AND user_id = %s",
            (value, scope.user_id),
        ).fetchall()
        if len(rows) != 1:
            return None
        row = rows[0]
        return str(row["person_id"]) if row["person_id"] is not None else None
    return None


def _public_key(conn: psycopg.Connection, scope: Scope) -> str | None:
    row = conn.execute("SELECT public_key FROM keys WHERE id = %s", (scope.key_id,)).fetchone()
    return row["public_key"] if row is not None else None


def fingerprint(public_key: str | None) -> str | None:
    """The fingerprint of a public key, for the audit row: the first 16 hex chars of
    the sha256 of the key, or None for no key. A key that does not decode is no key.
    """
    if public_key is None:
        return None
    try:
        key_bytes = base64.b64decode(public_key)
    except ValueError:
        return None
    return hashlib.sha256(key_bytes).hexdigest()[:16]


def _nonce_is_new(conn: psycopg.Connection, key_id: str, nonce: str) -> bool:
    """The nonce is new for the key, and the call records it in the same transaction.

    A nonce that was used before fails the proof, so the proof may not run two times.
    The insert gives the answer in one statement: a nonce that is already in the
    table gives no row, and two parallel calls with the same nonce give the proof
    error, not a unique violation. The call that fails rolls back, so the nonce of
    a failed call stays out.
    """
    inserted = conn.execute(
        "INSERT INTO used_nonces (key_id, nonce) VALUES (%s, %s) ON CONFLICT DO NOTHING"
        " RETURNING 1",
        (key_id, nonce),
    ).fetchone()
    # The cleanup of the ten-minute window: the old nonces go with every new one.
    conn.execute("DELETE FROM used_nonces WHERE used_at < now() - %s::interval", (NONCE_KEEP,))
    return inserted is not None


def _verify_proof(
    conn: psycopg.Connection,
    scope: Scope,
    tool_name: str,
    plain_args: dict,
    requester: str,
    proof: str,
    public_key: str,
) -> bool:
    """The proof is valid when three things are true (part 3 of the plan).

    The signature is valid for the public key of the calling key. The time is less
    than five minutes old. The nonce is new. A time from the future is not fresh, so
    it fails too.
    """
    parts = proof.split(".")
    if len(parts) != 3:
        return False
    time_text, nonce, signature_text = parts
    try:
        time_value = int(time_text)
        signature = base64.b64decode(signature_text)
    except ValueError:
        return False
    now = dt.datetime.now(dt.UTC)
    if dt.datetime.fromtimestamp(time_value, dt.UTC) > now:
        return False
    if now - dt.datetime.fromtimestamp(time_value, dt.UTC) >= PROOF_MAX_AGE:
        return False
    if not _nonce_is_new(conn, scope.key_id, nonce):
        return False
    try:
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key))
    except ValueError:
        return False
    payload = _signing_text(tool_name, requester, time_text, nonce, plain_args)
    try:
        key.verify(signature, payload)
    except InvalidSignature:
        return False
    return True


def check(
    conn: psycopg.Connection,
    scope: Scope,
    tool_name: str,
    raw_args: dict,
    requester: str | None,
    proof: str | None,
    proof_error: str | None = None,
) -> dict | None:
    """The three audit columns of the call, or None for a call without a requester.

    The check runs in the transaction of the call (part 3 of the plan). It raises
    invalid_input for a wrong form, for a key of the kind person that names a
    requester, and for a requester without a valid proof on a key with a public key.
    The `proof_error` is the text of the proof error: the tools of the plan give the
    text of the plan, and review_action gives its own text of part 4, so the bot and
    the operator know what to do.

    A key without a public key may give a requester without a proof; the audit marks
    it "said by the client" (requester_verified false).
    """
    if requester is None and proof is None:
        return None
    if scope.kind == "person":
        raise invalid("A key of the kind person has no requester. Remove the 'requester' input.")
    if requester is None:
        raise invalid("The 'requester_proof' needs the 'requester'.")
    kind, value = _form(requester)
    person_id = _matched_person(conn, scope, kind, value)
    on_behalf_of = {"requester": requester, "person_id": person_id}
    public_key = _public_key(conn, scope)
    text = proof_error or PROOF_ERROR
    if proof is None:
        if public_key is not None:
            raise invalid(text)
        # A key without a public key may give a requester without a proof. This is
        # for the other MCP clients; the audit marks it "said by the client".
        return {
            "on_behalf_of": on_behalf_of,
            "requester_verified": False,
            "requester_key": None,
        }
    plain_args = {key: value_ for key, value_ in raw_args.items() if key not in REQUESTER_INPUTS}
    if public_key is None or not _verify_proof(
        conn, scope, tool_name, plain_args, requester, proof, public_key
    ):
        raise invalid(text)
    return {
        "on_behalf_of": on_behalf_of,
        "requester_verified": True,
        "requester_key": fingerprint(public_key),
    }


__all__ = [
    "PROOF_MAX_AGE",
    "NONCE_KEEP",
    "REQUESTER_INPUTS",
    "FORM_ERROR",
    "PROOF_ERROR",
    "raw_arguments",
    "current_requester",
    "canonical_json",
    "fingerprint",
    "check",
]
