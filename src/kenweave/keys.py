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

from . import licensing, members, requester, users
from .errors import invalid
from .scope import FIELD_GROUPS, hash_key


def add_label(conn: psycopg.Connection, name: str, user_id: str | None = None) -> str:
    """Make a private label for a user. Return the label ID.

    The label name is unique for each owner, in a lower-case compare (multi-user
    plan, part 2). Two users can each have a private `work` label. The user resolves
    like the option `--user`: the one given, else the one user of the install.
    """
    name = name.strip()
    if not name:
        raise invalid("The label name is empty.")
    if user_id is None:
        # The one user of the install, as the option --user is optional then
        # (multi-user plan, part 1).
        user_id = users.resolve_user(conn, None)
    if _label_id_ci(conn, name, user_id) is not None:
        raise invalid(f"The label '{name}' exists.")
    row = conn.execute(
        "INSERT INTO entities (type, display_name) VALUES ('label', %s) RETURNING id", (name,)
    ).fetchone()
    assert row is not None
    conn.execute(
        "INSERT INTO label_access (label_id, kind, owner_id) VALUES (%s, 'private', %s)",
        (row["id"], user_id),
    )
    # Each label that a user makes goes to the web key of that user in the same
    # transaction (step 2): the web key keeps the labels that the user can
    # use. Change 3 of step 3: the web key gets write access with its first label.
    # A grant by hand stays refused: the key commands refuse the web key.
    members.grant_to_web_key(conn, user_id, str(row["id"]))
    return str(row["id"])


def _label_id(conn: psycopg.Connection, name: str, user_id: str) -> str | None:
    """The label ID of a name, among the labels the user can use. Exact compare.

    The usable labels are the private labels the user owns and the shared labels
    where the user is an active member (members.usable_label_ids), so a name
    resolves inside the scope of one user (the build plan, step 3).
    """
    row = conn.execute(
        "SELECT id FROM entities WHERE type = 'label' AND display_name = %s"
        " AND id = ANY(%s::uuid[])",
        (name, members.usable_label_ids(conn, user_id)),
    ).fetchone()
    return str(row["id"]) if row else None


def _label_id_ci(conn: psycopg.Connection, name: str, user_id: str) -> str | None:
    """The label ID of a name, among the labels the user can use, in a lower-case
    compare. The uniqueness check of `labels add` and `labels rename` uses it, so a
    new private label is refused with the name of a shared label the user is a member
    of (the build plan, step 3)."""
    row = conn.execute(
        "SELECT id FROM entities WHERE type = 'label' AND lower(display_name) = lower(%s)"
        " AND id = ANY(%s::uuid[])",
        (name, members.usable_label_ids(conn, user_id)),
    ).fetchone()
    return str(row["id"]) if row else None


def _find_label(conn: psycopg.Connection, name: str, user_id: str | None) -> str | None:
    """The label ID of a name for a CLI command. The user given narrows the search to
    the labels of the user. Without the user the name must be unique in the install:
    key names and label names are unique for each user only (migration 0030)."""
    if user_id is not None:
        return _label_id(conn, name, user_id)
    rows = conn.execute(
        "SELECT id FROM entities WHERE type = 'label' AND display_name = %s", (name,)
    ).fetchall()
    if len(rows) > 1:
        raise invalid("More than one label has this name. Give --user <login> to name the user.")
    return str(rows[0]["id"]) if rows else None


def rename_label(conn: psycopg.Connection, old: str, new: str, user_id: str | None = None) -> None:
    """Give a label a new name. The people and the keys keep the label: they link to its ID.

    The old name resolves like `--user`: the labels of the user given, else the name
    must be unique in the install. The new name is unique for each owner, in a
    lower-case compare (multi-user plan, part 2). A shared label also refuses the
    rename when an active member holds a private label with the new name, in the
    same compare (the review of PR 169, bug 3).

    The term of the label scheme follows the label by its ID link
    (vocabulary_label_terms, migration 0032): the term and its English label get the
    new name, in the same transaction. A term without a link stays, because with two
    labels of one name a rename of one must not take the term from the other. The
    definition and the other labels of the term stay. Change them on the Vocabulary
    page.
    """
    old, new = old.strip(), new.strip()
    if not new:
        raise invalid("The new label name is empty.")
    label_id = _find_label(conn, old, user_id)
    if label_id is None:
        raise invalid(f"The label '{old}' does not exist. See `labels list`.")
    access = conn.execute(
        "SELECT kind, owner_id FROM label_access WHERE label_id = %s", (label_id,)
    ).fetchone()
    if access is not None and access["kind"] == "shared":
        # The name of a shared label is unique in the install (the build plan, step 3).
        if members.shared_name_taken(conn, new, label_id):
            raise invalid(f"The shared label '{new}' exists.")
        # The review of PR 169, bug 3: an active member that holds a private label
        # with the new name would resolve two labels alike. Only the CLI renames a
        # label and it runs as the operator, so the error can name the member.
        member = conn.execute(
            "SELECT u.login_name, e.display_name AS label_name"
            " FROM label_members lm JOIN users u ON u.id = lm.user_id"
            " JOIN label_access pla ON pla.owner_id = lm.user_id AND pla.kind = 'private'"
            " JOIN entities e ON e.id = pla.label_id AND e.type = 'label'"
            " WHERE lm.label_id = %s AND lm.ended_at IS NULL"
            " AND lower(e.display_name) = lower(%s)"
            " ORDER BY u.login_name LIMIT 1",
            (label_id, new),
        ).fetchone()
        if member is not None:
            raise invalid(
                f"The member '{member['login_name']}' has a label '{member['label_name']}'."
                " Choose another name."
            )
    elif (
        access is not None
        and access["owner_id"] is not None
        and _label_id_ci(conn, new, str(access["owner_id"])) is not None
    ):
        raise invalid(f"The label '{new}' exists.")
    taken = conn.execute(
        "SELECT t.id FROM vocabulary_terms t"
        " JOIN vocabulary_schemes s ON s.id = t.scheme_id AND s.code = 'label'"
        " WHERE t.code = %s",
        (new,),
    ).fetchone()
    if taken is not None:
        raise invalid(f"The label list of the vocabulary has a word '{new}'. Choose another name.")
    # The sync follows the ID link, not the name (step 3): a term without a link
    # stays, so a rename of one of two labels of one name never takes the term of
    # the other.
    term = conn.execute(
        "SELECT t.id FROM vocabulary_label_terms vlt"
        " JOIN vocabulary_terms t ON t.id = vlt.term_id"
        " WHERE vlt.label_id = %s",
        (label_id,),
    ).fetchone()
    conn.execute("UPDATE entities SET display_name = %s WHERE id = %s", (new, label_id))
    if term is not None:
        conn.execute("UPDATE vocabulary_terms SET code = %s WHERE id = %s", (new, term["id"]))
        conn.execute(
            "UPDATE vocabulary_term_labels SET label = %s"
            " WHERE term_id = %s AND language = 'en' AND label = %s",
            (new, term["id"], old),
        )


def list_labels(conn: psycopg.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT display_name FROM entities WHERE type = 'label' ORDER BY display_name"
    ).fetchall()
    return [r["display_name"] for r in rows]


def _user_label_names(conn: psycopg.Connection, user_id: str) -> list[str]:
    """The label names the user can use, in name order. The `all` of `keys add`
    resolves to these names: the private labels the user owns and the shared labels
    where the user is a member (members.usable_label_ids)."""
    rows = conn.execute(
        "SELECT display_name FROM entities WHERE type = 'label' AND id = ANY(%s::uuid[])"
        " ORDER BY display_name",
        (members.usable_label_ids(conn, user_id),),
    ).fetchall()
    return [r["display_name"] for r in rows]


def _resolve_labels(conn: psycopg.Connection, names: list[str], user_id: str) -> dict[str, str]:
    """Return the IDs by name, among the labels of the user. `all` means every label
    of the user."""
    if names == ["all"]:
        names = _user_label_names(conn, user_id)
    found = {}
    for name in names:
        label_id = _label_id(conn, name, user_id)
        if label_id is None:
            raise invalid(f"The label '{name}' does not exist. Make it with `labels add`.")
        found[name] = label_id
    return found


def _resolve_flex(
    conn: psycopg.Connection, names: list[str], user_id: str | None
) -> dict[str, str]:
    """Return the IDs by name for a CLI command. The user given narrows the search to
    the labels of the user; without it each name must be unique in the install."""
    found = {}
    for name in names:
        label_id = _find_label(conn, name, user_id)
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
    kind: str = "agent",
    user_id: str | None = None,
) -> str:
    """Make a key for a user. Return the key text. This is the only time that the text exists.

    The key belongs to one user (migration 0030). The role lives on the user: the
    column keys.role takes its default, and the code does not read it. A key of the
    kind `agent` gets the role member in its scope, whatever the role of the user is
    (multi-user plan, part 1): an agent key never opens an admin page. The kind says
    who uses the key: a person holds their own key, and an agent (a bot) acts for a
    person. The default is `agent`, because a person key is the exception. The time
    of the value goes into keys.value_set_at (migration 0033).
    """
    if access not in ("read", "write"):
        raise invalid("The access must be read or write.")
    if kind not in ("person", "agent"):
        raise invalid("The kind must be person or agent.")
    if user_id is None:
        # The one user of the install, as the option --user is optional then
        # (multi-user plan, part 1).
        user_id = users.resolve_user(conn, None)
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
    label_ids = _resolve_labels(conn, labels, user_id)
    if not label_ids:
        raise invalid("A key needs at least one label. The user has no label yet.")
    default_id = None
    if default_label:
        default_id = label_ids.get(default_label)
        if default_id is None:
            raise invalid("The default label must be one of the labels of the key.")
    if conn.execute(
        "SELECT 1 FROM keys WHERE name = %s AND user_id = %s", (name, user_id)
    ).fetchone():
        # The key name is unique for each user, not for the whole install (0030).
        raise invalid(f"A key named '{name}' exists.")
    key = "ps_" + secrets.token_urlsafe(32)
    row = conn.execute(
        "INSERT INTO keys (name, key_hash, access, kind, default_label_id, fields, user_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (name, hash_key(key), access, kind, default_id, sorted(set(fields)), user_id),
    ).fetchone()
    assert row is not None
    for label_id in label_ids.values():
        conn.execute(
            "INSERT INTO key_labels (key_id, label_id) VALUES (%s, %s)", (row["id"], label_id)
        )
    return key


def list_keys(conn: psycopg.Connection) -> list[dict]:
    """Return the keys without the key text and without the hash, with the user of
    each key (migration 0030). The code reads the role of the user, not keys.role."""
    rows = conn.execute(
        "SELECT k.id, k.name, k.access, k.kind, k.active, k.person_id, k.public_key,"
        " k.fields, k.is_web_key, k.default_lost, k.disabled_by_admin,"
        " u.id AS user_id, u.login_name AS user,"
        " d.display_name AS default_label, p.display_name AS person,"
        " coalesce(array_agg(l.display_name ORDER BY l.display_name)"
        "          FILTER (WHERE l.id IS NOT NULL), '{}') AS labels"
        " FROM keys k JOIN users u ON u.id = k.user_id"
        " LEFT JOIN key_labels kl ON kl.key_id = k.id"
        " LEFT JOIN entities l ON l.id = kl.label_id"
        " LEFT JOIN entities d ON d.id = k.default_label_id"
        " LEFT JOIN entities p ON p.id = k.person_id"
        " GROUP BY k.id, u.id, u.login_name, d.display_name, p.display_name"
        " ORDER BY k.name, u.login_name"
    ).fetchall()
    return [dict(r) for r in rows]


def _key_row(conn: psycopg.Connection, name: str, user_id: str | None) -> dict:
    """The row of a key by name. The user given narrows the search. Without it the
    name must be unique in the install: key names are unique for each user only
    (migration 0030). The error names the fix, as the other CLI errors do."""
    columns = (
        "SELECT k.id, k.name, k.user_id, k.kind, k.active, k.access,"
        " k.default_label_id, k.default_lost, k.person_id, k.public_key, k.is_web_key,"
        " k.disabled_by_admin,"
        " u.login_name"
        " FROM keys k JOIN users u ON u.id = k.user_id"
    )
    if user_id is not None:
        row = conn.execute(
            columns + " WHERE k.name = %s AND k.user_id = %s", (name, user_id)
        ).fetchone()
        if row is None:
            raise invalid(f"No key named '{name}'.")
        return row
    rows = conn.execute(columns + " WHERE k.name = %s", (name,)).fetchall()
    if not rows:
        raise invalid(f"No key named '{name}'.")
    if len(rows) > 1:
        raise invalid("More than one key has this name. Give --user <login> to name the user.")
    return rows[0]


def _refuse_web_key(row: dict, verb: str) -> None:
    """The store manages the web key of a user (step 2): a session acts
    through it, and a manual change would break what the sessions see. The errors
    for disable and enable name the fix: `users disable` and `users enable`
    (2026-12-15)."""
    if not row["is_web_key"]:
        return
    login = row["login_name"]
    if verb == "disable":
        raise invalid(
            f"The store manages the web key of the user '{login}'. "
            f"Stop the user with `kenweave users disable {login}`."
        )
    if verb == "enable":
        raise invalid(
            f"The store manages the web key of the user '{login}'. "
            f"Start the user with `kenweave users enable {login}`."
        )
    raise invalid(f"The store manages the web key of the user '{login}'. It has no manual change.")


def set_key_kind(
    conn: psycopg.Connection, name: str, kind: str, user_id: str | None = None
) -> None:
    """Change the kind of a key. The rule that an agent key never opens an admin page
    lives in the scope (migration 0030): a key of the kind agent gets the role member,
    whatever the role of the user is. The database holds the old rule as the check
    keys_agent_never_admin, and it stays as it is."""
    if kind not in ("person", "agent"):
        raise invalid("The kind must be person or agent.")
    row = _key_row(conn, name, user_id)
    _refuse_web_key(row, "kind")
    # A change that makes one more active agent key holds the limit (part 3 of the
    # open-source release plan). A key that is already an active agent key stays.
    if kind == "agent" and row["active"] and row["kind"] != "agent":
        licensing.enforce_new_agent_key(conn)
    conn.execute("UPDATE keys SET kind = %s WHERE id = %s", (kind, row["id"]))


def set_key_person(
    conn: psycopg.Connection,
    name: str,
    person_id: str | None,
    user_id: str | None = None,
) -> tuple[str, str | None, str | None]:
    """Set or clear the person of a key (the key-kind plan, part 2).

    For a key of the kind person, the person holds the key. For a key of the kind agent,
    the person is the owner, the person for whom the bot acts by default. Return the ID
    of the key, and the name of the person before and after the change, so the caller
    can write the audit row.
    """
    row = _key_row(conn, name, user_id)
    _refuse_web_key(row, "person")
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
    conn: psycopg.Connection,
    name: str,
    public_key: str | None,
    user_id: str | None = None,
) -> tuple[str, str | None, str | None]:
    """Set or clear the public key of the key (the key-kind plan, part 3).

    The public key is the public half of the Ed25519 pair the bot uses to sign the
    requester. The store keeps only the public key, so it cannot sign one itself.
    A new key replaces the old one, so a key rotation needs only this change.
    Return the ID of the key and the fingerprint of the public key before and after
    the change, so the caller can write the audit row.
    """
    row = _key_row(conn, name, user_id)
    _refuse_web_key(row, "requester-key")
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


def disable_key(
    conn: psycopg.Connection, name: str, user_id: str | None = None, by_admin: bool = False
) -> None:
    """Stop a key: the old value fails at once.

    A disable by an admin of the install marks the key (the review of PR 173,
    2026-12-16): the value of a leaked key must not work again, so the owner
    cannot enable a marked key. The owner makes a new value (rotate_key), which
    clears the mark, or asks an admin to enable the key. A disable by the owner
    sets no mark, and the mark of an earlier admin disable stays until a new
    value or an admin enable clears it.
    """
    row = _key_row(conn, name, user_id)
    _refuse_web_key(row, "disable")
    if by_admin:
        conn.execute(
            "UPDATE keys SET active = false, disabled_by_admin = true WHERE id = %s",
            (row["id"],),
        )
    else:
        conn.execute("UPDATE keys SET active = false WHERE id = %s", (row["id"],))


def grant_labels(
    conn: psycopg.Connection, name: str, labels: list[str], user_id: str | None = None
) -> None:
    row = _key_row(conn, name, user_id)
    _refuse_web_key(row, "grant")
    # The labels resolve among the labels of the user of the key (migration 0030).
    for label_id in _resolve_labels(conn, labels, str(row["user_id"])).values():
        conn.execute(
            "INSERT INTO key_labels (key_id, label_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (row["id"], label_id),
        )


def enable_key(
    conn: psycopg.Connection, name: str, user_id: str | None = None, by_admin: bool = False
) -> None:
    """Make a disabled key active again.

    The enable clears the mark of an admin disable (the review of PR 173). The
    owner cannot enable a marked key: the value of a leaked key must not work
    again, so the owner makes a new value (rotate_key), or an admin enables the
    key.
    """
    row = _key_row(conn, name, user_id)
    _refuse_web_key(row, "enable")
    if row["disabled_by_admin"] and not by_admin:
        raise invalid(
            "An admin of the install disabled this key. Make a new value, "
            "or ask an admin of the install to enable it."
        )
    # Enabling a disabled agent key makes one more active agent key, and it holds the
    # limit (part 3 of the open-source release plan). A key that is active stays.
    if row["kind"] == "agent" and not row["active"]:
        licensing.enforce_new_agent_key(conn)
    conn.execute(
        "UPDATE keys SET active = true, disabled_by_admin = false WHERE id = %s", (row["id"],)
    )


def rotate_key(conn: psycopg.Connection, name: str, user_id: str | None = None) -> str:
    """Give a key a new value. Return the key text; this is the only time it exists.

    The name, the labels, the default label, the field groups, the person and the
    requester key stay. The old value fails at once, because the store keeps only
    the hash of the new value. A new value clears the mark of an admin disable
    (the review of PR 173, 2026-12-16): the key stays disabled when an admin
    disabled it, and the owner enables it after the new value. The web key has no
    value of its own: the store manages it (step 2).
    """
    row = _key_row(conn, name, user_id)
    _refuse_web_key(row, "rotate")
    key = "ps_" + secrets.token_urlsafe(32)
    conn.execute(
        "UPDATE keys SET key_hash = %s, disabled_by_admin = false, value_set_at = now()"
        " WHERE id = %s",
        (hash_key(key), row["id"]),
    )
    return key


def set_default_label(
    conn: psycopg.Connection, name: str, label_name: str, user_id: str | None = None
) -> None:
    """Change the default label of a key. The key must hold the label."""
    row = _key_row(conn, name, user_id)
    _refuse_web_key(row, "default")
    label_id = _label_id(conn, label_name, str(row["user_id"]))
    if label_id is None:
        raise invalid(f"The label '{label_name}' does not exist. Make it with `labels add`.")
    held = conn.execute(
        "SELECT 1 FROM key_labels WHERE key_id = %s AND label_id = %s", (row["id"], label_id)
    ).fetchone()
    if held is None:
        raise invalid(
            f"The key '{name}' does not hold the label '{label_name}'. Grant the label to "
            "the key first, and set it as the default label again."
        )
    if row["default_lost"]:
        # Proposal 3 of the build plan: the key lost its default label because a
        # membership ended. A new default label gives the write access back.
        conn.execute(
            "UPDATE keys SET default_label_id = %s, access = 'write', default_lost = false"
            " WHERE id = %s",
            (label_id, row["id"]),
        )
    else:
        conn.execute("UPDATE keys SET default_label_id = %s WHERE id = %s", (label_id, row["id"]))


def clear_default_label(conn: psycopg.Connection, name: str, user_id: str | None = None) -> None:
    """Clear the default label of a key. Only a key that reads may hold no default label."""
    row = _key_row(conn, name, user_id)
    _refuse_web_key(row, "default")
    if row["access"] == "write":
        raise invalid(
            f"A key that writes needs a default label. Set the default label of the key "
            f"'{name}' to one of its labels, or change the access of the key to read."
        )
    conn.execute("UPDATE keys SET default_label_id = NULL WHERE id = %s", (row["id"],))


def set_key_options(
    conn: psycopg.Connection,
    name: str,
    access: str | None = None,
    fields: list[str] | None = None,
    user_id: str | None = None,
) -> None:
    """Change the access and the field groups of a key (the build of step 4).

    The access stays read or write; a key that writes needs a default label, as
    the check of 0001 and `add_key` say. The field groups take the names of the
    fixed list FIELD_GROUPS, or `all` for every group; an empty list holds no
    group. Give at least one of the two. The web key stays: the store manages
    it. The caller writes the audit row with the old and new values.
    """
    row = _key_row(conn, name, user_id)
    _refuse_web_key(row, "options")
    if access is None and fields is None:
        raise invalid("Give the access or the field groups of the key.")
    if access is not None:
        if access not in ("read", "write"):
            raise invalid("The access must be read or write.")
        if access == "write" and row["default_label_id"] is None:
            raise invalid(
                "A key with write access needs a default label. Set the default label of "
                f"the key '{name}' first, or keep the access read."
            )
    if fields is not None:
        if fields == ["all"]:
            fields = sorted(FIELD_GROUPS)
        unknown = set(fields) - FIELD_GROUPS
        if unknown:
            raise invalid(f"Unknown field groups: {', '.join(sorted(unknown))}.")
    groups = sorted(set(fields)) if fields is not None else None
    if access is not None and groups is not None:
        conn.execute(
            "UPDATE keys SET access = %s, fields = %s WHERE id = %s",
            (access, groups, row["id"]),
        )
    elif access is not None:
        conn.execute("UPDATE keys SET access = %s WHERE id = %s", (access, row["id"]))
    else:
        conn.execute("UPDATE keys SET fields = %s WHERE id = %s", (groups, row["id"]))


def revoke_labels(
    conn: psycopg.Connection, name: str, labels: list[str], user_id: str | None = None
) -> None:
    """Remove labels from a key. The store refuses the call when the key would hold none left.

    The store also refuses the default label of a key, because a write key needs it for the new
    entities it makes. The error names the fix: change the default label first, with the
    command `kenweave keys default` or the control on the key page of the web app.
    """
    row = _key_row(conn, name, user_id)
    _refuse_web_key(row, "revoke")
    resolved = _resolve_labels(conn, labels, str(row["user_id"]))
    default_id = row["default_label_id"]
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
        str(r["label_id"])
        for r in conn.execute("SELECT label_id FROM key_labels WHERE key_id = %s", (row["id"],))
    }
    if current <= wanted:
        raise invalid("The key would hold no label. Grant a label before you revoke these.")
    for label_id in current & wanted:
        conn.execute(
            "DELETE FROM key_labels WHERE key_id = %s AND label_id = %s", (row["id"], label_id)
        )


def label_entities(conn: psycopg.Connection, name: str, user_id: str | None = None) -> list[dict]:
    """The entities of one label: people, places, households, projects and events."""
    label_id = _find_label(conn, name, user_id)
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


def set_entity_labels(
    conn: psycopg.Connection, entity_id: str, labels: list[str], user_id: str | None = None
) -> None:
    """Replace the full label list of one entity. The entity may be any type, also a note.

    The label names resolve like `--user`: the labels of the user given, else each
    name must be unique in the install (migration 0030).
    """
    wanted = _resolve_flex(conn, labels, user_id)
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

    The row gets the user of the key (migration 0030): the store reads it from the key.
    An operator row has no key and no user.

    The target is the ID of the key or the entity. The name of the target goes in the values.
    """

    def dumps(obj):
        return json.dumps(obj, default=str)

    user_id = None
    if key_id is not None:
        row = conn.execute("SELECT user_id FROM keys WHERE id = %s", (key_id,)).fetchone()
        user_id = str(row["user_id"]) if row else None
    conn.execute(
        "INSERT INTO audit_log (key_id, user_id, tool, action, target_type, target_id,"
        " old_values, new_values) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (
            key_id,
            user_id,
            tool,
            action,
            target_type,
            target_id,
            Jsonb(old, dumps=dumps) if old is not None else None,
            Jsonb(new, dumps=dumps) if new is not None else None,
        ),
    )
