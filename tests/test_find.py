"""find_person and the shape of get_person."""

import pytest

from kenweave import service


def names_of(matches):
    return [m["person"]["name"] for m in matches]


def test_a_name_search_finds_the_person(conn, scope_of):
    out = service.find_person(conn, scope_of("family-bot"), query="Dana")
    assert names_of(out)[0] == "Dana Haddad"
    assert out[0]["matched_on"] == "name"


def test_a_spelling_variant_finds_the_person(conn, scope_of):
    out = service.find_person(conn, scope_of("family-bot"), query="Dan Hadad")
    assert "Dana Haddad" in names_of(out)


def test_an_alias_finds_the_person(conn, scope_of, ids):
    out = service.find_person(conn, scope_of("family-bot"), query="Saba")
    assert [m["person"]["id"] for m in out] == [ids["dov"]]
    assert out[0]["matched_on"] == "alias"
    out = service.find_person(conn, scope_of("family-bot"), query="Janneman")
    assert out[0]["matched_on"] == "nickname"


def test_a_search_does_not_find_a_person_outside_the_scope(conn, scope_of):
    assert service.find_person(conn, scope_of("reader"), query="Jan") == []
    assert service.find_person(conn, scope_of("leak"), query="Dana") == []


def test_a_percent_sign_in_the_query_is_not_a_wildcard(conn, scope_of):
    assert service.find_person(conn, scope_of("family-bot"), query="100%") == []


def test_search_by_organization_and_role(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    out = service.find_person(conn, family_bot, at={"entity_id": ids["gym"], "role": "trainer"})
    assert [m["person"]["id"] for m in out] == [ids["dana"]]
    assert service.find_person(conn, family_bot, at={"entity_id": ids["gym"], "role": "cook"}) == []


def test_search_by_place_gives_the_newest_relation_first(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    service.add_relation(conn, family_bot, ids["dana"], "member_of", ids["daycare"], role="pupil")
    out = service.find_person(conn, family_bot, at={"entity_id": ids["daycare"]})
    assert out[0]["person"]["id"] == ids["dana"]
    assert {m["person"]["id"] for m in out} == {ids["dana"], ids["daan"], ids["yara"]}
    # The role filter picks the pupils only.
    out = service.find_person(conn, family_bot, at={"entity_id": ids["daycare"], "role": "pupil"})
    assert {m["person"]["id"] for m in out} == {ids["dana"], ids["daan"], ids["yara"]}


def test_search_by_relation_finds_an_unnamed_person(conn, scope_of, ids):
    # The relation search moved to the related tool in v0.21.0.
    out = service.related(conn, scope_of("family-bot"), ids["yara"], "parent")
    unnamed = next(r for r in out["items"] if r["person"]["id"] == ids["unnamed"])
    assert unnamed["person"]["name"] is None
    assert unnamed["person"]["description"] == "the father from the daycare"


def test_the_limit_and_the_empty_call(conn, scope_of):
    assert len(service.find_person(conn, scope_of("family-bot"), query="a", limit=2)) == 2
    with pytest.raises(service.StoreError) as error:
        service.find_person(conn, scope_of("family-bot"))
    assert error.value.code == "invalid_input"


def test_search_by_place_needs_a_non_person(conn, scope_of, ids):
    with pytest.raises(service.StoreError) as error:
        service.find_person(conn, scope_of("family-bot"), at={"entity_id": ids["jan"]})
    assert error.value.code == "invalid_input"
