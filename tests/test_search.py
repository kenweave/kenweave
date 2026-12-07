"""The name search tiers and the miss log (docs/plans/done/phase-1-plan.md, section 3)."""

import pytest

from kenweave import search, service

# A Hebrew word with the vowel marks, and the same word without them. Built from code
# points so the file holds no Hebrew glyphs.
MORA = "\u05de\u05d5\u05e8\u05d4"  # mem vav resh he
MORA_VOWELED = "\u05de\u05b9\u05d5\u05e8\u05b7\u05d4"  # the same word, with two marks


def make(conn, scope, **kw):
    return service.create_person(conn, scope, **kw)["person"]["id"]


def find(conn, scope, query, **kw):
    return service.find_person(conn, scope, query=query, **kw)


def test_exact_beats_prefix_beats_fuzzy_beats_substring(conn, scope_of):
    family_bot = scope_of("family-bot")
    make(conn, family_bot, name="Zelda Quillon")
    make(conn, family_bot, name="Zelda Quillonberg")
    make(conn, family_bot, name="Zelda Quilon")
    make(conn, family_bot, name="Mizelda Quillon")
    out = find(conn, family_bot, "Zelda Quillon")
    assert [m["person"]["name"] for m in out][:4] == [
        "Zelda Quillon",
        "Zelda Quillonberg",
        "Zelda Quilon",
        "Mizelda Quillon",
    ]
    scores = [m["score"] for m in out][:4]
    assert scores == sorted(scores, reverse=True) and scores[0] == 1.0 and scores[1] == 0.9


def test_prefix_tier_ignores_word_order(conn, scope_of, ids):
    out = find(conn, scope_of("family-bot"), "had dan")
    assert out[0]["person"]["id"] == ids["dana"] and out[0]["score"] == 0.9


def test_accents_are_ignored_in_both_directions(conn, scope_of):
    family_bot = scope_of("family-bot")
    pid = make(conn, family_bot, name="José Müller")
    assert find(conn, family_bot, "jose muller")[0]["person"]["id"] == pid
    pid2 = make(conn, family_bot, name="Zoe Plain")
    assert find(conn, family_bot, "Zoë Plain")[0]["person"]["id"] == pid2


def test_hebrew_vowel_marks_do_not_matter_in_both_directions(conn, scope_of):
    family_bot = scope_of("family-bot")
    pid = make(conn, family_bot, name="Rivka Levi")
    service.set_person(
        conn,
        family_bot,
        person_id=pid,
        add_names=[{"name": MORA_VOWELED, "kind": "nickname", "language": "he"}],
    )
    # A query without the marks finds the person, and a query with the marks finds it too.
    no_marks = [m["person"]["id"] for m in find(conn, family_bot, MORA)]
    with_marks = [m["person"]["id"] for m in find(conn, family_bot, MORA_VOWELED)]
    assert pid in no_marks
    assert pid in with_marks


def test_a_final_form_in_the_name_folds_to_the_normal_form(conn, scope_of):
    # The name is stored with a final mem. A query with the final mem finds the person,
    # and a query with the normal mem finds it too, because the normal form folds them.
    final_mem = "\u05d0\u05d1\u05e8\u05d4\u05dd"  # alef bet resh he, final mem
    normal_mem = "\u05d0\u05d1\u05e8\u05d4\u05de"  # the same word, normal mem
    pid = make(conn, scope_of("family-bot"), name=final_mem)
    by_final = [m["person"]["id"] for m in find(conn, scope_of("family-bot"), final_mem)]
    by_normal = [m["person"]["id"] for m in find(conn, scope_of("family-bot"), normal_mem)]
    assert pid in by_final
    assert pid in by_normal


def test_a_typo_in_each_word_still_finds_the_person(conn, scope_of, ids):
    out = find(conn, scope_of("family-bot"), "Dan Hadad")
    assert out[0]["person"]["id"] == ids["dana"]


def test_unrelated_words_do_not_match(conn, scope_of):
    assert find(conn, scope_of("family-bot"), "Xqzvw Zzzzqx") == []


def test_a_short_query_is_a_substring_search(conn, scope_of):
    out = find(conn, scope_of("family-bot"), "a", limit=3)
    assert len(out) == 3 and {m["score"] for m in out} <= {0.6, 0.9}


def test_special_characters_are_plain_text(conn, scope_of):
    family_bot = scope_of("family-bot")
    for text in ("%", "_", "\\", "100%", "!!!"):
        assert find(conn, family_bot, text) == []


def test_the_description_finds_an_unnamed_person_below_names(conn, scope_of, ids):
    out = find(conn, scope_of("family-bot"), "father from the daycare")
    hit = next(m for m in out if m["person"]["id"] == ids["unnamed"])
    assert hit["matched_on"] == "description" and hit["score"] == 0.5
    assert (
        find(conn, scope_of("family-bot"), "fathers daycare")[0]["person"]["id"] == ids["unnamed"]
    )


def test_a_name_ranks_above_a_description(conn, scope_of):
    family_bot = scope_of("family-bot")
    named = make(conn, family_bot, name="Daycare Dave")
    described = make(conn, family_bot, description="the lady from the daycare")
    out = find(conn, family_bot, "daycare")
    order = [m["person"]["id"] for m in out]
    assert order.index(named) < order.index(described)


def test_nothing_outside_the_scope_matches(conn, scope_of, ids):
    reader = scope_of("reader")
    assert find(conn, reader, "Jan") == []
    # The unnamed daycare person is in the daycare scope, so the reader sees it.
    assert find(conn, reader, "father daycare")[0]["person"]["id"] == ids["unnamed"]
    assert find(conn, scope_of("cos-bot"), "father daycare") == []


def test_the_name_search_and_the_related_tool_work_together(conn, scope_of, ids):
    # v0.21.0: the relation search left find_person. The model searches by name, and the
    # related tool answers the relation.
    out = find(conn, scope_of("family-bot"), "Dana")
    assert [m["person"]["id"] for m in out] == [ids["dana"]]
    parents = service.related(conn, scope_of("family-bot"), ids["yara"], "parent")
    assert ids["dana"] in {r["person"]["id"] for r in parents["items"]}


# --- the miss log ------------------------------------------------------------------------


def misses(conn):
    return conn.execute("SELECT * FROM search_misses ORDER BY id").fetchall()


def test_the_row_keeps_the_key_and_the_filters(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    before = len(misses(conn))
    service.find_person(conn, family_bot, query="Nobody Atall", log_miss=True)
    rows = misses(conn)
    assert len(rows) == before + 1
    assert rows[-1]["query"] == "Nobody Atall" and rows[-1]["tool"] == "find_person"
    assert str(rows[-1]["key_id"]) == family_bot.key_id and rows[-1]["filters"] == {}
    # The filters go into the row.
    at = {"entity_id": ids["daycare"]}
    service.find_person(conn, family_bot, query="Nobody", at=at, log_miss=True)
    assert misses(conn)[-1]["filters"] == {"at": at}


def test_a_hit_and_a_call_without_the_flag_add_no_row(conn, scope_of):
    family_bot = scope_of("family-bot")
    before = len(misses(conn))
    service.find_person(conn, family_bot, query="Dana", log_miss=True)
    service.find_person(conn, family_bot, query="Nobody Atall")
    assert len(misses(conn)) == before


def test_a_search_without_text_adds_no_row(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    before = len(misses(conn))
    service.find_person(conn, family_bot, at={"entity_id": ids["daycare"]}, log_miss=True)
    assert len(misses(conn)) == before


def test_a_read_only_key_logs_and_a_hidden_person_is_a_miss(conn, scope_of):
    reader = scope_of("reader")
    service.find_person(conn, reader, query="Jan Vos", log_miss=True)
    assert str(misses(conn)[-1]["key_id"]) == reader.key_id


def test_the_operator_lists_and_prunes_misses(conn, scope_of):
    family_bot = scope_of("family-bot")
    for text in ("Qwerty One", "qwérty one", "Other Miss"):
        service.find_person(conn, family_bot, query=text, log_miss=True)
    rows = search.list_misses(conn, limit=50)
    top = next(r for r in rows if r["query"] == "qwerty one")
    assert top["misses"] == 2 and top["tool"] == "find_person"
    assert search.list_misses(conn, days=1)
    conn.execute("UPDATE search_misses SET at = now() - interval '40 days'")
    assert search.list_misses(conn, days=30) == []
    assert search.prune_misses(conn, 30) >= 3
    assert misses(conn) == []


def test_the_web_search_does_not_log(conn, scope_of):
    before = len(misses(conn))
    service.list_people(conn, scope_of("family-bot"), query="Nobody Atall")
    assert len(misses(conn)) == before


@pytest.mark.parametrize("text", ["", "   "])
def test_an_empty_query_is_invalid(conn, scope_of, text):
    with pytest.raises(service.StoreError):
        service.find_person(conn, scope_of("family-bot"), query=text)
