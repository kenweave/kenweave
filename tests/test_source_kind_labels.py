"""The labels of the source kinds (X11 of the tool review, the web part).

Migration 0035 gives each of the four terms of the scheme `source_kind` an English
preferred label. The person page and the household page show the label in place of
the code. A term without a label shows the code, as today. The answer of
`vocabulary_list` gives the label in the field `label`, as its schema always said
(the code when the store has no other).

The migration check runs on the shared test database of the seed, in a transaction
that rolls back. The page tests run through the web routes, and the tool test
through the tool function, in their own committed database, as test_follow_ups.py
does.
"""

import asyncio
import re

import psycopg
import pytest
from psycopg.rows import dict_row

from kenweave import seed, service
from kenweave.db import make_pool
from kenweave.migrate import migrate
from kenweave.scope import authenticate
from kenweave.seed import DEV_KEYS
from kenweave.server import build_server, current_scope

from .conftest import World, _fresh_database
from .test_web import make_client

# The content of one source mark, as the templates render it.
MARK = r'title="Source of the value">([^<]*)<'


def test_the_four_terms_have_an_english_preferred_label(conn):
    # Migration 0035 (X11, the web part): one preferred English label per term.
    rows = conn.execute(
        "SELECT t.code, l.label FROM vocabulary_term_labels l"
        " JOIN vocabulary_terms t ON t.id = l.term_id"
        " JOIN vocabulary_schemes s ON s.id = t.scheme_id"
        " WHERE s.code = 'source_kind' AND l.language = 'en' AND l.kind = 'preferred'"
    ).fetchall()
    assert {r["code"]: r["label"] for r in rows} == {
        "from_person": "told by the person",
        "web": "from the web",
        "other_person": "told by another person",
        "import": "from an import",
    }


# --- the pages and the tool: a committed database of their own -------------------------


@pytest.fixture(scope="module")
def labels_world():
    url = _fresh_database("people_source_kind_labels")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        ids = seed.load(conn)
    return World(url, ids)


@pytest.fixture(scope="module")
def labels_pool(labels_world):
    pool = make_pool(labels_world.conninfo)
    yield pool
    pool.close()


@pytest.fixture(scope="module")
def labels_client(labels_pool):
    return make_client(labels_pool)


@pytest.fixture(scope="module")
def labels_server(labels_pool):
    return build_server(labels_pool)


def _call_tool(world, server, name, args, key="ui"):
    """One call of the MCP server against the committed database, with the dev key."""
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS[key])
    tok = current_scope.set(scope)
    try:
        return asyncio.run(server.call_tool(name, args))
    finally:
        current_scope.reset(tok)


def _ok(result) -> dict:
    assert not result.is_error, result.structured_content
    return result.structured_content


def _add_note(world: World, text: str, linked: str, source: dict) -> str:
    """One note with a source, on the committed database of the module."""
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, seed.DEV_KEYS["ui"])
        assert scope is not None
        out = service.add_note(conn, scope, text, linked_ids=[linked], source=source)
        conn.commit()
        return str(out["note"]["id"])


def test_the_person_page_shows_the_label_not_the_code(labels_world, labels_client):
    # X11, the web part: the mark of the note shows the label "told by the person",
    # in place of the code "from_person".
    _add_note(
        labels_world,
        "Met Jan in March 2026 at the Fit Gym.",
        labels_world.ids["jan"],
        source={"kind": "from_person", "purpose": "Jan said it at the gym."},
    )
    html = labels_client.get(f"/people/{labels_world.ids['jan']}").text
    assert "told by the person" in html
    # The code shows nowhere on the page.
    assert "from_person" not in html
    # The seed gives Jan a web search. Its enrichment mark shows the label too, with
    # the proposed flag: one macro covers every mark on the page.
    assert "from the web, proposed" in html


def test_the_household_page_shows_the_label_not_the_code(labels_world, labels_client):
    # The household page shows the mark of the note too (the answer of 2026-12-18):
    # the label "from the web", in place of the code "web". A web source is
    # proposed, so the mark holds the flag. The regex avoids the word "web" inside
    # the label.
    _add_note(
        labels_world,
        "The opening hours are on the site of the kindergarten.",
        labels_world.ids["kindergarten"],
        source={"kind": "web", "url": "https://example.invalid/hours"},
    )
    html = labels_client.get(f"/households/{labels_world.ids['kindergarten']}").text
    marks = re.findall(MARK, html)
    # The seed note on the kindergarten has no source, so this is the only mark.
    assert marks == ["from the web, proposed"]


def test_a_term_without_a_label_shows_the_code(labels_world, labels_client):
    # The fallback rule: a term that the owner adds later has no label until they
    # add one, and the page shows the code, as today.
    with psycopg.connect(labels_world.conninfo, row_factory=dict_row) as conn:
        conn.execute(
            "INSERT INTO vocabulary_terms (scheme_id, code, definition)"
            " SELECT id, 'newsletter', 'A newsletter of the project.'"
            " FROM vocabulary_schemes WHERE code = 'source_kind'"
            " ON CONFLICT (scheme_id, code) DO NOTHING"
        )
        conn.commit()
    _add_note(
        labels_world,
        "The project news come by newsletter.",
        labels_world.ids["jan"],
        source={"kind": "newsletter", "purpose": "The project sends it."},
    )
    html = labels_client.get(f"/people/{labels_world.ids['jan']}").text
    marks = re.findall(MARK, html)
    assert "newsletter" in marks


def test_vocabulary_list_gives_the_label_in_the_label_field(labels_world, labels_server):
    # The side effect of the migration: the field `label` of the answer holds the
    # English preferred label, and the field `code` holds the code. The test calls
    # the tool function, as the repo rule says.
    data = _ok(
        _call_tool(labels_world, labels_server, "vocabulary_list", {"scheme": "source_kind"})
    )
    terms = {t["code"]: t for t in data["terms"]}
    assert terms["from_person"]["label"] == "told by the person"
    assert terms["from_person"]["code"] == "from_person"
    assert terms["import"]["label"] == "from an import"
