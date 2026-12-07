"""The audience of a note: the note rule, the audience of add_note, and the entry code.

The entry-code note is the real case from the plan: a note on the kindergarten holds
the entry code. Its label is family only. A key made after migration 0013 that sees
the kindergarten but holds no family label reads no code.
"""

import uuid

import pytest

from kenweave import seed, service
from kenweave.errors import StoreError
from kenweave.scope import Scope, authenticate, hash_key


def _new_key(conn, label_ids: list[str], fields=("relations", "notes")) -> tuple[str, Scope]:
    """Make a key that holds only the given labels, and return its string and scope."""
    key = f"k-{uuid.uuid4()}"
    row = conn.execute(
        "INSERT INTO keys (name, key_hash, access, default_label_id, fields)"
        " VALUES (%s, %s, 'read', NULL, %s::text[]) RETURNING id",
        (key, hash_key(key), list(fields)),
    ).fetchone()
    for label_id in label_ids:
        conn.execute(
            "INSERT INTO key_labels (key_id, label_id) VALUES (%s, %s)", (row["id"], label_id)
        )
    scope = authenticate(conn, key)
    assert scope is not None
    return key, scope


def _ui_scope(conn) -> Scope:
    scope = authenticate(conn, seed.DEV_KEYS["ui"])
    assert scope is not None
    return scope


def test_a_key_with_only_the_link_label_does_not_read_the_code(conn, ids):
    # The seed note on the kindergarten holds the entry code. Its label is family only.
    _, scope = _new_key(conn, [ids["label:daycare"]])
    notes = service.search_notes(conn, scope, about_id=ids["kindergarten"])
    assert notes == []
    # The ui key holds family and reads the code. The sanity check of the rule.
    ui = _ui_scope(conn)
    ui_notes = service.search_notes(conn, ui, about_id=ids["kindergarten"])
    assert len(ui_notes) == 1
    assert "4417" in ui_notes[0]["text"]


def test_the_code_note_of_the_seed_has_only_the_family_label(conn, ids):
    # Option 2b of the seed: no seed key reads the code note without holding family,
    # so the migration adds nothing. The note keeps the label of its writer.
    labels = {
        r["name"]
        for r in conn.execute(
            "SELECT e.display_name AS name FROM entity_labels l"
            " JOIN entities e ON e.id = l.label_id AND e.type = 'label'"
            " WHERE l.entity_id = %s",
            (ids["note_code"],),
        )
    }
    assert labels == {"family"}


def test_add_note_with_an_audience_gives_the_note_the_label(conn, ids):
    ui = _ui_scope(conn)
    # The audience is a label the key holds. The match is case-insensitive.
    answer = service.add_note(
        conn, ui, "The gate code is 1234.", linked_ids=[ids["kindergarten"]], audience="DAYCARE"
    )
    note_id = answer["note"]["id"]
    labels = {
        r["name"]
        for r in conn.execute(
            "SELECT e.display_name AS name FROM entity_labels l"
            " JOIN entities e ON e.id = l.label_id AND e.type = 'label'"
            " WHERE l.entity_id = %s",
            (note_id,),
        )
    }
    assert labels == {"daycare"}


def test_add_note_without_an_audience_gives_the_default_label(conn, ids):
    ui = _ui_scope(conn)
    answer = service.add_note(
        conn, ui, "The gate opens at eight.", linked_ids=[ids["kindergarten"]]
    )
    note_id = answer["note"]["id"]
    labels = {
        r["name"]
        for r in conn.execute(
            "SELECT e.display_name AS name FROM entity_labels l"
            " JOIN entities e ON e.id = l.label_id AND e.type = 'label'"
            " WHERE l.entity_id = %s",
            (note_id,),
        )
    }
    assert labels == {"family"}


def test_add_note_with_an_audience_the_key_does_not_hold(conn, ids):
    ui = _ui_scope(conn)
    with pytest.raises(StoreError) as exc:
        service.add_note(conn, ui, "A note.", audience="leak-test")
    assert exc.value.code == "not_found"
    # The message names only the value the caller sent.
    assert "leak-test" in exc.value.message
    with pytest.raises(StoreError) as exc:
        service.add_note(conn, ui, "A note.", audience="nobody")
    assert exc.value.code == "not_found"
    assert "nobody" in exc.value.message


def test_set_note_audience_replaces_the_label_and_writes_an_audit_row(conn, ids):
    ui = _ui_scope(conn)
    answer = service.add_note(conn, ui, "A note to re-audience.", linked_ids=[ids["kindergarten"]])
    note_id = answer["note"]["id"]

    def labels_of():
        return {
            r["name"]
            for r in conn.execute(
                "SELECT e.display_name AS name FROM entity_labels l"
                " JOIN entities e ON e.id = l.label_id AND e.type = 'label'"
                " WHERE l.entity_id = %s",
                (note_id,),
            )
        }

    assert labels_of() == {"family"}
    service.set_note_audience(conn, ui, note_id, ids["label:daycare"])
    # The label is replaced. The note has exactly one audience.
    assert labels_of() == {"daycare"}
    row = conn.execute(
        "SELECT tool, action, target_type, target_id, old_values, new_values FROM audit_log"
        " WHERE target_id = %s AND tool = 'update_note'",
        (note_id,),
    ).fetchone()
    assert row is not None
    assert row["action"] == "update"
    assert row["target_type"] == "entity"
    assert row["old_values"]["label"] == "family"
    assert row["new_values"]["label"] == "daycare"
    # A repeat with the same label changes nothing and writes no row.
    service.set_note_audience(conn, ui, note_id, ids["label:daycare"])
    assert labels_of() == {"daycare"}
    count = conn.execute(
        "SELECT count(*) AS n FROM audit_log WHERE target_id = %s AND tool = 'update_note'",
        (note_id,),
    ).fetchone()["n"]
    assert count == 1


def test_set_note_audience_requires_a_label_of_the_key(conn, ids):
    ui = _ui_scope(conn)
    answer = service.add_note(conn, ui, "A note.", linked_ids=[ids["kindergarten"]])
    with pytest.raises(StoreError) as exc:
        service.set_note_audience(conn, ui, answer["note"]["id"], ids["label:leak-test"])
    assert exc.value.code == "not_found"
    # The example is a label the key holds, so the model can copy it.
    held = {
        r["display_name"]
        for r in conn.execute(
            "SELECT display_name FROM entities WHERE type = 'label' AND id = ANY(%s::uuid[])",
            (list(ui.label_ids),),
        )
    }
    assert any(f'for example "{name}"' in exc.value.message for name in held)
