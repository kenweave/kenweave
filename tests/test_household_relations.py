"""The relations between household members, and the household and place hints of how_related.

Each case that must not leak uses a scope that sees only some people (the leak rule in
docs/scopes.md).
"""

import pytest

from kenweave import kinship, service
from kenweave.schemas import HowRelatedOut


@pytest.fixture
def make(conn):
    """Return helpers that make people, households and relations for one test."""

    class Maker:
        ids: dict[str, str] = {}

        def person(self, short: str, gender: str | None = None) -> str:
            self.ids[short] = str(
                conn.execute(
                    "INSERT INTO entities (type, display_name, gender)"
                    " VALUES ('person', %s, %s) RETURNING id",
                    (short.capitalize(), gender),
                ).fetchone()["id"]
            )
            return self.ids[short]

        def place(self, short: str) -> str:
            self.ids[short] = str(
                conn.execute(
                    "INSERT INTO entities (type, display_name) VALUES ('place', %s) RETURNING id",
                    (short,),
                ).fetchone()["id"]
            )
            return self.ids[short]

        def link(self, a: str, predicate: str, b: str, qualifier=None, role=None, end=None) -> None:
            conn.execute(
                "INSERT INTO relations (subject_id, predicate, object_id, qualifier, role,"
                " end_date) VALUES (%s, %s, %s, %s, %s, %s)",
                (self.ids[a], predicate, self.ids[b], qualifier, role, end),
            )

    maker = Maker()
    maker.ids = {}
    return maker


def members_of(conn, scope, ids, shorts):
    people = service._visible_entities(conn, scope, [ids[s] for s in shorts], "person")
    return [service._ref(people[ids[s]]) for s in shorts if ids[s] in people]


def texts(answer: dict) -> dict[str, list[str]]:
    return {e["person"]["name"]: [i["text"] for i in e["relations"]] for e in answer["relations"]}


def test_relations_on_the_household_page(conn, scope_of, ids, custom_scope, make):
    # A household page shows the relation of each member to the other members.
    family_bot = scope_of("family-bot")
    members = members_of(conn, family_bot, ids, ["jan", "sanne", "noa", "daan"])
    answer = kinship.household_relations(conn, family_bot, members)
    said = texts(answer)
    assert "wife of Jan Vos" in said["Sanne Mulder"]
    assert "daughter of Jan Vos and Sanne Mulder" in said["Noa Vos"]
    assert answer["without_relation"] == []
    # The case of 2026-11-18: the bot answered wrong, because the spouse relation was
    # missing. Two people without a relation show under without_relation...
    for short in ("bas", "els"):
        make.person(short, "male" if short == "bas" else "female")
    make.place("home")
    make.link("bas", "lives_at", "home")
    make.link("els", "lives_at", "home")
    scope = custom_scope(make.ids, list(make.ids))
    members = members_of(conn, scope, make.ids, ["bas", "els"])
    answer = kinship.household_relations(conn, scope, members)
    assert [p["name"] for p in answer["without_relation"]] == ["Bas", "Els"]
    # ...and the relation shows when the link is there.
    make.link("bas", "spouse", "els")
    answer = kinship.household_relations(conn, scope, members)
    assert answer["without_relation"] == []
    assert texts(answer) == {"Bas": ["husband of Els"], "Els": ["wife of Bas"]}
    # A friend in the house is the case that the list must show: knows and friend do
    # not count as a relation.
    for predicate in ("knows", "friend"):
        make.person("ann")
        make.person("bob")
        make.link("ann", predicate, "bob")
        scope = custom_scope(make.ids, ["ann", "bob"])
        answer = kinship.household_relations(
            conn, scope, members_of(conn, scope, make.ids, ["ann", "bob"])
        )
        assert len(answer["without_relation"]) == 2
    # The qualifier of a parent link shows as the role in the words.
    make.person("mum", "female")
    make.person("dad", "male")
    make.person("kid", "male")
    make.link("mum", "parent", "kid", qualifier="adoptive")
    make.link("dad", "parent", "kid")
    scope = custom_scope(make.ids, ["mum", "dad", "kid"])
    answer = kinship.household_relations(
        conn, scope, members_of(conn, scope, make.ids, ["mum", "dad", "kid"])
    )
    said = texts(answer)
    assert said["Kid"] == ["son of Dad", "adoptive son of Mum"]
    assert said["Mum"] == ["adoptive mother of Kid"]
    # Leak rule: Sanne is hidden. Jan and Noa stay visible. Noa has a hidden mother.
    scope = custom_scope(ids, ["jan", "noa", "daan"])
    members = members_of(conn, scope, ids, ["jan", "sanne", "noa", "daan"])
    assert len(members) == 3
    answer = kinship.household_relations(conn, scope, members)
    text = str(answer)
    assert "Sanne" not in text and "Mulder" not in text
    assert "daughter of Jan Vos" in texts(answer)["Noa Vos"]
    # Leak rule: a member with only a hidden relation looks like one with none.
    make.person("ann", "female")
    make.person("bob", "male")
    make.person("hidden", "male")
    make.link("ann", "spouse", "hidden")
    scope = custom_scope(make.ids, ["ann", "bob"])
    members = members_of(conn, scope, make.ids, ["ann", "bob"])
    answer = kinship.household_relations(conn, scope, members)
    assert [p["name"] for p in answer["without_relation"]] == ["Ann", "Bob"]
    assert "Hidden" not in str(answer)
    # Two siblings through a hidden parent are not siblings for this scope.
    make.person("ann")
    make.person("bob")
    make.person("hidden")
    make.link("hidden", "parent", "ann")
    make.link("hidden", "parent", "bob")
    scope = custom_scope(make.ids, ["ann", "bob"])
    answer = kinship.household_relations(
        conn, scope, members_of(conn, scope, make.ids, ["ann", "bob"])
    )
    # The shared parent is hidden, so the store may not show the sibling relation.
    assert len(answer["without_relation"]) == 2
    # Without the gender group the words are neutral.
    make.person("ann", "female")
    make.person("bob", "male")
    make.link("ann", "spouse", "bob")
    scope = custom_scope(make.ids, ["ann", "bob"], fields=("relations",))
    answer = kinship.household_relations(
        conn, scope, members_of(conn, scope, make.ids, ["ann", "bob"])
    )
    assert texts(answer) == {"Ann": ["spouse of Bob"], "Bob": ["spouse of Ann"]}
    # Without the relations group there is nothing.
    make.person("ann")
    scope = custom_scope(make.ids, ["ann"], fields=("gender",))
    answer = kinship.household_relations(conn, scope, members_of(conn, scope, make.ids, ["ann"]))
    assert answer == {"relations": [], "without_relation": []}


def test_the_household_hint(conn, custom_scope, make):
    # The family of the checks: Bas and Els share a household. Els is the sister of Jan.
    # Bas is not kin.
    make.person("bas", "male")
    make.person("els", "female")
    make.person("jan", "male")
    make.place("home")
    make.link("bas", "lives_at", "home")
    make.link("els", "lives_at", "home")
    make.link("els", "sibling", "jan")
    family = make.ids
    # The hint names the housemate who is related, and the sentence and the MCP schema
    # hold the hint.
    scope = custom_scope(family, list(family))
    answer = kinship.how_related(conn, scope, family["bas"], family["jan"])
    assert answer["found"] is False
    assert answer["relation"] is None
    hint = answer["household_hint"]
    assert hint["text"] == "Bas lives in one household with Els, who is the sister of Jan."
    assert hint["relation"] == "sibling"
    assert hint["housemate"]["id"] == family["els"]
    assert hint["household"]["id"] == family["home"]
    assert answer["sentence"] == (
        "No relation found between Bas and Jan. "
        "Bas lives in one household with Els, who is the sister of Jan."
    )
    assert answer["path"] == []
    # The MCP tool checks its answer against this schema, so the hint must pass it.
    HowRelatedOut.model_validate(answer)
    # The hint works from the other side too.
    answer = kinship.how_related(conn, scope, family["jan"], family["bas"])
    assert answer["found"] is False
    assert answer["household_hint"]["text"] == (
        "Bas lives in one household with Els, who is the sister of Jan."
    )
    assert answer["household_hint"]["housemate"]["id"] == family["els"]
    # Two people in one household get the hint without the relation.
    make.person("bas2")
    make.person("els2")
    make.place("home2")
    make.link("bas2", "lives_at", "home2")
    make.link("els2", "lives_at", "home2")
    answer = kinship.how_related(
        conn, custom_scope(make.ids, ["bas2", "els2", "home2"]), make.ids["bas2"], make.ids["els2"]
    )
    assert answer["found"] is False
    assert answer["household_hint"]["text"] == "Bas2 lives in one household with Els2."
    assert answer["household_hint"]["relation"] is None
    # A hidden housemate gives no hint, and the name must not leak.
    scope = custom_scope(family, ["bas", "jan", "home"])
    answer = kinship.how_related(conn, scope, family["bas"], family["jan"])
    assert answer["found"] is False
    assert answer["household_hint"] is None
    assert "Els" not in str(answer)
    # A hidden household gives no hint.
    scope = custom_scope(family, ["bas", "els", "jan"])
    answer = kinship.how_related(conn, scope, family["bas"], family["jan"])
    assert answer["household_hint"] is None
    assert "home" not in str(answer)
    # A housemate related only through a hidden person gives no hint.
    make.person("bas3")
    make.person("els3")
    make.person("jan3")
    make.person("mum")
    make.place("home3")
    make.link("bas3", "lives_at", "home3")
    make.link("els3", "lives_at", "home3")
    make.link("mum", "parent", "els3")
    make.link("mum", "parent", "jan3")
    scope = custom_scope(make.ids, ["bas3", "els3", "jan3", "home3"])
    answer = kinship.how_related(conn, scope, make.ids["bas3"], make.ids["jan3"])
    assert answer["household_hint"] is None
    assert "Mum" not in str(answer)
    # Without the gender group the hint words are neutral.
    scope = custom_scope(family, ["bas", "els", "jan", "home"], fields=("relations",))
    answer = kinship.how_related(conn, scope, family["bas"], family["jan"])
    assert "sibling of Jan" in answer["household_hint"]["text"]
    # There is no hint when a relation is found.
    make.link("bas", "spouse", "els")
    answer = kinship.how_related(
        conn, custom_scope(family, list(family)), family["bas"], family["els"]
    )
    assert answer["found"] is True
    assert answer["household_hint"] is None
    # A household that ended gives no hint.
    make.person("bas4")
    make.person("els4")
    make.place("home4")
    make.link("bas4", "lives_at", "home4")
    make.link("els4", "lives_at", "home4", end="2020-01-01")
    answer = kinship.how_related(
        conn, custom_scope(make.ids, ["bas4", "els4", "home4"]), make.ids["bas4"], make.ids["els4"]
    )
    assert answer["household_hint"] is None


def test_the_place_hint(conn, custom_scope, make):
    # Two members of one place get the hint with both roles, and the MCP schema holds it.
    make.person("gladys", "female")
    make.person("tom", "male")
    make.place("Little Stars")
    make.link("gladys", "member_of", "Little Stars", role="teacher")
    make.link("tom", "member_of", "Little Stars", role="pupil")
    answer = kinship.how_related(
        conn,
        custom_scope(make.ids, ["gladys", "tom", "Little Stars"]),
        make.ids["gladys"],
        make.ids["tom"],
    )
    assert answer["found"] is False
    assert answer["household_hint"] is None
    hint = answer["place_hint"]
    assert hint["text"] == "Gladys is a teacher at Little Stars, where Tom is a pupil."
    assert hint["a_role"] == "teacher" and hint["b_role"] == "pupil"
    assert hint["place"]["id"] == make.ids["Little Stars"]
    assert answer["sentence"] == (
        "No relation found between Gladys and Tom. "
        "Gladys is a teacher at Little Stars, where Tom is a pupil."
    )
    # The MCP tool checks its answer against this schema, so the hint must pass it.
    HowRelatedOut.model_validate(answer)
    # The hint uses an before a vowel.
    make.person("ivy", "female")
    make.person("tom2", "male")
    make.place("Little Stars")
    make.link("ivy", "member_of", "Little Stars", role="assistant teacher")
    make.link("tom2", "member_of", "Little Stars", role="pupil")
    scope = custom_scope(make.ids, ["ivy", "tom2", "Little Stars"])
    answer = kinship.how_related(conn, scope, make.ids["ivy"], make.ids["tom2"])
    assert answer["place_hint"]["text"] == (
        "Ivy is an assistant teacher at Little Stars, where Tom2 is a pupil."
    )
    # A member link without a role gets the word member.
    make.person("ann")
    make.person("bob")
    make.place("Gym")
    make.link("ann", "member_of", "Gym", role="coach")
    make.link("bob", "member_of", "Gym")
    answer = kinship.how_related(
        conn, custom_scope(make.ids, ["ann", "bob", "Gym"]), make.ids["ann"], make.ids["bob"]
    )
    assert answer["place_hint"]["text"] == "Ann is a coach at Gym, where Bob is a member."
    # An ended place link gives no hint.
    make.person("ann2")
    make.person("bob2")
    make.place("Gym")
    make.link("ann2", "member_of", "Gym", role="coach")
    make.link("bob2", "member_of", "Gym", end="2020-01-01")
    answer = kinship.how_related(
        conn, custom_scope(make.ids, ["ann2", "bob2", "Gym"]), make.ids["ann2"], make.ids["bob2"]
    )
    assert answer["place_hint"] is None
    # Leak rule: a hidden place gives no hint, and the name must not leak.
    make.person("ann3")
    make.person("bob3")
    make.place("Gym")
    make.link("ann3", "member_of", "Gym", role="coach")
    make.link("bob3", "member_of", "Gym")
    scope = custom_scope(make.ids, ["ann3", "bob3"])
    answer = kinship.how_related(conn, scope, make.ids["ann3"], make.ids["bob3"])
    assert answer["place_hint"] is None
    assert "Gym" not in str(answer)
    # A kinship beats the place hint.
    make.person("ann4")
    make.person("bob4")
    make.place("Gym")
    make.link("ann4", "spouse", "bob4")
    make.link("ann4", "member_of", "Gym", role="coach")
    make.link("bob4", "member_of", "Gym")
    answer = kinship.how_related(
        conn, custom_scope(make.ids, ["ann4", "bob4", "Gym"]), make.ids["ann4"], make.ids["bob4"]
    )
    assert answer["found"] is True
    assert answer["place_hint"] is None
    # The household hint wins over the place hint. Bas lives with Els. Els is the sister
    # of Jan. Bas and Jan share the club.
    make.person("bas5")
    make.person("els5", "female")
    make.person("jan5")
    make.place("home5")
    make.place("Club")
    make.link("bas5", "lives_at", "home5")
    make.link("els5", "lives_at", "home5")
    make.link("els5", "sibling", "jan5")
    make.link("bas5", "member_of", "Club")
    make.link("jan5", "member_of", "Club")
    answer = kinship.how_related(
        conn,
        custom_scope(make.ids, ["bas5", "els5", "jan5", "home5", "Club"]),
        make.ids["bas5"],
        make.ids["jan5"],
    )
    assert answer["found"] is False
    assert answer["household_hint"] is not None
    assert answer["household_hint"]["text"] == (
        "Bas5 lives in one household with Els5, who is the sister of Jan5."
    )
    assert answer["place_hint"] is None
