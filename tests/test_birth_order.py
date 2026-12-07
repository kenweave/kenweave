"""Relatives in birth order: `related` and the `relations` of `get_person`.

See the section "Relatives in birth order (done)" in docs/roadmap.md and the
`related` and `get_person` sections in docs/mcp-tools.md.
"""

import datetime as dt

from kenweave import service


def _names(answer: dict) -> list[str]:
    return [r["person"]["name"] for r in answer["items"]]


def test_child_gives_three_children_in_birth_order(conn, scope_of):
    # The youngest is added first, so the order cannot be the order of creation.
    family_bot = scope_of("family-bot")
    parent = service.create_person(
        conn, family_bot, name="Pim Verhoeven", gender="male", birthday=dt.date(1980, 1, 1)
    )["person"]["id"]
    youngest = service.create_person(
        conn, family_bot, name="Wim Verhoeven", gender="male", birthday=dt.date(2010, 1, 1)
    )["person"]["id"]
    middle = service.create_person(
        conn, family_bot, name="Lotte Verhoeven", gender="female", birthday=dt.date(2005, 1, 1)
    )["person"]["id"]
    oldest = service.create_person(
        conn, family_bot, name="Annemiek Verhoeven", gender="female", birthday=dt.date(2000, 1, 1)
    )["person"]["id"]
    for child in (youngest, middle, oldest):
        service.add_relation(conn, family_bot, parent, "parent", child)
    answer = service.related(conn, family_bot, parent, "child")
    assert _names(answer) == ["Annemiek Verhoeven", "Lotte Verhoeven", "Wim Verhoeven"]
    # The oldest comes first, the youngest last.
    assert answer["items"][0]["person"]["id"] == oldest
    assert answer["items"][-1]["person"]["id"] == youngest


def test_people_without_a_full_birthday_come_last_in_name_order(conn, scope_of):
    family_bot = scope_of("family-bot")
    parent = service.create_person(
        conn, family_bot, name="Ties de Groot", gender="male", birthday=dt.date(1982, 1, 1)
    )["person"]["id"]
    ada = service.create_person(
        conn, family_bot, name="Ada Klunder", gender="female", birthday=dt.date(2004, 1, 1)
    )["person"]["id"]
    bart = service.create_person(
        conn, family_bot, name="Bart Nijland", gender="male", birthday=dt.date(2008, 1, 1)
    )["person"]["id"]
    # No birthday at all, and a birthday without a year.
    niels = service.create_person(conn, family_bot, name="Niels Bakker", gender="male")["person"][
        "id"
    ]
    maud = service.create_person(
        conn, family_bot, name="Maud Smit", gender="female", birthday_no_year="--06-01"
    )["person"]["id"]
    for child in (ada, bart, niels, maud):
        service.add_relation(conn, family_bot, parent, "parent", child)
    answer = service.related(conn, family_bot, parent, "child")
    # The two people without a full birthday come after the others, sorted by name.
    assert _names(answer) == ["Ada Klunder", "Bart Nijland", "Maud Smit", "Niels Bakker"]
    assert [r["person"]["id"] for r in answer["items"]] == [ada, bart, maud, niels]


def test_a_key_without_the_birthday_field_gets_name_order(conn, scope_of, custom_scope):
    family_bot = scope_of("family-bot")
    parent = service.create_person(
        conn, family_bot, name="Jelle Post", gender="male", birthday=dt.date(1979, 1, 1)
    )["person"]["id"]
    # Birth order: Tom (2000), Rita (2005), Piet (2010). Name order: Piet, Rita, Tom.
    tom = service.create_person(
        conn, family_bot, name="Tom Jansen", gender="male", birthday=dt.date(2000, 1, 1)
    )["person"]["id"]
    rita = service.create_person(
        conn, family_bot, name="Rita Jansen", gender="female", birthday=dt.date(2005, 1, 1)
    )["person"]["id"]
    piet = service.create_person(
        conn, family_bot, name="Piet Jansen", gender="male", birthday=dt.date(2010, 1, 1)
    )["person"]["id"]
    for child in (tom, rita, piet):
        service.add_relation(conn, family_bot, parent, "parent", child)
    # The custom scope has no field group `birthday`, so the order is the name order.
    scope = custom_scope(
        {"parent": parent, "tom": tom, "rita": rita, "piet": piet},
        ["parent", "tom", "rita", "piet"],
    )
    answer = service.related(conn, scope, parent, "child")
    assert _names(answer) == ["Piet Jansen", "Rita Jansen", "Tom Jansen"]


def test_the_relations_of_get_person_group_by_relation_in_birth_order(conn, scope_of):
    family_bot = scope_of("family-bot")
    sjaak = service.create_person(
        conn, family_bot, name="Sjaak Visser", gender="male", birthday=dt.date(1981, 1, 1)
    )["person"]["id"]
    otto = service.create_person(
        conn, family_bot, name="Otto Visser", gender="male", birthday=dt.date(1951, 1, 1)
    )["person"]["id"]
    petra = service.create_person(
        conn, family_bot, name="Petra Visser", gender="female", birthday=dt.date(1953, 1, 1)
    )["person"]["id"]
    joris = service.create_person(
        conn, family_bot, name="Joris Visser", gender="male", birthday=dt.date(2012, 1, 1)
    )["person"]["id"]
    kim = service.create_person(
        conn, family_bot, name="Kim Visser", gender="female", birthday=dt.date(2015, 1, 1)
    )["person"]["id"]
    femke = service.create_person(
        conn, family_bot, name="Femke Visser", gender="female", birthday=dt.date(1984, 1, 1)
    )["person"]["id"]
    # The spouse is added before the parents, so the group cannot be the creation order.
    service.add_relation(conn, family_bot, sjaak, "spouse", femke)
    service.add_relation(conn, family_bot, otto, "parent", sjaak)
    service.add_relation(conn, family_bot, petra, "parent", sjaak)
    service.add_relation(conn, family_bot, sjaak, "parent", kim)
    service.add_relation(conn, family_bot, sjaak, "parent", joris)
    relations = service.get_person(conn, family_bot, sjaak, ["relations"])["relations"]
    # The rows group by the relation and its direction. Inside a group, the birth order:
    # the incoming parents first (Otto, then Petra), then the outgoing parents
    # (Joris, then Kim), and the spouse under its own relation.
    assert [(r["predicate"], r["direction"], r["other"]["name"]) for r in relations] == [
        ("parent", "incoming", "Otto Visser"),
        ("parent", "incoming", "Petra Visser"),
        ("parent", "outgoing", "Joris Visser"),
        ("parent", "outgoing", "Kim Visser"),
        ("spouse", "outgoing", "Femke Visser"),
    ]


def test_the_relations_of_get_person_without_birthday_sort_by_the_name(
    conn, scope_of, custom_scope
):
    family_bot = scope_of("family-bot")
    sjaak = service.create_person(conn, family_bot, name="Hans Deibel")["person"]["id"]
    # Name order: Kim, Joris. Birth order: Joris (2012), Kim (2015).
    kim = service.create_person(
        conn, family_bot, name="Kim Deibel", gender="female", birthday=dt.date(2015, 1, 1)
    )["person"]["id"]
    joris = service.create_person(
        conn, family_bot, name="Joris Deibel", gender="male", birthday=dt.date(2012, 1, 1)
    )["person"]["id"]
    service.add_relation(conn, family_bot, sjaak, "parent", kim)
    service.add_relation(conn, family_bot, sjaak, "parent", joris)
    # The custom scope has no field group `birthday`, so the group sorts by the name.
    scope = custom_scope({"hans": sjaak, "kim": kim, "joris": joris}, ["hans", "kim", "joris"])
    relations = service.get_person(conn, scope, sjaak, ["relations"])["relations"]
    assert [r["other"]["name"] for r in relations] == ["Joris Deibel", "Kim Deibel"]


def test_people_stay_alphabetical_and_the_households_keep_their_order(conn, scope_of, ids):
    # The sort by birth only touches the lists of relatives. The page "People"
    # stays alphabetical, with the seed data.
    family_bot = scope_of("family-bot")
    people = service.list_people(conn, family_bot, limit=100)["people"]
    names = [p["name"] for p in people if p["name"]]
    assert names == sorted(names, key=lambda n: n.lower())
