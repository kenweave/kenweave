"""The notes_count of get_place and get_project, as get_person has it (plan part 2).

A note counts only if the key holds a label of the note and the key sees every entity the
note links. A key without the field group notes gets no count at all.
"""

import uuid

from kenweave import service
from kenweave.errors import StoreError


def _hidden_person(conn, name: str) -> str:
    """A person with a label that no dev key holds. The ui key gets the label, so it can
    link the person in a note and be the only key that sees the note."""
    label_id = conn.execute(
        "INSERT INTO entities (type, display_name) VALUES ('label', %s) RETURNING id",
        (f"test-hidden-{uuid.uuid4().hex[:8]}",),
    ).fetchone()["id"]
    # The label is a private label of the user of the ui key, as the store makes it,
    # so the guard on key_labels (migration 0032) accepts the link.
    ui_user = conn.execute("SELECT user_id FROM keys WHERE name = 'ui'").fetchone()["user_id"]
    conn.execute(
        "INSERT INTO label_access (label_id, kind, owner_id) VALUES (%s, 'private', %s)",
        (label_id, ui_user),
    )
    person_id = conn.execute(
        "INSERT INTO entities (type, display_name) VALUES ('person', %s) RETURNING id",
        (name,),
    ).fetchone()["id"]
    conn.execute(
        "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)", (person_id, label_id)
    )
    ui_key = conn.execute("SELECT id FROM keys WHERE name = 'ui'").fetchone()["id"]
    conn.execute("INSERT INTO key_labels (key_id, label_id) VALUES (%s, %s)", (ui_key, label_id))
    return str(person_id)


def test_a_place_counts_only_the_notes_the_key_may_read(conn, scope_of):
    family_bot = scope_of("family-bot")
    place = service.create_household(
        conn,
        family_bot,
        name="Test House 1",
        address={"street": "Testweg 1", "city": "Teststad", "country": "Netherlands"},
    )["place"]["id"]
    person = service.create_person(conn, family_bot, name="Tess N1")["person"]["id"]
    service.add_note(conn, family_bot, "A note about the house.", linked_ids=[place])
    service.add_note(
        conn, family_bot, "A note about the house and the person.", linked_ids=[place, person]
    )
    assert service.get_place(conn, family_bot, place)["notes_count"] == 2

    # A note about the house that a person the key cannot see does not count. The note
    # has the family label, which family_bot holds, so only the hidden person keeps it out.
    hidden = _hidden_person(conn, "Hugo H1")
    ui = scope_of("ui")
    service.add_note(conn, ui, "A note the family-bot key cannot read.", linked_ids=[place, hidden])
    assert service.get_place(conn, family_bot, place)["notes_count"] == 2
    # The ui key sees the person, so the note counts for it.
    assert service.get_place(conn, ui, place)["notes_count"] == 3


def test_a_note_without_a_label_of_the_key_does_not_count(conn, scope_of, custom_scope):
    family_bot = scope_of("family-bot")
    place = service.create_household(
        conn,
        family_bot,
        name="Test House 2",
        address={"street": "Testweg 2", "city": "Teststad", "country": "Netherlands"},
    )["place"]["id"]
    # The key of the custom scope holds no label the family_bot key holds, and the other way.
    other = custom_scope({"ph": place}, ["ph"], fields=("relations", "notes"), write=True)
    service.add_note(conn, other, "A note the family-bot key cannot read.", linked_ids=[place])
    assert service.get_place(conn, family_bot, place)["notes_count"] == 0
    assert service.get_place(conn, other, place)["notes_count"] == 1


def test_a_key_without_the_field_group_gets_no_count(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    reader = scope_of("reader")
    place = service.create_household(
        conn,
        family_bot,
        name="Test House 3",
        labels=[ids["label:daycare"]],
        address={"street": "Testweg 3", "city": "Teststad", "country": "Netherlands"},
    )["place"]["id"]
    out = service.get_place(conn, reader, place)
    assert "notes_count" not in out
    assert out["members"] == []
    # The family_bot key holds the field group and the label of the house.
    assert service.get_place(conn, family_bot, place)["notes_count"] == 0


def test_a_key_that_cannot_see_the_place_gets_the_same_answer_as_for_an_unknown_id(conn, scope_of):
    family_bot = scope_of("family-bot")
    place = service.create_household(
        conn,
        family_bot,
        name="Test House 4",
        address={"street": "Testweg 4", "city": "Teststad", "country": "Netherlands"},
    )["place"]["id"]
    leak = scope_of("leak")

    def code_of(scope, place_id):
        try:
            service.get_place(conn, scope, place_id)
            return None
        except StoreError as exc:
            return exc.code

    assert (
        code_of(leak, place) == "not_found" == code_of(leak, "00000000-0000-0000-0000-000000000000")
    )


def test_a_project_counts_only_the_notes_the_key_may_read(conn, scope_of):
    family_bot = scope_of("family-bot")
    project = service.set_project(conn, family_bot, name="Project N1")["project"]["id"]
    person = service.create_person(conn, family_bot, name="Tess P1")["person"]["id"]
    service.add_note(conn, family_bot, "A note about the project.", linked_ids=[project])
    service.add_note(
        conn, family_bot, "A note about the project and a member.", linked_ids=[project, person]
    )
    assert service.get_project(conn, family_bot, project)["notes_count"] == 2

    # As for the place: the note has the family label, so only the hidden person keeps
    # it out of the family_bot count.
    hidden = _hidden_person(conn, "Hugo P1")
    ui = scope_of("ui")
    service.add_note(
        conn, ui, "A note the family-bot key cannot read.", linked_ids=[project, hidden]
    )
    assert service.get_project(conn, family_bot, project)["notes_count"] == 2
    assert service.get_project(conn, ui, project)["notes_count"] == 3


def test_a_project_without_the_field_group_gets_no_count(conn, scope_of):
    family_bot = scope_of("family-bot")
    reader = scope_of("reader")
    project = service.set_project(conn, family_bot, name="Project N2", labels=["daycare"])[
        "project"
    ]["id"]
    out = service.get_project(conn, reader, project)
    assert "notes_count" not in out
    assert out["members"] == []
    assert service.get_project(conn, family_bot, project)["notes_count"] == 0
