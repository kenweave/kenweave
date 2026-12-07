"""A blended family: a divorce, a new marriage and a child from each side.

The seed family tests each derived relation alone. This file puts them in one family, so a
relation through one marriage cannot hide or replace a relation through the other marriage.
See docs/test-verification.md for the why, the how and the expected answer of each case.
"""

import datetime as dt

import pytest

from kenweave import kinship, service

# David married Sarah (2018 to 2022) and then Emma (since 2024).
# Leo is the son of David and Sarah. Mia is the daughter of Emma from before.
# Noah is the son of David and Emma. Jacob is the father of David and of Tom.
PEOPLE = [
    ("david", "David Stern", "male"),
    ("sarah", "Sarah Stern", "female"),
    ("emma", "Emma Adler", "female"),
    ("leo", "Leo Stern", "male"),
    ("mia", "Mia Adler", "female"),
    ("noah", "Noah Stern", "male"),
    ("jacob", "Jacob Stern", "male"),
    ("tom", "Tom Stern", "male"),
]

PARENTS = [
    ("david", "leo"),
    ("sarah", "leo"),
    ("emma", "mia"),
    ("david", "noah"),
    ("emma", "noah"),
    ("jacob", "david"),
    ("jacob", "tom"),
]


@pytest.fixture
def fam(conn, scope_of) -> dict[str, str]:
    family_bot = scope_of("family-bot")
    ids = {
        short: service.create_person(conn, family_bot, name=name, gender=gender)["person"]["id"]
        for short, name, gender in PEOPLE
    }
    service.add_relation(
        conn,
        family_bot,
        ids["david"],
        "spouse",
        ids["sarah"],
        start_date=dt.date(2018, 1, 1),
        end_date=dt.date(2022, 12, 31),
    )
    service.add_relation(
        conn, family_bot, ids["david"], "spouse", ids["emma"], start_date=dt.date(2024, 1, 1)
    )
    for parent, child in PARENTS:
        service.add_relation(conn, family_bot, ids[parent], "parent", ids[child])
    return ids


@pytest.fixture
def rel(conn, scope_of, fam):
    """The short names of the people that `related` gives for one person and one relation."""
    short_of = {value: short for short, value in fam.items()}

    def run(person: str, relation: str, scope=None, date=None) -> set[str]:
        answer = service.related(conn, scope or scope_of("family-bot"), fam[person], relation, date)
        return {short_of[r["person"]["id"]] for r in answer["items"]}

    return run


@pytest.fixture
def how(conn, scope_of, fam):
    def run(a: str, b: str, scope=None, date=None) -> dict:
        return kinship.how_related(conn, scope or scope_of("family-bot"), fam[a], fam[b], date=date)

    return run


# --- half-siblings and step-siblings --------------------------------------------------------


def test_a_child_of_each_marriage_is_a_half_sibling(conn, scope_of, fam, rel, how):
    # Noah shares David with Leo and Emma with Mia. With the father of Mia in the store, each
    # side has a parent that the other side does not have.
    family_bot = scope_of("family-bot")
    ben = service.create_person(conn, family_bot, name="Ben Adler", gender="male")["person"]["id"]
    service.add_relation(conn, family_bot, ben, "parent", fam["mia"])
    assert rel("noah", "half_sibling") == {"leo", "mia"}
    # "sibling" holds every person who shares a parent, half-siblings too.
    assert rel("noah", "sibling") == {"leo", "mia"}
    answer = how("noah", "leo")
    assert (answer["relation"], answer["label"]) == ("half_sibling", "half-brother")
    assert how("noah", "mia")["label"] == "half-brother"
    assert how("mia", "noah")["label"] == "half-sister"


def test_without_the_father_of_mia_the_store_does_not_say_half(rel, how):
    # Mia has no known father. Her father can be David, so the store does not call her a
    # half-sibling of Noah. An unknown parent must not turn full siblings into half-siblings.
    assert rel("noah", "half_sibling") == {"leo"}
    assert rel("noah", "sibling") == {"leo", "mia"}
    answer = how("noah", "mia")
    assert (answer["relation"], answer["label"]) == ("sibling", "brother")


def test_the_children_of_the_two_sides_are_step_siblings(rel, how):
    # Leo and Mia share no parent. David is the stepfather of Mia, so Leo is her step-sibling.
    assert rel("leo", "step_sibling") == {"mia"}
    assert rel("mia", "step_sibling") == {"leo"}
    assert rel("leo", "half_sibling") == {"noah"}
    assert how("leo", "mia")["relation"] == "step_sibling"


def _sibling_labels(conn, scope, fam, person="noah") -> dict[str, str]:
    answer = service.related(conn, scope, fam[person], "sibling")
    return {i["person"]["name"]: i["label"] for i in answer["items"]}


def test_sibling_gives_the_half_word_to_a_half_sibling(conn, scope_of, fam):
    family_bot = scope_of("family-bot")
    # Mia has no father in the store, so she is a full sister for the store.
    assert _sibling_labels(conn, family_bot, fam) == {
        "Leo Stern": "half-brother",
        "Mia Adler": "sister",
    }
    ben = service.create_person(conn, family_bot, name="Ben Adler", gender="male")["person"]["id"]
    service.add_relation(conn, family_bot, ben, "parent", fam["mia"])
    assert _sibling_labels(conn, family_bot, fam) == {
        "Leo Stern": "half-brother",
        "Mia Adler": "half-sister",
    }


def test_sibling_label_is_neutral_without_the_field_group_gender(conn, custom_scope, fam):
    scope = custom_scope(fam, list(fam), fields=("relations",))
    assert _sibling_labels(conn, scope, fam) == {
        "Leo Stern": "half-sibling",
        "Mia Adler": "sibling",
    }


@pytest.mark.parametrize("hidden", ["emma", "sarah"])
def test_sibling_label_stays_plain_when_an_own_parent_is_hidden(conn, custom_scope, fam, hidden):
    # The half-sibling rule needs a visible own parent on each side. Without one, the key
    # gets the plain word, the same as the answer of `related` with `half_sibling`.
    visible = [p for p in fam if p != hidden]
    scope = custom_scope(fam, visible)
    assert service.related(conn, scope, fam["noah"], "half_sibling")["items"] == []
    assert _sibling_labels(conn, scope, fam)["Leo Stern"] == "brother"


# --- step-parents after a divorce -----------------------------------------------------------


def test_the_new_wife_is_the_stepmother_and_the_ex_wife_is_not(rel, how):
    assert rel("leo", "step_parent") == {"emma"}
    assert rel("mia", "step_parent") == {"david"}
    # Sarah's marriage to David ended. She is not a step-parent of Noah.
    assert rel("noah", "step_parent") == set()
    answer = how("emma", "leo")
    assert (answer["relation"], answer["label"]) == ("step_parent", "stepmother")


# --- an ended in-law and a question about the past ------------------------------------------


def test_the_ended_in_law_comes_back_with_a_past_date(rel, how):
    assert rel("sarah", "parent_in_law") == set()
    assert rel("emma", "parent_in_law") == {"jacob"}
    # In 2020 Sarah was married to David, so Jacob was her father-in-law.
    assert rel("sarah", "parent_in_law", date=dt.date(2020, 6, 1)) == {"jacob"}
    assert rel("emma", "parent_in_law", date=dt.date(2020, 6, 1)) == set()
    answer = how("jacob", "sarah", date=dt.date(2020, 6, 1))
    assert (answer["relation"], answer["label"]) == ("parent_in_law", "father-in-law")


# --- the leak rule on a derived sibling -----------------------------------------------------


@pytest.mark.parametrize(
    ("visible", "siblings"),
    [
        (["david"], set()),  # the network case: the key sees David only
        (["david", "jacob"], set()),  # the father is visible, the brother is not
        (["david", "tom"], set()),  # the brother is visible, the father is not
        (["david", "jacob", "tom"], {"tom"}),  # the family case: all three are visible
    ],
)
def test_a_derived_sibling_needs_the_sibling_and_the_parent(
    rel, custom_scope, fam, visible, siblings
):
    scope = custom_scope(fam, visible)
    assert rel("david", "sibling", scope=scope) == siblings


def test_a_hidden_brother_is_not_found_like_an_unknown_id(conn, custom_scope, fam):
    scope = custom_scope(fam, ["david", "jacob"])
    with pytest.raises(service.StoreError) as error:
        kinship.how_related(conn, scope, fam["david"], fam["tom"])
    assert error.value.code == "not_found"
    # The search finds David and Jacob by the family name, but never Tom.
    found = {m["person"]["id"] for m in service.find_person(conn, scope, query="Tom Stern")}
    assert fam["tom"] not in found
    assert found <= {fam["david"], fam["jacob"]}
