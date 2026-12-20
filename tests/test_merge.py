"""merge_person (docs/plans/done/phase-1-plan.md, section 7)."""

import datetime as dt

import pytest

from kenweave import service
from kenweave.merge import merge_person, merge_preview

D = dt.date


def person(conn, scope, **kw):
    return service.create_person(conn, scope, **kw)["person"]["id"]


def merge(conn, scope, keep, gone, **kw):
    return merge_person(conn, scope, keep, gone, **kw)


def code_of(*args, **kw):
    with pytest.raises(service.StoreError) as error:
        merge_person(*args, **kw)
    return error.value.code


def fields(conn, pid):
    return conn.execute("SELECT * FROM entities WHERE id = %s", (pid,)).fetchone()


def exists(conn, pid):
    return fields(conn, pid) is not None


def rels(conn, pid):
    rows = conn.execute(
        "SELECT * FROM relations WHERE subject_id = %s OR object_id = %s", (pid, pid)
    ).fetchall()
    return rows


# --- fields ------------------------------------------------------------------------------


def test_empty_fields_are_filled_and_the_merged_record_is_gone(conn, scope_of):
    family_bot = scope_of("family-bot")
    keep = person(conn, family_bot, name="Pat Merge")
    gone = person(conn, family_bot, name="Pat Merge", gender="other", birthday=D(1990, 2, 3))
    out = merge(conn, family_bot, keep, gone)
    assert out["status"] == "merged" and out["person"]["id"] == keep
    row = fields(conn, keep)
    assert row["gender"] == "other" and row["birthday"] == D(1990, 2, 3)
    assert not exists(conn, gone)
    with pytest.raises(service.StoreError) as error:
        service.get_person(conn, family_bot, gone)
    assert error.value.code == "not_found"


def test_names_that_differ_in_case_or_accents_are_the_same(conn, scope_of):
    family_bot = scope_of("family-bot")
    keep = person(conn, family_bot, name="José Merge")
    gone = person(conn, family_bot, name="jose merge")
    assert merge(conn, family_bot, keep, gone)["status"] == "merged"
    assert fields(conn, keep)["display_name"] == "José Merge"
    assert service.get_person(conn, family_bot, keep)["person"]["aliases"] == []


def test_a_conflict_changes_nothing_and_resolve_picks_a_side(conn, scope_of):
    family_bot = scope_of("family-bot")
    keep = person(conn, family_bot, name="Sam One", gender="male", birthday=D(1980, 1, 1))
    gone = person(conn, family_bot, name="Sam Two", gender="female", birthday=D(1981, 1, 1))
    out = merge(conn, family_bot, keep, gone)
    assert out["status"] == "conflict"
    assert {c["field"]: (c["keep"], c["merge"]) for c in out["conflicts"]} == {
        "name": ("Sam One", "Sam Two"),
        "gender": ("male", "female"),
        "birthday": ("1980-01-01", "1981-01-01"),
    }
    assert exists(conn, gone) and fields(conn, keep)["display_name"] == "Sam One"
    audit = conn.execute("SELECT count(*) AS n FROM audit_log WHERE tool = 'merge_person'")
    assert audit.fetchone()["n"] == 0
    out = merge(
        conn,
        family_bot,
        keep,
        gone,
        resolve={"name": "merge", "gender": "keep", "birthday": "merge"},
    )
    assert out["status"] == "merged"
    row = fields(conn, keep)
    assert (row["display_name"], row["gender"], row["birthday"]) == (
        "Sam Two",
        "male",
        D(1981, 1, 1),
    )
    # The name that lost stays as a nickname, so a search finds it.
    found = service.find_person(conn, family_bot, query="Sam One")
    assert found[0]["person"]["id"] == keep and found[0]["matched_on"] == "nickname"


def test_resolve_keep_keeps_the_staying_name_and_adds_the_other_as_nickname(conn, scope_of):
    family_bot = scope_of("family-bot")
    keep = person(conn, family_bot, name="Kim Alpha")
    gone = person(conn, family_bot, name="Kim Beta")
    assert merge(conn, family_bot, keep, gone, resolve={"name": "keep"})["status"] == "merged"
    assert service.find_person(conn, family_bot, query="Kim Beta")[0]["matched_on"] == "nickname"


def test_a_birthday_without_a_year(conn, scope_of):
    family_bot = scope_of("family-bot")
    keep = person(conn, family_bot, name="Bd One", birthday=D(1990, 5, 6))
    gone = person(conn, family_bot, name="Bd One", birthday_no_year="--05-06")
    assert merge(conn, family_bot, keep, gone)["status"] == "merged"
    assert fields(conn, keep)["birthday"] == D(1990, 5, 6)
    keep = person(conn, family_bot, name="Bd Two", birthday_no_year="--05-06")
    gone = person(conn, family_bot, name="Bd Two", birthday=D(1991, 5, 6))
    merge(conn, family_bot, keep, gone)
    row = fields(conn, keep)
    assert row["birthday"] == D(1991, 5, 6) and "birthday_no_year" not in row["properties"]
    keep = person(conn, family_bot, name="Bd Three", birthday_no_year="--05-06")
    gone = person(conn, family_bot, name="Bd Three", birthday_no_year="--07-08")
    assert merge(conn, family_bot, keep, gone)["conflicts"][0]["field"] == "birthday"


def test_an_unnamed_person_merges_into_a_named_one(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    named = person(conn, family_bot, name="Daycare Dad")
    out = merge(conn, family_bot, named, ids["unnamed"])
    assert out["status"] == "merged"
    got = service.get_person(conn, family_bot, named)["person"]
    assert got["name"] == "Daycare Dad" and got["description"] == "the father from the daycare"
    # The relation to Yara moved with the merge.
    parents = service.related(conn, family_bot, ids["yara"], "parent")["items"]
    assert named in {p["person"]["id"] for p in parents}


def test_descriptions_that_differ_are_a_conflict(conn, scope_of):
    family_bot = scope_of("family-bot")
    a = person(conn, family_bot, name="Desc", description="one")
    b = person(conn, family_bot, name="Desc", description="two")
    assert merge(conn, family_bot, a, b)["conflicts"] == [
        {"field": "description", "keep": "one", "merge": "two"}
    ]
    assert merge(conn, family_bot, a, b, resolve={"description": "merge"})["status"] == "merged"
    assert fields(conn, a)["properties"]["description"] == "two"


def test_the_name_parts_are_fields_that_can_disagree(conn, scope_of):
    family_bot = scope_of("family-bot")
    # A part that both records have, with different values, is a conflict, as the gender.
    keep = person(conn, family_bot, name="Ada Merge", middle_name="Ada")
    gone = person(conn, family_bot, name="Ada Merge", middle_name="Ida")
    out = merge(conn, family_bot, keep, gone)
    assert out["status"] == "conflict"
    assert {c["field"]: (c["keep"], c["merge"]) for c in out["conflicts"]} == {
        "middle_name": ("Ada", "Ida"),
    }
    # The resolve picks a side, and the chosen value goes to the remaining person.
    out = merge(conn, family_bot, keep, gone, resolve={"middle_name": "merge"})
    assert out["status"] == "merged"
    assert fields(conn, keep)["middle_name"] == "Ida"
    got = service.get_person(conn, family_bot, keep)["person"]
    assert got["middle_name"] == "Ida"
    # A part that only one record has goes to the remaining person, without a conflict.
    keep = person(conn, family_bot, name="Bela Merge")
    gone = person(conn, family_bot, name="Bela Merge", given_name="Bela")
    out = merge(conn, family_bot, keep, gone)
    assert out["status"] == "merged"
    assert fields(conn, keep)["given_name"] == "Bela"


def test_vcard_uid_of_the_staying_record_wins_and_never_conflicts(conn, scope_of):
    family_bot = scope_of("family-bot")
    a = person(conn, family_bot, name="Uid", vcard_uid="uid-a")
    b = person(conn, family_bot, name="Uid", vcard_uid="uid-b")
    c = person(conn, family_bot, name="Uid")
    d = person(conn, family_bot, name="Uid", vcard_uid="uid-d")
    assert merge(conn, family_bot, a, b)["status"] == "merged"
    assert fields(conn, a)["properties"]["vcard_uid"] == "uid-a"
    assert merge(conn, family_bot, c, d)["status"] == "merged"
    assert fields(conn, c)["properties"]["vcard_uid"] == "uid-d"


# --- relations ---------------------------------------------------------------------------


def test_relations_move_and_the_relation_between_the_two_is_deleted(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    keep, gone = (
        person(conn, family_bot, name="Rel Same"),
        person(conn, family_bot, name="Rel Same"),
    )
    kid = person(conn, family_bot, name="Rel Kid")
    service.add_relation(conn, family_bot, gone, "parent", kid, qualifier="biological")
    service.add_relation(conn, family_bot, ids["jan"], "knows", gone)
    service.add_relation(conn, family_bot, keep, "spouse", gone)
    out = merge(conn, family_bot, keep, gone)
    assert out["moved"]["relations"] == 2
    assert {r["predicate"] for r in rels(conn, keep)} == {"parent", "knows"}
    assert (
        rels(conn, kid)[0]["subject_id"]
        == conn.execute("SELECT %s::uuid AS k", (keep,)).fetchone()["k"]
    )
    deleted = conn.execute(
        "SELECT old_values FROM audit_log WHERE tool = 'merge_person' AND action = 'delete'"
        " AND target_type = 'relation'"
    ).fetchall()
    assert any(d["old_values"]["predicate"] == "spouse" for d in deleted)


def test_a_symmetric_relation_keeps_the_smaller_id_as_subject(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    pool = [person(conn, family_bot, name=f"Sym {i}") for i in range(4)]
    other = person(conn, family_bot, name="Sym Other")
    gone = max(pool + [other])  # make the order of the IDs matter in both directions
    keep = min(pool + [other])
    third = next(p for p in pool + [other] if p not in (gone, keep))
    service.add_relation(conn, family_bot, gone, "sibling", third)
    merge(conn, family_bot, keep, gone, resolve={"name": "keep"})
    row = rels(conn, keep)[0]
    assert str(row["subject_id"]) < str(row["object_id"])


def test_a_duplicate_relation_joins_and_fills_empty_fields(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    keep, gone = person(conn, family_bot, name="Dup A"), person(conn, family_bot, name="Dup A")
    service.add_relation(conn, family_bot, keep, "member_of", ids["gym"])
    service.add_relation(conn, family_bot, gone, "member_of", ids["gym"], role="coach")
    service.add_relation(conn, family_bot, keep, "parent", ids["noa"])
    service.add_relation(conn, family_bot, gone, "parent", ids["noa"], qualifier="adoptive")
    assert merge(conn, family_bot, keep, gone)["status"] == "merged"
    got = {r["predicate"]: r for r in rels(conn, keep)}
    assert got["member_of"]["role"] == "coach" and got["parent"]["qualifier"] == "adoptive"
    assert len(rels(conn, keep)) == 2


def test_a_duplicate_with_different_values_is_a_conflict(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    keep, gone = person(conn, family_bot, name="Con A"), person(conn, family_bot, name="Con A")
    service.add_relation(conn, family_bot, keep, "member_of", ids["gym"], role="coach")
    service.add_relation(conn, family_bot, gone, "member_of", ids["gym"], role="trainer")
    out = merge(conn, family_bot, keep, gone)
    assert out["status"] == "conflict" and exists(conn, gone)
    item = out["conflicts"][0]
    assert item["field"] == "relations" and item["other"]["id"] == ids["gym"]
    assert (item["relation_field"], item["keep"], item["merge"]) == ("role", "coach", "trainer")
    merge(conn, family_bot, keep, gone, resolve={"relations": "merge"})
    assert rels(conn, keep)[0]["role"] == "trainer"


def test_a_conflict_with_resolve_keep(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    keep, gone = person(conn, family_bot, name="Con B"), person(conn, family_bot, name="Con B")
    service.add_relation(conn, family_bot, keep, "member_of", ids["gym"], role="coach")
    service.add_relation(conn, family_bot, gone, "member_of", ids["gym"], role="trainer")
    merge(conn, family_bot, keep, gone, resolve={"relations": "keep"})
    assert rels(conn, keep)[0]["role"] == "coach"


def test_a_hidden_duplicate_end_is_resolved_without_a_report(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    keep, gone = person(conn, family_bot, name="Hid A"), person(conn, family_bot, name="Hid A")
    service.add_relation(conn, family_bot, keep, "member_of", ids["gym"], role="coach")
    service.add_relation(conn, family_bot, gone, "member_of", ids["gym"], role="trainer")
    # This key sees both people, but not the gym.
    scope = custom_scope(ids, [], fields=("gender", "birthday", "channels", "relations", "notes"),
                         write=True)  # fmt: skip
    for pid in (keep, gone):
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
            (pid, scope.label_ids[0]),
        )
    # Plan line 117: a merge where the merged record has a label the key does not
    # hold is refused. The family label of the creation goes from the merged record,
    # so the merge goes through.
    conn.execute(
        "DELETE FROM entity_labels WHERE entity_id = %s AND label_id = %s",
        (gone, ids["label:family"]),
    )
    out = merge(conn, scope, keep, gone)
    assert out["status"] == "merged"
    assert out["moved"]["relations"] == 0  # the gym is hidden, so it is not counted
    assert rels(conn, keep)[0]["role"] == "coach"


def test_source_ids_follow_the_merge(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    keep, gone = person(conn, family_bot, name="Src A"), person(conn, family_bot, name="Src A")
    rel = service.add_relation(conn, family_bot, ids["jan"], "knows", ids["sanne"], source_id=gone)
    note = service.add_note(conn, family_bot, "Gone told us.", source_id=gone)["note"]
    merge(conn, family_bot, keep, gone)
    row = conn.execute("SELECT source_id FROM relations WHERE id = %s", (rel["relation"]["id"],))
    assert str(row.fetchone()["source_id"]) == keep
    row = conn.execute("SELECT source_id FROM notes WHERE entity_id = %s", (note["id"],))
    assert str(row.fetchone()["source_id"]) == keep


# --- other data --------------------------------------------------------------------------


def test_aliases_users_channels_and_notes(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    keep, gone = person(conn, family_bot, name="Oth A"), person(conn, family_bot, name="Oth A")
    user = person(conn, family_bot, name="Alias User")
    service.set_aliases(
        conn,
        family_bot,
        keep,
        [{"name": "Opa A", "kind": "alias", "language": "nl", "used_by": [user]}],
    )
    service.set_aliases(
        conn,
        family_bot,
        gone,
        [
            {"name": "opa a", "kind": "alias", "language": "nl", "used_by": [ids["noa"]]},
            {"name": "Grandpa", "kind": "alias", "language": "en", "used_by": []},
        ],
    )
    service.set_channels(
        conn,
        family_bot,
        keep,
        [{"kind": "phone", "value": "+31 1", "preferred": True}],
    )
    service.set_channels(
        conn,
        family_bot,
        gone,
        [
            {"kind": "phone", "value": "+31 1", "preferred": False},
            {"kind": "mail", "value": "a@example.invalid", "preferred": True},
        ],
    )
    note = service.add_note(conn, family_bot, "About both.", linked_ids=[keep, gone])["note"]
    note2 = service.add_note(conn, family_bot, "About gone.", linked_ids=[gone, ids["jan"]])["note"]
    # The merged person also uses an alias of someone else.
    service.set_aliases(
        conn, family_bot, ids["jan"], [{"name": "Jan alias", "kind": "alias", "used_by": [gone]}]
    )
    out = merge(conn, family_bot, keep, gone)
    assert out["moved"]["notes"] == 2 and out["moved"]["channels"] == 2
    got = service.get_person(conn, family_bot, keep, ["channels", "notes"])
    aliases = {(a["name"].lower(), a["language"]): a for a in got["person"]["aliases"]}
    assert set(aliases) == {("opa a", "nl"), ("grandpa", "en")}
    assert {u["id"] for u in aliases[("opa a", "nl")]["used_by"]} == {user, ids["noa"]}
    assert [(c["kind"], c["preferred"]) for c in got["channels"]] == [
        ("phone", True),
        ("mail", False),
    ]
    assert {n["id"] for n in got["notes"]} == {note["id"], note2["id"]}
    assert (
        conn.execute(
            "SELECT count(*) AS n FROM note_links WHERE note_id = %s AND entity_id = %s",
            (note["id"], keep),
        ).fetchone()["n"]
        == 1
    )
    jan = service.get_person(conn, family_bot, ids["jan"])["person"]["aliases"]
    assert keep in {u["id"] for a in jan for u in a["used_by"]}


def test_a_preferred_channel_moves_if_the_staying_record_has_none(conn, scope_of):
    family_bot = scope_of("family-bot")
    keep, gone = person(conn, family_bot, name="Ch A"), person(conn, family_bot, name="Ch A")
    service.set_channels(
        conn, family_bot, gone, [{"kind": "phone", "value": "+31 9", "preferred": True}]
    )
    merge(conn, family_bot, keep, gone)
    got = service.get_person(conn, family_bot, keep, ["channels"])["channels"]
    # The number is kept in the normal form: a '+', then the digits only.
    assert got == [{"kind": "phone", "value": "+319", "preferred": True}]


def test_a_merge_with_a_label_the_key_does_not_hold_is_refused(conn, scope_of, ids):
    # Plan line 117 of the multi-user plan (step 3): the staying record gets only
    # the labels of the merged record that the key holds. A merge where the merged
    # record has other labels waits for the proposals of a later plan. Until then,
    # the store refuses it with the same answer as a hidden record.
    family_bot = scope_of("family-bot")
    keep, gone = person(conn, family_bot, name="Lab A"), person(conn, family_bot, name="Lab A")
    # A label that the family bot does not hold.
    conn.execute(
        "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
        (gone, ids["label:leak-test"]),
    )
    assert code_of(conn, family_bot, keep, gone) == "not_found"
    # The preview gives the same answer: the check is one helper for both.
    with pytest.raises(service.StoreError) as error:
        merge_preview(conn, family_bot, keep, gone)
    assert error.value.code == "not_found"
    # Nothing changed: both records stay, with their labels.
    assert exists(conn, keep) and exists(conn, gone)
    got = {
        str(r["label_id"])
        for r in conn.execute("SELECT label_id FROM entity_labels WHERE entity_id = %s", (gone,))
    }
    assert got == {ids["label:family"], ids["label:leak-test"]}


# --- scope -------------------------------------------------------------------------------


def test_refusals(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    a, b = person(conn, family_bot, name="Ref A"), person(conn, family_bot, name="Ref A")
    assert code_of(conn, scope_of("cos-bot"), a, b) == "read_only"
    assert code_of(conn, family_bot, a, a) == "invalid_input"
    assert code_of(conn, family_bot, a, b, resolve={"nope": "keep"}) == "invalid_input"
    assert code_of(conn, family_bot, a, b, resolve={"name": "both"}) == "invalid_input"
    assert code_of(conn, family_bot, a, ids["gym"]) == "not_found"
    assert code_of(conn, family_bot, a, "not-a-uuid") == "not_found"
    partial = custom_scope(ids, ["jan", "els"], fields=("relations", "gender"), write=True)
    assert code_of(conn, partial, ids["jan"], ids["els"]) == "forbidden_field"
    narrow = custom_scope(
        ids, ["jan"], fields=("gender", "birthday", "channels", "relations", "notes"), write=True
    )
    assert code_of(conn, narrow, ids["jan"], ids["els"]) == "not_found"
    assert code_of(conn, narrow, ids["els"], ids["jan"]) == "not_found"


def test_a_failed_merge_changes_nothing(conn, scope_of):
    family_bot = scope_of("family-bot")
    a, b = person(conn, family_bot, name="Fail A"), person(conn, family_bot, name="Fail B")
    before = conn.execute("SELECT count(*) AS n FROM audit_log").fetchone()["n"]
    assert merge(conn, family_bot, a, b)["status"] == "conflict"
    assert conn.execute("SELECT count(*) AS n FROM audit_log").fetchone()["n"] == before
    assert exists(conn, b)


def test_the_leak_rule_holds_after_a_merge(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    # Jan is hidden from this key. A merged record must not open a path through Jan.
    gone = person(conn, family_bot, name="Leak Gone")
    keep = person(conn, family_bot, name="Leak Keep")
    service.add_relation(conn, family_bot, ids["jan"], "parent", gone)
    service.add_relation(conn, family_bot, ids["hendrik"], "parent", ids["jan"])
    wide = custom_scope(
        ids, [], fields=("gender", "birthday", "channels", "relations", "notes"), write=True
    )
    for pid in (keep, gone, ids["hendrik"]):
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)"
            " ON CONFLICT DO NOTHING",
            (pid, wide.label_ids[0]),
        )
    # Plan line 117: a merge where the merged record has a label the key does not
    # hold is refused. The family label of the creation goes from the merged record,
    # so the merge goes through. The staying record keeps the family label, and the
    # family bot sees the path at the end of the test.
    conn.execute(
        "DELETE FROM entity_labels WHERE entity_id = %s AND label_id = %s",
        (gone, ids["label:family"]),
    )
    out = merge(conn, wide, keep, gone, resolve={"name": "keep"})
    assert out["moved"]["relations"] == 0
    assert service.related(conn, wide, keep, "grandparent")["items"] == []
    assert service.related(conn, wide, keep, "parent")["items"] == []
    # the family bot sees the path.
    assert ids["hendrik"] in {
        r["person"]["id"] for r in service.related(conn, family_bot, keep, "grandparent")["items"]
    }


# --- audit -------------------------------------------------------------------------------


def test_audit_rows(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    keep = person(conn, family_bot, name="Aud A")
    gone = person(conn, family_bot, name="Aud A", gender="female")
    kid = person(conn, family_bot, name="Aud Kid")
    rel = service.add_relation(conn, family_bot, gone, "parent", kid)["relation"]["id"]
    service.set_channels(conn, family_bot, gone, [{"kind": "phone", "value": "+31 5"}])
    merge(conn, family_bot, keep, gone)
    rows = conn.execute(
        "SELECT action, target_type, target_id, old_values, new_values FROM audit_log"
        " WHERE tool = 'merge_person' ORDER BY id"
    ).fetchall()
    by = {(r["action"], r["target_type"]): r for r in rows}
    assert str(by[("merge", "entity")]["target_id"]) == keep
    assert by[("merge", "entity")]["new_values"]["merged_id"] == gone
    assert by[("merge", "entity")]["new_values"]["gender"] == "female"
    snapshot = by[("delete", "entity")]["old_values"]
    assert str(by[("delete", "entity")]["target_id"]) == gone
    assert snapshot["person"]["gender"] == "female" and snapshot["relations"] == [rel]
    assert snapshot["channels"] == [{"kind": "phone", "value": "+315", "preferred": False}]
    moved = by[("update", "relation")]
    assert str(moved["target_id"]) == rel and moved["new_values"]["subject_id"] == keep
