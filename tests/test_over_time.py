"""Answers over time: the one definition of current, the flag, the overlap and the date.

See docs/plans/done/answers-over-time-plan.md. Invented names only.
"""

import datetime as dt
import uuid

import pytest

from kenweave import kinship, periods, service


def make_person(conn, scope, name):
    return service.create_person(conn, scope, name=name)["person"]["id"]


def make_place(conn, scope, name):
    return service.set_place(conn, scope, name=name)["place"]["id"]


# --- the current flag --------------------------------------------------------------------


def test_the_flag_on_place_members(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    place = make_place(conn, family_bot, "Flag Place")
    p_open = make_person(conn, family_bot, "Flag Open")
    p_ended = make_person(conn, family_bot, "Flag Ended")
    p_future = make_person(conn, family_bot, "Flag Future")
    p_today = make_person(conn, family_bot, "Flag Today")
    d = periods.today()
    service.add_relation(conn, family_bot, p_open, "member_of", place)
    service.add_relation(
        conn, family_bot, p_ended, "member_of", place, end_date=dt.date(2020, 1, 1)
    )
    service.add_relation(
        conn, family_bot, p_future, "member_of", place, start_date=d + dt.timedelta(days=30)
    )
    service.add_relation(conn, family_bot, p_today, "member_of", place, end_date=d)
    got = {
        m["person"]["name"]: m["current"]
        for m in service.get_place(conn, family_bot, place, include_ended=True)["members"]
    }
    # A link that ends on day D is active on day D. A future start is not active.
    assert got == {
        "Flag Open": True,
        "Flag Ended": False,
        "Flag Future": False,
        "Flag Today": True,
    }
    default = {
        m["person"]["name"]: m["current"]
        for m in service.get_place(conn, family_bot, place)["members"]
    }
    assert default == {"Flag Open": True, "Flag Today": True}


def test_the_flag_on_the_relations_and_household_of_a_person(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    pid = make_person(conn, family_bot, "Flag Person")
    open_link = service.add_relation(conn, family_bot, pid, "knows", ids["anna"])["relation"]["id"]
    ended_link = service.add_relation(
        conn, family_bot, pid, "knows", ids["lars"], end_date=dt.date(2021, 1, 1)
    )["relation"]["id"]
    data = service.get_person(conn, family_bot, pid, ["relations"])
    flags = {r["link_id"]: r["current"] for r in data["relations"]}
    assert flags[open_link] is True
    assert flags[ended_link] is False
    hh = service.create_household(conn, family_bot, name="Flag House")["place"]["id"]
    service.add_relation(conn, family_bot, pid, "lives_at", hh, end_date=dt.date(2022, 1, 1))
    data = service.get_person(conn, family_bot, pid, ["household"])
    assert len(data["households"]) == 1
    assert data["households"][0]["current"] is False


# --- get_place with the kindergarten of the seed -----------------------------------------


def test_get_place_lists_the_current_members_by_default(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    members = service.get_place(conn, family_bot, ids["kindergarten"])["members"]
    assert [m["person"]["name"] for m in members] == ["Victor Mulder"]
    assert all(m["current"] for m in members)
    all_members = service.get_place(conn, family_bot, ids["kindergarten"], include_ended=True)[
        "members"
    ]
    flags = {m["person"]["name"]: m["current"] for m in all_members}
    assert flags == {
        "Sophie Peters": False,
        "Victor Mulder": True,
        "Noa Vos": False,
        "Lars de Wit": False,
    }


def test_the_role_filter_is_case_insensitive(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    for role in ("teacher", "Teacher", "TEACHER"):
        got = service.get_place(conn, family_bot, ids["kindergarten"], role=role)["members"]
        assert [m["person"]["name"] for m in got] == ["Victor Mulder"]


def test_the_overlap_finds_the_teacher_of_the_child(conn, scope_of, ids):
    """The question of the roadmap: who was the teacher, when the child was there?"""
    family_bot = scope_of("family-bot")
    got = service.get_place(
        conn, family_bot, ids["kindergarten"], person_id=ids["noa"], role="teacher"
    )["members"]
    assert [m["person"]["name"] for m in got] == ["Sophie Peters"]
    assert got[0]["current"] is False
    got = service.get_place(
        conn, family_bot, ids["kindergarten"], person_id=ids["lars"], role="teacher"
    )["members"]
    assert [m["person"]["name"] for m in got] == ["Victor Mulder"]
    assert got[0]["current"] is True


def test_the_overlap_shows_the_stay_of_the_person(conn, scope_of, ids):
    """A current teacher of a place that the child has left is not the current teacher."""
    family_bot = scope_of("family-bot")
    noa = service.get_place(conn, family_bot, ids["kindergarten"], person_id=ids["noa"])
    assert [(s["role"], s["end_date"], s["current"]) for s in noa["person_stays"]] == [
        ("pupil", "2022-06-30", False)
    ]
    lars = service.get_place(conn, family_bot, ids["kindergarten"], person_id=ids["lars"])
    assert [s["current"] for s in lars["person_stays"]] == [False]
    jan = service.get_place(conn, family_bot, ids["kindergarten"], person_id=ids["jan"])
    assert jan["person_stays"] == []
    # Without person_id, the answer has no stays.
    assert "person_stays" not in service.get_place(conn, family_bot, ids["kindergarten"])


def test_a_member_without_dates_overlaps_every_stay(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    kees = make_person(conn, family_bot, "Kees Bakker")
    service.add_relation(conn, family_bot, kees, "member_of", ids["kindergarten"], role="volunteer")
    got = service.get_place(conn, family_bot, ids["kindergarten"], person_id=ids["noa"])["members"]
    names = {m["person"]["name"] for m in got}
    assert names == {"Sophie Peters", "Kees Bakker"}
    assert {m["person"]["name"] for m in got if m["current"]} == {"Kees Bakker"}


def test_a_person_without_a_link_to_the_place_gets_an_empty_list(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    got = service.get_place(conn, family_bot, ids["kindergarten"], person_id=ids["jan"])["members"]
    assert got == []


def test_find_at_a_place_finds_only_the_current_members(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    got = service.find_person(
        conn, family_bot, at={"entity_id": ids["kindergarten"], "role": "teacher"}
    )
    names = {m["person"]["name"] for m in got}
    assert names == {"Victor Mulder"}


# --- the date of related and how_related ---------------------------------------------------


def test_related_with_a_date_follows_the_marriages_of_tim(conn, scope_of, ids, names):
    family_bot = scope_of("family-bot")
    # The seed holds two marriages of Tim: one with Els until 2023-06-30, and one with
    # Anna from 2024-05-11.
    assert names(service.related(conn, family_bot, ids["tim"], "spouse")) == {"anna"}
    answer = service.related(conn, family_bot, ids["tim"], "spouse", date=dt.date(2023, 6, 1))
    assert names(answer) == {"els"}
    assert answer["date"] == "2023-06-01"
    answer = service.related(conn, family_bot, ids["tim"], "spouse", date=dt.date(2024, 1, 1))
    assert answer["items"] == []
    assert answer["date"] == "2024-01-01"
    answer = service.related(conn, family_bot, ids["tim"], "spouse")
    assert answer["date"] is None


def test_how_related_with_a_date(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    answer = kinship.how_related(conn, family_bot, ids["tim"], ids["els"], date=dt.date(2023, 6, 1))
    assert answer["found"] is True
    assert answer["relation"] == "spouse"
    assert answer["date"] == "2023-06-01"
    # Today, the marriage is over. The people stay related through Mila, but the name
    # 'spouse' is gone.
    answer = kinship.how_related(conn, family_bot, ids["tim"], ids["els"])
    assert answer["found"] is True
    assert answer["relation"] is None
    assert answer["date"] is None


def test_the_place_hint_follows_the_date(conn, scope_of, ids):
    """Sophie left the kindergarten. The hint exists on the day of her stay, not today."""
    family_bot = scope_of("family-bot")
    answer = kinship.how_related(
        conn, family_bot, ids["sophie"], ids["noa"], date=dt.date(2021, 9, 1)
    )
    assert answer["found"] is False
    assert answer["place_hint"] is not None
    assert answer["date"] == "2021-09-01"
    answer = kinship.how_related(conn, family_bot, ids["sophie"], ids["noa"])
    assert answer["found"] is False
    assert answer["place_hint"] is None
    assert answer["household_hint"] is None


def test_the_household_hint_follows_the_date(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    hh = service.create_household(conn, family_bot, name="Time House")["place"]["id"]
    a = make_person(conn, family_bot, "House A")
    b = make_person(conn, family_bot, "House B")
    service.add_relation(conn, family_bot, a, "lives_at", hh, start_date=dt.date(2020, 1, 1))
    rel_b = service.add_relation(
        conn, family_bot, b, "lives_at", hh, start_date=dt.date(2020, 1, 1)
    )
    service.end_relation(conn, family_bot, rel_b["relation"]["id"], dt.date(2021, 1, 1))
    answer = kinship.how_related(conn, family_bot, a, b, date=dt.date(2020, 6, 1))
    assert answer["household_hint"] is not None
    answer = kinship.how_related(conn, family_bot, a, b, date=dt.date(2021, 6, 1))
    assert answer["household_hint"] is None


# --- the leak rule of the new answers (plan section 6) -------------------------------------


def test_the_overlap_leaks_nothing(conn, scope_of, ids, custom_scope):
    # A scope that sees the person and the place, but not the overlapping member.
    sees_only = custom_scope(ids, ["noa", "kindergarten"])
    got = service.get_place(conn, sees_only, ids["kindergarten"], person_id=ids["noa"])["members"]
    assert got == []
    # An overlapping member that is hidden: not_found, the same as an unknown ID.
    with pytest.raises(service.StoreError) as err:
        service.get_place(conn, sees_only, ids["kindergarten"], person_id=ids["sophie"])
    assert err.value.code == "not_found"
    with pytest.raises(service.StoreError) as err2:
        service.get_place(conn, sees_only, ids["kindergarten"], person_id=uuid.uuid4().hex)
    assert err2.value.code == "not_found"


def test_the_date_changes_nothing_about_leaks(conn, scope_of, ids):
    # The leak key sees the leak-test label only. Noa's parents stay hidden, with or
    # without a date.
    leak = scope_of("leak")
    answer = service.related(conn, leak, ids["noa"], "parent")
    assert answer["items"] == []
    assert answer["date"] is None
    answer = service.related(conn, leak, ids["noa"], "parent", date=dt.date(2020, 1, 1))
    assert answer["items"] == []
    assert answer["date"] == "2020-01-01"
