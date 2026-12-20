"""Shared labels, members and invites (multi-user plan, part 2, step 3).

The core of the shared labels: the member lists, the invites and the name rule. The
CLI and the pages of ``ee/`` call these functions. The right of the caller (an admin
of the install, an admin of the label, the member) is the job of the caller, because
the CLI runs as the operator and the pages run with the scope of a user. The guards of
the database (migration 0032) keep every key inside the labels of its user, so the
functions here write the rows and the database holds the rule.

The functions do not manage a transaction: the caller wraps a call in one transaction,
as the web pages and the CLI do. The end of a membership removes the key rows and ends
the membership in the one transaction of the caller, so the deferred guards pass.
"""

from __future__ import annotations

import psycopg

from .errors import invalid, not_found


def usable_label_ids(conn: psycopg.Connection, user_id: str) -> list[str]:
    """The label IDs the user can use.

    A private label the user owns, and a shared label where the user is an active
    member. The name rule and the scope resolution of ``keys.py`` and ``audit_values``
    use it, so a name resolves inside the labels of one user (the build plan, step 3).
    """
    rows = conn.execute(
        "SELECT la.label_id FROM label_access la"
        " WHERE (la.kind = 'private' AND la.owner_id = %s)"
        " OR (la.kind = 'shared' AND EXISTS ("
        "     SELECT 1 FROM label_members lm"
        "     WHERE lm.label_id = la.label_id AND lm.user_id = %s AND lm.ended_at IS NULL))",
        (user_id, user_id),
    ).fetchall()
    return [str(r["label_id"]) for r in rows]


def can_use_label(conn: psycopg.Connection, label_id: str, user_id: str) -> bool:
    """Can one user use one label? The same rule as the guards of the database."""
    row = conn.execute(
        "SELECT public.label_usable_by(%s::uuid, %s::uuid) AS ok", (label_id, user_id)
    ).fetchone()
    return bool(row is not None and row["ok"])


def is_label_admin(conn: psycopg.Connection, label_id: str, user_id: str) -> bool:
    """Is the user an admin of the label? An active membership with the role admin."""
    row = conn.execute(
        "SELECT 1 FROM label_members"
        " WHERE label_id = %s AND user_id = %s AND role = 'admin' AND ended_at IS NULL",
        (label_id, user_id),
    ).fetchone()
    return row is not None


def is_install_admin(conn: psycopg.Connection, user_id: str) -> bool:
    """Is the user an admin of the install, and active?"""
    row = conn.execute(
        "SELECT 1 FROM users WHERE id = %s AND role = 'admin' AND active", (user_id,)
    ).fetchone()
    return row is not None


def is_active_owner(conn: psycopg.Connection, label_id: str, user_id: str) -> bool:
    """Is the user the owner of the label and an active member of it?

    An owner who left keeps the owner row, but the routes must not give them
    the rights of the owner (the review of PR 181, point 2): the end right and
    the owner role form then need an admin of the install, as the answer 3 of
    2026-12-17 says. The page of the install shows the mark "The owner left."
    for such a label.
    """
    row = conn.execute(
        "SELECT 1 FROM label_access la"
        " WHERE la.label_id = %s AND la.owner_id = %s"
        " AND EXISTS (SELECT 1 FROM label_members lm"
        "   WHERE lm.label_id = la.label_id AND lm.user_id = la.owner_id"
        "   AND lm.ended_at IS NULL)",
        (label_id, user_id),
    ).fetchone()
    return row is not None


def label_name(conn: psycopg.Connection, label_id: str) -> str | None:
    """The name of a label entity, or None."""
    row = conn.execute(
        "SELECT display_name FROM entities WHERE id = %s AND type = 'label'", (label_id,)
    ).fetchone()
    return str(row["display_name"]) if row else None


def shared_name_taken(conn: psycopg.Connection, name: str, except_label_id: str | None) -> bool:
    """A shared label with this name exists, in a lower-case compare. The name of a
    shared label is unique in the install, because an admin of the install sees every
    shared name and the rule does not leak a private name."""
    row = conn.execute(
        "SELECT 1 FROM label_access la JOIN entities e ON e.id = la.label_id"
        " WHERE la.kind = 'shared' AND lower(e.display_name) = lower(%s)"
        " AND (%s::uuid IS NULL OR la.label_id <> %s::uuid)",
        (name, except_label_id, except_label_id),
    ).fetchone()
    return row is not None


def _lock_active_members(conn: psycopg.Connection, label_id: str) -> list[dict]:
    """The active membership rows of a shared label, locked.

    The lock serializes the guards of two requests on one label (the gap 2 of
    2026-12-17): two admins can each demote the other at the same
    moment, and each request would see two admins and the label would end with
    none. The rows lock until the transaction of the caller ends, so the
    second request counts the admins after the first committed. The guard
    functions call this before they count.
    """
    return [
        dict(r)
        for r in conn.execute(
            "SELECT user_id, role FROM label_members"
            " WHERE label_id = %s AND ended_at IS NULL FOR UPDATE",
            (label_id,),
        ).fetchall()
    ]


def label_owner(conn: psycopg.Connection, label_id: str) -> str | None:
    """The owner user ID of a label, or None when the row has no owner."""
    row = conn.execute(
        "SELECT owner_id FROM label_access WHERE label_id = %s", (label_id,)
    ).fetchone()
    return str(row["owner_id"]) if row and row["owner_id"] else None


def label_policy(conn: psycopg.Connection, label_id: str) -> dict | None:
    """The policy row of a label, or None (step 5: the policy form of a shared
    label shows it)."""
    row = conn.execute(
        "SELECT review_no_contact_days, review_web_days, notice_days,"
        " lookup_needs_purpose, policy_url FROM label_policies WHERE label_id = %s",
        (label_id,),
    ).fetchone()
    return dict(row) if row else None


def private_labels(conn: psycopg.Connection, user_id: str) -> list[dict]:
    """The private labels of one user, for the share form (step 5)."""
    rows = conn.execute(
        "SELECT e.id, e.display_name AS name FROM entities e"
        " JOIN label_access la ON la.label_id = e.id"
        " WHERE e.type = 'label' AND la.kind = 'private' AND la.owner_id = %s"
        " ORDER BY e.display_name",
        (user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def owned_private_label_id(conn: psycopg.Connection, name: str, user_id: str) -> str | None:
    """The ID of the private label of one name that the user owns, or None. The
    compare is in lower case, as the name rule holds."""
    row = conn.execute(
        "SELECT e.id FROM entities e JOIN label_access la ON la.label_id = e.id"
        " WHERE e.type = 'label' AND la.kind = 'private' AND la.owner_id = %s"
        " AND lower(e.display_name) = lower(%s)",
        (user_id, name),
    ).fetchone()
    return str(row["id"]) if row else None


def add_shared_label(conn: psycopg.Connection, name: str, owner_id: str) -> str:
    """An admin of the install makes a shared label. Return the label ID.

    The owner is a member with the role admin. The name is unique among the shared
    labels, in a lower-case compare. The caller checks that the owner is an admin of
    the install; the CLI runs as the operator and the pages check the scope.
    """
    name = name.strip()
    if not name:
        raise invalid("The label name is empty.")
    if shared_name_taken(conn, name, None):
        raise invalid(f"The shared label '{name}' exists.")
    row = conn.execute(
        "INSERT INTO entities (type, display_name) VALUES ('label', %s) RETURNING id", (name,)
    ).fetchone()
    assert row is not None
    label_id = str(row["id"])
    conn.execute(
        "INSERT INTO label_access (label_id, kind, owner_id) VALUES (%s, 'shared', %s)",
        (label_id, owner_id),
    )
    conn.execute(
        "INSERT INTO label_members (label_id, user_id, role) VALUES (%s, %s, 'admin')",
        (label_id, owner_id),
    )
    # Change 3 of step 3 and decision Q1 of step 2: every label that a user makes
    # goes to the web key of that user in the same transaction. The owner is a
    # member with the role admin, so the owner can use the label.
    grant_to_web_key(conn, owner_id, label_id)
    return label_id


def share_label(conn: psycopg.Connection, name: str, user_id: str) -> str:
    """The owner of a private label shares it, and it becomes a shared label.

    The owner stays the owner and becomes a member with the role admin. The name is
    unique among the shared labels. In this step the CLI runs the change, where the
    operator acts for the owner and for the admin of the install; an install admin
    cannot see the private label of another user, so the admin does not start the
    change. A request of a member owner to an admin waits for a later step.

    The clash error is neutral (the answer 1 of 2026-12-17): it names no
    other user and does not say 'shared', because the store must refuse the clash
    and the leak cannot go away.
    """
    label_id = owned_private_label_id(conn, name, user_id)
    if label_id is None:
        raise invalid(f"The label '{name}' is not a private label of this user. See `labels list`.")
    current = label_name(conn, label_id) or name
    if shared_name_taken(conn, current, None):
        raise invalid(f"The name '{current}' is not free. Choose another name.")
    conn.execute("UPDATE label_access SET kind = 'shared' WHERE label_id = %s", (label_id,))
    conn.execute(
        "INSERT INTO label_members (label_id, user_id, role) VALUES (%s, %s, 'admin')"
        " ON CONFLICT DO NOTHING",
        (label_id, user_id),
    )
    return label_id


def invite(
    conn: psycopg.Connection,
    label_id: str,
    user_id: str,
    invited_by: str | None = None,
    role: str = "member",
) -> str:
    """An admin of the install or an admin of the label invites a user to a shared
    label. Return the invite ID.

    The invite gives no access: the user joins with an accept, and only then. An
    invite never shows a name clash to the admin (change 5 of the build plan): the
    invite of a user who holds a private label with the same name still gives
    'invited', and only the accept fails, with the error to the invited user.
    """
    if role not in ("admin", "member"):
        raise invalid("The role of an invite must be admin or member.")
    la = conn.execute("SELECT kind FROM label_access WHERE label_id = %s", (label_id,)).fetchone()
    if la is None or la["kind"] != "shared":
        raise invalid("You can invite a user to a shared label only.")
    member = conn.execute(
        "SELECT 1 FROM label_members WHERE label_id = %s AND user_id = %s AND ended_at IS NULL",
        (label_id, user_id),
    ).fetchone()
    if member is not None:
        raise invalid("This user is already a member of the label.")
    open_invite = conn.execute(
        "SELECT 1 FROM label_invites WHERE label_id = %s AND user_id = %s AND state = 'invited'",
        (label_id, user_id),
    ).fetchone()
    if open_invite is not None:
        raise invalid("This user has an open invite already.")
    row = conn.execute(
        "INSERT INTO label_invites (label_id, user_id, invited_by, role)"
        " VALUES (%s, %s, %s, %s) RETURNING id",
        (label_id, user_id, invited_by, role),
    ).fetchone()
    assert row is not None
    return str(row["id"])


def _open_invite(conn: psycopg.Connection, invite_id: str, user_id: str) -> dict:
    """The open invite of one user. An invite of another user, and an invite that is
    not open, give the same not_found: the store does not say which invites exist."""
    row = conn.execute(
        "SELECT id, label_id, user_id, role, state FROM label_invites WHERE id = %s",
        (invite_id,),
    ).fetchone()
    if row is None or str(row["user_id"]) != str(user_id) or row["state"] != "invited":
        raise not_found("No open invite with this ID.")
    return dict(row)


def accept_invite(conn: psycopg.Connection, invite_id: str, user_id: str) -> str:
    """The invited user accepts, in their own session. Return the label ID.

    If the user holds a private label with the name of the shared label, the accept
    fails, and the error goes to the invited user only: it says to rename the private
    label first. The accept inserts the membership, closes the invite and gives the
    label to the web key of the user, in the one transaction of the caller. Change 3
    of the build plan: the web key gets write access with its first label.

    The store checks the kind of the label under a lock: a label that is not
    shared gives the not_found answer of an invite that is not open (the review
    of PR 181, point 1). The lock on label_members does not stop the race with
    the change back to private, because the accept inserts a new membership row.
    """
    inv = _open_invite(conn, invite_id, user_id)
    label_id = str(inv["label_id"])
    # The lock serializes the accept with the change back to private (the
    # review of PR 181, point 1): the lock on label_members does not stop this
    # race, because the accept inserts a new membership row.
    la = conn.execute(
        "SELECT kind FROM label_access WHERE label_id = %s FOR UPDATE", (label_id,)
    ).fetchone()
    if la is None or la["kind"] != "shared":
        raise not_found("No open invite with this ID.")
    current = label_name(conn, label_id)
    if current is None:
        raise not_found("No open invite with this ID.")
    clash = conn.execute(
        "SELECT 1 FROM entities e JOIN label_access la ON la.label_id = e.id"
        " WHERE e.type = 'label' AND la.kind = 'private' AND la.owner_id = %s"
        " AND lower(e.display_name) = lower(%s)",
        (user_id, current),
    ).fetchone()
    if clash is not None:
        raise invalid(
            f"You have a private label '{current}'. Rename it first, then accept the invite."
        )
    conn.execute(
        "INSERT INTO label_members (label_id, user_id, role) VALUES (%s, %s, %s)"
        " ON CONFLICT DO NOTHING",
        (label_id, user_id, inv["role"]),
    )
    conn.execute(
        "UPDATE label_invites SET state = 'accepted', responded_at = now() WHERE id = %s",
        (invite_id,),
    )
    grant_to_web_key(conn, user_id, label_id)
    return label_id


def refuse_invite(conn: psycopg.Connection, invite_id: str, user_id: str) -> None:
    """The invited user refuses. The invite closes, and the user gets no access."""
    _open_invite(conn, invite_id, user_id)
    conn.execute(
        "UPDATE label_invites SET state = 'refused', responded_at = now() WHERE id = %s",
        (invite_id,),
    )


def revoke_invite(conn: psycopg.Connection, invite_id: str) -> None:
    """An admin of the install or an admin of the label takes an open invite back."""
    row = conn.execute(
        "UPDATE label_invites SET state = 'revoked', responded_at = now()"
        " WHERE id = %s AND state = 'invited' RETURNING id",
        (invite_id,),
    ).fetchone()
    if row is None:
        raise not_found("No open invite with this ID.")


def end_membership(conn: psycopg.Connection, label_id: str, user_id: str) -> None:
    """A label admin or the member ends a membership.

    In the one transaction of the caller the store takes the label away from each key
    of that user, the web key too, and ends the membership. A key that loses its
    default label follows change 3 of the build plan: the web key picks the oldest
    private label of the user as the new default, and never picks a shared label by
    itself; if the user has no private label the web key becomes read-only with the
    marker. A bot key becomes read-only with the marker and no auto-pick: a new
    default label decides who sees the new records of the bot, so the operator sets it
    with `keys default`.

    The label keeps one admin (the guards of the review of PR 169, and the gap 1 of
    2026-12-17): the end of the last active admin of a label is refused for
    any caller, on the web and in the CLI. The check lives in this function, so the
    web pages and the CLI use the same check. The relational rule of who may end whom
    is the job of the caller, because it needs the right of the caller.
    """
    rows = _lock_active_members(conn, label_id)
    target = next((r for r in rows if str(r["user_id"]) == str(user_id)), None)
    if target is None:
        raise not_found("This user is not an active member of the label.")
    if target["role"] == "admin":
        admins = sum(1 for r in rows if r["role"] == "admin")
        if admins == 1:
            # The label keeps one admin: the end of the last admin is refused,
            # for any caller (the gap 1 of 2026-12-17).
            raise invalid("The label keeps one admin. Make another member an admin first.")
    keys = conn.execute(
        "SELECT id, default_label_id, is_web_key FROM keys WHERE user_id = %s", (user_id,)
    ).fetchall()
    for k in keys:
        held = conn.execute(
            "SELECT 1 FROM key_labels WHERE key_id = %s AND label_id = %s",
            (k["id"], label_id),
        ).fetchone()
        if held is None:
            continue
        conn.execute(
            "DELETE FROM key_labels WHERE key_id = %s AND label_id = %s", (k["id"], label_id)
        )
        if k["default_label_id"] is not None and str(k["default_label_id"]) == str(label_id):
            if k["is_web_key"]:
                _web_key_new_default(conn, user_id, str(k["id"]))
            else:
                conn.execute(
                    "UPDATE keys SET access = 'read', default_label_id = NULL,"
                    " default_lost = true WHERE id = %s",
                    (k["id"],),
                )
    conn.execute(
        "UPDATE label_members SET ended_at = now()"
        " WHERE label_id = %s AND user_id = %s AND ended_at IS NULL",
        (label_id, user_id),
    )


def set_member_role(conn: psycopg.Connection, label_id: str, user_id: str, role: str) -> None:
    """An admin of the label changes the role of a member (step 5 of the plan).

    The label keeps one admin (the plan, part 2): the store refuses a change that
    would leave the label without an active admin, for any caller, on the web and
    in the CLI. The owner keeps the admin role (the answer 2 of
    2026-12-17): a role change on the owner is refused, and the owner role moves
    with `transfer_owner`. The right of the caller is the job of the caller.
    """
    if role not in ("admin", "member"):
        raise invalid("The role must be admin or member.")
    rows = _lock_active_members(conn, label_id)
    target = next((r for r in rows if str(r["user_id"]) == str(user_id)), None)
    if target is None:
        raise not_found("This user is not an active member of the label.")
    if str(target["user_id"]) == str(label_owner(conn, label_id)):
        raise invalid(
            "The owner is an admin of the label. Transfer the owner role to another admin first."
        )
    if target["role"] == "admin":
        admins = sum(1 for r in rows if r["role"] == "admin")
        if admins == 1:
            # The label keeps one admin: the demotion of the last admin is
            # refused, for any caller (the gap 1 of 2026-12-17).
            raise invalid("The label keeps one admin. Make another member an admin first.")
    conn.execute(
        "UPDATE label_members SET role = %s WHERE label_id = %s AND user_id = %s"
        " AND ended_at IS NULL",
        (role, label_id, user_id),
    )


def transfer_owner(conn: psycopg.Connection, label_id: str, new_owner_id: str) -> None:
    """The owner gives the owner role to another admin of the label (step 5).

    An admin of the install does it too, for example when the owner left; the right
    of the caller is the job of the caller. The target must be an active admin
    member of the label and not the owner. The old owner keeps the membership with
    the role it has (the answer 5 of 2026-12-17).
    """
    owner_id = label_owner(conn, label_id)
    if owner_id is None:
        raise invalid("The label has no owner.")
    if str(owner_id) == str(new_owner_id):
        raise invalid("The user is the owner already.")
    rows = _lock_active_members(conn, label_id)
    target = next((r for r in rows if str(r["user_id"]) == str(new_owner_id)), None)
    if target is None or target["role"] != "admin":
        # The lock serializes this check with the other guards (the gap 2 of
        # 2026-12-17).
        raise invalid(
            "The new owner must be an admin of the label. Change the role of"
            " the user to admin first."
        )
    conn.execute(
        "UPDATE label_access SET owner_id = %s WHERE label_id = %s",
        (new_owner_id, label_id),
    )


def make_private(conn: psycopg.Connection, label_id: str) -> None:
    """An admin of the install changes a shared label back to private (step 5).

    This works only when the label has one member, and that member is the owner
    (the answer 1 of 2026-12-17): the owner keeps the label and every key
    holds it, as the private label of the owner. The membership ends in the one
    transaction of the caller, so the menu count and the pages follow.

    The open invites of the label become revoked in the same transaction (the
    review of PR 181, point 1): an old invite must not let the invited user
    join the private label of the owner. The label_access row locks with FOR
    UPDATE, so an accept and this change on one label run one after the other;
    the lock on label_members does not stop this race, because an accept
    inserts a new membership row.
    """
    row = conn.execute(
        "SELECT kind, owner_id FROM label_access WHERE label_id = %s FOR UPDATE", (label_id,)
    ).fetchone()
    if row is None or row["kind"] != "shared":
        raise invalid("The label is not a shared label.")
    rows = _lock_active_members(conn, label_id)
    if len(rows) == 0:
        raise invalid("The label has no active member.")
    if len(rows) > 1:
        raise invalid("The label has more than one member. End the other memberships first.")
    if str(rows[0]["user_id"]) != str(row["owner_id"]):
        # The single member is not the owner (the owner left): a private label
        # of a user who is no member would be unusable for everyone.
        raise invalid("Give the owner role to the member first.")
    # The open invites become revoked, in the same transaction (the review of
    # PR 181): the state of the invite is its record, as the refuse is.
    conn.execute(
        "UPDATE label_invites SET state = 'revoked', responded_at = now()"
        " WHERE label_id = %s AND state = 'invited'",
        (label_id,),
    )
    conn.execute(
        "UPDATE label_members SET ended_at = now()"
        " WHERE label_id = %s AND user_id = %s AND ended_at IS NULL",
        (label_id, row["owner_id"]),
    )
    conn.execute("UPDATE label_access SET kind = 'private' WHERE label_id = %s", (label_id,))


def grant_to_web_key(conn: psycopg.Connection, user_id: str, label_id: str) -> None:
    """Give a label to the web key of the user. Change 3: the web key gets write
    access with its first label. The store manages the web key, so this does not go
    through the key commands, which refuse the web key.

    The rule follows the state of the default label, not the count of the labels
    (the review of PR 169, bug 2): the first label of an empty web key becomes the
    default, also when it is shared and comes from an accept; a web key that lost
    its default label gets the write access back with a private label; and a shared
    label never becomes the default by itself, so such a key stays read-only with
    the marker.
    """
    web = conn.execute(
        "SELECT id, default_label_id FROM keys WHERE user_id = %s AND is_web_key", (user_id,)
    ).fetchone()
    if web is None:
        return
    had = conn.execute(
        "SELECT count(*) AS n FROM key_labels WHERE key_id = %s", (web["id"],)
    ).fetchone()["n"]
    private = conn.execute(
        "SELECT 1 FROM label_access WHERE label_id = %s AND kind = 'private'", (label_id,)
    ).fetchone()
    conn.execute(
        "INSERT INTO key_labels (key_id, label_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (web["id"], label_id),
    )
    if had == 0 or (web["default_label_id"] is None and private is not None):
        conn.execute(
            "UPDATE keys SET default_label_id = %s, access = 'write', default_lost = false"
            " WHERE id = %s",
            (label_id, web["id"]),
        )


def _web_key_new_default(conn: psycopg.Connection, user_id: str, key_id: str) -> None:
    """The web key lost its default label. Pick the oldest private label of the user
    as the new default (change 3). Never pick a shared label by itself. If the user
    has no private label, the web key becomes read-only with the marker."""
    oldest = conn.execute(
        "SELECT e.id FROM entities e JOIN label_access la ON la.label_id = e.id"
        " WHERE e.type = 'label' AND la.kind = 'private' AND la.owner_id = %s"
        " ORDER BY e.created_at, e.id LIMIT 1",
        (user_id,),
    ).fetchone()
    if oldest is None:
        conn.execute(
            "UPDATE keys SET access = 'read', default_label_id = NULL, default_lost = true"
            " WHERE id = %s",
            (key_id,),
        )
        return
    conn.execute(
        "INSERT INTO key_labels (key_id, label_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (key_id, oldest["id"]),
    )
    conn.execute(
        "UPDATE keys SET default_label_id = %s, access = 'write', default_lost = false"
        " WHERE id = %s",
        (oldest["id"], key_id),
    )


def list_members(conn: psycopg.Connection, label_id: str) -> list[dict]:
    """The memberships of a shared label, the ended ones too, with the login of each."""
    rows = conn.execute(
        "SELECT lm.user_id, u.login_name, u.full_name, lm.role, lm.joined_at, lm.ended_at"
        " FROM label_members lm JOIN users u ON u.id = lm.user_id"
        " WHERE lm.label_id = %s ORDER BY lm.role, u.login_name, lm.joined_at",
        (label_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def list_invites(conn: psycopg.Connection, label_id: str) -> list[dict]:
    """The invites of a shared label, with the state of each. An invite shows no name
    clash (change 5): the state is 'invited' as every open invite is."""
    rows = conn.execute(
        "SELECT li.id, li.user_id, u.login_name, li.role, li.state, li.invited_at,"
        " li.responded_at FROM label_invites li JOIN users u ON u.id = li.user_id"
        " WHERE li.label_id = %s ORDER BY li.state, u.login_name",
        (label_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def list_my_invites(conn: psycopg.Connection, user_id: str) -> list[dict]:
    """The open invites of one user, with the name of each shared label."""
    rows = conn.execute(
        "SELECT li.id, li.label_id, e.display_name AS label, li.role, li.invited_at"
        " FROM label_invites li JOIN entities e ON e.id = li.label_id"
        " WHERE li.user_id = %s AND li.state = 'invited' ORDER BY li.invited_at",
        (user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def list_my_memberships(conn: psycopg.Connection, user_id: str) -> list[dict]:
    """The active memberships of one user, with the name and the role of each."""
    rows = conn.execute(
        "SELECT lm.label_id, e.display_name AS label, lm.role, lm.joined_at"
        " FROM label_members lm JOIN entities e ON e.id = lm.label_id"
        " WHERE lm.user_id = %s AND lm.ended_at IS NULL ORDER BY e.display_name",
        (user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def has_membership(conn: psycopg.Connection, user_id: str) -> bool:
    """True when the user holds an active membership on a shared label.

    The header needs a true or false only, so one EXISTS query serves it and
    the request does not fetch the rows of list_my_memberships (the review of
    PR 176, point 5). The query matches list_my_memberships: the same join and
    the same ended_at filter.
    """
    row = conn.execute(
        "SELECT EXISTS("
        " SELECT 1 FROM label_members lm JOIN entities e ON e.id = lm.label_id"
        " WHERE lm.user_id = %s AND lm.ended_at IS NULL) AS held",
        (user_id,),
    ).fetchone()
    return bool(row["held"])


def list_shared_labels(conn: psycopg.Connection) -> list[dict]:
    """Every shared label of the install, with the name and the owner of each.

    The page of the install shows it (the menus build of 2026-12-16, the step 5
    actions of 2026-12-17). Private labels never show: the query takes the kind
    'shared' only (the plan rule). The row holds the owner ID and the flag
    `owner_active`: it is false when the owner is no longer an active member, the
    mark 'The owner left.' of the page (the answer 3 of 2026-12-17)."""
    rows = conn.execute(
        "SELECT la.label_id, e.display_name AS name, u.login_name AS owner,"
        " u.full_name AS owner_name, la.owner_id,"
        " EXISTS (SELECT 1 FROM label_members lm"
        "   WHERE lm.label_id = la.label_id AND lm.user_id = la.owner_id"
        "   AND lm.ended_at IS NULL) AS owner_active"
        " FROM label_access la JOIN entities e ON e.id = la.label_id"
        " JOIN users u ON u.id = la.owner_id WHERE la.kind = 'shared'"
        " ORDER BY e.display_name"
    ).fetchall()
    return [dict(r) for r in rows]


__all__ = [
    "usable_label_ids",
    "can_use_label",
    "is_label_admin",
    "is_install_admin",
    "is_active_owner",
    "label_name",
    "label_owner",
    "label_policy",
    "private_labels",
    "owned_private_label_id",
    "shared_name_taken",
    "add_shared_label",
    "share_label",
    "invite",
    "accept_invite",
    "refuse_invite",
    "revoke_invite",
    "end_membership",
    "set_member_role",
    "transfer_owner",
    "make_private",
    "grant_to_web_key",
    "list_members",
    "list_invites",
    "list_my_invites",
    "list_my_memberships",
    "has_membership",
    "list_shared_labels",
]
