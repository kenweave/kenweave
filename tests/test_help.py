"""The help pages and the page cards (steps 1 and 3 of the help plan).

The tests run through the web routes, as the repo rules hold. They cover: the
cards of the pages of the plan (the walk of the list of part 1 of the plan),
the guide links of the cards, the routes /help and /help/<name>, the renderer
with raw HTML off, the 404 of an unknown name and of a name with / or .., the
setting page_card through the page "General" and the CLI, the role rule of
the cards and the leak rule of the card templates. Step 3 adds the cards of
All keys, Merge and the review of one person, the two paid guides of the
registry and their 404 in a free install (the answer 4 of 2026-12-17). The
cards of the pages of ee/ get their walk in the ee test modules, with the
license on.
"""

import importlib
import re
import uuid
from pathlib import Path
from types import SimpleNamespace

import jinja2
import psycopg
import pytest
from psycopg.rows import dict_row
from starlette.testclient import TestClient

from kenweave import admin_cli, ee_loader, guides, install_settings, login, seed, users
from kenweave.db import make_pool
from kenweave.migrate import migrate
from kenweave.web.app import build_ui_app

from .conftest import ROOT, World, _fresh_database, login_as, set_db_settings

HOST = "127.0.0.1:8096"
ORIGIN = f"http://{HOST}"
TEMPLATES = Path(__file__).resolve().parents[1] / "src" / "kenweave" / "web" / "templates"


@pytest.fixture(scope="module")
def world():
    url = _fresh_database("people_help_test")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        ids = seed.load(conn)
        # The seed project holds no label (the seed tests the leak rule), so
        # the test grants the family label to it: the walk of the cards visits
        # the page of the project.
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
            (ids["project_harbor"], ids["label:family"]),
        )
    return World(url, ids)


@pytest.fixture(scope="module")
def pool(world):
    pool = make_pool(world.conninfo)
    yield pool
    pool.close()


@pytest.fixture(autouse=True)
def clean_rows(world):
    """The settings rows of a test stay out of the next test: the module world
    holds one store, and the tests change it through the CLI."""
    yield
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        conn.execute("DELETE FROM install_settings")
        conn.execute("DELETE FROM audit_log WHERE target_type = 'install_setting'")
        conn.commit()


def admin_client(pool):
    """A client logged in as the seed user `owner`, the admin of the install."""
    app = build_ui_app(pool, hosts=(HOST, "localhost:8096"))
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    login_as(client, "owner", seed.DEV_PASSWORD, ORIGIN)
    return client


def anon_client(pool):
    """A client without a session."""
    app = build_ui_app(pool, hosts=(HOST, "localhost:8096"))
    return TestClient(app, base_url=ORIGIN, follow_redirects=False)


def member_client(pool, world):
    """A member user of the world, logged in."""
    name = f"help-{uuid.uuid4().hex[:8]}"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        users.add_user(conn, login=name, full_name="Help Test", role="member")
        user_id = str(
            conn.execute("SELECT id FROM users WHERE login_name = %s", (name,)).fetchone()["id"]
        )
        conn.execute(
            "UPDATE users SET password_hash = %s WHERE id = %s",
            (login.hash_password(seed.DEV_PASSWORD), user_id),
        )
        conn.commit()
    app = build_ui_app(pool, hosts=(HOST, "localhost:8096"))
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    login_as(client, name, seed.DEV_PASSWORD, ORIGIN)
    return client


# --- the cards of the pages of step 1-------------------------------------------------------------


def test_the_pages_of_step_1_show_their_card(pool, world):
    # The plan, part 1: the pages of step 1 and of step 3 hold a card. The
    # test walks the list through the web routes (the test list of the plan).
    # The card holds two copies: the aside at the right and the fold below
    # the heading. The pages of ee/ hold their cards in the ee test modules,
    # with the license on.
    client = admin_client(pool)
    pages = (
        ("/", "All people that you can see"),
        (f"/people/{world.ids['daan']}", "One person, with the labels"),
        ("/households", "The households and the places"),
        (f"/households/{world.ids['h_linden']}", "One household or one place"),
        ("/projects", "The projects of the store"),
        (f"/projects/{world.ids['project_harbor']}", "One project, with its links"),
        ("/vocabulary", "The word lists of the store"),
        ("/suggestions", "The suggestions that the bots send"),
        ("/review", "The items that are due"),
        ("/keys", "The keys of your user"),
        ("/labels", "The labels that you can use"),
        ("/import", "Add the people and the places of a vCard file"),
        ("/vcard", "The people of the store, as a vCard file"),
        ("/password", "The password of your user"),
        # Step 3 (the plan, part 1): All keys, Merge and the review of one
        # person.
        ("/admin/keys", "The keys of all users of the install"),
        ("/merge", "Two records of one person"),
        (f"/review/{world.ids['daan']}", "The values of one person"),
    )
    for path, text in pages:
        html = client.get(path).text
        assert text in html, path
        assert html.count('class="page-aside"') == 1, path
        assert html.count('class="page-fold"') == 1, path
    # The Log in page (the answer 6 of the build prompt): the card shows, and
    # it holds no guide link, because /help needs a login.
    html = anon_client(pool).get("/login").text
    assert "Log in to see the pages of the store" in html
    assert 'class="page-aside"' in html
    assert 'href="/help' not in html


def test_the_pages_outside_the_map_show_no_card(pool):
    # A page without a card shows no empty card (the Cloudscape rule of the
    # plan): the page "General" holds no card (the answer 2 of 2026-12-18),
    # and the feature pages hold no card either (the answer 3): they are
    # pages about paid features, and a free install gives 404 for the paid
    # guides.
    client = admin_client(pool)
    for path in (
        "/admin/general",
        "/features/users",
        "/features/shared-labels",
        "/features/audit",
    ):
        html = client.get(path).text
        assert 'class="page-aside"' not in html, path
        assert 'class="page-fold"' not in html, path
        assert "About this page" not in html, path


def test_the_card_links_point_to_a_guide_and_a_heading(pool, world):
    # The plan, part 1: the card links to the section of a guide on /help.
    # The test reads the links of all cards (the test list of the plan).
    client = admin_client(pool)
    ids = {}
    for guide in guides.GUIDES:
        # A paid guide gives 404 in a free install (the plan, part 3), so the
        # test reads the guides that the install shows.
        answer = client.get(f"/help/{guide.name}")
        if answer.status_code == 200:
            ids[guide.name] = set(re.findall(r'<h2 id="([^"]+)"', answer.text))
    links = set()
    # The pages of PR B hold the cards with the new links (the plan, part 3).
    for path in (
        "/",
        "/keys",
        "/labels",
        "/households",
        "/projects",
        "/import",
        "/vcard",
        "/review",
        "/merge",
        f"/people/{world.ids['daan']}",
        f"/review/{world.ids['daan']}",
    ):
        html = client.get(path).text
        aside = html[html.index('class="page-aside"') :]
        links.update(re.findall(r'href="/help/([a-z-]+)(?:#([a-z-]+))?"', aside))
    assert ("people", "add-a-person") in links
    assert ("people", "change-a-person") in links
    assert ("connect-a-bot", "make-a-key") in links
    assert ("labels-who-sees-what", "what-a-key-sees") in links
    assert ("a-family", "add-a-household") in links
    assert ("places-and-projects", "add-a-project") in links
    assert ("import-and-export", "import-a-vcard-file") in links
    assert ("import-and-export", "export-selected-people") in links
    assert ("the-review-page", "the-review-list") in links
    assert ("the-review-page", "confirm-a-value") in links
    assert ("duplicates", "merge-the-two-records") in links
    for name, anchor in links:
        assert name in ids, name
        assert anchor in ids[name], (name, anchor)


# --- the help routes------------------------------------------------------------------------------


@pytest.mark.skipif(
    not (ROOT / "ee").is_dir(),
    reason="the paid features need the ee/ folder, which this build does not hold",
)
def test_the_help_index_lists_the_guides(pool):
    # The list shows the guides of the install (the plan, part 3). The test
    # session holds a license that allows more than one user and no audit
    # feature (the fixture test_license of conftest.py): the guides of step 1,
    # the seven free guides of step 3 and the guide Shared labels show, and the
    # guide The audit log stays out. The walk of the pages of ee/ holds the ee
    # test modules.
    html = admin_client(pool).get("/help").text
    assert "<h1>Help</h1>" in html
    shown = {
        "get-started",
        "connect-a-bot",
        "labels-who-sees-what",
        "people",
        "a-family",
        "places-and-projects",
        "notes-and-follow-ups",
        "import-and-export",
        "duplicates",
        "the-review-page",
        "shared-labels",
    }
    for guide in guides.GUIDES:
        if guide.name in shown:
            assert guide.title in html, guide.name
            assert guide.blurb in html, guide.name
            assert f'href="/help/{guide.name}"' in html, guide.name
        else:
            assert guide.title not in html, guide.name
            assert guide.blurb not in html, guide.name
            assert f'href="/help/{guide.name}"' not in html, guide.name


@pytest.mark.skipif(
    not (ROOT / "ee").is_dir(),
    reason="the paid features need the ee/ folder, which this build does not hold",
)
def test_a_paid_guide_gives_404_when_its_feature_is_off(pool, monkeypatch):
    # The plan, part 3: /help/<name> of a guide that does not show gives 404,
    # the same answer as for a name that does not exist. The test session
    # holds a license that allows more than one user and no audit feature:
    # the audit guide gives 404, and the shared label guide gives 404 too
    # when the license goes out.
    client = admin_client(pool)
    assert client.get("/help/the-audit-log").status_code == 404
    assert client.get("/help/shared-labels").status_code == 200
    monkeypatch.delenv("KENWEAVE_LICENSE_KEY", raising=False)
    free = admin_client(pool)
    assert free.get("/help/shared-labels").status_code == 404


@pytest.mark.skipif(
    not (ROOT / "ee").is_dir(),
    reason="the paid features need the ee/ folder, which this build does not hold",
)
def test_the_paid_guides_show_with_the_features_on(pool, monkeypatch):
    # The plan, part 3: with the feature on, the guide shows. The session
    # license holds the shared label pages, and the old switch holds the
    # audit feature. The ee test modules hold the walks of the pages.
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    client = admin_client(pool)
    html = client.get("/help").text
    assert "Shared labels" in html
    assert "The audit log" in html
    assert client.get("/help/shared-labels").status_code == 200
    assert client.get("/help/the-audit-log").status_code == 200


def test_a_free_install_lists_the_free_guides(pool, monkeypatch):
    # Step 4 of the help plan (the build prompt, 2026-12-18): a free build
    # from the export lists the guides of the free features on /help, and the
    # paid guides give 404. The test clears the license of the session (the
    # pattern of test_a_paid_guide_gives_404_when_its_feature_is_off): without
    # a license and without ee/, the flags shared_labels and show_audit are
    # off. Each free guide page loads, so a build without docs/guides/ fails
    # here (the export copies the folder; kenweave-paths.txt).
    monkeypatch.delenv("KENWEAVE_LICENSE_KEY", raising=False)
    client = admin_client(pool)
    html = client.get("/help").text
    free = [guide for guide in guides.GUIDES if guide.condition is None]
    assert free, "the registry holds no free guide"
    for guide in free:
        assert guide.title in html, guide.name
        assert guide.blurb in html, guide.name
        assert f'href="/help/{guide.name}"' in html, guide.name
        assert client.get(f"/help/{guide.name}").status_code == 200, guide.name
    for guide in guides.GUIDES:
        if guide.condition is not None:
            assert guide.title not in html, guide.name
            assert guide.blurb not in html, guide.name
            assert f'href="/help/{guide.name}"' not in html, guide.name
            assert client.get(f"/help/{guide.name}").status_code == 404, guide.name


def test_a_guide_page_shows_its_text_and_heading_ids(pool):
    client = admin_client(pool)
    html = client.get("/help/connect-a-bot").text
    assert "<h1>Connect a bot</h1>" in html
    assert "X-Kenweave-Key" in html
    assert '<h2 id="make-a-key">Make a key</h2>' in html
    assert '<h2 id="the-bearer-header">The Bearer header</h2>' in html
    assert '<a href="/help">All help pages</a>' in html
    html = client.get("/help/get-started").text
    assert '<h2 id="search">Search</h2>' in html
    assert '<h2 id="add-the-first-person">Add the first person</h2>' in html
    html = client.get("/help/labels-who-sees-what").text
    assert '<h2 id="what-a-key-sees">What a key sees</h2>' in html
    # The two ends of an erasure request (the review of PR 202): Forget and
    # Delete do the erasure and close the open request, and the close form
    # ends the request without an erasure.
    html = client.get("/help/the-review-page").text
    assert "<h1>The review page</h1>" in html
    assert '<h2 id="carry-out-the-erasure">Carry out the erasure</h2>' in html
    assert (
        '<h2 id="close-the-request-without-an-erasure">Close the request without an erasure</h2>'
        in html
    )
    # The text edit of a note (PR 208): the fold "Edit text…" on the note rows of
    # the person page and the household page.
    html = client.get("/help/notes-and-follow-ups").text
    assert '<h2 id="change-the-text-of-a-note">Change the text of a note</h2>' in html


def test_raw_html_in_a_guide_shows_as_text():
    # The renderer holds raw HTML off (the decision 1 of 2026-12-17): the test
    # list of the plan. A guide with HTML shows the HTML as text.
    html = guides.render("<b>bold</b> <script>bad()</script>")
    assert "<b>" not in html
    assert "&lt;b&gt;bold&lt;/b&gt;" in html
    assert "&lt;script&gt;" in html


def test_an_unknown_guide_name_gives_404(pool):
    # The plan: /help/<name> of an unknown name gives 404, and a name with /
    # or .. gives 404 and reads no file outside docs/guides/. The registry
    # holds the only names that the app reads.
    client = admin_client(pool)
    for name in ("no-such-guide", "GET-STARTED", "..%2Fsecret", "%2e%2e%2fsecret"):
        assert client.get(f"/help/{name}").status_code == 404, name
    for name in ("../secret", "..%2Fsecret"):
        assert guides.find(name, {}) is None, name


def test_the_help_pages_need_a_login(pool):
    # The plan, part 3: both routes need a login as the other pages do.
    client = anon_client(pool)
    r = client.get("/help")
    assert r.status_code == 303
    assert r.headers["location"].startswith("/login")
    assert client.get("/help/get-started").status_code == 303


def test_the_help_pages_hold_no_card(pool):
    # The help pages hold no card of their own (the map PAGE_CARDS of the app
    # holds the pages of step 1 only).
    client = admin_client(pool)
    for path in ("/help", "/help/get-started"):
        html = client.get(path).text
        assert 'class="page-aside"' not in html
        assert 'class="page-fold"' not in html


# --- the setting page_card------------------------------------------------------------------------


def test_the_setting_page_card_hides_the_cards(pool, world, monkeypatch):
    # The plan: an admin turns the card off, and then no page shows the card.
    # The read runs at each request, so the change works at the next page
    # view, without a restart (the answer 3 of the build prompt). The CLI
    # gives the same result (the test list of the plan).
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        install_settings.set_value(conn, "page_card", "off")
        conn.commit()
    client = admin_client(pool)
    for path in ("/", "/keys", "/labels", "/import", "/vcard", "/password"):
        html = client.get(path).text
        assert 'class="page-aside"' not in html, path
        assert 'class="page-fold"' not in html, path
    html = anon_client(pool).get("/login").text
    assert 'class="page-aside"' not in html
    assert 'class="page-fold"' not in html
    # The CLI turns the card on again, and the next page view shows it.
    set_db_settings(monkeypatch, world)
    code = admin_cli.run(["settings", "set", "page_card", "on"])
    assert code == 0
    assert 'class="page-aside"' in client.get("/").text


def test_the_grid_class_follows_the_card(pool, world):
    # The review of PR 194 (finding 2): the grid belongs to the pages that
    # show a card only. A page without a card keeps the layout of today, and
    # its main column stays in the center. The class has-card marks the pages
    # of the grid.
    client = admin_client(pool)
    html = client.get("/").text
    assert 'class="page has-card"' in html
    # A page outside the map holds no class has-card.
    for path in ("/help", "/help/get-started", "/admin/general"):
        html = client.get(path).text
        assert "has-card" not in html, path
    # With the setting page_card off, a page of the map holds no class
    # has-card either, and it keeps the plain class page.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        install_settings.set_value(conn, "page_card", "off")
        conn.commit()
    html = client.get("/").text
    assert "has-card" not in html
    assert 'class="page"' in html


def test_the_css_lets_main_fill_its_grid_column(pool, world):
    # The bug of 2026-12-18: main { margin: 0 auto } makes a grid item shrink to
    # its content, so the People page had a column of 424px. A page with a card
    # needs margin: 0 and the full width for main, and the card needs a fixed
    # offset that puts it level with the first content below the h1.
    css = admin_client(pool).get("/static/web.css").text
    assert ".page.has-card > main { margin: 0; width: 100%; }" in css
    assert ".page-aside { display: block; position: sticky;" in css
    assert "margin-top: calc(" in css


# --- the role rule and the leak rule--------------------------------------------------------------


def test_a_member_sees_no_admin_action_in_a_card(pool, world):
    # The plan, part 1: a card shows only the actions that the user can do.
    # A member sees no link to an admin action (the test list of the plan).
    client = member_client(pool, world)
    for path in ("/", "/keys", "/labels", "/import", "/vcard", "/password"):
        html = client.get(path).text
        assert 'class="page-aside"' in html, path
        aside = html[html.index('class="page-aside"') :]
        fold = html[html.index('class="page-fold"') :]
        for part in (aside, fold):
            assert "/admin/" not in part, path
            assert 'href="/review"' not in part, path
            assert "Make a label" not in part, path


def test_an_admin_card_shows_no_admin_action_to_a_member():
    # The role rule (the plan, part 1): a card of an admin page shows no
    # admin action to a member. The pages gate with the role admin, and the
    # card partial holds the same condition: rendered with the role member,
    # the section "You can" stays out (the test list of the plan).
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader([TEMPLATES]),
        autoescape=True,
        undefined=jinja2.StrictUndefined,
    )
    scope = SimpleNamespace(role="member", can_write=False, fields=[])
    for name in ("admin_keys.html", "review_person.html"):
        html = env.get_template(f"help/cards/{name}").render(
            scope=scope, page_card=True, admin_writes=False, shared_labels=False
        )
        assert "<h2>You can</h2>" not in html, name
    # The Merge page holds a read action for each user: the write actions
    # stay out with a key without write access.
    html = env.get_template("help/cards/merge.html").render(
        scope=scope, page_card=True, admin_writes=False, shared_labels=False
    )
    assert "Select one value for each field that disagrees." not in html
    assert "Merge the two records." not in html


def test_the_review_card_holds_the_write_items_with_admin_writes(pool, monkeypatch, world):
    # The review of PR 201, fix 1: the page review_person.html shows the forms
    # Keep, Record notice and Close the erasure request with the setting
    # admin_writes only, and it shows the button Confirm without the setting.
    # The card holds the same condition: an admin without admin_writes sees
    # the item Confirm and does not see Keep (the test list of the plan).
    client = admin_client(pool)
    html = client.get(f"/review/{world.ids['daan']}").text
    aside = html[html.index('class="page-aside"') :]
    fold = html[html.index('class="page-fold"') :]
    for part in (aside, fold):
        assert "Select Confirm on a proposed value." in part
        assert "Keep the person." not in part
        assert "Record a notice." not in part
        assert "Close the erasure request" not in part
    # With the setting on, the three items show, as the forms of the page show.
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    client = admin_client(pool)
    html = client.get(f"/review/{world.ids['daan']}").text
    aside = html[html.index('class="page-aside"') :]
    assert "Keep the person." in aside
    assert "Record a notice." in aside
    assert 'Select "Close the erasure request".' in aside


@pytest.mark.skipif(
    not (ROOT / "ee").is_dir(),
    reason="the cards are in the paid ee/ folder, which this build does not hold",
)
def test_the_ee_card_partials_hold_no_data_and_no_admin_action_to_a_member():
    # The leak rule (the plan, part 1): a card gets the role and the flags of
    # the page only. The test renders each partial of ee/ with StrictUndefined
    # and a small context: a card that reads a data of the page fails here.
    # The role rule (the answer 1 of 2026-12-18): the cards of the admin
    # pages show no admin action to a member.
    folder = ROOT / "ee" / "kenweave_ee" / "templates" / "help" / "cards"
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader([folder]),
        autoescape=True,
        undefined=jinja2.StrictUndefined,
    )
    scope = SimpleNamespace(role="member", can_write=False, fields=[])
    admin_cards = {"admin_shared_labels.html", "audit_log.html", "all_users.html"}
    files = sorted(folder.glob("*.html"))
    assert {p.name for p in files} == admin_cards | {"shared_labels.html"}
    for path in files:
        html = env.get_template(path.name).render(
            scope=scope, page_card=True, admin_writes=False, shared_labels=False
        )
        if path.name in admin_cards:
            assert "<h2>You can</h2>" not in html, path.name
        else:
            # The page My shared labels shows for each user with the shared
            # label pages, so the card holds the actions for each user.
            assert "<h2>You can</h2>" in html, path.name


def test_the_card_templates_hold_no_data_of_the_store():
    # The plan, part 1 (the leak rule): the template of a card gets the role
    # and the flags of the page only. The test renders each partial with
    # StrictUndefined and a small context: a card that reads a data of the
    # page fails here.
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader([TEMPLATES]),
        autoescape=True,
        undefined=jinja2.StrictUndefined,
    )
    scope = SimpleNamespace(role="member", can_write=True, fields=[])
    files = sorted((TEMPLATES / "help" / "cards").glob("*.html"))
    # The 15 cards of step 1 and the 3 cards of step 3 (All keys, Merge and
    # the review of one person). The partials of ee/ hold their own test.
    assert len(files) == 18, [p.name for p in files]
    for path in files:
        env.get_template(f"help/cards/{path.name}").render(
            scope=scope, page_card=True, admin_writes=False, shared_labels=False
        )


def test_a_free_install_without_the_ee_folder_shows_the_core_cards(pool, world, monkeypatch):
    # The plan, part 1: the core never imports from ee/, and the public
    # release of kenweave holds no ee/ folder. The test blocks the import of
    # the paid package, as the loader does when the folder is absent, and the
    # core cards still show.
    real_import = importlib.import_module

    def blocked(name, *args, **kwargs):
        if name == "kenweave_ee":
            raise ImportError("the paid folder is absent")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(importlib, "import_module", blocked)
    monkeypatch.setattr(ee_loader, "_tried", False)
    monkeypatch.setattr(ee_loader, "_module", None)
    client = admin_client(pool)
    for path in ("/", "/keys", "/labels", "/merge", "/admin/keys", f"/review/{world.ids['daan']}"):
        html = client.get(path).text
        assert 'class="page-aside"' in html, path
        assert 'class="page-fold"' in html, path
