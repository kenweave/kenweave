"""The category of a place in the relations of a person.

`get_person` gives each relation entry the `category` of the place on the other end
(the plan docs/plans/place-category-plan.md, part 1). The value is the code of the term
in the scheme `place_category`. The tests drive the store through the tool functions,
with invented names and places.
"""

from kenweave import service


def _member_of(relations: list[dict]) -> list[dict]:
    return [r for r in relations if r["predicate"] == "member_of"]


def _by_name(relations: list[dict], name: str) -> dict:
    for r in relations:
        if r["other"]["name"] == name:
            return r
    raise AssertionError(f"no relation to {name!r} in {relations}")


def test_a_child_with_a_kindergarten_and_a_swim_school_has_the_category_of_each(conn, scope_of):
    family_bot = scope_of("family-bot")
    child = service.create_person(conn, family_bot, name="Pim Bakker")["person"]["id"]
    service.set_place(
        conn,
        family_bot,
        name="De Cirkel",
        category="kindergarten",
        add_members=[{"person_id": child, "role": "pupil"}],
    )
    service.set_place(
        conn,
        family_bot,
        name="Aqua Zon",
        category="swimming_school",
        add_members=[{"person_id": child, "role": "pupil"}],
    )
    relations = service.get_person(conn, family_bot, child, ["relations"])["relations"]
    members = _member_of(relations)
    assert len(members) == 2
    # Each member_of entry has the category of its own place, not the other place's.
    assert _by_name(members, "De Cirkel")["category"] == "kindergarten"
    assert _by_name(members, "Aqua Zon")["category"] == "swimming_school"


def test_an_entry_about_a_person_has_no_category(conn, scope_of):
    family_bot = scope_of("family-bot")
    child = service.create_person(conn, family_bot, name="Pim Bakker")["person"]["id"]
    tutor = service.create_person(conn, family_bot, name="Rita Veld")["person"]["id"]
    service.add_relation(conn, family_bot, tutor, "knows", child)
    relations = service.get_person(conn, family_bot, child, ["relations"])["relations"]
    entry = _by_name(relations, "Rita Veld")
    assert entry["predicate"] == "knows"
    # The other end is a person, so the entry has no category at all.
    assert "category" not in entry


def test_a_place_without_a_category_gives_an_entry_without_category(conn, scope_of):
    family_bot = scope_of("family-bot")
    child = service.create_person(conn, family_bot, name="Pim Bakker")["person"]["id"]
    service.set_place(
        conn, family_bot, name="Het Clubhuis", add_members=[{"person_id": child, "role": "pupil"}]
    )
    relations = service.get_person(conn, family_bot, child, ["relations"])["relations"]
    entry = _by_name(relations, "Het Clubhuis")
    assert entry["predicate"] == "member_of"
    # The place has no category, so the entry has none either (not null, absent).
    assert "category" not in entry


def test_a_key_that_cannot_see_the_swim_school_gets_only_the_kindergarten(
    conn, scope_of, custom_scope
):
    family_bot = scope_of("family-bot")
    child = service.create_person(conn, family_bot, name="Pim Bakker")["person"]["id"]
    kindergarten = service.set_place(
        conn,
        family_bot,
        name="De Cirkel",
        category="kindergarten",
        add_members=[{"person_id": child, "role": "pupil"}],
    )["place"]["id"]
    service.set_place(
        conn,
        family_bot,
        name="Aqua Zon",
        category="swimming_school",
        add_members=[{"person_id": child, "role": "pupil"}],
    )
    # The leak rule: a place the key cannot see stays out of the relations, and its
    # category goes with it. This scope sees the child and the kindergarten only; the
    # swim school has no label the scope holds, so it must be absent from the answer.
    scope = custom_scope({"child": child, "kindergarten": kindergarten}, ["child", "kindergarten"])
    relations = service.get_person(conn, scope, child, ["relations"])["relations"]
    members = _member_of(relations)
    assert len(members) == 1
    assert members[0]["other"]["name"] == "De Cirkel"
    assert members[0]["category"] == "kindergarten"
    # The name and the category of the hidden place are both out of the answer.
    assert "Aqua Zon" not in str(relations)
    assert "swimming_school" not in str(relations)
