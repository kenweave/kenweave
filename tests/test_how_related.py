"""The how_related tool, with the seed family. See docs/mcp-tools.md#how_related."""

import uuid

import pytest

from kenweave import kinship, service
from kenweave.derived import QUERIES


@pytest.fixture
def how(conn, scope_of, ids):
    def run(a: str, b: str, scope=None) -> dict:
        return kinship.how_related(conn, scope or scope_of("family-bot"), ids[a], ids[b])

    return run


@pytest.fixture
def rik(conn, scope_of, ids):
    """Rik, the new husband of Els. Els and Tim divorced in 2023."""
    family_bot = scope_of("family-bot")
    made = service.add_note(
        conn, family_bot, "Els married Rik.", new_people=[{"name": "Rik Smit", "gender": "male"}]
    )
    rik_id = made["created_people"][0]["id"]
    service.add_relation(conn, family_bot, rik_id, "spouse", ids["els"])
    return rik_id


def test_the_spouse_of_a_sister_is_a_brother_in_law(conn, scope_of, ids, rik):
    # The case of 2026-11-18: a small model called the husband of a sister a brother.
    answer = kinship.how_related(conn, scope_of("family-bot"), rik, ids["jan"])
    assert answer["found"] is True
    assert answer["relation"] == "sibling_in_law"
    assert answer["label"] == "brother-in-law"
    assert answer["sentence"] == "Rik Smit is the brother-in-law of Jan Vos."
    assert [(p["from"]["name"], p["relation"], p["label"]) for p in answer["path"]] == [
        ("Rik Smit", "spouse", "husband"),
        ("Els Vos", "sibling", "sister"),
    ]
    assert answer["path"][-1]["to"]["id"] == ids["jan"]


def test_the_in_laws_of_rik_in_the_other_direction(conn, scope_of, ids, rik):
    family_bot = scope_of("family-bot")
    jan = kinship.how_related(conn, family_bot, ids["jan"], rik)
    assert (jan["relation"], jan["label"]) == ("sibling_in_law", "brother-in-law")
    assert jan["sentence"] == "Jan Vos is the brother-in-law of Rik Smit."
    hendrik = kinship.how_related(conn, family_bot, ids["hendrik"], rik)
    assert (hendrik["relation"], hendrik["label"]) == ("parent_in_law", "father-in-law")
    son = kinship.how_related(conn, family_bot, rik, ids["maria"])
    assert (son["relation"], son["label"]) == ("child_in_law", "son-in-law")


@pytest.mark.parametrize(
    ("a", "b", "relation", "word"),
    [
        ("jan", "noa", "parent", "father"),
        ("noa", "jan", "child", "daughter"),
        ("karin", "finn", "parent", "parent"),  # gender other: the neutral word
        ("noa", "daan", "sibling", "sister"),
        ("finn", "noa", "half_sibling", "half-brother"),
        ("jan", "sanne", "spouse", "husband"),
        ("mila", "hendrik", "grandchild", "granddaughter"),
        ("els", "noa", "parents_sibling", "aunt"),
        ("noa", "mila", "cousin", "cousin"),
        ("anna", "mila", "step_parent", "stepmother"),
        ("ria", "sanne", "step_parent", "stepmother"),
        ("lars", "mila", "step_sibling", "step-sibling"),
        # The grandchildren of a spouse, and the inverse. Sanne is Ria's step-child and the
        # parent of Noa and Daan, so Noa and Daan are Ria's step-grandchildren.
        ("noa", "ria", "step_grandchild", "step-granddaughter"),
        ("ria", "noa", "step_grandparent", "step-grandmother"),
        ("daan", "ria", "step_grandchild", "step-grandson"),
        ("ria", "daan", "step_grandparent", "step-grandmother"),
        ("hendrik", "sanne", "parent_in_law", "father-in-law"),
        ("sanne", "hendrik", "child_in_law", "daughter-in-law"),
        ("els", "sanne", "sibling_in_law", "sister-in-law"),
    ],
)
def test_the_closest_relation_name(how, a, b, relation, word):
    answer = how(a, b)
    assert (answer["relation"], answer["label"]) == (relation, word)
    assert answer["found"] is True
    assert answer["path"]


def test_a_path_with_no_name_still_has_a_sentence(how):
    # Tim and Els divorced, so only their daughter links them.
    answer = how("tim", "els")
    assert answer["found"] is True
    assert answer["relation"] is None
    assert answer["label"] is None
    assert answer["sentence"] == "Tim Bakker is related to Els Vos through Mila Bakker."


def test_one_step_with_the_step_qualifier_gets_the_name(how):
    # Ria has the qualifier step on her parent relation to Sanne. Sanne is the step-child
    # of Ria, so the relation has a name and the word uses the step form with the gender.
    answer = how("sanne", "ria")
    assert answer["relation"] == "step_child"
    assert answer["label"] == "stepdaughter"
    assert answer["sentence"] == "Sanne Mulder is the stepdaughter of Ria Mulder."


def test_no_relation_found(how):
    answer = how("noa", "dana")
    assert answer == {
        "a": answer["a"],
        "b": answer["b"],
        "found": False,
        "relation": None,
        "label": None,
        "date": None,
        "sentence": "No relation found between Noa Vos and Dana Haddad.",
        "path": [],
        "household_hint": None,
        "place_hint": None,
    }


def test_a_path_longer_than_the_limit_is_no_relation(how):
    # Noa, Jan, Els, Mila, Tim, Anna, Lars: six steps.
    assert kinship.MAX_STEPS < 6
    assert how("noa", "lars")["found"] is False


def test_an_unnamed_person_shows_with_the_description(how):
    answer = how("unnamed", "yara")
    assert answer["sentence"] == "The father from the daycare is the parent of Yara Haddad."


def test_each_relation_has_a_priority():
    assert set(kinship.PRIORITY) == set(QUERIES)


# --- the leak rule ---------------------------------------------------------------------


def test_no_grandparent_through_a_hidden_parent(how, custom_scope, ids):
    scope = custom_scope(ids, ["noa", "hendrik"])
    answer = how("hendrik", "noa", scope)
    assert answer["found"] is False
    assert answer["relation"] is None
    assert answer["path"] == []
    assert answer["sentence"] == "No relation found between Hendrik Vos and Noa Vos."


def test_no_sibling_in_law_through_a_hidden_spouse(how, custom_scope, ids):
    # Els and Sanne are linked through Jan only.
    scope = custom_scope(ids, ["els", "sanne"])
    assert how("els", "sanne", scope)["found"] is False


def test_a_hidden_person_never_makes_the_path_shorter(conn, scope_of, how, custom_scope, ids):
    # Noa and Els are two steps apart through Jan. Hide Jan and add a longer visible path.
    service.add_relation(conn, scope_of("family-bot"), ids["sanne"], "knows", ids["els"])
    scope = custom_scope(ids, ["noa", "sanne", "els"])
    answer = how("noa", "els", scope)
    assert answer["relation"] is None  # not parents_sibling, because Jan is hidden
    people = {p["from"]["id"] for p in answer["path"]} | {p["to"]["id"] for p in answer["path"]}
    assert ids["jan"] not in people
    assert [p["relation"] for p in answer["path"]] == ["child", "knows"]


def test_a_friend_is_a_relation_and_a_step(conn, scope_of, how, custom_scope, ids):
    service.add_relation(conn, scope_of("family-bot"), ids["sanne"], "friend", ids["els"])
    scope = custom_scope(ids, ["noa", "sanne", "els"])
    assert how("sanne", "els", scope)["relation"] == "friend"
    answer = how("noa", "els", scope)
    assert [p["relation"] for p in answer["path"]] == ["child", "friend"]


def test_a_hidden_person_is_not_found_like_an_unknown_id(conn, custom_scope, ids):
    scope = custom_scope(ids, ["noa"])
    errors = []
    for other in (ids["jan"], str(uuid.uuid4())):
        with pytest.raises(service.StoreError) as error:
            kinship.how_related(conn, scope, ids["noa"], other)
        errors.append((error.value.code, str(error.value)))
    assert errors[0] == errors[1]
    assert errors[0][0] == "not_found"


def test_the_same_person_twice_is_invalid(how):
    with pytest.raises(service.StoreError) as error:
        how("noa", "noa")
    assert error.value.code == "invalid_input"


def test_without_the_gender_group_the_words_are_neutral(how, custom_scope, ids):
    scope = custom_scope(ids, ["jan", "noa"], fields=("relations",))
    answer = how("jan", "noa", scope)
    assert answer["label"] == "parent"
    assert answer["path"][0]["label"] == "parent"
    assert answer["sentence"] == "Jan Vos is the parent of Noa Vos."


def test_the_tool_needs_the_relations_group(how, custom_scope, ids):
    scope = custom_scope(ids, ["jan", "noa"], fields=("gender",))
    with pytest.raises(service.StoreError) as error:
        how("jan", "noa", scope)
    assert error.value.code == "forbidden_field"
