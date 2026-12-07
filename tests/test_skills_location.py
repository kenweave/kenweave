"""The skills and the location of a person (the tool pass v0.23.0, part 3).

`properties.skills` is a list, as `interests`. `properties.location` is {city, country};
the country takes a name or a code, and the store keeps the code. `find_person` has the
filters `skill` and `location`. The field group `properties` covers all of it.

The input rules of a skills list are tested in `test_networking.py`: the four list
fields (interests, skills, and the lists of a project) follow one rule table. The audit
row of a set_person write is tested in `test_audit.py`.
"""

import pytest

from kenweave import service
from kenweave.errors import StoreError


def code_of(*args, **kw):
    with pytest.raises(StoreError) as error:
        service.set_person(*args, **kw)
    return error.value.code


def find_code(*args, **kw):
    with pytest.raises(StoreError) as error:
        service.find_person(*args, **kw)
    return error.value.code


def names_of(conn, scope, **kw) -> list[str]:
    return [m["person"]["name"] for m in service.find_person(conn, scope, **kw)]


# --- set_person ---------------------------------------------------------------------------


def test_the_skills_and_the_location(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    jan = ids["jan"]
    out = service.set_person(
        conn,
        family_bot,
        jan,
        skills=["  C++ ", "computer vision"],
        location={"city": "Haifa", "country": "Nederland"},
    )
    p = out["person"]["properties"]
    # The case stays and the spaces collapse, as interests.
    assert p["skills"] == ["C++", "computer vision"]
    # The country keeps the code, as an address does.
    assert p["location"] == {"city": "Haifa", "country": "NL"}
    stored = service.get_person(conn, family_bot, jan)["person"]["properties"]
    assert stored["skills"] == ["C++", "computer vision"]
    assert stored["location"] == {"city": "Haifa", "country": "NL"}
    # The location takes a code, or a city, alone.
    out = service.set_person(conn, family_bot, jan, location={"country": "IL"})
    assert out["person"]["properties"]["location"] == {"country": "IL"}
    out = service.set_person(conn, family_bot, jan, location={"city": "Tel Aviv"})
    assert out["person"]["properties"]["location"] == {"city": "Tel Aviv"}
    # An empty list and an empty object clear the fields.
    service.set_person(conn, family_bot, jan, skills=["C++"], location={"city": "Haifa"})
    out = service.set_person(conn, family_bot, jan, skills=[], location={})
    p = out["person"]["properties"]
    assert "skills" not in p
    assert "location" not in p
    # The clear takes the two fields too.
    service.set_person(conn, family_bot, jan, skills=["Chess"], location={"city": "Haifa"})
    out = service.set_person(conn, family_bot, jan, clear=["skills", "location"])
    p = out["person"]["properties"]
    assert "skills" not in p
    assert "location" not in p
    # A value and a clear of the same field fail.
    assert code_of(conn, family_bot, jan, skills=["C++"], clear=["skills"]) == "invalid_input"
    assert (
        code_of(conn, family_bot, jan, location={"city": "Haifa"}, clear=["location"])
        == "invalid_input"
    )
    # A location without a city and a country fails, and a country not in the table fails.
    assert code_of(conn, family_bot, jan, location={"city": "   "}) == "invalid_input"
    assert code_of(conn, family_bot, jan, location={"city": "Haifa", "country": "Narnia"}) == (
        "invalid_input"
    )


def test_a_new_person_gets_the_two_fields(conn, scope_of):
    family_bot = scope_of("family-bot")
    out = service.set_person(
        conn,
        family_bot,
        name="Cora Bile",
        skills=["fundraising"],
        location={"city": "Rotterdam", "country": "NL"},
        labels=["family"],
    )
    p = out["person"]["properties"]
    assert p["skills"] == ["fundraising"]
    assert p["location"] == {"city": "Rotterdam", "country": "NL"}


# --- find_person ---------------------------------------------------------------------------


def test_find_person_by_skill(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    jan = ids["jan"]
    dana = ids["dana"]
    service.set_person(conn, family_bot, jan, skills=["Computer Vision", "Café hopping"])
    assert names_of(conn, family_bot, skill="computer vision") == ["Jan Vos"]
    # The match ignores case and accents, and a part of an item is enough, as the name
    # search works.
    assert names_of(conn, family_bot, skill="COMPUTER VISION") == ["Jan Vos"]
    assert names_of(conn, family_bot, skill="cafe hopping") == ["Jan Vos"]
    assert names_of(conn, family_bot, skill="vision") == ["Jan Vos"]
    assert names_of(conn, family_bot, skill="HOPP") == ["Jan Vos"]
    # A word that is not in any item finds nothing.
    assert names_of(conn, family_bot, skill="fundraising") == []
    # Both have the skill; the query keeps only Dana.
    service.set_person(conn, family_bot, dana, skills=["Computer Vision"])
    assert names_of(conn, family_bot, query="Dana", skill="computer vision") == ["Dana Haddad"]
    assert names_of(conn, family_bot, query="Dana", skill="fundraising") == []


def test_find_person_by_location(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    jan = ids["jan"]
    dana = ids["dana"]
    service.set_person(conn, family_bot, jan, location={"city": "Haifa", "country": "IL"})
    service.set_person(conn, family_bot, dana, location={"city": "Amsterdam", "country": "NL"})
    assert names_of(conn, family_bot, location="Haifa") == ["Jan Vos"]
    assert names_of(conn, family_bot, location="haifa") == ["Jan Vos"]
    # The country matches every name of the country in the table countries.
    assert names_of(conn, family_bot, location="Nederland") == ["Dana Haddad"]
    assert names_of(conn, family_bot, location="NL") == ["Dana Haddad"]
    assert names_of(conn, family_bot, location="Amsterdam") == ["Dana Haddad"]
    # A name that is neither a city nor a country finds nothing.
    assert names_of(conn, family_bot, location="Atlantica") == []


# --- the field group -----------------------------------------------------------------------


def test_birthdays_within_fails_with_the_new_filters(conn, scope_of):
    family_bot = scope_of("family-bot")
    # The same refusal as for query, at and needs_lookup.
    assert find_code(conn, family_bot, birthdays_within=7, skill="vision") == "invalid_input"
    assert find_code(conn, family_bot, birthdays_within=7, location="Haifa") == "invalid_input"


def test_the_field_group(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    cos_bot = scope_of("cos-bot")
    jan = ids["jan"]
    service.set_person(conn, family_bot, jan, skills=["C++"], location={"city": "Haifa"})
    # A key without the field group cannot filter.
    assert find_code(conn, cos_bot, skill="C++") == "forbidden_field"
    assert find_code(conn, cos_bot, location="Haifa") == "forbidden_field"
    # A key without the field group cannot write the fields, not even with the clear.
    k = custom_scope(ids, ["jan"], fields=("relations", "gender"), write=True)
    assert code_of(conn, k, jan, skills=["C++"]) == "forbidden_field"
    assert code_of(conn, k, jan, location={"city": "Haifa"}) == "forbidden_field"
    assert code_of(conn, k, jan, clear=["skills"]) == "forbidden_field"
    assert code_of(conn, k, jan, clear=["location"]) == "forbidden_field"
    # The answer of a key without the field group has no fields.
    assert service.get_person(conn, family_bot, jan)["person"]["properties"]["skills"] == ["C++"]
    assert "properties" not in service.get_person(conn, cos_bot, jan)["person"]


# --- the leak rule -------------------------------------------------------------------------


def test_a_key_that_cannot_see_the_person_finds_nothing(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    network_bot = scope_of("network-bot")
    dana = ids["dana"]
    # Dana has only the label daycare. the network bot sees only the label work.
    service.set_person(
        conn, family_bot, dana, skills=["Computer Vision"], location={"city": "Haifa"}
    )
    assert names_of(conn, network_bot, skill="computer vision") == []
    assert names_of(conn, network_bot, location="Haifa") == []
    with pytest.raises(StoreError) as error:
        service.get_person(conn, network_bot, dana)
    assert error.value.code == "not_found"
