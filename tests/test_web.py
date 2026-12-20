"""The web app with the Starlette test client, against a real Postgres.

The web routes commit their writes, so this module has a database of its own.
"""

import datetime as dt
import hashlib
import re
import uuid
from urllib.parse import quote

import psycopg
import pytest
from psycopg.rows import dict_row
from starlette.testclient import TestClient

from kenweave import importer, keys, login, members, seed, service, users, vcard
from kenweave.db import make_pool
from kenweave.migrate import migrate
from kenweave.scope import authenticate, hash_key
from kenweave.seed import DEV_KEYS
from kenweave.web import security
from kenweave.web.app import HERE, build_ui_app, static_url

from .conftest import ROOT, World, _fresh_database, login_as, make_key, web_user

STATIC = HERE / "static"

HOST = "127.0.0.1:8090"
ORIGIN = f"http://{HOST}"


@pytest.fixture(scope="module")
def world():
    url = _fresh_database("people_web_test")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        ids = seed.load(conn)
    return World(url, ids)


@pytest.fixture(scope="module")
def pool(world):
    pool = make_pool(world.conninfo)
    yield pool
    pool.close()


def _webtest_cache(pool) -> dict[str, tuple[str, str]]:
    """The cache of the webtest users of one pool. The cache lives on the pool
    object: two modules with two pools and two databases do not share entries.
    A module-level cache broke the full run of 2026-12-15: a file that imports
    make_client logged in with its own pool and filled the cache of this module
    with users that exist only in its own database."""
    cache: dict[str, tuple[str, str]] | None = getattr(pool, "_webtest_cache", None)
    if cache is None:
        cache = {}
        pool._webtest_cache = cache
    return cache


def make_client(pool, key: str | None = DEV_KEYS["ui"], **kw) -> TestClient:
    # Step 2: the web app acts through sessions. The client logs in as a user
    # whose web key copies the scope of the given key.
    app = build_ui_app(pool, hosts=(HOST, "localhost:8090"), **kw)
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    if key is not None:
        login_name, password = web_user(pool, key, _webtest_cache(pool))
        login_as(client, login_name, password, ORIGIN)
    return client


@pytest.fixture(scope="module")
def client(pool):
    # One app per module: the Jinja template cache is shared between the tests,
    # so a test does not recompile every template. The CSRF token is a pure
    # function of the cookie, and each TestClient keeps its own cookie jar.
    return make_client(pool)


def token(client: TestClient) -> str:
    html = client.get("/people/new").text
    match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', html)
    assert match
    return match.group(1)


def post(client: TestClient, path: str, data: dict, **kw):
    data = {"csrf_token": token(client), **data}
    return client.post(path, data=data, headers={"Origin": ORIGIN}, **kw)


def count(world, table: str) -> int:
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        return conn.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]  # noqa: S608


def person_id_from(response) -> str:
    assert response.status_code == 303, response.text
    return response.headers["location"].split("?")[0].rsplit("/", 1)[-1]


# --- pages -------------------------------------------------------------------------------


def test_index_shows_the_seed_family_and_search(client):
    html = client.get("/").text
    assert "Hendrik Vos" in html and "Els Vos" in html
    found = client.get("/?q=Janneman").text
    assert "Jan Vos" in found and "Hendrik Vos" not in found


def test_person_page(client, world):
    html = client.get(f"/people/{world.ids['jan']}").text
    assert "Jan Vos" in html and "1980-05-14" in html
    assert "jan@example.invalid" in html and "Linden Street 4" in html
    assert "Noa Vos" in html  # a child
    noa = client.get(f"/people/{world.ids['noa']}").text
    assert "Grandparents" in noa and "Hendrik Vos" in noa  # derived


def test_unknown_and_hidden_person_look_the_same(pool, client, world):
    missing = client.get("/people/00000000-0000-0000-0000-000000000000")
    leak = make_client(pool, DEV_KEYS["leak"]).get(f"/people/{world.ids['jan']}")
    assert missing.status_code == leak.status_code == 404
    message = '<p class="alert alert-error">No entity with this ID is visible to this key.</p>'
    assert message in missing.text and message in leak.text
    assert client.get("/people/not-a-uuid").status_code in (400, 404)


def test_households_pages(client, world):
    assert "Linden Street 4" in client.get("/households").text
    html = client.get(f"/households/{world.ids['h_linden']}").text
    assert "Noa Vos" in html and "Utrecht" in html
    # The members have relations to each other. Nobody is without one.
    assert "daughter of Jan Vos and Sanne Mulder" in html
    assert "Members without a relation to another member" in html
    assert '<p class="muted">None.</p>' in html


def test_households_page_searches_by_name(client, world):
    # A part of the name of a place finds it, and a small typo still finds it
    # (the fuzzy search of find_place).
    found = client.get("/households?q=Linden").text
    assert "Linden Street 4" in found and "Park Road 9" not in found
    typo = client.get("/households?q=Lindn").text
    assert "Linden Street 4" in typo
    # A search together with a label gives only the places that have that label:
    # the daycare place stays with the daycare label, and the family place of a
    # search leaves with it.
    kept = client.get(f"/households?q=Gym&label={world.ids['label:daycare']}").text
    assert "Fit Gym" in kept
    left = client.get(f"/households?q=Street&label={world.ids['label:daycare']}").text
    assert "Linden Street 4" not in left
    assert "No household or place has this name and this label." in left
    # A search that finds nothing shows the empty state of the name search
    # (step 2 of the help plan).
    none = client.get("/households?q=Zzqqx").text
    assert "No household or place has this name." in none
    assert "Linden Street 4" not in none
    # A page without a search still lists the places, as before.
    assert "Linden Street 4" in client.get("/households").text


def test_households_search_leak_rule(pool, world):
    # Leak rule: a key that cannot see a place does not find it with a search.
    leak = make_client(pool, DEV_KEYS["leak"])
    html = leak.get("/households?q=Linden").text
    assert "Linden Street 4" not in html
    assert "No household or place has this name." in html
    # The key sees no place at all. The page without a search shows the empty
    # state of the write access (step 2 of the help plan), so the search text
    # only shows with a search.
    html = leak.get("/households").text
    assert "Add a household for a family, or a place such as a school." in html


def test_the_person_page_shows_the_last_contact(client, pool, world):
    # The last contact of the page is the same day as last_contact in get_person, in the
    # top table after Labels. A person without a contact shows a dash. A key that does not
    # see the field group properties gets no row.
    name = f"Day of contact {uuid.uuid4().hex[:6]}"
    key = "noprops-test-key"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        assert scope is not None
        with_day = service.set_person(
            conn, scope, name=name, contacted_on="2026-06-01", labels=["family"]
        )["person"]["id"]
        with_none = service.set_person(conn, scope, name=f"{name} none", labels=["family"])[
            "person"
        ]["id"]
        day = (service.get_person(conn, scope, with_day)["person"].get("properties") or {}).get(
            "last_contact"
        )
        assert day == "2026-06-01"
        make_key(
            conn,
            "noprops",
            world.ids["user:owner"],
            key_hash=hash_key(key),
            fields=["relations"],
            labels=[world.ids["label:family"]],
        )
        conn.commit()
        try:
            html = client.get(f"/people/{with_day}").text
            assert day in html
            assert html.index("<dt>Labels</dt>") < html.index("<dt>Last contact</dt>")
            assert "<dt>Last contact</dt><dd>-</dd>" in client.get(f"/people/{with_none}").text
            no_props = make_client(pool, key).get(f"/people/{with_day}")
            assert no_props.status_code == 200
            assert "<dt>Last contact</dt>" not in no_props.text
        finally:
            conn.execute(
                "DELETE FROM key_labels WHERE key_id = (SELECT id FROM keys WHERE name = 'noprops')"
            )
            conn.execute("DELETE FROM keys WHERE name = 'noprops'")
            conn.execute("DELETE FROM entities WHERE id = %s", (with_day,))
            conn.execute("DELETE FROM entities WHERE id = %s", (with_none,))
            conn.commit()


def test_the_person_page_shows_the_enrichment_source_mark(client, pool, world):
    # The page shows the source mark of the enrichment, with the same macro as the other
    # values. The mark shows only where its value shows: a key that does not see the field
    # group properties sees neither the enrichment nor its mark.
    jan = world.ids["jan"]
    key = "noenr-test-key"
    html = client.get(f"/people/{jan}").text
    # The value shows (the status of the search), and the mark carries the kind and flag.
    assert "found" in html
    assert 'title="Source of the value"' in html
    assert "web, proposed" in html
    # A key that does not see the field group properties sees no mark.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        make_key(
            conn,
            "noenr",
            world.ids["user:owner"],
            key_hash=hash_key(key),
            fields=["relations"],
            labels=[world.ids["label:family"]],
        )
        conn.commit()
        try:
            no_props = make_client(pool, key).get(f"/people/{jan}")
            assert no_props.status_code == 200
            assert 'title="Source of the value"' not in no_props.text
        finally:
            conn.execute(
                "DELETE FROM key_labels WHERE key_id = (SELECT id FROM keys WHERE name = 'noenr')"
            )
            conn.execute("DELETE FROM keys WHERE name = 'noenr'")
            conn.commit()


def test_the_person_page_shows_the_source_mark_of_each_note(client, pool, world):
    # The page shows the source mark of a note, with the same macro as the other values.
    # The mark shows only where its value shows: a key that does not see the note sees no
    # mark of it.
    jan = world.ids["jan"]
    note_text = f"A note with a mark {uuid.uuid4().hex[:6]}"
    key = "nonote-test-key"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        assert scope is not None
        note_id = service.add_note(
            conn,
            scope,
            text=note_text,
            linked_ids=[jan],
            source={"kind": "web", "url": "https://harbor-bridge.example.org"},
        )["note"]["id"]
        make_key(
            conn,
            "nonote",
            world.ids["user:owner"],
            key_hash=hash_key(key),
            fields=["relations"],
            labels=[world.ids["label:family"]],
        )
        conn.commit()
        try:
            html = client.get(f"/people/{jan}").text
            assert note_text in html
            # The mark of the note sits right after the text of the note.
            assert (
                re.search(
                    re.escape(note_text)
                    + r'\s*<span class="muted small" title="Source of the value">',
                    html,
                )
                is not None
            )
            # A key that does not see the notes sees no note and no mark.
            no_note = make_client(pool, key).get(f"/people/{jan}")
            assert no_note.status_code == 200
            assert note_text not in no_note.text
            assert 'title="Source of the value"' not in no_note.text
        finally:
            conn.execute(
                "DELETE FROM key_labels WHERE key_id = (SELECT id FROM keys WHERE name = 'nonote')"
            )
            conn.execute("DELETE FROM keys WHERE name = 'nonote'")
            conn.execute("DELETE FROM entities WHERE id = %s", (note_id,))
            conn.commit()


def test_the_households_page_hides_the_address_without_the_field(pool, world):
    # A key that sees the family places but has no address field group.
    key = "noaddr-test-key"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        make_key(
            conn,
            "noaddr",
            world.ids["user:owner"],
            key_hash=hash_key(key),
            fields=["relations"],
            labels=[world.ids["label:family"]],
        )
        conn.commit()
        try:
            narrow = make_client(pool, key)
            html = narrow.get("/households").text
            assert "Linden Street 4" in html and "Utrecht" not in html
            assert "Utrecht" in make_client(pool).get("/households").text
        finally:
            conn.execute(
                "DELETE FROM key_labels WHERE key_id = (SELECT id FROM keys WHERE name = 'noaddr')"
            )
            conn.execute("DELETE FROM keys WHERE name = 'noaddr'")
            conn.commit()


def test_names_are_escaped(client, world):
    r = post(client, "/people/new", {"name": "<script>alert(1)</script>", "labels": ""})
    pid = person_id_from(r)
    for page in (f"/people/{pid}", "/", f"/people/{pid}/edit"):
        html = client.get(page).text
        assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in client.get(f"/people/{pid}").text


# --- writes ------------------------------------------------------------------------------


def test_add_person_with_everything_and_audit(client, world):
    audit_before = count(world, "audit_log")
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        labels = {x["name"]: x["id"] for x in service.list_labels(conn, scope)}
    r = post(
        client,
        "/people/new",
        {
            "name": "Web Testpersoon",
            "gender": "female",
            "birthday": "1991-02-03",
            "labels": [labels["family"], labels["daycare"]],
            "alias_name_0": "Webbie", "alias_kind_0": "nickname", "alias_lang_0": "nl",
            "alias_name_1": "Tante Web", "alias_kind_1": "alias", "alias_lang_1": "nl",
            "alias_users_1": world.ids["noa"],
            "chan_kind_0": "phone", "chan_value_0": "+31 6 5555 5555",
            "chan_kind_1": "mail", "chan_value_1": "web@example.invalid",
            "chan_pref": "1",
        },
    )  # fmt: skip
    pid = person_id_from(r)
    html = client.get(r.headers["location"]).text
    assert "Saved" in html and "Web Testpersoon" in html and "1991-02-03" in html
    assert "Webbie" in html and "Tante Web" in html and "web@example.invalid" in html
    assert "daycare" in html
    assert count(world, "audit_log") > audit_before
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT k.name FROM audit_log a JOIN keys k ON k.id = a.key_id WHERE a.target_id = %s",
            (pid,),
        ).fetchall()
    # Step 2: the session acts through the web key of the user, so the audit rows
    # hold the web key, not the old ui key.
    assert {r["name"] for r in row} == {"web"}


def test_edit_person(client):
    pid = person_id_from(post(client, "/people/new", {"name": "Eerst", "labels": ""}))
    form = client.get(f"/people/{pid}/edit").text
    assert 'value="Eerst"' in form
    r = post(
        client, f"/people/{pid}/edit",
        {"name": "Daarna", "birthday_no_year": "--02-29", "gender": "other",
         "labels": "", "alias_name_0": "Bijnaam", "alias_kind_0": "nickname"},
    )  # fmt: skip
    # No label was sent: the form shows again with an error and keeps what was typed.
    assert r.status_code == 400 and "at least one label" in r.text and "Daarna" in r.text
    labels = re.findall(r'name="labels" value="([0-9a-f-]+)"', form)
    r = post(
        client, f"/people/{pid}/edit",
        {"name": "Daarna", "birthday_no_year": "--02-29", "gender": "other", "labels": labels[0],
         "alias_name_0": "Bijnaam", "alias_kind_0": "nickname"},
    )  # fmt: skip
    html = client.get(r.headers["location"]).text
    assert "Daarna" in html and "--02-29" in html and "no year" in html and "Bijnaam" in html


def test_the_person_form_saves_the_name_parts(client, world):
    # The form saves the parts, and the person page shows the set parts under the name.
    r = post(
        client,
        "/people/new",
        {"name": "Ruth Testpersoon", "given_name": "Ruth", "middle_name": "Miriam",
         "family_name": "Testpersoon", "labels": ""},
    )  # fmt: skip
    pid = person_id_from(r)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT given_name, middle_name, family_name FROM entities WHERE id = %s", (pid,)
        ).fetchone()
    assert (row["given_name"], row["middle_name"], row["family_name"]) == (
        "Ruth",
        "Miriam",
        "Testpersoon",
    )
    page = client.get(f"/people/{pid}").text
    assert "Ruth Miriam Testpersoon" in page
    # The parts are in the edit form, and an edit that leaves them empty clears them.
    form = client.get(f"/people/{pid}/edit").text
    assert 'value="Ruth"' in form and 'value="Miriam"' in form and 'value="Testpersoon"' in form
    labels = re.findall(r'name="labels" value="([0-9a-f-]+)"', form)
    r = post(client, f"/people/{pid}/edit", {"name": "Ruth Testpersoon", "labels": labels[0]})
    assert r.status_code == 303
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT given_name, middle_name, family_name FROM entities WHERE id = %s", (pid,)
        ).fetchone()
    assert (row["given_name"], row["middle_name"], row["family_name"]) == (None, None, None)
    assert "Ruth Miriam" not in client.get(f"/people/{pid}").text


def test_an_edit_with_an_empty_name_keeps_the_name_of_the_person(client, world):
    # The name from the parts is for a new person only (the plan, part B). An edit of an
    # existing person with an empty name field and filled parts refuses the save, and the
    # person stays as it was.
    r = post(
        client,
        "/people/new",
        {"name": "Dina Levi", "given_name": "Dina", "family_name": "Levi", "labels": ""},
    )
    pid = person_id_from(r)
    form = client.get(f"/people/{pid}/edit").text
    labels = re.findall(r'name="labels" value="([0-9a-f-]+)"', form)
    r = post(
        client,
        f"/people/{pid}/edit",
        {"name": "", "given_name": "Dina", "family_name": "Levi", "labels": labels[0]},
    )
    assert r.status_code == 400 and "no name or description" in r.text
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT display_name, given_name, family_name FROM entities WHERE id = %s", (pid,)
        ).fetchone()
    assert (row["display_name"], row["given_name"], row["family_name"]) == (
        "Dina Levi",
        "Dina",
        "Levi",
    )


def test_the_died_field_stores_the_three_forms_and_shows_the_error(client):
    labels = re.findall(r'name="labels" value="([0-9a-f-]+)"', client.get("/people/new").text)
    r = post(
        client, "/people/new",
        {"name": "Dode Testman", "birthday": "1950-02-03", "died": "2021-03-14",
         "labels": labels[0]},
    )  # fmt: skip
    pid = person_id_from(r)
    page = client.get(f"/people/{pid}").text
    # The person page shows the death below the birthday.
    assert "Passed away</dt><dd>2021-03-14" in page
    assert page.index("1950-02-03") < page.index("Passed away</dt>")
    form = client.get(f"/people/{pid}/edit").text
    assert 'name="died"' in form and 'value="2021-03-14"' in form
    base = {"name": "Dode Testman", "birthday": "1950-02-03", "labels": labels[0]}
    for value in ("2019", "unknown", "2020-05-05"):
        r = post(client, f"/people/{pid}/edit", {**base, "died": value})
        assert r.status_code == 303
        assert f"Passed away</dt><dd>{value}" in client.get(f"/people/{pid}").text
    # The same errors as the tool, with an example. The form keeps what was typed.
    for value, text in (
        ("soon", "must look like YYYY-MM-DD, YYYY or unknown"),
        ("9999", "in the future"),
        ("1949", "before the birthday"),
    ):
        r = post(client, f"/people/{pid}/edit", {**base, "died": value})
        assert r.status_code == 400 and text in r.text and "2021-03-14" in r.text
        assert f'value="{value}"' in r.text
    assert "Passed away</dt><dd>2020-05-05" in client.get(f"/people/{pid}").text
    # An empty field clears the death, and the person page has no "Passed away" line.
    r = post(client, f"/people/{pid}/edit", {**base, "died": ""})
    assert r.status_code == 303
    assert "Passed away</dt>" not in client.get(f"/people/{pid}").text


def test_add_change_and_delete_a_profile(client):
    # The new person form has one empty profile row.
    new = client.get("/people/new").text
    assert 'name="profile_site_0"' in new and 'name="profile_url_0"' in new
    pid = person_id_from(post(client, "/people/new", {"name": "Profiel Persoon", "labels": ""}))
    form = client.get(f"/people/{pid}/edit").text
    labels = re.findall(r'name="labels" value="([0-9a-f-]+)"', form)
    # Add a profile. An empty second row is ignored.
    r = post(
        client, f"/people/{pid}/edit",
        {"name": "Profiel Persoon", "labels": labels[0],
         "profile_site_0": "LinkedIn", "profile_url_0": "https://www.linkedin.com/in/profiel",
         "profile_site_1": "", "profile_url_1": ""},
    )  # fmt: skip
    assert r.status_code == 303, r.text
    html = client.get(f"/people/{pid}").text
    assert "linkedin" in html and "https://www.linkedin.com/in/profiel" in html
    # The edit form shows the stored profile, in lower case.
    edit = client.get(f"/people/{pid}/edit").text
    assert 'value="linkedin"' in edit and 'value="https://www.linkedin.com/in/profiel"' in edit
    # A new list replaces the stored list.
    r = post(
        client, f"/people/{pid}/edit",
        {"name": "Profiel Persoon", "labels": labels[0],
         "profile_site_0": "website", "profile_url_0": "https://profiel.example"},
    )  # fmt: skip
    assert r.status_code == 303, r.text
    html = client.get(f"/people/{pid}").text
    assert "https://profiel.example" in html and "linkedin.com" not in html
    # An empty list clears the profiles.
    r = post(client, f"/people/{pid}/edit", {"name": "Profiel Persoon", "labels": labels[0]})
    assert r.status_code == 303, r.text
    html = client.get(f"/people/{pid}").text
    assert "No profiles." in html and "profiel.example" not in html


def test_add_and_clear_the_networking_fields(client):
    from kenweave import periods  # noqa: PLC0415

    # The new person form has the networking fields.
    new = client.get("/people/new").text
    assert (
        'name="interests"' in new
        and 'name="enrich_status"' in new
        and 'name="enrich_sources"' in new
    )
    today = periods.today().isoformat()
    pid = person_id_from(
        post(
            client, "/people/new",
            {"name": "Netwerk Persoon", "labels": "",
             "interests": " Sailing ,  Jazz  Club", "likes": "Dana", "dislikes": "loud music",
             "enrich_status": "found", "enrich_checked_at": today,
             "enrich_sources": "https://example.com/netwerk\nhttps://news.example.com/netwerk"},
        )
    )  # fmt: skip
    html = client.get(f"/people/{pid}").text
    # The lists are trimmed, the case stays, and the sources are links.
    assert "Sailing, Jazz Club" in html and "Dana" in html and "loud music" in html
    assert "found" in html and today in html
    assert '<a href="https://news.example.com/netwerk">' in html
    # The edit form shows the stored values.
    edit = client.get(f"/people/{pid}/edit").text
    assert 'value="Sailing, Jazz Club"' in edit
    assert '<option value="found" selected>' in edit
    assert f'value="{today}"' in edit
    # A new list replaces the stored list, and an empty status clears the enrichment.
    labels = re.findall(r'name="labels" value="([0-9a-f-]+)"', edit)
    r = post(
        client,
        f"/people/{pid}/edit",
        {"name": "Netwerk Persoon", "labels": labels[0], "interests": "Chess"},
    )
    assert r.status_code == 303, r.text
    html = client.get(f"/people/{pid}").text
    assert "Chess" in html and "Sailing" not in html
    assert "No search." in html and "news.example.com" not in html
    assert "No likes." in html and "No dislikes." in html


def test_new_person_gets_only_the_chosen_label(client, world):
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        labels = {x["name"]: x["id"] for x in service.list_labels(conn, scope)}
    # The user unticks the default label "family" and ticks "daycare".
    pid = person_id_from(
        post(client, "/people/new", {"name": "Alleen Opvang", "labels": labels["daycare"]})
    )
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert [x["name"] for x in service.entity_labels(conn, scope, pid)] == ["daycare"]
    assert "the default label (family)" in client.get("/people/new").text


def test_a_label_outside_the_key_fails(pool, world):
    # the network bot holds the label work only. A form that sends the family label fails.
    q = make_client(pool, DEV_KEYS["network-bot"])
    r = post(q, "/people/new", {"name": "Geen Label", "labels": world.ids["label:family"]})
    assert r.status_code == 400 and "No entity with this ID is visible to this key." in r.text


def test_arrows_and_save_and_edit_next(client):
    a, b, c = (
        person_id_from(post(client, "/people/new", {"name": f"Pijl {x}", "labels": ""}))
        for x in "ABC"
    )
    page = client.get(f"/people/{b}").text
    assert f'href="/people/{a}" rel="prev"' in page and f'href="/people/{c}" rel="next"' in page
    form = client.get(f"/people/{b}/edit").text
    assert f'href="/people/{c}/edit" rel="next"' in form and "Save and edit next" in form
    labels = re.findall(r'name="labels" value="([0-9a-f-]+)" checked', form)
    r = post(
        client, f"/people/{b}/edit",
        {"name": "Pijl B", "gender": "male", "labels": labels, "then": "next"},
    )  # fmt: skip
    assert r.headers["location"] == f"/people/{c}/edit?done=saved"
    assert "male" in client.get(f"/people/{b}").text
    # The plain "Save" button still goes back to the person page.
    r = post(client, f"/people/{b}/edit", {"name": "Pijl B", "labels": labels})
    assert r.headers["location"] == f"/people/{b}?done=saved"


def test_a_failed_save_writes_nothing(client, world):
    before = count(world, "entities")
    r = post(client, "/people/new", {"name": "Half", "birthday": "geen datum", "labels": ""})
    assert r.status_code == 400 and "not a date" in r.text
    r = post(client, "/people/new", {"name": "Half", "chan_kind_0": "mail", "chan_value_0": "x"})
    assert r.status_code == 400
    assert count(world, "entities") == before


def test_birthday_and_birthday_no_year_together_fail(client):
    r = post(
        client,
        "/people/new",
        {"name": "Beide", "labels": "", "birthday": "2000-01-01", "birthday_no_year": "--01-02"},
    )  # fmt: skip
    assert r.status_code == 400 and "not both" in r.text


def test_household_member_and_end_relation(client, world):
    r = post(
        client, "/households/new",
        {"street": "Web Straat 1", "city": "Zeist", "postal_code": "3700 AA"},
    )  # fmt: skip
    hid = person_id_from(r)
    assert "Web Straat 1, Zeist" in client.get(f"/households/{hid}").text
    pid = person_id_from(post(client, "/people/new", {"name": "Inwoner", "labels": ""}))
    r = post(
        client, "/members",
        {"place_id": hid, "person_id": pid, "start_date": "2026-01-01", "next": f"/people/{pid}"},
    )  # fmt: skip
    assert r.headers["location"] == f"/people/{pid}?done=added"
    html = client.get(f"/households/{hid}").text
    assert "Inwoner" in html and "from 2026-01-01" in html
    rel_id = re.search(r"/relations/([0-9a-f-]+)/end", html).group(1)
    r = post(
        client, f"/relations/{rel_id}/end", {"end_date": "2026-06-01", "next": f"/households/{hid}"}
    )
    assert r.status_code == 303
    assert "until 2026-06-01" in client.get(f"/households/{hid}").text
    # The form always sends the labels. The household keeps its default label (family).
    edit = post(
        client,
        f"/households/{hid}/edit",
        {"name": "Nieuwe Naam", "street": "Web Straat 2", "labels": world.ids["label:family"]},
    )
    assert "Nieuwe Naam" in client.get(edit.headers["location"]).text


def test_end_of_a_relation_with_a_hidden_end_is_a_404(pool, world):
    # The leak key sees Noa, not Jan. Ending their link must look like an unknown ID.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rid = conn.execute(
            "SELECT id FROM relations WHERE predicate = 'parent'"
            " AND %s IN (subject_id, object_id) AND %s IN (subject_id, object_id)",
            (world.ids["jan"], world.ids["noa"]),
        ).fetchone()["id"]
    leak = make_client(pool, DEV_KEYS["leak"])
    r = post(leak, f"/relations/{rid}/end", {"end_date": "2026-01-01"})
    assert r.status_code == 404
    assert "No entity with this ID is visible to this key." in r.text


def test_household_page_lists_members_without_a_relation(client, world):
    hid = person_id_from(post(client, "/households/new", {"street": "Pad 1", "city": "Zeist"}))
    pids = [
        person_id_from(post(client, "/people/new", {"name": name, "labels": ""}))
        for name in ("Bas Wit", "Els Wit")
    ]
    for pid in pids:
        post(client, "/members", {"place_id": hid, "person_id": pid, "next": f"/people/{pid}"})
    html = client.get(f"/households/{hid}").text
    missing = html.split("Members without a relation to another member")[1].split("Add a member")[0]
    assert "Bas Wit" in missing and "Els Wit" in missing
    # A spouse relation moves both out of the list and onto the page as relations.
    post(client, "/relations", {"person_id": pids[0], "predicate": "spouse", "other_id": pids[1]})
    html = client.get(f"/households/{hid}").text
    assert "spouse of Els Wit" in html and "spouse of Bas Wit" in html
    tail = html.split("Members without a relation to another member")[1].split("Add a member")[0]
    assert "Bas Wit" not in tail


def test_add_a_relation_with_qualifier_and_dates(client, world):
    ids = world.ids
    r = post(
        client, "/relations",
        {"person_id": ids["tim"], "predicate": "parent", "other_id": ids["yara"],
         "qualifier": "step", "start_date": "2026-03-01"},
    )  # fmt: skip
    assert r.status_code == 303
    html = client.get(f"/people/{ids['tim']}").text
    assert "Yara Haddad" in html and "step" in html
    # A relation between a person and itself is refused with a message.
    r = post(
        client,
        "/relations",
        {"person_id": ids["tim"], "predicate": "knows", "other_id": ids["tim"]},
    )
    assert r.status_code == 400 and "two different" in r.text


def test_the_relation_form_adds_and_ends_a_partner(client, world):
    pids = [
        person_id_from(post(client, "/people/new", {"name": name, "labels": ""}))
        for name in ("Rob Partnerman", "Lia Partnerman")
    ]
    page = client.get(f"/people/{pids[0]}").text
    assert '<option value="partner">the partner of</option>' in page
    r = post(
        client, "/relations",
        {"person_id": pids[0], "predicate": "partner", "other_id": pids[1],
         "start_date": "2024-01-01"},
    )  # fmt: skip
    assert r.status_code == 303
    for me, other in ((pids[0], "Lia Partnerman"), (pids[1], "Rob Partnerman")):
        html = client.get(f"/people/{me}").text
        assert "partner of" in html and other in html
    # The partner is a plain relation: no step-parent or in-law block appears.
    assert "Step-parents" not in client.get(f"/people/{pids[0]}").text
    html = client.get(f"/people/{pids[0]}").text
    rel_id = re.search(r"/relations/([0-9a-f-]+)/end", html).group(1)
    r = post(client, f"/relations/{rel_id}/end", {"end_date": "2025-01-01"})
    assert r.status_code == 303
    assert "until 2025-01-01" in client.get(f"/people/{pids[0]}").text


def test_the_relation_form_adds_a_friend(client, world):
    ids = world.ids
    page = client.get(f"/people/{ids['karin']}").text
    assert '<option value="friend">a friend of</option>' in page
    r = post(
        client, "/relations",
        {"person_id": ids["karin"], "predicate": "friend", "other_id": ids["sophie"]},
    )  # fmt: skip
    assert r.status_code == 303, r.text
    html = client.get(f"/people/{ids['karin']}").text
    assert "Sophie Peters" in html and "friend" in html


def test_the_relation_edit_form_switches_to_a_friend(client, world):
    ids = world.ids
    r = post(
        client, "/relations",
        {"person_id": ids["finn"], "predicate": "knows", "other_id": ids["lars"]},
    )  # fmt: skip
    assert r.status_code == 303, r.text
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rid = conn.execute(
            "SELECT id FROM relations WHERE predicate = 'knows'"
            " AND %s IN (subject_id, object_id) AND %s IN (subject_id, object_id)",
            (ids["finn"], ids["lars"]),
        ).fetchone()["id"]
    form = client.get(f"/relations/{rid}/edit").text
    assert '<option value="knows" selected>acquaintance</option>' in form
    r = post(client, f"/relations/{rid}/edit", {"predicate": "friend", "role": ""})
    assert r.status_code == 303, r.text
    assert (
        '<option value="friend" selected>friend</option>'
        in client.get(f"/relations/{rid}/edit").text
    )
    # A parent link has no type select.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        parent = conn.execute(
            "SELECT id FROM relations WHERE predicate = 'parent' LIMIT 1"
        ).fetchone()["id"]
    assert 'name="predicate"' not in client.get(f"/relations/{parent}/edit").text


def test_unsafe_next_is_ignored(client, world):
    ids = world.ids
    r = post(
        client, "/relations",
        {"person_id": ids["anna"], "predicate": "knows", "other_id": ids["lars"],
         "next": "//evil.example/x"},
    )  # fmt: skip
    assert r.headers["location"].startswith(f"/people/{ids['anna']}")


def test_a_read_only_key_cannot_write(pool, world):
    ro = make_client(pool, DEV_KEYS["cos-bot"])
    r = post(ro, "/people/new", {"name": "Nee", "labels": ""})
    assert r.status_code == 400 and "read access only" in r.text
    assert "Add a person" not in ro.get("/").text


# --- vCard import ------------------------------------------------------------------------


def upload(client, data: bytes):
    return post(client, "/import", {}, files={"file": ("contacts.vcf", data, "text/vcard")})


def test_import_preview_and_confirm(client, world):
    from pathlib import Path

    data = (Path(__file__).parent / "samples" / "google.vcf").read_bytes()
    before = count(world, "entities")
    r = upload(client, data)
    assert r.status_code == 303
    page = client.get(r.headers["location"])
    assert "Pieter van Dijk" in page.text and "Fatima El Amrani" in page.text
    assert "Not imported" in page.text and "NOTE" in page.text
    assert "the import makes a new household" in page.text
    assert count(world, "entities") == before  # the preview writes nothing
    token_ = r.headers["location"].rsplit("/", 1)[-1]
    r = post(
        client, f"/import/{token_}/confirm",
        {"action_0": "create", "address_0": "1", "action_1": "skip", "labels": ""},
    )  # fmt: skip
    assert r.status_code == 200 and "1 card written" in r.text
    assert " ," not in r.text and "new person, new household" in r.text
    assert "Pieter van Dijk" in client.get("/?q=Pieter").text
    assert "Fatima El Amrani" not in client.get("/?q=Fatima").text
    # The token works one time.
    again = post(client, f"/import/{token_}/confirm", {"action_0": "create"})
    assert again.status_code == 404 and "expired" in again.text
    # A second preview of the same file finds the stored person.
    r = upload(client, data)
    assert "similar name" in client.get(r.headers["location"]).text


def test_the_import_preview_shows_the_name_parts(client):
    data = (
        b"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Proef Persoon\r\n"
        b"N:Persoon;Proef;Middeleeuwen;;\r\nEND:VCARD\r\n"
    )
    r = upload(client, data)
    assert r.status_code == 303
    page = client.get(r.headers["location"]).text
    assert "Proef Persoon" in page
    assert "Name parts: Proef Middeleeuwen Persoon." in page


def test_import_bad_files(client):
    assert upload(client, b"").status_code == 400
    assert "no vCard cards" in upload(client, b"hello").text
    r = upload(client, b"x" * (7 * 1024 * 1024))
    assert r.status_code == 413
    assert client.get("/import/unknown-token").status_code == 404


def test_import_preview_has_no_link_for_a_non_link_social_value(client):
    data = (
        b"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Proef Persoon\r\n"
        b"X-SOCIALPROFILE;type=linkedin;u-user=p:javascript:alert(1)\r\n"
        b"END:VCARD\r\n"
    )
    r = upload(client, data)
    assert r.status_code == 303
    page = client.get(r.headers["location"]).text
    # The value is not a profile and has no link. The field is in the not-imported list.
    assert "javascript:alert(1)" not in page
    assert "X-SOCIALPROFILE" in page


# --- the vCard export ---------------------------------------------------------------------


def test_single_vcard_export(client, pool, world):
    r = client.get(f"/people/{world.ids['jan']}/vcard")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/vcard")
    # The safe name is the plain filename, the real name goes in filename* (RFC 6266).
    assert 'filename="Jan_Vos.vcf"' in r.headers["content-disposition"]
    assert "filename*=UTF-8''Jan%20Vos.vcf" in r.headers["content-disposition"]
    cards = vcard.parse_bytes(r.content)
    assert len(cards) == 1
    card = cards[0]
    assert card.name == "Jan Vos"
    assert card.birthday == dt.date(1980, 5, 14)
    # The seed has no vcard_uid, so the UID is the ID of the store.
    assert card.uid == world.ids["jan"]
    assert "Linden Street 4" in r.text
    # A person the key cannot see answers 404, the same as an unknown ID.
    leak = make_client(pool, DEV_KEYS["leak"])
    hidden = leak.get(f"/people/{world.ids['jan']}/vcard")
    missing = leak.get("/people/00000000-0000-0000-0000-000000000000/vcard")
    assert hidden.status_code == missing.status_code == 404
    assert hidden.text == missing.text


def test_single_vcard_export_with_a_read_only_key(client, pool, world):
    # The export is a read. The key `cos-bot` holds the field groups relations and notes
    # only, so its card holds the name and the UID only.
    reader = make_client(pool, DEV_KEYS["cos-bot"])
    r = reader.get(f"/people/{world.ids['jan']}/vcard")
    assert r.status_code == 200
    card = vcard.parse_bytes(r.content)[0]
    assert card.name == "Jan Vos" and card.uid == world.ids["jan"]
    assert card.birthday is None and card.channels == [] and card.address is None


def test_single_vcard_export_with_a_hebrew_name(client, pool, world):
    # A name without Latin letters gives no usable safe name, so the file is person.vcf.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        assert scope is not None
        pid = service.create_person(conn, scope, name="יוסי כהן")["person"]["id"]
        conn.commit()
    r = client.get(f"/people/{pid}/vcard")
    assert r.status_code == 200
    assert 'filename="person.vcf"' in r.headers["content-disposition"]
    assert f"filename*=UTF-8''{quote('יוסי כהן.vcf', safe='')}" in r.headers["content-disposition"]
    card = vcard.parse_bytes(r.content)[0]
    assert card.name == "יוסי כהן"


def test_the_person_page_shows_the_export_link_for_every_key(client, pool, world):
    pid = world.ids["jan"]
    page = client.get(f"/people/{pid}").text
    link = f'<a href="/people/{pid}/vcard">Export vCard</a>'
    assert 'Edit this person</a> · <a href="/merge?keep=' in page
    assert link in page
    # The read-only key sees the export link and no write link.
    ro = make_client(pool, DEV_KEYS["cos-bot"]).get(f"/people/{pid}").text
    assert link in ro
    assert "Edit this person" not in ro and "Merge this person with" not in ro


def test_forgotten_person_has_no_export(client, pool, world):
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        assert scope is not None
        pid = service.create_person(conn, scope, name="Vergetten Testpersoon")["person"]["id"]
        service.forget_person(conn, scope, pid, "Plaathouder")
        conn.commit()
    page = client.get(f"/people/{pid}").text
    assert "Export vCard" not in page
    assert client.get(f"/people/{pid}/vcard").status_code == 404


def test_export_import_round_trip_offers_the_person(client, world):
    r = client.get(f"/people/{world.ids['jan']}/vcard")
    card = vcard.parse_bytes(r.content)[0]
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        assert scope is not None
        matches = importer.find_matches(conn, scope, card)
        # The scope holds: a key that cannot see the person gets no match for the person.
        leak_scope = authenticate(conn, DEV_KEYS["leak"])
        assert leak_scope is not None
        hidden_matches = importer.find_matches(conn, leak_scope, card)
    assert matches and matches[0]["person"]["id"] == world.ids["jan"]
    assert "same vCard UID" in matches[0]["reasons"]
    assert all(m["person"]["id"] != world.ids["jan"] for m in hidden_matches)


def test_import_link_moved_to_the_people_page(client, pool):
    page = client.get("/").text
    # The link sits next to "Add a person" on the People page.
    assert '<a href="/people/new">Add a person</a> · <a href="/import">Import vCard</a>' in page
    # The menu item is gone: the text appears exactly once on the page.
    assert page.count(">Import vCard</a>") == 1
    # The read-only key sees no import link, because the import writes.
    ro = make_client(pool, DEV_KEYS["cos-bot"]).get("/").text
    assert ">Import vCard</a>" not in ro


def test_menu_people_item_is_highlighted_on_import(client):
    html = client.get("/import").text
    assert '<a href="/" aria-current="page">People</a>' in html
    # The menu item "Import vCard" is gone.
    assert 'href="/import">Import vCard' not in html


# --- the multi export ----------------------------------------------------------------------


def test_the_vcard_page_lists_the_people_with_check_boxes(client, pool, world):
    html = client.get("/vcard").text
    assert f'<input type="checkbox" name="people" value="{world.ids["jan"]}">' in html
    assert "Export the checked people" in html
    assert 'name="all" value="1"' in html
    # The name search and the label filter, as the People page has them.
    assert 'type="search" name="q"' in html
    assert 'name="label"' in html
    # The total count of the matches is shown.
    assert "people" in html
    # The People page has the link to the export page, for every key.
    page = client.get("/").text
    assert '<a href="/vcard">Export people to vCard</a>' in page
    ro = make_client(pool, DEV_KEYS["cos-bot"]).get("/").text
    assert '<a href="/vcard">Export people to vCard</a>' in ro


def test_the_people_item_is_highlighted_on_the_vcard_page(client):
    assert '<a href="/" aria-current="page">People</a>' in client.get("/vcard").text


def test_multi_export_of_two_checked_people(client, world):
    r = post(client, "/vcard", {"people": [world.ids["jan"], world.ids["els"]]})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/vcard")
    day = dt.date.today().strftime("%Y%m%d")
    assert f'filename="kenweave-export-{day}.vcf"' in r.headers["content-disposition"]
    cards = vcard.parse_bytes(r.content)
    assert [c.name for c in cards] == ["Jan Vos", "Els Vos"]


def test_multi_export_with_no_checked_row_shows_the_page_again(client):
    r = post(client, "/vcard", {})
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "No rows checked" in r.text
    # The form shows again, not an empty file.
    assert 'name="people"' in r.text


def test_multi_export_refuses_more_checked_rows_than_the_cap(client):
    # The page shows one page of rows, but a form can send more IDs than the cap.
    ids = [str(uuid.uuid4()) for _ in range(501)]
    r = post(client, "/vcard", {"people": ids})
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "Too many rows: 501, the limit is 500." in r.text


def test_multi_export_refuses_more_than_the_cap(client, pool, world):
    # A key that sees 501 people, in a label of its own. The other keys of the module
    # hold no such label, so they see none of these people.
    raw = "dev-bulk-" + uuid.uuid4().hex
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        label = conn.execute(
            "INSERT INTO entities (type, display_name) VALUES ('label', 'bulk-test') RETURNING id"
        ).fetchone()["id"]
        # The label needs an owner, as every label has: the key of migration 0032
        # holds the user of the key, and the key can use a private label only when
        # the user owns it (the guard on key_labels, migration 0032).
        conn.execute(
            "INSERT INTO label_access (label_id, kind, owner_id) VALUES (%s, 'private', %s)",
            (label, world.ids["user:owner"]),
        )
        make_key(
            conn,
            "bulk-test",
            world.ids["user:owner"],
            key_hash=hash_key(raw),
            fields=["relations", "gender"],
            labels=[label],
        )
        people = conn.execute(
            "INSERT INTO entities (type, display_name) SELECT 'person', 'Bulk Person ' || g::text"
            " FROM generate_series(1, 501) AS g RETURNING id"
        ).fetchall()
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
                [(r["id"], label) for r in people],
            )
        conn.commit()
    bulk = make_client(pool, raw)
    # The page says so next to the button.
    page = bulk.get("/vcard").text
    assert "Narrow the search or the label: 501 matches, the limit is 500." in page
    # The page has more than one page, so it says that the check boxes count per page.
    assert "The check boxes count for this page only." in page
    # The export refuses with the message. It never cuts the file.
    r = post(bulk, "/vcard", {"all": "1"})
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "Narrow the search or the label: 501 matches, the limit is 500" in r.text


def test_multi_export_skips_forgotten_and_invisible_people(client, pool, world):
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        assert scope is not None
        pid = service.create_person(conn, scope, name="Vergetten Meerperson")["person"]["id"]
        service.forget_person(conn, scope, pid, "Plaathouder")
        conn.commit()
    unknown = "00000000-0000-0000-0000-000000000000"
    r = post(client, "/vcard", {"people": [world.ids["jan"], pid, unknown]})
    assert r.status_code == 200
    cards = vcard.parse_bytes(r.content)
    # The file holds the visible person only. No sign of the forgotten person or the ID.
    assert [c.name for c in cards] == ["Jan Vos"]
    assert pid not in r.text and unknown not in r.text
    # A key that cannot see the person gets no file, the page shows again.
    leak = make_client(pool, DEV_KEYS["leak"])
    r = post(leak, "/vcard", {"people": [world.ids["jan"]]})
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "No people to export among the chosen rows." in r.text


def test_multi_export_holds_the_field_groups_of_the_key(client, pool, world):
    # The export is a read: the card holds only the field groups of the key.
    ro = make_client(pool, DEV_KEYS["cos-bot"])
    r = post(ro, "/vcard", {"people": [world.ids["jan"]]})
    assert r.status_code == 200
    card = vcard.parse_bytes(r.content)[0]
    assert card.name == "Jan Vos" and card.uid == world.ids["jan"]
    assert card.birthday is None and card.channels == [] and card.address is None


def test_bad_csrf_token_on_the_vcard_export(client):
    r = client.post("/vcard", data={"csrf_token": "0" * 64}, headers={"Origin": ORIGIN})
    assert r.status_code == 403


# --- the login ----------------------------------------------------------------------------


def test_no_session_goes_to_the_login_page(pool, world):
    # Step 2, Q4: the help page of the old web app key is gone. A request
    # without an open session goes to /login with a 303, with the path of the
    # request in `next` (the build of 2026-12-16), so the login goes back to
    # the page. The app has no key header any more, so a key value of the old
    # days changes nothing.
    anonymous = make_client(pool, None)
    r = anonymous.get("/")
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/"
    r = anonymous.get("/people/new")
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/people/new"


def test_a_disabled_user_loses_the_session_at_the_next_request(pool, world):
    # Part 3: a disabled user loses each session at the next request.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        user_id = users.add_user(conn, login="lockme", full_name="Lock Me")
        conn.execute(
            "UPDATE users SET password_hash = %s WHERE id = %s",
            (login.hash_password(seed.DEV_PASSWORD), user_id),
        )
        conn.commit()
    client = TestClient(
        build_ui_app(pool, hosts=(HOST, "localhost:8090")),
        base_url=ORIGIN,
        follow_redirects=False,
    )
    login_as(client, "lockme", seed.DEV_PASSWORD, ORIGIN)
    assert client.get("/").status_code == 200
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        users.disable_user(conn, "lockme")
        conn.commit()
    r = client.get("/")
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/"


# --- browser safety ----------------------------------------------------------------------


def test_host_header_check(client):
    for host in ("evil.example", "127.0.0.1:9999", "127.0.0.1", "localhost:8090.evil.example", ""):
        assert client.get("/", headers={"Host": host}).status_code == 400, host
        # A POST with a bad Host is refused before any other check.
        assert client.post("/people/new", headers={"Host": host}).status_code == 400, host
    assert client.get("/", headers={"Host": "localhost:8090"}).status_code == 200
    assert client.get("/", headers={"Host": "LOCALHOST:8090"}).status_code == 200


def test_allowed_hosts_an_empty_setting_gives_the_default_hosts(monkeypatch):
    # The Compose file of the install passes the setting to the ui service with
    # an empty default (${KENWEAVE_UI_ALLOWED_HOSTS:-}). An empty value must fall
    # back to the default hosts, so the web app of a new install accepts
    # 127.0.0.1:8090 and localhost:8090.
    monkeypatch.setenv("KENWEAVE_UI_ALLOWED_HOSTS", "")
    monkeypatch.delenv("PEOPLE_UI_ALLOWED_HOSTS", raising=False)
    assert security.allowed_hosts() == security.DEFAULT_HOSTS
    monkeypatch.setenv("KENWEAVE_UI_ALLOWED_HOSTS", "127.0.0.1:18090,127.0.0.1:8090,localhost:8090")
    assert security.allowed_hosts() == ("127.0.0.1:18090", "127.0.0.1:8090", "localhost:8090")


def test_origin_check(client):
    t = token(client)
    data = {"csrf_token": t, "name": "Via Evil", "labels": ""}
    for headers in (
        {},
        {"Origin": "http://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://127.0.0.1:8090.evil.example"},
        {"Origin": "https://127.0.0.1:8090"},
    ):
        assert client.post("/people/new", data=data, headers=headers).status_code == 403, headers
    ok = client.post("/people/new", data=data, headers={"Origin": ORIGIN})
    assert ok.status_code == 303
    cross = client.post(
        "/people/new", data=data, headers={"Origin": ORIGIN, "Sec-Fetch-Site": "cross-site"}
    )
    assert cross.status_code == 403


def test_csrf_token_check(pool, client):
    good = token(client)
    headers = {"Origin": ORIGIN}
    body = {"name": "Via Csrf", "labels": ""}
    assert client.post("/people/new", data=body, headers=headers).status_code == 403
    assert (
        client.post(
            "/people/new", data={**body, "csrf_token": "x" * 64}, headers=headers
        ).status_code
        == 403
    )
    assert (
        client.post("/people/new", data={**body, "csrf_token": ""}, headers=headers).status_code
        == 403
    )
    # A token that another process made does not work here.
    other = make_client(pool, secret=b"0" * 32)
    foreign = token(other)
    assert (
        client.post(
            "/people/new", data={**body, "csrf_token": foreign}, headers=headers
        ).status_code
        == 403
    )
    # A good token without the cookie does not work.
    fresh = make_client(pool)
    assert (
        fresh.post("/people/new", data={**body, "csrf_token": good}, headers=headers).status_code
        == 403
    )
    assert (
        client.post("/people/new", data={**body, "csrf_token": good}, headers=headers).status_code
        == 303
    )


def test_every_post_route_checks_origin_and_token(client):
    posts = [
        r
        for r in client.app.routes
        if "POST" in (getattr(r, "methods", None) or ())  # type: ignore[attr-defined]
    ]
    assert len(posts) >= 9
    t = token(client)
    for route in posts:
        assert getattr(route.endpoint, "requires_csrf", False), route.path
        path = re.sub(r"\{[a-z]+\}", "x", route.path)
        assert client.post(path, data={"csrf_token": t}).status_code == 403, path  # no Origin
        r = client.post(path, data={}, headers={"Origin": ORIGIN})
        assert r.status_code == 403, path  # no token


def test_the_audience_of_the_code_note_is_set_in_the_web_app(client, world):
    # A key made after the migration. It holds the daycare label only, so it sees the
    # kindergarten but not the entry code (docs/plans/done/note-audiences-plan.md).
    import uuid

    from kenweave.scope import hash_key

    key = f"k-{uuid.uuid4()}"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        make_key(
            conn,
            key,
            world.ids["user:owner"],
            key_hash=hash_key(key),
            fields=["relations", "notes"],
            labels=[world.ids["label:daycare"]],
        )
        conn.commit()
        scope = authenticate(conn, key)
        assert scope is not None
        assert service.search_notes(conn, scope, about_id=world.ids["kindergarten"]) == []
    # The web app sets the audience to the label the key holds.
    r = post(
        client,
        f"/notes/{world.ids['note_code']}/audience",
        data={"label_id": world.ids["label:daycare"]},
    )
    assert r.status_code == 303, r.text
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, key)
        assert scope is not None
        notes = service.search_notes(conn, scope, about_id=world.ids["kindergarten"])
    assert len(notes) == 1
    assert "4417" in notes[0]["text"]


def _selected_audience(html: str, note_id: str) -> list[str]:
    """The selected options of the audience select of one note."""
    form = re.search(rf'action="/notes/{note_id}/audience".*?</select>', html, re.S)
    assert form, note_id
    return re.findall(r'<option value="([^"]+)" selected>', form.group(0))


def test_the_audience_select_starts_at_the_audience_of_the_note(client, world):
    # The select once started at the first label of the list. A click on "Set the audience"
    # without a choice then changed the audience, and the page hid the real one.
    ids = world.ids
    nid, place = ids["note_code"], ids["kindergarten"]
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        before = [
            str(r["label_id"])
            for r in conn.execute("SELECT label_id FROM entity_labels WHERE entity_id = %s", (nid,))
        ]
    assert len(before) == 1
    other = ids["label:daycare"] if before[0] != ids["label:daycare"] else ids["label:family"]
    try:
        html = client.get(f"/households/{place}").text
        assert _selected_audience(html, nid) == before
        r = post(
            client,
            f"/notes/{nid}/audience",
            data={"label_id": other, "next": f"/households/{place}"},
        )
        assert r.status_code == 303, r.text
        page = client.get(r.headers["location"]).text
        assert "The audience of the note is saved." in page
        assert _selected_audience(page, nid) == [other]
        # The person page shows the same audience for a note about the person.
        with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
            about = conn.execute(
                "SELECT nl.entity_id FROM note_links nl JOIN entities e ON e.id = nl.entity_id"
                " WHERE nl.note_id = %s AND e.type = 'person' LIMIT 1",
                (nid,),
            ).fetchone()
        if about:
            person_page = client.get(f"/people/{about['entity_id']}").text
            assert _selected_audience(person_page, nid) == [other]
    finally:
        # The module shares one database, so put the audience back for the other tests.
        assert (
            post(client, f"/notes/{nid}/audience", data={"label_id": before[0]}).status_code == 303
        )


def test_a_note_from_the_person_page_shows_the_message(client, world):
    r = post(
        client, f"/people/{world.ids['jan']}/notes", data={"text": "Likes tea.", "audience": ""}
    )
    assert r.status_code == 303, r.text
    assert "The note is added." in client.get(r.headers["location"]).text


def test_get_routes_never_write(client, world):
    ids = world.ids
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rid = conn.execute(
            "SELECT id FROM relations WHERE predicate = 'parent'"
            " AND subject_id = %s AND object_id = %s",
            (ids["jan"], ids["noa"]),
        ).fetchone()["id"]
    paths = [
        "/", "/?q=Vos", "/people/new", f"/people/{ids['jan']}", f"/people/{ids['jan']}/edit",
        f"/people/{ids['jan']}/vcard", "/vcard",
        "/households", "/households/new", f"/households/{ids['h_linden']}",
        f"/households/{ids['h_linden']}/edit", "/import",
        "/merge", f"/merge?keep={ids['jan']}&merge={ids['els']}",
        "/places/new", f"/events/{ids['party']}", f"/relations/{rid}/edit",
        # A GET that tries to act as a POST.
        "/members?place_id=x", "/relations", "/relations/x/end?end_date=2026-01-01",
    ]  # fmt: skip
    before = {
        t: count(world, t) for t in ("entities", "relations", "audit_log", "channels", "names")
    }
    for path in paths:
        client.get(path)
    assert {t: count(world, t) for t in before} == before
    assert client.get("/relations").status_code == 405


def test_response_headers(client, pool):
    r = client.get("/")
    csp = r.headers["content-security-policy"]
    assert "default-src 'none'" in csp
    assert "form-action 'self'" in csp
    # Only scripts, styles, fonts and images of the app itself. No inline script or style.
    for directive in ("style-src 'self'", "script-src 'self'", "font-src 'self'", "img-src 'self'"):
        assert directive in csp
    assert "unsafe-inline" not in csp
    assert r.headers["x-frame-options"] == "DENY"
    # "no-referrer" makes browsers send "Origin: null" on a form POST (Fetch standard),
    # and then the Origin check refuses every form (found on a Linux server on 2026-11-17).
    assert r.headers["referrer-policy"] == "same-origin"
    assert r.headers["cache-control"] == "no-store"
    # An anonymous client gets the bootstrap cookie on the login page (step 2).
    anon = make_client(pool, None).get("/login")
    assert "httponly" in anon.headers["set-cookie"].lower()
    assert "samesite=strict" in anon.headers["set-cookie"].lower()
    # The login response sets the session cookie (step 2): HttpOnly, SameSite=Strict.
    login_name, password = web_user(pool, DEV_KEYS["ui"], _webtest_cache(pool))
    form = make_client(pool, None)
    tok = re.search(r'name="csrf_token" value="([0-9a-f]+)"', form.get("/login").text).group(1)
    logged_in = form.post(
        "/login",
        data={"csrf_token": tok, "login_name": login_name, "password": password},
        headers={"Origin": ORIGIN},
    )
    assert logged_in.status_code == 303
    assert "httponly" in logged_in.headers["set-cookie"].lower()
    assert "samesite=strict" in logged_in.headers["set-cookie"].lower()
    # The refusals have the headers too.
    bad = TestClient(client.app, base_url="http://evil.example").get("/")
    assert bad.status_code == 400 and "x-frame-options" in bad.headers


def test_static_files_and_no_inline_script_or_style_in_pages(client):
    for name in ("web.css", "design/tokens.css", "design/components.css"):
        assert "text/css" in client.get(f"/static/{name}").headers["content-type"]
    assert client.get("/static/design/theme.js").status_code == 200
    assert client.get("/static/design/fonts/Inter-latin.woff2").status_code == 200
    for path in (
        "/",
        "/people/new",
        "/import",
        "/households",
        "/help",
        "/help/get-started",
        "/keys",
        "/vcard",
    ):
        html = client.get(path).text
        # The CSP blocks inline script and inline style. A page has only <script src=...>.
        assert "<script>" not in html
        assert 'style="' not in html
        assert 'onclick="' not in html
        assert re.search(r'<script src="/static/design/theme\.js\?v=[0-9a-f]{12}">', html)


def test_each_static_link_carries_the_mark_of_its_content(client):
    # A proxy can cache the static files for hours (Nginx Proxy Manager with "Cache
    # Assets" on, 2026-12-17). The mark follows the content of the file, so a deploy
    # that changes a file changes its address, and no cache gives the old copy.
    html = client.get("/").text
    links = re.findall(r'(?:href|src)="(/static/[^"?]+)\?v=([0-9a-f]+)"', html)
    assert {path for path, _ in links} == {
        "/static/design/theme.js",
        "/static/design/tokens.css",
        "/static/design/components.css",
        "/static/web.css",
        "/static/design/horizontal-logo-light.webp",
        "/static/design/horizontal-logo-dark.webp",
    }
    # No static link of the page goes out without a mark.
    assert not re.search(r'(?:href|src)="/static/[^"?]+"', html)
    for path, mark in links:
        file = STATIC / path.removeprefix("/static/")
        assert mark == hashlib.sha256(file.read_bytes()).hexdigest()[:12]
        # The address with the mark serves the file.
        answer = client.get(f"{path}?v={mark}")
        assert answer.status_code == 200 and answer.content == file.read_bytes()


def test_static_url_refuses_a_path_outside_the_static_folder():
    with pytest.raises(ValueError):
        static_url("../app.py")


def test_household_country_list_code_and_error(client, world):
    form = client.get("/households/new").text
    assert (
        '<datalist id="country-list">' in form and '<option value="Netherlands">NL</option>' in form
    )
    r = post(
        client, "/households/new", {"street": "Grensweg 3", "city": "Aken", "country": "Duitsland"}
    )
    assert r.status_code == 303, r.text
    hid = r.headers["location"].split("/")[2].split("?")[0]
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        props = conn.execute("SELECT properties FROM entities WHERE id = %s", (hid,)).fetchone()
    assert props["properties"]["address"]["country"] == "DE"
    assert "Germany" in client.get(f"/households/{hid}").text
    # The edit form shows the name, not the code.
    assert 'name="country" value="Germany"' in client.get(f"/households/{hid}/edit").text
    bad = post(client, "/households/new", {"street": "Nergens 1", "country": "Atlantis"})
    assert bad.status_code == 400 and "Unknown country" in bad.text and "country-list" in bad.text


def test_each_derived_relation_has_a_title():
    # v0.5.0 added two derived relations without a title, so a person page with an in-law
    # failed with a KeyError.
    from kenweave.derived import DERIVED_RELATIONS
    from kenweave.web.app import DERIVED_TITLES

    assert set(DERIVED_TITLES) == set(DERIVED_RELATIONS)


def test_a_person_page_with_an_in_law_opens(client, world):
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        a = service.create_person(conn, scope, name="Inlaw Anna")["person"]["id"]
        b = service.create_person(conn, scope, name="Inlaw Bram")["person"]["id"]
        c = service.create_person(conn, scope, name="Inlaw Cas")["person"]["id"]
        service.add_relation(conn, scope, a, "sibling", b)
        service.add_relation(conn, scope, b, "spouse", c)
        conn.commit()
    r = client.get(f"/people/{a}")
    assert r.status_code == 200 and "Siblings-in-law" in r.text and "Inlaw Cas" in r.text


def _names_of_the_page_row(html: str, title: str) -> list[str]:
    """The names in the `title` row of the "Derived relations" of the person page."""
    match = re.search(rf"<dt>{title}</dt>\s*<dd>(.*?)</dd>", html, re.S)
    assert match, title
    return re.findall(r"<a[^>]*>([^<]+)</a>", match.group(1))


def test_the_person_page_shows_the_children_in_birth_order(client, world):
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        parent = service.create_person(
            conn, scope, name="Birthorder Pim", gender="male", birthday=dt.date(1980, 1, 1)
        )["person"]["id"]
        youngest = service.create_person(
            conn, scope, name="Birthorder Wim", gender="male", birthday=dt.date(2010, 1, 1)
        )["person"]["id"]
        oldest = service.create_person(
            conn, scope, name="Birthorder Annemiek", gender="female", birthday=dt.date(2000, 1, 1)
        )["person"]["id"]
        # The youngest is added first, so the order cannot be the creation order.
        service.add_relation(conn, scope, parent, "parent", youngest)
        service.add_relation(conn, scope, parent, "parent", oldest)
        conn.commit()
    html = client.get(f"/people/{parent}").text
    # The children sit in the "Relations" table, as "parent of" rows, in birth order.
    section = html[html.find("<h2>Relations</h2>") : html.find("<h2>Add a relation</h2>")]
    names = re.findall(r'<td dir="auto"><a href="/people/[0-9a-f-]+">([^<]+)</a>', section)
    assert names == ["Birthorder Annemiek", "Birthorder Wim"]


def test_the_person_page_shows_the_grandin_law_rows(client, world):
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        pim = service.create_person(
            conn, scope, name="Grandin Pim", gender="male", birthday=dt.date(1960, 1, 1)
        )["person"]["id"]
        lot = service.create_person(
            conn, scope, name="Grandin Lot", gender="female", birthday=dt.date(1990, 1, 1)
        )["person"]["id"]
        fien = service.create_person(
            conn, scope, name="Grandin Fien", gender="female", birthday=dt.date(2018, 1, 1)
        )["person"]["id"]
        bram = service.create_person(
            conn, scope, name="Grandin Bram", gender="male", birthday=dt.date(1991, 1, 1)
        )["person"]["id"]
        service.add_relation(conn, scope, pim, "parent", lot)
        service.add_relation(conn, scope, lot, "parent", fien)
        service.add_relation(conn, scope, fien, "spouse", bram)
        conn.commit()
    # Pim sees the spouse of his grandchild; Bram sees the grandparent of his spouse.
    pim_page = client.get(f"/people/{pim}").text
    assert _names_of_the_page_row(pim_page, "Grandchildren-in-law") == ["Grandin Bram"]
    bram_page = client.get(f"/people/{bram}").text
    assert _names_of_the_page_row(bram_page, "Grandparents-in-law") == ["Grandin Pim"]


# --- the phase 1 data: notes, places, merge, events, relation edit ------------------------


def test_person_page_shows_notes_and_the_leak_rule(client, pool, world):
    ids = world.ids
    html = client.get(f"/people/{ids['jan']}").text
    assert "Jan prefers a call after 18:00." in html
    assert "Jan met Dana at the summer party." in html  # the ui key sees Dana too
    # the cos bot sees only the family. The note that also links Dana is hidden.
    cos_bot = make_client(pool, DEV_KEYS["cos-bot"])
    ahtml = cos_bot.get(f"/people/{ids['jan']}").text
    assert "Jan prefers a call after 18:00." in ahtml
    assert "Jan met Dana at the summer party." not in ahtml


# --- the kind of each relation on the person page (the word and the pill) --------------------


def test_the_relation_word_on_the_person_page(client, world):
    ids = world.ids
    # Yara is a member of the daycare. The word is "member of", never "member of of".
    yara = client.get(f"/people/{ids['yara']}").text
    assert "member of" in yara and "member of of" not in yara
    # Jan is a parent and a child.
    jan = client.get(f"/people/{ids['jan']}").text
    assert "parent of" in jan and "child of" in jan


def test_the_pill_shows_the_kind_of_the_other_end(client, pool, world):
    ids = world.ids
    # A place shows its category. A person gets no pill.
    yara = client.get(f"/people/{ids['yara']}").text
    assert '<span class="pill">daycare</span>' in yara  # member of the daycare
    assert yara.count('<span class="pill">') == 1
    jan = client.get(f"/people/{ids['jan']}").text
    assert 'class="pill"' not in jan  # all the other ends are people
    # A project shows "project". The ui key sees no project, so network_bot shows it.
    network_bot = make_client(pool, DEV_KEYS["network-bot"])
    qjan = network_bot.get(f"/people/{ids['jan']}").text
    assert '<span class="pill">project</span>' in qjan
    # An event shows "event".
    dana = client.get(f"/people/{ids['dana']}").text
    assert '<span class="pill">gym</span>' in dana  # member of the gym
    assert '<span class="pill">event</span>' in dana  # met at the party
    assert dana.count('<span class="pill">') == 2


def test_a_hidden_place_on_the_person_page_has_no_name_and_no_pill(client, pool, world):
    ids = world.ids
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        network_bot_scope = authenticate(conn, DEV_KEYS["network-bot"])
        assert network_bot_scope is not None
        place = service.set_place(conn, network_bot_scope, name="Secret Lab")["place"]["id"]
        service.add_relation(conn, network_bot_scope, ids["jan"], "member_of", place, role="member")
        conn.commit()
    # The ui key sees Jan but not the place: no name and no pill.
    jan = client.get(f"/people/{ids['jan']}").text
    assert "Secret Lab" not in jan and 'class="pill"' not in jan
    # the network bot sees the place, but it has no category, so its row has no pill either.
    network_bot = make_client(pool, DEV_KEYS["network-bot"])
    qjan = network_bot.get(f"/people/{ids['jan']}").text
    assert "Secret Lab" in qjan
    assert qjan.count('<span class="pill">') == 1  # the project only


def test_note_delete_redirects_and_writes_the_full_copy_to_the_audit(client, world):
    ids = world.ids
    r = post(client, f"/notes/{ids['note_jan']}/delete", {"next": f"/people/{ids['jan']}"})
    assert r.headers["location"] == f"/people/{ids['jan']}?done=deleted"
    assert "Jan prefers a call after 18:00." not in client.get(f"/people/{ids['jan']}").text
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT old_values FROM audit_log WHERE tool = 'delete_note' AND target_type = 'entity'"
            " AND target_id = %s",
            (ids["note_jan"],),
        ).fetchone()
    assert row["old_values"]["text"] == "Jan prefers a call after 18:00."


def test_note_delete_hidden_and_unknown_look_the_same(client, pool, world):
    ids = world.ids
    # A write key that sees the family, not Dana. For it the note is hidden.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        k = keys.add_key(
            conn,
            "note-del",
            "write",
            ["family"],
            ["notes", "relations"],
            "family",
            user_id=world.ids["user:owner"],
        )
        conn.commit()
    writer = make_client(pool, k)
    hidden = post(writer, f"/notes/{ids['note_both']}/delete", {"next": "/"})
    unknown = post(writer, "/notes/00000000-0000-0000-0000-000000000000/delete", {"next": "/"})
    message = '<p class="alert alert-error">No entity with this ID is visible to this key.</p>'
    assert hidden.status_code == unknown.status_code == 404
    assert message in hidden.text and message in unknown.text


def test_place_page_shows_the_notes_of_the_place(client, pool, world):
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        place = service.set_place(conn, scope, name="Note Gym", category="other")["place"]["id"]
        dana = world.ids["dana"]
        service.add_note(conn, scope, "The gym opens at 07:00.", linked_ids=[place])
        service.add_note(conn, scope, "Dana trains here.", linked_ids=[place, dana])
        conn.commit()
    html = client.get(f"/households/{place}").text
    assert "The gym opens at 07:00." in html and "Dana trains here." in html
    assert f'name="next" value="/households/{place}"' in html
    # A key that cannot see Dana does not see the note that links her (the note rule).
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        k = keys.add_key(
            conn,
            "place-notes",
            "read",
            ["family"],
            ["notes", "relations"],
            "family",
            user_id=world.ids["user:owner"],
        )
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)"
            " ON CONFLICT DO NOTHING",
            (place, world.ids["label:family"]),
        )
        conn.commit()
    other = make_client(pool, k).get(f"/households/{place}").text
    assert "The gym opens at 07:00." in other and "Dana trains here." not in other


# --- the note form of a household or a place (v0.22.3) -----------------------------------


def test_a_note_with_an_audience_on_a_household(client, world):
    hid = world.ids["h_linden"]
    r = post(
        client,
        f"/households/{hid}/notes",
        {"text": "The gate code is 1234.", "audience": "daycare"},
    )
    assert r.status_code == 303, r.text
    assert r.headers["location"] == f"/households/{hid}?done=note_added"
    html = client.get(f"/households/{hid}").text
    assert "The gate code is 1234." in html
    assert "Audience: daycare" in html


def test_a_note_without_an_audience_gets_the_default_label(client, world):
    hid = world.ids["h_linden"]
    text = "The garage is on the right."
    r = post(client, f"/households/{hid}/notes", {"text": text})
    assert r.status_code == 303, r.text
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT n.entity_id FROM notes n"
            " JOIN note_links nl ON nl.note_id = n.entity_id"
            " WHERE nl.entity_id = %s AND n.text = %s",
            (hid, text),
        ).fetchone()
        labels = [
            r["display_name"]
            for r in conn.execute(
                "SELECT l.display_name FROM entity_labels el"
                " JOIN entities l ON l.id = el.label_id"
                " WHERE el.entity_id = %s AND l.type = 'label'",
                (row["entity_id"],),
            )
        ]
    assert labels == ["family"]  # the default label of the ui key


def test_a_note_with_an_audience_the_key_does_not_hold(client, world):
    hid = world.ids["h_linden"]
    before = count(world, "notes")
    r = post(client, f"/households/{hid}/notes", {"text": "No write.", "audience": "work"})
    assert r.status_code == 404, r.text
    assert "not a label of this key" in r.text
    assert count(world, "notes") == before


def test_a_read_only_key_gets_no_note_form_and_no_write(pool, world):
    hid = world.ids["h_linden"]
    cos_bot = make_client(pool, DEV_KEYS["cos-bot"])
    html = cos_bot.get(f"/households/{hid}").text
    assert "Notes" in html  # cos_bot holds the field group notes
    assert f'/households/{hid}/notes"' not in html  # no form to add a note
    r = post(cos_bot, f"/households/{hid}/notes", {"text": "No write."})
    assert r.status_code == 400 and "This key has read access only." in r.text


def test_place_note_add_hidden_and_unknown_look_the_same(pool, world):
    network_bot = make_client(pool, DEV_KEYS["network-bot"])
    hidden = post(network_bot, f"/households/{world.ids['h_linden']}/notes", {"text": "No write."})
    unknown = post(
        network_bot, "/households/00000000-0000-0000-0000-000000000000/notes", {"text": "No write."}
    )
    message = '<p class="alert alert-error">No entity with this ID is visible to this key.</p>'
    assert hidden.status_code == unknown.status_code == 404
    assert message in hidden.text and message in unknown.text


def test_a_household_note_writes_an_audit_row(client, world):
    hid = world.ids["h_linden"]
    text = "The audit check note."
    r = post(client, f"/households/{hid}/notes", {"text": text})
    assert r.status_code == 303, r.text
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT k.name FROM audit_log a JOIN keys k ON k.id = a.key_id"
            " WHERE a.tool = 'add_note' AND a.target_type = 'entity' AND a.target_id IN"
            " (SELECT n.entity_id FROM notes n"
            "  JOIN note_links nl ON nl.note_id = n.entity_id"
            "  WHERE nl.entity_id = %s AND n.text = %s)",
            (hid, text),
        ).fetchone()
    assert row is not None and row["name"] == "web"


def test_person_page_has_the_end_button_and_no_events(client, world):
    ids = world.ids
    html = client.get(f"/people/{ids['daan']}").text
    assert "End…" in html  # the open relations get a single End… button, not a date field
    assert "No events." in html


def test_event_page(client, pool, world):
    ids = world.ids
    html = client.get(f"/events/{ids['party']}").text
    assert "Daycare summer party 2026" in html and "2026-06-20" in html
    missing = client.get("/events/00000000-0000-0000-0000-000000000000")
    # The leak key sees no event, because the party is labeled daycare.
    leak = make_client(pool, DEV_KEYS["leak"]).get(f"/events/{ids['party']}")
    assert missing.status_code == leak.status_code == 404


def test_add_an_event_from_the_person_page(client, world):
    ids = world.ids
    r = post(
        client,
        "/events",
        {
            "name": "Verjaardag", "date": "2026-12-01", "place": ids["h_linden"],
            "people": [ids["jan"], ids["noa"]], "next": f"/people/{ids['jan']}",
        },
    )  # fmt: skip
    assert r.status_code == 303 and r.headers["location"] == f"/people/{ids['jan']}?done=created"
    html = client.get(f"/people/{ids['jan']}").text
    eid = re.search(r'href="/events/([0-9a-f-]+)">Verjaardag', html).group(1)
    epage = client.get(f"/events/{eid}").text
    assert "2026-12-01" in epage and "Noa Vos" in epage
    # The same name and date gives the same event, not a copy.
    before = count(world, "entities")
    r = post(client, "/events", {"name": "Verjaardag", "date": "2026-12-01", "next": "/"})
    assert r.status_code == 303 and count(world, "entities") == before
    # An empty name is refused.
    assert post(client, "/events", {"name": "", "next": "/"}).status_code == 400


def test_place_new(client, world):
    assert "/places/new" in client.get("/households").text
    # The form has a category select, and the list of words.
    form = client.get("/places/new").text
    assert 'name="category"' in form and "kindergarten" in form
    assert '<option value="household">' not in form  # a household is made in the household form
    # A place with an address.
    r = post(
        client,
        "/places/new",
        {
            "category": "school",
            "name": "De School",
            "street": "School Street 1",
            "city": "Utrecht",
            "country": "Netherlands",
        },
    )
    assert r.status_code == 303
    html = client.get(r.headers["location"]).text
    assert "De School" in html and "School Street 1" in html and "Utrecht" in html
    # A place without an address.
    r = post(client, "/places/new", {"category": "sports_club", "name": "Swim Club"})
    assert r.status_code == 303
    assert "sports_club" in client.get(r.headers["location"]).text
    # A household is a category of the place (v0.21.0, B1), so the form accepts it.
    r = post(client, "/places/new", {"category": "household", "name": "The Unit"})
    assert r.status_code == 303
    assert "The Unit" in client.get(r.headers["location"]).text
    # An unknown word is refused with the list of words. The template escapes the
    # apostrophes, so the check uses a part without them.
    r = post(client, "/places/new", {"category": "zoo", "name": "Nope"})
    assert r.status_code == 400 and "is not in the list" in r.text
    # A place without a name and an address is refused.
    assert post(client, "/places/new", {"name": ""}).status_code == 400
    # A country name becomes the code, as in the household form.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT properties FROM entities WHERE type = 'place' AND display_name = 'De School'"
        ).fetchone()
    assert row["properties"]["address"]["country"] == "NL"


def test_place_edit_and_member_with_role(client, world):
    ids = world.ids
    # The edit page of a place has a category select and address fields.
    form = client.get(f"/households/{ids['gym']}/edit").text
    assert 'value="Fit Gym"' in form and 'name="category"' in form and 'value="gym"' in form
    # The form always sends the labels. The gym keeps its label (daycare).
    r = post(
        client,
        f"/households/{ids['gym']}/edit",
        {"name": "The Gym", "labels": ids["label:daycare"]},
    )
    assert r.status_code == 303
    html = client.get(r.headers["location"]).text
    assert "The Gym" in html and "member of" in html  # Dana, trainer
    # A new member with a role.
    pid = person_id_from(post(client, "/people/new", {"name": "Clublid", "labels": ""}))
    r = post(
        client,
        "/members",
        {"place_id": ids["gym"], "person_id": pid, "predicate": "member_of",
         "role": "swimmer", "next": f"/households/{ids['gym']}"},
    )  # fmt: skip
    assert r.headers["location"] == f"/households/{ids['gym']}?done=added"
    assert "swimmer" in client.get(f"/households/{ids['gym']}").text
    # A role on a lives_at link is refused.
    hid = person_id_from(post(client, "/households/new", {"street": "Kerkweg 2", "city": "Zeist"}))
    r = post(client, "/members", {"place_id": hid, "person_id": pid, "role": "bewoner"})
    assert r.status_code == 400 and "member_of" in r.text


# --- projects ----------------------------------------------------------------------------


def network_bot_client(pool) -> TestClient:
    return make_client(pool, key=DEV_KEYS["network-bot"])


def test_the_menu_names_the_projects(client):
    assert 'href="/projects"' in client.get("/").text
    assert ">Projects<" in client.get("/").text


def test_the_projects_list_shows_the_seeded_project(pool, world):
    q = network_bot_client(pool)
    html = q.get("/projects").text
    assert "Harbor Bridge" in html
    assert f"/projects/{world.ids['project_harbor']}" in html
    assert "active" in html
    # The network_bot key holds the label work. It sees the project, and it sees jan,
    # who has the label work. Dana and Sophie do not have the label, so they
    # are absent from the list, and the count is one.
    assert "1 member" in html
    assert "Dana" not in html
    # A key that does not hold the label work sees no project. The page shows
    # the empty state of the write access (step 2 of the help plan).
    ui_html = make_client(pool).get("/projects").text
    assert "Harbor Bridge" not in ui_html
    assert "Add a project to link the people who work on it." in ui_html


def test_project_new_form_and_create(pool, world):
    q = network_bot_client(pool)
    form = q.get("/projects/new").text
    assert 'name="name"' in form and 'name="description"' in form
    assert 'name="status"' in form and 'value="active"' in form
    # The links rows are present, and the form is without JavaScript.
    assert 'name="link_site_0"' in form and 'name="link_url_0"' in form
    assert "<script>" not in form  # the only script is theme.js, with src
    r = post(
        q,
        "/projects/new",
        {
            "name": "Lighthouse Plan",
            "description": "A plan for the lighthouse.",
            "status": "active",
            "link_site_0": "website",
            "link_url_0": "https://lighthouse.example.org",
        },
    )
    assert r.status_code == 303
    pid = person_id_from(r)
    html = q.get(f"/projects/{pid}").text
    assert "Lighthouse Plan" in html
    assert "A plan for the lighthouse." in html
    assert "lighthouse.example.org" in html
    # A repeated name is refused, and the form keeps the input.
    r = post(q, "/projects/new", {"name": "Lighthouse Plan"})
    assert r.status_code == 400 and "Lighthouse Plan" in r.text
    # A name is needed.
    assert post(q, "/projects/new", {"name": ""}).status_code == 400
    # The new project is visible in the list now.
    assert "Lighthouse Plan" in q.get("/projects").text


def test_project_page_shows_the_members(pool, world):
    q = network_bot_client(pool)
    pid = world.ids["project_harbor"]
    html = q.get(f"/projects/{pid}").text
    assert "Harbor Bridge" in html
    assert "A planning tool for the harbor club" in html
    assert "harbor-bridge.example.org" in html
    # Jan is a member with the role founder. Dana and Sophie are hidden from
    # the network_bot key, because they do not have the label work.
    assert "Jan Vos" in html and "founder" in html
    assert "Dana Haddad" not in html
    assert "Sophie Peters" not in html
    # The add-member form posts to the existing /members route with the
    # predicate member_of as a hidden field.
    assert 'name="predicate" value="member_of"' in html
    assert f'name="place_id" value="{pid}"' in html
    assert 'action="/members"' in html


def test_project_edit_form_and_save(pool, world):
    q = network_bot_client(pool)
    pid = world.ids["project_harbor"]
    form = q.get(f"/projects/{pid}/edit").text
    assert 'value="Harbor Bridge"' in form
    assert ">A planning tool for the harbor club</textarea>" in form
    # The form always sends the labels. The project keeps its label (work).
    r = post(
        q,
        f"/projects/{pid}/edit",
        {
            "name": "Harbor Bridge Two",
            "description": "A new goal.",
            "status": "paused",
            "labels": world.ids["label:work"],
        },
    )
    assert r.status_code == 303
    html = q.get(f"/projects/{pid}").text
    assert "Harbor Bridge Two" in html
    assert "A new goal." in html
    assert "paused" in html
    # An empty description clears it.
    r = post(
        q,
        f"/projects/{pid}/edit",
        {"name": "Harbor Bridge Two", "description": "", "status": "ended",
         "labels": world.ids["label:work"]},
    )  # fmt: skip
    assert r.status_code == 303
    html = q.get(f"/projects/{pid}").text
    assert "A new goal." not in html
    assert "ended" in html


def test_the_person_page_links_the_project_to_the_project_page(pool, world):
    q = network_bot_client(pool)
    # Jan has the label work, so the network_bot key sees him, and it sees the
    # project. The member_of link to the project points to /projects/{pid}.
    html = q.get(f"/people/{world.ids['jan']}").text
    assert f"/projects/{world.ids['project_harbor']}" in html
    assert "Harbor Bridge" in html
    # The ui key sees Jan but not the project, so the link is absent.
    ui_html = make_client(pool).get(f"/people/{world.ids['jan']}").text
    assert f"/projects/{world.ids['project_harbor']}" not in ui_html


def test_the_hidden_project_page_is_a_404(pool, world):
    # The ui key does not hold the label work, so the project page gives
    # not_found, the same as an unknown ID.
    ui = make_client(pool)
    assert ui.get(f"/projects/{world.ids['project_harbor']}").status_code == 404
    unknown = "00000000-0000-0000-0000-000000000000"
    assert ui.get(f"/projects/{unknown}").status_code == 404


def test_the_categories_page_lists_the_words_and_adds_one(client, world):
    assert "/vocabulary" in client.get("/households").text
    html = client.get("/vocabulary/place_category").text
    for word in ("daycare", "kindergarten", "hospital", "dentist", "university", "workplace"):
        assert f"<code>{word}</code>" in html
    r = post(client, "/categories", {"category": "archery_club"})
    assert r.status_code == 303 and r.headers["location"] == "/vocabulary/place_category?done=saved"
    assert "<code>archery_club</code>" in client.get("/vocabulary/place_category").text
    # The new word is a choice in the place form now.
    assert 'value="archery_club"' in client.get("/places/new").text
    # The new word gets an audit row.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT target_type, target_id, new_values FROM audit_log WHERE tool = 'add_category'"
        ).fetchone()
        term = conn.execute(
            "SELECT t.id FROM vocabulary_terms t JOIN vocabulary_schemes s"
            " ON s.id = t.scheme_id AND s.code = 'place_category' WHERE t.code = 'archery_club'"
        ).fetchone()
    assert (
        row["target_type"] == "vocab_term"
        and row["target_id"] == term["id"]
        and row["new_values"] == {"code": "archery_club"}
    )


def test_the_categories_page_refuses_a_bad_word_and_keeps_the_input(client):
    r = post(client, "/categories", {"category": "archery club"})
    assert r.status_code == 400
    assert 'value="archery club"' in r.text  # the input stays in the form
    assert "A category is a word in lower case" in r.text
    r = post(client, "/categories", {"category": "gym"})  # the word is in the list
    assert r.status_code == 400 and "is in the list" in r.text


def test_relation_edit_page_and_save(client, world):
    ids = world.ids
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rid = conn.execute(
            "SELECT id FROM relations WHERE predicate = 'parent'"
            " AND subject_id = %s AND object_id = %s",
            (ids["jan"], ids["noa"]),
        ).fetchone()["id"]
    form = client.get(f"/relations/{rid}/edit?next=/people/{ids['jan']}").text
    assert "biological" in form and 'value="2012' not in form  # the relation has no start date
    r = post(
        client,
        f"/relations/{rid}/edit",
        {"start_date": "2012-01-01", "end_date": "", "qualifier": "step",
         "next": f"/people/{ids['jan']}"},
    )  # fmt: skip
    assert r.headers["location"] == f"/people/{ids['jan']}?done=saved"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rel = conn.execute("SELECT * FROM relations WHERE id = %s", (rid,)).fetchone()
        audit = conn.execute(
            "SELECT old_values, new_values FROM audit_log"
            " WHERE tool = 'update_relation' AND target_id = %s ORDER BY id DESC",
            (rid,),
        ).fetchone()
    assert rel["start_date"].isoformat() == "2012-01-01" and rel["qualifier"] == "step"
    assert audit["old_values"] == {"start_date": None, "qualifier": "biological"}
    assert audit["new_values"] == {"start_date": "2012-01-01", "qualifier": "step"}
    # The edit page of the gym link shows the role, and the date clears again.
    post(client, f"/relations/{rid}/edit", {"start_date": "", "qualifier": "", "next": "/"})
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rel = conn.execute("SELECT * FROM relations WHERE id = %s", (rid,)).fetchone()
    assert rel["start_date"] is None and rel["qualifier"] is None
    # An empty end date clears the end date of the ended Els-Tim relation.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        ended = conn.execute(
            "SELECT id FROM relations WHERE predicate = 'spouse' AND end_date IS NOT NULL LIMIT 1"
        ).fetchone()["id"]
    post(client, f"/relations/{ended}/edit", {"start_date": "2010-04-24", "end_date": ""})
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rel = conn.execute("SELECT * FROM relations WHERE id = %s", (ended,)).fetchone()
    assert rel["end_date"] is None


def test_relation_edit_leak_rules(client, pool, world):
    ids = world.ids
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rid = conn.execute(
            "SELECT id FROM relations WHERE predicate = 'parent'"
            " AND subject_id = %s AND object_id = %s",
            (ids["jan"], ids["noa"]),
        ).fetchone()["id"]
    unknown = "00000000-0000-0000-0000-000000000000"
    # The leak key does not see Jan. The relation looks unknown, as the unknown ID.
    leak = make_client(pool, DEV_KEYS["leak"])
    hidden = leak.get(f"/relations/{rid}/edit")
    missing = leak.get(f"/relations/{unknown}/edit")
    message = '<p class="alert alert-error">No entity with this ID is visible to this key.</p>'
    assert hidden.status_code == missing.status_code == 404
    assert message in hidden.text and message in missing.text
    # A read-only key can open the page but not save.
    cos_bot = make_client(pool, DEV_KEYS["cos-bot"])
    assert cos_bot.get(f"/relations/{rid}/edit").status_code == 200
    r = post(cos_bot, f"/relations/{rid}/edit", {"start_date": "2012-01-01", "next": "/"})
    assert r.status_code == 400 and "read access only" in r.text


def test_merge_preview_and_merge(client, world):
    a = person_id_from(
        post(
            client,
            "/people/new",
            {"name": "Dubbel Person", "gender": "male", "birthday": "1970-01-01", "labels": ""},
        )
    )
    b = person_id_from(
        post(
            client,
            "/people/new",
            {"name": "Dubbel Persoon", "gender": "female", "birthday": "1971-01-01", "labels": ""},
        )
    )
    page = client.get(f"/merge?keep={a}&merge={b}").text
    for field in ("name", "gender", "birthday"):
        assert f"resolve_{field}" in page
    # Without a choice for each field, the page shows the error and keeps the choices.
    r = post(client, "/merge", {"keep_id": a, "merge_id": b})
    assert r.status_code == 400 and "Choose a value" in r.text
    # The same two IDs give a message, not a merge.
    r = post(client, "/merge", {"keep_id": a, "merge_id": a})
    assert r.status_code == 400
    r = post(
        client,
        "/merge",
        {"keep_id": a, "merge_id": b, "resolve_name": "keep", "resolve_gender": "merge",
         "resolve_birthday": "keep"},
    )  # fmt: skip
    assert r.status_code == 303 and r.headers["location"] == f"/people/{a}?done=merged"
    html = client.get(f"/people/{a}").text
    assert "Dubbel Persoon" in html  # the name that loses becomes a nickname
    assert client.get(f"/people/{b}").status_code == 404


def test_merge_preview_needs_all_field_groups(client, pool, world):
    ids = world.ids
    cos_bot = make_client(pool, DEV_KEYS["cos-bot"])
    r = cos_bot.get(f"/merge?keep={ids['jan']}&merge={ids['els']}")
    assert r.status_code == 400


def test_the_merge_page_shows_a_part_conflict(client, world):
    # A part that disagrees is a conflict on the page, as the name. The resolve picks a side.
    a = person_id_from(
        post(client, "/people/new", {"name": "Dubbel Naam", "given_name": "Een", "labels": ""})
    )
    b = person_id_from(
        post(client, "/people/new", {"name": "Dubbel Naam", "given_name": "Twee", "labels": ""})
    )
    page = client.get(f"/merge?keep={a}&merge={b}").text
    # The same name gives no conflict on the name. The given name conflicts.
    assert 'name="resolve_name"' not in page and 'name="resolve_given_name"' in page
    r = post(client, "/merge", {"keep_id": a, "merge_id": b, "resolve_given_name": "merge"})
    assert r.status_code == 303 and r.headers["location"] == f"/people/{a}?done=merged"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute("SELECT given_name FROM entities WHERE id = %s", (a,)).fetchone()
    assert row["given_name"] == "Twee"
    assert client.get(f"/people/{b}").status_code == 404


def test_the_households_index_shows_the_places(client, world):
    html = client.get("/households").text
    assert "Fit Gym" in html or "The Gym" in html  # an organization is a place too


def test_the_alias_form_has_a_language_list_and_the_page_shows_the_name(client):
    form = client.get("/people/new").text
    assert '<select name="alias_lang_0"' in form
    # The common languages come first, then the others by English name.
    assert form.index('value="he"') < form.index('value="nl"') < form.index('value="en"')
    assert form.index('value="en"') < form.index('value="af"')
    assert "Hebrew (עברית)" in form
    labels = re.findall(r'name="labels" value="([0-9a-f-]+)"', form)
    pid = person_id_from(
        post(
            client,
            "/people/new",
            {
                "name": "Taal Vos",
                "labels": labels[0],
                "alias_name_0": "Tali",
                "alias_kind_0": "nickname",
                "alias_lang_0": "he",
            },
        )  # fmt: skip
    )
    html = client.get(f"/people/{pid}").text
    assert '<span title="he">Hebrew</span>' in html
    edit = client.get(f"/people/{pid}/edit").text
    assert re.search(r'<option value="he" dir="auto" selected>', edit)


def test_a_wrong_language_shows_the_form_again_with_the_message(client):
    labels = re.findall(r'name="labels" value="([0-9a-f-]+)"', client.get("/people/new").text)
    r = post(
        client, "/people/new",
        {"name": "Fout Vos", "labels": labels[0], "alias_name_0": "Foutje",
         "alias_kind_0": "nickname", "alias_lang_0": "xx"},
    )  # fmt: skip
    assert r.status_code == 400 and "is not a known language" in r.text


# --- the web batch (docs/plans/done/web-batch-plan.md) ------------------------------------------


def test_the_menu_names_the_places(client):
    assert "Households and places" in client.get("/").text


def test_the_person_page_shows_the_near_people_and_a_name_search(client, world):
    ids = world.ids
    html = client.get(f"/people/{ids['jan']}").text
    for name in ("Sanne Mulder", "Noa Vos", "Daan Vos", "Finn Peters"):
        assert name in html
    # A search replaces the near people with the matches.
    found = client.get(f"/people/{ids['jan']}?near=Haddad").text
    assert "Dana Haddad" in found and "Show the near people" in found
    # A search without a match.
    none = client.get(f"/people/{ids['jan']}?near=Zzz").text
    assert "No people found." in none


def _member_options(html: str) -> list[tuple[str, bool]]:
    """The options of the member select of a place page: (person ID, selected)."""
    form = re.search(r'action="/members".*?</select>', html, re.S)
    assert form
    return [
        (m.group(1), bool(m.group(2)))
        for m in re.finditer(r'<option value="([^"]+)"( selected)?>', form.group(0))
    ]


def test_the_place_page_offers_the_people_near_the_members(client, world):
    ids = world.ids
    html = client.get(f"/households/{ids['daycare']}").text
    # The members are in the member table, not in the select of the add form.
    assert "Yara Haddad" in html and "Daan Vos" in html
    offered = {pid for pid, _ in _member_options(html)}
    assert ids["yara"] not in offered and ids["daan"] not in offered
    # The parents of the pupils and a housemate of a pupil.
    assert {ids["jan"], ids["sanne"], ids["dana"], ids["noa"]} <= offered


def test_the_place_search_says_what_it_found(client, world):
    # Two people of its own, so the counts do not depend on the other tests of the module.
    ids = world.ids
    made = {}
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        for name in ("Quillon Amberly", "Quillon Birchwood"):
            pid = conn.execute(
                "INSERT INTO entities (type, display_name) VALUES ('person', %s) RETURNING id",
                (name,),
            ).fetchone()["id"]
            conn.execute(
                "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
                (pid, ids["label:daycare"]),
            )
            made[name] = str(pid)
        conn.commit()
    two = client.get(f"/households/{ids['daycare']}?near=Quillon").text
    assert "2 people found. Choose in the list below." in two
    assert not any(sel for _, sel in _member_options(two))
    one = client.get(f"/households/{ids['daycare']}?near=Amberly").text
    assert "1 person found. Choose in the list below." in one
    # One match is selected at once.
    assert _member_options(one) == [(made["Quillon Amberly"], True)]
    none = client.get(f"/households/{ids['daycare']}?near=Zzz").text
    assert "No person found." in none
    assert _member_options(none) == []


def test_a_place_without_members_asks_for_a_search(client, world):
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        pid = conn.execute(
            "INSERT INTO entities (type, display_name, properties)"
            " VALUES ('place', 'Empty Pool', '{\"category\": \"gym\"}') RETURNING id"
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
            (pid, world.ids["label:daycare"]),
        )
        conn.commit()
    html = client.get(f"/households/{pid}").text
    assert "No near people yet. Search a person to add." in html
    assert _member_options(html) == []


def test_the_member_form_sends_the_link_as_text(client, world):
    ids = world.ids
    house = client.get(f"/households/{ids['h_linden']}").text
    assert 'name="predicate" value="lives_at"' in house
    place = client.get(f"/households/{ids['gym']}").text
    assert 'name="predicate" value="member_of"' in place


def test_the_household_form_keeps_the_unit_and_the_pages_show_it(client, world):
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        assert scope is not None
        out = service.create_household(
            conn,
            scope,
            address={
                "street": "Unit Lane 3",
                "unit": "402",
                "postal_code": "6531 AB",
                "city": "Nijmegen",
            },
        )
        conn.commit()
        hid = out["place"]["id"]
    assert "(unit 402)" in client.get(f"/households/{hid}").text
    assert "(unit 402)" in client.get("/households").text
    edit = client.get(f"/households/{hid}/edit").text
    assert 'name="unit" value="402"' in edit


def test_relation_delete_redirects_and_removes_the_row(client, world):
    ids = world.ids
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rid = conn.execute(
            "SELECT id FROM relations WHERE predicate = 'parent'"
            " AND subject_id = %s AND object_id = %s",
            (ids["jan"], ids["noa"]),
        ).fetchone()["id"]
    r = post(client, f"/relations/{rid}/delete", {"next": f"/people/{ids['jan']}"})
    assert r.headers["location"] == f"/people/{ids['jan']}?done=deleted_relation"
    page = client.get(f"/people/{ids['jan']}").text
    # The stored child relation is gone from the Relations table. Noa still shows on the
    # page: she is a step-child now (the derived row), because her other parent, Sanne,
    # is the active spouse of Jan.
    rows = re.findall(
        r"<tr><td>(.*?)</td>\s*<td dir=\"auto\"><a href=\"/people/([0-9a-f-]+)\"", page
    )
    assert ("child of", ids["noa"]) not in rows
    assert f'href="/people/{ids["noa"]}"' in page  # in the derived "Step-children" row
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT old_values FROM audit_log WHERE tool = 'delete_relation' AND target_id = %s",
            (rid,),
        ).fetchone()
    assert row["old_values"]["predicate"] == "parent"
    # Restore the row: this module's database keeps its state between tests.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        assert scope is not None
        service.add_relation(conn, scope, ids["jan"], "parent", ids["noa"])
        conn.commit()


def test_place_delete_redirects_and_removes_the_place(client, world):
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        assert scope is not None
        hid = service.set_place(conn, scope, name="Old Hall", category="other")["place"]["id"]
        conn.commit()
    r = post(client, f"/households/{hid}/delete", {"next": "/households"})
    assert r.headers["location"] == "/households?done=deleted_place"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert conn.execute("SELECT 1 FROM entities WHERE id = %s", (hid,)).fetchone() is None


def test_place_delete_with_members_shows_the_error(client, world):
    ids = world.ids
    r = post(client, f"/households/{ids['daycare']}/delete", {"next": "/households"})
    assert r.status_code == 400
    assert "The place has links." in r.text and "Daan Vos" in r.text
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert conn.execute("SELECT 1 FROM entities WHERE id = %s", (ids["daycare"],)).fetchone()


# --- the admin pages for keys and labels (docs/plans/admin-pages-plan.md) -------------------


def _count_label_entities(world, label) -> int:
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        return conn.execute(
            "SELECT count(*) AS n FROM entity_labels el"
            " JOIN entities x ON x.id = el.entity_id"
            " WHERE el.label_id = %s AND x.type IN ('person', 'place', 'event', 'project')",
            (world.ids[f"label:{label}"],),
        ).fetchone()["n"]


@pytest.mark.skipif(
    not (ROOT / "ee").is_dir(),
    reason="the paid features need the ee/ folder, which this build does not hold",
)
def test_the_admin_index_is_gone_and_the_settings_menu_holds_the_links(client, world):
    # The menus build of 2026-12-16: the page /admin is gone, and the GET gives
    # the plain 404. The Settings menu replaces it.
    assert client.get("/admin").status_code == 404
    # The seed world holds the owner only, and the item "All keys" shows with
    # more than one user (the addendum): the test makes a second user, as the
    # menu test of test_nav_menus.py does. The test does not depend on an
    # earlier test of this file: under pytest-xdist every worker holds its own
    # database copy, and the order of the file is not the order of the run.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        users.add_user(conn, login=f"extra-{uuid.uuid4().hex[:6]}", full_name="Extra User")
        conn.commit()
    html = client.get("/").text
    assert '<a href="/admin/labels/shared">All shared labels</a>' in html
    assert '<a href="/admin/keys">All keys</a>' in html


def test_keys_page_lists_the_own_keys_without_the_value_or_the_hash(pool):
    # Step 4: the page My keys lists the own keys in full: name, access, kind,
    # state, labels, default label and field groups. No user column: every row
    # belongs to the user of the page.
    html = make_client(pool).get("/keys").text
    assert "<code>ui</code>" in html
    assert "family" in html and "daycare" in html
    assert "active" in html
    assert "<th>Field groups</th>" in html
    assert DEV_KEYS["ui"] not in html
    assert hash_key(DEV_KEYS["ui"]) not in html
    # Step 4: the own list shows the labels the user can use. work is a private
    # label of the owner, so it shows for network-bot, which holds it.
    assert re.search(r"\bwork\b", html)


def test_the_keys_list_has_no_forms_and_links_the_name(pool):
    # Step 4: the list keeps only the Make-a-key form; the own keys need no
    # setting (the answer 1 of the build). The per-key forms sit on the page of
    # the key.
    html = make_client(pool).get("/keys").text
    assert "Make a key" in html
    assert 'action="/keys"' in html
    for action in ("person", "grant", "revoke", "enable", "disable", "options"):
        assert f"/keys/family-bot/{action}" not in html
    assert "<th>Public key</th>" not in html
    # The name links to the page of the key.
    assert '<a href="/keys/family-bot"><code>family-bot</code></a>' in html


def test_the_key_page_shows_each_card(pool):
    # Step 4: the page of an own key. The forms post to /keys/{name}/..., and the
    # kind and the requester key stay with an admin of the install (the answer 4).
    c = make_client(pool)
    html = c.get("/keys/family-bot").text
    assert "<code>family-bot</code>" in html
    assert '<a href="/keys">My keys</a>' in html
    # Kind: data only, with the note about the admin. No form and no admin URL.
    assert "<dt>Kind</dt>" in html
    assert "/admin/keys/" not in html
    # Person: the select with the keep and clear options; the list holds the
    # persons the user can see.
    assert "Person" in html and "/keys/family-bot/person" in html
    # Labels: the labels of the key as pills, each with its own Revoke button, in one
    # row that wraps.
    assert '<span class="pill">family</span>' in html
    assert '<span class="pill">daycare</span>' in html
    assert html.count("/keys/family-bot/revoke") == 2
    assert '<div class="pill-row">' in html
    # The grant form lists the labels the user can use and the key does not hold:
    # family-bot holds family and daycare, so work is left.
    assert "/keys/family-bot/grant" in html
    grant = re.search(r'<select class="select" id="grant".*?</select>', html, re.DOTALL)
    assert grant is not None
    assert "work" in grant.group(0)
    assert "family" not in grant.group(0) and "daycare" not in grant.group(0)
    # network-bot holds work: the grant lists family and daycare, without work.
    network_bot = c.get("/keys/network-bot").text
    grant2 = re.search(r'<select class="select" id="grant".*?</select>', network_bot, re.DOTALL)
    assert grant2 is not None
    assert "family" in grant2.group(0) and "daycare" in grant2.group(0)
    assert "work" not in grant2.group(0)
    # Access, default label and field groups as a dl, with the options form and the
    # default label form.
    assert "<dt>Access</dt>" in html and "<dt>Default label</dt>" in html
    assert "<dt>Field groups</dt>" in html
    assert "/keys/family-bot/options" in html and "/keys/family-bot/default" in html
    # State: Disable, in its own card at the bottom, with btn-danger.
    assert "The key is active." in html
    assert "/keys/family-bot/disable" in html and "btn-danger" in html
    # The requester proof moved to the admin page: the owner page shows no public
    # key and no fingerprint.
    assert "Requester proof" not in html and "requester-key" not in html


def test_the_key_page_shows_the_labels_the_user_can_use(pool):
    # Step 4: the page shows the labels the user can use, not the labels of the
    # web key (the build of step 4). work is a private label of the owner, so it
    # shows for the own keys, also for network-bot, whose default label is work.
    html = make_client(pool).get("/keys/network-bot").text
    assert re.search(r"\bwork\b", html)
    assert "No labels that this key sees." not in html
    assert "you cannot use now" not in html


def test_the_keys_pages_show_the_lost_default_marker(pool, monkeypatch, world):
    # Plan line 99: a key that lost its default label because a membership ended is
    # read-only until a new default label is set, and the keys pages show this. The
    # test sets the marker in SQL and restores the key in the finally block.
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    try:
        before = conn.execute(
            "SELECT access, default_label_id FROM keys"
            " WHERE name = 'family-bot'"
            " AND user_id = (SELECT id FROM users WHERE login_name = 'owner')"
        ).fetchone()
        conn.execute(
            "UPDATE keys SET access = 'read', default_label_id = NULL, default_lost = true"
            " WHERE name = 'family-bot'"
            " AND user_id = (SELECT id FROM users WHERE login_name = 'owner')"
        )
        conn.commit()
        c = make_client(pool)
        assert "lost: read-only until a new default label" in c.get("/keys").text
        page = c.get("/keys/family-bot").text
        assert "lost its default label because a membership ended" in page
    finally:
        conn.execute(
            "UPDATE keys SET access = %s, default_label_id = %s, default_lost = false"
            " WHERE name = 'family-bot'"
            " AND user_id = (SELECT id FROM users WHERE login_name = 'owner')",
            (before["access"], before["default_label_id"]),
        )
        conn.commit()
        conn.close()


def test_the_key_page_of_an_unknown_key_gives_404(pool):
    r = make_client(pool).get("/keys/no-such-key")
    assert r.status_code == 404
    assert "No key named" in r.text
    # The same for a key with a name that no key holds.
    assert make_client(pool).get("/keys/reader").status_code == 200


def test_each_key_post_redirects_to_the_key_page(pool, monkeypatch, world):
    import base64

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    c = make_client(pool)
    jan = str(world.ids["jan"])
    r = post(c, "/keys/family-bot/grant", {"label": "daycare"})
    assert r.status_code == 303 and r.headers["location"] == "/keys/family-bot?done=key_granted"
    r = post(c, "/keys/family-bot/revoke", {"label": "daycare"})
    assert r.status_code == 303 and r.headers["location"] == "/keys/family-bot?done=key_revoked"
    r = post(c, "/keys/family-bot/disable", {})
    assert r.status_code == 303 and r.headers["location"] == "/keys/family-bot?done=key_disabled"
    r = post(c, "/keys/family-bot/enable", {})
    assert r.status_code == 303 and r.headers["location"] == "/keys/family-bot?done=key_enabled"
    # The role form and its route are gone (migration 0030).
    assert post(c, "/keys/family-bot/role", {"role": "member"}).status_code == 404
    # The kind and the requester key moved to the admin routes by ID (the answer 5
    # of the build of step 4): the owner page holds no form for them.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        kid = str(conn.execute("SELECT id FROM keys WHERE name = 'family-bot'").fetchone()["id"])
    r = post(c, f"/admin/keys/{kid}/kind", {"kind": "person"})
    assert r.status_code == 303 and r.headers["location"] == f"/admin/keys/{kid}?done=key_kind_set"
    assert post(c, f"/admin/keys/{kid}/kind", {"kind": "agent"}).status_code == 303
    # The person form stays with the owner, by name.
    r = post(c, "/keys/family-bot/person", {"person_id": jan})
    assert r.status_code == 303 and r.headers["location"] == "/keys/family-bot?done=key_person_set"
    r = post(c, "/keys/family-bot/person", {"person_id": ""})
    assert (
        r.status_code == 303 and r.headers["location"] == "/keys/family-bot?done=key_person_cleared"
    )
    # The public key of the requester proof: the admin sets and clears it, by ID.
    pub = base64.b64encode(
        Ed25519PrivateKey.generate().public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    ).decode()
    r = post(c, f"/admin/keys/{kid}/requester-key", {"public_key": pub})
    assert (
        r.status_code == 303
        and r.headers["location"] == f"/admin/keys/{kid}?done=key_requester_key_set"
    )
    # The admin page shows the set state; the value stays in the bot config. The
    # owner page shows no public key and no fingerprint.
    page = c.get(f"/admin/keys/{kid}").text
    assert "A public key is set." in page
    owner_page = c.get("/keys/family-bot").text
    assert pub not in owner_page and "Fingerprint" not in owner_page
    assert post(c, f"/admin/keys/{kid}/requester-key", {"public_key": ""}).status_code == 303
    # The notice shows on the page, with the message of the done value.
    html = c.get(f"/admin/keys/{kid}?done=key_requester_key_set").text
    assert "The public key of the key is set." in html
    # Restore the world: the revoke above removed the daycare label of family_bot.
    assert post(c, "/keys/family-bot/grant", {"label": "daycare"}).status_code == 303


def test_the_labels_index_shows_the_kind_and_the_role_of_the_user(client, world):
    # Step 3: the index shows the kind of each label, and the role of the user in a
    # shared label. The seed labels are private; the shared label of the owner shows
    # "shared" with its role. The test removes the label in the finally block.
    html = client.get("/labels").text
    assert "<th>Kind</th>" in html
    assert "private" in html
    conn = psycopg.connect(world.conninfo, row_factory=dict_row)
    club = None
    try:
        owner = str(
            conn.execute("SELECT id FROM users WHERE login_name = 'owner'").fetchone()["id"]
        )
        club = members.add_shared_label(conn, "club", owner)
        conn.commit()
        html = client.get("/labels").text
        assert "club" in html
        assert "shared" in html and "(admin)" in html
    finally:
        if club is not None:
            conn.execute("DELETE FROM key_labels WHERE label_id = %s", (club,))
            conn.execute("DELETE FROM label_members WHERE label_id = %s", (club,))
            conn.execute("DELETE FROM label_access WHERE label_id = %s", (club,))
            conn.execute("DELETE FROM entities WHERE id = %s", (club,))
            conn.commit()
        conn.close()


def test_labels_index_lists_the_labels_of_the_key_with_the_visible_count(client, world):
    html = client.get("/labels").text
    for name in ("family", "daycare"):
        assert f'<a href="/labels/{world.ids[f"label:{name}"]}">{name}</a>' in html
    # The count holds the five types only, and only the visible entities. The key sees
    # every entity that holds family, so the count is the count of the label.
    match = re.search(
        rf'<a href="/labels/{world.ids["label:family"]}">family</a></td>\s*<td>(\d+)</td>', html
    )
    assert match is not None
    assert match.group(1) == str(_count_label_entities(world, "family"))
    # Scope rule: the labels the key does not hold do not show, so the page does not
    # say which labels exist (leak rule).
    assert not re.search(r"\bwork\b", html)
    assert "leak-test" not in html


def test_label_page_lists_the_entities_with_the_type_and_the_link(client, world):
    ids = world.ids
    family = client.get(f"/labels/{ids['label:family']}").text
    assert f'<a href="/people/{ids["jan"]}">Jan Vos</a>' in family
    assert f'<a href="/households/{ids["h_linden"]}">Linden Street 4</a>' in family
    assert "<td>household</td>" in family  # the household is a place with its own word
    daycare = client.get(f"/labels/{ids['label:daycare']}").text
    assert f'<a href="/events/{ids["party"]}">Daycare summer party 2026</a>' in daycare
    # The other labels of the entity, without the label of the page. Jan holds family and
    # work; the web key holds no work, so the work label does not show (leak rule).
    match = re.search(
        rf'<a href="/people/{ids["jan"]}">Jan Vos</a>\s*</td>\s*<td>(.*?)</td>', family
    )
    assert match is not None and "work" not in match.group(1) and "family" not in match.group(1)
    # An entity with two labels the key holds shows the other one.
    pid = str(uuid.uuid4())
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        conn.execute(
            "INSERT INTO entities (id, type, display_name) VALUES (%s, 'person', 'Sana Dekker')",
            (pid,),
        )
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
            (pid, ids["label:family"]),
        )
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
            (pid, ids["label:daycare"]),
        )
    family = client.get(f"/labels/{ids['label:family']}").text
    match = re.search(rf'<a href="/people/{pid}">Sana Dekker</a>\s*</td>\s*<td>(.*?)</td>', family)
    assert match is not None and "daycare" in match.group(1) and "family" not in match.group(1)


def test_the_label_page_is_the_same_for_a_label_the_key_does_not_hold(client, world):
    ids = world.ids
    # The web key holds no work. The page is the same as for an unknown ID, so the page
    # does not say which labels exist (leak rule). Harbor Bridge holds only work.
    r = client.get(f"/labels/{ids['label:work']}")
    assert r.status_code == 404
    assert "No label with this ID." in r.text
    r = client.get("/labels/00000000-0000-0000-0000-000000000000")
    assert r.status_code == 404
    assert "No label with this ID." in r.text
    assert "Harbor Bridge" not in r.text


def test_the_policy_page_of_a_label(pool, monkeypatch, world):
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    client = make_client(pool)
    ids = world.ids
    family = ids["label:family"]
    # The page and the two forms sit under the admin gate. The key holds the label.
    html = client.get(f"/labels/{family}/policy").text
    assert "Policy: family" in html
    assert "No policy for this label." in html
    # A label the key does not hold is the same as no label (leak rule).
    r = client.get(f"/labels/{ids['label:work']}/policy")
    assert r.status_code == 404
    # The set form saves the policy of the label.
    r = post(
        client,
        f"/labels/{family}/policy",
        {
            "review_no_contact_days": "730",
            "review_web_days": "365",
            "notice_days": "30",
            "lookup_needs_purpose": "on",
            "policy_url": "https://gdpr.example.org/note",
        },
    )
    assert r.status_code == 303
    html = client.get(f"/labels/{family}/policy").text
    assert "after 730 days without contact" in html
    assert "365 days for a web source" in html
    assert "within 30 days" in html
    assert "needs a purpose" in html
    assert 'href="https://gdpr.example.org/note"' in html
    # The clear form removes the policy of the label.
    assert post(client, f"/labels/{family}/policy/clear", {}).status_code == 303
    html = client.get(f"/labels/{family}/policy").text
    assert "No policy for this label." in html
    # A bad value gives an error page, and the policy stays cleared.
    r = post(client, f"/labels/{family}/policy", {"notice_days": "abc"})
    assert r.status_code == 400
    assert "number of days" in r.text


def test_admin_writes_off_hides_the_label_forms_and_refuses_label_posts(client, monkeypatch):
    monkeypatch.delenv("KENWEAVE_UI_ADMIN_WRITES", raising=False)
    # Step 4: the keys page belongs to every user; the own keys need no setting
    # (the answer 1 of the build). The label forms stay behind the setting.
    assert "Make a key" in client.get("/keys").text
    assert "Make a label" not in client.get("/labels").text
    r = post(client, "/admin/labels", {"name": "off-test"})
    assert r.status_code == 403
    assert "KENWEAVE_UI_ADMIN_WRITES=1" in r.text


def test_make_a_key_shows_the_value_one_time(pool, world):
    # Step 4: the form posts to /keys and asks the password again (the answer 2).
    # The kind is agent: the form has no kind field (the answer 3).
    c = make_client(pool)
    r = post(
        c,
        "/keys",
        {
            "name": "admin-web-key",
            "access": "read",
            "labels": "family",
            "fields": "relations",
            "default_label": "",
            "password": seed.DEV_PASSWORD,
        },
    )
    assert r.status_code == 200
    assert "Copy it now" in r.text
    match = re.search(r"<code>(ps_[0-9A-Za-z\-_]+)</code>", r.text)
    assert match
    value = match.group(1)
    # The no-store header keeps the browser from caching the page.
    assert r.headers["cache-control"] == "no-store"
    # The value is gone from the page after the save.
    assert value not in c.get("/keys").text
    assert value not in c.get("/keys/admin-web-key").text
    # The key works on its next call.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert authenticate(conn, value) is not None
    # The audit row holds no value.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rows = conn.execute(
            "SELECT target_id, old_values, new_values FROM audit_log"
            " WHERE tool = 'add_key' AND new_values->>'name' = 'admin-web-key'"
        ).fetchall()
    assert rows
    assert value not in " ".join(str(r) for r in rows)


def test_owner_writes_change_the_key_and_write_audit_rows(pool, monkeypatch, world):
    # Step 4: the owner changes the own keys with the session only (the answer 1):
    # no role, no setting, no write access of the web key. The app reads the
    # setting at the build: the client comes after the setenv, because the label
    # form at the end of the test stays behind it.
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    c = make_client(pool)
    r = post(
        c,
        "/keys",
        {
            "name": "audit-web-key",
            "access": "read",
            "labels": "family,daycare",
            "fields": "",
            "password": seed.DEV_PASSWORD,
        },
    )
    value = re.search(r"<code>(ps_[0-9A-Za-z\-_]+)</code>", r.text).group(1)
    assert post(c, "/keys/audit-web-key/grant", {"label": "daycare"}).status_code == 303
    assert post(c, "/keys/audit-web-key/revoke", {"label": "daycare"}).status_code == 303
    assert post(c, "/keys/audit-web-key/disable", {}).status_code == 303
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert authenticate(conn, value) is None
    assert post(c, "/keys/audit-web-key/enable", {}).status_code == 303
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert authenticate(conn, value) is not None
    # The label form stays behind the setting (the labels page of step 2); the
    # setting is on from the build of the client above.
    assert post(c, "/admin/labels", {"name": "circle-web"}).status_code == 303
    # Step 2: the new label goes to the web key of the page in the same transaction
    # (the hook of keys.add_label): it shows in the index and in the grant selects
    # of the keys page at once.
    assert "circle-web" in c.get("/labels").text
    assert "circle-web" in c.get("/keys").text
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        key_id = str(
            conn.execute("SELECT id FROM keys WHERE name = 'audit-web-key'").fetchone()["id"]
        )
        label_id = str(
            conn.execute(
                "SELECT id FROM entities WHERE type = 'label' AND display_name = 'circle-web'"
            ).fetchone()["id"]
        )
        rows = conn.execute(
            "SELECT tool, action, target_type, target_id FROM audit_log"
            " WHERE target_id IN (%s, %s)",
            (key_id, label_id),
        ).fetchall()
    by_tool = {r["tool"]: (r["action"], r["target_type"], str(r["target_id"])) for r in rows}
    assert by_tool["grant_labels"] == ("update", "key", key_id)
    assert by_tool["revoke_labels"] == ("update", "key", key_id)
    assert by_tool["disable_key"] == ("update", "key", key_id)
    assert by_tool["enable_key"] == ("update", "key", key_id)
    assert by_tool["add_label"] == ("create", "entity", label_id)
    # The grant of the new label to the web key of the page is audited too (step 2:
    # the session acts through the web key).
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT new_values FROM audit_log WHERE tool = 'grant_labels'"
            " AND new_values->>'name' = 'web'"
            " AND new_values->'labels' @> %s::jsonb",
            ('["circle-web"]',),
        ).fetchone()
    assert row is not None and "circle-web" in row["new_values"]["labels"]
    # Restore the world: the circle-web label would stay on the web key and show in
    # the grant selects of the later tests. The web key has no manual change, so the
    # test cleans it with direct SQL.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        conn.execute(
            "DELETE FROM key_labels WHERE key_id = (SELECT id FROM keys WHERE is_web_key"
            " AND user_id = (SELECT id FROM users WHERE login_name = 'owner'))"
            " AND label_id = (SELECT id FROM entities WHERE type = 'label'"
            " AND display_name = 'circle-web')"
        )
        conn.commit()


def test_a_member_key_gets_the_own_page_and_no_admin_pages(pool, monkeypatch, world):
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    c = make_client(pool, DEV_KEYS["reader"])
    # The menus build of 2026-12-16: the page /admin is gone; the GET gives the
    # plain 404. The admin list gives the gate answer.
    assert c.get("/admin").status_code == 404
    assert c.get("/admin/keys").status_code == 403
    # The gate is the role, not the access. The error says the role, not the access.
    assert "role admin" in c.get("/admin/keys").text
    assert "write access" not in c.get("/admin/keys").text
    # Step 4: the page My keys belongs to every user. The member sees the own
    # keys (the web key card), and no key of the store: family-bot belongs to the
    # owner and gives the answer of an unknown key (the answer 6).
    keys_page = c.get("/keys")
    assert keys_page.status_code == 200
    assert "family-bot" not in keys_page.text
    assert "Your web key" not in keys_page.text
    assert c.get("/keys/family-bot").status_code == 404
    # The answer 1 of the menus build (2026-12-16): the page Labels belongs to
    # every user, and the rows are bound to the scope. The reader key holds
    # daycare only: family gives not_found (the leak rule of the page), and the
    # form "Make a label" and the policy link stay for an admin of the install.
    assert c.get("/labels").status_code == 200
    assert "daycare" in c.get("/labels").text
    assert "Make a label" not in c.get("/labels").text
    assert c.get(f"/labels/{world.ids['label:family']}").status_code == 404
    own = c.get(f"/labels/{world.ids['label:daycare']}")
    assert own.status_code == 200
    assert "/policy" not in own.text
    # The make-key form refuses a label the member cannot use, with the error of
    # an unknown label (the leak rule of step 4).
    r = post(
        c,
        "/keys",
        {
            "name": "ro-web-key",
            "access": "read",
            "labels": "family",
            "fields": "",
            "password": seed.DEV_PASSWORD,
        },
    )
    assert r.status_code == 400
    assert "does not exist" in r.text
    # The key routes of the store give the error of an unknown name, and the admin
    # routes refuse the member, also with the writes on. The admin list takes GET
    # only: a POST to it gives 405.
    assert post(c, "/admin/keys", {}).status_code == 405
    assert post(c, "/keys/family-bot/grant", {"label": "daycare"}).status_code == 400
    assert post(c, "/keys/family-bot/revoke", {"label": "daycare"}).status_code == 400
    assert post(c, "/keys/family-bot/enable", {}).status_code == 400
    assert post(c, "/keys/family-bot/disable", {}).status_code == 400
    assert post(c, "/admin/labels", {"name": "ro-label"}).status_code == 403
    # The menus build: the member sees the user menu and no Settings menu, and
    # the word /admin shows nowhere for the member.
    member_home = c.get("/").text
    assert '<details class="menu" name="navmenu">' in member_home
    assert "Settings" not in member_home
    assert "/admin" not in member_home
    # An admin key sees the Settings menu.
    assert "Settings" in make_client(pool).get("/").text


def test_a_read_only_session_manages_the_own_keys(pool, world):
    # Step 4, the answer 1: the own keys need the session only, with no role, no
    # KENWEAVE_UI_ADMIN_WRITES and no write access of the web key. The reader key
    # has read access, and its session user holds the role member.
    c = make_client(pool, DEV_KEYS["reader"])
    r = post(
        c,
        "/keys",
        {
            "name": "ro-made-key",
            "access": "read",
            "labels": "daycare",
            "fields": "",
            "password": seed.DEV_PASSWORD,
        },
    )
    assert r.status_code == 200
    value = re.search(r"<code>(ps_[0-9A-Za-z\-_]+)</code>", r.text).group(1)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert authenticate(conn, value) is not None
    # The admin pages stay closed: the session user holds the role member. The
    # page /admin is gone (the menus build of 2026-12-16): the GET gives 404.
    assert c.get("/admin").status_code == 404
    # And the writes of the admin pages stay behind the role and the setting.
    assert post(c, "/admin/labels", {"name": "ro-label"}).status_code == 403


def test_an_agent_key_of_an_admin_user_gets_403_on_the_admin_pages(pool, monkeypatch, world):
    # The rule of part 1 of the key-kind plan lives in the scope now (migration
    # 0030): the user of the world holds the role admin, but a key of the kind agent
    # never opens an admin page, whatever the role of its user is. Step 4: the
    # session of the agent key reaches the page My keys (the own keys), and no
    # admin page.
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    value = "ps_agent_admin_user"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        make_key(
            conn,
            "agent-admin-key",
            world.ids["user:owner"],
            access="read",
            key_hash=hash_key(value),
            kind="agent",
            fields=[],
            labels=[world.ids["label:family"]],
        )
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, value)
        assert scope is not None and scope.role == "member"
    c = make_client(pool, value)
    assert c.get("/admin").status_code == 404
    assert c.get("/admin/keys").status_code == 403
    assert "role admin" in c.get("/admin/keys").text
    # The own keys page: the session acts through the web key of the new webtest
    # user, with the scope of the agent key (family, read).
    assert c.get("/keys").status_code == 200


def test_the_logo_links_to_the_landing_site(pool):
    # The logo at the top left opens the public landing site, in a new tab.
    html = make_client(pool).get("/").text
    assert '<a href="https://kenweave.com" class="navbar-brand" aria-label="Kenweave"' in html
    assert 'target="_blank" rel="noopener"' in html


def test_the_menus_sit_in_the_right_part_of_the_bar(pool, world):
    # The menus build of 2026-12-16: the right part of the bar holds the user
    # menu, the Settings menu for an admin of the install, and the theme toggle.
    # The item "All keys" shows only with more than one user, and the seed world
    # holds the owner only. The test makes the second user itself, as the test of
    # the Settings menu above does. Without it the test passed only when an
    # earlier test of the same worker had made a user: the CI run of PR 205 on
    # 2026-12-18 failed in this way.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        users.add_user(conn, login=f"extra-{uuid.uuid4().hex[:6]}", full_name="Extra User")
        conn.commit()
    html = make_client(pool).get("/").text
    right = html[html.index('class="navbar-end"') :]
    assert "<summary" in right
    assert "Settings" in right
    assert '<a href="/keys">My keys</a>' in right
    assert '<a href="/admin/keys">All keys</a>' in right
    # The left menu keeps the data pages only: the words moved into the menus.
    left = html[: html.index('class="navbar-end"')]
    for word in ("/admin", "/keys", "/labels/shared", "/password"):
        assert word not in left
    # A read-only key sees the mark in the trigger, and no Settings menu.
    ro = make_client(pool, DEV_KEYS["reader"]).get("/").text
    assert "(read only)" in ro
    assert "Settings" not in ro
    # The menu follows the role, not the access: family_bot has write access and
    # the role member, so it sees no Settings menu either.
    fb = make_client(pool, DEV_KEYS["family-bot"]).get("/").text
    assert "Settings" not in fb


def test_the_key_forms_do_not_depend_on_the_setting(pool, monkeypatch):
    # Step 4, the answer 1: the own key forms work with the session only. The
    # setting stays behind the admin actions on the keys of another user.
    monkeypatch.delenv("KENWEAVE_UI_ADMIN_WRITES", raising=False)
    html = make_client(pool).get("/keys").text
    assert "Make a key" in html
    key_page = make_client(pool).get("/keys/family-bot").text
    for action in ("person", "grant", "revoke", "default", "options", "disable"):
        assert f"/keys/family-bot/{action}" in key_page
    # The kind and the requester forms stay with an admin of the install.
    assert "/kind" not in key_page
    assert "requester-key" not in key_page
    # With the setting on, the own page does not change.
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    key_page = make_client(pool).get("/keys/family-bot").text
    for action in ("person", "grant", "revoke", "default", "options", "disable"):
        assert f"/keys/family-bot/{action}" in key_page


def test_the_web_refuses_to_revoke_the_default_label(pool, world):
    c = make_client(pool)
    r = post(
        c,
        "/keys",
        {
            "name": "default-web-key",
            "access": "write",
            "labels": "family,daycare",
            "fields": "relations",
            "default_label": "family",
            "password": seed.DEV_PASSWORD,
        },
    )
    assert r.status_code == 200
    r = post(c, "/keys/default-web-key/revoke", {"label": "family"})
    assert r.status_code == 400
    # The error names the fix: change the default label first.
    assert "Change the default label first" in r.text
    assert "kenweave keys default" in r.text


def test_the_web_changes_the_default_label_of_a_key(pool, world):
    c = make_client(pool)
    r = post(
        c,
        "/keys",
        {
            "name": "default-label-web-key",
            "access": "write",
            "labels": "family,daycare",
            "fields": "",
            "default_label": "family",
            "password": seed.DEV_PASSWORD,
        },
    )
    assert r.status_code == 200

    def default_of(name: str) -> str | None:
        with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
            row = conn.execute(
                "SELECT d.display_name FROM keys k"
                " LEFT JOIN entities d ON d.id = k.default_label_id"
                " WHERE k.name = %s",
                (name,),
            ).fetchone()
        return row["display_name"]

    # The control on the key page sets the other label the key holds.
    r = post(c, "/keys/default-label-web-key/default", {"label": "daycare"})
    assert r.status_code == 303
    assert default_of("default-label-web-key") == "daycare"
    # The audit row, as the other key changes.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        key_id = str(
            conn.execute("SELECT id FROM keys WHERE name = 'default-label-web-key'").fetchone()[
                "id"
            ]
        )
        row = conn.execute(
            "SELECT action, target_type, target_id, new_values FROM audit_log"
            " WHERE tool = 'set_key_default_label'"
        ).fetchone()
    assert row["action"] == "update" and row["target_type"] == "key"
    assert str(row["target_id"]) == key_id
    assert row["new_values"]["default_label"] == "daycare"
    # A label the key does not hold is refused, and the default stays. work is a
    # label the user can use, but this key does not hold it.
    r = post(c, "/keys/default-label-web-key/default", {"label": "work"})
    assert r.status_code == 400
    assert "does not hold the label" in r.text
    assert default_of("default-label-web-key") == "daycare"
    # A key that writes needs a default label, so the clear is refused.
    r = post(c, "/keys/default-label-web-key/default", {"label": ""})
    assert r.status_code == 400
    assert "needs a default label" in r.text


def test_make_a_key_from_the_form_gives_it_to_the_page_user(pool, world):
    # Step 4: the form makes a key for the user of the page (migration 0030), and
    # the kind is agent (the answer 3: the page makes agent keys only). The page
    # user is `owner` with the role admin; an agent key of that user gets the role
    # member in its scope (migration 0030).
    c = make_client(pool)
    r = post(
        c,
        "/keys",
        {
            "name": "form-web-key",
            "access": "read",
            "labels": "family",
            "fields": "",
            "password": seed.DEV_PASSWORD,
        },
    )
    assert r.status_code == 200
    value = re.search(r"<code>(ps_[0-9A-Za-z\-_]+)</code>", r.text).group(1)
    # The kind and the user are live at the next call.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, value)
        assert scope is not None and scope.kind == "agent" and scope.role == "member"
    # The audit row holds the user and the kind, and no value.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT new_values FROM audit_log WHERE tool = 'add_key'"
            " AND new_values->>'name' = 'form-web-key'"
        ).fetchone()
    assert row["new_values"]["user"] == "owner"
    assert row["new_values"]["kind"] == "agent"
    assert value not in str(row)


def test_the_admin_kind_form_changes_the_kind_and_writes_an_audit_row(pool, monkeypatch, world):
    # Step 4, the answer 4: the kind stays with an admin of the install, on the
    # restricted page of the key, by ID (the answer 5).
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    c = make_client(pool)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        kid = str(conn.execute("SELECT id FROM keys WHERE name = 'network-bot'").fetchone()["id"])
    # network_bot is a key of the kind agent with the role member: both ways are open.
    assert post(c, f"/admin/keys/{kid}/kind", {"kind": "person"}).status_code == 303
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute("SELECT kind FROM keys WHERE name = 'network-bot'").fetchone()
        assert row["kind"] == "person"
        rows = conn.execute(
            "SELECT old_values, new_values FROM audit_log WHERE tool = 'set_key_kind'"
            " AND old_values->>'name' = 'network-bot'"
        ).fetchall()
    assert rows[-1]["old_values"] == {"name": "network-bot", "kind": "agent"}
    assert rows[-1]["new_values"] == {"kind": "person"}
    # The way back to agent, and the audit row of it.
    assert post(c, f"/admin/keys/{kid}/kind", {"kind": "agent"}).status_code == 303
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rows = conn.execute(
            "SELECT old_values, new_values FROM audit_log WHERE tool = 'set_key_kind'"
            " AND old_values->>'name' = 'network-bot' ORDER BY at"
        ).fetchall()
    assert rows[-1]["new_values"] == {"kind": "agent"}
    # The owner page holds no kind form.
    assert "/kind" not in c.get("/keys/network-bot").text
    # A key that does not exist, and a kind that does not exist.
    r = post(c, f"/admin/keys/{uuid.uuid4()}/kind", {"kind": "agent"})
    assert r.status_code == 400
    assert "No key with this ID" in r.text
    r = post(c, f"/admin/keys/{kid}/kind", {"kind": "bot"})
    assert r.status_code == 400
    assert "The kind must be person or agent." in r.text


def test_the_role_route_is_gone(pool, monkeypatch, world):
    # The role lives on the user now (migration 0030): the role form and its route
    # are gone. The CLI `users role` takes their place, and the role of the page key
    # does not change here.
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    c = make_client(pool)
    assert post(c, "/admin/keys/ui/role", {"role": "member"}).status_code == 404
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        assert scope is not None and scope.role == "admin"


def test_the_keys_page_sets_and_clears_the_person_with_an_audit_row(pool, world):
    # Step 4: the person form lives on the page of the own key (the answer 4 of
    # the build): the owner sets and clears the person of network-bot with the
    # session only, no role and no setting.
    c = make_client(pool)
    jan = str(world.ids["jan"])
    r = post(c, "/keys/network-bot/person", {"person_id": jan})
    assert r.status_code == 303 and "key_person_set" in r.headers["location"]
    # The ui key sees jan, so the name shows on the page of the key.
    assert "Jan Vos" in c.get("/keys/network-bot").text
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rows = conn.execute(
            "SELECT old_values, new_values FROM audit_log WHERE tool = 'set_key_person'"
            " AND old_values->>'name' = 'network-bot' ORDER BY at"
        ).fetchall()
    assert rows
    assert rows[-1]["old_values"] == {"name": "network-bot", "person": None}
    assert rows[-1]["new_values"] == {"person": "Jan Vos"}
    # The clear with the empty value.
    r = post(c, "/keys/network-bot/person", {"person_id": ""})
    assert r.status_code == 303 and "key_person_cleared" in r.headers["location"]
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute("SELECT person_id FROM keys WHERE name = 'network-bot'").fetchone()
        assert row["person_id"] is None
        rows = conn.execute(
            "SELECT old_values, new_values FROM audit_log WHERE tool = 'set_key_person'"
            " AND old_values->>'name' = 'network-bot' ORDER BY at"
        ).fetchall()
    assert rows[-1]["old_values"] == {"name": "network-bot", "person": "Jan Vos"}
    assert rows[-1]["new_values"] == {"person": None}
    # An ID that is no ID, an ID that is no person, and a key that does not exist.
    r = post(c, "/keys/network-bot/person", {"person_id": "noa"})
    assert r.status_code == 400
    assert "not an ID" in r.text
    r = post(c, "/keys/network-bot/person", {"person_id": "00000000-0000-0000-0000-000000000000"})
    assert r.status_code == 400
    assert "No person" in r.text
    r = post(c, "/keys/no-such-key/person", {"person_id": jan})
    assert r.status_code == 400
    assert "No key named" in r.text


def _make_hidden_viewer(pool, world):
    """A second user with a web key and one own key that holds one private label
    of its own (a key needs at least one label, the store rule of step 1), with
    jan as its person (the build of step 4). Jan is in the family labels, so the
    viewer does not see jan: the pages show the mark, and the keys of the owner
    stay out of reach. The helper sets jan as the person of network-bot too, for
    the owner page assertions. Return (client, cleanup): the cleanup deletes the
    user, its keys and its label, and restores network-bot."""
    login_name = f"viewer-{uuid.uuid4().hex[:8]}"
    jan = str(world.ids["jan"])
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        # add_user makes the web key of the user (step 2).
        user_id = users.add_user(conn, login=login_name, full_name="Hidden Viewer", role="member")
        conn.execute(
            "UPDATE users SET password_hash = %s WHERE id = %s",
            (login.hash_password(seed.DEV_PASSWORD), user_id),
        )
        keys.add_label(conn, "viewmine", user_id)
        keys.add_key(conn, "hidden-viewer-key", "read", ["viewmine"], [], None, "agent", user_id)
        conn.execute(
            "UPDATE keys SET person_id = %s WHERE user_id = %s AND name = 'hidden-viewer-key'",
            (jan, user_id),
        )
        conn.execute("UPDATE keys SET person_id = %s WHERE name = 'network-bot'", (jan,))
        conn.commit()
    client = make_client(pool, key=None)
    login_as(client, login_name, seed.DEV_PASSWORD, ORIGIN)

    def cleanup():
        with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
            conn.execute("UPDATE keys SET person_id = NULL WHERE name = 'network-bot'")
            conn.execute(
                "DELETE FROM key_labels WHERE key_id IN (SELECT id FROM keys WHERE user_id = %s)",
                (user_id,),
            )
            conn.execute(
                "DELETE FROM audit_log WHERE key_id IN (SELECT id FROM keys WHERE user_id = %s)",
                (user_id,),
            )
            conn.execute("DELETE FROM keys WHERE user_id = %s", (user_id,))
            # The private label of the viewer: add_label gave it to the web key
            # too (step 2), and the keys are gone now.
            conn.execute(
                "DELETE FROM entities WHERE type = 'label' AND id IN"
                " (SELECT label_id FROM label_access WHERE owner_id = %s)",
                (user_id,),
            )
            conn.execute("DELETE FROM label_access WHERE owner_id = %s", (user_id,))
            conn.execute("DELETE FROM users WHERE id = %s", (user_id,))
            conn.commit()

    return client, cleanup


def test_the_key_pages_show_the_person_name_only_when_the_user_sees_the_person(pool, world):
    # Step 4: the pages act on the own keys (the answer 6). The owner sees jan
    # (the web key holds the family labels): the name shows on the page of the
    # key. A second user with no labels does not see jan: the page of its own key
    # shows the mark, and the keys of the owner give the answer of an unknown key.
    jan = str(world.ids["jan"])
    viewer, cleanup = _make_hidden_viewer(pool, world)
    try:
        # The owner session: network-bot holds jan, and the name shows on its page.
        assert "Jan Vos" in make_client(pool).get("/keys/network-bot").text
        # The viewer does not see jan: its own key page shows the mark.
        page = viewer.get("/keys/hidden-viewer-key").text
        assert "Jan Vos" not in page
        assert "A person is set, not visible to you now." in page
        # The keys of the owner give the answer of an unknown key (the answer 6).
        assert viewer.get("/keys/network-bot").status_code == 404
        r = post(viewer, "/keys/network-bot/person", {"person_id": jan})
        assert r.status_code == 400
        assert "No key named" in r.text
    finally:
        cleanup()


def test_the_keys_page_keeps_a_hidden_person(pool, world):
    # Step 4: the keep option lives on the page of the own key. The viewer user
    # holds a key with jan as its person; jan is hidden from the viewer (no
    # labels), so the select starts on the keep option.
    jan = str(world.ids["jan"])

    def person_rows():
        with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
            return conn.execute(
                "SELECT old_values, new_values FROM audit_log WHERE tool = 'set_key_person'"
                " AND old_values->>'name' = 'hidden-viewer-key' ORDER BY at"
            ).fetchall()

    viewer, cleanup = _make_hidden_viewer(pool, world)
    try:
        # The select on the page of the key starts on the keep option, not on the clear.
        page = viewer.get("/keys/hidden-viewer-key").text
        assert '<option value="keep" selected>keep the hidden person</option>' in page
        # The post of the keep value changes nothing and writes no audit row.
        before = person_rows()
        r = post(viewer, "/keys/hidden-viewer-key/person", {"person_id": "keep"})
        assert r.status_code == 303 and "key_person_kept" in r.headers["location"]
        assert person_rows() == before
        with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
            row = conn.execute(
                "SELECT person_id FROM keys WHERE name = 'hidden-viewer-key'"
            ).fetchone()
        assert str(row["person_id"]) == jan
        # The post of the empty value still clears it, with an audit row.
        r = post(viewer, "/keys/hidden-viewer-key/person", {"person_id": ""})
        assert r.status_code == 303 and "key_person_cleared" in r.headers["location"]
        rows = person_rows()
        assert len(rows) == len(before) + 1
        assert rows[-1]["old_values"] == {"name": "hidden-viewer-key", "person": "Jan Vos"}
        assert rows[-1]["new_values"] == {"person": None}
        with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
            row = conn.execute(
                "SELECT person_id FROM keys WHERE name = 'hidden-viewer-key'"
            ).fetchone()
        assert row["person_id"] is None
    finally:
        cleanup()


def test_make_a_key_refuses_a_label_the_user_cannot_use(pool, world):
    # Step 4, item 2: the form accepts the labels the user can use only. A private
    # label of another user gives the same error as an unknown label (leak rule).
    c = make_client(pool)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        other = users.add_user(conn, login="scope-other", full_name="Scope Other")
        keys.add_label(conn, "theirs", other)
        conn.commit()
    try:
        r = post(
            c,
            "/keys",
            {
                "name": "scope-web-key",
                "access": "read",
                "labels": "family,theirs",
                "fields": "",
                "password": seed.DEV_PASSWORD,
            },
        )
        assert r.status_code == 400
        assert "does not exist" in r.text
        with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
            found = conn.execute("SELECT 1 FROM keys WHERE name = 'scope-web-key'").fetchone()
            assert found is None
        # The default label must be usable too, with the same error.
        r = post(
            c,
            "/keys",
            {
                "name": "scope-default-key",
                "access": "write",
                "labels": "family",
                "fields": "",
                "default_label": "theirs",
                "password": seed.DEV_PASSWORD,
            },
        )
        assert r.status_code == 400
        assert "does not exist" in r.text
        # Grant and revoke refuse the same label.
        assert post(c, "/keys/family-bot/grant", {"label": "theirs"}).status_code == 400
        r = post(c, "/keys/family-bot/revoke", {"label": "theirs"})
        assert r.status_code == 400
        assert "does not exist" in r.text
        with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
            scope = authenticate(conn, DEV_KEYS["family-bot"])
            assert scope is not None
            labels = [lab["name"] for lab in service.list_labels(conn, scope)]
        assert "theirs" not in labels
        # A label the user can use works: work is a private label of the owner.
        assert post(c, "/keys/family-bot/grant", {"label": "work"}).status_code == 303
        assert post(c, "/keys/family-bot/revoke", {"label": "work"}).status_code == 303
    finally:
        with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
            # The web key of scope-other: add_user makes it, and add_label gave
            # "theirs" to it with the default label (step 2 and 3). The keys go
            # first, then the label, then the user.
            conn.execute(
                "DELETE FROM key_labels WHERE key_id IN"
                " (SELECT id FROM keys WHERE user_id ="
                " (SELECT id FROM users WHERE login_name = 'scope-other'))"
            )
            conn.execute(
                "DELETE FROM audit_log WHERE key_id IN"
                " (SELECT id FROM keys WHERE user_id ="
                " (SELECT id FROM users WHERE login_name = 'scope-other'))"
            )
            conn.execute(
                "DELETE FROM keys WHERE user_id ="
                " (SELECT id FROM users WHERE login_name = 'scope-other')"
            )
            conn.execute(
                "DELETE FROM label_access WHERE label_id IN"
                " (SELECT id FROM entities WHERE type = 'label' AND display_name = 'theirs')"
            )
            conn.execute("DELETE FROM entities WHERE type = 'label' AND display_name = 'theirs'")
            conn.execute("DELETE FROM users WHERE login_name = 'scope-other'")
            conn.commit()


def test_no_page_log_or_error_shows_a_key_value(pool, world):
    c = make_client(pool)
    r = post(
        c,
        "/keys",
        {
            "name": "leak-web-key",
            "access": "read",
            "labels": "family",
            "fields": "",
            "password": seed.DEV_PASSWORD,
        },
    )
    value = re.search(r"<code>(ps_[0-9A-Za-z\-_]+)</code>", r.text).group(1)
    client = make_client(pool)
    for route in client.app.routes:
        methods = getattr(route, "methods", None) or ()
        if "GET" not in methods or route.path.startswith("/static"):
            continue
        path = re.sub(r"\{[a-z_]+\}", "x", route.path)
        page = client.get(path)
        assert value not in page.text, route.path
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rows = conn.execute("SELECT target_id, old_values, new_values FROM audit_log").fetchall()
    assert value not in " ".join(str(row) for row in rows)


def test_the_person_form_shows_the_same_error_for_a_number_without_a_country(client, world):
    # A new person has no household, so a local number gives the same error as the tools.
    raw = "06 4444 5555"
    r = post(
        client, "/people/new", {"name": "Tess W1", "chan_kind_0": "phone", "chan_value_0": raw}
    )
    assert r.status_code == 400
    # The message is HTML escaped in the page.
    assert (
        "The number has no &#39;+&#39;, and the person has no household with a country." in r.text
    )
    # The person is not written.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute("SELECT id FROM entities WHERE display_name = 'Tess W1'").fetchone()
    assert row is None
    # A number with the country code is stored in the normal form: a '+', then the digits.
    good = "+972 50-123-4567"
    r = post(
        client, "/people/new", {"name": "Tess W2", "chan_kind_0": "phone", "chan_value_0": good}
    )
    assert r.status_code == 303, r.text
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        pid = conn.execute("SELECT id FROM entities WHERE display_name = 'Tess W2'").fetchone()[
            "id"
        ]
        stored = conn.execute("SELECT value FROM channels WHERE entity_id = %s", (pid,)).fetchone()[
            "value"
        ]
    expected = "+" + "".join(ch for ch in good[1:] if ch not in " -().")
    assert stored == expected


def _derived_rows(html: str) -> dict[str, str]:
    """The rows of the "Derived relations" list, by title."""
    return {
        m.group(1): m.group(2)
        for m in re.finditer(r"<dt>(.*?)</dt>\s*<dd>(.*?)</dd>", html, re.DOTALL)
    }


def test_the_person_page_shows_the_derived_siblings(client, world):
    # Noa and Daan share the parents Jan and Sanne, without a stored sibling relation.
    # They show each other under "Siblings".
    rows = _derived_rows(client.get(f"/people/{world.ids['noa']}").text)
    assert "Siblings" in rows
    assert "Daan Vos" in rows["Siblings"]
    # Finn is a half-sibling: he keeps his own row and is not in "Siblings".
    assert "Finn Peters" not in rows["Siblings"]
    assert "Finn Peters" in rows["Half-siblings"]
    rows = _derived_rows(client.get(f"/people/{world.ids['daan']}").text)
    assert "Noa Vos" in rows["Siblings"]


def test_a_stored_sibling_stays_in_relations_and_leaves_siblings(client, world):
    # A stored sibling row between Noa and Daan: Daan stays under "Relations" and
    # leaves the derived "Siblings" row, which becomes empty and does not show.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["ui"])
        service.add_relation(conn, scope, world.ids["noa"], "sibling", world.ids["daan"])
        conn.commit()
    for person in ("noa", "daan"):
        page = client.get(f"/people/{world.ids[person]}").text
        rows = _derived_rows(page)
        assert "Siblings" not in rows
        assert "Daan Vos" in page  # still on the page, under "Relations"


def test_the_person_page_shows_the_step_children(client, world):
    # Lars is the step-child of Tim: Tim's active spouse Anna is the parent of Lars.
    rows = _derived_rows(client.get(f"/people/{world.ids['tim']}").text)
    assert "Step-children" in rows
    assert "Lars de Wit" in rows["Step-children"]
    # Mila is the step-child of Anna: Anna's active spouse Tim is the parent of Mila.
    rows = _derived_rows(client.get(f"/people/{world.ids['anna']}").text)
    assert "Mila Bakker" in rows["Step-children"]
    # Noa's parents are both spouses, so Noa is the child of both, and no step-child.
    rows = _derived_rows(client.get(f"/people/{world.ids['jan']}").text)
    assert "Step-children" not in rows


def test_the_person_page_shows_the_step_grandchildren(client, world):
    # Sanne is Ria's step-child, and the mother of Noa and Daan. So Noa and Daan are
    # Ria's step-grandchildren, and Ria is their step-grandparent.
    rows = _derived_rows(client.get(f"/people/{world.ids['ria']}").text)
    assert "Step-grandchildren" in rows
    assert "Noa Vos" in rows["Step-grandchildren"]
    assert "Daan Vos" in rows["Step-grandchildren"]
    # The inverse: Noa's page shows Ria under "Step-grandparents".
    rows = _derived_rows(client.get(f"/people/{world.ids['noa']}").text)
    assert "Step-grandparents" in rows
    assert "Ria Mulder" in rows["Step-grandparents"]
    # Lars is Tim's step-child, but he has no children, so Tim has no step-grandchildren row.
    rows = _derived_rows(client.get(f"/people/{world.ids['tim']}").text)
    assert "Step-grandchildren" not in rows


def test_import_preview_shows_the_company_and_confirm_links_it(client, world):
    data = (
        b"BEGIN:VCARD\nVERSION:3.0\nFN:Maren Visser\nORG:Nordwind Turbines\n"
        b"TITLE:Adviseur\nADR;TYPE=WORK:;;Molenweg 3;Enschede;;7500 AB;Netherlands\n"
        b"END:VCARD\n"
    )
    r = upload(client, data)
    assert r.status_code == 303
    page = client.get(r.headers["location"])
    assert "Company: Nordwind Turbines as Adviseur" in page.text
    assert "the import makes a new place" in page.text
    token_ = r.headers["location"].rsplit("/", 1)[-1]
    r = post(client, f"/import/{token_}/confirm", {"action_0": "create", "company_0": "1"})
    assert r.status_code == 200 and "1 card written" in r.text and "new company" in r.text
    # No space before a comma in the line of the report.
    assert " ," not in r.text and "\n," not in r.text
    assert "new person, new company" in r.text
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT r.role AS role FROM entities e JOIN relations r ON r.object_id = e.id"
            " WHERE r.predicate = 'member_of' AND e.display_name = %s",
            ("Nordwind Turbines",),
        ).fetchone()
    assert row is not None and row["role"] == "adviseur"


def _label_id(world, name: str) -> str:
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT id FROM entities WHERE type = 'label' AND display_name = %s", (name,)
        ).fetchone()
    return str(row["id"])


def _labels_of(world, place_name: str) -> set[str]:
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rows = conn.execute(
            "SELECT l.display_name AS name FROM entities e"
            " JOIN entity_labels el ON el.entity_id = e.id"
            " JOIN entities l ON l.id = el.label_id"
            " WHERE e.type = 'place' AND e.display_name = %s",
            (place_name,),
        ).fetchall()
    return {r["name"] for r in rows}


def test_import_confirm_with_a_chosen_label_makes_the_company_with_the_label(client, world):
    data = b"BEGIN:VCARD\nVERSION:3.0\nFN:Wim de Lange\nORG:De Lange Bouw\nEND:VCARD\n"
    r = upload(client, data)
    assert r.status_code == 303
    token_ = r.headers["location"].rsplit("/", 1)[-1]
    r = post(
        client,
        f"/import/{token_}/confirm",
        {"action_0": "create", "company_0": "1", "labels": _label_id(world, "daycare")},
    )
    assert r.status_code == 200 and "1 card written" in r.text
    # The form gives the label by its ID, and the new company gets it.
    assert _labels_of(world, "De Lange Bouw") == {"daycare"}


def test_import_confirm_add_to_with_a_chosen_label_makes_the_company_and_the_link(client, world):
    data = b"BEGIN:VCARD\nVERSION:3.0\nFN:Jan Vos\nORG:Vos Energie\nEND:VCARD\n"
    r = upload(client, data)
    assert r.status_code == 303
    token_ = r.headers["location"].rsplit("/", 1)[-1]
    r = post(
        client,
        f"/import/{token_}/confirm",
        {"action_0": f"add:{world.ids['jan']}", "company_0": "1",
         "labels": _label_id(world, "daycare")},
    )  # fmt: skip
    assert r.status_code == 200 and "1 card written" in r.text
    assert _labels_of(world, "Vos Energie") == {"daycare"}
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT 1 FROM relations r JOIN entities e ON e.id = r.object_id"
            " WHERE r.predicate = 'member_of' AND r.subject_id = %s"
            " AND e.display_name = %s AND r.end_date IS NULL",
            (world.ids["jan"], "Vos Energie"),
        ).fetchone()
    assert row is not None


# --- the labels on the place, household and project forms --------------------------------


def _project_labels_of(world, project_id: str) -> set[str]:
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rows = conn.execute(
            "SELECT l.display_name AS name FROM entities e"
            " JOIN entity_labels el ON el.entity_id = e.id"
            " JOIN entities l ON l.id = el.label_id"
            " WHERE e.type = 'project' AND e.id = %s",
            (project_id,),
        ).fetchall()
    return {r["name"] for r in rows}


def test_a_new_project_with_a_label_through_the_form(pool, world):
    # The web client of the network bot holds only the label work. The form offers the
    # label, and the project gets it.
    q = network_bot_client(pool)
    r = post(
        q, "/projects/new", {"name": "Web Lighthouse Plan", "labels": _label_id(world, "work")}
    )
    assert r.status_code == 303, r.text
    pid = r.headers["location"].split("?")[0].rsplit("/", 1)[-1]
    assert _project_labels_of(world, pid) == {"work"}
    # The page shows the label, and the edit form shows it checked.
    html = q.get(f"/projects/{pid}").text
    assert "<dt>Labels</dt>" in html and ">work<" in html
    edit = q.get(f"/projects/{pid}/edit").text
    assert f'name="labels" value="{_label_id(world, "work")}" checked' in edit


def test_a_new_household_with_a_label_through_the_form(client, world):
    r = post(
        client,
        "/households/new",
        {
            "street": "Labelestraat 1",
            "city": "Zeist",
            "postal_code": "3700 AA",
            "labels": _label_id(world, "daycare"),
        },
    )
    hid = person_id_from(r)
    # The checked box replaces the default label of the web key (family).
    assert _labels_of(world, "Labelestraat 1, Zeist") == {"daycare"}
    # The page shows the label, and the edit form shows it checked.
    html = client.get(f"/households/{hid}").text
    assert "<dt>Labels</dt>" in html and ">daycare<" in html
    edit = client.get(f"/households/{hid}/edit").text
    assert f'name="labels" value="{_label_id(world, "daycare")}" checked' in edit


def test_a_new_place_without_a_checked_box_gets_the_default_label(pool, world):
    # The network bot holds only work, and work is its default label. The form without a
    # checked box keeps it.
    q = network_bot_client(pool)
    r = post(q, "/places/new", {"name": "Default Label Pier"})
    assert r.status_code == 303, r.text
    assert _labels_of(world, "Default Label Pier") == {"work"}


def test_change_the_labels_of_a_place_through_the_form(client, world):
    # The place gets the default label of the web key (family). The edit form changes it
    # to daycare, and the store writes an audit row with the tool set_labels.
    r = post(client, "/places/new", {"name": "Changing Label Pier"})
    hid = person_id_from(r)
    post(
        client,
        f"/households/{hid}/edit",
        {"name": "Changing Label Pier", "labels": _label_id(world, "daycare")},
    )
    assert _labels_of(world, "Changing Label Pier") == {"daycare"}
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT old_values, new_values FROM audit_log"
            " WHERE target_id = %s AND tool = 'set_labels'",
            (hid,),
        ).fetchone()
    assert row is not None
    assert row["old_values"]["labels"] == ["family"]
    assert row["new_values"]["labels"] == ["daycare"]


def test_a_key_with_the_label_finds_them_and_a_key_without_does_not(pool, world):
    q = network_bot_client(pool)
    r = post(
        q, "/projects/new", {"name": "Beacon Point Project", "labels": _label_id(world, "work")}
    )
    pid = r.headers["location"].split("?")[0].rsplit("/", 1)[-1]
    r = post(q, "/places/new", {"name": "Beacon Point Dock", "labels": _label_id(world, "work")})
    hid = r.headers["location"].split("?")[0].rsplit("/", 1)[-1]
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        work = authenticate(conn, DEV_KEYS["network-bot"])
        ui = authenticate(conn, DEV_KEYS["ui"])
        # The key with only work finds the project and the place.
        found = service.find_project(conn, work, query="Beacon Point Project")
        assert [p["project"]["id"] for p in found] == [pid]
        found = service.find_place(conn, work, query="Beacon Point Dock")
        assert [p["place"]["id"] for p in found] == [hid]
        # The web key without work does not find them.
        assert service.find_project(conn, ui, query="Beacon Point Project") == []
        assert service.find_place(conn, ui, query="Beacon Point Dock") == []


def test_the_form_refuses_a_label_that_the_key_does_not_hold(client, world):
    # The web key holds family and daycare. A form that sends the label work fails, and
    # nothing is written.
    before = count(world, "entities")
    r = post(
        client,
        "/projects/new",
        {"name": "No Such Label Project", "labels": _label_id(world, "work")},
    )
    assert r.status_code == 400 and "No entity with this ID is visible to this key." in r.text
    assert count(world, "entities") == before


def test_the_two_list_pages_filter_by_the_label(pool, client, world):
    q = network_bot_client(pool)
    post(q, "/projects/new", {"name": "Filter Work Project", "labels": _label_id(world, "work")})
    post(q, "/places/new", {"name": "Filter Work Pier", "labels": _label_id(world, "work")})
    # The list of the key with work shows the work entities, and the filter keeps them.
    html = q.get("/projects").text
    assert "Filter Work Project" in html and '<select name="label"' in html
    html = q.get(f"/projects?label={world.ids['label:work']}").text
    assert "Filter Work Project" in html
    html = q.get(f"/households?label={world.ids['label:work']}").text
    assert "Filter Work Pier" in html
    # The web key sees the family places, and the filter hides the work pier.
    html = client.get("/households").text
    assert "Linden Street" in html and "Filter Work Pier" not in html
    html = client.get(f"/households?label={world.ids['label:family']}").text
    assert "Linden Street" in html and "Filter Work Pier" not in html


def _count_set_labels_audit(world, entity_id: str) -> int:
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT count(*) AS n FROM audit_log WHERE target_id = %s AND tool = 'set_labels'",
            (entity_id,),
        ).fetchone()
    return row["n"]


def test_a_refused_label_on_an_edit_changes_nothing(client, world):
    # The web key holds family and daycare. The place gets the default label (family).
    r = post(client, "/places/new", {"name": "Keep Me Pier"})
    hid = person_id_from(r)
    assert _labels_of(world, "Keep Me Pier") == {"family"}
    # An edit that sends the label work, which the key does not hold, gets a 400. The
    # savepoint cancels the name change too, and no audit row is written.
    r = post(
        client,
        f"/households/{hid}/edit",
        {"name": "Renamed Pier", "labels": _label_id(world, "work")},
    )
    assert r.status_code == 400
    assert "Keep Me Pier" in client.get(f"/households/{hid}").text
    assert _labels_of(world, "Keep Me Pier") == {"family"}
    assert _count_set_labels_audit(world, hid) == 0
    # The same for a project edit: the project gets the default label, and the refused
    # label cancels the name change in the project savepoint.
    r = post(client, "/projects/new", {"name": "Keep Me Project"})
    pid = r.headers["location"].split("?")[0].rsplit("/", 1)[-1]
    assert _project_labels_of(world, pid) == {"family"}
    r = post(
        client,
        f"/projects/{pid}/edit",
        {"name": "Renamed Project", "description": "", "status": "active",
         "labels": _label_id(world, "work")},
    )  # fmt: skip
    assert r.status_code == 400
    assert "Keep Me Project" in client.get(f"/projects/{pid}").text
    assert _project_labels_of(world, pid) == {"family"}
    assert _count_set_labels_audit(world, pid) == 0


def test_a_list_filter_with_a_label_the_key_does_not_hold(client, world):
    # The web key does not hold work. The people list first: the three lists must
    # behave the same for a label the key does not hold.
    r_people = client.get(f"/people?label={_label_id(world, 'work')}")
    r_households = client.get(f"/households?label={_label_id(world, 'work')}")
    r_projects = client.get(f"/projects?label={_label_id(world, 'work')}")
    assert r_households.status_code == r_people.status_code
    assert r_projects.status_code == r_people.status_code
    # The answer leaks nothing: no work entity name in a page of the key.
    assert "Harbor Bridge" not in r_households.text
    assert "Harbor Bridge" not in r_projects.text
