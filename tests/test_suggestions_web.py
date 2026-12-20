"""The web pages of the feedback flow: the review page and the Categories page.

The web routes commit their writes, so this module has a database of its own.
"""

import re

import psycopg
import pytest
from psycopg.rows import dict_row
from starlette.testclient import TestClient

from kenweave import seed, service
from kenweave.db import make_pool
from kenweave.migrate import migrate
from kenweave.scope import authenticate
from kenweave.seed import DEV_KEYS
from kenweave.web.app import build_ui_app

from .conftest import World, _fresh_database, login_as, web_user

HOST = "127.0.0.1:8092"
ORIGIN = f"http://{HOST}"


@pytest.fixture(scope="module")
def world():
    url = _fresh_database("people_suggestions_test")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        ids = seed.load(conn)
    return World(url, ids)


@pytest.fixture(scope="module")
def pool(world):
    pool = make_pool(world.conninfo)
    yield pool
    pool.close()


_SESSIONS: dict[str, tuple[str, str]] = {}


def make_client(pool, key: str | None = DEV_KEYS["ui"], **kw) -> TestClient:
    # Step 2: the web app acts through sessions. The client logs in as a user
    # whose web key copies the scope of the given key.
    app = build_ui_app(pool, hosts=(HOST, "localhost:8092"), **kw)
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    if key is not None:
        login_name, password = web_user(pool, key, _SESSIONS)
        login_as(client, login_name, password, ORIGIN)
    return client


@pytest.fixture(scope="module")
def client(pool):
    # One app per module: the Jinja template cache is shared between the tests.
    return make_client(pool)


def token(client: TestClient) -> str:
    html = client.get("/people/new").text
    match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', html)
    assert match
    return match.group(1)


def post(client: TestClient, path: str, data: dict, **kw):
    data = {"csrf_token": token(client), **data}
    return client.post(path, data=data, headers={"Origin": ORIGIN}, **kw)


def _scope(pool, key: str | None = DEV_KEYS["ui"]):
    with pool.connection() as conn:
        scope = authenticate(conn, key)
    assert scope is not None
    return scope


def _make_suggestion(pool, type_: str, text: str, linked: list[str] | None = None) -> str:
    """Make a suggestion as the key family-bot and return its ID."""
    scope = _scope(pool, DEV_KEYS["family-bot"])
    with pool.connection() as conn:
        with conn.transaction():
            out = service.suggest(conn, scope, type_, text, linked)
        return out["suggestion"]["id"]


def _audit_row(url: str, target_id: str, tool: str | None = None):
    sql = "SELECT tool, action, target_type FROM audit_log WHERE target_id = %s"
    if tool:
        sql += " AND tool = %s"
    with psycopg.connect(url, row_factory=dict_row) as conn:
        params = (target_id, tool) if tool else (target_id,)
        return conn.execute(sql, params).fetchone()


# --- the review page ---------------------------------------------------------------------


def test_the_review_page_lists_the_open_suggestions(client, pool, world):
    sid = _make_suggestion(pool, "missing_tool", "A tool to call a person.", [world.ids["jan"]])
    html = client.get("/suggestions").text
    assert "A tool to call a person." in html
    assert "missing_tool" in html
    assert "family-bot" in html
    assert sid in html
    # The row has the three decisions.
    assert 'name="decision" value="accept"' in html
    assert 'name="decision" value="decline"' in html
    assert 'name="decision" value="close"' in html


def test_the_review_page_hides_a_suggestion_with_a_hidden_link(client, pool, world):
    # A suggestion that links dana (the daycare label) is hidden from a key without that
    # label. It is not listed and not counted.
    sid = _make_suggestion(
        pool, "data_correction", "Fix the record of Dana Haddad.", [world.ids["dana"]]
    )
    narrow = make_client(pool, key=DEV_KEYS["cos-bot"])
    html = narrow.get("/suggestions").text
    assert sid not in html
    assert "Fix the record of Dana Haddad." not in html
    # A key that sees dana sees it.
    assert sid in client.get("/suggestions").text


def test_a_decision_post_redirects_and_writes_the_audit_row(client, pool, world):
    sid = _make_suggestion(pool, "unclear_description", "The word 'qualifier' is unclear.")
    res = post(client, "/suggestions/resolve", {"id": sid, "decision": "close"})
    assert res.status_code == 303
    assert "done=resolved" in res.headers["location"]
    row = _audit_row(world.conninfo, sid, "resolve_proposal")
    assert (row["tool"], row["action"], row["target_type"]) == (
        "resolve_proposal",
        "update",
        "proposal",
    )
    # The row is gone from the open list.
    assert sid not in client.get("/suggestions").text


def test_a_decline_of_a_category_suggestion_keeps_the_place(client, pool):
    with pool.connection() as conn:
        place_id = service.set_place(conn, _scope(pool), name="Skate Hall", category="other")[
            "place"
        ]["id"]
    sid = _make_suggestion(pool, "category", "skate_arena", [place_id])
    post(client, "/suggestions/resolve", {"id": sid, "decision": "decline"})
    with pool.connection() as conn:
        row = conn.execute("SELECT status FROM proposals WHERE id = %s", (sid,)).fetchone()
        assert row["status"] == "declined"
        assert "skate_arena" not in service.list_categories(conn)
        assert service.get_place(conn, _scope(pool), place_id)["place"]["category"] == "other"


def test_an_accept_of_a_category_suggestion_on_the_page(client, pool):
    with pool.connection() as conn:
        place_id = service.set_place(conn, _scope(pool), name="Golf Course", category="other")[
            "place"
        ]["id"]
    sid = _make_suggestion(pool, "category", "golf_course", [place_id])
    res = post(client, "/suggestions/resolve", {"id": sid, "decision": "accept"})
    assert res.status_code == 303
    with pool.connection() as conn:
        assert "golf_course" in service.list_categories(conn)
        assert service.get_place(conn, _scope(pool), place_id)["place"]["category"] == "golf_course"
        row = conn.execute("SELECT status FROM proposals WHERE id = %s", (sid,)).fetchone()
        assert row["status"] == "accepted"


def test_the_miss_log_shows_on_the_review_page(client):
    html = client.get("/suggestions").text
    assert "Miss log" in html


def test_the_suggestions_page_escapes_the_text(client, pool, world):
    _make_suggestion(
        pool, "data_correction", "Bad text <b>bold</b> & <script>.", [world.ids["jan"]]
    )
    html = client.get("/suggestions").text
    assert "<b>bold</b>" not in html
    assert "&lt;b&gt;bold&lt;/b&gt;" in html


# --- the Categories page -----------------------------------------------------------------


def test_the_categories_page_lists_the_suggested_words_with_the_waiting_places(client, pool):
    with pool.connection() as conn:
        place_id = service.set_place(conn, _scope(pool), name="Rugby Field", category="other")[
            "place"
        ]["id"]
    _make_suggestion(pool, "category", "rugby_field", [place_id])
    html = client.get("/vocabulary/place_category").text
    assert "rugby_field" in html
    assert "Rugby Field" in html
    # The one click is present for a write key.
    assert 'action="/categories/apply-word"' in html


def test_the_one_click_applies_the_word_and_closes_the_suggestions(client, pool):
    with pool.connection() as conn:
        p1 = service.set_place(conn, _scope(pool), name="Tennis Court One", category="other")[
            "place"
        ]["id"]
        p2 = service.set_place(conn, _scope(pool), name="Tennis Court Two")["place"]["id"]
    s1 = _make_suggestion(pool, "category", "tennis_court", [p1])
    s2 = _make_suggestion(pool, "category", "tennis_court", [p2])
    res = post(client, "/categories/apply-word", {"word": "tennis_court"})
    assert res.status_code == 303
    assert "done=applied" in res.headers["location"]
    with pool.connection() as conn:
        assert "tennis_court" in service.list_categories(conn)
        for pid in (p1, p2):
            assert service.get_place(conn, _scope(pool), pid)["place"]["category"] == "tennis_court"
        for sid in (s1, s2):
            row = conn.execute("SELECT status FROM proposals WHERE id = %s", (sid,)).fetchone()
            assert row["status"] == "accepted"
    # The two suggestions are decided.
    suggestions_page = client.get("/suggestions").text
    assert s1 not in suggestions_page
    assert s2 not in suggestions_page
