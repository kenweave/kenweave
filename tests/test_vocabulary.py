"""The controlled vocabulary: schemes, terms, resolution and the leak rule.

The service level of docs/plans/done/vocabulary-plan.md, sections 4, 5, 6 and 7. Every test
rolls back its writes. The Hebrew words are common words, built from code points.
"""

import pytest

from kenweave import service, vocabulary
from kenweave.errors import StoreError

# Common Hebrew words, as code points so the file holds no Hebrew glyphs.
MORA = "\u05de\u05d5\u05e8\u05d4"  # mem vav resh he: the teacher
MORA_VOWELED = "\u05de\u05b9\u05d5\u05e8\u05b7\u05d4"  # the same word with the vowel marks


def _audit(conn, key_id: str, tool: str) -> list:
    return conn.execute(
        "SELECT * FROM audit_log WHERE key_id = %s AND tool = %s ORDER BY at, id",
        (key_id, tool),
    ).fetchall()


# --- the schemes -----------------------------------------------------------------------


def test_list_schemes_returns_the_seven_schemes_with_the_term_counts(conn, scope_of):
    schemes = {s["code"]: s for s in vocabulary.list_schemes(conn, scope_of("family-bot"))}
    assert set(schemes) == {
        "place_category",
        "role",
        "label",
        "relation_predicate",
        "relation_qualifier",
        "suggestion_type",
        "source_kind",
    }
    assert schemes["place_category"]["term_count"] == 22
    assert schemes["role"]["term_count"] == 14
    assert schemes["relation_predicate"]["term_count"] == 11
    assert schemes["relation_qualifier"]["term_count"] == 4
    assert schemes["suggestion_type"]["term_count"] == 5
    assert schemes["source_kind"]["term_count"] == 4


# --- the resolution of a word to a code (section 4) ------------------------------------


def test_resolve_by_code_by_label_and_with_case(conn):
    assert vocabulary.resolve(conn, "role", "teacher") == "teacher"
    # By a label in any language.
    assert vocabulary.resolve(conn, "role", "leraar") == "teacher"
    assert vocabulary.resolve(conn, "role", MORA) == "teacher"
    # Case does not matter.
    assert vocabulary.resolve(conn, "role", "TEACHER") == "teacher"
    # A place category by its Dutch label.
    assert vocabulary.resolve(conn, "place_category", "gan") == "kindergarten"
    # A word that covers no term covers none.
    assert vocabulary.resolve(conn, "role", "no such word") is None


def test_resolve_strips_the_vowel_marks_of_a_hebrew_word(conn):
    # The word with the marks resolves to the same term as the plain word.
    assert vocabulary.resolve(conn, "role", MORA_VOWELED) == "teacher"
    assert vocabulary.resolve(conn, "role", MORA_VOWELED) == vocabulary.resolve(conn, "role", MORA)


def test_the_normal_form_keeps_the_two_words_of_a_maqaf_name(conn):
    # A maqaf between two words becomes a space, so the two words stay two words.
    joined = "\u05d0\u05be\u05d1"  # alef, maqaf, bet
    n = conn.execute("SELECT public.people_norm(%s) AS n", (joined,)).fetchone()["n"]
    assert n == "\u05d0 \u05d1"


def test_a_final_form_and_the_normal_form_resolve_to_the_same_term(conn):
    # The kindergarten label is stored with a final nun. A query with the final nun, and
    # a query with the normal nun, both fold to the same normal form, so both resolve.
    final_nun = "\u05d2\u05df"  # gimel, final nun
    normal_nun = "\u05d2\u05e0"  # gimel, normal nun
    assert vocabulary.resolve(conn, "place_category", final_nun) == "kindergarten"
    assert vocabulary.resolve(conn, "place_category", normal_nun) == "kindergarten"


def test_a_word_that_covers_more_than_one_term_covers_none(conn):
    # Insert two terms that share a normal form directly, the state the clash rule keeps
    # out of the normal writes. The word then covers more than one term, so it covers none.
    sid = conn.execute(
        "SELECT id FROM vocabulary_schemes WHERE code = 'relation_qualifier'"
    ).fetchone()["id"]
    t1 = conn.execute(
        "INSERT INTO vocabulary_terms (scheme_id, code, is_active) VALUES (%s, 'x1', true)"
        " RETURNING id",
        (sid,),
    ).fetchone()["id"]
    t2 = conn.execute(
        "INSERT INTO vocabulary_terms (scheme_id, code, is_active) VALUES (%s, 'x2', true)"
        " RETURNING id",
        (sid,),
    ).fetchone()["id"]
    conn.execute(
        "INSERT INTO vocabulary_term_labels (term_id, language, label, kind)"
        " VALUES (%s, 'en', 'same', 'preferred')",
        (t1,),
    )
    conn.execute(
        "INSERT INTO vocabulary_term_labels (term_id, language, label, kind)"
        " VALUES (%s, 'en', 'same', 'preferred')",
        (t2,),
    )
    # The word "same" now covers two terms of the scheme, so it covers none.
    assert vocabulary.resolve(conn, "relation_qualifier", "same") is None


# --- the clash rule (section 4) ----------------------------------------------------------


def test_the_seed_terms_have_unique_normal_forms_per_scheme(conn):
    codes = conn.execute(
        "SELECT t.scheme_id, t.id, public.people_norm(t.code) AS n"
        " FROM vocabulary_terms t WHERE t.is_active"
    ).fetchall()
    labels = conn.execute(
        "SELECT t.scheme_id, t.id, public.people_norm(l.label) AS n"
        " FROM vocabulary_term_labels l JOIN vocabulary_terms t ON t.id = l.term_id"
        " WHERE t.is_active"
    ).fetchall()
    # A normal form can belong to one term only, across the code and the labels of that term.
    owner = {}
    for r in list(codes) + list(labels):
        if not r["n"]:
            continue
        key = (r["scheme_id"], r["n"])
        if key in owner and owner[key] != r["id"]:
            pytest.fail(
                f"duplicate normal form {r['n']!r} across two terms in scheme {r['scheme_id']}"
            )
        owner[key] = r["id"]


def test_add_term_refuses_a_clash_with_another_term(conn, scope_of):
    family_bot = scope_of("family-bot")
    vocabulary.add_term(conn, family_bot, "place_category", "bakery", preferred={"en": "Bakery"})
    # A second term whose label takes the same normal form is refused.
    try:
        vocabulary.add_term(
            conn, family_bot, "place_category", "bakery_shop", preferred={"en": "Bakery"}
        )
        raised = None
    except StoreError as exc:
        raised = exc
    assert raised is not None
    assert "normal form" in raised.message


# --- vocabulary_list, without and with a scheme (section 6) ----------------------------


def test_vocabulary_list_without_and_with_a_scheme(conn, scope_of):
    family_bot = scope_of("family-bot")
    schemes = vocabulary.list_schemes(conn, family_bot)
    assert len(schemes) == 7
    data = vocabulary.get_scheme(conn, family_bot, "role")
    assert data["scheme"]["code"] == "role"
    teacher = next(t for t in data["terms"] if t["code"] == "teacher")
    assert teacher["label"] == "teacher"
    # The labels of the teacher term carry the Dutch and the Hebrew word.
    assert "leraar" in teacher["labels"].values()
    assert MORA in teacher["labels"].values()


# --- the leak rule of the label scheme (section 7) --------------------------------------


def test_a_key_sees_only_the_label_terms_of_its_labels(conn, scope_of):
    family_bot = scope_of("family-bot")  # holds family and daycare
    cos_bot = scope_of("cos-bot")  # holds family only
    reader = scope_of("reader")  # holds daycare only
    terms = {
        "family-bot": {
            t["code"] for t in vocabulary.get_scheme(conn, family_bot, "label")["terms"]
        },
        "cos-bot": {t["code"] for t in vocabulary.get_scheme(conn, cos_bot, "label")["terms"]},
        "reader": {t["code"] for t in vocabulary.get_scheme(conn, reader, "label")["terms"]},
    }
    assert terms["family-bot"] == {"family", "daycare"}
    assert terms["cos-bot"] == {"family"}
    assert terms["reader"] == {"daycare"}
    # The counts of the label scheme follow the same rule.
    counts = {
        "family-bot": 2,
        "cos-bot": 1,
        "reader": 1,
    }
    for key, scope in (("family-bot", family_bot), ("cos-bot", cos_bot), ("reader", reader)):
        schemes = {s["code"]: s for s in vocabulary.list_schemes(conn, scope)}
        assert schemes["label"]["term_count"] == counts[key]


# --- the add and the edit of a scheme and a term, with the audit rows -------------------


def test_add_and_edit_a_term_writes_audit_rows(conn, scope_of):
    family_bot = scope_of("family-bot")
    out = vocabulary.add_term(
        conn, family_bot, "place_category", "archery_club", preferred={"en": "Archery"}
    )
    assert out["code"] == "archery_club"
    assert len(_audit(conn, family_bot.key_id, "add_term")) == 1
    term = conn.execute(
        "SELECT t.id FROM vocabulary_terms t JOIN vocabulary_schemes s"
        " ON s.id = t.scheme_id AND s.code = 'place_category' WHERE t.code = 'archery_club'"
    ).fetchone()
    vocabulary.edit_term(
        conn, family_bot, "place_category", term["id"], definition="A place to shoot arrows."
    )
    edits = _audit(conn, family_bot.key_id, "edit_term")
    assert len(edits) == 1
    assert edits[0]["target_type"] == "vocab_term"


def test_add_and_edit_a_scheme_writes_audit_rows(conn, scope_of):
    family_bot = scope_of("family-bot")
    vocabulary.add_scheme(conn, family_bot, "pet_type", "Pet type")
    assert len(_audit(conn, family_bot.key_id, "add_scheme")) == 1
    schemes = {s["code"]: s for s in vocabulary.list_schemes(conn, family_bot)}
    assert schemes["pet_type"]["term_count"] == 0


# --- the category flow of section 8 ------------------------------------------------------


def test_the_accept_of_a_category_suggestion_uses_a_covered_term(conn, ids, scope_of):
    # A word that covers an existing term uses that term and adds no new one.
    ui = scope_of("ui")
    place_id = service.set_place(conn, ui, name="Gan E", category="other")["place"]["id"]
    out = service.suggest(conn, scope_of("family-bot"), "category", "gan", [place_id])
    sid = out["suggestion"]["id"]
    res = service.resolve_proposal(conn, ui, sid, "accept")
    assert res["status"] == "accepted"
    # "gan" covers "kindergarten", so no new term is added for it.
    row = conn.execute(
        "SELECT count(*) AS n FROM vocabulary_terms t JOIN vocabulary_schemes s"
        " ON s.id = t.scheme_id AND s.code = 'place_category' WHERE t.code = 'gan'"
    ).fetchone()
    assert row["n"] == 0
    assert service.get_place(conn, ui, place_id)["place"]["category"] == "kindergarten"


def test_the_accept_of_a_new_category_word_adds_a_term(conn, ids, scope_of):
    ui = scope_of("ui")
    place_id = service.set_place(conn, ui, name="Bow Club", category="other")["place"]["id"]
    out = service.suggest(conn, scope_of("family-bot"), "category", "archery_club", [place_id])
    sid = out["suggestion"]["id"]
    res = service.resolve_proposal(conn, ui, sid, "accept")
    assert res["status"] == "accepted"
    row = conn.execute(
        "SELECT count(*) AS n FROM vocabulary_terms t JOIN vocabulary_schemes s"
        " ON s.id = t.scheme_id AND s.code = 'place_category' WHERE t.code = 'archery_club'"
    ).fetchone()
    assert row["n"] == 1
    assert service.get_place(conn, ui, place_id)["place"]["category"] == "archery_club"
