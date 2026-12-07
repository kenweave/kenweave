"""Reverse pairs and add_relation."""

import datetime as dt

import pytest

from kenweave import service


@pytest.fixture
def pair(conn, scope_of):
    """Two new people that have no relation yet."""
    made = service.add_note(
        conn,
        scope_of("family-bot"),
        "Two new people.",
        new_people=[{"name": "Una"}, {"name": "Ben"}],
    )
    return tuple(p["id"] for p in made["created_people"])


def count(conn, a, b) -> int:
    row = conn.execute(
        "SELECT count(*) AS n FROM relations WHERE subject_id IN (%(a)s, %(b)s)"
        " AND object_id IN (%(a)s, %(b)s)",
        {"a": a, "b": b},
    ).fetchone()
    return row["n"]


def test_the_store_keeps_one_row_and_knows_the_reverse(conn, scope_of, pair):
    family_bot = scope_of("family-bot")
    una, ben = pair
    # "Ben is a child of Una" is the same fact as "Una is a parent of Ben".
    out = service.add_relation(conn, family_bot, ben, "child", una)
    assert out["created"] is True
    assert out["relation"]["predicate"] == "parent"
    assert out["relation"]["subject"]["id"] == una
    assert out["relation"]["object"]["id"] == ben
    assert count(conn, una, ben) == 1
    assert [
        r["person"]["id"] for r in service.related(conn, family_bot, ben, "parent")["items"]
    ] == [una]
    assert [
        r["person"]["id"] for r in service.related(conn, family_bot, una, "child")["items"]
    ] == [ben]


def test_the_same_fact_in_both_forms_gives_one_row(conn, scope_of, pair):
    family_bot = scope_of("family-bot")
    una, ben = pair
    service.add_relation(conn, family_bot, una, "parent", ben)
    again = service.add_relation(conn, family_bot, ben, "child", una)
    assert again["created"] is False
    assert count(conn, una, ben) == 1


@pytest.mark.parametrize("predicate", ["spouse", "sibling", "friend", "knows"])
def test_a_symmetric_predicate_goes_both_ways_with_one_row(conn, scope_of, pair, predicate):
    family_bot = scope_of("family-bot")
    una, ben = pair
    first = service.add_relation(conn, family_bot, una, predicate, ben)
    second = service.add_relation(conn, family_bot, ben, predicate, una)
    assert first["created"] is True
    assert second["created"] is False
    assert count(conn, una, ben) == 1
    assert [
        r["person"]["id"] for r in service.related(conn, family_bot, una, predicate)["items"]
    ] == [ben]
    assert [
        r["person"]["id"] for r in service.related(conn, family_bot, ben, predicate)["items"]
    ] == [una]


def test_add_relation_ends_a_marriage(conn, scope_of, pair):
    family_bot = scope_of("family-bot")
    una, ben = pair
    service.add_relation(conn, family_bot, una, "spouse", ben, start_date=dt.date(2020, 1, 1))
    assert service.related(conn, family_bot, una, "spouse")["items"]
    # No start date in the second call: the call is about the open relation.
    ended = service.add_relation(conn, family_bot, una, "spouse", ben, end_date=dt.date(2024, 1, 1))
    assert ended["created"] is False
    assert ended["relation"]["end_date"] == "2024-01-01"
    assert ended["relation"]["start_date"] == "2020-01-01"
    assert service.related(conn, family_bot, una, "spouse")["items"] == []
    assert count(conn, una, ben) == 1


def test_a_new_period_after_an_ended_one_needs_a_start_date(conn, scope_of, pair):
    family_bot = scope_of("family-bot")
    una, ben = pair
    service.add_relation(conn, family_bot, una, "knows", ben)
    service.add_relation(conn, family_bot, una, "knows", ben, end_date=dt.date(2024, 1, 1))
    with pytest.raises(service.StoreError) as error:
        service.add_relation(conn, family_bot, una, "knows", ben)
    assert error.value.code == "invalid_input"
    # With a start date, the call makes a new period.
    again = service.add_relation(
        conn, family_bot, una, "knows", ben, start_date=dt.date(2025, 1, 1)
    )
    assert again["created"] is True


def test_qualifier_and_role(conn, scope_of, ids, pair):
    family_bot = scope_of("family-bot")
    una, ben = pair
    out = service.add_relation(conn, family_bot, una, "parent", ben, qualifier="foster")
    assert out["relation"]["qualifier"] == "foster"
    out = service.add_relation(
        conn, family_bot, ids["dana"], "member_of", ids["daycare"], role="cook"
    )
    assert out["relation"]["role"] == "cook"
    # A foster parent counts as a parent in derived relations.
    assert [
        r["person"]["id"] for r in service.related(conn, family_bot, ben, "parent")["items"]
    ] == [una]


def test_a_friend_is_not_an_acquaintance(conn, scope_of, pair):
    # The two relations stay apart, so a bot can list the friends of a child without the
    # acquaintances.
    family_bot = scope_of("family-bot")
    una, ben = pair
    service.add_relation(conn, family_bot, una, "friend", ben)
    assert service.related(conn, family_bot, una, "knows")["items"] == []
    friends = service.related(conn, family_bot, una, "friend")["items"]
    assert [(r["person"]["id"], r["label"]) for r in friends] == [(ben, "friend")]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"predicate": "colleague"},
        {"predicate": "spouse", "qualifier": "biological"},
        {"predicate": "parent", "qualifier": "godparent"},
        {"predicate": "parent", "role": "trainer"},
        {"predicate": "spouse", "start_date": dt.date(2024, 1, 2), "end_date": dt.date(2024, 1, 1)},
    ],
)
def test_invalid_input(conn, scope_of, pair, kwargs):
    with pytest.raises(service.StoreError) as error:
        service.add_relation(conn, scope_of("family-bot"), pair[0], object_id=pair[1], **kwargs)
    assert error.value.code == "invalid_input"


def test_a_person_cannot_be_their_own_relation(conn, scope_of, pair):
    with pytest.raises(service.StoreError) as error:
        service.add_relation(conn, scope_of("family-bot"), pair[0], "knows", pair[0])
    assert error.value.code == "invalid_input"


def test_the_types_of_the_ends_are_checked(conn, scope_of, ids, pair):
    family_bot = scope_of("family-bot")
    with pytest.raises(service.StoreError) as error:
        service.add_relation(conn, family_bot, pair[0], "parent", ids["h_linden"])
    assert error.value.code == "invalid_input"
    # lives_at also has a reverse name.
    out = service.add_relation(conn, family_bot, ids["h_linden"], "has_resident", pair[0])
    assert out["relation"]["predicate"] == "lives_at"
    assert out["relation"]["subject"]["id"] == pair[0]


# --- the guard against a second current link (docs/plans/done/web-batch-plan.md) ----------------


def _error(conn, scope, a, predicate, b, **kw):
    with pytest.raises(service.StoreError) as error:
        service.add_relation(conn, scope, a, predicate, b, **kw)
    return error.value


def test_a_start_date_for_an_open_link_without_one_updates_the_link(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    # Jan to Noa: an open parent link without a start date.
    out = service.add_relation(
        conn, family_bot, ids["jan"], "parent", ids["noa"], start_date=dt.date(2014, 6, 8)
    )
    assert out["created"] is False
    rows = conn.execute(
        "SELECT * FROM relations WHERE subject_id = %s AND predicate = 'parent' AND object_id = %s",
        (ids["jan"], ids["noa"]),
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["start_date"] == dt.date(2014, 6, 8) and rows[0]["end_date"] is None


def test_a_past_period_is_refused_while_the_open_link_has_no_start(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    err = _error(
        conn,
        family_bot,
        ids["jan"],
        "parent",
        ids["noa"],
        start_date=dt.date(2000, 1, 1),
        end_date=dt.date(2000, 6, 1),
    )
    assert err.code == "invalid_input"
    assert "That link has no start date." in err.message
    assert "update_relation" in err.message
    # The open link is untouched: it has no start date and it is still open.
    row = conn.execute(
        "SELECT * FROM relations WHERE subject_id = %s AND predicate = 'parent' AND object_id = %s",
        (ids["jan"], ids["noa"]),
    ).fetchone()
    assert row["start_date"] is None and row["end_date"] is None
    assert count(conn, ids["jan"], ids["noa"]) == 1


def test_an_overlapping_period_is_refused_and_names_the_start_of_the_open_link(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    # Jan to Sanne: an open spouse link that started on 2012-08-18.
    err = _error(
        conn, family_bot, ids["jan"], "spouse", ids["sanne"], start_date=dt.date(2020, 1, 1)
    )
    assert err.code == "invalid_input"
    assert "That link started on '2012-08-18'." in err.message
    assert "update_relation" in err.message
    assert count(conn, ids["jan"], ids["sanne"]) == 1


def test_a_closed_period_before_the_open_link_is_allowed(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    out = service.add_relation(
        conn,
        family_bot,
        ids["jan"],
        "spouse",
        ids["sanne"],
        start_date=dt.date(2000, 1, 1),
        end_date=dt.date(2005, 6, 1),
    )
    assert out["created"] is True
    assert count(conn, ids["jan"], ids["sanne"]) == 2


def test_the_guard_gives_not_found_when_an_end_is_hidden(conn, scope_of, ids):
    # The leak key sees Noa, not Jan. The overlap error must not leak the open link.
    leak = scope_of("leak")
    hidden = _error(conn, leak, ids["jan"], "parent", ids["noa"], start_date=dt.date(2000, 1, 1))
    unknown = _error(conn, leak, "00000000-0000-0000-0000-000000000000", "parent", ids["noa"])
    assert hidden.code == unknown.code == "not_found"
    assert hidden.message == unknown.message
