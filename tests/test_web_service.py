"""The service functions of the web app for the phase 1 data.

See docs/plans/done/web-ui-phase1-plan.md: delete_note, get_relation, update_relation,
create_place, update_place, merge_preview, add_category, near_people, delete_relation
and delete_place.
"""

import datetime as dt

import pytest

from kenweave import events, service
from kenweave.merge import merge_person, merge_preview

D = dt.date


def person(conn, scope, **kw):
    return service.create_person(conn, scope, **kw)["person"]["id"]


def code_of(fn, *args, **kw):
    with pytest.raises(service.StoreError) as error:
        fn(*args, **kw)
    return error.value.code


def note(conn, scope, text, linked):
    return service.add_note(conn, scope, text, linked_ids=linked)["note"]["id"]


def audit(conn, key_id, tool):
    return conn.execute(
        "SELECT * FROM audit_log WHERE key_id = %s AND tool = %s ORDER BY id",
        (key_id, tool),
    ).fetchall()


def rel_id(conn, a, b):
    row = conn.execute(
        "SELECT id FROM relations WHERE (subject_id = %s AND object_id = %s)"
        " OR (subject_id = %s AND object_id = %s)",
        (a, b, b, a),
    ).fetchone()
    return str(row["id"])


def test_delete_note(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    # The delete writes a full copy of the note to the audit, and the row is gone.
    nid = note(conn, family_bot, "A wrong fact.", [ids["jan"]])
    service.delete_note(conn, family_bot, nid)
    assert conn.execute("SELECT 1 FROM entities WHERE id = %s", (nid,)).fetchone() is None
    rows = audit(conn, family_bot.key_id, "delete_note")
    assert len(rows) == 1 and rows[0]["action"] == "delete" and rows[0]["target_type"] == "entity"
    old = rows[0]["old_values"]
    assert old["text"] == "A wrong fact." and old["linked"] == [ids["jan"]]
    assert rows[0]["new_values"] is None
    # The delete clears the relations that use the note as source, and audits the change.
    nid = note(conn, family_bot, "The source.", [ids["jan"]])
    service.add_relation(conn, family_bot, ids["jan"], "knows", ids["els"], source_id=nid)
    service.delete_note(conn, family_bot, nid)
    rel = conn.execute(
        "SELECT source_id FROM relations WHERE subject_id = %s AND object_id = %s",
        (ids["jan"], ids["els"]),
    ).fetchone()
    assert rel["source_id"] is None
    rows = audit(conn, family_bot.key_id, "delete_note")
    updates = [r for r in rows if r["action"] == "update"]
    assert len(updates) == 1
    assert updates[0]["old_values"] == {"source_id": nid}
    assert updates[0]["new_values"] == {"source_id": None}
    # The audit log only grows: the rows that cite the note keep its ID (migration
    # 0006), and a note that cites the note gets its source cleared.
    nid = note(conn, family_bot, "The source.", [ids["jan"]])
    service.add_relation(conn, family_bot, ids["jan"], "knows", ids["els"], source_id=nid)
    later = service.add_note(
        conn, family_bot, "Based on it.", source_id=nid, linked_ids=[ids["jan"]]
    )
    later_id = later["note"]["id"]
    cited = conn.execute("SELECT count(*) AS n FROM audit_log WHERE note_id = %s", (nid,))
    before = cited.fetchone()["n"]
    assert before > 0
    service.delete_note(conn, family_bot, nid)
    after = conn.execute("SELECT count(*) AS n FROM audit_log WHERE note_id = %s", (nid,))
    assert after.fetchone()["n"] == before
    src = conn.execute("SELECT source_id FROM notes WHERE entity_id = %s", (later_id,))
    assert src.fetchone()["source_id"] is None
    rows = [r for r in audit(conn, family_bot.key_id, "delete_note") if r["action"] == "update"]
    assert {(r["target_type"], str(r["target_id"])) for r in rows} >= {("entity", later_id)}
    # Leak rule: a note with a hidden link is not visible, and its ID looks unknown.
    # The scope sees Jan, not Dana.
    nid = note(conn, family_bot, "Jan met Dana.", [ids["jan"], ids["dana"]])
    scope = custom_scope(
        {"jan": ids["jan"], "dana": ids["dana"]},
        ["jan"],
        fields=("relations", "notes"),
        write=True,
    )  # fmt: skip
    unknown = "00000000-0000-0000-0000-000000000000"
    assert code_of(service.delete_note, conn, scope, nid) == "not_found"
    assert code_of(service.delete_note, conn, scope, unknown) == "not_found"
    # The note is still there.
    assert conn.execute("SELECT 1 FROM notes WHERE entity_id = %s", (nid,)).fetchone()
    # A delete needs the write access and the notes group.
    nid = note(conn, family_bot, "A note.", [ids["jan"]])
    assert code_of(service.delete_note, conn, scope_of("cos-bot"), nid) == "read_only"
    assert code_of(service.delete_note, conn, scope_of("leak"), nid) == "forbidden_field"
    assert code_of(service.delete_note, conn, family_bot, ids["jan"]) == "not_found"


def test_get_and_update_relation(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    # The get holds the relation, and it needs both ends visible.
    rid = rel_id(conn, ids["jan"], ids["noa"])
    out = service.get_relation(conn, family_bot, rid)
    assert out["predicate"] == "parent"
    assert out["subject"]["id"] == str(ids["jan"]) and out["object"]["id"] == str(ids["noa"])
    # The scope sees Jan, not Noa. The relation looks unknown.
    scope = custom_scope(
        {"jan": ids["jan"], "noa": ids["noa"]}, ["jan"], fields=("relations",), write=True
    )  # fmt: skip
    unknown = "00000000-0000-0000-0000-000000000000"
    assert code_of(service.get_relation, conn, scope, rid) == "not_found"
    assert code_of(service.get_relation, conn, scope, unknown) == "not_found"
    # A call without a change writes no audit row. The qualifier of the seed relation
    # is biological, so the call changes nothing.
    before = len(audit(conn, family_bot.key_id, "update_relation"))
    service.update_relation(
        conn, family_bot, rid, start_date=None, end_date=None, qualifier="biological"
    )
    assert len(audit(conn, family_bot.key_id, "update_relation")) == before
    # The update changes the qualifier, and writes the old and the new value to the
    # audit.
    before = len(audit(conn, family_bot.key_id, "update_relation"))
    out = service.update_relation(
        conn, family_bot, rid, start_date=None, end_date=None, qualifier="step"
    )
    assert out["qualifier"] == "step"
    row = conn.execute("SELECT * FROM relations WHERE id = %s", (rid,)).fetchone()
    assert row["qualifier"] == "step"
    rows = audit(conn, family_bot.key_id, "update_relation")[before:]
    assert len(rows) == 1 and rows[0]["action"] == "update" and rows[0]["target_type"] == "relation"
    assert rows[0]["old_values"] == {"qualifier": "biological"}
    assert rows[0]["new_values"] == {"qualifier": "step"}
    # The update switches an acquaintance to a friend. The dates and the ends stay,
    # and the audit row holds the old and the new type.
    made = service.add_relation(
        conn, family_bot, ids["jan"], "knows", ids["gerrit"], start_date=D(2020, 5, 1)
    )["relation"]
    before = len(audit(conn, family_bot.key_id, "update_relation"))
    out = service.update_relation(
        conn, family_bot, made["id"], start_date=D(2020, 5, 1), predicate="friend"
    )
    assert out["predicate"] == "friend"
    row = conn.execute("SELECT * FROM relations WHERE id = %s", (made["id"],)).fetchone()
    assert row["predicate"] == "friend" and row["start_date"] == D(2020, 5, 1)
    rows = audit(conn, family_bot.key_id, "update_relation")[before:]
    assert rows[0]["old_values"] == {"predicate": "knows"}
    assert rows[0]["new_values"] == {"predicate": "friend"}
    assert [
        r["person"]["id"] for r in service.related(conn, family_bot, ids["jan"], "friend")["items"]
    ] == [ids["gerrit"]]
    # The update refuses a switch to another type, and a switch onto an existing
    # relation.
    assert (
        code_of(service.update_relation, conn, family_bot, rid, predicate="knows")
        == "invalid_input"
    )
    made = service.add_relation(conn, family_bot, ids["jan"], "knows", ids["cor"])["relation"]
    assert (
        code_of(service.update_relation, conn, family_bot, made["id"], predicate="spouse")
        == "invalid_input"
    )
    service.add_relation(conn, family_bot, ids["els"], "friend", ids["ria"])
    made = service.add_relation(conn, family_bot, ids["els"], "knows", ids["ria"])["relation"]
    assert (
        code_of(service.update_relation, conn, family_bot, made["id"], predicate="friend")
        == "invalid_input"
    )
    # The update clears the dates, and the audit holds the old and the new dates.
    service.update_relation(conn, family_bot, rid, start_date=D(2012, 1, 1), end_date=D(2012, 2, 1))
    before = len(audit(conn, family_bot.key_id, "update_relation"))
    service.update_relation(conn, family_bot, rid, start_date=None, end_date=None)
    row = conn.execute("SELECT * FROM relations WHERE id = %s", (rid,)).fetchone()
    assert row["start_date"] is None and row["end_date"] is None
    rows = audit(conn, family_bot.key_id, "update_relation")[before:]
    assert rows[0]["old_values"] == {"start_date": "2012-01-01", "end_date": "2012-02-01"}
    assert rows[0]["new_values"] == {"start_date": None, "end_date": None}
    # The update refuses the start date of an existing link of the pair. A closed
    # period in the past, and an open link with its own start date.
    a, b = person(conn, family_bot, name="Uw Aard"), person(conn, family_bot, name="Bea Aard")
    service.add_relation(
        conn, family_bot, a, "parent", b, start_date=D(2000, 1, 1), end_date=D(2000, 6, 1)
    )
    open_rid = service.add_relation(conn, family_bot, a, "parent", b, start_date=D(2005, 1, 1))[
        "relation"
    ]["id"]
    assert (
        code_of(service.update_relation, conn, family_bot, open_rid, start_date=D(2000, 1, 1))
        == "invalid_input"
    )
    # Nothing changed.
    row = conn.execute("SELECT * FROM relations WHERE id = %s", (open_rid,)).fetchone()
    assert row["start_date"] == D(2005, 1, 1)
    # The update refuses a bad qualifier, a qualifier that is wrong for the type, and
    # an end date before the start date.
    spouse = rel_id(conn, ids["jan"], ids["sanne"])
    assert (
        code_of(
            service.update_relation,
            conn,
            family_bot,
            rid,
            start_date=None,
            end_date=None,
            qualifier="twin",
        )
        == "invalid_input"
    )
    assert (
        code_of(
            service.update_relation,
            conn,
            family_bot,
            spouse,
            start_date=None,
            end_date=None,
            qualifier="step",
        )
        == "invalid_input"
    )
    assert (
        code_of(
            service.update_relation,
            conn,
            family_bot,
            rid,
            start_date=D(2012, 5, 1),
            end_date=D(2012, 4, 1),
        )
        == "invalid_input"
    )
    # The update needs both ends visible, the write access and the relations group.
    scope = custom_scope(
        {"jan": ids["jan"], "noa": ids["noa"]}, ["jan"], fields=("relations",), write=True
    )  # fmt: skip
    assert code_of(service.update_relation, conn, scope, rid) == "not_found"
    assert code_of(service.update_relation, conn, scope_of("cos-bot"), rid) == "read_only"
    scope2 = custom_scope(
        {"jan": ids["jan"], "noa": ids["noa"]}, ["jan", "noa"], fields=(), write=True
    )
    assert code_of(service.update_relation, conn, scope2, rid) == "forbidden_field"


def test_create_place(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    # The create with an address, and the default label of the key.
    out = service.set_place(
        conn,
        family_bot,
        name="De School",
        category="school",
        address={"street": "School Street 1", "city": "Utrecht", "country": "NL"},
    )
    place = out["place"]
    assert out["created"] is True
    assert place["category"] == "school" and place["name"] == "De School"
    assert place["address"]["country"] == "NL" and place["address"]["country_name"] == "Netherlands"
    label = conn.execute(
        "SELECT e.display_name FROM entity_labels l JOIN entities e ON e.id = l.label_id"
        " WHERE l.entity_id = %s",
        (place["id"],),
    ).fetchone()
    assert label["display_name"] == "family"
    rows = audit(conn, family_bot.key_id, "set_place")
    assert len(rows) == 1 and rows[0]["action"] == "create"
    assert rows[0]["new_values"]["name"] == "De School"
    # The seed has a household at Linden Street 4. A place with the same address is
    # allowed.
    out = service.set_place(
        conn,
        family_bot,
        name="The Annex",
        address={"street": "Linden Street 4", "city": "Utrecht"},
    )
    assert out["place"]["name"] == "The Annex"
    # A place without a name uses the address, and a place without both fails.
    out = service.set_place(
        conn, family_bot, address={"street": "Park Avenue 2", "city": "Haarlem"}
    )
    assert out["place"]["name"] == "Park Avenue 2, Haarlem"
    assert code_of(service.set_place, conn, family_bot) == "invalid_input"
    # A category alone is no place.
    assert code_of(service.set_place, conn, family_bot, category="gym") == "invalid_input"
    # A repeated name gives the ID of the first, and the same name in another
    # category is allowed.
    first = service.set_place(conn, family_bot, name="Clifton Club", category="club")
    with pytest.raises(service.StoreError) as err:
        service.set_place(conn, family_bot, name="clifton club", category="club")
    assert first["place"]["id"] in err.value.message
    other = service.set_place(conn, family_bot, name="Clifton Club", category="shop")
    assert other["created"] is True
    # The household is a category of the place (v0.21.0, B1), and an unknown word
    # fails with the list of the words.
    out = service.set_place(conn, family_bot, name="H", category="household")
    assert out["created"] is True
    with pytest.raises(service.StoreError) as err:
        service.set_place(conn, family_bot, name="Weird", category="zoo")
    assert "The 'category' is not in the list" in err.value.message
    # The error lists the words, so a small model can pick one.
    assert "kindergarten" in err.value.message and "gym" in err.value.message
    # The create with members, and the end of a member link.
    out = service.set_place(
        conn,
        family_bot,
        name="Riverside Pool",
        category="gym",
        add_members=[
            {"person_id": ids["daan"], "role": "pupil", "start_date": "2025-09-01"},
            {"person_id": ids["dana"], "role": "trainer"},
        ],
    )
    assert out["created"] is True
    roles = {m["person"]["id"]: m["role"] for m in out["members"]}
    assert roles[ids["daan"]] == "pupil" and roles[ids["dana"]] == "trainer"
    # The pupil link has the start date.
    pupil = [m for m in out["members"] if m["person"]["id"] == ids["daan"]][0]
    assert pupil["start_date"] == "2025-09-01"
    # A second call adds no double link.
    again = service.set_place(
        conn,
        family_bot,
        place_id=out["place"]["id"],
        add_members=[{"person_id": ids["daan"], "role": "pupil", "start_date": "2025-09-01"}],
    )
    assert len(again["members"]) == 2 and again["added"] == []
    # End the link of the pupil.
    ended = service.set_place(
        conn,
        family_bot,
        place_id=out["place"]["id"],
        end_members=[{"person_id": ids["daan"], "end_date": "2026-07-01"}],
    )
    daan = [m for m in ended["members"] if m["person"]["id"] == ids["daan"]][0]
    assert daan["end_date"] == "2026-07-01"
    assert len(ended["ended"]) == 1


def test_update_place(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    # The update changes the name and the address, and the country name becomes the
    # code.
    place = service.set_place(
        conn,
        family_bot,
        name="De School",
        category="school",
        address={"street": "School Street 1", "city": "Utrecht"},
    )["place"]
    before = len(audit(conn, family_bot.key_id, "set_place"))
    out = service.set_place(
        conn,
        family_bot,
        place_id=place["id"],
        name="De School 2",
        address={"street": "School Street 3", "city": "Utrecht", "country": "Netherlands"},
    )
    assert out["created"] is False
    assert out["place"]["name"] == "De School 2"
    assert out["place"]["address"]["street"] == "School Street 3"
    rows = audit(conn, family_bot.key_id, "set_place")[before:]
    assert len(rows) == 1 and rows[0]["action"] == "update"
    assert rows[0]["new_values"]["name"] == "De School 2"
    row = conn.execute("SELECT properties FROM entities WHERE id = %s", (place["id"],)).fetchone()
    assert row["properties"]["address"]["country"] == "NL"
    # Clear the address.
    service.set_place(conn, family_bot, place_id=place["id"], name="De School 2", address={})
    row = conn.execute("SELECT properties FROM entities WHERE id = %s", (place["id"],)).fetchone()
    assert "address" not in row["properties"]
    # The category is a three-way change: left out it stays, empty it clears, a word
    # it replaces.
    place = service.set_place(conn, family_bot, name="The Hall", category="club")["place"]
    out = service.set_place(conn, family_bot, place_id=place["id"], name="The Hall 2")
    assert out["place"]["category"] == "club"
    out = service.set_place(conn, family_bot, place_id=place["id"], category="")
    assert out["place"]["category"] is None
    out = service.set_place(conn, family_bot, place_id=place["id"], category="church")
    assert out["place"]["category"] == "church"
    # The update refuses a hidden entity and a wrong entity, the same as an unknown
    # ID. A household is a place (v0.21.0, B1), so set_place changes it.
    org = service.set_place(conn, family_bot, name="Club", category="club")["place"]
    scope = custom_scope({"club": org["id"]}, ["club"], fields=("address",), write=True)
    assert code_of(service.set_place, conn, scope, place_id=ids["gym"]) == "not_found"
    assert code_of(service.set_place, conn, family_bot, place_id=ids["jan"]) == "not_found"
    out = service.set_place(conn, family_bot, place_id=ids["h_linden"])
    assert out["place"]["id"] == ids["h_linden"] and out["created"] is False


def test_merge_preview(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    # The preview shows the same conflicts as the merge, and it writes nothing.
    a = person(conn, family_bot, name="Sam One", gender="male", birthday=D(1980, 1, 1))
    b = person(conn, family_bot, name="Sam Two", gender="female", birthday=D(1981, 1, 1))
    preview = merge_preview(conn, family_bot, a, b)
    assert {c["field"] for c in preview} == {"name", "gender", "birthday"}
    out = merge_person(conn, family_bot, a, b)
    assert {c["field"] for c in out["conflicts"]} == {c["field"] for c in preview}
    assert conn.execute("SELECT 1 FROM entities WHERE id = %s", (b,)).fetchone()
    # The preview is a read for a read-only key. The names are the same, so the
    # conflict is only the birthday.
    a = person(conn, family_bot, name="Sam Three", birthday=D(1980, 1, 1))
    b = person(conn, family_bot, name="Sam Three", birthday=D(1981, 1, 1))
    read = custom_scope(
        {"a": a, "b": b},
        ["a", "b"],
        fields=("gender", "birthday", "channels", "relations", "notes"),
        write=False,
    )
    # Plan line 117: a merge where the merged record has a label the key does not
    # hold is refused, and the preview gives the same answer. The family label of
    # the creation goes from the merged record, so the preview goes through.
    conn.execute(
        "DELETE FROM entity_labels WHERE entity_id = %s AND label_id = %s",
        (b, ids["label:family"]),
    )
    preview = merge_preview(conn, read, a, b)
    assert len(preview) == 1 and preview[0]["field"] == "birthday"
    # The preview needs both records visible, and the same record twice fails.
    a = person(conn, family_bot, name="Sam Four")
    unknown = "00000000-0000-0000-0000-000000000000"
    assert code_of(merge_preview, conn, family_bot, a, a) == "invalid_input"
    assert code_of(merge_preview, conn, family_bot, a, unknown) == "not_found"


def test_category_and_role(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    # The add keeps one spelling, and writes an audit row with the term.
    out = service.add_category(conn, family_bot, "archery_club")
    assert out["category"] == "archery_club"
    assert "archery_club" in service.list_categories(conn)
    rows = audit(conn, family_bot.key_id, "add_category")
    assert len(rows) == 1
    assert rows[0]["action"] == "create" and rows[0]["target_type"] == "vocab_term"
    term = conn.execute(
        "SELECT t.id FROM vocabulary_terms t JOIN vocabulary_schemes s"
        " ON s.id = t.scheme_id AND s.code = 'place_category' WHERE t.code = 'archery_club'"
    ).fetchone()
    assert rows[0]["target_id"] == term["id"]
    assert rows[0]["new_values"] == {"code": "archery_club"}
    # The add keeps one spelling in the case and the spaces, and refuses the wrong
    # shape and the duplicate. The word is a new one, because the word of the first
    # check is in the list now.
    out = service.add_category(conn, family_bot, "  FENCING_CLUB  ")
    assert out["category"] == "fencing_club"
    assert code_of(service.add_category, conn, family_bot, "archery club") == "invalid_input"
    assert code_of(service.add_category, conn, family_bot, "archery-club") == "invalid_input"
    assert code_of(service.add_category, conn, family_bot, "1club") == "invalid_input"
    assert code_of(service.add_category, conn, family_bot, "fencing_club") == "invalid_input"
    assert code_of(service.add_category, conn, family_bot, "  ") == "invalid_input"
    # The role of a member link keeps one spelling in the add and the update, and
    # the spaces-only value clears it.
    out = service.add_relation(
        conn, family_bot, ids["yara"], "member_of", ids["gym"], role="  COACH  X "
    )
    assert out["relation"]["role"] == "coach x"
    rel = out["relation"]["id"]
    out = service.update_relation(conn, family_bot, rel, role=" Trainer ")
    assert out["role"] == "trainer"
    out = service.update_relation(conn, family_bot, rel, role="   ")
    assert out["role"] is None


def test_near_people(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    # The list of a person holds the housemates and the other end of the active
    # relations.
    near = {p["id"] for p in service.near_people(conn, family_bot, ids["jan"], "person")}
    assert near == {
        ids["sanne"],
        ids["noa"],
        ids["daan"],
        ids["finn"],
        ids["hendrik"],
        ids["maria"],
    }
    # The list of a place is the people near the members, not the members. The list
    # feeds the form that adds a member, so a current member is left out.
    near = {p["id"] for p in service.near_people(conn, family_bot, ids["daycare"], "place")}
    assert ids["yara"] not in near and ids["daan"] not in near
    # The parents of the pupils and a housemate of a pupil.
    assert {ids["jan"], ids["sanne"], ids["dana"], ids["noa"]} <= near
    # The list holds at most fifty people.
    anchor = person(conn, family_bot, name="Cap Anchor")
    for i in range(55):
        other = person(conn, family_bot, name=f"Cap B {i:02d}")
        service.add_relation(conn, family_bot, anchor, "knows", other)
    assert len(service.near_people(conn, family_bot, anchor, "person")) == 50
    # Leak rule: the list hides the people the key cannot see. A key that sees Noa
    # and Daan, not Jan or Sanne.
    all_ids = {"jan": ids["jan"], "noa": ids["noa"], "daan": ids["daan"], "sanne": ids["sanne"]}
    key = custom_scope(all_ids, ["noa", "daan"])
    near = service.near_people(conn, key, ids["noa"], "person")
    assert [p["id"] for p in near] == [ids["daan"]]


def test_delete_relation(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    # Leak rule: the hidden end gives the generic not_found, the same as an unknown
    # ID. The leak key sees Noa, not Jan.
    leak = scope_of("leak")
    rid = rel_id(conn, ids["jan"], ids["noa"])
    with pytest.raises(service.StoreError) as hidden:
        service.delete_relation(conn, leak, rid)
    with pytest.raises(service.StoreError) as unknown:
        service.delete_relation(conn, leak, "00000000-0000-0000-0000-000000000000")
    assert hidden.value.code == unknown.value.code == "not_found"
    assert hidden.value.message == unknown.value.message
    # The delete works for a key that sees both ends.
    service.add_relation(conn, leak, ids["noa"], "knows", ids["daan"])
    rid = rel_id(conn, ids["noa"], ids["daan"])
    assert service.delete_relation(conn, leak, rid) == {"deleted": rid}
    # The delete removes the row, and writes the full copy to the audit.
    rid = rel_id(conn, ids["jan"], ids["noa"])
    assert service.delete_relation(conn, family_bot, rid) == {"deleted": rid}
    assert conn.execute("SELECT 1 FROM relations WHERE id = %s", (rid,)).fetchone() is None
    rows = audit(conn, family_bot.key_id, "delete_relation")
    assert len(rows) == 1 and rows[0]["action"] == "delete" and rows[0]["target_type"] == "relation"
    old = rows[0]["old_values"]
    assert old["subject_id"] == ids["jan"] and old["predicate"] == "parent"
    assert old["object_id"] == ids["noa"] and old["qualifier"] == "biological"
    assert old["start_date"] is None and old["end_date"] is None and old["source_id"] is None
    assert rows[0]["new_values"] is None


def test_delete_place(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    # The delete refuses a place with member links, and names the members.
    with pytest.raises(service.StoreError) as error:
        service.delete_place(conn, family_bot, ids["daycare"])
    assert error.value.code == "invalid_input"
    message = error.value.message
    assert "The place has links." in message
    assert "Daan Vos" in message and "Yara Haddad" in message
    assert conn.execute("SELECT 1 FROM entities WHERE id = %s", (ids["daycare"],)).fetchone()
    # The delete refuses a place with events, and names the events.
    place = service.set_place(conn, family_bot, name="Pool Hall", category="gym")["place"]["id"]
    events.add_event(conn, family_bot, name="Pool Gala", date=dt.date(2026, 7, 1), place_id=place)
    with pytest.raises(service.StoreError) as error:
        service.delete_place(conn, family_bot, place)
    assert "Events: Pool Gala." in error.value.message
    assert "The place has links." in error.value.message
    # The delete refuses a place with a note link, with the generic text.
    place = service.set_place(conn, family_bot, name="Quiet Hall", category="other")["place"]["id"]
    service.add_note(conn, family_bot, "The hall is full.", linked_ids=[place])
    with pytest.raises(service.StoreError) as error:
        service.delete_place(conn, family_bot, place)
    assert error.value.code == "invalid_input"
    assert error.value.message == "The place has links. Delete the links first."
    # The delete refuses a place with a suggestion link.
    place = service.set_place(conn, family_bot, name="Calm Hall", category="other")["place"]["id"]
    service.suggest(conn, family_bot, "data_correction", "A wrong word.", linked_ids=[place])
    with pytest.raises(service.StoreError) as error:
        service.delete_place(conn, family_bot, place)
    assert error.value.code == "invalid_input"
    # Leak rule: a holder the key cannot see gives the generic text. Jan is not
    # visible to the leak key, and the message must not name him.
    leak = scope_of("leak")
    place = service.set_place(conn, leak, name="Hidden Hall", category="gym")["place"]["id"]
    # A key that sees both Jan and the place makes the link.
    bridge = custom_scope({"jan": ids["jan"], "place": place}, ["jan", "place"], write=True)
    service.add_relation(conn, bridge, ids["jan"], "member_of", place)
    with pytest.raises(service.StoreError) as error:
        service.delete_place(conn, leak, place)
    assert error.value.code == "invalid_input"
    assert error.value.message == "The place has links. Delete the links first."
    assert "Jan" not in error.value.message
    # The delete of an empty place writes the full copy to the audit.
    place = service.set_place(conn, family_bot, name="Empty Hall", category="other")["place"]["id"]
    assert service.delete_place(conn, family_bot, place) == {"deleted": place}
    assert conn.execute("SELECT 1 FROM entities WHERE id = %s", (place,)).fetchone() is None
    rows = audit(conn, family_bot.key_id, "delete_place")
    assert len(rows) == 1 and rows[0]["action"] == "delete" and rows[0]["target_type"] == "entity"
    old = rows[0]["old_values"]
    assert old["name"] == "Empty Hall" and old["category"] == "other"
    assert old["properties"]["category"] == "other"
    assert rows[0]["new_values"] is None
