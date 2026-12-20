"""The empty states of the web app (step 2 of the help plan).

The tests run through the web routes, as the plan says ("Each empty state
shows when its list is empty, through the web route). The world holds the
seed and three test users: a write user, a read user and an admin with no
label. The write user holds a private label that holds no row, so every list
of the two users is empty while the store holds the seed rows in other labels
(the leak test of point 3). The
tests cover: the seven rows of the table of part 2, the page of a label and
the vCard export (the answer 3 of 2026-12-18), the filter cases (point 1),
the read user (point 2), the words "you can see" in no empty state (the
answer of 2026-12-18), the lists with rows, and the empty states when the
card is off (the plan, part 1).
"""

import datetime as dt
import re

import psycopg
import pytest
from psycopg.rows import dict_row
from starlette.testclient import TestClient

from kenweave import admin_cli, login, seed, service, users
from kenweave.db import make_pool
from kenweave.migrate import migrate
from kenweave.scope import FIELD_GROUPS, Scope
from kenweave.web.app import build_ui_app

from .conftest import World, _fresh_database, login_as, set_db_settings

HOST = "127.0.0.1:8096"
ORIGIN = f"http://{HOST}"

# The rows that the test of the lists with rows makes. The tests of a module
# run in the order of the file, so the rows stay out of the tests before it.
SUGGESTION_TEXT = "Empty state test suggestion."
NOTE_TEXT = "Empty state test follow-up."

# The names of the seed rows: the store holds them in other labels, and the
# empty states name none of them (point 3 of the plan).
SEED_NAMES = ("Daan Vos", "Harbor Bridge", "Linden Street 4")


@pytest.fixture(scope="module")
def world():
    url = _fresh_database("people_empty_states_test")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        ids = seed.load(conn)
        # The empty label holds no row. The seed gives every label a
        # label_access row of the owner, so the two users below adopt the
        # empty label or no label at all, and their web keys get the shape
        # of users.make_web_key.
        row = conn.execute(
            "INSERT INTO entities (type, display_name, gender, birthday, properties)"
            " VALUES ('label', 'empty-states', NULL, NULL, '{}'::jsonb) RETURNING id"
        ).fetchone()
        ids["label:empty"] = str(row["id"])
        # The seed project holds no label (the seed tests the leak rule), so
        # the world grants the family label to it: the admin sees the project,
        # as the test of the lists with rows needs a row on /projects.
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
            (ids["project_harbor"], ids["label:family"]),
        )
        # The write user goes first: it adopts the empty label, the one label
        # without a label_access row, and its web key gets the write access,
        # the empty label and the default label of the check of 0001. The read
        # user and the admin go after: they adopt no label, and their web keys
        # get the read access with no label. The admin holds no due item, so
        # its review list is empty: the seed gives the owner review items.
        for name, role in (
            ("empty-write", "member"),
            ("empty-read", "member"),
            ("empty-admin", "admin"),
        ):
            user_id = users.add_user(conn, login=name, full_name="Empty State Test", role=role)
            conn.execute(
                "UPDATE users SET password_hash = %s WHERE id = %s",
                (login.hash_password(seed.DEV_PASSWORD), user_id),
            )
            ids[f"user:{name}"] = user_id
        conn.commit()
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


def client_for(pool, login_name):
    app = build_ui_app(pool, hosts=(HOST, "localhost:8096"))
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    login_as(client, login_name, seed.DEV_PASSWORD, ORIGIN)
    return client


def write_client(pool):
    """The test user with the write web key and the empty label."""
    return client_for(pool, "empty-write")


def read_client(pool):
    """The test user with the read web key and the empty label."""
    return client_for(pool, "empty-read")


def admin_client(pool):
    """The seed user `owner`, the admin of the install."""
    return client_for(pool, "owner")


def empty_admin_client(pool):
    """The test admin with no label: the seed gives the owner review items,
    and this admin holds none, because the due list binds to the labels."""
    return client_for(pool, "empty-admin")


CLIENTS = {
    "write": write_client,
    "read": read_client,
    "admin": admin_client,
    "empty-admin": empty_admin_client,
}


def empty_state(html, path):
    """The block of the empty state of a page. The tests read the block and
    not the whole page: the leak rule and the words of point 3 hold for the
    block, and the page holds other texts (the card, for one)."""
    found = re.search(r'<div class="card empty-state">(.*?)</div>', html, re.S)
    assert found, f"no empty state on {path}"
    return found.group(1)


# --- the empty states of the pages ----------------------------------------------------------------


# One case for each row of the table of part 2, plus the page of a label and
# the vCard export (the answer 3 of 2026-12-18). The fields of a case: the
# client, the path, the sentence, the actions of the block and the muted text
# of today that stays gone. The placeholder {empty} holds the empty label.
TABLE_ROWS = (
    (
        "write",
        "/",
        "Add the first person, or import your contacts.",
        ("/people/new", "/import"),
        "No people found.",
    ),
    (
        "write",
        "/?q=zzz-none",
        "No person has this name or alias. Try a part of the name.",
        ('<a href="/">Show all people</a>',),
        "No people found.",
    ),
    (
        "write",
        "/households",
        "Add a household for a family, or a place such as a school.",
        ("/households/new", "/places/new"),
        "No households yet.",
    ),
    (
        "write",
        "/projects",
        "Add a project to link the people who work on it.",
        ("/projects/new",),
        "No projects yet.",
    ),
    ("write", "/suggestions", "No open suggestions.", (), None),
    ("empty-admin", "/review", "Nothing is due.", (), None),
    ("write", "/keys", "Make a key to connect a bot.", ("#make-a-key",), "You have no keys yet."),
    ("write", "/labels/{empty}", "This label holds no entities.", (), "No entities."),
    (
        "write",
        "/vcard",
        "Add the first person, or import your contacts.",
        ("/people/new", "/import"),
        "No people found.",
    ),
)


@pytest.mark.parametrize(
    "client_kind,path,sentence,actions,gone",
    TABLE_ROWS,
    ids=[
        "people",
        "people-q",
        "households",
        "projects",
        "suggestions",
        "review",
        "keys",
        "label-page",
        "export",
    ],
)
def test_the_empty_states_show_through_the_web_routes(
    pool, world, client_kind, path, sentence, actions, gone
):
    # The test list of the plan: each empty state shows when its list is
    # empty, through the web route.
    path = path.replace("{empty}", world.ids["label:empty"])
    client = CLIENTS[client_kind](pool)
    html = client.get(path).text
    block = empty_state(html, path)
    assert sentence in block, path
    for action in actions:
        assert action in block, (path, action)
    if gone:
        assert gone not in html, path


# --- the filter cases ----------------------------------------------------------------------------


# Point 1 of the plan and the answer of 2026-12-18: the name search, the
# label alone and the two filters together show their own text. The show-all
# link is plain and holds no query (point 5). The fields of a case: the path,
# the sentence and the show-all link of the block.
FILTER_CASES = (
    (
        "/?q=zzz-none",
        "No person has this name or alias. Try a part of the name.",
        '<a href="/">Show all people</a>',
    ),
    (
        "/?label={empty}",
        "No person holds this label. Try a different label.",
        '<a href="/">Show all people</a>',
    ),
    (
        "/?q=zzz-none&label={empty}",
        "No person has this name and this label. Try a part of the name or a different label.",
        '<a href="/">Show all people</a>',
    ),
    (
        "/households?q=zzz-none",
        "No household or place has this name. Try a part of the name.",
        '<a href="/households">Show all households and places</a>',
    ),
    (
        "/households?label={empty}",
        "No household or place holds this label. Try a different label.",
        '<a href="/households">Show all households and places</a>',
    ),
    (
        "/households?q=zzz-none&label={empty}",
        "No household or place has this name and this label. "
        "Try a part of the name or a different label.",
        '<a href="/households">Show all households and places</a>',
    ),
    (
        "/projects?label={empty}",
        "No project holds this label. Try a different label.",
        '<a href="/projects">Show all projects</a>',
    ),
    (
        "/vcard?q=zzz-none",
        "No person has this name or alias. Try a part of the name.",
        '<a href="/vcard">Show all people</a>',
    ),
    (
        "/vcard?label={empty}",
        "No person holds this label. Try a different label.",
        '<a href="/vcard">Show all people</a>',
    ),
    (
        "/vcard?q=zzz-none&label={empty}",
        "No person has this name and this label. Try a part of the name or a different label.",
        '<a href="/vcard">Show all people</a>',
    ),
)


def test_the_filter_cases_show_their_own_text(pool, world):
    client = write_client(pool)
    for path, sentence, show_all in FILTER_CASES:
        path = path.replace("{empty}", world.ids["label:empty"])
        html = client.get(path).text
        block = empty_state(html, path)
        assert sentence in block, path
        assert show_all in block, path


# --- the user with read access -------------------------------------------------------------------


def test_a_read_user_sees_no_write_action_in_an_empty_state(pool):
    # Point 2 of the plan: a user with read access sees no write action. The
    # top links of the pages hold the gate of can_write too, so the write
    # hrefs stay out of the whole page.
    client = read_client(pool)
    cases = (
        ("/", "Your labels hold no people.", ("/people/new", "/import")),
        (
            "/households",
            "Your labels hold no households or places.",
            ("/households/new", "/places/new"),
        ),
        ("/projects", "Your labels hold no projects.", ("/projects/new",)),
        ("/vcard", "Your labels hold no people.", ("/people/new", "/import")),
    )
    for path, sentence, write_hrefs in cases:
        html = client.get(path).text
        block = empty_state(html, path)
        assert sentence in block, path
        assert "empty-state-actions" not in block, path
        for href in write_hrefs:
            # The exact href: a guide address holds the word of a write page
            # (for example /help/import-and-export holds /import), and the
            # link of a card is no write action.
            assert f'href="{href}"' not in html, (path, href)


# --- the leak rule -------------------------------------------------------------------------------


def test_the_empty_state_holds_no_data_of_the_store(pool, world):
    # Point 3 of the plan and the answer of 2026-12-18: an empty state never
    # tells that the store holds rows that the user cannot see, and it holds
    # the words "you can see" never. The words hold in the block of the empty
    # state only: the card of the People page says "you can see" as a right.
    admin = admin_client(pool)
    # The store holds the rows in other labels: the admin sees the seed.
    assert "Daan Vos" in admin.get("/").text
    assert "Linden Street 4" in admin.get("/households").text
    assert "Harbor Bridge" in admin.get("/projects").text
    write = write_client(pool)
    cases = (
        ("/", "Add the first person, or import your contacts."),
        ("/households", "Add a household for a family, or a place such as a school."),
        ("/projects", "Add a project to link the people who work on it."),
        ("/suggestions", "No open suggestions."),
        ("/keys", "Make a key to connect a bot."),
        ("/vcard", "Add the first person, or import your contacts."),
        (f"/labels/{world.ids['label:empty']}", "This label holds no entities."),
    )
    for path, sentence in cases:
        html = write.get(path).text
        block = empty_state(html, path)
        assert sentence in block, path
        assert "you can see" not in block, path
        for name in SEED_NAMES:
            assert name not in block, (path, name)
        assert "The store holds" not in block, path
    # The read text is scope-bound, and the block holds no link at all.
    html = read_client(pool).get("/").text
    block = empty_state(html, "/")
    assert "Your labels hold no people." in block
    assert "<a" not in block


# --- the lists with rows -------------------------------------------------------------------------


def test_a_list_with_rows_shows_no_empty_state(pool, world):
    # The test list of the plan: a list with rows shows no empty state. The
    # seed holds rows for the admin on the first four pages; the test makes
    # one suggestion and one due follow-up for the other two.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        key_id = str(
            conn.execute(
                "SELECT id FROM keys WHERE user_id = %s AND is_web_key",
                (world.ids["user:owner"],),
            ).fetchone()["id"]
        )
        conn.execute(
            "INSERT INTO proposals (kind, suggestion_type, text, label_id, created_by)"
            " VALUES ('suggestion', 'data_correction', %s, %s, %s)",
            (SUGGESTION_TEXT, world.ids["label:family"], key_id),
        )
        owner_scope = Scope(
            key_id=key_id,
            name="web",
            can_write=True,
            default_label_id=world.ids["label:family"],
            label_ids=(world.ids["label:family"],),
            fields=frozenset(FIELD_GROUPS),
            role="admin",
            kind="person",
            user_id=world.ids["user:owner"],
        )
        yesterday = dt.date.today() - dt.timedelta(days=1)
        service.add_note(
            conn,
            owner_scope,
            NOTE_TEXT,
            date=yesterday,
            due=yesterday,
            linked_ids=[world.ids["daan"]],
        )
        conn.commit()
    client = admin_client(pool)
    for path in ("/", "/households", "/projects", "/keys", "/suggestions", "/review"):
        html = client.get(path).text
        assert "empty-state" not in html, path


# --- the page after the last page ------------------------------------------------------------


def test_a_page_after_the_last_page_shows_no_empty_state(pool, world):
    # The review of PR 198: a page after the last page holds no row, but the
    # store holds rows. The empty state of an empty store would be wrong
    # there. The count row stays. The pager keeps its own gate (pages > 1),
    # and this seed fits in one page.
    admin = admin_client(pool)
    for path in ("/?page=99", "/vcard?page=99"):
        html = admin.get(path).text
        assert "empty-state" not in html, path
        assert "people</p>" in html, path


def test_the_export_buttons_hide_when_no_person_matches(pool, world):
    # The nit of the review of PR 198: the two export buttons show with no
    # person. They hide when total is 0. The admin sees the seed people, so
    # the buttons stay on its page.
    write = write_client(pool)
    html = write.get("/vcard").text
    assert "Export the checked people" not in html
    assert "Export all matches" not in html
    html = admin_client(pool).get("/vcard").text
    assert "Export the checked people" in html
    assert "Export all matches" in html


# --- the card off --------------------------------------------------------------------------------


def test_the_empty_states_stay_when_the_card_is_off(pool, world, monkeypatch):
    # The plan, part 1 ("When the card is off"): the empty states stay when
    # the install turns the card off. The CLI gives the result of the page.
    set_db_settings(monkeypatch, world)
    code = admin_cli.run(["settings", "set", "page_card", "off"])
    assert code == 0
    html = write_client(pool).get("/").text
    assert "empty-state" in html
    assert "has-card" not in html
    assert 'class="page"' in html
