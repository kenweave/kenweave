"""The users page of the folder ee (step 7 of the multi-user plan).

The page is paid: it registers only with a license that allows more than one user
(the gate of kenweave_ee.register, the answer 1 of 2026-12-17). The tests run
through the web routes, as the rules of the repo say: the admin adds, disables,
enables, changes the role and makes a one-time link; the leak rule holds for a
member, who gets the answer of a page that does not exist; the gate gives the
plain 404 without a license. The one-time link shows one time and never goes into
a log or an audit row. The module has a database of its own, as
test_ee_shared_labels.py does.

The password values of these tests are built at runtime, as the rule of the
secret masking in AGENTS.md holds for a fake secret of a test.
"""

import logging
import re
import uuid

import psycopg
import pytest
from psycopg.rows import dict_row
from starlette.testclient import TestClient

from kenweave import licensing, login, seed, users
from kenweave.db import make_pool
from kenweave.migrate import migrate
from kenweave.web.app import build_ui_app

from . import license_util
from .conftest import ROOT, World, _fresh_database, login_as

pytestmark = pytest.mark.skipif(
    not (ROOT / "ee").is_dir(),
    reason="the users page is in the paid ee/ folder, which this build does not hold",
)

HOST = "127.0.0.1:8093"
ORIGIN = f"http://{HOST}"


@pytest.fixture(scope="module")
def world():
    url = _fresh_database("people_ee_users_test")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        ids = seed.load(conn)
    return World(url, ids)


@pytest.fixture(scope="module")
def pool(world):
    pool = make_pool(world.conninfo)
    yield pool
    pool.close()


def owner_client(pool):
    """A client logged in as the seed user `owner`, the admin of the install,
    through the real login route (the helper of test_ee_shared_labels.py)."""
    app = build_ui_app(pool, hosts=(HOST, "localhost:8093"))
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    login_as(client, "owner", seed.DEV_PASSWORD, ORIGIN)
    return client


def _member(conninfo, name):
    """A member user with the dev password of the seed, as the nav tests make
    them: add_user makes the web key, and the dev password sets the login."""
    with psycopg.connect(conninfo, row_factory=dict_row) as conn:
        users.add_user(conn, login=name, full_name="Users Test", role="member")
        user_id = str(
            conn.execute("SELECT id FROM users WHERE login_name = %s", (name,)).fetchone()["id"]
        )
        conn.execute(
            "UPDATE users SET password_hash = %s WHERE id = %s",
            (login.hash_password(seed.DEV_PASSWORD), user_id),
        )
        conn.commit()


def _member_client(pool, conninfo, name):
    _member(conninfo, name)
    app = build_ui_app(pool, hosts=(HOST, "localhost:8093"))
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    login_as(client, name, seed.DEV_PASSWORD, ORIGIN)
    return client


def _csrf(client, path="/admin/users"):
    html = client.get(path).text
    match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', html)
    assert match
    return match.group(1)


def _post(client, path, data):
    return client.post(path, data={"csrf_token": _csrf(client), **data}, headers={"Origin": ORIGIN})


def _audit_count(conninfo):
    with psycopg.connect(conninfo, row_factory=dict_row) as conn:
        return conn.execute("SELECT count(*) AS n FROM audit_log").fetchone()["n"]


# --- the page and the forms --------------------------------------------------------------------


def test_the_page_lists_the_users_of_the_install(pool, world):
    # The admin of the install sees every user, with the role, the state and the
    # count of the keys. The nav shows the item "All users" (step 7).
    c = owner_client(pool)
    answer = c.get("/admin/users")
    assert answer.status_code == 200
    assert "All users" in answer.text
    assert "owner" in answer.text
    right = answer.text[answer.text.index('class="navbar-end"') :]
    assert '<a href="/admin/users"' in right


def test_the_users_page_shows_its_card(pool):
    # Step 3 of the help plan (the answer 1 of 2026-12-18): the page All users
    # holds a card through the hook (ee_hook.page_cards). The card holds two
    # copies: the aside at the right and the fold below the heading. No task
    # guide covers the page, so the card holds no help link.
    c = owner_client(pool)
    html = c.get("/admin/users").text
    assert "Disable a user, or make a user active again." in html
    assert html.count('class="page-aside"') == 1
    assert html.count('class="page-fold"') == 1
    aside = html[html.index('class="page-aside"') :]
    assert 'href="/help/' not in aside


def test_the_page_shows_the_key_count_of_each_user(pool, world):
    # A fixed bug of v0.49.0: the template read u.keys, and Jinja gave the
    # method dict.keys, so the page showed "<built-in method keys ...>" in place
    # of the count. The page must show the count of users.list_users.
    # A fixed text bug of v0.49.1: one key showed as "1 keys". A new member has
    # one key, the hidden web key, so the page holds the case "1 key".
    _member(world.conninfo, f"ue-{uuid.uuid4().hex[:8]}")
    c = owner_client(pool)
    answer = c.get("/admin/users")
    assert "built-in method" not in answer.text
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rows = users.list_users(conn)
    assert any(row["keys"] == 1 for row in rows)
    for row in rows:
        noun = "key" if row["keys"] == 1 else "keys"
        assert re.search(rf"\b{row['keys']} {noun}\b", answer.text)
    assert not re.search(r"\b1 keys\b", answer.text)


def test_the_trigger_marks_the_users_page(pool, world):
    # The rule of the menus build: the trigger of the Settings menu marks the
    # page in its menu, and the item holds aria-current.
    c = owner_client(pool)
    answer = c.get("/admin/users")
    right = answer.text[answer.text.index('class="navbar-end"') :]
    parts = right.split("<summary")
    assert 'aria-current="page"' not in parts[1]  # the user menu trigger
    assert 'aria-current="page"' in parts[2]  # the Settings trigger
    assert '<a href="/admin/users" aria-current="page">All users</a>' in answer.text


def test_add_user_works_through_the_page(pool, world):
    # The admin makes a user: the store gives the user a hidden web key, and the
    # page shows the user after the redirect.
    name = f"ue-{uuid.uuid4().hex[:8]}"
    c = owner_client(pool)
    answer = _post(
        c, "/admin/users/add", {"login": name, "full_name": "Ana Test", "role": "member"}
    )
    assert answer.status_code == 303
    assert answer.headers["location"] == "/admin/users"
    page = c.get("/admin/users").text
    assert name in page
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute("SELECT role FROM users WHERE login_name = %s", (name,)).fetchone()
        web = conn.execute(
            "SELECT count(*) AS n FROM keys WHERE is_web_key AND user_id ="
            " (SELECT id FROM users WHERE login_name = %s)",
            (name,),
        ).fetchone()["n"]
    assert row["role"] == "member"
    assert web == 1


def test_disable_and_enable_work_through_the_page(pool, world):
    # The admin stops a user and makes the user active again on the same page
    # (the answer 1 of the build review of step 7, 2026-12-17).
    name = f"ue-{uuid.uuid4().hex[:8]}"
    _member(world.conninfo, name)
    c = owner_client(pool)
    answer = _post(c, "/admin/users/disable", {"user": name})
    assert answer.status_code == 303
    page = c.get("/admin/users").text
    assert name in page
    assert "disabled" in page
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute("SELECT active FROM users WHERE login_name = %s", (name,)).fetchone()
    assert row["active"] is False
    answer = _post(c, "/admin/users/enable", {"user": name})
    assert answer.status_code == 303
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute("SELECT active FROM users WHERE login_name = %s", (name,)).fetchone()
    assert row["active"] is True


def test_change_role_works_through_the_page(pool, world):
    # The admin changes the role of a user. The last-admin guard lives in
    # users.set_user_role, and the page uses it, as the CLI does.
    name = f"ue-{uuid.uuid4().hex[:8]}"
    _member(world.conninfo, name)
    c = owner_client(pool)
    answer = _post(c, "/admin/users/role", {"user": name, "role": "admin"})
    assert answer.status_code == 303
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute("SELECT role FROM users WHERE login_name = %s", (name,)).fetchone()
    assert row["role"] == "admin"
    answer = _post(c, "/admin/users/role", {"user": name, "role": "member"})
    assert answer.status_code == 303
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute("SELECT role FROM users WHERE login_name = %s", (name,)).fetchone()
    assert row["role"] == "member"


def test_the_page_keeps_one_active_admin(pool, world):
    # The last-admin guard of step 1: the owner cannot disable themself and
    # cannot lose the role. The guard lives in users.py, and the page uses it.
    c = owner_client(pool)
    answer = _post(c, "/admin/users/disable", {"user": "owner"})
    assert answer.status_code == 400
    assert "last active admin" in answer.text
    answer = _post(c, "/admin/users/role", {"user": "owner", "role": "member"})
    assert answer.status_code == 400
    assert "last active admin" in answer.text


# --- the user limit through the page -------------------------------------------------------------


def test_the_add_form_refuses_a_user_above_the_limit(monkeypatch):
    # The license holds two users: owner and one more. A third is refused with
    # the limit error and the link of the licensing page (step 7). The test
    # makes its own database, so the count of the active users is known.
    url = _fresh_database("people_ee_users_limit")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        seed.load(conn)
    limit_pool = make_pool(url)
    try:
        monkeypatch.setenv("KENWEAVE_LICENSE_KEY", license_util.sign(users=2))
        monkeypatch.setenv("KENWEAVE_LICENSE_PUBLIC_KEY_PATH", str(license_util.PUBLIC_KEY_FILE))
        c = owner_client(limit_pool)
        first = f"ue-{uuid.uuid4().hex[:8]}"
        answer = _post(c, "/admin/users/add", {"login": first, "role": "member"})
        assert answer.status_code == 303
        second = f"ue-{uuid.uuid4().hex[:8]}"
        answer = _post(c, "/admin/users/add", {"login": second, "role": "member"})
        assert answer.status_code == 400
        # The error names the number of the license and the link, and names no
        # other user (the leak rule of the build prompt).
        assert "2 active users" in answer.text
        assert licensing.LICENSE_PAGE_URL in answer.text
        with psycopg.connect(url, row_factory=dict_row) as conn:
            row = conn.execute("SELECT 1 FROM users WHERE login_name = %s", (second,)).fetchone()
        assert row is None
    finally:
        limit_pool.close()


# --- the one-time link ----------------------------------------------------------------------------


def test_the_one_time_link_shows_one_time(pool, world, caplog):
    # The link shows one time in the page, as "My keys" shows a new key. It
    # never goes into a log and never into an audit row, and it works one time.
    name = f"ue-{uuid.uuid4().hex[:8]}"
    _member(world.conninfo, name)
    c = owner_client(pool)
    before = _audit_count(world.conninfo)
    with caplog.at_level(logging.INFO, logger="kenweave"):
        answer = _post(c, "/admin/users/link", {"user": name})
    assert answer.status_code == 200
    # The header keeps the browser from caching the page, as the new key does.
    assert answer.headers["cache-control"] == "no-store"
    match = re.search(r"<code>(/link/[A-Za-z0-9_-]+)</code>", answer.text)
    assert match
    token = match.group(1).removeprefix("/link/")
    # The link never goes into a log and never into an audit row.
    assert token not in caplog.text
    assert _audit_count(world.conninfo) == before
    # A reload shows no link: the store cannot show it again.
    page = c.get("/admin/users").text
    assert token not in page
    # The link works one time: it sets the password of the user, and the user
    # logs in with it.
    new_password = f"pw-{uuid.uuid4().hex}"
    link_client = TestClient(
        build_ui_app(pool, hosts=(HOST, "localhost:8093")),
        base_url=ORIGIN,
        follow_redirects=False,
    )
    html = link_client.get(f"/link/{token}").text
    csrf = re.search(r'name="csrf_token" value="([0-9a-f]+)"', html).group(1)
    answer = link_client.post(
        f"/link/{token}",
        data={"csrf_token": csrf, "new_password": new_password, "confirm_password": new_password},
        headers={"Origin": ORIGIN},
    )
    assert answer.status_code == 303
    # The POST of the link logs the user in (the build of 2026-12-16): the
    # session of the link works, and a new client logs in with the new
    # password.
    assert link_client.get("/").status_code == 200
    fresh = TestClient(
        build_ui_app(pool, hosts=(HOST, "localhost:8093")),
        base_url=ORIGIN,
        follow_redirects=False,
    )
    login_as(fresh, name, new_password, ORIGIN)
    # The link is used up: a second use gives the answer of an ended link.
    html = link_client.get(f"/link/{token}").text
    assert "no longer valid" in html


# --- the leak rule, the CSRF and the gate ---------------------------------------------------------


def test_a_member_gets_the_answer_of_a_page_that_does_not_exist(pool, world):
    # The leak rule of step 7 (the build prompt): the users page shows the users
    # to the install admin only. A member gets the same answer as for a page
    # that does not exist: 404, and the body names no login. The POSTs give the
    # same answer and make no user.
    name = f"ue-{uuid.uuid4().hex[:8]}"
    member = _member_client(pool, world.conninfo, name)
    answer = member.get("/admin/users")
    assert answer.status_code == 404
    # The body names no other user. The login of the member shows in the nav
    # of every page, also of an error page: it is the own name, not a leak.
    assert "owner" not in answer.text
    home = member.get("/").text
    csrf = re.search(r'name="csrf_token" value="([0-9a-f]+)"', home).group(1)
    new_user = f"ue-{uuid.uuid4().hex[:8]}"
    answer = member.post(
        "/admin/users/add",
        data={"csrf_token": csrf, "login": new_user, "role": "member"},
        headers={"Origin": ORIGIN},
    )
    assert answer.status_code == 404
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute("SELECT 1 FROM users WHERE login_name = %s", (new_user,)).fetchone()
    assert row is None


def test_a_post_without_a_valid_token_fails(pool, world):
    # The core wraps the POST routes of the hook with the CSRF wrapper: a POST
    # without a valid token fails, also with a valid session (the plan).
    c = owner_client(pool)
    answer = c.post(
        "/admin/users/add",
        data={"csrf_token": "0" * 64, "login": "hacker", "role": "member"},
        headers={"Origin": ORIGIN},
    )
    assert answer.status_code == 403


def test_the_gate_closes_the_users_page_without_a_license(pool, monkeypatch):
    # Step 7 (the answer 1 of 2026-12-17): without a license that allows more
    # than one user, the page does not start: a GET gives the plain 404 of an
    # unknown page. The nav holds the hint item "All users" with the badge
    # "Pro" (the proposal of part 6, step 7), and no real link.
    monkeypatch.delenv("KENWEAVE_LICENSE_KEY", raising=False)
    c = owner_client(pool)
    assert c.get("/admin/users").status_code == 404
    home = c.get("/").text
    assert 'href="/admin/users"' not in home
    assert '<a href="/features/users">All users <span class="badge">Pro</span></a>' in home


def test_a_request_without_a_session_goes_to_the_login(pool):
    # The page acts through the session, as the pages of the core do.
    app = build_ui_app(pool, hosts=(HOST, "localhost:8093"))
    c = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    answer = c.get("/admin/users")
    assert answer.status_code == 303
    assert answer.headers["location"].startswith("/login")


def test_the_users_page_says_what_disable_does(pool, world):
    # Change of 2026-12-18: the intro names the effect of Disable on the keys.
    c = owner_client(pool)
    assert "Disable stops the login and every key of the user." in c.get("/admin/users").text
