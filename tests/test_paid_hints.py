"""The paid hints of the proposal of part 6 (step 7 of the multi-user plan).

In a free install the paid items stay in the menus, with the badge "Pro", and
they link to the feature pages of the core. The tests run through the web
routes: the badge shows in a free install, the feature pages work for the
install admin and hold the same text for each install, a member sees no hint
and gets the answer of a page that does not exist, a licensed install shows the
real pages and no badge, and the setting paid_features off (the page "General",
the CLI or the environment setting KENWEAVE_PAID_FEATURES) hides the items and
the pages.
"""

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

HOST = "127.0.0.1:8094"
ORIGIN = f"http://{HOST}"


@pytest.fixture(scope="module")
def world():
    url = _fresh_database("people_paid_hints_test")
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
def world_b():
    """A second install with more data: the feature pages hold the same text
    for each install (the leak rule of the proposal)."""
    url = _fresh_database("people_paid_hints_b")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        ids = seed.load(conn)
        users.add_user(conn, login="hints-extra", full_name="Extra User", role="member")
        conn.execute(
            "INSERT INTO entities (type, display_name) VALUES ('person', %s)",
            ("Zeta Extra Person",),
        )
        conn.commit()
    return World(url, ids)


@pytest.fixture(scope="module")
def pool_b(world_b):
    pool = make_pool(world_b.conninfo)
    yield pool
    pool.close()


def admin_client(pool):
    """A client logged in as the seed user `owner`, the admin of the install."""
    app = build_ui_app(pool, hosts=(HOST, "localhost:8094"))
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    login_as(client, "owner", seed.DEV_PASSWORD, ORIGIN)
    return client


def _right(html: str) -> str:
    """The right part of the nav bar: the menus and the theme toggle."""
    return html[html.index('class="navbar-end"') :]


def _main(html: str) -> str:
    """The main part of the page, without the nav: the feature pages hold no
    store data, so the two installs give the same main part."""
    return html[html.index("<main") : html.index("</main>")]


def _free_install(monkeypatch):
    """No license: the gate is closed, and the hints show."""
    monkeypatch.delenv("KENWEAVE_LICENSE_KEY", raising=False)
    monkeypatch.delenv("KENWEAVE_PAID", raising=False)


def test_a_free_install_shows_the_badges(pool, monkeypatch):
    # The proposal of part 6 (step 7): the paid items stay in the menus of a
    # free install, with the badge "Pro", and they link to the feature pages.
    _free_install(monkeypatch)
    c = admin_client(pool)
    right = _right(c.get("/").text)
    assert (
        '<a href="/features/shared-labels">My shared labels <span class="badge">Pro</span></a>'
        in right
    )
    assert (
        '<a href="/features/shared-labels">All shared labels <span class="badge">Pro</span></a>'
        in right
    )
    assert '<a href="/features/users">All users <span class="badge">Pro</span></a>' in right
    assert '<a href="/features/audit">Audit log <span class="badge">Pro</span></a>' in right


def test_the_feature_pages_work_for_the_admin(pool, monkeypatch):
    # The feature pages hold the static text and the plain links to the
    # licensing page, the features page and the contact page of kenweave.com.
    # Step 4 of the help plan (2026-12-18): each page links to its section of
    # the features page, and the anchor of the section is the slug.
    _free_install(monkeypatch)
    c = admin_client(pool)
    pages = (
        ("users", "Users"),
        ("shared-labels", "Shared labels"),
        ("audit", "Audit log"),
    )
    for slug, title in pages:
        answer = c.get(f"/features/{slug}")
        assert answer.status_code == 200
        assert f"<h1>{title}</h1>" in answer.text
        assert f'href="{licensing.LICENSE_PAGE_URL}"' in answer.text
        assert f'href="{licensing.CONTACT_PAGE_URL}"' in answer.text
        assert f'href="{licensing.FEATURES_PAGE_URL}#{slug}"' in answer.text
    assert "The free core holds one user." in c.get("/features/users").text


def test_the_feature_pages_hold_the_same_text_for_each_install(pool, pool_b, monkeypatch):
    # The leak rule of the proposal: a feature page shows no data of the store
    # and holds the same text for each install. The two installs hold different
    # data: the second has a user and a person more.
    _free_install(monkeypatch)
    ca = admin_client(pool)
    cb = admin_client(pool_b)
    for slug in ("users", "shared-labels", "audit"):
        main_a = _main(ca.get(f"/features/{slug}").text)
        main_b = _main(cb.get(f"/features/{slug}").text)
        assert main_a == main_b


def test_a_member_sees_no_hint_and_gets_404_on_the_feature_pages(pool, world, monkeypatch):
    # The proposal: only the install admin sees the hints. A member gets the
    # answer of a page that does not exist (the leak rule of step 7).
    name = f"ph-{uuid.uuid4().hex[:8]}"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        users.add_user(conn, login=name, full_name="Hints Test", role="member")
        user_id = str(
            conn.execute("SELECT id FROM users WHERE login_name = %s", (name,)).fetchone()["id"]
        )
        conn.execute(
            "UPDATE users SET password_hash = %s WHERE id = %s",
            (login.hash_password(seed.DEV_PASSWORD), user_id),
        )
        conn.commit()
    _free_install(monkeypatch)
    app = build_ui_app(pool, hosts=(HOST, "localhost:8094"))
    c = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    login_as(c, name, seed.DEV_PASSWORD, ORIGIN)
    right = _right(c.get("/").text)
    assert "Pro" not in right
    assert 'href="/features/' not in right
    assert c.get("/features/users").status_code == 404


@pytest.mark.skipif(
    not (ROOT / "ee").is_dir(),
    reason="the paid features need the ee/ folder, which this build does not hold",
)
def test_a_licensed_install_shows_the_real_pages_and_no_badge(pool, monkeypatch):
    # The proposal: an install with a license shows the real pages and no
    # badge. The license holds users: 3 and the audit feature.
    monkeypatch.setenv("KENWEAVE_LICENSE_KEY", license_util.sign(users=3, features=("audit",)))
    monkeypatch.setenv("KENWEAVE_LICENSE_PUBLIC_KEY_PATH", str(license_util.PUBLIC_KEY_FILE))
    c = admin_client(pool)
    right = _right(c.get("/").text)
    assert '<a href="/admin/labels/shared"' in right
    assert '<a href="/admin/users"' in right
    assert '<a href="/audit"' in right
    assert "Pro" not in right
    # The feature pages stay reachable for the admin, with the setting off.
    assert c.get("/features/users").status_code == 200


def test_the_setting_hides_the_hints(pool, monkeypatch):
    # The setting paid_features off hides the badges and the feature pages:
    # the menus hold no paid item, and a GET of a feature page gives the plain
    # 404 of an unknown page. The environment setting KENWEAVE_PAID_FEATURES
    # gives the default without a row.
    _free_install(monkeypatch)
    monkeypatch.setenv("KENWEAVE_PAID_FEATURES", "off")
    c = admin_client(pool)
    right = _right(c.get("/").text)
    assert "Pro" not in right
    assert 'href="/features/' not in right
    assert c.get("/features/users").status_code == 404
    assert c.get("/features/shared-labels").status_code == 404
    assert c.get("/features/audit").status_code == 404


def test_anonymous_goes_to_the_login(pool, monkeypatch):
    # The feature pages act through the session, as the pages of the core do.
    _free_install(monkeypatch)
    app = build_ui_app(pool, hosts=(HOST, "localhost:8094"))
    c = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    answer = c.get("/features/users")
    assert answer.status_code == 303
    assert answer.headers["location"].startswith("/login")
