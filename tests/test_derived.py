"""Derived relations, with the seed family. See docs/data-model.md#derived-relations."""

import datetime as dt

import pytest

from kenweave import service


@pytest.fixture
def rel(conn, scope_of, ids, names):
    def run(person: str, relation: str, key: str = "family-bot") -> set[str]:
        return names(service.related(conn, scope_of(key), ids[person], relation))

    return run


@pytest.mark.parametrize(
    ("person", "relation", "expected"),
    [
        # Base relations. A step parent is not in "parent". An adoptive parent is.
        ("noa", "parent", {"jan", "sanne"}),
        ("daan", "parent", {"jan", "sanne"}),
        ("sanne", "parent", {"cor"}),
        ("jan", "child", {"noa", "daan", "finn"}),
        ("jan", "spouse", {"sanne"}),
        ("noa", "sibling", {"daan", "finn"}),
        ("jan", "sibling", {"els"}),
        # grandparent and grandchild. Ria is a step-parent of Sanne, so she does not count.
        ("noa", "grandparent", {"hendrik", "maria", "cor"}),
        ("hendrik", "grandchild", {"noa", "daan", "finn", "mila"}),
        ("noa", "grandchild", set()),
        # parent's sibling and sibling's child
        ("noa", "parents_sibling", {"els"}),
        ("mila", "parents_sibling", {"jan"}),
        ("els", "siblings_child", {"noa", "daan", "finn"}),
        ("jan", "siblings_child", {"mila"}),
        # cousin
        ("noa", "cousin", {"mila"}),
        ("mila", "cousin", {"noa", "daan", "finn"}),
        # half-sibling: exactly one shared parent
        ("noa", "half_sibling", {"finn"}),
        ("finn", "half_sibling", {"noa", "daan"}),
        ("mila", "half_sibling", set()),
        # step-parent: the spouse of a parent who is not a parent, or the qualifier step
        ("finn", "step_parent", {"sanne"}),
        ("mila", "step_parent", {"anna"}),
        ("lars", "step_parent", {"tim"}),
        ("sanne", "step_parent", {"ria"}),
        ("noa", "step_parent", set()),
        # step-child: the inverse. A child with the qualifier step, or a child of an
        # active spouse who is not a child of this person.
        ("ria", "step_child", {"sanne"}),
        ("tim", "step_child", {"lars"}),
        ("anna", "step_child", {"mila"}),
        ("cor", "step_child", set()),
        ("jan", "step_child", set()),
        ("sanne", "step_child", {"finn"}),
        ("els", "step_child", set()),
        ("mila", "step_child", set()),
        # step-sibling: a child of a step-parent who shares no parent with this person
        ("mila", "step_sibling", {"lars"}),
        ("lars", "step_sibling", {"mila"}),
        ("finn", "step_sibling", set()),
        ("sanne", "step_sibling", set()),
        # step-grandchild: a child of a step-child who is not already a grandchild.
        # Sanne is Ria's step-child, and the mother of Noa and Daan. The other step-children
        # (Lars, Mila, Finn) have no children, so they give no step-grandchild.
        ("ria", "step_grandchild", {"noa", "daan"}),
        ("tim", "step_grandchild", set()),
        ("anna", "step_grandchild", set()),
        ("sanne", "step_grandchild", set()),
        # step-grandparent: the inverse. Ria is the step-parent of Sanne, a parent of Noa
        # and Daan. Noa and Daan are not her real grandchildren.
        ("noa", "step_grandparent", {"ria"}),
        ("daan", "step_grandparent", {"ria"}),
        ("finn", "step_grandparent", set()),
        ("mila", "step_grandparent", set()),
        # parent-in-law
        ("jan", "parent_in_law", {"cor"}),
        ("sanne", "parent_in_law", {"hendrik", "maria"}),
        ("anna", "parent_in_law", {"gerrit"}),
        # child-in-law: the spouse of a child. A step-parent (Ria) has no child-in-law.
        ("hendrik", "child_in_law", {"sanne"}),
        ("cor", "child_in_law", {"jan"}),
        ("gerrit", "child_in_law", {"anna"}),
        ("ria", "child_in_law", set()),
        # sibling-in-law: the spouse of a sibling, or the sibling of a spouse
        ("els", "sibling_in_law", {"sanne"}),
        ("sanne", "sibling_in_law", {"els"}),
        ("jan", "sibling_in_law", set()),
    ],
)
def test_derived_relations(rel, person, relation, expected):
    assert rel(person, relation) == expected


def test_divorce_ends_the_in_law_and_the_spouse(rel):
    # The marriage of Els and Tim ended in 2023.
    assert rel("els", "spouse") == set()
    assert rel("els", "parent_in_law") == set()
    assert rel("gerrit", "child_in_law") == {"anna"}
    assert rel("tim", "spouse") == {"anna"}


def test_a_future_end_date_still_counts_as_current(conn, scope_of, ids, rel):
    service.add_relation(
        conn,
        scope_of("family-bot"),
        ids["els"],
        "spouse",
        ids["tim"],
        start_date=dt.date(2010, 4, 24),
        end_date=dt.date(2999, 1, 1),
    )
    assert rel("els", "parent_in_law") == {"gerrit"}
    assert rel("els", "spouse") == {"tim"}


def test_an_explicit_sibling_relation_counts_without_known_parents(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    made = service.add_note(
        conn,
        family_bot,
        "Two sisters and a niece, and nobody knows the parents.",
        new_people=[{"name": "Eva"}, {"name": "Fay"}, {"name": "Gigi"}],
    )["created_people"]
    eva, fay, gigi = (p["id"] for p in made)
    service.add_relation(conn, family_bot, eva, "sibling", fay)
    service.add_relation(conn, family_bot, eva, "parent", gigi)
    siblings = service.related(conn, family_bot, fay, "sibling")["items"]
    assert [r["person"]["id"] for r in siblings] == [eva]
    nieces = service.related(conn, family_bot, fay, "siblings_child")["items"]
    assert [r["person"]["id"] for r in nieces] == [gigi]


def test_the_grand_in_law_family(conn, scope_of, custom_scope):
    # A two-generation family: Pim is the grandparent of Fien, and Bram is the active
    # spouse of Fien. The in-law relations follow the marriage, and they end with it.
    family_bot = scope_of("family-bot")
    pim = service.create_person(
        conn, family_bot, name="Pim de Boer", gender="male", birthday=dt.date(1960, 1, 1)
    )["person"]["id"]
    lot = service.create_person(
        conn, family_bot, name="Lot de Boer", gender="female", birthday=dt.date(1990, 1, 1)
    )["person"]["id"]
    fien = service.create_person(
        conn, family_bot, name="Fien de Boer", gender="female", birthday=dt.date(2018, 1, 1)
    )["person"]["id"]
    bram = service.create_person(
        conn, family_bot, name="Bram Jansen", gender="male", birthday=dt.date(1991, 1, 1)
    )["person"]["id"]
    service.add_relation(conn, family_bot, pim, "parent", lot)
    service.add_relation(conn, family_bot, lot, "parent", fien)
    service.add_relation(conn, family_bot, fien, "spouse", bram)
    # The spouse of a grandchild is the grandchild-in-law...
    answer = service.related(conn, family_bot, pim, "grandchild_in_law")
    # Bram is the active spouse of Fien, the grandchild of Pim. Bram is male.
    assert {i["person"]["id"]: i["label"] for i in answer["items"]} == {bram: "grandson-in-law"}
    # ...and the grandparent of a spouse is the grandparent-in-law. The two calls are
    # the inverse of each other.
    answer = service.related(conn, family_bot, bram, "grandparent_in_law")
    # Pim is the grandparent of Fien, the active spouse of Bram. Pim is male.
    assert {i["person"]["id"]: i["label"] for i in answer["items"]} == {pim: "grandfather-in-law"}
    # A female spouse gets the female words.
    ria = service.create_person(
        conn, family_bot, name="Ria van Dijk", gender="female", birthday=dt.date(1958, 1, 1)
    )["person"]["id"]
    koen = service.create_person(
        conn, family_bot, name="Koen van Dijk", gender="male", birthday=dt.date(1988, 1, 1)
    )["person"]["id"]
    anouk = service.create_person(
        conn, family_bot, name="Anouk van Dijk", gender="female", birthday=dt.date(2016, 1, 1)
    )["person"]["id"]
    sanne_v = service.create_person(
        conn, family_bot, name="Sanne van Leeuwen", gender="female", birthday=dt.date(1989, 1, 1)
    )["person"]["id"]
    service.add_relation(conn, family_bot, ria, "parent", koen)
    service.add_relation(conn, family_bot, koen, "parent", anouk)
    service.add_relation(conn, family_bot, anouk, "spouse", sanne_v)
    grandchild = service.related(conn, family_bot, ria, "grandchild_in_law")["items"]
    assert {i["person"]["id"]: i["label"] for i in grandchild} == {sanne_v: "granddaughter-in-law"}
    grandparent = service.related(conn, family_bot, sanne_v, "grandparent_in_law")["items"]
    assert {i["person"]["id"]: i["label"] for i in grandparent} == {ria: "grandmother-in-law"}
    # The marriage of Fien and Bram ends, so the in-law relations end with it.
    service.add_relation(conn, family_bot, fien, "spouse", bram, end_date=dt.date(2024, 1, 1))
    assert service.related(conn, family_bot, pim, "grandchild_in_law")["items"] == []
    assert service.related(conn, family_bot, bram, "grandparent_in_law")["items"] == []
    # A step link gives neither relation: Joke is the step-parent of Mark, so Mark is
    # not her child in the parent links. Mark is the parent of Floor, and Daan is the
    # active spouse of Floor.
    joke = service.create_person(
        conn, family_bot, name="Joke Bakker", gender="female", birthday=dt.date(1959, 1, 1)
    )["person"]["id"]
    mark = service.create_person(
        conn, family_bot, name="Mark Smit", gender="male", birthday=dt.date(1989, 1, 1)
    )["person"]["id"]
    floor = service.create_person(
        conn, family_bot, name="Floor Smit", gender="female", birthday=dt.date(2017, 1, 1)
    )["person"]["id"]
    daan_v = service.create_person(
        conn, family_bot, name="Daan de Vries", gender="male", birthday=dt.date(1990, 1, 1)
    )["person"]["id"]
    service.add_relation(conn, family_bot, joke, "parent", mark, qualifier="step")
    service.add_relation(conn, family_bot, mark, "parent", floor)
    service.add_relation(conn, family_bot, floor, "spouse", daan_v)
    # The control: the step link shows under step_child...
    step = service.related(conn, family_bot, joke, "step_child")["items"]
    assert {i["person"]["id"] for i in step} == {mark}
    # ...but it gives no grandchild-in-law and no grandparent-in-law.
    assert service.related(conn, family_bot, joke, "grandchild_in_law")["items"] == []
    assert service.related(conn, family_bot, daan_v, "grandparent_in_law")["items"] == []
    # Leak rule: the scope does not see Fien, the grandchild, so the edge to her spouse
    # is hidden.
    hidden_fien = {"pim": pim, "lot": lot, "fien": fien, "bram": bram}
    scope = custom_scope(hidden_fien, ["pim", "lot", "bram"])
    assert service.related(conn, scope, pim, "grandchild_in_law")["items"] == []
    # Leak rule: the scope does not see Bram, the spouse, so neither direction of the
    # relation shows.
    scope = custom_scope(hidden_fien, ["pim", "lot", "fien"])
    assert service.related(conn, scope, pim, "grandchild_in_law")["items"] == []
    assert service.related(conn, scope, fien, "grandparent_in_law")["items"] == []


def test_the_step_grand_relations(conn, scope_of, custom_scope):
    """The two derived relations on invented people. See docs/data-model.md#derived-relations."""
    family_bot = scope_of("family-bot")
    d = dt.date

    def person(name: str, gender: str | None = None) -> str:
        return service.create_person(
            conn, family_bot, name=name, gender=gender, birthday=d(1990, 1, 1)
        )["person"]["id"]

    def people(answer: dict) -> set[str]:
        return {i["person"]["id"] for i in answer["items"]}

    # A and B are spouses. B is the parent of C, and A is not. C is the parent of D.
    a = person("Ada Alder", "female")
    b = person("Ben Alder", "male")
    c = person("Cora Alder", "female")
    dd = person("Drew Alder", "male")
    service.add_relation(conn, family_bot, a, "spouse", b, start_date=d(2015, 1, 1))
    service.add_relation(conn, family_bot, b, "parent", c)
    service.add_relation(conn, family_bot, c, "parent", dd)
    # The grandchildren of the spouse of a person now show, as step-grandchildren.
    assert people(service.related(conn, family_bot, a, "step_grandchild")) == {dd}
    # The inverse: a step-parent of a parent.
    assert people(service.related(conn, family_bot, dd, "step_grandparent")) == {a}
    # A child of a shared child of A and B is a grandchild, not a step-grandchild.
    e = person("Eva Birch", "female")
    f = person("Finn Birch", "male")
    g = person("Greta Birch", "female")
    h = person("Hugo Birch", "male")
    service.add_relation(conn, family_bot, e, "spouse", f, start_date=d(2016, 1, 1))
    service.add_relation(conn, family_bot, e, "parent", g)
    service.add_relation(conn, family_bot, f, "parent", g)
    service.add_relation(conn, family_bot, g, "parent", h)
    assert people(service.related(conn, family_bot, e, "step_grandchild")) == set()
    assert h in people(service.related(conn, family_bot, e, "grandchild"))
    # An ended spouse relation gives no step-grandchild.
    i = person("Iris Cedar", "female")
    j = person("Jack Cedar", "male")
    k = person("Kira Cedar", "female")
    ll = person("Lars Cedar", "male")
    service.add_relation(
        conn, family_bot, i, "spouse", j, start_date=d(2010, 1, 1), end_date=d(2020, 1, 1)
    )
    service.add_relation(conn, family_bot, j, "parent", k)
    service.add_relation(conn, family_bot, k, "parent", ll)
    assert people(service.related(conn, family_bot, i, "step_grandchild")) == set()
    # The leak rule: a hidden spouse, or a hidden step-child, gives no step-grandchild.
    ids = {"a": a, "b": b, "c": c, "d": dd}
    scope = custom_scope(ids, ["a", "c", "d"])
    assert people(service.related(conn, scope, a, "step_grandchild")) == set()
    scope = custom_scope(ids, ["a", "b", "d"])
    assert people(service.related(conn, scope, a, "step_grandchild")) == set()
    # A step-child by a parent relation with the qualifier step also gives step-grandchildren.
    m = person("Mara Dune", "female")
    n = person("Nick Dune", "male")
    o = person("Olia Dune", "female")
    service.add_relation(conn, family_bot, m, "parent", n, qualifier="step")
    service.add_relation(conn, family_bot, n, "parent", o)
    assert people(service.related(conn, family_bot, m, "step_grandchild")) == {o}
    assert people(service.related(conn, family_bot, o, "step_grandparent")) == {m}
    # A date before the marriage gives no step-grandchild. After it, the answer appears.
    p = person("Pia Elm", "female")
    q = person("Rolf Elm", "male")
    r = person("Rosa Elm", "female")
    s = person("Sten Elm", "male")
    service.add_relation(conn, family_bot, p, "spouse", q, start_date=d(2020, 1, 1))
    service.add_relation(conn, family_bot, q, "parent", r)
    service.add_relation(conn, family_bot, r, "parent", s)
    assert people(service.related(conn, family_bot, p, "step_grandchild", d(2019, 6, 1))) == set()
    assert people(service.related(conn, family_bot, p, "step_grandchild", d(2021, 6, 1))) == {s}
    assert people(service.related(conn, family_bot, s, "step_grandparent", d(2019, 6, 1))) == set()
    assert people(service.related(conn, family_bot, s, "step_grandparent", d(2021, 6, 1))) == {p}


def test_the_words_of_half_and_step(conn, scope_of, ids):
    # A half-sibling gets the half word in the sibling list.
    answer = service.related(conn, scope_of("family-bot"), ids["noa"], "sibling")
    assert {i["person"]["name"]: i["label"] for i in answer["items"]} == {
        "Daan Vos": "brother",
        "Finn Peters": "half-brother",
    }
    # A step-child gets the step word. Lars has the gender "other", so the neutral word.
    tim = service.related(conn, scope_of("family-bot"), ids["tim"], "step_child")
    assert {i["person"]["name"]: i["label"] for i in tim["items"]} == {"Lars de Wit": "stepchild"}
    anna = service.related(conn, scope_of("family-bot"), ids["anna"], "step_child")
    assert {i["person"]["name"]: i["label"] for i in anna["items"]} == {
        "Mila Bakker": "stepdaughter"
    }


def test_leak_and_missing_link_rules(conn, scope_of, ids, names, custom_scope):
    # Leak rule: Mila is a child of Tim, the active spouse of Anna. This scope cannot
    # see Tim, so the step-child edge never appears.
    scope = custom_scope(ids, ["anna", "mila"])
    assert names(service.related(conn, scope, ids["anna"], "step_child")) == set()
    # The link itself is hidden too: the scope does not see the spouse of Anna.
    assert names(service.related(conn, scope, ids["anna"], "spouse")) == set()
    # Leak rule: Noa and Daan have the parents Jan and Sanne. This scope does not see
    # Sanne, so the shared parent is not known, and they are not half-siblings.
    scope = custom_scope(ids, ["noa", "daan", "jan"])
    assert names(service.related(conn, scope, ids["noa"], "half_sibling")) == set()
    # A missing parent link: Daan has only Jan on record, and Noa has Jan and Sanne.
    # They are not half-siblings.
    conn.execute(
        "DELETE FROM relations WHERE subject_id = %s AND predicate = 'parent' AND object_id = %s",
        (ids["sanne"], ids["daan"]),
    )
    family_bot = scope_of("family-bot")
    assert names(service.related(conn, family_bot, ids["noa"], "half_sibling")) == {"finn"}
    # Daan has no parent that Finn lacks, so the store shows no half-sibling for Daan.
    assert names(service.related(conn, family_bot, ids["daan"], "half_sibling")) == set()


def test_unknown_relation_is_an_error(conn, scope_of, ids):
    with pytest.raises(service.StoreError) as error:
        service.related(conn, scope_of("family-bot"), ids["noa"], "uncle")
    assert error.value.code == "invalid_input"
