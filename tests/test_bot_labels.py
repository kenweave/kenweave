"""A label from a bot for a new record.

`set_person`, `set_place` and `set_project` get an optional `labels` input: a list of
label names. It works only when the call makes a new record. A call that changes a
record that exists gives invalid_input, and the labels stay.
"""

import pytest

from kenweave import service
from kenweave.errors import StoreError


def _labels_of(conn, scope, entity_id) -> set[str]:
    return {x["name"] for x in service.entity_labels(conn, scope, entity_id)}


def test_a_new_person_with_labels_gets_only_those(conn, scope_of):
    family_bot = scope_of("family-bot")
    out = service.set_person(conn, family_bot, name="Tessa van Loon", labels=["daycare"])
    assert out["created"] is True
    # No default label: the record gets only the label from the input.
    assert _labels_of(conn, family_bot, out["person"]["id"]) == {"daycare"}


def test_a_label_that_the_key_does_not_hold_gives_an_error_and_writes_nothing(conn, scope_of):
    family_bot = scope_of("family-bot")
    with pytest.raises(StoreError) as exc:
        service.set_person(conn, family_bot, name="Piet Veldman", labels=["work"])
    assert exc.value.code == "not_found"
    # Nothing is written: a call with the same name and no labels makes a new person.
    out = service.set_person(conn, family_bot, name="Piet Veldman")
    assert out["created"] is True
    assert _labels_of(conn, family_bot, out["person"]["id"]) == {"family"}


def test_labels_on_a_change_gives_invalid_input_and_the_labels_stay(conn, scope_of):
    family_bot = scope_of("family-bot")
    created = service.set_person(conn, family_bot, name="Tessa van Loon", labels=["daycare"])
    pid = created["person"]["id"]
    with pytest.raises(StoreError) as exc:
        service.set_person(
            conn, family_bot, person_id=pid, description="a neighbour", labels=["family"]
        )
    assert exc.value.code == "invalid_input"
    assert "cannot change the labels" in exc.value.message
    assert _labels_of(conn, family_bot, pid) == {"daycare"}


def test_an_empty_list_gives_the_default_label_and_no_error(conn, scope_of):
    family_bot = scope_of("family-bot")
    out = service.set_person(conn, family_bot, name="Tessa van Loon", labels=[])
    assert out["created"] is True
    assert _labels_of(conn, family_bot, out["person"]["id"]) == {"family"}


def test_a_new_place_with_labels_gets_them(conn, scope_of):
    family_bot = scope_of("family-bot")
    out = service.set_place(
        conn, family_bot, name="Test Corner Shop", category="restaurant", labels=["daycare"]
    )
    assert out["created"] is True
    assert _labels_of(conn, family_bot, out["place"]["id"]) == {"daycare"}


def test_a_new_project_with_labels_gets_them(conn, scope_of):
    family_bot = scope_of("family-bot")
    out = service.set_project(conn, family_bot, name="Test Harbor Plan", labels=["daycare"])
    assert out["created"] is True
    assert _labels_of(conn, family_bot, out["project"]["id"]) == {"daycare"}


def test_labels_on_a_place_change_gives_invalid_input(conn, scope_of):
    family_bot = scope_of("family-bot")
    created = service.set_place(
        conn, family_bot, name="Test Corner Shop", category="restaurant", labels=["daycare"]
    )
    place_id = created["place"]["id"]
    with pytest.raises(StoreError) as exc:
        service.set_place(
            conn, family_bot, place_id=place_id, name="Test Corner Shop", labels=["family"]
        )
    assert exc.value.code == "invalid_input"
    assert _labels_of(conn, family_bot, place_id) == {"daycare"}


def test_labels_on_a_project_change_gives_invalid_input(conn, scope_of):
    family_bot = scope_of("family-bot")
    created = service.set_project(conn, family_bot, name="Test Harbor Plan", labels=["daycare"])
    project_id = created["project"]["id"]
    with pytest.raises(StoreError) as exc:
        service.set_project(
            conn, family_bot, project_id=project_id, description="a new goal", labels=["family"]
        )
    assert exc.value.code == "invalid_input"
    assert _labels_of(conn, family_bot, project_id) == {"daycare"}


def test_the_name_guard_with_labels_gives_the_labels_error(conn, scope_of):
    # The name guard finds a record that exists, so it counts as a change. The error
    # is the labels error, not the name error.
    family_bot = scope_of("family-bot")
    service.set_place(conn, family_bot, name="Test Corner Shop", category="restaurant")
    before = conn.execute("SELECT count(*) AS n FROM entities WHERE type = 'place'").fetchone()["n"]
    with pytest.raises(StoreError) as exc:
        service.set_place(
            conn, family_bot, name="Test Corner Shop", category="restaurant", labels=["daycare"]
        )
    assert exc.value.code == "invalid_input"
    assert "cannot change the labels" in exc.value.message
    after = conn.execute("SELECT count(*) AS n FROM entities WHERE type = 'place'").fetchone()["n"]
    assert after == before


def test_the_name_guard_with_labels_on_a_person_gives_the_labels_error(conn, scope_of):
    family_bot = scope_of("family-bot")
    service.set_person(conn, family_bot, name="Piet Veldman")
    with pytest.raises(StoreError) as exc:
        service.set_person(conn, family_bot, name="Piet Veldman", labels=["daycare"])
    assert exc.value.code == "invalid_input"
    assert "cannot change the labels" in exc.value.message


def test_a_key_that_cannot_see_the_labels_gives_not_found_as_for_a_missing_label(conn, scope_of):
    # The leak key holds only the leak-test label. A label it does not hold and a name
    # that is no label give the same answer, so a key learns nothing about labels it
    # does not hold.
    leak = scope_of("leak")
    with pytest.raises(StoreError) as exc1:
        service.set_person(conn, leak, name="Lia de Vries", labels=["family"])
    with pytest.raises(StoreError) as exc2:
        service.set_person(conn, leak, name="Lia de Vries", labels=["no-such-label"])
    assert exc1.value.code == "not_found"
    assert exc2.value.code == "not_found"
    # The name is not in the store for the key: a call with the same name and no labels
    # makes a new person with the default label of the key.
    out = service.set_person(conn, leak, name="Lia de Vries")
    assert out["created"] is True
    assert _labels_of(conn, leak, out["person"]["id"]) == {"leak-test"}
