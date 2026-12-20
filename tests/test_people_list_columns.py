"""The Labels and Household columns of the People list (the answer of 2026-12-18).

The tests run through the web route `/`. The seed gives two useful keys. The key `ui`
holds the labels family and daycare. Jan holds the labels family and work, so `ui` sees
one of the two. The key `cos-bot` holds the label family and has no `address` field
group, so it sees no household.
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

HOST = "127.0.0.1:8097"
ORIGIN = f"http://{HOST}"


@pytest.fixture(scope="module")
def world():
    url = _fresh_database("people_list_columns_test")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        ids = seed.load(conn)
        conn.commit()
    return World(url, ids)


@pytest.fixture(scope="module")
def pool(world):
    pool = make_pool(world.conninfo)
    yield pool
    pool.close()


@pytest.fixture(scope="module")
def cache():
    return {}


def client_for(pool, cache, key):
    app = build_ui_app(pool, hosts=(HOST, "localhost:8097"))
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    name, password = web_user(pool, key, cache)
    login_as(client, name, password, ORIGIN)
    return client


def row_of(html, person_id):
    """The table row of one person, as text of the HTML."""
    found = re.search(rf'<tr><td dir="auto"><a href="/people/{person_id}">.*?</tr>', html, re.S)
    assert found, "the person has no row"
    return found.group(0)


def test_labels_column_shows_only_the_labels_of_the_key(pool, cache, world):
    # The leak rule: Jan holds family and work, and the key `ui` holds no work label.
    html = client_for(pool, cache, DEV_KEYS["ui"]).get("/").text
    row = row_of(html, world.ids["jan"])
    assert 'class="col-extra muted"' in row
    assert ">family<" in row
    assert "work" not in row
    assert '<th scope="col" class="col-extra">Labels</th>' in html


def test_the_network_key_sees_the_other_label_of_jan(pool, cache, world):
    # The mirror case: a key that holds work and not family sees the label work only.
    html = client_for(pool, cache, DEV_KEYS["network-bot"]).get("/").text
    row = row_of(html, world.ids["jan"])
    assert ">work<" in row
    assert "family" not in row


def test_household_column_links_to_the_household(pool, cache, world):
    html = client_for(pool, cache, DEV_KEYS["ui"]).get("/").text
    assert '<th scope="col" class="col-extra">Household</th>' in html
    row = row_of(html, world.ids["jan"])
    assert re.search(r'<a href="/households/[0-9a-f-]{36}">[^<]+</a>', row)
    # A person with no household has an empty cell, and the row has no household link.
    assert "/households/" not in row_of(html, world.ids["unnamed"])


def test_a_key_without_the_address_group_sees_no_household(pool, cache, world):
    # The leak rule: the field group `address` gates the household column.
    html = client_for(pool, cache, DEV_KEYS["cos-bot"]).get("/").text
    assert "Household</th>" not in html
    row = row_of(html, world.ids["jan"])
    assert "/households/" not in row
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        household = conn.execute(
            "SELECT display_name FROM entities WHERE id = %s", (world.ids["h_linden"],)
        ).fetchone()["display_name"]
    assert household not in html


def test_a_name_search_shows_the_same_columns(pool, cache, world):
    html = client_for(pool, cache, DEV_KEYS["ui"]).get("/?q=Jan").text
    row = row_of(html, world.ids["jan"])
    assert ">family<" in row
    assert "/households/" in row
    assert "Household</th>" in html


def test_the_default_answer_of_list_people_keeps_its_short_form(world):
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        plain = service.list_people(conn, scope)["people"]
        wide = service.list_people(conn, scope, columns=True)["people"]
    assert all("labels" not in p and "households" not in p for p in plain)
    assert all("labels" in p and "households" in p for p in wide)


def test_the_queries_do_not_grow_with_the_people_of_a_page(world):
    # One query for the labels and one for the households serve the whole page.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        counts = []
        for limit in (2, 20):
            seen = []
            real = conn.execute

            def counting(*a, _real=real, _seen=seen, **k):
                _seen.append(1)
                return _real(*a, **k)

            conn.execute = counting
            try:
                service.list_people(conn, scope, columns=True, limit=limit)
            finally:
                del conn.execute
            counts.append(len(seen))
    assert counts[0] == counts[1]
