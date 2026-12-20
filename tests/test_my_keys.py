"""The tests of step 4 of the multi-user plan: the page My keys (part 4).

Every user manages the own bot keys with the session only: no role, no
KENWEAVE_UI_ADMIN_WRITES and no write access of the web key (the answer 1). An
admin of the install sees the keys of the other users in a separate list, with
the name, the user, the kind and the state only (plan part 4; the list moved to
the page /admin/keys in the menus build of 2026-12-16). The admin routes
find a key by its ID (the answer 5), and a key of another user gives the answer
of an unknown key (the answer 6).

The password values of these tests are built at runtime, as the rule of the
secret masking in AGENTS.md holds for a fake secret of a test.
"""

import re
import uuid

import psycopg
import pytest
from psycopg.rows import dict_row

from kenweave import admin_cli, keys, licensing, login, members, seed, users
from kenweave.db import make_pool
from kenweave.errors import StoreError
from kenweave.migrate import migrate
from kenweave.scope import FIELD_GROUPS, authenticate

from .conftest import World, _fresh_database, login_as
from .test_web import ORIGIN, make_client, post

# The wrong password of the lock tests: a value no one holds, built at run time.
BAD = "wrong" + "-answer-here"


@pytest.fixture(scope="module")
def world():
    url = _fresh_database("people_my_keys_test")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        ids = seed.load(conn)
    return World(url, ids)


@pytest.fixture(scope="module")
def pool(world):
    pool = make_pool(world.conninfo)
    yield pool
    pool.close()


def member_client(pool, world, label=None, role="member"):
    """A user with a web key, the dev password of the seed, and one private label
    when ``label`` is given. Return (client, login_name). The login goes through
    the real login route (step 2)."""
    name = f"mk-{uuid.uuid4().hex[:8]}"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        user_id = users.add_user(conn, login=name, full_name="My Keys Test", role=role)
        if label is not None:
            keys.add_label(conn, label, user_id)
        users.make_web_key(conn, user_id)
        conn.execute(
            "UPDATE users SET password_hash = %s WHERE id = %s",
            (login.hash_password(seed.DEV_PASSWORD), user_id),
        )
        conn.commit()
    client = make_client(pool, key=None)
    login_as(client, name, seed.DEV_PASSWORD, ORIGIN)
    return client, name


def _login_status(client, login_name, password):
    """The status of a login through the real route, for the lock tests."""
    html = client.get("/login").text
    match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', html)
    assert match
    answer = client.post(
        "/login",
        data={"csrf_token": match.group(1), "login_name": login_name, "password": password},
        headers={"Origin": ORIGIN},
    )
    return answer.status_code


def _make_form(name, **kw):
    """The make-key form data with the password of the seed; ``kw`` overrides."""
    data = {
        "name": name,
        "access": "read",
        "labels": "",
        "fields": "",
        "default_label": "",
        "password": seed.DEV_PASSWORD,
    }
    data.update(kw)
    return data


# --- the page and the nav -------------------------------------------------------------------


def test_the_nav_shows_my_keys_to_every_logged_in_user(pool, world):
    # The nav point of the build of step 4 (2026-12-16): the link shows to each
    # logged-in user. Today only an admin reaches the key pages, through "Admin".
    member, _name = member_client(pool, world)
    owner = make_client(pool)
    for client in (owner, member):
        html = client.get("/").text
        assert '<a href="/keys">My keys</a>' in html
        assert client.get("/keys").status_code == 200
    # An anonymous visitor sees no link.
    anon = make_client(pool, key=None)
    assert "My keys" not in anon.get("/login").text


def test_a_member_makes_a_key_and_sees_the_own_page(pool, world):
    # The store rule of step 1: a key needs at least one label. The member holds
    # one private label, and the form gives it to the key.
    member, name = member_client(pool, world, label="mine")
    r = post(member, "/keys", _make_form("member-bot", labels="mine"))
    assert r.status_code == 200
    match = re.search(r"<code>(ps_[0-9A-Za-z\-_]+)</code>", r.text)
    assert match
    value = match.group(1)
    html = member.get("/keys").text
    assert '<a href="/keys/member-bot"><code>member-bot</code></a>' in html
    # The web key adds nothing on the page (change of 2026-12-18).
    assert "Your web key" not in html
    # The member is no admin of the install: no separate list, and no key of the
    # owner shows on the page.
    assert "Keys of the other users" not in html
    assert "family-bot" not in html
    # The key belongs to the member, of the kind agent, and works at the next call.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT k.kind, u.login_name FROM keys k JOIN users u ON u.id = k.user_id"
            " WHERE k.name = 'member-bot'"
        ).fetchone()
        assert row["login_name"] == name and row["kind"] == "agent"
        scope = authenticate(conn, value)
        assert scope is not None and scope.role == "member"
        # The audit row holds the web key of the session (the user of the session).
        web_id = str(
            conn.execute(
                "SELECT id FROM keys WHERE user_id = (SELECT id FROM users"
                " WHERE login_name = %s) AND is_web_key",
                (name,),
            ).fetchone()["id"]
        )
        audit = conn.execute(
            "SELECT key_id FROM audit_log WHERE tool = 'add_key'"
            " AND new_values->>'name' = 'member-bot'"
        ).fetchone()
    assert str(audit["key_id"]) == web_id


def test_the_example_settings_show_the_key_and_the_url(pool, world, monkeypatch):
    # Item 3 of the build prompt: the example of the MCP client settings with the
    # header X-Kenweave-Key, the type http, and the URL from KENWEAVE_MCP_URL.
    # Step 6 builds the Bearer header: with the setting off the example shows no
    # Authorization; the test below covers the setting on.
    member, name = member_client(pool, world, label="mine")
    r = post(member, "/keys", _make_form("example-bot", labels="mine"))
    assert r.status_code == 200
    value = re.search(r"<code>(ps_[0-9A-Za-z\-_]+)</code>", r.text).group(1)
    html = r.text
    assert '"mcpServers"' in html
    assert '"type": "http"' in html
    assert f'"X-Kenweave-Key": "{value}"' in html
    assert "Authorization" not in html
    # Without the setting: the placeholder and the name of the setting.
    assert "your-install.example/mcp" in html
    assert "KENWEAVE_MCP_URL" in html
    # With the setting: the URL from it, and the endpoint /mcp of the base URL.
    monkeypatch.setenv("KENWEAVE_MCP_URL", "http://store.test:8000")
    client = make_client(pool, key=None)
    login_as(client, name, seed.DEV_PASSWORD, ORIGIN)
    r = post(client, "/keys", _make_form("example-bot-2", labels="mine"))
    assert r.status_code == 200
    assert "http://store.test:8000/mcp" in r.text
    assert "your-install.example" not in r.text


def test_the_example_shows_a_second_bearer_block_with_the_setting_on(pool, world, monkeypatch):
    # The answer 2 of the build of step 6 (2026-12-17): with
    # KENWEAVE_MCP_BEARER on, the example shows a second block with
    # Authorization: Bearer. With the setting off the page stays as
    # today (the test above).
    monkeypatch.setenv("KENWEAVE_MCP_BEARER", "1")
    member, name = member_client(pool, world, label="mine")
    r = post(member, "/keys", _make_form("example-bot-3", labels="mine"))
    assert r.status_code == 200
    value = re.search(r"<code>(ps_[0-9A-Za-z\-_]+)</code>", r.text).group(1)
    html = r.text
    assert '"mcpServers"' in html
    assert f'"X-Kenweave-Key": "{value}"' in html
    assert f'"Authorization": "Bearer {value}"' in html
    # Two blocks, one per header: the client sends one key in one header.
    assert html.count('"mcpServers"') == 2
    assert "Send the key in one header only." in html


def test_a_wrong_password_refuses_the_key_and_locks_the_name(pool, world):
    # The answer 2: the form asks the password again, with the lock of step 2.
    member, name = member_client(pool, world)
    r = post(member, "/keys", _make_form("locked-bot", password=BAD))
    assert r.status_code == 400
    assert "The password is wrong." in r.text
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert conn.execute("SELECT 1 FROM keys WHERE name = 'locked-bot'").fetchone() is None
    # Five wrong answers lock the name (NAME_LIMIT = 5), as the failed logins do.
    for _ in range(4):
        r = post(member, "/keys", _make_form("locked-bot", password=BAD))
        assert r.status_code == 400
    # The locked name: the store refuses it, also with the right password, and
    # makes no key.
    r = post(member, "/keys", _make_form("locked-bot"))
    assert r.status_code == 400
    assert "The password is wrong." in r.text
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert conn.execute("SELECT 1 FROM keys WHERE name = 'locked-bot'").fetchone() is None
    # And the login itself refuses the right password while the name is locked.
    fresh = make_client(pool, key=None)
    assert _login_status(fresh, name, seed.DEV_PASSWORD) == 401


def test_wrong_current_passwords_on_the_password_page_lock_the_name(pool, world):
    # The decision 2 of the build of step 4 (2026-12-16): wrong current passwords
    # on /password lock the name, and the store refuses a locked name before the
    # check. The build of step 3 asked for this and the build missed it; the
    # helper of step 4 covers the /password page too.
    member, name = member_client(pool, world)
    for _ in range(5):
        r = post(
            member,
            "/password",
            {
                "current_password": BAD,
                "new_password": "new-correct-password",
                "confirm_password": "new-correct-password",
            },
        )
        assert r.status_code == 400
        assert "The password is wrong." in r.text
    # The login refuses the right password while the name is locked.
    fresh = make_client(pool, key=None)
    assert _login_status(fresh, name, seed.DEV_PASSWORD) == 401
    # And the key form refuses the right password too: the locked name, before the
    # check. No key exists.
    r = post(member, "/keys", _make_form("locked-bot"))
    assert r.status_code == 400
    assert "The password is wrong." in r.text
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert conn.execute("SELECT 1 FROM keys WHERE name = 'locked-bot'").fetchone() is None


# --- the options form -----------------------------------------------------------------------


def test_the_options_form_changes_access_and_fields(pool, world):
    member, _name = member_client(pool, world, label="mine")
    r = post(member, "/keys", _make_form("opt-bot", labels="mine", default_label="mine"))
    assert r.status_code == 200

    def options_of():
        with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
            row = conn.execute(
                "SELECT access, fields, default_lost FROM keys WHERE name = 'opt-bot'"
            ).fetchone()
            return row["access"], list(row["fields"])

    # The write access with the fields of the form.
    r = post(member, "/keys/opt-bot/options", {"access": "write", "fields": "relations"})
    assert r.status_code == 303
    assert r.headers["location"] == "/keys/opt-bot?done=key_options_set"
    assert options_of() == ("write", ["relations"])
    # An empty fields input keeps the groups of the key.
    r = post(member, "/keys/opt-bot/options", {"access": "read", "fields": ""})
    assert r.status_code == 303
    assert options_of() == ("read", ["relations"])
    # The fields "all" set every group of the fixed list.
    r = post(member, "/keys/opt-bot/options", {"fields": "all"})
    assert r.status_code == 303
    assert options_of()[1] == sorted(FIELD_GROUPS)
    # An unknown group: the error of set_key_options, and nothing changes.
    r = post(member, "/keys/opt-bot/options", {"fields": "bogus"})
    assert r.status_code == 400
    assert "Unknown field groups" in r.text
    assert options_of()[1] == sorted(FIELD_GROUPS)
    # A write access needs a default label (the check of 0001 and add_key).
    r = post(member, "/keys", _make_form("opt-bot-2", labels="mine"))
    assert r.status_code == 200
    r = post(member, "/keys/opt-bot-2/options", {"access": "write", "fields": ""})
    assert r.status_code == 400
    assert "needs a default label" in r.text
    # The web key stays: the store manages it.
    r = post(member, "/keys/web/options", {"access": "write", "fields": ""})
    assert r.status_code == 400
    # The audit row holds the old and the new values, with the web key of the user.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rows = conn.execute(
            "SELECT old_values, new_values FROM audit_log WHERE tool = 'set_key_options'"
            " AND new_values->>'name' = 'opt-bot' ORDER BY at"
        ).fetchall()
    assert rows
    assert any(
        r["old_values"]["access"] == "write" and r["new_values"]["access"] == "read" for r in rows
    )
    assert any(list(r["new_values"]["fields"]) == sorted(FIELD_GROUPS) for r in rows)


# --- the state ------------------------------------------------------------------------------


def test_a_disabled_key_fails_at_once(pool, world, monkeypatch):
    member, _name = member_client(pool, world, label="mine")
    r = post(member, "/keys", _make_form("soon-dead", labels="mine"))
    assert r.status_code == 200
    value = re.search(r"<code>(ps_[0-9A-Za-z\-_]+)</code>", r.text).group(1)
    r = post(member, "/keys/soon-dead/disable", {})
    assert r.status_code == 303 and r.headers["location"] == "/keys/soon-dead?done=key_disabled"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert authenticate(conn, value) is None
    assert "The key is disabled." in member.get("/keys/soon-dead").text
    r = post(member, "/keys/soon-dead/enable", {})
    assert r.status_code == 303 and r.headers["location"] == "/keys/soon-dead?done=key_enabled"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert authenticate(conn, value) is not None
    # The review of PR 173 (item 3): the admin enable exists again. The key is
    # active, so the enable changes nothing; it holds the limit of agent keys.
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    owner = make_client(pool)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        kid = str(conn.execute("SELECT id FROM keys WHERE name = 'soon-dead'").fetchone()["id"])
    assert post(owner, f"/admin/keys/{kid}/enable", {}).status_code == 303


# --- the admin list and the restricted page ---------------------------------------------------


def test_the_admin_list_shows_name_user_kind_state_only(pool, world):
    member, name = member_client(pool, world, label="secretx")
    r = post(member, "/keys", _make_form("secret-bot", labels="secretx", fields="relations"))
    assert r.status_code == 200
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        # The key name is unique for each user only: the row of this member.
        kid = str(
            conn.execute(
                "SELECT id FROM keys WHERE name = 'secret-bot' AND user_id ="
                " (SELECT id FROM users WHERE login_name = %s)",
                (name,),
            ).fetchone()["id"]
        )
        web_id = str(
            conn.execute(
                "SELECT id FROM keys WHERE name = 'web' AND user_id = (SELECT id FROM users"
                " WHERE login_name = %s)",
                (name,),
            ).fetchone()["id"]
        )
    owner = make_client(pool)
    # The menus build of 2026-12-16: the list of the keys of the other users
    # moved from the page /keys to the page /admin/keys (All keys, the item
    # names of 2026-12-17).
    html = owner.get("/admin/keys").text
    # The list shows the name, the user, the kind and the state.
    assert f'<a href="/admin/keys/{kid}"><code>secret-bot</code></a>' in html
    assert f"<td>{name}</td>" in html
    assert "<h1>All keys</h1>" in html
    # The leak rule: an admin never sees the labels, the default label or the
    # field groups of a key of another user, also not as a count or a hint. The
    # label name of the member shows nowhere; the field groups of the own keys
    # show in the own list, so the field rule gets its test on the admin page.
    assert "secretx" not in html
    # The page /keys of the admin shows the own keys only (the menus build):
    # the name of the key of the member shows nowhere there.
    own_page = owner.get("/keys").text
    assert "secret-bot" not in own_page
    # The web key of the member: a row with the state only and no button.
    assert "<td>Web key</td>" in html
    assert "web web key" not in html
    assert f"/admin/keys/{web_id}" not in html


def test_the_admin_key_page_is_restricted(pool, world, monkeypatch):
    member, name = member_client(pool, world, label="secretx")
    r = post(
        member,
        "/keys",
        _make_form("secret-bot", labels="secretx", fields="relations", default_label="secretx"),
    )
    assert r.status_code == 200
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        # The key name is unique for each user only: the row of this member.
        kid = str(
            conn.execute(
                "SELECT id FROM keys WHERE name = 'secret-bot' AND user_id ="
                " (SELECT id FROM users WHERE login_name = %s)",
                (name,),
            ).fetchone()["id"]
        )
        web_id = str(
            conn.execute(
                "SELECT id FROM keys WHERE name = 'web' AND user_id = (SELECT id FROM users"
                " WHERE login_name = %s)",
                (name,),
            ).fetchone()["id"]
        )
    owner = make_client(pool)
    html = owner.get(f"/admin/keys/{kid}").text
    # The name, the user, the kind and the state, and the forms of the admin.
    assert "<code>secret-bot</code>" in html
    assert name in html
    assert "agent" in html
    assert "The key is active." in html
    assert f"/admin/keys/{kid}/kind" in html
    assert f"/admin/keys/{kid}/requester-key" in html
    assert f"/admin/keys/{kid}/disable" in html
    # No labels, no default label, no field groups and no access of the key: the
    # member holds the label secretx and the default label secretx, and the field
    # group relations; the admin page shows none of them.
    assert "secretx" not in html
    assert "relations" not in html
    assert "<dt>Access</dt>" not in html
    assert "Default label" not in html
    # A member gets the forbidden of the admin pages.
    assert member.get(f"/admin/keys/{kid}").status_code == 403
    # An unknown ID and the ID of a web key give the same answer (the answer 5).
    unknown = owner.get(f"/admin/keys/{uuid.uuid4()}")
    web = owner.get(f"/admin/keys/{web_id}")
    assert unknown.status_code == 404 and web.status_code == 404
    assert "No key with this ID" in unknown.text and "No key with this ID" in web.text
    # With the writes on, the POST of an unknown ID and of a web key ID give the
    # one error. The app reads the setting at the build: the client comes after.
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    admin = make_client(pool)
    r1 = post(admin, f"/admin/keys/{web_id}/disable", {})
    r2 = post(admin, f"/admin/keys/{uuid.uuid4()}/disable", {})
    assert r1.status_code == 400 and r2.status_code == 400
    assert "No key with this ID" in r1.text and "No key with this ID" in r2.text
    # With the writes off, the admin forms refuse, also for the owner.
    monkeypatch.delenv("KENWEAVE_UI_ADMIN_WRITES", raising=False)
    off = make_client(pool)
    r = post(off, f"/admin/keys/{kid}/disable", {})
    assert r.status_code == 403
    assert "KENWEAVE_UI_ADMIN_WRITES=1" in r.text


def test_the_admin_disables_a_key_of_another_user(pool, world, monkeypatch):
    member, name = member_client(pool, world, label="mine")
    r = post(member, "/keys", _make_form("leaked-bot", labels="mine"))
    assert r.status_code == 200
    value = re.search(r"<code>(ps_[0-9A-Za-z\-_]+)</code>", r.text).group(1)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        kid = str(conn.execute("SELECT id FROM keys WHERE name = 'leaked-bot'").fetchone()["id"])
        web_id = str(
            conn.execute(
                "SELECT id FROM keys WHERE user_id = (SELECT id FROM users"
                " WHERE login_name = 'owner') AND is_web_key"
            ).fetchone()["id"]
        )
    # The app reads the setting at the build: the client comes after setenv.
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    owner = make_client(pool)
    r = post(owner, f"/admin/keys/{kid}/disable", {})
    assert r.status_code == 303
    assert r.headers["location"] == f"/admin/keys/{kid}?done=key_disabled"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert authenticate(conn, value) is None
        row = conn.execute(
            "SELECT key_id, new_values FROM audit_log WHERE tool = 'disable_key'"
            " AND new_values->>'name' = 'leaked-bot'"
        ).fetchone()
    # The audit row holds the admin of the install and the user of the key.
    assert str(row["key_id"]) == web_id
    assert row["new_values"]["user"] == name
    assert row["new_values"]["active"] is False
    # The review of PR 173: the disable marks the key, and the owner cannot
    # enable it. The admin enables the key, and the enable clears the mark.
    r = post(member, "/keys/leaked-bot/enable", {})
    assert r.status_code == 400
    assert "An admin of the install disabled this key" in r.text
    r = post(owner, f"/admin/keys/{kid}/enable", {})
    assert r.status_code == 303
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert authenticate(conn, value) is not None


# --- the limit -------------------------------------------------------------------------------


def test_the_limit_error_names_no_key_and_no_user(pool, world, monkeypatch):
    # Item 5: the limit holds for the whole install. Without a license the free
    # core holds 5 active agent keys, and the seed holds them. Step 7: the free
    # core holds one user too, so the member is made under the license of the
    # test session, and the license goes away before the form runs.
    member, _name = member_client(pool, world)
    monkeypatch.delenv("KENWEAVE_LICENSE_KEY", raising=False)
    monkeypatch.delenv("KENWEAVE_PAID", raising=False)
    r = post(member, "/keys", _make_form("limit-bot"))
    assert r.status_code == 400
    assert "5 active agent keys" in r.text
    assert licensing.LICENSE_PAGE_URL in r.text
    # The error names no key and no user of the store.
    assert "family-bot" not in r.text
    assert not re.search(r"\bowner\b", r.text)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert conn.execute("SELECT 1 FROM keys WHERE name = 'limit-bot'").fetchone() is None


# --- the membership end and the marker --------------------------------------------------------


def test_the_membership_end_and_the_new_default_clear_the_marker(pool, world):
    # Step 3, change 3: the end of a membership makes a bot key read-only with the
    # marker. Item 4 of step 4: a new default label clears the marker, and the
    # owner does it on the page, without the CLI.
    member, name = member_client(pool, world, label="mine")
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        owner_id = str(
            conn.execute("SELECT id FROM users WHERE login_name = 'owner'").fetchone()["id"]
        )
        member_id = str(
            conn.execute("SELECT id FROM users WHERE login_name = %s", (name,)).fetchone()["id"]
        )
        garden = members.add_shared_label(conn, "garden", owner_id)
        conn.execute(
            "INSERT INTO label_members (label_id, user_id, role) VALUES (%s, %s, 'member')",
            (garden, member_id),
        )
        conn.commit()
    # The member makes a write key with the shared label and the private label.
    r = post(
        member,
        "/keys",
        _make_form("shared-bot", access="write", labels="garden,mine", default_label="garden"),
    )
    assert r.status_code == 200
    # The owner ends the membership of the member in the shared label.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        members.end_membership(conn, garden, member_id)
        conn.commit()
        row = conn.execute(
            "SELECT access, default_label_id, default_lost FROM keys WHERE name = 'shared-bot'"
        ).fetchone()
    assert row["access"] == "read"
    assert row["default_label_id"] is None
    assert row["default_lost"] is True
    # The page of the member shows the marker (plan line 99), and the shared
    # label shows nowhere: the member cannot use it now.
    assert "lost: read-only until a new default label" in member.get("/keys").text
    page = member.get("/keys/shared-bot").text
    assert "lost its default label because a membership ended" in page
    assert "garden" not in page
    # The member sets the private label as the new default on the page: the
    # marker clears, and the write access comes back (step 3, answer 1).
    r = post(member, "/keys/shared-bot/default", {"label": "mine"})
    assert r.status_code == 303
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT access, default_lost FROM keys WHERE name = 'shared-bot'"
        ).fetchone()
        audit = conn.execute(
            "SELECT new_values FROM audit_log WHERE tool = 'set_key_default_label'"
            " ORDER BY at DESC LIMIT 1"
        ).fetchone()
    assert row["access"] == "write"
    assert row["default_lost"] is False
    assert audit["new_values"]["default_label"] == "mine"
    assert "lost: read-only" not in member.get("/keys").text


# --- the CLI ----------------------------------------------------------------------------------


def test_the_cli_keys_options_covers_the_page(world):
    # Item 7: the CLI covers each action of the page. The options command is new
    # in step 4; the other commands cover the other actions (keys add, grant,
    # revoke, default, enable, disable, person, kind, requester-key).
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        user_id = users.add_user(conn, login="cli-opt", full_name="Cli Opt")
        keys.add_label(conn, "mine", user_id)
        keys.add_key(conn, "cli-bot", "read", ["mine"], [], "mine", "agent", user_id)
        keys.add_key(conn, "cli-bot-2", "read", ["mine"], [], None, "agent", user_id)
        conn.commit()
        args = admin_cli.build_parser().parse_args(
            [
                "keys",
                "options",
                "--name",
                "cli-bot",
                "--access",
                "write",
                "--fields",
                "relations",
                "--user",
                "cli-opt",
            ]
        )
        assert admin_cli._dispatch(conn, args) == 0
        row = conn.execute("SELECT access, fields FROM keys WHERE name = 'cli-bot'").fetchone()
        assert row["access"] == "write" and list(row["fields"]) == ["relations"]
        # The fields "all" set every group of the fixed list.
        args = admin_cli.build_parser().parse_args(
            ["keys", "options", "--name", "cli-bot", "--fields", "all", "--user", "cli-opt"]
        )
        assert admin_cli._dispatch(conn, args) == 0
        row = conn.execute("SELECT fields FROM keys WHERE name = 'cli-bot'").fetchone()
        assert list(row["fields"]) == sorted(FIELD_GROUPS)
        # Neither the access nor the fields: the error and the exit code 2.
        args = admin_cli.build_parser().parse_args(
            ["keys", "options", "--name", "cli-bot", "--user", "cli-opt"]
        )
        assert admin_cli._dispatch(conn, args) == 2
        # A key that does not exist: the error of the CLI, as the page gives the
        # error of an unknown name.
        args = admin_cli.build_parser().parse_args(
            ["keys", "options", "--name", "no-such", "--access", "read", "--user", "cli-opt"]
        )
        with pytest.raises(StoreError):
            admin_cli._dispatch(conn, args)
        # A write access needs a default label.
        args = admin_cli.build_parser().parse_args(
            ["keys", "options", "--name", "cli-bot-2", "--access", "write", "--user", "cli-opt"]
        )
        with pytest.raises(StoreError) as exc:
            admin_cli._dispatch(conn, args)
        assert "needs a default label" in exc.value.message
        # Clean the world: the user, its keys, its audit rows and its label.
        conn.execute(
            "DELETE FROM key_labels WHERE key_id IN (SELECT id FROM keys WHERE user_id = %s)",
            (user_id,),
        )
        conn.execute(
            "DELETE FROM audit_log WHERE key_id IN (SELECT id FROM keys WHERE user_id = %s)",
            (user_id,),
        )
        conn.execute("DELETE FROM keys WHERE user_id = %s", (user_id,))
        # The private label of this user only: the members of the other tests
        # hold their own "mine", and their keys hold it as the default label.
        mine = conn.execute(
            "SELECT la.label_id FROM label_access la JOIN entities e ON e.id = la.label_id"
            " WHERE la.owner_id = %s AND e.type = 'label' AND e.display_name = 'mine'",
            (user_id,),
        ).fetchone()
        if mine is not None:
            conn.execute("DELETE FROM label_access WHERE label_id = %s", (mine["label_id"],))
            conn.execute("DELETE FROM entities WHERE id = %s", (mine["label_id"],))
        conn.execute("DELETE FROM users WHERE id = %s", (user_id,))
        conn.commit()


# --- the new value, the mark and the admin enable (the review of PR 173) ---------------------


def _key_row_of(world, name, login):
    """The row of a key of one user: the state, the mark and the value hash."""
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT k.active, k.disabled_by_admin, k.key_hash, k.value_set_at"
            " FROM keys k JOIN users u ON u.id = k.user_id"
            " WHERE k.name = %s AND u.login_name = %s",
            (name, login),
        ).fetchone()
    assert row is not None
    return row


def _first_value(html):
    """The key value of the page: the store shows it one time only."""
    found = re.search(r"<code>(ps_[0-9A-Za-z\-_]+)</code>", html)
    assert found
    return found.group(1)


def test_the_migration_0033_adds_the_two_columns(world):
    # The review of PR 173: the mark of an admin disable and the time of the
    # value. The world fixture runs the migration on the fresh database.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        cols = {
            r["column_name"]: r
            for r in conn.execute(
                "SELECT column_name, data_type, is_nullable FROM information_schema.columns"
                " WHERE table_name = 'keys'"
                " AND column_name IN ('disabled_by_admin', 'value_set_at')"
            ).fetchall()
        }
        assert cols["disabled_by_admin"]["data_type"] == "boolean"
        assert cols["disabled_by_admin"]["is_nullable"] == "NO"
        assert cols["value_set_at"]["data_type"] == "timestamp with time zone"
        assert cols["value_set_at"]["is_nullable"] == "NO"


def test_the_owner_makes_a_new_value(pool, world):
    # The review of PR 173, item 1: the new value replaces the old one, and the
    # old value fails at once. The name, the labels and the fields stay, and the
    # audit row holds no value and no hash.
    member, name = member_client(pool, world, label="mine")
    r = post(member, "/keys", _make_form("rotate-bot", labels="mine"))
    assert r.status_code == 200
    old = _first_value(r.text)
    r = post(member, "/keys/rotate-bot/rotate", {"password": seed.DEV_PASSWORD})
    assert r.status_code == 200
    assert r.headers["Cache-Control"] == "no-store"
    new = _first_value(r.text)
    assert new != old
    # The page shows the new value with the example of the client settings, as
    # after a new key.
    assert "mcpServers" in r.text
    assert "X-Kenweave-Key" in r.text
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert authenticate(conn, old) is None
        assert authenticate(conn, new) is not None
        labels = [
            r["display_name"]
            for r in conn.execute(
                "SELECT e.display_name FROM key_labels kl JOIN entities e ON e.id = kl.label_id"
                " WHERE kl.key_id = (SELECT id FROM keys WHERE name = 'rotate-bot'"
                " AND user_id = (SELECT id FROM users WHERE login_name = %s))",
                (name,),
            ).fetchall()
        ]
        audit = conn.execute(
            "SELECT new_values FROM audit_log WHERE tool = 'rotate_key'"
            " AND new_values->>'name' = 'rotate-bot' ORDER BY at DESC LIMIT 1"
        ).fetchone()
    assert labels == ["mine"]
    # The audit row holds no value and no hash.
    assert audit is not None
    assert audit["new_values"] == {"name": "rotate-bot"}


def test_the_admin_disable_marks_the_key_and_the_owner_cannot_enable(pool, world, monkeypatch):
    # The review of PR 173, items 2 and 7: an admin disable marks the key; the
    # owner cannot enable it, also with a forged POST. A new value clears the
    # mark, and the key stays disabled until the owner enables it.
    member, name = member_client(pool, world, label="mine")
    r = post(member, "/keys", _make_form("marked-bot", labels="mine"))
    assert r.status_code == 200
    old = _first_value(r.text)
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    admin = make_client(pool)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        kid = str(
            conn.execute(
                "SELECT id FROM keys WHERE name = 'marked-bot' AND user_id ="
                " (SELECT id FROM users WHERE login_name = %s)",
                (name,),
            ).fetchone()["id"]
        )
    r = post(admin, f"/admin/keys/{kid}/disable", {})
    assert r.status_code == 303
    # The page of the owner shows the note, and the enable refuses, also forged.
    page = member.get("/keys/marked-bot").text
    assert "An admin of the install disabled this key" in page
    r = post(member, "/keys/marked-bot/enable", {})
    assert r.status_code == 400
    assert "An admin of the install disabled this key" in r.text
    row = _key_row_of(world, "marked-bot", name)
    assert row["active"] is False and row["disabled_by_admin"] is True
    # A new value clears the mark; the key stays disabled.
    r = post(member, "/keys/marked-bot/rotate", {"password": seed.DEV_PASSWORD})
    assert r.status_code == 200
    new = _first_value(r.text)
    assert new != old
    row = _key_row_of(world, "marked-bot", name)
    assert row["active"] is False and row["disabled_by_admin"] is False
    # The note is gone from the page, and the owner enables the key.
    page = member.get("/keys/marked-bot").text
    assert "An admin of the install disabled this key" not in page
    r = post(member, "/keys/marked-bot/enable", {})
    assert r.status_code == 303
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert authenticate(conn, new) is not None
        assert authenticate(conn, old) is None


def test_the_admin_enable_without_a_new_value_restores_the_old(pool, world, monkeypatch):
    # The review of PR 173, item 3: the admin enables each disabled key, also
    # without a new value. The page shows the warning next to the button, the
    # enable clears the mark, and the old value works again.
    member, name = member_client(pool, world, label="mine")
    r = post(member, "/keys", _make_form("restore-bot", labels="mine"))
    assert r.status_code == 200
    old = _first_value(r.text)
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    admin = make_client(pool)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        kid = str(
            conn.execute(
                "SELECT id FROM keys WHERE name = 'restore-bot' AND user_id ="
                " (SELECT id FROM users WHERE login_name = %s)",
                (name,),
            ).fetchone()["id"]
        )
    assert post(admin, f"/admin/keys/{kid}/disable", {}).status_code == 303
    page = admin.get(f"/admin/keys/{kid}").text
    assert "Enable the key" in page
    assert "the old value works again" in page
    r = post(admin, f"/admin/keys/{kid}/enable", {})
    assert r.status_code == 303 and "key_enabled" in r.headers["location"]
    page = admin.get(f"/admin/keys/{kid}").text
    assert "the old value works again" not in page
    row = _key_row_of(world, "restore-bot", name)
    assert row["active"] is True and row["disabled_by_admin"] is False
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert authenticate(conn, old) is not None


def test_the_admin_enable_at_the_limit_gives_the_limit_error(pool, world, monkeypatch):
    # The review of PR 173, item 7: the admin enable holds the limit of agent
    # keys, as enable_key does. The test license raises the limit for the make;
    # the free core holds 5 keys, and the seed fills them.
    member, name = member_client(pool, world, label="mine")
    r = post(member, "/keys", _make_form("limit-enable-bot", labels="mine"))
    assert r.status_code == 200
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    admin = make_client(pool)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        kid = str(
            conn.execute(
                "SELECT id FROM keys WHERE name = 'limit-enable-bot' AND user_id ="
                " (SELECT id FROM users WHERE login_name = %s)",
                (name,),
            ).fetchone()["id"]
        )
    assert post(admin, f"/admin/keys/{kid}/disable", {}).status_code == 303
    # Without a license the free core holds 5 active agent keys, and the seed
    # holds them: the enable makes one more active agent key.
    monkeypatch.delenv("KENWEAVE_LICENSE_KEY", raising=False)
    monkeypatch.delenv("KENWEAVE_PAID", raising=False)
    free_admin = make_client(pool)
    r = post(free_admin, f"/admin/keys/{kid}/enable", {})
    assert r.status_code == 400
    assert "5 active agent keys" in r.text
    assert licensing.LICENSE_PAGE_URL in r.text
    # The refused enable leaves the mark and the state as they are.
    row = _key_row_of(world, "limit-enable-bot", name)
    assert row["active"] is False and row["disabled_by_admin"] is True


def test_a_new_value_of_a_key_of_another_user_gives_the_unknown_name(pool, world):
    # The answer 6 of the build holds for the new value: a key name of another
    # user gives the error of an unknown name.
    first, _name_a = member_client(pool, world, label="mine")
    second, _name_b = member_client(pool, world, label="mine")
    r = post(first, "/keys", _make_form("same-name", labels="mine"))
    assert r.status_code == 200
    r = post(second, "/keys/same-name/rotate", {"password": seed.DEV_PASSWORD})
    assert r.status_code == 400
    assert "No key named" in r.text


def test_a_shared_label_outside_the_membership_gives_the_unknown_label_error(pool, world):
    # Point 4.1 of the review: a forged POST with a shared label where the user
    # is not a member gives the same answer as a label that does not exist: the
    # same status and the same text, except the label name.
    member, _name = member_client(pool, world, label="mine")
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        owner_id = str(
            conn.execute("SELECT id FROM users WHERE login_name = 'owner'").fetchone()["id"]
        )
        members.add_shared_label(conn, "orchard", owner_id)
        conn.commit()
    r1 = post(member, "/keys", _make_form("orchard-bot", labels="orchard"))
    r2 = post(member, "/keys", _make_form("ghost-bot", labels="no-such-label"))
    assert r1.status_code == 400 and r2.status_code == 400
    # The page escapes the quotes of the message; the compare takes the text.
    t1 = r1.text.replace("&#39;", "'")
    t2 = r2.text.replace("&#39;", "'")
    m1 = re.search(r"The label '[^']+' does not exist\.", t1)
    m2 = re.search(r"The label '[^']+' does not exist\.", t2)
    assert m1 and m2
    assert m1.group(0) == "The label 'orchard' does not exist."
    assert m2.group(0) == "The label 'no-such-label' does not exist."
    # The same text around the name: only the label name differs.
    assert m1.group(0).replace("orchard", "X") == m2.group(0).replace("no-such-label", "X")


def test_two_users_with_a_key_of_the_same_name_stay_separate(pool, world):
    # Point 4.2 of the review: two users each hold a key `claude`. Each user
    # opens and changes the own key only: the disable of B leaves the key of A
    # active.
    a, name_a = member_client(pool, world, label="mine")
    b, name_b = member_client(pool, world, label="mine")
    assert post(a, "/keys", _make_form("claude", labels="mine")).status_code == 200
    assert post(b, "/keys", _make_form("claude", labels="mine")).status_code == 200
    assert b.get("/keys/claude").status_code == 200
    assert post(b, "/keys/claude/disable", {}).status_code == 303
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rows = conn.execute(
            "SELECT u.login_name, k.active FROM keys k JOIN users u ON u.id = k.user_id"
            " WHERE k.name = 'claude'"
        ).fetchall()
    by_user = {r["login_name"]: r["active"] for r in rows}
    assert by_user[name_b] is False
    assert by_user[name_a] is True
    # The page of A shows the active key, and the enable of A works.
    assert "The key is active" in a.get("/keys/claude").text
    assert post(a, "/keys/claude/enable", {}).status_code == 303


def test_my_keys_hides_old_person_keys_and_all_keys_marks_them(pool, world):
    # Change of 2026-12-18. The old disabled person key (the key before the
    # login) is history: "My keys" hides it, and "All keys" keeps the row, with
    # a note, because old audit rows point at it. An agent key stays, also when
    # it is disabled.
    member, name = member_client(pool, world, label="oldx")
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        uid = conn.execute("SELECT id FROM users WHERE login_name = %s", (name,)).fetchone()["id"]
        for key_name, kind in (("oldperson", "person"), ("offbot", "agent")):
            conn.execute(
                "INSERT INTO keys (name, user_id, kind, access, active, key_hash)"
                " VALUES (%s, %s, %s, 'read', false, %s)",
                (key_name, uid, kind, uuid.uuid4().hex),
            )
        conn.commit()
    html = member.get("/keys").text
    assert "oldperson" not in html
    assert "Your web key" not in html
    assert "offbot" in html
    owner = make_client(pool)
    all_keys = owner.get("/admin/keys").text
    assert "oldperson" in all_keys
    assert "old web key, before the login" in all_keys
    assert "<td>Web key</td>" in all_keys
    assert "web web key" not in all_keys
    # The leak rule: no label name of another user shows.
    assert "oldx" not in all_keys


@pytest.mark.parametrize("path", ["/", "/households", "/projects", "/vcard"])
def test_the_label_dropdown_of_the_search_bars_has_its_own_class(pool, path):
    # Change of 2026-12-18: the class narrow (6rem) cut "All labels". The
    # dropdown has the class label-filter, and the rule in web.css sets its width.
    html = make_client(pool).get(path).text
    assert '<select name="label" class="select label-filter">' in html
    assert 'name="label" class="select narrow"' not in html
