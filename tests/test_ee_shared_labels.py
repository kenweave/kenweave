"""The shared labels pages of the folder ee (step 3 of the multi-user plan).

Step 7 (part 6 of the plan) puts the gate in front of them: the pages start only
with a license that allows more than one user. The tests run through the web
routes, as the rules of the repo say: a member sees the labels of the
memberships, the invite, the accept and the end work through the pages, the
leak rule holds for a user who is not a member, and the gate gives the plain 404
without a license. The module has a database of its own, as test_audit_summary.py
does.
"""

import re
import uuid

import psycopg
import pytest
from psycopg.rows import dict_row
from starlette.testclient import TestClient

from kenweave import admin_cli, keys, login, members, users
from kenweave.db import make_pool
from kenweave.migrate import migrate
from kenweave.scope import hash_key
from kenweave.seed import DEV_KEYS, DEV_PASSWORD, load
from kenweave.web import security
from kenweave.web.app import build_ui_app

from . import license_util
from .conftest import ROOT, World, _fresh_database, login_as, make_key, set_db_settings, web_user

# The import must work when the repo holds the folder, as the audit tests do.
if (ROOT / "ee").is_dir():
    from kenweave_ee import shared_labels  # noqa: F401

pytestmark = pytest.mark.skipif(
    not (ROOT / "ee").is_dir(),
    reason="the shared label pages are in the paid ee/ folder, which this build does not hold",
)

HOST = "127.0.0.1:8091"
ORIGIN = f"http://{HOST}"

_SESSIONS: dict[str, tuple[str, str]] = {}


@pytest.fixture(scope="module")
def world():
    url = _fresh_database("people_ee_labels_test")
    with psycopg.connect(url, row_factory=psycopg.rows.dict_row) as conn:
        migrate(conn)
        ids = load(conn)
    return World(url, ids)


@pytest.fixture(scope="module")
def pool(world):
    pool = make_pool(world.conninfo)
    yield pool
    pool.close()


def make_client(pool, key=DEV_KEYS["ui"]):
    # The session of the ui key acts through the web key of the seed user `owner`
    # (the first path of web_user), as the tests of the audit summary do.
    app = build_ui_app(pool, hosts=(HOST, "localhost:8091"))
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    if key is not None:
        login_name, password = web_user(pool, key, _SESSIONS)
        login_as(client, login_name, password, ORIGIN)
    return client


def owner_client(pool):
    """A client logged in as the seed user `owner`, the admin of the install, through
    the real login route. The seed holds the dev password of the owner (step 2).

    The tests of the pages need the owner as a user, not as a copy of the scope:
    `web_user` may take its second path and make a new user, so the admin side of
    the tests logs in directly.
    """
    app = build_ui_app(pool, hosts=(HOST, "localhost:8091"))
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    login_as(client, "owner", DEV_PASSWORD, ORIGIN)
    return client


def token(client) -> str:
    """The CSRF token of the session, from the page of the shared labels."""
    html = client.get("/labels/shared").text
    match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', html)
    assert match
    return match.group(1)


def post(client, path, data):
    return client.post(path, data={"csrf_token": token(client), **data}, headers={"Origin": ORIGIN})


def user_id_of(conn, login) -> str:
    return str(
        conn.execute("SELECT id FROM users WHERE login_name = %s", (login,)).fetchone()["id"]
    )


def _user(conn, login, labels=()) -> str:
    """A new user with the private labels of the names. Return the user ID."""
    user_id = users.add_user(conn, login, full_name=login.title())
    for name in labels:
        keys.add_label(conn, name, user_id)
    return user_id


def _client_for(pool, conn, login):
    """A client logged in as the user. The helper makes a person key that mirrors the
    web key of the user, so web_user takes the first path and the session acts through
    the web key of the user (conftest). The mirror happens once per test, at the state
    of the web key at that moment; the scope of a request reads the web key again."""
    row = conn.execute(
        "SELECT k.user_id, k.access, k.fields, k.default_label_id,"
        " coalesce(array_agg(kl.label_id) FILTER (WHERE kl.label_id IS NOT NULL), '{}') AS labels"
        " FROM keys k LEFT JOIN key_labels kl ON kl.key_id = k.id"
        " WHERE k.user_id = (SELECT id FROM users WHERE login_name = %s) AND k.is_web_key"
        " GROUP BY k.id",
        (login,),
    ).fetchone()
    assert row is not None, f"the user {login} has no web key"
    raw = "ps_test_" + uuid.uuid4().hex
    make_key(
        conn,
        f"{login}-session",
        row["user_id"],
        access=row["access"],
        key_hash=hash_key(raw),
        fields=list(row["fields"]),
        default_label_id=row["default_label_id"],
        labels=[str(x) for x in row["labels"]],
        kind="person",
    )
    conn.commit()
    return make_client(pool, key=raw)


def _invite_id(conn, login, state="invited"):
    return str(
        conn.execute(
            "SELECT li.id FROM label_invites li JOIN users u ON u.id = li.user_id"
            " WHERE u.login_name = %s AND li.state = %s",
            (login, state),
        ).fetchone()["id"]
    )


# --- the page and the members ---------------------------------------------------------------


def test_the_page_shows_the_shared_label_to_the_members_and_the_admin(world, pool):
    # A member sees the labels of the memberships (plan line 68). The owner is
    # an admin member: the page shows the label with the admin role and the
    # invite form. The page shows the memberships of the user only, also for an
    # admin of the install (the review of PR 178); All shared labels holds all.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        owner_id = str(
            conn.execute("SELECT id FROM users WHERE login_name = 'owner'").fetchone()["id"]
        )
        _user(conn, "anna")
        crew = members.add_shared_label(conn, "crew", owner_id)
        invite_id = members.invite(conn, crew, user_id_of(conn, "anna"), invited_by=owner_id)
        members.accept_invite(conn, invite_id, user_id_of(conn, "anna"))
        conn.commit()

        anna = _client_for(pool, conn, "anna")
        html = anna.get("/labels/shared").text
        assert "crew" in html
        assert "anna" in html and "owner" in html
        assert "(member)" in html  # the role of the user of the page
        assert "Invite a user" not in html  # a member does not invite

        admin = owner_client(pool)
        html2 = admin.get("/labels/shared").text
        assert "crew" in html2
        assert "(admin)" in html2  # the owner is the admin member of the label
        assert "Invite a user" in html2
    finally:
        conn.rollback()
        conn.close()


def test_a_user_who_is_not_a_member_sees_no_shared_label(world, pool):
    # The leak rule (plan line 68): a user who is not a member does not see the
    # label. The page shows the empty state and no name of a shared label.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        owner_id = str(
            conn.execute("SELECT id FROM users WHERE login_name = 'owner'").fetchone()["id"]
        )
        members.add_shared_label(conn, "quint", owner_id)
        _user(conn, "iota")
        conn.commit()
        client = _client_for(pool, conn, "iota")
        html = client.get("/labels/shared").text
        assert "quint" not in html
        assert "No shared labels" in html
    finally:
        conn.rollback()
        conn.close()


# --- the invite, the accept and the refuse ---------------------------------------------------


def test_the_invite_and_accept_work_through_the_pages(world, pool):
    # The owner invites gamma through the page; gamma accepts through the page.
    # Change 3: the first label of gamma gives the web key the label, the default
    # and the write access.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        owner_id = str(
            conn.execute("SELECT id FROM users WHERE login_name = 'owner'").fetchone()["id"]
        )
        _user(conn, "gamma")
        guild = members.add_shared_label(conn, "guild", owner_id)
        conn.commit()

        admin = owner_client(pool)
        html = admin.get("/labels/shared").text
        assert "guild" in html and "Invite a user" in html
        answer = post(admin, "/labels/shared/invite", {"label": "guild", "user": "gamma"})
        assert answer.status_code == 303

        gamma = _client_for(pool, conn, "gamma")
        html = gamma.get("/labels/shared").text
        assert "My invites" in html and "guild" in html
        answer = post(gamma, "/labels/shared/accept", {"invite": _invite_id(conn, "gamma")})
        assert answer.status_code == 303

        # Change 3: the web key of gamma holds the label now, with the write access.
        web = conn.execute(
            "SELECT access, default_label_id, default_lost FROM keys"
            " WHERE user_id = (SELECT id FROM users WHERE login_name = 'gamma')"
            " AND is_web_key"
        ).fetchone()
        assert web["access"] == "write"
        assert str(web["default_label_id"]) == str(guild)
        assert not web["default_lost"]

        # gamma is a member now, and the invite is gone from the page.
        html = gamma.get("/labels/shared").text
        assert "guild" in html and "(member)" in html
        assert "My invites" not in html
    finally:
        conn.rollback()
        conn.close()


def test_the_refuse_works_through_the_pages(world, pool):
    # The invited user refuses: the invite closes, and the user gets no access.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        owner_id = str(
            conn.execute("SELECT id FROM users WHERE login_name = 'owner'").fetchone()["id"]
        )
        members.add_shared_label(conn, "trick", owner_id)
        _user(conn, "delta")
        invite_id = members.invite(conn, _shared_id(conn, "trick"), user_id_of(conn, "delta"))
        conn.commit()

        client = _client_for(pool, conn, "delta")
        html = client.get("/labels/shared").text
        assert "My invites" in html and "trick" in html
        answer = post(client, "/labels/shared/refuse", {"invite": invite_id})
        assert answer.status_code == 303
        state = conn.execute(
            "SELECT state FROM label_invites WHERE id = %s", (invite_id,)
        ).fetchone()
        assert state["state"] == "refused"
        html = client.get("/labels/shared").text
        assert "My invites" not in html
        assert "trick" not in html  # delta is no member: the label does not show
    finally:
        conn.rollback()
        conn.close()


def _shared_id(conn, name) -> str:
    return str(
        conn.execute(
            "SELECT la.label_id FROM label_access la JOIN entities e ON e.id = la.label_id"
            " WHERE la.kind = 'shared' AND e.display_name = %s",
            (name,),
        ).fetchone()["label_id"]
    )


def test_the_name_clash_fails_for_the_invited_user_only(world, pool):
    # Change 5 of the build plan: the invite of a user who holds a private label with
    # the same name shows no clash to the inviter. The accept of the invited user
    # fails with the message to the invited user only, and the accept works after the
    # rename of the private label.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        owner_id = str(
            conn.execute("SELECT id FROM users WHERE login_name = 'owner'").fetchone()["id"]
        )
        _user(conn, "kappa", labels=["home"])
        home = members.add_shared_label(conn, "home", owner_id)
        invite_id = members.invite(conn, home, user_id_of(conn, "kappa"), invited_by=owner_id)
        conn.commit()

        # The owner sees the open invite, and no clash (change 5).
        admin = owner_client(pool)
        html = admin.get("/labels/shared").text
        assert "kappa" in html
        assert "home" in html

        client = _client_for(pool, conn, "kappa")
        answer = post(client, "/labels/shared/accept", {"invite": invite_id})
        assert answer.status_code == 400
        assert "Rename it first" in answer.text

        # After the rename of the private label, the accept works.
        keys.rename_label(conn, "home", "home-old", user_id_of(conn, "kappa"))
        conn.commit()
        answer = post(client, "/labels/shared/accept", {"invite": invite_id})
        assert answer.status_code == 303
        assert members.can_use_label(conn, home, user_id_of(conn, "kappa"))
    finally:
        conn.rollback()
        conn.close()


# --- the end of a membership ----------------------------------------------------------------


def test_the_end_flow_takes_the_label_from_the_keys(world, pool):
    # Plan line 81: an admin of the label, or the member themself, ends a membership.
    # The end takes the label from each key of the user, in the one transaction of the
    # page (plan line 98). A member who is no admin of the label ends no membership of
    # another user.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        owner_id = str(
            conn.execute("SELECT id FROM users WHERE login_name = 'owner'").fetchone()["id"]
        )
        duo = members.add_shared_label(conn, "duo", owner_id)
        for login in ("epsilon", "zeta", "theta"):
            _user(conn, login)
            uid = user_id_of(conn, login)
            members.accept_invite(conn, members.invite(conn, duo, uid, invited_by=owner_id), uid)
        conn.commit()

        epsilon = _client_for(pool, conn, "epsilon")
        html = epsilon.get("/labels/shared").text
        assert "duo" in html and "End" in html

        # The member ends their own membership.
        answer = post(epsilon, "/labels/shared/end", {"label": "duo", "user": "epsilon"})
        assert answer.status_code == 303
        held = conn.execute(
            "SELECT count(*) AS n FROM key_labels kl JOIN keys k ON k.id = kl.key_id"
            " WHERE k.user_id = (SELECT id FROM users WHERE login_name = 'epsilon')"
            " AND kl.label_id = %s",
            (duo,),
        ).fetchone()["n"]
        assert held == 0
        assert not members.can_use_label(conn, duo, user_id_of(conn, "epsilon"))
        html = epsilon.get("/labels/shared").text
        assert "duo" not in html  # no member: the label does not show

        # The admin of the label ends the membership of another user.
        answer = post(owner_client(pool), "/labels/shared/end", {"label": "duo", "user": "zeta"})
        assert answer.status_code == 303
        assert not members.can_use_label(conn, duo, user_id_of(conn, "zeta"))

        # A member who is no admin ends no membership of another user.
        answer = post(epsilon, "/labels/shared/end", {"label": "duo", "user": "theta"})
        assert answer.status_code == 403
        assert members.can_use_label(conn, duo, user_id_of(conn, "theta"))
    finally:
        conn.rollback()
        conn.close()


def test_a_member_cannot_invite(world, pool):
    # Plan line 79: an admin of the install or an admin of the label invites. The
    # form hides for a member, and the route refuses the POST.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        owner_id = str(
            conn.execute("SELECT id FROM users WHERE login_name = 'owner'").fetchone()["id"]
        )
        quad = members.add_shared_label(conn, "quad", owner_id)
        _user(conn, "lambda")
        members.accept_invite(
            conn,
            members.invite(conn, quad, user_id_of(conn, "lambda"), invited_by=owner_id),
            user_id_of(conn, "lambda"),
        )
        conn.commit()
        client = _client_for(pool, conn, "lambda")
        html = client.get("/labels/shared").text
        assert "Invite a user" not in html
        answer = post(client, "/labels/shared/invite", {"label": "quad", "user": "owner"})
        assert answer.status_code == 403
    finally:
        conn.rollback()
        conn.close()


# --- the license and the CSRF ----------------------------------------------------------------


def test_the_gate_closes_the_pages_without_a_license(monkeypatch, pool):
    # Step 7 (the answer 1 of 2026-12-17): the gate is the license. Without a
    # license that allows more than one user, the pages do not start: a GET
    # gives the plain 404 of an unknown page. The old switch holds audit only
    # (part 3), so it does not open the multi-user pages.
    monkeypatch.delenv("KENWEAVE_LICENSE_KEY", raising=False)
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    client = owner_client(pool)
    assert client.get("/labels/shared").status_code == 404
    assert client.get("/admin/labels/shared").status_code == 404


def test_the_pages_open_with_a_license_that_allows_more_than_one_user(monkeypatch, pool):
    # With a license that holds users: 3, the gate is open and the pages start
    # (step 7, the answer 1 of 2026-12-17).
    monkeypatch.setenv("KENWEAVE_LICENSE_KEY", license_util.sign(users=3))
    monkeypatch.setenv("KENWEAVE_LICENSE_PUBLIC_KEY_PATH", str(license_util.PUBLIC_KEY_FILE))
    client = owner_client(pool)
    answer = client.get("/labels/shared")
    assert answer.status_code == 200
    assert "My shared labels" in answer.text


def test_the_shared_label_pages_show_their_card(monkeypatch, pool):
    # Step 3 of the help plan: the pages of ee/ get their card through the
    # hook (ee_hook.page_cards), as they get their routes. The card holds two
    # copies: the aside at the right and the fold below the heading (the plan,
    # part 1). The card texts hold no data of the store (the leak rule).
    monkeypatch.setenv("KENWEAVE_LICENSE_KEY", license_util.sign(users=3))
    monkeypatch.setenv("KENWEAVE_LICENSE_PUBLIC_KEY_PATH", str(license_util.PUBLIC_KEY_FILE))
    client = owner_client(pool)
    for path, text in (
        ("/labels/shared", "The shared labels where you are a member"),
        (
            "/admin/labels/shared",
            "All shared labels of the install, with the owner, the members and the open invites.",
        ),
    ):
        html = client.get(path).text
        assert text in html, path
        assert html.count('class="page-aside"') == 1, path
        assert html.count('class="page-fold"') == 1, path


def test_the_ee_cards_link_to_the_shared_labels_guide(monkeypatch, pool):
    # The cards of step 3 link to the paid guide Shared labels (the plan,
    # part 3): the guide shows with the license, and each link points to a
    # heading that exists (the test list of the plan).
    monkeypatch.setenv("KENWEAVE_LICENSE_KEY", license_util.sign(users=3))
    monkeypatch.setenv("KENWEAVE_LICENSE_PUBLIC_KEY_PATH", str(license_util.PUBLIC_KEY_FILE))
    client = owner_client(pool)
    guide = client.get("/help/shared-labels")
    assert guide.status_code == 200
    ids = set(re.findall(r'<h2 id="([^"]+)"', guide.text))
    assert {"share-a-label", "all-shared-labels"} <= ids
    for path, anchor in (
        ("/labels/shared", "share-a-label"),
        ("/admin/labels/shared", "all-shared-labels"),
    ):
        html = client.get(path).text
        aside = html[html.index('class="page-aside"') :]
        assert f'href="/help/shared-labels#{anchor}"' in aside, path
    # The guide shows in the list of /help with the license.
    index = client.get("/help").text
    assert "Shared labels" in index
    assert 'href="/help/shared-labels"' in index


def test_a_post_without_a_valid_token_fails(world, pool):
    # The core wraps the POST routes of the hook with the CSRF wrapper: a POST
    # without a valid token fails, also with a valid session (the plan, test line
    # 213). A request without a session goes to /login.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        owner_id = str(
            conn.execute("SELECT id FROM users WHERE login_name = 'owner'").fetchone()["id"]
        )
        members.add_shared_label(conn, "sext", owner_id)
        conn.commit()
        client = owner_client(pool)
        answer = client.post(
            "/labels/shared/invite",
            data={"csrf_token": "0" * 64, "label": "sext", "user": "owner"},
            headers={"Origin": ORIGIN},
        )
        assert answer.status_code == 403
        anon = make_client(pool, key=None)
        assert anon.get("/labels/shared").status_code == 303
    finally:
        conn.rollback()
        conn.close()


# --- the login after a one-time link, the nav and the notice (build of 2026-12-16) ---


def test_the_link_form_goes_to_the_shared_labels_with_an_open_invite(world, pool):
    # The build of 2026-12-16: with an open invite, the password form of the
    # one-time link redirects to /labels/shared, so the user sees the invite
    # right after the password works.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        owner_id = str(
            conn.execute("SELECT id FROM users WHERE login_name = 'owner'").fetchone()["id"]
        )
        _user(conn, "omicron")
        team = members.add_shared_label(conn, "team", owner_id)
        members.invite(conn, team, user_id_of(conn, "omicron"), invited_by=owner_id)
        token = login.make_link(conn, user_id_of(conn, "omicron"), login.utc_now())
        conn.commit()
        client = make_client(pool, key=None)
        html = client.get(f"/link/{token}").text
        form_token = re.search(r'name="csrf_token" value="([0-9a-f]+)"', html).group(1)
        r = client.post(
            f"/link/{token}",
            data={
                "csrf_token": form_token,
                "new_password": "circle-link-passw0rd",
                "confirm_password": "circle-link-passw0rd",
            },
            headers={"Origin": ORIGIN},
        )
        assert r.status_code == 303 and r.headers["location"] == "/labels/shared"
        assert security.SESSION_COOKIE in r.headers["set-cookie"]
        # The session of the link lands on the shared labels page, with the invite.
        html = client.get("/labels/shared").text
        assert "My invites" in html and "team" in html
    finally:
        conn.rollback()
        conn.close()


def test_the_nav_shows_the_count_of_the_invites_of_the_user(world, pool):
    # The build of 2026-12-16: the menu shows "My shared labels (n)" with the
    # open invites of the user of the session (the item names of 2026-12-17).
    # The count never holds the invites of another user.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        owner_id = str(
            conn.execute("SELECT id FROM users WHERE login_name = 'owner'").fetchone()["id"]
        )
        _user(conn, "mu")
        _user(conn, "nu")
        _user(conn, "xi")
        a = members.add_shared_label(conn, "nav-a", owner_id)
        b = members.add_shared_label(conn, "nav-b", owner_id)
        c = members.add_shared_label(conn, "nav-c", owner_id)
        d = members.add_shared_label(conn, "nav-d", owner_id)
        e = members.add_shared_label(conn, "nav-e", owner_id)
        members.invite(conn, a, user_id_of(conn, "mu"), invited_by=owner_id)
        members.invite(conn, b, user_id_of(conn, "mu"), invited_by=owner_id)
        members.invite(conn, c, user_id_of(conn, "nu"), invited_by=owner_id)
        members.invite(conn, d, user_id_of(conn, "nu"), invited_by=owner_id)
        members.invite(conn, e, user_id_of(conn, "nu"), invited_by=owner_id)
        # xi joins a label and holds no open invite: the menu item shows without
        # a count (the menus build of 2026-12-16).
        xi_invite = members.invite(conn, a, user_id_of(conn, "xi"), invited_by=owner_id)
        members.accept_invite(conn, xi_invite, user_id_of(conn, "xi"))
        conn.commit()
        # mu holds two open invites; nu holds three. The menu of mu shows two.
        mu = _client_for(pool, conn, "mu")
        html = mu.get("/").text
        assert "My shared labels (2)" in html
        assert "(3)" not in html
        # A member without open invites sees the item without a count.
        xi = _client_for(pool, conn, "xi")
        html = xi.get("/").text
        assert "My shared labels" in html
        assert "My shared labels (" not in html
    finally:
        conn.rollback()
        conn.close()


def test_the_notice_after_the_accept_shows_the_label_and_the_count(world, pool):
    # The addendum of 2026-12-16: after the accept, the page shows the notice
    # with the label and the count of the people of the label in the scope of
    # the session (only what the user can see), with the link to the people of
    # the label.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        owner_id = str(
            conn.execute("SELECT id FROM users WHERE login_name = 'owner'").fetchone()["id"]
        )
        _user(conn, "pi")
        circle = members.add_shared_label(conn, "circle", owner_id)
        p1 = conn.execute(
            "INSERT INTO entities (type, display_name) VALUES ('person', 'Notice One') RETURNING id"
        ).fetchone()["id"]
        p2 = conn.execute(
            "INSERT INTO entities (type, display_name) VALUES ('person', 'Notice Two') RETURNING id"
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)", (p1, circle)
        )
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)", (p2, circle)
        )
        members.invite(conn, circle, user_id_of(conn, "pi"), invited_by=owner_id)
        conn.commit()

        pi = _client_for(pool, conn, "pi")
        answer = post(pi, "/labels/shared/accept", {"invite": _invite_id(conn, "pi")})
        assert answer.status_code == 303
        assert answer.headers["location"] == f"/labels/shared?label={circle}"

        html = pi.get(f"/labels/shared?label={circle}").text
        assert "You now see the data of circle: 2 people." in html
        assert f'href="/?label={circle}"' in html
        assert "Open the people of this label" in html

        # The leak rule: a forged parameter with a label the key does not hold
        # shows no notice and no count.
        html = pi.get(f"/labels/shared?label={uuid.uuid4()}").text
        assert "You now see the data of" not in html
    finally:
        conn.rollback()
        conn.close()


def test_a_post_without_a_session_goes_to_the_login_without_next(pool):
    # The review of 2026-12-16: a POST without a session goes to /login without
    # `next`: the browser follows the login with a GET to the path, and a
    # POST-only route like this one would give 405.
    anon = make_client(pool, key=None)
    html = anon.get("/login").text
    form_token = re.search(r'name="csrf_token" value="([0-9a-f]+)"', html).group(1)
    r = anon.post(
        "/labels/shared/accept",
        data={"csrf_token": form_token, "invite": "x"},
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


# --- step 5: the share forms (the answer 6 of 2026-12-17) ---


def error_text(html: str) -> str:
    """The error message of the error page, for the leak checks below."""
    match = re.search(r'alert alert-error">([^<]*)</p>', html)
    assert match
    return match.group(1)


def _owner_id(conn) -> str:
    return str(conn.execute("SELECT id FROM users WHERE login_name = 'owner'").fetchone()["id"])


def _audit_rows(conn, tool: str, label_id: str) -> int:
    return conn.execute(
        "SELECT count(*) AS n FROM audit_log WHERE tool = %s AND target_id = %s",
        (tool, label_id),
    ).fetchone()["n"]


def test_the_share_form_shares_a_private_label(world, pool):
    # Step 5, the answer 6 (2026-12-17): the form "Share a label"
    # shares a private label the user owns. The owner becomes the first admin
    # member, as in step 3 (plan line 82). The form hides when the user has no
    # other private label.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        _user(conn, "s5share", labels=["s5share-priv"])
        conn.commit()
        client = _client_for(pool, conn, "s5share")
        html = client.get("/labels/shared").text
        assert 'id="share-label"' in html and "s5share-priv" in html
        answer = post(client, "/labels/shared/share", {"label": "s5share-priv"})
        assert answer.status_code == 303
        lab = _shared_id(conn, "s5share-priv")
        kind = conn.execute("SELECT kind FROM label_access WHERE label_id = %s", (lab,)).fetchone()[
            "kind"
        ]
        assert kind == "shared"
        # The owner is the first admin member (step 3), and the audit row
        # holds the action.
        assert members.is_label_admin(conn, lab, user_id_of(conn, "s5share"))
        assert _audit_rows(conn, "share_label", lab) == 1
        # The label shows on the page with the role of the user. The owner role
        # form hides: the owner is the only admin member.
        html = client.get("/labels/shared").text
        assert "s5share-priv" in html and "(admin)" in html
        assert f'id="owner-{lab}"' not in html
        assert 'id="share-label"' not in html  # no private label left
    finally:
        conn.rollback()
        conn.close()


def test_the_make_form_makes_and_shares_a_label(world, pool):
    # Step 5, the answer 6 (2026-12-17): the form "Make a shared
    # label" makes a private label and shares it in one transaction. The user
    # has no private label: the share form hides, the make form stays. Change
    # 3 of step 3: the first label gives the web key the write access.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        _user(conn, "s5make")
        conn.commit()
        client = _client_for(pool, conn, "s5make")
        html = client.get("/labels/shared").text
        assert 'id="share-label"' not in html
        assert "This user has no private label to share." in html
        answer = post(client, "/labels/shared/make", {"name": "s5make-shared"})
        assert answer.status_code == 303
        lab = _shared_id(conn, "s5make-shared")
        kind = conn.execute("SELECT kind FROM label_access WHERE label_id = %s", (lab,)).fetchone()[
            "kind"
        ]
        assert kind == "shared"
        # One transaction: the label, the membership and the two audit rows.
        assert members.is_label_admin(conn, lab, user_id_of(conn, "s5make"))
        assert _audit_rows(conn, "add_label", lab) == 1
        assert _audit_rows(conn, "share_label", lab) == 1
        web = conn.execute(
            "SELECT access FROM keys WHERE user_id = %s AND is_web_key",
            (user_id_of(conn, "s5make"),),
        ).fetchone()
        assert web["access"] == "write"
        html = client.get("/labels/shared").text
        assert "s5make-shared" in html and "(admin)" in html
    finally:
        conn.rollback()
        conn.close()


def test_the_share_clash_is_neutral(world, pool):
    # The answer 1 (2026-12-17): the store refuses a clash, and the
    # error text names no other user and does not say "shared". The leak rule
    # covers the make form and the share form of a private label.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        # The shared label of the install admin. The other user owns a private
        # label with the same name: the name rule allows it, the user does not
        # see the shared label (plan line 92).
        members.add_shared_label(conn, "s5clash", _owner_id(conn))
        _user(conn, "s5clashb", labels=["s5clash"])
        conn.commit()
        client = _client_for(pool, conn, "s5clashb")
        # The share form with the name of the shared label: neutral refusal.
        answer = post(client, "/labels/shared/share", {"label": "s5clash"})
        assert answer.status_code == 400
        text = error_text(answer.text)
        assert "not free" in text
        assert "shared" not in text
        assert "owner" not in text
        # The make form with the same name: the same neutral refusal.
        answer = post(client, "/labels/shared/make", {"name": "s5clash"})
        assert answer.status_code == 400
        assert error_text(answer.text) == text
        # A forged name that is no private label of the user: the answer of a
        # name that is not a private label of this user (the leak rule).
        answer = post(client, "/labels/shared/share", {"label": "nosuchlabel"})
        assert answer.status_code == 400
        assert "not a private label of this user" in error_text(answer.text)
    finally:
        conn.rollback()
        conn.close()


# --- step 5: the role of a member ---


def test_the_role_change_works_through_the_pages(world, pool):
    # Step 5: an admin of the label makes a member an admin, and an admin a
    # member. The form shows for an admin of the label only; the route checks
    # the right again.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        guild = members.add_shared_label(conn, "s5role", _owner_id(conn))
        for name in ("s5rolea", "s5roleb"):
            _user(conn, name)
            uid = user_id_of(conn, name)
            members.accept_invite(
                conn, members.invite(conn, guild, uid, invited_by=_owner_id(conn)), uid
            )
        conn.commit()
        admin = owner_client(pool)
        # The member s5rolea becomes an admin.
        answer = post(
            admin, "/labels/shared/role", {"label": "s5role", "user": "s5rolea", "role": "admin"}
        )
        assert answer.status_code == 303
        assert members.is_label_admin(conn, guild, user_id_of(conn, "s5rolea"))
        # The admin s5rolea becomes a member again: two admins stay.
        answer = post(
            admin, "/labels/shared/role", {"label": "s5role", "user": "s5rolea", "role": "member"}
        )
        assert answer.status_code == 303
        assert not members.is_label_admin(conn, guild, user_id_of(conn, "s5rolea"))
        assert _audit_rows(conn, "set_label_member_role", guild) == 2
        # A member sees no role form and the route refuses the POST.
        member = _client_for(pool, conn, "s5roleb")
        html = member.get("/labels/shared").text
        assert "Change role" not in html
        answer = post(
            member, "/labels/shared/role", {"label": "s5role", "user": "s5roleb", "role": "admin"}
        )
        assert answer.status_code == 403
        # The leak rule: a user who is not a member gets the same answer for an
        # unknown name and for a shared name that exists (the review of PR 169).
        _user(conn, "s5roleout")
        conn.commit()
        outsider = _client_for(pool, conn, "s5roleout")
        r1 = post(
            outsider,
            "/labels/shared/role",
            {"label": "s5role", "user": "s5roleb", "role": "admin"},
        )
        r2 = post(
            outsider,
            "/labels/shared/role",
            {"label": "nosuchlabel", "user": "s5roleb", "role": "admin"},
        )
        assert r1.status_code == r2.status_code == 403
        assert error_text(r1.text) == error_text(r2.text)
    finally:
        conn.rollback()
        conn.close()


def test_the_label_keeps_one_admin_on_a_role_change(world, pool):
    # The plan, part 2: the label keeps at least one admin. The demotion of the
    # last admin is refused, for any caller, on the web (the gap 1 of
    # 2026-12-17). The CLI gives the same refusal in test_the_cli_commands.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        lab = members.add_shared_label(conn, "s5rolast", _owner_id(conn))
        _user(conn, "s5rolast")
        uid = user_id_of(conn, "s5rolast")
        members.accept_invite(conn, members.invite(conn, lab, uid, invited_by=_owner_id(conn)), uid)
        members.set_member_role(conn, lab, uid, "admin")
        # The owner leaves: the label keeps one admin, s5rolast.
        members.end_membership(conn, lab, _owner_id(conn))
        conn.commit()
        client = _client_for(pool, conn, "s5rolast")
        answer = post(
            client,
            "/labels/shared/role",
            {"label": "s5rolast", "user": "s5rolast", "role": "member"},
        )
        assert answer.status_code == 400
        assert "The label keeps one admin." in error_text(answer.text)
        assert members.is_label_admin(conn, lab, uid)  # the role stayed
    finally:
        conn.rollback()
        conn.close()


def test_the_owner_keeps_the_admin_role(world, pool):
    # The answer 2 (2026-12-17): a role change on the owner is
    # refused. The owner row holds no role form on the page.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        lab = members.add_shared_label(conn, "s5rown", _owner_id(conn))
        _user(conn, "s5rown")
        uid = user_id_of(conn, "s5rown")
        members.accept_invite(conn, members.invite(conn, lab, uid, invited_by=_owner_id(conn)), uid)
        members.set_member_role(conn, lab, uid, "admin")
        conn.commit()
        client = _client_for(pool, conn, "s5rown")
        html = client.get("/labels/shared").text
        # The role form shows on the own row only: the owner row holds none.
        assert html.count("Change role") == 1
        answer = post(
            client, "/labels/shared/role", {"label": "s5rown", "user": "owner", "role": "member"}
        )
        assert answer.status_code == 400
        assert "The owner is an admin of the label." in error_text(answer.text)
        assert members.is_label_admin(conn, lab, _owner_id(conn))
    finally:
        conn.rollback()
        conn.close()


# --- step 5: the owner role ---


def test_the_owner_role_form_works(world, pool):
    # Step 5: the owner gives the owner role to another admin of the label. The
    # old owner keeps the membership (the answer 5 of 2026-12-17). A
    # label admin who is not the owner does not give the owner role.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        lab = members.add_shared_label(conn, "s5own", _owner_id(conn))
        _user(conn, "s5own")
        uid = user_id_of(conn, "s5own")
        members.accept_invite(conn, members.invite(conn, lab, uid, invited_by=_owner_id(conn)), uid)
        members.set_member_role(conn, lab, uid, "admin")
        conn.commit()
        admin = owner_client(pool)
        html = admin.get("/labels/shared").text
        assert "s5own" in html
        # The owner form of this label shows: the select holds s5own.
        assert f'id="owner-{lab}"' in html
        answer = post(admin, "/labels/shared/owner", {"label": "s5own", "user": "s5own"})
        assert answer.status_code == 303
        # The owner role moved; the old owner keeps the membership.
        assert members.label_owner(conn, lab) == uid
        assert members.is_label_admin(conn, lab, _owner_id(conn))
        assert _audit_rows(conn, "transfer_label_ownership", lab) == 1
        # The old owner sees no owner form for this label anymore; the new
        # owner does. The check names the form of this label, because the page
        # holds the forms of the other labels of the user too.
        assert f'id="owner-{lab}"' not in admin.get("/labels/shared").text
        new = _client_for(pool, conn, "s5own")
        assert f'id="owner-{lab}"' in new.get("/labels/shared").text
        # A label admin who is not the owner does not give the owner role: the
        # right check comes before the name check (the review of PR 169).
        answer = post(admin, "/labels/shared/owner", {"label": "s5own", "user": "owner"})
        assert answer.status_code == 403
        answer = post(admin, "/labels/shared/owner", {"label": "nosuchlabel", "user": "owner"})
        assert answer.status_code == 403
    finally:
        conn.rollback()
        conn.close()


def test_the_owner_role_to_a_member_is_refused(world, pool):
    # Step 5: the new owner must be an admin of the label. The error names the
    # fix: change the role first.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        lab = members.add_shared_label(conn, "s5ownm", _owner_id(conn))
        _user(conn, "s5ownm")
        uid = user_id_of(conn, "s5ownm")
        members.accept_invite(conn, members.invite(conn, lab, uid, invited_by=_owner_id(conn)), uid)
        conn.commit()
        admin = owner_client(pool)
        # The form hides: the owner is the only admin member. The check names
        # the form of this label, because the page holds the other labels too.
        assert f'id="owner-{lab}"' not in admin.get("/labels/shared").text
        answer = post(admin, "/labels/shared/owner", {"label": "s5ownm", "user": "s5ownm"})
        assert answer.status_code == 400
        assert "The new owner must be an admin of the label." in error_text(answer.text)
    finally:
        conn.rollback()
        conn.close()


def test_the_install_admin_gives_the_owner_role(world, pool):
    # Step 5, the answer 3 (2026-12-17): the form shows on each
    # shared label on the page of the install. The install admin gives the
    # owner role. A member gets the admin gate answer.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        lab = members.add_shared_label(conn, "s5owna", _owner_id(conn))
        _user(conn, "s5owna")
        uid = user_id_of(conn, "s5owna")
        members.accept_invite(conn, members.invite(conn, lab, uid, invited_by=_owner_id(conn)), uid)
        members.set_member_role(conn, lab, uid, "admin")
        _user(conn, "s5owngate")
        conn.commit()
        admin = owner_client(pool)
        html = admin.get("/admin/labels/shared").text
        assert "s5owna" in html
        # The owner role form shows on this label (the answer 3, 2026-12-17).
        assert f'id="admin-owner-{lab}"' in html
        answer = post(admin, "/admin/labels/shared/owner", {"label": "s5owna", "user": "s5owna"})
        assert answer.status_code == 303
        assert members.label_owner(conn, lab) == uid
        assert _audit_rows(conn, "transfer_label_ownership", lab) == 1
        # The gate: a member gets the admin answer, also for an unknown name.
        gate = _client_for(pool, conn, "s5owngate")
        r1 = post(gate, "/admin/labels/shared/owner", {"label": "s5owna", "user": "s5owna"})
        r2 = post(gate, "/admin/labels/shared/owner", {"label": "nosuchlabel", "user": "s5owna"})
        assert r1.status_code == r2.status_code == 403
        assert "role admin" in error_text(r1.text)
    finally:
        conn.rollback()
        conn.close()


def test_the_owner_left_mark(world, pool):
    # The answer 3 (2026-12-17): the page of the install marks the
    # labels where the owner is no longer an active member, and the owner role
    # form stays, with the member who stayed.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        lab = members.add_shared_label(conn, "s5left", _owner_id(conn))
        _user(conn, "s5left")
        uid = user_id_of(conn, "s5left")
        members.accept_invite(conn, members.invite(conn, lab, uid, invited_by=_owner_id(conn)), uid)
        members.set_member_role(conn, lab, uid, "admin")
        # The owner leaves: the label keeps one admin, s5left.
        members.end_membership(conn, lab, _owner_id(conn))
        conn.commit()
        html = owner_client(pool).get("/admin/labels/shared").text
        assert "The owner left." in html
        # The owner role form stays, with the member who stayed.
        assert f'id="admin-owner-{lab}"' in html
        # The install admin gives the owner role to the member who stayed.
        answer = post(
            owner_client(pool),
            "/admin/labels/shared/owner",
            {"label": "s5left", "user": "s5left"},
        )
        assert answer.status_code == 303
        assert members.label_owner(conn, lab) == uid
    finally:
        conn.rollback()
        conn.close()


# --- step 5: the guards of the review of PR 169 on the end ---


def test_the_end_guards_of_pr169(world, pool):
    # The guards of the review of PR 169 (plan line 217): an admin of the label
    # ends a member only; the owner and an admin of the install end any
    # membership. The member ends themself.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        lab = members.add_shared_label(conn, "s5end", _owner_id(conn))
        for name in ("s5enda", "s5endb", "s5endc"):
            _user(conn, name)
            uid = user_id_of(conn, name)
            members.accept_invite(
                conn, members.invite(conn, lab, uid, invited_by=_owner_id(conn)), uid
            )
        # s5enda and s5endb become admins of the label.
        members.set_member_role(conn, lab, user_id_of(conn, "s5enda"), "admin")
        members.set_member_role(conn, lab, user_id_of(conn, "s5endb"), "admin")
        conn.commit()
        a = _client_for(pool, conn, "s5enda")
        c = _client_for(pool, conn, "s5endc")
        # An admin of the label ends the owner: refused (guard 2).
        answer = post(a, "/labels/shared/end", {"label": "s5end", "user": "owner"})
        assert answer.status_code == 403
        assert "Only the owner or an admin of the install ends this membership." in answer.text
        # An admin of the label ends another admin: refused (guard 3).
        answer = post(a, "/labels/shared/end", {"label": "s5end", "user": "s5endb"})
        assert answer.status_code == 403
        assert "Only the owner or an admin of the install ends this membership." in answer.text
        # A member ends another member: refused.
        answer = post(c, "/labels/shared/end", {"label": "s5end", "user": "s5endb"})
        assert answer.status_code == 403
        assert "Only an admin of the label, or the member themself" in answer.text
        # An admin of the label ends a member: works.
        answer = post(a, "/labels/shared/end", {"label": "s5end", "user": "s5endc"})
        assert answer.status_code == 303
        assert not members.can_use_label(conn, lab, user_id_of(conn, "s5endc"))
        # The owner ends another admin: works (guard 3).
        answer = post(
            owner_client(pool), "/labels/shared/end", {"label": "s5end", "user": "s5endb"}
        )
        assert answer.status_code == 303
        assert not members.can_use_label(conn, lab, user_id_of(conn, "s5endb"))
    finally:
        conn.rollback()
        conn.close()


def test_an_install_admin_ends_the_last_admin(world, pool):
    # The gap 1 (2026-12-17): the rule "the label keeps at least one
    # admin" holds for each end and each caller. An install admin and the last
    # admin themself cannot end the last admin; the CLI gives the same refusal
    # in test_the_cli_commands.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        lab = members.add_shared_label(conn, "s5endl", _owner_id(conn))
        _user(conn, "s5endl")
        uid = user_id_of(conn, "s5endl")
        members.accept_invite(conn, members.invite(conn, lab, uid, invited_by=_owner_id(conn)), uid)
        members.set_member_role(conn, lab, uid, "admin")
        # The owner leaves: s5endl is the last admin of the label.
        members.end_membership(conn, lab, _owner_id(conn))
        conn.commit()
        # An install admin ends the last admin: refused.
        answer = post(
            owner_client(pool), "/labels/shared/end", {"label": "s5endl", "user": "s5endl"}
        )
        assert answer.status_code == 400
        assert "The label keeps one admin." in error_text(answer.text)
        # The last admin ends themself: the same refusal (guard 1).
        client = _client_for(pool, conn, "s5endl")
        answer = post(client, "/labels/shared/end", {"label": "s5endl", "user": "s5endl"})
        assert answer.status_code == 400
        assert "The label keeps one admin." in error_text(answer.text)
        assert members.can_use_label(conn, lab, uid)  # the membership stayed
    finally:
        conn.rollback()
        conn.close()


# --- step 5: the change back to private (the answer 1 of 2026-12-17) ---


def test_the_change_back_to_private(world, pool):
    # Step 5: an admin of the install changes a shared label back to private,
    # only when the label has one member and that member is the owner. The
    # owner keeps the label and every key holds it.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        # Two members: refused.
        lab2 = members.add_shared_label(conn, "s5priv2", _owner_id(conn))
        _user(conn, "s5priv2b")
        uid2 = user_id_of(conn, "s5priv2b")
        members.accept_invite(
            conn, members.invite(conn, lab2, uid2, invited_by=_owner_id(conn)), uid2
        )
        conn.commit()
        admin = owner_client(pool)
        answer = post(admin, "/admin/labels/shared/private", {"label": "s5priv2"})
        assert answer.status_code == 400
        assert "more than one member" in error_text(answer.text)
        # One member: the change works.
        lab1 = members.add_shared_label(conn, "s5priv1", _owner_id(conn))
        conn.commit()
        answer = post(admin, "/admin/labels/shared/private", {"label": "s5priv1"})
        assert answer.status_code == 303
        row = conn.execute("SELECT kind FROM label_access WHERE label_id = %s", (lab1,)).fetchone()
        assert row["kind"] == "private"
        assert _audit_rows(conn, "make_label_private", lab1) == 1
        # The membership ended, and the owner keeps the label and the key.
        held = conn.execute(
            "SELECT ended_at FROM label_members WHERE label_id = %s AND user_id = %s",
            (lab1, _owner_id(conn)),
        ).fetchone()
        assert held["ended_at"] is not None
        assert members.can_use_label(conn, lab1, _owner_id(conn))
        n = conn.execute(
            "SELECT count(*) AS n FROM key_labels kl JOIN keys k ON k.id = kl.key_id"
            " WHERE k.user_id = %s AND kl.label_id = %s",
            (_owner_id(conn), lab1),
        ).fetchone()["n"]
        assert n >= 1
        # The gate: a member gets the admin answer.
        gate = _client_for(pool, conn, "s5priv2b")
        answer = post(gate, "/admin/labels/shared/private", {"label": "s5priv1"})
        assert answer.status_code == 403
    finally:
        conn.rollback()
        conn.close()


def test_the_change_back_to_private_needs_the_owner(world, pool):
    # The answer 1 (2026-12-17): the single member must be the owner.
    # When the owner left, the install admin gives the owner role first.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        lab = members.add_shared_label(conn, "s5priv3", _owner_id(conn))
        _user(conn, "s5priv3b")
        uid = user_id_of(conn, "s5priv3b")
        members.accept_invite(conn, members.invite(conn, lab, uid, invited_by=_owner_id(conn)), uid)
        members.set_member_role(conn, lab, uid, "admin")
        # The owner leaves: s5priv3b is the one member, and not the owner.
        members.end_membership(conn, lab, _owner_id(conn))
        conn.commit()
        admin = owner_client(pool)
        answer = post(admin, "/admin/labels/shared/private", {"label": "s5priv3"})
        assert answer.status_code == 400
        assert "Give the owner role to the member first." in error_text(answer.text)
        # The install admin gives the owner role, then the change works.
        answer = post(admin, "/admin/labels/shared/owner", {"label": "s5priv3", "user": "s5priv3b"})
        assert answer.status_code == 303
        answer = post(admin, "/admin/labels/shared/private", {"label": "s5priv3"})
        assert answer.status_code == 303
        row = conn.execute("SELECT kind FROM label_access WHERE label_id = %s", (lab,)).fetchone()
        assert row["kind"] == "private"
    finally:
        conn.rollback()
        conn.close()


# --- the review of PR 181 (2026-12-17): the two fixes ---


def test_the_change_back_to_private_revokes_the_open_invites(world, pool):
    # The review of PR 181, point 1: the change back to private revokes the
    # open invites of the label in the same transaction. An accept of an old
    # invite fails with the answer of an invite that is not open, and the
    # invited user joins no private label of the owner and sees no record.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        _user(conn, "s5privinv")
        uid = user_id_of(conn, "s5privinv")
        lab = members.add_shared_label(conn, "s5privinv-lab", _owner_id(conn))
        invite_id = members.invite(conn, lab, uid, invited_by=_owner_id(conn))
        conn.commit()
        # The install admin changes the label back to private: the owner is
        # the single member, so the guards pass.
        admin = owner_client(pool)
        answer = post(admin, "/admin/labels/shared/private", {"label": "s5privinv-lab"})
        assert answer.status_code == 303
        # The open invite is revoked, in the same transaction.
        row = conn.execute(
            "SELECT state, responded_at FROM label_invites WHERE id = %s", (invite_id,)
        ).fetchone()
        assert row["state"] == "revoked"
        assert row["responded_at"] is not None
        # The accept of the old invite fails with the answer of an invite that
        # is not open (the leak rule: the same text).
        client = _client_for(pool, conn, "s5privinv")
        answer = post(client, "/labels/shared/accept", {"invite": invite_id})
        assert answer.status_code == 404
        assert "No open invite" in error_text(answer.text)
        # The invited user sees no record of the label: the page holds no
        # invite, the keys hold no label of it, and the user cannot use it.
        html = client.get("/labels/shared").text
        assert "s5privinv-lab" not in html
        assert "My invites" not in html
        held = conn.execute(
            "SELECT count(*) AS n FROM key_labels kl JOIN keys k ON k.id = kl.key_id"
            " WHERE k.user_id = %s AND kl.label_id = %s",
            (uid, lab),
        ).fetchone()["n"]
        assert held == 0
        assert not members.can_use_label(conn, lab, uid)
    finally:
        conn.rollback()
        conn.close()


def test_the_kind_check_stops_an_accept_of_a_private_label(world, pool):
    # The review of PR 181, point 1: the accept locks the label row and checks
    # the kind. A label that is private gives the answer of an invite that is
    # not open, also when an open invite row still exists. The test builds that
    # state with SQL, as a store of the step 3 code can hold it.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        _user(conn, "s5privkind")
        uid = user_id_of(conn, "s5privkind")
        lab = members.add_shared_label(conn, "s5privkind-lab", _owner_id(conn))
        invite_id = members.invite(conn, lab, uid, invited_by=_owner_id(conn))
        conn.execute("UPDATE label_access SET kind = 'private' WHERE label_id = %s", (lab,))
        conn.commit()
        client = _client_for(pool, conn, "s5privkind")
        answer = post(client, "/labels/shared/accept", {"invite": invite_id})
        assert answer.status_code == 404
        assert "No open invite" in error_text(answer.text)
        assert not members.can_use_label(conn, lab, uid)
    finally:
        conn.rollback()
        conn.close()


def test_an_owner_who_left_has_no_owner_rights(world, pool):
    # The review of PR 181, point 2: the owner rights need an active
    # membership. An owner who ended their own membership keeps the owner row,
    # but the end route and the owner role route refuse them. The admin of the
    # install keeps the owner form for this case (the answer 3).
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        # The owner of the label is a normal user, not an admin of the install.
        _user(conn, "s5gone")
        _user(conn, "s5gone2")
        owner_uid = user_id_of(conn, "s5gone")
        other_uid = user_id_of(conn, "s5gone2")
        lab = members.add_shared_label(conn, "s5gone-lab", owner_uid)
        members.accept_invite(
            conn, members.invite(conn, lab, other_uid, invited_by=owner_uid), other_uid
        )
        # The other user becomes an admin, so the owner can end themself: the
        # label keeps one admin (the gap 1 rule).
        members.set_member_role(conn, lab, other_uid, "admin")
        conn.commit()
        # The owner ends their own membership through the page.
        client = _client_for(pool, conn, "s5gone")
        answer = post(client, "/labels/shared/end", {"label": "s5gone-lab", "user": "s5gone"})
        assert answer.status_code == 303
        assert not members.can_use_label(conn, lab, owner_uid)
        # The owner row stays: the user is the owner but no member (answer 3).
        assert members.label_owner(conn, lab) == owner_uid
        # The end of another membership: the forbidden answer of a user without
        # the right (the leak rule: the same text as for a member).
        answer = post(client, "/labels/shared/end", {"label": "s5gone-lab", "user": "s5gone2"})
        assert answer.status_code == 403
        assert "ends a membership" in error_text(answer.text)
        assert members.can_use_label(conn, lab, other_uid)
        # The owner role route: the same forbidden answer.
        answer = post(client, "/labels/shared/owner", {"label": "s5gone-lab", "user": "s5gone2"})
        assert answer.status_code == 403
        assert "gives the owner role" in error_text(answer.text)
        assert members.label_owner(conn, lab) == owner_uid
        # The admin of the install keeps the owner form for this case (the
        # answer 3): the admin gives the owner role to the active admin member.
        admin = owner_client(pool)
        answer = post(
            admin, "/admin/labels/shared/owner", {"label": "s5gone-lab", "user": "s5gone2"}
        )
        assert answer.status_code == 303
        assert members.label_owner(conn, lab) == other_uid
    finally:
        conn.rollback()
        conn.close()


# --- step 5: the policy of a shared label ---


def test_the_policy_form_of_a_shared_label(world, pool):
    # Step 5: an admin of the label sets the policy of a shared label (in step
    # 3 only an admin of the install did). The service checks the values and
    # writes the audit row. A member sees no form and the route refuses.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        lab = members.add_shared_label(conn, "s5pol", _owner_id(conn))
        _user(conn, "s5polm")
        uid = user_id_of(conn, "s5polm")
        members.accept_invite(conn, members.invite(conn, lab, uid, invited_by=_owner_id(conn)), uid)
        _user(conn, "s5polout")
        conn.commit()
        admin = owner_client(pool)
        html = admin.get("/labels/shared").text
        assert "Save the policy" in html
        answer = post(
            admin,
            "/labels/shared/policy",
            {
                "label": "s5pol",
                "review_web_days": "30",
                "notice_days": "14",
                "policy_url": "https://example.com/s5pol",
            },
        )
        assert answer.status_code == 303
        policy = members.label_policy(conn, lab)
        assert policy["review_web_days"] == 30 and policy["notice_days"] == 14
        assert _audit_rows(conn, "set_label_policy", lab) == 1
        # The form shows the saved values.
        html = admin.get("/labels/shared").text
        assert 'name="review_web_days" value="30"' in html
        # Clear the policy.
        answer = post(admin, "/labels/shared/policy/clear", {"label": "s5pol"})
        assert answer.status_code == 303
        assert members.label_policy(conn, lab) is None
        assert _audit_rows(conn, "clear_label_policy", lab) == 1
        # A member sees no policy form and the route refuses the POST.
        member = _client_for(pool, conn, "s5polm")
        html = member.get("/labels/shared").text
        assert "Save the policy" not in html
        answer = post(member, "/labels/shared/policy", {"label": "s5pol", "review_web_days": "5"})
        assert answer.status_code == 403
        # The leak rule: a user who is not a member gets the same answer for an
        # unknown name and for a shared name that exists (the review of PR 169).
        outsider = _client_for(pool, conn, "s5polout")
        r1 = post(outsider, "/labels/shared/policy", {"label": "s5pol", "review_web_days": "5"})
        r2 = post(
            outsider, "/labels/shared/policy", {"label": "nosuchlabel", "review_web_days": "5"}
        )
        assert r1.status_code == r2.status_code == 403
        assert error_text(r1.text) == error_text(r2.text)
    finally:
        conn.rollback()
        conn.close()


# --- step 5: the invite login (the answer 2 of 2026-12-17) ---


def test_the_invite_login_gives_the_same_error(world, pool):
    # The answer 2 (2026-12-17): an unknown login and a disabled
    # login give the same error text, and the page shows a typed login, no
    # list of the users.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        members.add_shared_label(conn, "s5inv", _owner_id(conn))
        _user(conn, "s5invdis")
        users.disable_user(conn, "s5invdis")
        conn.commit()
        admin = owner_client(pool)
        r1 = post(admin, "/labels/shared/invite", {"label": "s5inv", "user": "nosuchuser"})
        r2 = post(admin, "/labels/shared/invite", {"label": "s5inv", "user": "s5invdis"})
        assert r1.status_code == r2.status_code == 400
        assert "No active user with this login name." in error_text(r1.text)
        # The same page text: the answer names no user existence.
        assert r1.text == r2.text
        # The invite form holds a typed login (an input), no list of the
        # users. The role select stays; the login is typed (the answer 2).
        html = admin.get("/labels/shared").text
        start = html.index('action="/labels/shared/invite"')
        invite_form = html[start : html.index("</form>", start)]
        assert re.search(r'<input[^>]*name="user"', invite_form)
        assert not re.search(r'<select[^>]*name="user"', invite_form)
        # An active user is invited as before.
        _user(conn, "s5invok")
        conn.commit()
        answer = post(admin, "/labels/shared/invite", {"label": "s5inv", "user": "s5invok"})
        assert answer.status_code == 303
    finally:
        conn.rollback()
        conn.close()


# --- step 5: the banner and the login (the build prompt) ---


def test_the_banner_of_the_open_invites(world, pool):
    # Step 5: the banner shows on each page while the user has open invites,
    # with the count and the link. The page My shared labels shows no banner.
    # The banner names no label and no user who invited (the leak rule). The
    # count comes from the page context, so the banner adds no query.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        _user(conn, "s5ban")
        a = members.add_shared_label(conn, "s5ban-a", _owner_id(conn))
        b = members.add_shared_label(conn, "s5ban-b", _owner_id(conn))
        members.invite(conn, a, user_id_of(conn, "s5ban"), invited_by=_owner_id(conn))
        members.invite(conn, b, user_id_of(conn, "s5ban"), invited_by=_owner_id(conn))
        conn.commit()
        client = _client_for(pool, conn, "s5ban")
        # Two invites: the plural text and the link. The banner names no label.
        html = client.get("/").text
        assert "You have 2 open invites to shared labels." in html
        assert '<a href="/labels/shared">Open My shared labels</a>' in html
        assert "s5ban-a" not in html and "s5ban-b" not in html
        assert "owner" not in html.split("<main>")[1].split("</p>")[0]
        html = client.get("/keys").text
        assert "You have 2 open invites to shared labels." in html
        # Accept one invite: one open invite stays, the singular text.
        inv_a = conn.execute(
            "SELECT li.id FROM label_invites li JOIN entities e ON e.id = li.label_id"
            " WHERE li.state = 'invited' AND e.display_name = 's5ban-a'",
        ).fetchone()["id"]
        answer = post(client, "/labels/shared/accept", {"invite": str(inv_a)})
        assert answer.status_code == 303
        html = client.get("/").text
        assert "You have 1 open invite to a shared label." in html
        # The page My shared labels shows no banner.
        html = client.get("/labels/shared").text
        assert "You have" not in html
        # Zero invites: no banner.
        _user(conn, "s5banzero")
        conn.commit()
        zero = _client_for(pool, conn, "s5banzero")
        assert "open invite" not in zero.get("/").text
        # A visitor without a session sees no banner.
        assert "open invite" not in make_client(pool, key=None).get("/login").text
    finally:
        conn.rollback()
        conn.close()


def test_the_login_goes_to_the_shared_labels_with_an_open_invite(world, pool):
    # Step 5: after a login without `next`, the store goes to /labels/shared
    # when the user has open invites (the one-time link did this already; one
    # helper for both). With `next` the page stays; without an invite the
    # start page stays.
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        _user(conn, "s5log")
        _user(conn, "s5log2")
        lab = members.add_shared_label(conn, "s5log-lab", _owner_id(conn))
        members.invite(conn, lab, user_id_of(conn, "s5log"), invited_by=_owner_id(conn))
        for name in ("s5log", "s5log2"):
            conn.execute(
                "UPDATE users SET password_hash = %s WHERE login_name = %s",
                (login.hash_password(DEV_PASSWORD), name),
            )
        conn.commit()

        def login_with(name: str, next_value: str | None) -> str:
            client = make_client(pool, key=None)
            html = client.get("/login").text
            token = re.search(r'name="csrf_token" value="([0-9a-f]+)"', html).group(1)
            data = {"csrf_token": token, "login_name": name, "password": DEV_PASSWORD}
            if next_value is not None:
                data["next"] = next_value
            answer = client.post("/login", data=data, headers={"Origin": ORIGIN})
            assert answer.status_code == 303
            return answer.headers["location"]

        # The user with an open invite goes to the shared labels page.
        assert login_with("s5log", None) == "/labels/shared"
        # The user without an invite goes to the start page.
        assert login_with("s5log2", None) == "/"
        # `next` wins over the invite.
        assert login_with("s5log", "/keys") == "/keys"
    finally:
        conn.rollback()
        conn.close()


# --- step 5: the CLI commands (the CLI must stay complete) ---


def test_the_cli_commands_of_step_5(world, monkeypatch, capsys):
    # Each action keeps a CLI command (the plan, step 5): labels role, labels
    # owner and labels private. The last-admin guard and the owner rule are the
    # same checks in members.py, for the CLI and for the pages (the gap 1 and
    # the answer 4 of 2026-12-17).
    set_db_settings(monkeypatch, world)
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        lab = members.add_shared_label(conn, "s5cli-lab", _owner_id(conn))
        _user(conn, "s5cli")
        uid = user_id_of(conn, "s5cli")
        members.accept_invite(conn, members.invite(conn, lab, uid, invited_by=_owner_id(conn)), uid)
        conn.commit()
        # labels role: the member becomes an admin.
        code = admin_cli.run(["labels", "role", "s5cli-lab", "--user", "s5cli", "--role", "admin"])
        assert code == 0
        assert members.is_label_admin(conn, lab, uid)
        # The owner rule: a role change on the owner is refused.
        code = admin_cli.run(["labels", "role", "s5cli-lab", "--user", "owner", "--role", "member"])
        assert code == 1
        assert "The owner is an admin of the label." in capsys.readouterr().err
        # labels owner: the admin becomes the owner; the old owner keeps the
        # membership.
        code = admin_cli.run(["labels", "owner", "s5cli-lab", "--user", "s5cli"])
        assert code == 0
        assert members.label_owner(conn, lab) == uid
        assert members.is_label_admin(conn, lab, _owner_id(conn))
        # The new owner must be an admin of the label.
        code = admin_cli.run(["labels", "owner", "s5cli-lab", "--user", "nosuchuser"])
        assert code == 1
        capsys.readouterr()
        # labels private: with two members refused.
        code = admin_cli.run(["labels", "private", "s5cli-lab"])
        assert code == 1
        assert "more than one member" in capsys.readouterr().err
        # The old owner leaves: s5cli is the last admin of the label.
        members.end_membership(conn, lab, _owner_id(conn))
        conn.commit()
        # The last-admin guard: the operator cannot end the last admin.
        code = admin_cli.run(["labels", "end", "s5cli-lab", "--user", "s5cli"])
        assert code == 1
        assert "The label keeps one admin." in capsys.readouterr().err
        # labels private: with one member the change works.
        code = admin_cli.run(["labels", "private", "s5cli-lab"])
        assert code == 0
        row = conn.execute("SELECT kind FROM label_access WHERE label_id = %s", (lab,)).fetchone()
        assert row["kind"] == "private"
    finally:
        conn.rollback()
        conn.close()
