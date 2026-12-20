"""The users of the install (docs/plans/multi-user-plan.md, part 1).

A user is a human who owns keys and holds a role: `admin` or `member`. The role lives
on the user (migration 0030); the column keys.role stays until a later migration drops
it. The operator of the CLI is not a user and has no scope, as the key commands do.
The password hash stays empty in this step: the login of step 2 fills it.

These functions run with a plain database connection and no scope. They write no audit
rows, as the key and label commands do: the audit log has no target type for a user.

The user limit of the license applies to `add_user` and `enable_user` (step 7 of the
multi-user plan): a new user and a user that becomes active again need the room of the
license. No existing user stops when a license ends.
"""

import secrets
import uuid

import psycopg

from . import licensing
from .errors import invalid
from .scope import FIELD_GROUPS, Scope, hash_key


def add_user(
    conn: psycopg.Connection,
    login: str,
    full_name: str | None = None,
    role: str = "member",
    person_id: str | None = None,
) -> str:
    """Make a user. Return the ID. The login is lower case and unique.

    The user limit applies (step 7): the store refuses a user above the limit of the
    free core or of the license. The check runs first, with the advisory lock of the
    limit, so two adds at the same moment cannot both pass it.

    The user adopts each label without a `label_access` row, as a private label: a
    store with labels but no keys gets no user in the backfill, and the first user
    made later takes the labels of the store (multi-user plan, step 1).
    """
    licensing.enforce_new_user(conn)
    login = (login or "").strip().lower()
    if not login:
        raise invalid("The login name is empty.")
    if role not in ("member", "admin"):
        raise invalid("The role must be member or admin.")
    if conn.execute("SELECT 1 FROM users WHERE login_name = %s", (login,)).fetchone():
        raise invalid(f"The login name '{login}' exists. See `users list`.")
    person = None
    if person_id is not None:
        try:
            uid = uuid.UUID(person_id)
        except ValueError, TypeError:
            raise invalid(f"The person ID '{person_id}' is not an ID.") from None
        row = conn.execute(
            "SELECT id FROM entities WHERE id = %s AND type = 'person'", (uid,)
        ).fetchone()
        if row is None:
            raise invalid(f"No person with the ID '{person_id}'.")
        person = str(row["id"])
    row = conn.execute(
        "INSERT INTO users (login_name, full_name, role, person_id)"
        " VALUES (%s, %s, %s, %s) RETURNING id",
        (login, full_name, role, person),
    ).fetchone()
    assert row is not None
    user_id = str(row["id"])
    adopt_labels(conn, user_id)
    make_web_key(conn, user_id)
    return user_id


def make_web_key(conn: psycopg.Connection, user_id: str) -> str | None:
    """The hidden web key of a user (multi-user plan, part 3). Return the ID of the
    web key, or None when the user already has one.

    A session acts through this key: the kind person, no value (its hash is random
    and no client can send it), and the mark is_web_key. authenticate() never
    returns it for an MCP call.

    The key copies four things from the oldest key of the kind person of the user:
    the labels, the field groups, the access and the default label. The users of
    decision F of step 1 own no label, but their person keys hold labels of the
    admin user. The copy keeps those labels (the label rules do not change in
    this step).

    Without a person key the web key gets all labels that the user owns, all field
    groups and write access, with the first label in alphabetical order as the
    default label. A user without a label gets read access and no default label:
    the write-key check of 0001 stays, and step 3 gives write access with the first
    label (2026-12-15).
    """
    exists = conn.execute(
        "SELECT 1 FROM keys WHERE user_id = %s AND is_web_key", (user_id,)
    ).fetchone()
    if exists is not None:
        return None
    src = conn.execute(
        "SELECT id, access, fields, default_label_id FROM keys"
        " WHERE user_id = %s AND kind = 'person' ORDER BY created_at, id LIMIT 1",
        (user_id,),
    ).fetchone()
    if src is not None:
        access = src["access"]
        fields = sorted(src["fields"])
        default = src["default_label_id"]
        labels = [
            str(r["label_id"])
            for r in conn.execute("SELECT label_id FROM key_labels WHERE key_id = %s", (src["id"],))
        ]
    else:
        labels = [
            str(r["label_id"])
            for r in conn.execute(
                "SELECT la.label_id FROM label_access la JOIN entities e ON e.id = la.label_id"
                " WHERE la.owner_id = %s ORDER BY e.display_name",
                (user_id,),
            )
        ]
        fields = sorted(FIELD_GROUPS)
        access = "write" if labels else "read"
        default = labels[0] if labels else None
    # The name is `web` for each user, because a key name is unique per user only
    # (migration 0030). When the user holds a key named `web`, the suffix rule of
    # decision F applies: -2, -3, and so on.
    name = "web"
    n = 2
    while conn.execute(
        "SELECT 1 FROM keys WHERE user_id = %s AND name = %s", (user_id, name)
    ).fetchone():
        name = f"web-{n}"
        n += 1
    # The hash is a random value that no client holds: the web key has no value.
    row = conn.execute(
        "INSERT INTO keys (name, key_hash, access, kind, default_label_id, fields,"
        " user_id, is_web_key)"
        " VALUES (%s, %s, %s, 'person', %s, %s, %s, true) RETURNING id",
        (name, hash_key(secrets.token_urlsafe(32)), access, default, fields, user_id),
    ).fetchone()
    assert row is not None
    for label_id in labels:
        conn.execute(
            "INSERT INTO key_labels (key_id, label_id) VALUES (%s, %s)",
            (row["id"], label_id),
        )
    return str(row["id"])


def web_key_scope(conn: psycopg.Connection, user_id: str):
    """The scope of the web key of a user, for a session (part 3). Return None
    when the user has no web key: the store treats it as no session.

    The shape is the one of scope.authenticate: the role lives on the user, and a
    web key has the kind person, so it takes the role of its user.
    """
    row = conn.execute(
        "SELECT k.id, k.name, k.access, k.default_label_id, k.fields, u.role,"
        "       coalesce(array_agg(kl.label_id) FILTER (WHERE kl.label_id IS NOT NULL), '{}')"
        "         AS labels"
        " FROM keys k JOIN users u ON u.id = k.user_id"
        " LEFT JOIN key_labels kl ON kl.key_id = k.id"
        " WHERE k.user_id = %s AND k.is_web_key AND k.active AND u.active"
        " GROUP BY k.id, u.role",
        (user_id,),
    ).fetchone()
    if row is None:
        return None
    return Scope(
        key_id=str(row["id"]),
        name=row["name"],
        can_write=row["access"] == "write",
        default_label_id=str(row["default_label_id"]) if row["default_label_id"] else None,
        label_ids=tuple(str(x) for x in row["labels"]),
        fields=frozenset(row["fields"]),
        role=row["role"],
        kind="person",
        user_id=str(user_id),
    )


def adopt_labels(conn: psycopg.Connection, user_id: str) -> None:
    """Each label without a `label_access` row becomes a private label of the user.

    The backfill of migration 0030 gives every label a row when the store has a user.
    A store with labels but no keys gets no user; the first user made later (`users
    add` or `kenweave init`) adopts those labels.
    """
    conn.execute(
        "INSERT INTO label_access (label_id, kind, owner_id)"
        " SELECT e.id, 'private', %s FROM entities e"
        " WHERE e.type = 'label'"
        " AND NOT EXISTS (SELECT 1 FROM label_access la WHERE la.label_id = e.id)",
        (user_id,),
    )


def resolve_user(conn: psycopg.Connection, login: str | None) -> str:
    """The user of a command that acts for one user.

    The login given names the user. Without it the store has exactly one user, and
    that user is the one. More than one user and no login give an error that names
    the option `--user`.
    """
    if login:
        row = conn.execute(
            "SELECT id FROM users WHERE login_name = %s", (login.strip().lower(),)
        ).fetchone()
        if row is None:
            raise invalid(f"No user with the login '{login}'. See `users list`.")
        return str(row["id"])
    rows = conn.execute("SELECT id FROM users").fetchall()
    if len(rows) == 1:
        return str(rows[0]["id"])
    if not rows:
        raise invalid("The store has no user. Make one with `kenweave users add <login>`.")
    raise invalid("The store has more than one user. Give --user <login> to name the user.")


def list_users(conn: psycopg.Connection) -> list[dict]:
    """The users, with the person, the role, the state and the count of the keys."""
    rows = conn.execute(
        "SELECT u.id, u.login_name, u.full_name, u.role, u.active, u.created_at,"
        " p.display_name AS person,"
        " (SELECT count(*) FROM keys k WHERE k.user_id = u.id) AS keys"
        " FROM users u LEFT JOIN entities p ON p.id = u.person_id"
        " ORDER BY u.login_name"
    ).fetchall()
    return [dict(r) for r in rows]


def _user_row(conn: psycopg.Connection, login: str) -> dict:
    row = conn.execute(
        "SELECT id, login_name, role, active, person_id FROM users WHERE login_name = %s",
        ((login or "").strip().lower(),),
    ).fetchone()
    if row is None:
        raise invalid(f"No user with the login '{login}'. See `users list`.")
    return row


def _refuse_last_admin(conn: psycopg.Connection, login: str, user_id) -> None:
    """The store keeps one active admin: the last active admin stays (step 1, C).

    The error names the fix: make another user admin first.
    """
    others = conn.execute(
        "SELECT count(*) AS n FROM users WHERE role = 'admin' AND active AND id <> %s",
        (user_id,),
    ).fetchone()["n"]
    if others == 0:
        raise invalid(
            f"The user '{login}' is the last active admin. The store needs one active"
            " admin. Make another user admin first, with"
            f" `kenweave users role <login> admin`."
        )


def set_user_role(conn: psycopg.Connection, login: str, role: str) -> None:
    """Change the role of a user. The new role is live at the next call.

    The last active admin stays: the store refuses the change to member and names the
    fix. The keys of the user follow the role of the user; a key of the kind agent
    keeps the role member in its scope (migration 0030).
    """
    if role not in ("member", "admin"):
        raise invalid("The role must be member or admin.")
    row = _user_row(conn, login)
    if row["role"] == "admin" and row["active"] and role == "member":
        _refuse_last_admin(conn, row["login_name"], row["id"])
    conn.execute("UPDATE users SET role = %s WHERE id = %s", (role, row["id"]))


def set_user_person(
    conn: psycopg.Connection, login: str, person_id: str | None
) -> tuple[str, str | None, str | None]:
    """Set or clear the person of a user. Return the ID of the user and the name of
    the person before and after the change."""
    row = _user_row(conn, login)
    old_name = _person_name(conn, row.get("person_id"))
    if person_id is None:
        conn.execute("UPDATE users SET person_id = NULL WHERE id = %s", (row["id"],))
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
    conn.execute("UPDATE users SET person_id = %s WHERE id = %s", (person["id"], row["id"]))
    return str(row["id"]), old_name, person["display_name"]


def _person_name(conn: psycopg.Connection, person_id) -> str | None:
    if person_id is None:
        return None
    row = conn.execute("SELECT display_name FROM entities WHERE id = %s", (person_id,)).fetchone()
    return row["display_name"] if row else None


def disable_user(conn: psycopg.Connection, login: str) -> None:
    """Stop a user: the keys of the user fail to authenticate (migration 0030).

    The last active admin stays: the store refuses the disable and names the fix. A
    user that is already disabled keeps the state and gives no error.
    """
    row = _user_row(conn, login)
    if row["active"] and row["role"] == "admin":
        _refuse_last_admin(conn, row["login_name"], row["id"])
    conn.execute("UPDATE users SET active = false WHERE id = %s", (row["id"],))


def enable_user(conn: psycopg.Connection, login: str) -> None:
    """Make a disabled user active again.

    The user limit applies (step 7 of the multi-user plan): a user that becomes
    active again needs the room of the license. An active user stays active and
    gives no error.
    """
    row = _user_row(conn, login)
    if not row["active"]:
        licensing.enforce_new_user(conn)
    conn.execute("UPDATE users SET active = true WHERE id = %s", (row["id"],))
