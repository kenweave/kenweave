"""search_notes (docs/plans/done/phase-1-plan.md, section 6)."""

import datetime as dt

import pytest

from kenweave import service

D = dt.date


def search(conn, scope, **kw):
    return service.search_notes(conn, scope, **kw)


def texts(notes):
    return [n["text"] for n in notes]


def test_full_text_finds_stems_and_drops_stop_words(conn, scope_of):
    family_bot = scope_of("family-bot")
    out = search(conn, family_bot, query="the new trainers at the gym")
    assert texts(out) == ["Dana is the new trainer at Fit Gym."]
    assert out[0]["score"] > 0


def test_dutch_text_is_found(conn, scope_of):
    family_bot = scope_of("family-bot")
    service.add_note(conn, family_bot, "Ze fietsen elke zaterdag naar de turnvereniging.")
    assert search(conn, family_bot, query="fietsen turnvereniging")[0]["text"].startswith(
        "Ze fiets"
    )


def test_a_typo_finds_the_note_in_the_second_step(conn, scope_of):
    family_bot = scope_of("family-bot")
    assert texts(search(conn, family_bot, query="trainner")) == [
        "Dana is the new trainer at Fit Gym."
    ]


def test_unrelated_text_finds_nothing(conn, scope_of):
    assert search(conn, scope_of("family-bot"), query="submarine") == []


def test_the_newest_note_comes_first_without_a_query(conn, scope_of):
    # Since v0.21.0 (X4) a call needs a query, an about_id or a date.
    out = search(conn, scope_of("family-bot"), date_from=D(2020, 1, 1), date_to=D(2030, 1, 1))
    dates = [n["date"] for n in out]
    assert dates == sorted(dates, reverse=True) and "score" not in out[0]


def test_about_and_date_range(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    out = search(conn, family_bot, about_id=ids["dana"])
    assert {n["id"] for n in out} == {ids["note_gym"], ids["note_both"]}
    out = search(conn, family_bot, about_id=ids["dana"], date_from=D(2026, 7, 1))
    assert [n["id"] for n in out] == [ids["note_gym"]]
    out = search(conn, family_bot, about_id=ids["dana"], date_to=D(2026, 7, 1))
    assert [n["id"] for n in out] == [ids["note_both"]]
    with pytest.raises(service.StoreError):
        search(conn, family_bot, date_from=D(2026, 7, 1), date_to=D(2026, 6, 1))


def test_about_a_place_and_the_limit(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    assert [n["id"] for n in search(conn, family_bot, about_id=ids["gym"])] == [ids["note_gym"]]
    assert len(search(conn, family_bot, date_from=D(2020, 1, 1), limit=1)) == 1


def test_a_note_with_a_hidden_link_is_not_found(conn, scope_of, ids, custom_scope):
    # note_both links Jan (family), Dana and the party (daycare). Only a wide key sees it.
    assert ids["note_both"] in {
        n["id"] for n in search(conn, scope_of("family-bot"), query="summer")
    }
    assert search(conn, scope_of("cos-bot"), query="summer party") == []
    daycare_only = custom_scope(ids, ["dana", "party"], fields=("notes",))
    assert search(conn, daycare_only, query="summer party") == []


def test_a_note_without_links_follows_its_label(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    note = service.add_note(conn, family_bot, "Zebra crossing idea for the school.")["note"]
    assert [n["id"] for n in search(conn, family_bot, query="zebra")] == [note["id"]]
    assert [n["id"] for n in search(conn, scope_of("cos-bot"), query="zebra")] == [note["id"]]
    other = custom_scope(ids, ["dana"], fields=("notes",))
    assert search(conn, other, query="zebra") == []


def test_the_field_group_and_a_hidden_entity(conn, ids, custom_scope):
    no_notes = custom_scope(ids, ["dana"], fields=("relations",))
    with pytest.raises(service.StoreError) as error:
        search(conn, no_notes, query="trainer")
    assert error.value.code == "forbidden_field"
    narrow = custom_scope(ids, ["dana"], fields=("notes",))
    for about in (ids["jan"], "not-a-uuid"):
        with pytest.raises(service.StoreError) as error:
            search(conn, narrow, about_id=about)
        assert error.value.code == "not_found"


def test_a_miss_is_logged_only_with_a_query(conn, scope_of):
    family_bot = scope_of("family-bot")
    count = lambda: conn.execute("SELECT count(*) AS n FROM search_misses").fetchone()["n"]  # noqa: E731
    before = count()
    service.search_notes(conn, family_bot, query="submarine", log_miss=True)
    assert count() == before + 1
    service.search_notes(conn, family_bot, date_from=D(2100, 1, 1), log_miss=True)
    service.search_notes(conn, family_bot, query="trainer", log_miss=True)
    assert count() == before + 1
    last = conn.execute("SELECT tool, query FROM search_misses ORDER BY id DESC LIMIT 1")
    assert last.fetchone() == {"tool": "search_notes", "query": "submarine"}
