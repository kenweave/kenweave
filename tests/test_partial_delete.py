"""Partial removal of a delete (step 3 of the multi-user plan, part 2).

A delete by a key takes the labels the key can use. The record stays for the labels of
another user, and the answer to the caller stays the same. The operator of the CLI
(``scope`` None) can use every label, so the record goes, as the GDPR delete does.
"""

from __future__ import annotations

import uuid

from kenweave import service
from kenweave.scope import Scope

from .conftest import make_key


def _entity(conn, type_: str, labels, name: str = "Partial Test") -> str:
    eid = str(
        conn.execute(
            "INSERT INTO entities (type, display_name) VALUES (%s, %s) RETURNING id",
            (type_, name),
        ).fetchone()["id"]
    )
    for lid in labels:
        conn.execute("INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)", (eid, lid))
    return eid


def _write_scope(conn, name: str, label_ids, fields=("relations", "notes")) -> Scope:
    label_ids = [str(x) for x in label_ids]
    # A write key needs a default label (the keys check of migration 0001). The first
    # label of the scope is the default, and the key holds it.
    key = make_key(
        conn,
        name,
        key_hash=uuid.uuid4().hex,
        access="write",
        fields=list(fields),
        default_label_id=label_ids[0],
        labels=label_ids,
    )
    return Scope(
        key_id=str(key),
        name=name,
        can_write=True,
        default_label_id=label_ids[0],
        label_ids=tuple(label_ids),
        fields=frozenset(fields),
    )


def _label_ids_of(conn, entity_id: str) -> set[str]:
    return {
        str(r["label_id"])
        for r in conn.execute(
            "SELECT label_id FROM entity_labels WHERE entity_id = %s", (entity_id,)
        )
    }


def test_delete_person_takes_only_the_labels_of_the_key(conn, ids):
    # A person with two labels of the one user. A key that holds one of them deletes
    # the person: the record stays for the other label, and the answer is the same.
    fam, work = ids["label:family"], ids["label:work"]
    pid = _entity(conn, "person", [fam, work])
    scope = _write_scope(conn, "partial-person", [fam])
    out = service.delete_person(conn, scope, pid)
    assert out == {"deleted": pid}
    assert conn.execute("SELECT 1 FROM entities WHERE id = %s", (pid,)).fetchone() is not None
    assert _label_ids_of(conn, pid) == {str(work)}


def test_delete_person_full_when_the_key_holds_every_label(conn, ids):
    # The same person, deleted by a key that holds both labels: nothing stays, and the
    # record goes, as a single delete did before shared labels.
    fam, work = ids["label:family"], ids["label:work"]
    pid = _entity(conn, "person", [fam, work])
    scope = _write_scope(conn, "full-person", [fam, work])
    out = service.delete_person(conn, scope, pid)
    assert out == {"deleted": pid}
    assert conn.execute("SELECT 1 FROM entities WHERE id = %s", (pid,)).fetchone() is None


def test_operator_delete_person_removes_the_record(conn, ids):
    # The operator of the CLI (scope None) can use every label, so the GDPR delete
    # removes the record even with two labels on it.
    fam, work = ids["label:family"], ids["label:work"]
    pid = _entity(conn, "person", [fam, work])
    out = service.delete_person(conn, None, pid)
    assert out == {"deleted": pid}
    assert conn.execute("SELECT 1 FROM entities WHERE id = %s", (pid,)).fetchone() is None


def test_delete_place_takes_only_the_labels_of_the_key(conn, ids):
    # A place with two labels, deleted by a key that holds one: the place stays for
    # the other label.
    fam, work = ids["label:family"], ids["label:work"]
    place = _entity(conn, "place", [fam, work], name="Partial Place")
    scope = _write_scope(conn, "partial-place", [fam])
    out = service.delete_place(conn, scope, place)
    assert out == {"deleted": place}
    assert conn.execute("SELECT 1 FROM entities WHERE id = %s", (place,)).fetchone() is not None
    assert _label_ids_of(conn, place) == {str(work)}


def test_delete_note_takes_only_the_labels_of_the_key(conn, ids):
    # A note with two labels, deleted by a key that holds one: the note stays for the
    # other label. The note links a person that holds the same two labels, so the note
    # rule sees the person too.
    fam, work = ids["label:family"], ids["label:work"]
    person = _entity(conn, "person", [fam, work])
    note = _entity(conn, "note", [fam, work], name="A note")
    conn.execute(
        "INSERT INTO notes (entity_id, date, text) VALUES (%s, '2026-01-01', 'A note')", (note,)
    )
    conn.execute("INSERT INTO note_links (note_id, entity_id) VALUES (%s, %s)", (note, person))
    scope = _write_scope(conn, "partial-note", [fam])
    out = service.delete_note(conn, scope, note)
    assert out == {"deleted": note}
    assert conn.execute("SELECT 1 FROM entities WHERE id = %s", (note,)).fetchone() is not None
    assert _label_ids_of(conn, note) == {str(work)}
