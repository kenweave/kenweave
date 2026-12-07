"""The leak rule, the note rule, the default label and the field rules. See docs/scopes.md."""

import pytest

from kenweave import service
from kenweave.scope import VISIBLE_CTE


def ids_of(answer: dict) -> set[str]:
    return {r["person"]["id"] for r in answer["items"]}


def visible_ids(conn, scope) -> set[str]:
    rows = conn.execute(
        f"WITH {VISIBLE_CTE} SELECT id FROM vis",  # noqa: S608
        {"labels": list(scope.label_ids)},
    ).fetchall()
    return {str(r["id"]) for r in rows}


# --- the leak rule ----------------------------------------------------------------------


def test_the_leak_rule_on_the_seed_family(conn, scope_of, ids):
    # A and C are in scope, B is not. B is the parent of A. C is the parent of B.
    # Noa (A) and Hendrik (C) are in scope, and Jan (B) is not.
    leak = scope_of("leak")
    assert ids_of(service.related(conn, leak, ids["noa"], "grandparent")) == set()
    # The same query with a wide scope finds the grandparents. The data did not change.
    family_bot = scope_of("family-bot")
    assert ids["hendrik"] in ids_of(service.related(conn, family_bot, ids["noa"], "grandparent"))
    # A base relation edge needs both ends in scope.
    assert ids_of(service.related(conn, leak, ids["noa"], "parent")) == set()
    assert ids_of(service.related(conn, leak, ids["hendrik"], "grandchild")) == set()
    # The start person outside the scope is not_found, the same as an unknown ID.
    with pytest.raises(service.StoreError) as error:
        service.related(conn, scope_of("leak"), ids["jan"], "child")
    assert error.value.code == "not_found"


@pytest.mark.parametrize(
    ("person", "relation", "visible", "expected_short"),
    [
        # The shared grandparents are hidden, so Noa and Mila are not cousins here.
        ("noa", "cousin", ["noa", "jan", "els", "mila"], set()),
        ("noa", "cousin", ["noa", "jan", "els", "mila", "maria"], {"mila"}),
        # The step-parent path goes through Tim. Tim is hidden.
        ("mila", "step_parent", ["mila", "els", "anna"], set()),
        ("mila", "step_sibling", ["mila", "els", "anna", "lars"], set()),
        ("mila", "step_sibling", ["mila", "tim", "anna", "lars"], {"lars"}),
        # Sanne is the middle person of the in-law path.
        ("jan", "parent_in_law", ["jan", "cor"], set()),
        ("jan", "parent_in_law", ["jan", "sanne", "cor"], {"cor"}),
        # The shared parent is hidden, so the store does not call them half-siblings.
        ("noa", "half_sibling", ["noa", "finn"], set()),
        ("noa", "parents_sibling", ["noa", "els", "hendrik"], set()),
    ],
)
def test_a_hidden_person_on_the_path_hides_the_result(
    conn, custom_scope, ids, names, person, relation, visible, expected_short
):
    # The leak rule, on the path: a hidden person on the path hides the result.
    scope = custom_scope(ids, visible)
    assert names(service.related(conn, scope, ids[person], relation)) == expected_short


# --- notes ------------------------------------------------------------------------------


def note_ids(conn, scope, person_id) -> set[str]:
    out = service.get_person(conn, scope, person_id, ["notes"])
    return {n["id"] for n in out.get("notes", [])}


def test_the_note_rule(conn, scope_of, ids):
    # note_both links Jan (family), Dana (daycare) and the party (daycare).
    family_bot, cos_bot = scope_of("family-bot"), scope_of("cos-bot")
    # A note with one hidden link is hidden: the daycare key sees only its own note.
    assert note_ids(conn, family_bot, ids["jan"]) == {ids["note_both"], ids["note_jan"]}
    assert note_ids(conn, cos_bot, ids["jan"]) == {ids["note_jan"]}
    # The hidden note does not show in the linked list of a visible one.
    out = service.get_person(conn, scope_of("family-bot"), ids["jan"], ["notes"])
    both = next(n for n in out["notes"] if n["id"] == ids["note_both"])
    assert {e["id"] for e in both["linked"]} == {ids["jan"], ids["dana"], ids["party"]}
    # Notes need the notes field.
    out = service.get_person(conn, scope_of("reader"), ids["dana"], ["notes"])
    assert "notes" not in out
    # A note with no links follows its own label.
    family_bot = scope_of("family-bot")
    made = service.add_note(conn, family_bot, "A note about nobody.")
    note_id = made["note"]["id"]
    assert note_id in visible_ids(conn, family_bot)
    assert note_id in visible_ids(conn, scope_of("cos-bot"))  # the label of the family bot: family
    assert note_id not in visible_ids(conn, scope_of("reader"))


# --- default label ----------------------------------------------------------------------


def test_the_default_label_rule(conn, scope_of, ids):
    # A new person gets the default label of the key that made it.
    family_bot, cos_bot, reader = scope_of("family-bot"), scope_of("cos-bot"), scope_of("reader")
    made = service.add_note(
        conn,
        family_bot,
        "A new neighbour.",
        new_people=[{"description": "the neighbour at number 6"}],
    )
    person = made["created_people"][0]
    assert person["name"] is None
    assert person["description"] == "the neighbour at number 6"
    # the family bot made it, and the cos bot shares the label family. The daycare-only key does
    # not.
    assert person["id"] in visible_ids(conn, family_bot)
    assert person["id"] in visible_ids(conn, cos_bot)
    assert person["id"] not in visible_ids(conn, reader)
    labels = conn.execute(
        "SELECT label_id FROM entity_labels WHERE entity_id = %s", (person["id"],)
    ).fetchall()
    assert [str(r["label_id"]) for r in labels] == [ids["label:family"]]
    # Another default label gives another view.
    leak, family_bot = scope_of("leak"), scope_of("family-bot")
    made = service.add_note(conn, leak, "A note.", new_people=[{"name": "Hidden Hank"}])
    hank = made["created_people"][0]["id"]
    assert hank in visible_ids(conn, leak)
    assert hank not in visible_ids(conn, family_bot)


# --- writes and fields ------------------------------------------------------------------


def test_writes_and_fields(conn, scope_of, ids, custom_scope):
    # A read key cannot write.
    cos_bot = scope_of("cos-bot")
    with pytest.raises(service.StoreError) as error:
        service.add_relation(conn, cos_bot, ids["noa"], "knows", ids["mila"])
    assert error.value.code == "read_only"
    with pytest.raises(service.StoreError) as error:
        service.add_note(conn, cos_bot, "text")
    assert error.value.code == "read_only"
    # Leak rule: a hidden ID gives the same error as an unknown ID.
    leak = scope_of("leak")
    unknown = "00000000-0000-7000-8000-000000000000"
    errors = []
    for other in (ids["jan"], unknown):  # Jan is real but hidden from this key
        with pytest.raises(service.StoreError) as error:
            service.add_relation(conn, leak, ids["noa"], "knows", other)
        errors.append((error.value.code, error.value.message))
    assert errors[0] == errors[1]
    for other in (ids["jan"], unknown):
        with pytest.raises(service.StoreError) as error:
            service.add_note(conn, leak, "text", linked_ids=[other])
        errors.append((error.value.code, error.value.message))
    assert len(set(errors)) == 1
    # The field rules: a key without the field group gets forbidden_field.
    with pytest.raises(service.StoreError) as error:
        service.related(conn, scope_of("reader"), ids["yara"], "parent")
    assert error.value.code == "forbidden_field"
    # Jan and Sanne are married. This key can write but cannot read relations.
    scope = custom_scope(ids, ["jan", "sanne"], fields=("gender",), write=True)
    with pytest.raises(service.StoreError) as error:
        service.add_relation(conn, scope, ids["jan"], "spouse", ids["sanne"])
    assert error.value.code == "forbidden_field"
    # get_person hides the fields that the key cannot read.
    family_bot = service.get_person(
        conn, scope_of("family-bot"), ids["jan"], ["channels", "household"]
    )
    assert family_bot["person"]["gender"] == "male"
    assert family_bot["person"]["birthday"] == "1980-05-14"
    assert family_bot["channels"][0]["preferred"] is True
    assert family_bot["households"][0]["address"]["street"] == "Linden Street 4"
    cos_bot = service.get_person(conn, scope_of("cos-bot"), ids["jan"], ["channels", "household"])
    assert "gender" not in cos_bot["person"]
    assert "birthday" not in cos_bot["person"]
    assert "properties" not in cos_bot["person"]
    assert "channels" not in cos_bot
    assert "households" not in cos_bot
    # Leak rule: get_person does not return a hidden person or a non-person.
    for hidden in (ids["jan"], ids["h_linden"], ids["daycare"]):
        with pytest.raises(service.StoreError) as error:
            service.get_person(conn, scope_of("leak"), hidden)
        assert error.value.code == "not_found"
    with pytest.raises(service.StoreError):
        service.get_person(conn, scope_of("family-bot"), ids["h_linden"])
    # The relations in get_person need both ends in scope.
    leak = service.get_person(conn, scope_of("leak"), ids["noa"], ["relations"])
    assert leak["relations"] == []
    family_bot = service.get_person(conn, scope_of("family-bot"), ids["noa"], ["relations"])
    parents = [r for r in family_bot["relations"] if r["predicate"] == "parent"]
    assert {r["other"]["id"] for r in parents} == {ids["jan"], ids["sanne"]}
    assert all(r["direction"] == "incoming" for r in parents)
    # The alias users are filtered by scope.
    scope = custom_scope(ids, ["hendrik", "noa"], fields=("relations",))
    aliases = service.get_person(conn, scope, ids["hendrik"])["person"]["aliases"]
    assert [u["id"] for u in aliases[0]["used_by"]] == [ids["noa"]]
    # Mila has two households with dates.
    out = service.get_person(conn, scope_of("family-bot"), ids["mila"], ["household"])
    assert [(h["place"]["name"], h["start_date"]) for h in out["households"]] == [
        ("Park Road 9", "2023-07-01"),
        ("Canal Lane 12", "2024-01-01"),
    ]
    # Without the gender field, the words are neutral.
    family_bot = service.related(conn, scope_of("family-bot"), ids["finn"], "parent")
    labels = {r["person"]["id"]: r["label"] for r in family_bot["items"]}
    # Jan is male, Karin has the gender other.
    assert labels == {ids["jan"]: "father", ids["karin"]: "parent"}
    cos_bot = service.related(conn, scope_of("cos-bot"), ids["finn"], "parent")
    assert {r["label"] for r in cos_bot["items"]} == {"parent"}


# --- gender words -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("person", "relation", "expected"),
    [
        ("noa", "grandparent", {"grandfather", "grandmother"}),
        ("hendrik", "grandchild", {"granddaughter", "grandson"}),
        ("noa", "parents_sibling", {"aunt"}),
        ("els", "siblings_child", {"niece", "nephew"}),
        ("finn", "half_sibling", {"half-sister", "half-brother"}),
        ("mila", "step_parent", {"stepmother"}),
        ("jan", "parent_in_law", {"father-in-law"}),
        ("lars", "step_sibling", {"stepsister"}),
        # An empty gender gets the neutral word: Yara has no gender, Lars has the gender other.
        ("dana", "child", {"child"}),
        ("mila", "step_sibling", {"step-sibling"}),
    ],
)
def test_gender_words(conn, scope_of, ids, person, relation, expected):
    answer = service.related(conn, scope_of("family-bot"), ids[person], relation)
    assert {r["label"] for r in answer["items"]} == expected
