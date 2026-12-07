"""Key and label administration for the operator (see docs/scopes.md#keys-and-authentication).

These functions run with a plain database connection and no scope. The operator has access to
the database anyway, so the key and label commands write no audit rows. `channels fix` and
`keys person` in the CLI are the operator writes that do: they write an audit row with a
NULL key (migration 0017). A new key is shown one time. The store keeps only its hash.
"""

import base64
import json
import secrets
import uuid

import psycopg
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from psycopg.types.json import Jsonb

from . import licensing, requester
from .errors import invalid
from .scope import FIELD_GROUPS, hash_key


def add_label(conn: psycopg.Connection, name: str) -> str:
    name = name.strip()
    if not name:
        raise invalid("The label name is empty.")
    if _label_id(conn, name) is not None:
        raise invalid(f"The label '{name}' exists.")
    row = conn.execute(
        "INSERT INTO entities (type, display_name) VALUES ('label', %s) RETURNING id", (name,)
    ).fetchone()
    assert row is not None
    return str(row["id"])


def _label_id(conn: psycopg.Connection, name: str) -> str | None:
    row = conn.execute(
        "SELECT id FROM entities WHERE type = 'label' AND display_name = %s", (name,)
    ).fetchone()
    return str(row["id"]) if row else None


def rename_label(conn: psycopg.Connection, old: str, new: str) -> None:
    """Give a label a new name. The people and the keys keep the label: they link to its ID.

    The vocabulary scheme `label` links its terms to the labels by name (the code of a term is
    the name of its label). So the term and its English label get the new name too, in the same
    transaction. The definition and the other labels of the term stay. Change them on the
    Vocabulary page.
    """
    old, new = old.strip(), new.strip()
    if not new:
        raise invalid("The new label name is empty.")
    label_id = _label_id(conn, old)
    if label_id is None:
        raise invalid(f"The label '{old}' does not exist. See `labels list`.")
    if _label_id(conn, new) is not None:
        raise invalid(f"The label '{new}' exists.")
    term = conn.execute(
        "SELECT t.id FROM vocabulary_terms t"
        " JOIN vocabulary_schemes s ON s.id = t.scheme_id AND s.code = 'label'"
        " WHERE t.code = %s",
        (new,),
    ).fetchone()
    if term is not None:
        raise invalid(f"The label list of the vocabulary has a word '{new}'. Choose another name.")
    conn.execute("UPDATE entities SET display_name = %s WHERE id = %s", (new, label_id))
    renamed = conn.execute(
        "UPDATE vocabulary_terms SET code = %s"
        " WHERE code = %s AND scheme_id = (SELECT id FROM vocabulary_schemes WHERE code = 'label')"
        " RETURNING id",
        (new, old),
    ).fetchone()
    if renamed is not None:
        conn.execute(
            "UPDATE vocabulary_term_labels SET label = %s"
            " WHERE term_id = %s AND language = 'en' AND label = %s",
            (new, renamed["id"], old),
        )


def list_labels(conn: psycopg.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT display_name FROM entities WHERE type = 'label' ORDER BY display_name"
    ).fetchall()
    return [r["display_name"] for r in rows]


def _resolve_labels(conn: psycopg.Connection, names: list[str]) -> dict[str, str]:
    """Return the IDs by name. `all` means every label that exists now."""
    if names == ["all"]:
        names = list_labels(conn)
    found = {}
    for name in names:
        label_id = _label_id(conn, name)
        if label_id is None:
            raise invalid(f"The label '{name}' does not exist. Make it with `labels add`.")
        found[name] = label_id
    return found


def add_key(
    conn: psycopg.Connection,
    name: str,
    access: str,
    labels: list[str],
    fields: list[str],
    default_label: str | None = None,
    role: str = "member",
    kind: str = "agent",
) -> str:
    """Make a key. Return the key text. This is the only time that the text exists.

    The kind says who uses the key: a person holds their own key, and an agent (a bot)
    acts for a person. The default is `agent`, because a person key is the exception.
    A key of the kind `agent` can never get the role `admin` (the key-kind plan, part 1).
    """
    if access not in ("read", "write"):
        raise invalid("The access must be read or write.")
    if role not in ("member", "admin"):
        raise invalid("The role must be member or admin.")
    if kind not in ("person", "agent"):
        raise invalid("The kind must be person or agent.")
    if role == "admin" and kind == "agent":
        raise invalid(
            "A key of the kind agent cannot get the role admin. "
            "Use the kind person, or the role member."
        )
    if kind == "agent":
        # The new key is active, and it holds the limit of the free core or of a valid
        # license (part 3 of the open-source release plan).
        licensing.enforce_new_agent_key(conn)
    if fields == ["all"]:
        fields = sorted(FIELD_GROUPS)
    unknown = set(fields) - FIELD_GROUPS
    if unknown:
        raise invalid(f"Unknown field groups: {', '.join(sorted(unknown))}.")
    if access == "write" and not default_label:
        raise invalid("A key with write access needs a default label.")
    if not labels:
        raise invalid("A key needs at least one label.")
    label_ids = _resolve_labels(conn, labels)
    default_id = None
    if default_label:
        default_id = label_ids.get(default_label)
        if default_id is None:
            raise invalid("The default label must be one of the labels of the key.")
    if conn.execute("SELECT 1 FROM keys WHERE name = %s", (name,)).fetchone():
        raise invalid(f"A key named '{name}' exists.")
    key = "ps_" + secrets.token_urlsafe(32)
    row = conn.execute(
        "INSERT INTO keys (name, key_hash, access, role, kind, default_label_id, fields)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (name, hash_key(key), access, role, kind, default_id, sorted(set(fields))),
    ).fetchone()
    assert row is not None
    for label_id in label_ids.values():
        conn.execute(
            "INSERT INTO key_labels (key_id, label_id) VALUES (%s, %s)", (row["id"], label_id)
        )
    return key


def list_keys(conn: psycopg.Connection) -> list[dict]:
    """Return the keys without the key text and without the hash."""
    rows = conn.execute(
        "SELECT k.id, k.name, k.access, k.role, k.kind, k.active, k.person_id, k.public_key,"
        " k.fields,"
        " d.display_name AS default_label, p.display_name AS person,"
        " coalesce(array_agg(l.display_name ORDER BY l.display_name)"
        "          FILTER (WHERE l.id IS NOT NULL), '{}') AS labels"
        " FROM keys k LEFT JOIN key_labels kl ON kl.key_id = k.id"
        " LEFT JOIN entities l ON l.id = kl.label_id"
        " LEFT JOIN entities d ON d.id = k.default_label_id"
        " LEFT JOIN entities p ON p.id = k.person_id"
        " GROUP BY k.id, k.public_key, d.display_name, p.display_name ORDER BY k.name"
    ).fetchall()
    return [dict(r) for r in rows]


def set_key_role(conn: psycopg.Connection, name: str, role: str) -> None:
    """Change the role of a key. The new role is live at the next call.

    A key of the kind agent can never get the role admin (the key-kind plan, part 1).
    """
    if role not in ("member", "admin"):
        raise invalid("The role must be member or admin.")
    row = conn.execute("SELECT id, kind, role FROM keys WHERE name = %s", (name,)).fetchone()
    if row is None:
        raise invalid(f"No key named '{name}'.")
    if role == "admin" and row["kind"] == "agent":
        raise invalid(
            f"The key '{name}' has the kind agent, and a key of the kind agent cannot get"
            " the role admin. Change the kind of the key to person first, or give it"
            " the role member."
        )
    conn.execute("UPDATE keys SET role = %s WHERE id = %s", (role, row["id"]))


def set_key_kind(conn: psycopg.Connection, name: str, kind: str) -> None:
    """Change the kind of a key. A key with the role admin stays a key of the kind person."""
    if kind not in ("person", "agent"):
        raise invalid("The kind must be person or agent.")
    row = conn.execute(
        "SELECT id, kind, role, active FROM keys WHERE name = %s", (name,)
    ).fetchone()
    if row is None:
        raise invalid(f"No key named '{name}'.")
    if kind == "agent" and row["role"] == "admin":
        raise invalid(
            f"The key '{name}' has the role admin, and a key of the kind agent cannot have"
            " it. Change the role of the key to member first, or keep the kind person."
        )
    # A change that makes one more active agent key holds the limit (part 3 of the
    # open-source release plan). A key that is already an active agent key stays.
    if kind == "agent" and row["active"] and row["kind"] != "agent":
        licensing.enforce_new_agent_key(conn)
    conn.execute("UPDATE keys SET kind = %s WHERE id = %s", (kind, row["id"]))


def set_key_person(
    conn: psycopg.Connection, name: str, person_id: str | None
) -> tuple[str, str | None, str | None]:
    """Set or clear the person of a key (the key-kind plan, part 2).

    For a key of the kind person, the person holds the key. For a key of the kind agent,
    the person is the owner, the person for whom the bot acts by default. Return the ID
    of the key, and the name of the person before and after the change, so the caller
    can write the audit row.
    """
    row = conn.execute("SELECT id, person_id FROM keys WHERE name = %s", (name,)).fetchone()
    if row is None:
        raise invalid(f"No key named '{name}'.")
    old_name = _person_name(conn, row["person_id"])
    if person_id is None:
        conn.execute("UPDATE keys SET person_id = NULL WHERE id = %s", (row["id"],))
        return str(row["id"]), old_name, None
    try:
        uid = uuid.UUID(person_id)
    except ValueError, TypeError:
        raise invalid(f"The person ID '{person_id}' is not an ID.") from None
    person = conn.execute(
        "SELECT id, display_name FROM entities WHERE id = %s AND type = 'person'", (uid,)
    ).fetchone()
    if person is None:
        raise invalid(f"No person with the ID '{person_id}'.")
    conn.execute("UPDATE keys SET person_id = %s WHERE id = %s", (person["id"], row["id"]))
    return str(row["id"]), old_name, person["display_name"]


def _person_name(conn: psycopg.Connection, person_id) -> str | None:
    if person_id is None:
        return None
    row = conn.execute("SELECT display_name FROM entities WHERE id = %s", (person_id,)).fetchone()
    return row["display_name"] if row else None


def set_key_requester_key(
    conn: psycopg.Connection, name: str, public_key: str | None
) -> tuple[str, str | None, str | None]:
    """Set or clear the public key of the key (the key-kind plan, part 3).

    The public key is the public half of the Ed25519 pair the bot uses to sign the
    requester. The store keeps only the public key, so it cannot sign one itself.
    A new key replaces the old one, so a key rotation needs only this change.
    Return the ID of the key and the fingerprint of the public key before and after
    the change, so the caller can write the audit row.
    """
    row = conn.execute("SELECT id, public_key FROM keys WHERE name = %s", (name,)).fetchone()
    if row is None:
        raise invalid(f"No key named '{name}'.")
    old_fingerprint = _public_key_fingerprint(row["public_key"])
    if public_key is None:
        conn.execute("UPDATE keys SET public_key = NULL WHERE id = %s", (row["id"],))
        return str(row["id"]), old_fingerprint, None
    key_bytes = _ed25519_public_key(public_key)
    conn.execute("UPDATE keys SET public_key = %s WHERE id = %s", (public_key, row["id"]))
    return str(row["id"]), old_fingerprint, _public_key_fingerprint(key_bytes)


def _ed25519_public_key(public_key: str) -> bytes:
    """The raw 32-byte Ed25519 public key, or invalid. The value is the base64 of
    the raw key, as the key pair script of the plugin prints it."""
    try:
        key_bytes = base64.b64decode(public_key)
        Ed25519PublicKey.from_public_bytes(key_bytes)
    except Exception:
        raise invalid("The public key is not an Ed25519 public key.") from None
    return key_bytes


def _public_key_fingerprint(value) -> str | None:
    """The fingerprint of a stored public key, as the audit row shows it. A value
    that does not decode is no key, and it shows no fingerprint."""
    if value is None:
        return None
    return requester.fingerprint(value)


def disable_key(conn: psycopg.Connection, name: str) -> None:
    row = conn.execute("UPDATE keys SET active = false WHERE name = %s RETURNING id", (name,))
    if row.fetchone() is None:
        raise invalid(f"No key named '{name}'.")


def grant_labels(conn: psycopg.Connection, name: str, labels: list[str]) -> None:
    key = conn.execute("SELECT id FROM keys WHERE name = %s", (name,)).fetchone()
    if key is None:
        raise invalid(f"No key named '{name}'.")
    for label_id in _resolve_labels(conn, labels).values():
        conn.execute(
            "INSERT INTO key_labels (key_id, label_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (key["id"], label_id),
        )


def enable_key(conn: psycopg.Connection, name: str) -> None:
    row = conn.execute("SELECT id, kind, active FROM keys WHERE name = %s", (name,)).fetchone()
    if row is None:
        raise invalid(f"No key named '{name}'.")
    # Enabling a disabled agent key makes one more active agent key, and it holds the
    # limit (part 3 of the open-source release plan). A key that is active stays.
    if row["kind"] == "agent" and not row["active"]:
        licensing.enforce_new_agent_key(conn)
    conn.execute("UPDATE keys SET active = true WHERE name = %s", (name,))


def set_default_label(conn: psycopg.Connection, name: str, label_name: str) -> None:
    """Change the default label of a key. The key must hold the label."""
    key = conn.execute("SELECT id FROM keys WHERE name = %s", (name,)).fetchone()
    if key is None:
        raise invalid(f"No key named '{name}'.")
    label_id = _label_id(conn, label_name)
    if label_id is None:
        raise invalid(f"The label '{label_name}' does not exist. Make it with `labels add`.")
    row = conn.execute(
        "SELECT 1 FROM key_labels WHERE key_id = %s AND label_id = %s", (key["id"], label_id)
    ).fetchone()
    if row is None:
        raise invalid(
            f"The key '{name}' does not hold the label '{label_name}'. Grant the label to "
            "the key first, and set it as the default label again."
        )
    conn.execute("UPDATE keys SET default_label_id = %s WHERE id = %s", (label_id, key["id"]))


def clear_default_label(conn: psycopg.Connection, name: str) -> None:
    """Clear the default label of a key. Only a key that reads may hold no default label."""
    row = conn.execute("SELECT id, access FROM keys WHERE name = %s", (name,)).fetchone()
    if row is None:
        raise invalid(f"No key named '{name}'.")
    if row["access"] == "write":
        raise invalid(
            f"A key that writes needs a default label. Set the default label of the key "
            f"'{name}' to one of its labels, or change the access of the key to read."
        )
    conn.execute("UPDATE keys SET default_label_id = NULL WHERE id = %s", (row["id"],))


def revoke_labels(conn: psycopg.Connection, name: str, labels: list[str]) -> None:
    """Remove labels from a key. The store refuses the call when the key would hold none left.

    The store also refuses the default label of a key, because a write key needs it for the new
    entities it makes. The error names the fix: change the default label first, with the
    command `kenweave keys default` or the control on the key page of the web app.
    """
    key = conn.execute("SELECT id, default_label_id FROM keys WHERE name = %s", (name,)).fetchone()
    if key is None:
        raise invalid(f"No key named '{name}'.")
    resolved = _resolve_labels(conn, labels)
    default_id = key["default_label_id"]
    if default_id is not None:
        for label_name, label_id in resolved.items():
            if label_id == str(default_id):
                raise invalid(
                    f"The label '{label_name}' is the default label of the key '{name}'. "
                    f"Change the default label first, with the command "
                    f"'kenweave keys default --name {name} --label <label>' or the control on "
                    "the key page of the web app, and revoke the label again."
                )
    wanted = set(resolved.values())
    current = {
        str(row["label_id"])
        for row in conn.execute("SELECT label_id FROM key_labels WHERE key_id = %s", (key["id"],))
    }
    if current <= wanted:
        raise invalid("The key would hold no label. Grant a label before you revoke these.")
    for label_id in current & wanted:
        conn.execute(
            "DELETE FROM key_labels WHERE key_id = %s AND label_id = %s", (key["id"], label_id)
        )


def label_entities(conn: psycopg.Connection, name: str) -> list[dict]:
    """The entities of one label: people, places, households, projects and events."""
    label_id = _label_id(conn, name)
    if label_id is None:
        raise invalid(f"The label '{name}' does not exist. See `labels list`.")
    rows = conn.execute(
        "SELECT case when e.type = 'place' AND e.properties->>'category' = 'household'"
        "        then 'household' else e.type end AS type, e.id, e.display_name AS name,"
        " coalesce((SELECT array_agg(l.display_name ORDER BY l.display_name)"
        "           FROM entity_labels el2 JOIN entities l ON l.id = el2.label_id"
        "           WHERE el2.entity_id = e.id), '{}') AS labels"
        " FROM entity_labels el JOIN entities e ON e.id = el.entity_id"
        " WHERE el.label_id = %s AND e.type IN ('person', 'place', 'event', 'project')"
        " ORDER BY e.type, lower(e.display_name), e.id",
        (label_id,),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["id"] = str(d["id"])
        out.append(d)
    return out


def set_entity_labels(conn: psycopg.Connection, entity_id: str, labels: list[str]) -> None:
    """Replace the full label list of one entity. The entity may be any type, also a note."""
    wanted = _resolve_labels(conn, labels)
    if not wanted:
        raise invalid("The entity needs at least one label.")
    try:
        uid = uuid.UUID(entity_id)
    except ValueError, TypeError:
        raise invalid("No entity with this ID. The ID comes from `labels entities`.") from None
    row = conn.execute("SELECT id, type FROM entities WHERE id = %s", (uid,)).fetchone()
    if row is None:
        raise invalid("No entity with this ID. The ID comes from `labels entities`.")
    conn.execute("DELETE FROM entity_labels WHERE entity_id = %s", (uid,))
    for label_id in wanted.values():
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)", (uid, label_id)
        )


def audit_write(
    conn: psycopg.Connection,
    key_id: str | None,
    tool: str,
    action: str,
    target_type: str,
    target_id: str,
    old: dict | None = None,
    new: dict | None = None,
) -> None:
    """The audit row of one write. The web writes with the web key; the operator writes
    with no key, so the key_id of an operator row is NULL (migration 0017).

    The target is the ID of the key or the entity. The name of the target goes in the values.
    """

    def dumps(obj):
        return json.dumps(obj, default=str)

    conn.execute(
        "INSERT INTO audit_log (key_id, tool, action, target_type, target_id, old_values,"
        " new_values) VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (
            key_id,
            tool,
            action,
            target_type,
            target_id,
            Jsonb(old, dumps=dumps) if old is not None else None,
            Jsonb(new, dumps=dumps) if new is not None else None,
        ),
    )
