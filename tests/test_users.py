"""The users module and the CLI group `users` (docs/plans/multi-user-plan.md, step 1).

The tests run on the shared world of the conftest, in a transaction that rolls back.
The world holds one user, `owner` with the role admin, as the seed makes it. The
member person key test needs the state before migration 0030, and it runs on its own
fresh database.
"""

import re
import uuid

import psycopg
import pytest

from kenweave import admin_cli, keys, login, users
from kenweave.errors import StoreError
from kenweave.migrate import migrate
from kenweave.scope import authenticate, hash_key

from .conftest import _fresh_database, _migrate_upto


def _key(
    conn, name, *, role="member", kind="agent", person_id=None, created_at=None, key_hash=None
):
    """A key row in the old style, as the rows of a live store are before 0030."""
    if key_hash is None:
        key_hash = uuid.uuid4().hex
    if created_at is None:
        row = conn.execute(
            "INSERT INTO keys (name, key_hash, access, role, kind, person_id)"
            " VALUES (%s, %s, 'read', %s, %s, %s) RETURNING id",
            (name, key_hash, role, kind, person_id),
        ).fetchone()
    else:
        row = conn.execute(
            "INSERT INTO keys (name, key_hash, access, role, kind, person_id, created_at)"
            " VALUES (%s, %s, 'read', %s, %s, %s, %s) RETURNING id",
            (name, key_hash, role, kind, person_id, created_at),
        ).fetchone()
    return str(row["id"])


def test_add_user_lower_cases_the_login(conn):
    # Decision B: the login is lower case. The role and the state get their defaults.
    user_id = users.add_user(conn, "ANA")
    row = conn.execute(
        "SELECT login_name, role, active, full_name FROM users WHERE id = %s", (user_id,)
    ).fetchone()
    assert row["login_name"] == "ana"
    assert row["role"] == "member"
    assert row["active"] is True
    assert row["full_name"] is None
    with pytest.raises(StoreError, match="login name is empty"):
        users.add_user(conn, "   ")
    with pytest.raises(StoreError, match="member or admin"):
        users.add_user(conn, "x", role="boss")
    with pytest.raises(StoreError, match="exists"):
        users.add_user(conn, "ana")


def test_resolve_user(conn):
    # The one user of the store is the one; a login names the user in lower case.
    owner_id = users.resolve_user(conn, None)
    assert users.resolve_user(conn, "OWNER") == owner_id
    with pytest.raises(StoreError, match="No user with the login"):
        users.resolve_user(conn, "nope")
    ana = users.add_user(conn, "ana")
    assert users.resolve_user(conn, "ana") == ana
    # Two users and no login: the error names the option --user.
    with pytest.raises(StoreError, match="more than one user"):
        users.resolve_user(conn, None)


def test_list_users(conn):
    rows = users.list_users(conn)
    assert [r["login_name"] for r in rows] == ["owner"]
    row = rows[0]
    assert row["role"] == "admin"
    assert row["active"] is True
    assert row["keys"] >= 1
    assert row["person"] is None


def test_the_store_refuses_to_lose_its_last_active_admin(conn):
    # Step 1, C: the store keeps one active admin. The error names the fix.
    with pytest.raises(StoreError, match="last active admin") as err:
        users.set_user_role(conn, "owner", "member")
    assert "users role" in err.value.message
    with pytest.raises(StoreError, match="last active admin"):
        users.disable_user(conn, "owner")
    # A second active admin makes both changes valid.
    users.add_user(conn, "ana", role="admin")
    users.set_user_role(conn, "owner", "member")
    users.disable_user(conn, "owner")
    row = conn.execute("SELECT active FROM users WHERE login_name = 'owner'").fetchone()
    assert row["active"] is False
    users.enable_user(conn, "owner")
    # ana is the last active admin now: both refusals fire again.
    with pytest.raises(StoreError, match="last active admin"):
        users.set_user_role(conn, "ana", "member")
    with pytest.raises(StoreError, match="last active admin"):
        users.disable_user(conn, "ana")
    # A user that is already disabled gives no error, also an admin: the check fires
    # on the active admin only.
    users.add_user(conn, "tess", role="admin")
    users.disable_user(conn, "tess")
    users.disable_user(conn, "tess")


def test_a_disabled_users_keys_fail_to_authenticate(conn):
    # Step 1, C: the keys of an inactive user fail to authenticate. The review check
    # ignores them too; test_review_action.py covers the review.
    ana = users.add_user(conn, "ana")
    keys.add_label(conn, "private-work", ana)
    key = keys.add_key(conn, "ana-bot", "read", ["private-work"], [], None, "agent", ana)
    scope = authenticate(conn, key)
    assert scope is not None
    assert scope.role == "member" and scope.user_id == ana
    users.disable_user(conn, "ana")
    assert authenticate(conn, key) is None
    users.enable_user(conn, "ana")
    scope = authenticate(conn, key)
    assert scope is not None and scope.role == "member"


def test_set_user_person(conn, ids):
    # The person of a user, set and cleared, with the names before and after.
    _id, old, new = users.set_user_person(conn, "owner", ids["jan"])
    assert old is None and new == "Jan Vos"
    _id, old, new = users.set_user_person(conn, "owner", None)
    assert old == "Jan Vos" and new is None
    with pytest.raises(StoreError, match="not an ID"):
        users.set_user_person(conn, "owner", "noa")
    with pytest.raises(StoreError, match="No person with the ID"):
        users.set_user_person(conn, "owner", "00000000-0000-0000-0000-000000000000")
    with pytest.raises(StoreError, match="No user with the login"):
        users.set_user_person(conn, "nope", ids["jan"])


def test_the_users_cli_commands(conn, ids, capsys):
    # The CLI group `users`: add, list, role, person, disable and enable. The store
    # keeps one active admin at the CLI too (step 1, C).
    def run(*argv):
        args = admin_cli.build_parser().parse_args(list(argv))
        return admin_cli._dispatch(conn, args)

    assert run("users", "add", "ana", "--role", "admin") == 0
    assert "made" in capsys.readouterr().out
    assert run("users", "list") == 0
    out = capsys.readouterr().out
    assert "ana\tadmin\tactive" in out
    assert "owner\tadmin\tactive" in out
    assert run("users", "person", "ana", ids["jan"]) == 0
    assert "holds the person" in capsys.readouterr().out
    assert run("users", "role", "ana", "member") == 0
    assert run("users", "disable", "ana") == 0
    assert "disabled" in capsys.readouterr().out
    assert run("users", "enable", "ana") == 0
    assert "active" in capsys.readouterr().out
    # The last active admin refusal at the CLI too.
    with pytest.raises(StoreError, match="last active admin"):
        run("users", "role", "owner", "member")


def test_the_users_link_cli_makes_a_one_time_link(conn, capsys):
    # Step 2, part 3: `kenweave users link <login>` makes a one-time link for a
    # new user or a lost password. The store sends no mail: the admin gives the
    # link to the user. Without KENWEAVE_WEB_URL the command prints the path of
    # the link and names the setting.
    def run(*argv):
        args = admin_cli.build_parser().parse_args(list(argv))
        return admin_cli._dispatch(conn, args)

    assert run("users", "link", "owner") == 0
    out = capsys.readouterr()
    match = re.search(r"/link/([A-Za-z0-9_-]+)", out.out)
    assert match is not None, out.out
    token = match.group(1)
    assert "KENWEAVE_WEB_URL" in out.err
    # The link works one time and ends after 24 hours.
    now = login.utc_now()
    assert login.resolve_link(conn, token, now) is not None
    row = conn.execute(
        "SELECT ends_at, used_at FROM login_links WHERE token_hash = %s",
        (login._link_hash(token),),
    ).fetchone()
    assert row["used_at"] is None
    assert row["ends_at"] > now
    # A new link ends the older open links of the user.
    assert run("users", "link", "owner") == 0
    out = capsys.readouterr()
    token2 = re.search(r"/link/([A-Za-z0-9_-]+)", out.out).group(1)
    later = login.utc_now()  # the clock after the second link
    assert login.resolve_link(conn, token, later) is None
    assert login.resolve_link(conn, token2, later) is not None


def test_the_first_user_adopts_each_label(conn):
    # Addition 1 of the multi-user plan: the user adopts each label without a
    # label_access row, as a private label. A second user adopts nothing. The world
    # holds a row for every label; the test removes the row of one label in the
    # rolled-back transaction, and the first user takes it back.
    label = conn.execute(
        "SELECT id FROM entities WHERE type = 'label' AND display_name = 'work'"
    ).fetchone()["id"]
    conn.execute("DELETE FROM label_access WHERE label_id = %s", (label,))
    ana = users.add_user(conn, "ana")
    rows = conn.execute(
        "SELECT e.display_name, la.kind FROM label_access la"
        " JOIN entities e ON e.id = la.label_id WHERE la.owner_id = %s",
        (ana,),
    ).fetchall()
    assert [(r["display_name"], r["kind"]) for r in rows] == [("work", "private")]
    # A second user adopts nothing: the label has its row again.
    boss = users.add_user(conn, "boss")
    assert (
        conn.execute(
            "SELECT count(*) AS n FROM label_access WHERE owner_id = %s", (boss,)
        ).fetchone()["n"]
        == 0
    )


def test_the_member_person_key_keeps_the_role_member(tmp_path):
    # Decision F of the build: the backfill gives each person member key its own
    # user with the role member. Before the fix, every key linked to the admin
    # user, and the member key escalated to admin: it opened the admin pages and
    # passed check 4 of the review.
    from kenweave import service

    url = _fresh_database("people_users_member")
    with psycopg.connect(url, row_factory=psycopg.rows.dict_row, autocommit=True) as conn:
        _migrate_upto(conn, tmp_path, 29)
        admin_person = conn.execute(
            "INSERT INTO entities (type, display_name) VALUES ('person', 'Admin One') RETURNING id"
        ).fetchone()["id"]
        member_person = conn.execute(
            "INSERT INTO entities (type, display_name) VALUES ('person', 'Member One') RETURNING id"
        ).fetchone()["id"]
        target = conn.execute(
            "INSERT INTO entities (type, display_name) VALUES ('person', 'Target One') RETURNING id"
        ).fetchone()["id"]
        label = conn.execute(
            "INSERT INTO entities (type, display_name) VALUES ('label', 'work') RETURNING id"
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)", (target, label)
        )
        _key(
            conn,
            "BOSS",
            role="admin",
            kind="person",
            person_id=admin_person,
            key_hash=hash_key("ps_boss_key"),
        )
        laptop = _key(
            conn,
            "LAPTOP",
            role="member",
            kind="person",
            person_id=member_person,
            key_hash=hash_key("ps_laptop_key"),
        )
        conn.execute("INSERT INTO key_labels (key_id, label_id) VALUES (%s, %s)", (laptop, label))
        migrate(conn)
        # The scopes: the person admin key takes the role admin of its user, and
        # the person member key keeps the role member of its own user.
        boss = authenticate(conn, "ps_boss_key")
        assert boss is not None and boss.role == "admin"
        scope = authenticate(conn, "ps_laptop_key")
        assert scope is not None and scope.role == "member"
        # Check 4 of the review: the requester matches the member person. The only
        # person key of that person is the laptop key, and its user holds the role
        # member, so the review refuses the call. The key sees the target, so the
        # refusal comes from the role alone.
        info = {
            "on_behalf_of": {
                "person_id": str(member_person),
                "requester": "telegram:777777",
            }
        }
        with pytest.raises(StoreError) as err:
            service.review_action_checks(conn, scope, str(target), info)
        assert err.value.code == "forbidden"
