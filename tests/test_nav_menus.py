"""The tests of the menus build (2026-12-16): the user menu and the Settings
menu in the header, the page All keys (/admin/keys) and the page All shared
labels (/admin/labels/shared). The item names and the style follow the build
of 2026-12-17: "My ..." in the user menu, "All ..." in the Settings menu.

The scenario tests follow the roles: an admin of the install, a member with a
shared label, a member without a shared label, a member with an open invite, and
the free install with one admin user (the addendum). Every check that guards
the leak rule names the rule in a comment, as the repo rules hold.

The password values of these tests are built at runtime, as the rule of the
secret masking in AGENTS.md holds for a fake secret of a test.
"""

import re
import uuid

import psycopg
import pytest
from psycopg.rows import dict_row

from kenweave import ee_hook, keys, login, members, seed, users
from kenweave.db import make_pool
from kenweave.migrate import migrate

from . import license_util
from .conftest import ROOT, World, _fresh_database, login_as
from .test_web import ORIGIN, make_client, post


@pytest.fixture(scope="module")
def world():
    url = _fresh_database("people_nav_menus_test")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        ids = seed.load(conn)
    return World(url, ids)


@pytest.fixture(scope="module")
def pool(world):
    pool = make_pool(world.conninfo)
    yield pool
    pool.close()


@pytest.fixture(scope="module")
def single_world():
    """The free install of the addendum: one admin user, and no seed."""
    url = _fresh_database("people_nav_menus_single")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        user_id = users.add_user(conn, login="solo", full_name="Solo Admin", role="admin")
        users.make_web_key(conn, user_id)
        conn.execute(
            "UPDATE users SET password_hash = %s WHERE id = %s",
            (login.hash_password(seed.DEV_PASSWORD), user_id),
        )
        conn.commit()
    return World(url, {})


@pytest.fixture(scope="module")
def single_pool(single_world):
    pool = make_pool(single_world.conninfo)
    yield pool
    pool.close()


def _member(pool, world, *, private=None, shared=None, invite_only=False):
    """A member user with the dev password of the seed. ``private`` makes a
    private label; ``shared`` invites the user to a shared label of the owner
    and joins it, or only invites with ``invite_only``. Return (client, name)."""
    name = f"nm-{uuid.uuid4().hex[:8]}"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        user_id = users.add_user(conn, login=name, full_name="Nav Menus Test", role="member")
        if private is not None:
            keys.add_label(conn, private, user_id)
        users.make_web_key(conn, user_id)
        if shared is not None:
            owner_id = str(world.ids["user:owner"])
            label_id = members.add_shared_label(conn, shared, owner_id)
            invite_id = members.invite(conn, label_id, user_id, invited_by=owner_id)
            if not invite_only:
                members.accept_invite(conn, invite_id, user_id)
        conn.execute(
            "UPDATE users SET password_hash = %s WHERE id = %s",
            (login.hash_password(seed.DEV_PASSWORD), user_id),
        )
        conn.commit()
    client = make_client(pool, key=None)
    login_as(client, name, seed.DEV_PASSWORD, ORIGIN)
    return client, name


def _right(html: str) -> str:
    """The right part of the nav bar: the menus and the theme toggle."""
    return html[html.index('class="navbar-end"') :]


# --- the menus of the header -------------------------------------------------------------------


@pytest.mark.skipif(
    not (ROOT / "ee").is_dir(),
    reason="the paid features need the ee/ folder, which this build does not hold",
)
def test_an_admin_sees_the_user_menu_and_the_settings_menu(pool, world, monkeypatch):
    # Scenario 1: the admin of the install sees the user menu and the Settings
    # menu. The Settings menu holds All shared labels, All users and All keys;
    # a license without the audit feature holds no Audit log. Step 7: the
    # multi-user pages need a license that allows more than one user, so the
    # test signs a token with users instead of clearing the license.
    monkeypatch.setenv("KENWEAVE_LICENSE_KEY", license_util.sign(users=10))
    monkeypatch.setenv("KENWEAVE_LICENSE_PUBLIC_KEY_PATH", str(license_util.PUBLIC_KEY_FILE))
    monkeypatch.delenv("KENWEAVE_PAID", raising=False)
    # The seed world holds the owner only, and the item "All keys" shows with
    # more than one user (the addendum): the test makes a second user.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        users.add_user(conn, login=f"extra-{uuid.uuid4().hex[:6]}", full_name="Extra User")
        conn.commit()
    right = _right(make_client(pool).get("/").text)
    assert "Settings" in right
    # Step 1 of the help plan: the item General shows for the admin of the
    # install, and it is the one item that does not start with "All".
    assert '<a href="/admin/general">General</a>' in right
    assert '<a href="/admin/labels/shared">All shared labels</a>' in right
    assert '<a href="/admin/users">All users</a>' in right
    assert '<a href="/admin/keys">All keys</a>' in right
    assert '<a href="/audit">Audit log</a>' not in right
    # The user menu holds the items of every user, in the order of the build.
    # Help is a plain link at the right of the bar, not an item of the menu.
    assert '<a href="/keys">My keys</a>' in right
    assert '<a href="/labels">My labels</a>' in right
    assert '<a href="/help" class="nav-help">Help</a>' in right
    assert '<a href="/password">Change password</a>' in right
    assert 'action="/logout"' in right
    order = [
        right.index('<a href="/keys">My keys</a>'),
        right.index('<a href="/labels">My labels</a>'),
        right.index('<a href="/password">Change password</a>'),
        right.index('action="/logout"'),
    ]
    assert order == sorted(order)
    # The trigger is the login name of the user of the session.
    assert "owner" in right.split("<summary")[1]


def test_the_two_menus_share_one_name(pool, world, monkeypatch):
    # Review of PR 176, point 1: both <details> carry the same name attribute,
    # so the browser closes one menu when the other opens. The accordion needs
    # no script, as the CSP script-src 'self' holds. Step 7: the multi-user
    # pages need a license that allows more than one user, so the test signs a
    # token with users instead of clearing the license.
    monkeypatch.setenv("KENWEAVE_LICENSE_KEY", license_util.sign(users=10))
    monkeypatch.setenv("KENWEAVE_LICENSE_PUBLIC_KEY_PATH", str(license_util.PUBLIC_KEY_FILE))
    monkeypatch.delenv("KENWEAVE_PAID", raising=False)
    # The seed world holds the owner only. Step 1 of the help plan: the
    # Settings menu always shows for an admin, because General is a core item.
    # The test makes a second user for the item "All keys".
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        users.add_user(conn, login=f"extra-{uuid.uuid4().hex[:6]}", full_name="Extra User")
        conn.commit()
    right = _right(make_client(pool).get("/").text)
    assert right.count('name="navmenu"') == 2


def test_an_admin_sees_audit_with_the_license(pool, monkeypatch):
    # Scenario 1, the license: the Settings menu holds the Audit log item when
    # the license allows it. The old switch of the release counts, as the tests
    # of the audit summary hold.
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    right = _right(make_client(pool).get("/").text)
    assert '<a href="/audit">Audit log</a>' in right


@pytest.mark.skipif(
    not (ROOT / "ee").is_dir(),
    reason="the paid features need the ee/ folder, which this build does not hold",
)
def test_a_member_with_a_shared_label_sees_the_user_menu_only(pool, world):
    # Scenario 2: the member with a shared label sees the user menu with
    # "My shared labels", and no Settings menu. The admin pages give the gate
    # answer, the same as /admin/keys/{key_id} gives for a member.
    member, _name = _member(pool, world, shared="menushared")
    html = member.get("/").text
    assert '<a href="/labels/shared">My shared labels</a>' in html
    assert "Settings" not in html
    assert "/admin" not in html
    r1 = member.get("/admin/keys")
    r2 = member.get("/admin/labels/shared")
    assert r1.status_code == 403 and r2.status_code == 403
    # The leak rule: the gate text names the role, and no label or key name.
    assert "role admin" in r1.text
    assert "menushared" not in r1.text and "menushared" not in r2.text


@pytest.mark.skipif(
    not (ROOT / "ee").is_dir(),
    reason="the paid features need the ee/ folder, which this build does not hold",
)
def test_a_member_without_a_shared_label_sees_the_shared_labels_item(pool, world):
    # Step 5 (the review of PR 178): the item "My shared labels" shows for each
    # user with the paid pages, also without a membership: each user can share
    # a label now. The member opens the page and makes a shared label there.
    member, _name = _member(pool, world)
    html = member.get("/").text
    assert '<a href="/labels/shared">My shared labels</a>' in html
    assert member.get("/labels/shared").status_code == 200


@pytest.mark.skipif(
    not (ROOT / "ee").is_dir(),
    reason="the paid features need the ee/ folder, which this build does not hold",
)
def test_the_shared_labels_page_of_an_install_admin_shows_the_memberships_only(
    pool, world, monkeypatch
):
    # Step 5 (the review of PR 178): "My shared labels" shows the memberships
    # and the invites of the user only, also for an admin of the install.
    # "All shared labels" shows all shared labels.
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    member, name = _member(pool, world)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        member_id = str(
            conn.execute("SELECT id FROM users WHERE login_name = %s", (name,)).fetchone()["id"]
        )
        # The label of the member: the install admin (the seed owner) is not a
        # member of it.
        members.add_shared_label(conn, "nm-adminonly", member_id)
        conn.commit()
    admin = make_client(pool)
    # The leak rule: the page of the user holds the memberships of the user
    # only; the install admin sees no label where they are no member.
    assert "nm-adminonly" not in admin.get("/labels/shared").text
    assert "nm-adminonly" in admin.get("/admin/labels/shared").text


@pytest.mark.skipif(
    not (ROOT / "ee").is_dir(),
    reason="the paid features need the ee/ folder, which this build does not hold",
)
def test_a_member_with_an_open_invite_sees_the_count(pool, world):
    # Scenario 4: the open invite shows in the menu item and on the trigger, as
    # "name (1)". The member can open the page and answer the invite.
    member, name = _member(pool, world, shared="inviteonly", invite_only=True)
    html = member.get("/").text
    # The web key of the member is read (the member holds no label yet): the
    # trigger holds the mark "(read only)" between the name and the count.
    assert re.search(rf"{re.escape(name)}( \(read only\))? \(1\)", html)
    assert "My shared labels (1)" in html
    assert member.get("/labels/shared").status_code == 200


# --- the leak rules ----------------------------------------------------------------------------


def test_the_user_keys_page_hides_the_private_label_of_another_user(pool, world):
    # The leak rule (step 4, plan part 4): the page All keys shows the name,
    # the user, the kind and the state only. A label name can be a private
    # name, so the admin page and its HTML hold no label name of another user.
    member, name = _member(pool, world, private="privb")
    r = post(
        member,
        "/keys",
        {
            "name": "bkey",
            "access": "read",
            "labels": "privb",
            "fields": "",
            "default_label": "",
            "password": seed.DEV_PASSWORD,
        },
    )
    assert r.status_code == 200
    html = make_client(pool).get("/admin/keys").text
    assert "privb" not in html
    assert "<code>bkey</code>" in html
    assert f"<td>{name}</td>" in html


@pytest.mark.skipif(
    not (ROOT / "ee").is_dir(),
    reason="the paid features need the ee/ folder, which this build does not hold",
)
def test_the_shared_labels_page_hides_a_private_label(pool, world):
    # The leak rule (the plan rule): private labels never show on the page of
    # the install, also not in its HTML or in an error text. The shared label
    # shows with its owner, its members and its open invites.
    _, name = _member(pool, world, private="privb2")
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        b_id = str(
            conn.execute("SELECT id FROM users WHERE login_name = %s", (name,)).fetchone()["id"]
        )
        owner_id = str(world.ids["user:owner"])
        label_id = members.add_shared_label(conn, "sharedx", owner_id)
        members.invite(conn, label_id, b_id, invited_by=owner_id)
        conn.commit()
    html = make_client(pool).get("/admin/labels/shared").text
    assert "privb2" not in html
    assert "sharedx" in html
    assert "owner" in html
    # The open invite shows the invited user and the date.
    assert name in html
    assert "invited" in html


def test_the_keys_page_of_an_admin_shows_no_key_of_another_user(pool, world):
    # Scenario 7: the page /keys of an admin shows the own keys only; the list
    # of the keys of the other users moved to /admin/keys (the menus build).
    # The key of the member holds one private label: a key needs at least one
    # label (the store rule of step 1).
    member, name = _member(pool, world, private="privb8")
    r = post(
        member,
        "/keys",
        {
            "name": "bkey2",
            "access": "read",
            "labels": "privb8",
            "fields": "",
            "default_label": "",
            "password": seed.DEV_PASSWORD,
        },
    )
    assert r.status_code == 200
    html = make_client(pool).get("/keys").text
    assert "bkey2" not in html
    assert name not in html


# --- the gone page /admin -----------------------------------------------------------------------


def test_the_admin_index_gives_404(pool):
    # Scenario 8: the page /admin is gone (the menus build); the GET gives the
    # plain 404 of an unknown page.
    assert make_client(pool).get("/admin").status_code == 404


# --- the trigger marks the current page ----------------------------------------------------------


def test_the_trigger_marks_the_current_page(pool):
    # The build prompt: the trigger holds aria-current="page" when the current
    # page is in its menu, with the same rule as the nav macro. Step 1 of the
    # help plan: /admin/general marks the Settings trigger.
    c = make_client(pool)
    parts = _right(c.get("/keys").text).split("<summary")
    assert 'aria-current="page"' in parts[1]  # the user menu trigger
    assert "aria-current" not in parts[2]  # the Settings trigger
    parts = _right(c.get("/admin/keys").text).split("<summary")
    assert "aria-current" not in parts[1]
    assert 'aria-current="page"' in parts[2]  # the Settings trigger
    parts = _right(c.get("/admin/general").text).split("<summary")
    assert "aria-current" not in parts[1]
    assert 'aria-current="page"' in parts[2]  # the Settings trigger
    assert "aria-current" not in _right(c.get("/").text)


# --- the item names and the style of the menus (the build of 2026-12-17) --------------------------


def _admin_two_users(pool, world, monkeypatch):
    """The store of the name tests: the paid pages and more than one user."""
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        users.add_user(conn, login=f"extra-{uuid.uuid4().hex[:6]}", full_name="Extra User")
        conn.commit()


@pytest.mark.skipif(
    not (ROOT / "ee").is_dir(),
    reason="the paid features need the ee/ folder, which this build does not hold",
)
def test_the_item_names_of_the_two_menus(pool, world, monkeypatch):
    # The build prompt of 2026-12-17: the user menu holds the things of the
    # user, each page item starts with "My", and an action is a verb. The
    # Settings menu holds the things of the whole install, each starts with
    # "All". The test uses a store with the paid pages and more than one user.
    _admin_two_users(pool, world, monkeypatch)
    right = _right(make_client(pool).get("/").text)
    assert '<a href="/keys">My keys</a>' in right
    assert '<a href="/labels">My labels</a>' in right
    assert '<a href="/help" class="nav-help">Help</a>' in right
    assert '<a href="/password">Change password</a>' in right
    assert '<button class="menu-btn" type="submit">Log out</button>' in right
    # Step 1 of the help plan: General is the one item of the Settings menu
    # that does not start with "All": it holds the install settings and no
    # data of the store. The link Help is outside both menus, at the right of
    # the bar: it holds the task guides of the install.
    assert '<a href="/admin/general">General</a>' in right
    assert '<a href="/admin/labels/shared">All shared labels</a>' in right
    assert '<a href="/admin/users">All users</a>' in right
    assert '<a href="/admin/keys">All keys</a>' in right
    assert '<a href="/audit">Audit log</a>' in right


def test_no_page_holds_two_menu_items_with_one_text(pool, world, monkeypatch):
    # The build prompt of 2026-12-17: no page holds two menu items with the
    # same text. The check reads the items of both menus of the nav bar.
    _admin_two_users(pool, world, monkeypatch)
    html = make_client(pool).get("/").text
    nav = html[html.index("<nav") : html.index("</nav>")]
    texts = []
    for chunk in re.findall(r'<div class="menu-items">(.*?)</div>', nav, re.S):
        texts += [t.strip() for t in re.findall(r"<a [^>]*>([^<>]+)</a>", chunk)]
        texts += [t.strip() for t in re.findall(r"<button[^>]*>([^<>]+)</button>", chunk)]
    texts = [t for t in texts if t]
    assert texts, "the nav holds no menu items"
    assert len(texts) == len(set(texts))


@pytest.mark.skipif(
    not (ROOT / "ee").is_dir(),
    reason="the paid features need the ee/ folder, which this build does not hold",
)
def test_the_current_item_marks_its_page(pool, world, monkeypatch):
    # The build prompt of 2026-12-17: the item of the current page is bold and
    # holds aria-current="page". /labels/shared marks "My shared labels" and
    # not "My labels". /admin/labels/shared marks "All shared labels" only.
    # Step 1 of the help plan: /help marks "Help".
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    owner = make_client(pool)
    html = owner.get("/labels/shared").text
    assert '<a href="/labels/shared" aria-current="page">My shared labels</a>' in html
    assert '<a href="/labels" aria-current' not in html
    html = owner.get("/admin/labels/shared").text
    assert '<a href="/admin/labels/shared" aria-current="page">All shared labels</a>' in html
    assert '<a href="/admin/keys" aria-current' not in html
    assert '<a href="/audit" aria-current' not in html
    html = owner.get("/help").text
    assert '<a href="/help" class="nav-help" aria-current="page">Help</a>' in html
    html = owner.get("/help/get-started").text
    assert 'class="nav-help" aria-current="page"' in html
    # The user menu trigger is not marked on the help pages.
    assert 'aria-current="page"' not in html.split("<summary")[1].split("</summary>")[0]


def test_a_label_page_marks_my_labels(pool, world):
    # The build prompt of 2026-12-17: a label page /labels/<id> marks
    # "My labels".
    priv = f"nm-priv-{uuid.uuid4().hex[:6]}"
    client, _name = _member(pool, world, private=priv)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        label_id = str(
            conn.execute("SELECT id FROM entities WHERE display_name = %s", (priv,)).fetchone()[
                "id"
            ]
        )
    html = client.get(f"/labels/{label_id}").text
    assert '<a href="/labels" aria-current="page">My labels</a>' in html
    assert '<a href="/labels/shared" aria-current' not in html


def test_the_log_out_stays_a_post_form_with_the_csrf_token(pool, world):
    # The build prompt of 2026-12-17: "Log out" looks like the other items,
    # and it stays a POST form with the CSRF token.
    right = _right(make_client(pool).get("/").text)
    assert '<form method="post" action="/logout"' in right
    assert '<input type="hidden" name="csrf_token" value="' in right
    assert '<button class="menu-btn" type="submit">Log out</button>' in right


# --- the free install with one admin user (the addendum) -----------------------------------------


def test_a_free_install_with_one_admin_shows_the_hints_not_the_pages(single_pool, monkeypatch):
    # Addendum scenario 4, with the paid hints of step 7: the free install has
    # no license, so the gate is closed. The paid items stay in the menus, with
    # the badge "Pro", and they link to the feature pages (the proposal of
    # part 6). The real pages stay closed: the GET gives the plain 404. The test
    # unregisters the ee routes, because the public release holds no ee folder.
    monkeypatch.setattr(ee_hook, "web_routes", lambda: [])
    monkeypatch.delenv("KENWEAVE_PAID", raising=False)
    monkeypatch.delenv("KENWEAVE_LICENSE_KEY", raising=False)
    monkeypatch.delenv("PEOPLE_PAID", raising=False)
    c = make_client(single_pool, key=None)
    login_as(c, "solo", seed.DEV_PASSWORD, ORIGIN)
    right = _right(c.get("/").text)
    assert "<summary" in right  # the user menu
    assert "theme-toggle" in right  # the theme toggle stays
    # The user menu holds My keys, My labels, Change password and Log out, and
    # the hint item "My shared labels" with the badge "Pro".
    assert '<a href="/keys">My keys</a>' in right
    assert '<a href="/labels">My labels</a>' in right
    assert '<a href="/password">Change password</a>' in right
    assert 'action="/logout"' in right
    assert (
        '<a href="/features/shared-labels">My shared labels <span class="badge">Pro</span></a>'
        in right
    )
    # The Settings menu holds the item General (step 1 of the help plan) and
    # the hint items: no other real page link.
    assert "Settings" in right
    assert '<a href="/admin/general">General</a>' in right
    assert '<a href="/features/users">All users <span class="badge">Pro</span></a>' in right
    assert 'href="/admin/labels/shared"' not in right
    assert 'href="/admin/users"' not in right
    # The ee pages are not registered: the GET gives the plain 404. Step 7: the
    # gate of the license closes the same pages without the monkeypatch (the
    # tests of test_ee_users.py and test_ee_shared_labels.py hold it).
    assert c.get("/labels/shared").status_code == 404
    assert c.get("/admin/labels/shared").status_code == 404
    assert c.get("/admin/users").status_code == 404


def test_a_free_install_with_the_setting_hides_the_hints(single_pool, monkeypatch):
    # The setting paid_features off hides the badges and the paid items, with
    # the environment setting KENWEAVE_PAID_FEATURES=off. Step 1 of the help
    # plan: the Settings menu stays, because the item General is a core item
    # and the setting hides the hints only.
    monkeypatch.setattr(ee_hook, "web_routes", lambda: [])
    monkeypatch.delenv("KENWEAVE_PAID", raising=False)
    monkeypatch.delenv("KENWEAVE_LICENSE_KEY", raising=False)
    monkeypatch.delenv("PEOPLE_PAID", raising=False)
    monkeypatch.setenv("KENWEAVE_PAID_FEATURES", "off")
    c = make_client(single_pool, key=None)
    login_as(c, "solo", seed.DEV_PASSWORD, ORIGIN)
    right = _right(c.get("/").text)
    assert "<summary" in right  # the user menu
    assert "Settings" in right  # the item General is a core item
    assert '<a href="/admin/general">General</a>' in right
    assert "theme-toggle" in right  # the theme toggle stays
    # The user menu holds My keys, My labels, Change password and Log out,
    # without "My shared labels" and without a badge.
    assert '<a href="/keys">My keys</a>' in right
    assert '<a href="/labels">My labels</a>' in right
    assert '<a href="/password">Change password</a>' in right
    assert "My shared labels" not in right
    assert "Pro" not in right
    assert 'href="/features/' not in right
    assert c.get("/labels/shared").status_code == 404
    assert c.get("/admin/users").status_code == 404


@pytest.mark.skipif(
    not (ROOT / "ee").is_dir(),
    reason="the paid features need the ee/ folder, which this build does not hold",
)
def test_the_old_switch_keeps_audit_only_and_a_license_opens_the_pages(single_pool, monkeypatch):
    # Step 7 (the answer 1 of 2026-12-17): the old switch KENWEAVE_PAID keeps
    # the audit feature only (part 3); the multi-user pages need a license that
    # allows more than one user. With a license that holds users: 3 and the
    # audit feature, the Settings menu holds All shared labels, All users and
    # Audit log, but not All keys (the addendum point 3).
    monkeypatch.setenv("KENWEAVE_LICENSE_KEY", license_util.sign(users=3, features=("audit",)))
    monkeypatch.setenv("KENWEAVE_LICENSE_PUBLIC_KEY_PATH", str(license_util.PUBLIC_KEY_FILE))
    c = make_client(single_pool, key=None)
    login_as(c, "solo", seed.DEV_PASSWORD, ORIGIN)
    right = _right(c.get("/").text)
    assert '<a href="/admin/labels/shared">All shared labels</a>' in right
    assert '<a href="/admin/users">All users</a>' in right
    assert '<a href="/audit">Audit log</a>' in right
    assert right.index('<a href="/admin/labels/shared">') < right.index('<a href="/audit">')
    assert '<a href="/admin/keys">All keys</a>' not in right
    # The route stays for the admin, also with one user.
    assert c.get("/admin/users").status_code == 200
    # The old switch alone keeps audit only: without the license the multi-user
    # pages stay closed, and the GET gives the plain 404.
    monkeypatch.delenv("KENWEAVE_LICENSE_KEY")
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    c2 = make_client(single_pool, key=None)
    login_as(c2, "solo", seed.DEV_PASSWORD, ORIGIN)
    right2 = _right(c2.get("/").text)
    assert '<a href="/audit">Audit log</a>' in right2
    assert '<a href="/admin/labels/shared">All shared labels</a>' not in right2
    assert '<a href="/admin/users">All users</a>' not in right2
    assert c2.get("/labels/shared").status_code == 404
    assert c2.get("/admin/users").status_code == 404


def test_a_license_with_one_user_keeps_the_multi_user_pages_closed(single_pool, monkeypatch):
    # Step 7, the answer 4 of the build review (2026-12-17): a license with
    # users: 1 does not allow more than one user, so the pages stay closed: the
    # GET gives the plain 404, and the nav holds no item of them.
    monkeypatch.setenv("KENWEAVE_LICENSE_KEY", license_util.sign(users=1))
    monkeypatch.setenv("KENWEAVE_LICENSE_PUBLIC_KEY_PATH", str(license_util.PUBLIC_KEY_FILE))
    c = make_client(single_pool, key=None)
    login_as(c, "solo", seed.DEV_PASSWORD, ORIGIN)
    right = _right(c.get("/").text)
    assert '<a href="/admin/labels/shared">All shared labels</a>' not in right
    assert '<a href="/admin/users">All users</a>' not in right
    assert c.get("/labels/shared").status_code == 404
    assert c.get("/admin/users").status_code == 404
