"""Step 1 of the GDPR plan (docs/plans/done/gdpr-support-plan.md, part 7): delete, forget,
redact and export a person.

The actions commit, so this module has a database of its own, as test_web.py does. The
web tests run through the web routes; the CLI tests run the real entry point against a
second database, as test_keys.py does.
"""

import datetime as dt
import json
import re

import psycopg
import pytest
from psycopg.rows import dict_row
from starlette.testclient import TestClient

from kenweave import admin_cli, seed, service
from kenweave.db import make_pool
from kenweave.errors import StoreError
from kenweave.merge import merge_person
from kenweave.migrate import migrate
from kenweave.scope import FIELD_GROUPS, authenticate, hash_key
from kenweave.seed import DEV_KEYS
from kenweave.web.app import build_ui_app

from .conftest import World, _fresh_database, login_as, make_key, set_db_settings, web_user

HOST = "127.0.0.1:8090"
ORIGIN = f"http://{HOST}"


@pytest.fixture(scope="module")
def world():
    url = _fresh_database("people_gdpr_test")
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
    app = build_ui_app(pool, hosts=(HOST, "localhost:8090"), **kw)
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    if key is not None:
        login_name, password = web_user(pool, key, _SESSIONS)
        login_as(client, login_name, password, ORIGIN)
    return client


@pytest.fixture(scope="module")
def client(pool):
    # The key of the web app of the seed: the role admin, but the setting is off, so the
    # rights links are not on the person page of this client.
    return make_client(pool)


@pytest.fixture(scope="module")
def admin_key(world):
    """The key of the web client with admin writes: the user of the world holds the
    role admin (migration 0030), every label of the seed, every field group. One
    value for the whole module."""
    value = "ps_gdpr_admin"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        make_key(
            conn,
            "gdpr-admin",
            world.ids["user:owner"],
            access="write",
            key_hash=hash_key(value),
            kind="person",
            default_label_id=world.ids["label:family"],
            fields=sorted(FIELD_GROUPS),
            labels=[
                world.ids[f"label:{lab}"] for lab in ("family", "daycare", "work", "leak-test")
            ],
        )
        conn.commit()
    return value


def token(client: TestClient) -> str:
    html = client.get("/people/new").text
    match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', html)
    assert match
    return match.group(1)


def post(client: TestClient, path: str, data: dict, **kw):
    data = {"csrf_token": token(client), **data}
    return client.post(path, data=data, headers={"Origin": ORIGIN}, **kw)


def make_work_person(world, name: str) -> str:
    """A person with only the label work, for the decision 2 and the delete tests."""
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "INSERT INTO entities (type, display_name, gender, birthday)"
            " VALUES ('person', %s, 'female', %s) RETURNING id",
            (name, dt.date(1990, 4, 1)),
        ).fetchone()
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
            (row["id"], world.ids["label:work"]),
        )
        conn.commit()
    return str(row["id"])


def make_note_about(
    world, person_id: str, text: str, date: dt.date, extra: list[str], label: str = "work"
):
    """A note with the label of `label` that links the person and the entities of `extra`."""
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        nid = conn.execute("INSERT INTO entities (type) VALUES ('note') RETURNING id").fetchone()[
            "id"
        ]
        conn.execute(
            "INSERT INTO notes (entity_id, date, text) VALUES (%s, %s, %s)",
            (nid, date, text),
        )
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
            (nid, world.ids[f"label:{label}"]),
        )
        for entity_id in [person_id, *extra]:
            conn.execute(
                "INSERT INTO note_links (note_id, entity_id) VALUES (%s, %s)", (nid, entity_id)
            )
        conn.commit()
    return str(nid)


def audit_text(world, target_id: str) -> str:
    """The full text of the audit rows about one entity, for the value checks."""
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rows = conn.execute(
            "SELECT tool, action, old_values, new_values FROM audit_log"
            " WHERE (target_type = 'entity' AND target_id = %s::uuid)"
            " OR old_values::text LIKE '%%' || %s || '%%'"
            " OR new_values::text LIKE '%%' || %s || '%%'",
            (target_id, target_id, target_id),
        ).fetchall()
    return json.dumps(
        [(r["tool"], r["action"], r["old_values"], r["new_values"]) for r in rows],
        default=str,
    )


# --- the links on the person page --------------------------------------------------------


def test_the_links_show_for_an_admin_with_admin_writes(pool, monkeypatch, world, admin_key):
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    c = make_client(pool, admin_key)
    # A person in a family graph: forget stands first (decision 2).
    jan = c.get(f"/people/{world.ids['jan']}").text
    assert jan.find("Forget this person") < jan.find("Delete this person")
    assert "Export for an access request" in jan
    # A person with only the label work: delete stands first.
    petra = make_work_person(world, "Petra van der Berg")
    page = c.get(f"/people/{petra}").text
    assert page.find("Delete this person") < page.find("Forget this person")


def test_without_admin_writes_the_actions_do_not_show(client, world):
    page = client.get(f"/people/{world.ids['jan']}").text
    assert "Forget this person" not in page and "Delete this person" not in page
    assert "Export for an access request" not in page
    # The page is there, and the posts are refused with the name of the setting.
    r = post(client, f"/people/{world.ids['jan']}/delete", {})
    assert r.status_code == 403 and "KENWEAVE_UI_ADMIN_WRITES=1" in r.text
    r = post(client, f"/people/{world.ids['jan']}/forget", {"placeholder": "J."})
    assert r.status_code == 403 and "KENWEAVE_UI_ADMIN_WRITES=1" in r.text


def test_a_member_key_gets_403_on_each_new_route(pool, world):
    # The role member gets 403 on each new route, the GET pages and the POST actions.
    c = make_client(pool, DEV_KEYS["family-bot"])
    jan = world.ids["jan"]
    assert c.get(f"/people/{jan}/delete").status_code == 403
    assert c.get(f"/people/{jan}/forget").status_code == 403
    assert c.get(f"/people/{jan}/export").status_code == 403
    for path in (f"/people/{jan}/delete", f"/people/{jan}/forget"):
        r = post(c, path, {})
        assert r.status_code == 403
    assert "role admin" in c.get(f"/people/{jan}/delete").text


# --- forget, through the web -------------------------------------------------------------


def test_forget_a_person_through_the_web(pool, monkeypatch, world, admin_key):
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    c = make_client(pool, admin_key)
    jan = world.ids["jan"]
    # The confirmation page names what goes, and lists the note with the person and
    # another person first: 'Jan met Dana at the summer party.' links jan and dana.
    page = c.get(f"/people/{jan}/forget").text
    assert "Jan met Dana at the summer party" in page
    assert "not undone by the store" in page.lower() or "This is not undone" in page
    assert "database dump" in page
    assert post(c, f"/people/{jan}/forget", {"placeholder": "J. Vos, forgotten"}).status_code == 303

    # The page shows the placeholder name only: no birthday, no channel, no nickname.
    page = c.get(f"/people/{jan}").text
    assert "J. Vos, forgotten" in page
    assert "1980-05-14" not in page
    assert "jan@example.invalid" not in page
    assert "Janneman" not in page
    # The forget link is gone, the delete and the export stay.
    assert "Forget this person" not in page
    assert "Delete this person" in page and "Export for an access request" in page
    # The notes that link the person go, the note that links only dana stays.
    assert "Jan met Dana at the summer party" not in page
    assert "Jan prefers a call after 18:00" not in page
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        note_both_gone = conn.execute(
            "SELECT count(*) AS n FROM notes WHERE text = 'Jan met Dana at the summer party.'"
        ).fetchone()["n"]
        note_gym_stays = conn.execute(
            "SELECT count(*) AS n FROM notes WHERE text = 'Dana is the new trainer at Fit Gym.'"
        ).fetchone()["n"]
    assert note_both_gone == 0 and note_gym_stays == 1
    # The relations stay, without their dates: the spouse link of jan is there, the
    # marriage date of 2012 is gone.
    page = c.get(f"/people/{world.ids['sanne']}").text
    assert "J. Vos, forgotten" in page  # sanne still names the spouse
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT start_date, end_date, source_id FROM relations"
            " WHERE subject_id = %s::uuid AND predicate = 'spouse'",
            (jan,),
        ).fetchone()
    assert row is not None and row["start_date"] is None and row["end_date"] is None
    # No value of the person is left, also not in the audit rows.
    text = audit_text(world, jan)
    assert "Jan Vos" not in text
    assert "1980-05-14" not in text
    assert "jan@example.invalid" not in text
    assert "Janneman" not in text
    # The row of the forget and the row of the redact are there, with no values.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rows = conn.execute(
            "SELECT action, old_values, new_values FROM audit_log WHERE target_id = %s::uuid"
            " AND action IN ('forget', 'redact')",
            (jan,),
        ).fetchall()
    actions = sorted(r["action"] for r in rows)
    assert actions == ["forget", "redact"]
    assert all(r["old_values"] is None for r in rows)
    assert all(r["new_values"] is None or "Vos" not in str(r["new_values"]) for r in rows)


def test_the_graph_answers_keep_their_shape(world):
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, DEV_KEYS["family-bot"])
        assert scope is not None
        jan = world.ids["jan"]
        data = service.get_person(conn, scope, jan, ["relations", "channels", "notes"])
        person = data["person"]
        assert person["name"] == "J. Vos, forgotten"
        assert person["forgotten"] is True
        # The answer keeps its shape: the fields of a person are there, the values are gone.
        assert person["gender"] is None
        assert "birthday" not in person or person["birthday"] is None
        assert person["aliases"] == []
        assert data["channels"] == []
        # The relations stay, without their dates.
        rels = {r["other"]["name"] for r in data["relations"]}
        assert "Noa Vos" in rels
        # The notes that link the person go: jan has no note left.
        assert data.get("notes", []) == []
        # No key can write to the forgotten person.
        with pytest.raises(StoreError) as exc:
            service.update_person(conn, scope, jan, {"name": "Jan Vos again"})
        assert "forgotten" in exc.value.message
        with pytest.raises(StoreError):
            service.add_relation(conn, scope, jan, "parent", world.ids["noa"])
        # The tools give the placeholder name only: the web key and the key of a family
        # bot both see the placeholder.
        cos_bot = authenticate(conn, DEV_KEYS["cos-bot"])
        assert cos_bot is not None
        other = service.get_person(conn, cos_bot, jan)
        assert other["person"]["name"] == "J. Vos, forgotten"
        assert other["person"].get("forgotten") is True


def test_a_note_source_of_the_person_does_not_block_the_forget(pool, monkeypatch, world, admin_key):
    """The relation of the person keeps a note about the person as its source. The note
    goes with the person, and the source has no ON DELETE: the forget sets the source to
    NULL before the note goes, so the forget succeeds and the relation stays."""
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    c = make_client(pool, admin_key)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, admin_key)
        assert scope is not None
        fenna = service.create_person(conn, scope, name="Fenna Kok", gender="female")["person"][
            "id"
        ]
    note_id = make_note_about(
        world, fenna, "Fenna met the client at the harbor office.", dt.date(2026, 8, 2), []
    )
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, admin_key)
        assert scope is not None
        # The relation of the person, with the note about the person as its source.
        service.add_relation(conn, scope, fenna, "knows", world.ids["sanne"], source_id=note_id)
    assert (
        post(c, f"/people/{fenna}/forget", {"placeholder": "F. Kok, forgotten"}).status_code == 303
    )
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rel = conn.execute(
            "SELECT source_id FROM relations"
            " WHERE (subject_id = %s OR object_id = %s) AND predicate = 'knows'",
            (fenna, fenna),
        ).fetchone()
        notes = conn.execute(
            "SELECT count(*) AS n FROM notes"
            " WHERE text = 'Fenna met the client at the harbor office.'"
        ).fetchone()["n"]
    # The relation stays, without its source. The note goes.
    assert rel is not None and rel["source_id"] is None
    assert notes == 0


# --- delete, through the web -------------------------------------------------------------


def test_delete_a_person_through_the_web(pool, monkeypatch, world, admin_key):
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    c = make_client(pool, admin_key)
    petra = make_work_person(world, "Femke Jansen")
    # A note with the person and another person: it goes, and the confirmation page
    # lists it.
    make_note_about(
        world,
        petra,
        "Femke started at the harbor project.",
        dt.date(2026, 9, 1),
        [world.ids["jan"]],
    )
    page = c.get(f"/people/{petra}/delete").text
    assert "Femke started at the harbor project" in page
    assert "This is not undone" in page and "database dump" in page
    # A person with only the label work: delete is the default, so no note about the
    # default. The forget page of the same person says the default is delete.
    assert "default for this person" not in page
    forget_page = c.get(f"/people/{petra}/forget").text
    assert "The default for this person is delete" in forget_page
    assert post(c, f"/people/{petra}/delete", {}).status_code == 303
    # The person page is gone, and a hidden ID gives the same answer as an unknown ID.
    missing = c.get("/people/00000000-0000-0000-0000-000000000000")
    assert c.get(f"/people/{petra}").status_code == missing.status_code
    # No row names the person, except the audit row of the delete.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        gone = conn.execute("SELECT id FROM entities WHERE id = %s", (petra,)).fetchone()
        by_name = conn.execute(
            "SELECT count(*) AS n FROM entities WHERE display_name = %s", ("Femke Jansen",)
        ).fetchone()["n"]
        relations = conn.execute(
            "SELECT count(*) AS n FROM relations WHERE subject_id = %s OR object_id = %s"
            " OR source_id = %s",
            (petra, petra, petra),
        ).fetchone()["n"]
    assert gone is None and by_name == 0 and relations == 0
    # No audit row holds a value of the person: the row of the delete holds the counts
    # only, and the redact blanked the older rows.
    text = audit_text(world, petra)
    assert "Femke Jansen" not in text
    # The note with the person and another person goes.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        notes = conn.execute(
            "SELECT count(*) AS n FROM notes WHERE text = 'Femke started at the harbor project.'"
        ).fetchone()["n"]
    assert notes == 0
    # The other end of the note is unharmed.
    assert c.get(f"/people/{world.ids['jan']}").status_code == 200


def test_a_note_source_between_other_people_does_not_block_the_delete(
    pool, monkeypatch, world, admin_key
):
    """A relation between two other people keeps a note about the person as its source.
    The note goes with the person, and the source has no ON DELETE: the delete sets the
    source to NULL before the note goes, so the delete succeeds and the relation stays."""
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    c = make_client(pool, admin_key)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, admin_key)
        assert scope is not None
        fenna = service.create_person(conn, scope, name="Fenna de Groot")["person"]["id"]
        klaas = service.create_person(conn, scope, name="Klaas van Dijk")["person"]["id"]
        lotte = service.create_person(conn, scope, name="Lotte Bakker")["person"]["id"]
    note_id = make_note_about(
        world, fenna, "Fenna saw the two at the office.", dt.date(2026, 8, 3), []
    )
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, admin_key)
        assert scope is not None
        # The relation between the two other people, with the note as its source.
        service.add_relation(conn, scope, klaas, "knows", lotte, source_id=note_id)
    assert post(c, f"/people/{fenna}/delete", {}).status_code == 303
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rel = conn.execute(
            "SELECT source_id FROM relations"
            " WHERE subject_id = %s AND object_id = %s AND predicate = 'knows'",
            (klaas, lotte),
        ).fetchone()
        notes = conn.execute(
            "SELECT count(*) AS n FROM notes WHERE text = 'Fenna saw the two at the office.'"
        ).fetchone()["n"]
    # The relation stays, without its source. The note goes.
    assert rel is not None and rel["source_id"] is None
    assert notes == 0


def test_the_delete_holds_no_value_of_the_person(world, admin_key):
    """After a delete, no audit row holds a value of the person: the row of the delete
    holds the counts only. The name, an alias, a channel value and a property value go
    with the person, and none of them is in the log after the call."""
    values = ("Wibe de Boer", "Wib", "wibe@example.invalid", "The harbor office")
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, admin_key)
        assert scope is not None
        wibe = service.create_person(conn, scope, name="Wibe de Boer", gender="male")["person"][
            "id"
        ]
        service.set_aliases(
            conn, scope, wibe, [{"name": "Wib", "language": "nl", "kind": "nickname"}]
        )
        service.set_channels(conn, scope, wibe, [{"kind": "mail", "value": "wibe@example.invalid"}])
        service.update_person(conn, scope, wibe, {"description": "The harbor office"})
    # The values are in the log before the delete, so the check below is not empty.
    text = audit_text(world, wibe)
    for value in values:
        assert value in text
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, admin_key)
        assert scope is not None
        service.delete_person(conn, scope, wibe)
    text = audit_text(world, wibe)
    for value in values:
        assert value not in text


def test_the_forget_clears_the_name_parts(world, admin_key):
    """The forget sets the three columns to null, as it sets the name. The redact leaves no
    part value in the audit, as the name."""
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, admin_key)
        assert scope is not None
        person = service.set_person(
            conn,
            scope,
            name="Test Person",
            given_name="Test",
            middle_name="Middle",
            family_name="Person",
        )["person"]
        pid = person["id"]
        service.forget_person(conn, scope, pid, "Een Persoon")
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT display_name, given_name, middle_name, family_name FROM entities WHERE id = %s",
            (pid,),
        ).fetchone()
        # The name takes the placeholder. The parts are null, as the name is gone.
        assert (row["display_name"], row["given_name"], row["middle_name"], row["family_name"]) == (
            "Een Persoon",
            None,
            None,
            None,
        )
    # The part values are in the log before the redact, and gone after it.
    text = audit_text(world, pid)
    for value in ("Test", "Middle", "Person"):
        assert value not in text


def test_the_delete_holds_no_value_of_the_name_parts(world, admin_key):
    """After a delete, the audit holds no part value, as no name: the row of the delete
    holds the counts only."""
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, admin_key)
        assert scope is not None
        pid = service.set_person(
            conn, scope, name="Gone Person", given_name="Gone", family_name="Person"
        )["person"]["id"]
    # The values are in the log before the delete, so the check below is not empty.
    text = audit_text(world, pid)
    assert "Gone" in text and "Person" in text
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, admin_key)
        assert scope is not None
        service.delete_person(conn, scope, pid)
    text = audit_text(world, pid)
    for value in ("Gone", "Person"):
        assert value not in text


def test_the_operator_note_rows_hold_the_label_ids(world, admin_key):
    """Step 1, A: the operator rows of `people delete --yes` and `people forget --yes`
    hold the label IDs, not the names. An operator row has no user, and a label name
    resolves inside the user of the row; the IDs never clash between two users. A
    scoped row keeps the names, as before."""
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, admin_key)
        assert scope is not None
        first = service.create_person(conn, scope, name="First Holder")["person"]["id"]
        second = service.create_person(conn, scope, name="Second Holder")["person"]["id"]
        note_one = service.add_note(
            conn, scope, "A note of the first.", linked_ids=[first], audience="family"
        )["note"]["id"]
        note_two = service.add_note(
            conn, scope, "A note of the second.", linked_ids=[second], audience="family"
        )["note"]["id"]
        # The operator row of a note delete: the label ID, not the name. The scoped
        # row of a note delete: the name, as before.
        service._note_delete_rows(conn, None, [note_one])
        service._note_delete_rows(conn, scope, [note_two])
        rows = conn.execute(
            "SELECT key_id, user_id, old_values FROM audit_log WHERE tool = 'delete_note'"
            " AND target_id = ANY(%s::uuid[])"
            " ORDER BY id",
            ([note_one, note_two],),
        ).fetchall()
    assert len(rows) == 2
    operator, scoped = rows
    assert operator["key_id"] is None and operator["user_id"] is None
    assert operator["old_values"]["labels"] == [str(world.ids["label:family"])]
    assert scoped["old_values"]["labels"] == ["family"]


def test_the_label_ids_read_ids_and_names(world):
    """`_label_ids` reads both: the IDs pass through, and the names resolve in the
    store. A row without a user keeps the global lookup (step 1, A)."""
    from kenweave import audit_values

    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        got = audit_values._label_ids(conn, [str(world.ids["label:family"]), "daycare"])
    assert got == [str(world.ids["label:family"]), str(world.ids["label:daycare"])]


# --- export, through the web -------------------------------------------------------------


def test_the_export_for_a_scoped_key(pool, monkeypatch, world):
    """The file holds only what the web key sees. The leak rule, the note rule and the
    field groups hold: each check is commented below."""
    # A scoped web key: the user of the world holds the role admin (migration
    # 0030), the label family only, and the field groups relations and notes only.
    # It sees jan, not dana (daycare) and not the project (work).
    value = "ps_gdpr_scoped"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        make_key(
            conn,
            "gdpr-scoped",
            world.ids["user:owner"],
            access="write",
            key_hash=hash_key(value),
            kind="person",
            default_label_id=world.ids["label:family"],
            fields=["relations", "notes"],
            labels=[world.ids["label:family"]],
        )
        conn.commit()
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    c = make_client(pool, value)
    jan = world.ids["jan"]
    # A note that links jan and dana: the key holds the label of the note, but dana is
    # hidden, so the note rule hides the note from the key and from the file.
    make_note_about(
        world,
        jan,
        "The scoped note text.",
        dt.date(2026, 10, 3),
        [world.ids["dana"]],
        label="family",
    )
    r = c.get(f"/people/{jan}/export")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    assert "forgotten.json" in r.headers.get("content-disposition", "")
    data = json.loads(r.text)
    # The person holds the placeholder name only: the field groups gender and birthday
    # are not in the scope, so the keys are not in the file (no hidden field group).
    assert data["person"]["name"] == "J. Vos, forgotten"
    assert data["person"]["forgotten"] is True
    assert "gender" not in data["person"] and "birthday" not in data["person"]
    # No hidden person: dana is not in the scope, so no value, no name and no ID of
    # dana is in the file.
    blob = json.dumps(data)
    assert "Dana" not in blob
    assert world.ids["dana"] not in blob
    # No hidden note: the note that links jan and dana is hidden, because dana is hidden,
    # as the note rule says.
    assert "The scoped note text." not in blob
    # The relations hold the ends of the scope only: sanne is in, the project is out,
    # because the project is visible through the label work only.
    rel_names = {r["other"]["name"] for r in data["relations"]}
    assert "Sanne Mulder" in rel_names
    assert "Harbor Bridge" not in json.dumps(data["relations"])
    # The audit rows about the person are in the file, with no value of the person:
    # the forget and the redact wrote no values, and the older rows are blank.
    assert [a["action"] for a in data["audit"]] in (["forget", "redact"], ["redact", "forget"])
    for a in data["audit"]:
        assert "Jan Vos" not in json.dumps(a)


def test_the_export_of_a_hidden_person_gives_not_found(pool, monkeypatch, world):
    # A key that does not see the person gets the same answer as for an unknown ID.
    value = "ps_gdpr_nosee"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        make_key(
            conn,
            "gdpr-nosee",
            world.ids["user:owner"],
            access="read",
            key_hash=hash_key(value),
            kind="person",
            fields=["relations"],
            labels=[world.ids["label:daycare"]],
        )
        conn.commit()
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    c = make_client(pool, value)
    # jan is in the family label only: this key sees no jan.
    missing = c.get("/people/00000000-0000-0000-0000-000000000000")
    got = c.get(f"/people/{world.ids['jan']}/export")
    assert got.status_code == missing.status_code


def test_the_export_holds_no_data_of_other_people(pool, monkeypatch, world, admin_key):
    """GDPR article 15(4): the audit part of the file holds no value of another person.
    The person has a relation with another person and a merge with another person."""
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    c = make_client(pool, admin_key)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = authenticate(conn, admin_key)
        assert scope is not None
        wies = service.create_person(conn, scope, name="Wies de Boer", gender="male")["person"][
            "id"
        ]
        freek = service.create_person(conn, scope, name="Freek Bakker", gender="male")["person"][
            "id"
        ]
        ties = service.create_person(conn, scope, name="Ties van den Berg", gender="male")[
            "person"
        ]["id"]
        service.add_relation(conn, scope, wies, "knows", freek)
        merge_person(conn, scope, wies, ties)
    r = c.get(f"/people/{wies}/export")
    assert r.status_code == 200
    data = json.loads(r.text)
    audit_blob = json.dumps(data["audit"])
    # No value of the other end of the relation in the audit part: the relation row gives
    # the time, the key, the tool, the action and the target type only, with no values and
    # no target ID.
    assert "Freek Bakker" not in audit_blob
    assert freek not in audit_blob
    # No value of the merged person in the audit part: the merge rows give the metadata
    # only, and the row of the person gives no ID and no nickname of the merged person.
    assert "Ties van den Berg" not in audit_blob
    assert ties not in audit_blob
    # The row of the person keeps its values: the create row holds the name.
    assert "Wies de Boer" in audit_blob
    # The relation entry in the relations part gives only the name of the other end.
    rels = {r["other"]["name"] for r in data["relations"]}
    assert "Freek Bakker" in rels
    for r in data["relations"]:
        assert set(r["other"].keys()) == {"name"}


# --- the CLI of the operator -------------------------------------------------------------


@pytest.fixture(scope="module")
def cli_world():
    """A database of its own for the CLI: the commands commit."""
    url = _fresh_database("people_gdpr_cli_test")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        ids = seed.load(conn)
    return World(url, ids)


@pytest.fixture(scope="module")
def cli_cli_world(cli_world):
    """Set the environment of the CLI for the module. A module-scoped fixture cannot use
    the function-scoped `monkeypatch`, so it keeps its own patch and undoes it."""
    from _pytest.monkeypatch import MonkeyPatch

    mp = MonkeyPatch()
    set_db_settings(mp, cli_world)
    yield cli_world
    mp.undo()


@pytest.fixture(scope="module")
def cli_person(cli_world):
    return make_work_person(cli_world, "Greta de Vries")


def test_the_cli_delete_without_yes_does_nothing(cli_cli_world, cli_person, capsys):
    code = admin_cli.run(["people", "delete", "--id", cli_person])
    out = capsys.readouterr()
    assert code == 2 and "--yes" in out.err
    with psycopg.connect(cli_cli_world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT display_name FROM entities WHERE id = %s", (cli_person,)
        ).fetchone()
    assert row["display_name"] == "Greta de Vries"


def test_the_cli_forget_and_export(cli_cli_world, cli_person, capsys):
    code = admin_cli.run(
        ["people", "forget", "--id", cli_person, "--name", "G. de Vries, forgotten", "--yes"]
    )
    assert code == 0 and "forgotten" in capsys.readouterr().out
    with psycopg.connect(cli_cli_world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT display_name, gender, birthday, properties, forgotten FROM entities"
            " WHERE id = %s",
            (cli_person,),
        ).fetchone()
        names = conn.execute(
            "SELECT count(*) AS n FROM names WHERE entity_id = %s", (cli_person,)
        ).fetchone()["n"]
        channels = conn.execute(
            "SELECT count(*) AS n FROM channels WHERE entity_id = %s", (cli_person,)
        ).fetchone()["n"]
    assert row["display_name"] == "G. de Vries, forgotten"
    assert row["forgotten"] is True and row["gender"] is None and row["birthday"] is None
    assert row["properties"] == {} and names == 0 and channels == 0
    # The export of the operator holds the person and the audit rows of the actions.
    code = admin_cli.run(["people", "export", "--id", cli_person])
    data = json.loads(capsys.readouterr().out)
    assert code == 0 and data["person"]["name"] == "G. de Vries, forgotten"
    assert data["person"]["forgotten"] is True
    actions = {a["action"] for a in data["audit"]}
    assert "forget" in actions and "redact" in actions


def test_the_cli_delete_blanks_the_rows(cli_cli_world, cli_person, capsys):
    code = admin_cli.run(["people", "delete", "--id", cli_person, "--yes"])
    assert code == 0 and "deleted" in capsys.readouterr().out
    with psycopg.connect(cli_cli_world.conninfo, row_factory=dict_row) as conn:
        gone = conn.execute("SELECT id FROM entities WHERE id = %s", (cli_person,)).fetchone()
        rows = conn.execute(
            "SELECT tool, action, old_values, new_values FROM audit_log"
            " WHERE (target_type = 'entity' AND target_id = %s::uuid)"
            " OR old_values::text LIKE '%%' || %s || '%%'"
            " OR new_values::text LIKE '%%' || %s || '%%'",
            (cli_person, cli_person, cli_person),
        ).fetchall()
    assert gone is None
    text = json.dumps(
        [(r["tool"], r["action"], r["old_values"], r["new_values"]) for r in rows], default=str
    )
    # No row names the person, also not the audit row of the delete: the forget blanked
    # the rows of the person, and the row of the delete holds the counts only.
    assert "Greta de Vries" not in text
    assert "G. de Vries, forgotten" not in text
    delete_rows = [r for r in rows if r["tool"] == "delete_person" and r["action"] == "delete"]
    assert len(delete_rows) == 1
    for r in rows:
        assert r["old_values"] is None or "Greta de Vries" not in str(r["old_values"])
