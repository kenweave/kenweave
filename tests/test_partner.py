"""The relation `partner` (v0.24.0): two people who are a couple and are not married.

It is symmetric like `spouse`, with a start date and an end date. It is a plain relation:
no derived relation reads it (decision of 2026-11-28). Invented names only. The web
route is in tests/test_web.py.
"""

import datetime as dt

import pytest

from kenweave import kinship, service, vocabulary
from kenweave.errors import StoreError

D = dt.date


def person(conn, scope, name: str, gender: str | None = None) -> str:
    return service.set_person(conn, scope, name=name, gender=gender)["person"]["id"]


def ids_of(answer: dict) -> list[str]:
    return [r["person"]["id"] for r in answer["items"]]


def test_add_end_and_read_a_partner(conn, scope_of):
    family_bot = scope_of("family-bot")
    una = person(conn, family_bot, "Una Partner", "female")
    ben = person(conn, family_bot, "Ben Partner", "male")
    out = service.add_relation(conn, family_bot, una, "partner", ben, start_date=D(2022, 5, 1))
    assert out["created"] and out["relation"]["predicate"] == "partner"
    # The store keeps one row and knows the reverse: both ends see the other person.
    again = service.add_relation(conn, family_bot, ben, "partner", una)
    assert again["created"] is False
    for me, other in ((una, ben), (ben, una)):
        got = service.related(conn, family_bot, me, "partner")
        # The word is "partner" for every gender.
        assert ids_of(got) == [other] and got["items"][0]["label"] == "partner"
    how = kinship.how_related(conn, family_bot, una, ben)
    assert how["relation"] == "partner" and how["label"] == "partner"
    assert how["sentence"] == "Una Partner is the partner of Ben Partner."
    assert how["path"][0]["relation"] == "partner"
    # get_person shows the relation as a current link with the word.
    rel = service.get_person(conn, family_bot, una, ["relations"])["relations"][0]
    assert (rel["predicate"], rel["label"], rel["current"]) == ("partner", "partner", True)
    assert rel["start_date"] == "2022-05-01" and rel["end_date"] is None
    # A past end date ends the relation.
    ended = service.add_relation(conn, family_bot, una, "partner", ben, end_date=D(2024, 1, 1))
    assert ended["created"] is False and ended["relation"]["end_date"] == "2024-01-01"
    assert service.related(conn, family_bot, una, "partner")["items"] == []
    assert kinship.how_related(conn, family_bot, una, ben)["found"] is False
    # The past answer stays: on a day inside the period they were partners.
    assert ids_of(service.related(conn, family_bot, una, "partner", D(2023, 1, 1))) == [ben]
    assert kinship.how_related(conn, family_bot, una, ben, D(2023, 1, 1))["relation"] == "partner"
    # A partner and a spouse are different relations: the first does not make the second.
    assert service.related(conn, family_bot, una, "spouse")["items"] == []
    # A relation with an end date in the future is still current.
    eva = person(conn, family_bot, "Eva Partner")
    until = service.add_relation(conn, family_bot, una, "partner", eva, end_date=D(2999, 1, 1))
    assert until["relation"]["end_date"] == "2999-01-01"
    assert ids_of(service.related(conn, family_bot, una, "partner")) == [eva]
    current = service.get_person(conn, family_bot, una, ["relations"])["relations"]
    assert [r["current"] for r in current if r["other"]["id"] == eva] == [True]


def build_family(conn, scope, predicate: str) -> dict[str, str]:
    """Pia and Quin are a couple (`predicate`). Each has a parent, a child, a sibling and
    a grandparent. Each sibling and child also has a person linked by `predicate`."""
    p = {
        k: person(conn, scope, f"{k.title()} Derived")
        for k in (
            "pia", "quin", "cas", "rik", "pia_parent", "quin_parent", "pia_sibling",
            "quin_sibling", "sib_mate", "child_mate", "pia_grand", "quin_grand",
            "pia_grandchild", "grandchild_mate",
        )
    }  # fmt: skip
    add = service.add_relation
    add(conn, scope, p["pia"], predicate, p["quin"])
    add(conn, scope, p["pia"], "parent", p["cas"])
    add(conn, scope, p["quin"], "parent", p["rik"])
    add(conn, scope, p["pia_parent"], "parent", p["pia"])
    add(conn, scope, p["quin_parent"], "parent", p["quin"])
    add(conn, scope, p["pia_parent"], "parent", p["pia_sibling"])
    add(conn, scope, p["quin_parent"], "parent", p["quin_sibling"])
    add(conn, scope, p["pia_sibling"], predicate, p["sib_mate"])
    add(conn, scope, p["cas"], predicate, p["child_mate"])
    add(conn, scope, p["pia_grand"], "parent", p["pia_parent"])
    add(conn, scope, p["quin_grand"], "parent", p["quin_parent"])
    add(conn, scope, p["cas"], "parent", p["pia_grandchild"])
    add(conn, scope, p["pia_grandchild"], predicate, p["grandchild_mate"])
    return p


DERIVED_VIA_A_COUPLE = [
    # (the person, the relation, the person in the answer)
    ("cas", "step_parent", "quin"),
    ("quin", "step_child", "cas"),
    ("pia", "step_child", "rik"),
    ("rik", "step_parent", "pia"),
    ("cas", "step_sibling", "rik"),
    ("pia", "parent_in_law", "quin_parent"),
    ("quin", "parent_in_law", "pia_parent"),
    ("pia", "grandparent_in_law", "quin_grand"),
    ("pia", "child_in_law", "child_mate"),
    ("pia", "grandchild_in_law", "grandchild_mate"),
    ("pia", "sibling_in_law", "sib_mate"),
    ("pia", "sibling_in_law", "quin_sibling"),
]


# These checks guard the decision of 2026-11-28: a partner counts in no derived relation.
# The `spouse` run is the control. It proves that the same family does give the relation,
# so a `partner` run with an empty answer is not an empty family.
@pytest.mark.parametrize("predicate, expected", [("spouse", True), ("partner", False)])
def test_a_partner_gives_no_step_parent_no_step_child_and_no_in_law(
    conn, scope_of, predicate, expected
):
    family_bot = scope_of("family-bot")
    p = build_family(conn, family_bot, predicate)
    for who, relation, other in DERIVED_VIA_A_COUPLE:
        got = ids_of(service.related(conn, family_bot, p[who], relation))
        assert (p[other] in got) is expected, f"{who} {relation} {other} with {predicate}"
    # The name of how_related follows the same queries. Quin is the step-parent of Cas for a
    # spouse, and the relation has no name for a partner. The path is still found.
    how = kinship.how_related(conn, family_bot, p["quin"], p["cas"])
    assert (how["relation"] == "step_parent") is expected
    assert how["found"] is True
    if not expected:
        assert how["relation"] is None
        assert [s["relation"] for s in how["path"]] == ["partner", "parent"]
    # The household page and the relations list are not derived: the couple is still shown.
    assert ids_of(service.related(conn, family_bot, p["pia"], predicate)) == [p["quin"]]


def test_a_hidden_partner_does_not_show(conn, scope_of, ids, custom_scope):
    # The leak rule: a partner link needs both ends in scope, like every other link.
    family_bot = scope_of("family-bot")
    una = person(conn, family_bot, "Una Hidden")
    ben = person(conn, family_bot, "Ben Hidden")
    cat = person(conn, family_bot, "Cat Hidden")
    service.add_relation(conn, family_bot, una, "partner", ben)
    service.add_relation(conn, family_bot, ben, "parent", cat)
    world = ids | {"una": una, "ben": ben, "cat": cat}
    # The key sees Una and Cat, and not Ben.
    narrow = custom_scope(world, ["una", "cat"])
    assert service.related(conn, narrow, una, "partner")["items"] == []
    assert service.get_person(conn, narrow, una, ["relations"])["relations"] == []
    with pytest.raises(StoreError) as error:
        kinship.how_related(conn, narrow, una, ben)
    assert error.value.code == "not_found"
    # A path never goes through the hidden partner.
    assert kinship.how_related(conn, narrow, una, cat)["found"] is False
    # The key that sees all three finds the path and the partner.
    wide = custom_scope(world, ["una", "ben", "cat"])
    assert ids_of(service.related(conn, wide, una, "partner")) == [ben]
    assert kinship.how_related(conn, wide, una, cat)["found"] is True


def test_the_predicate_is_known_everywhere(conn, scope_of):
    family_bot = scope_of("family-bot")
    # The vocabulary has the term with its meaning, for the bots and the web app.
    terms = vocabulary.get_scheme(conn, family_bot, "relation_predicate")["terms"]
    partner = next(t for t in terms if t["code"] == "partner")
    assert "not married" in partner["definition"]
    # A person cannot be the partner of the same person, as for the other relations.
    una = person(conn, family_bot, "Una Typed")
    with pytest.raises(StoreError) as error:
        service.add_relation(conn, family_bot, una, "partner", una)
    assert error.value.code == "invalid_input"
