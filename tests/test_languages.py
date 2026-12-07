"""The language list: the lookup, the codes on each name write, and the keys."""

import csv
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest

from kenweave import importer, merge, service, vcard
from kenweave.importer import ADD, Decision
from kenweave.web.app import COMMON_LANGUAGES, LANGS

ROOT = Path(__file__).resolve().parents[1]

# Hebrew words from code points, so the file holds no loose marks. "ivrit" with vowel marks.
IVRIT = "עברית"  # ayin bet resh yod tav
IVRIT_VOWELED = "עִבְרִית"  # the same, with three marks
HEBREW_FOR_HEBREW = "עברית"


def code_of(call, *args, **kw):
    with pytest.raises(service.StoreError) as error:
        call(*args, **kw)
    return error.value.code


def message_of(call, *args, **kw):
    with pytest.raises(service.StoreError) as error:
        call(*args, **kw)
    return error.value.message


def new_person(conn, family_bot, name, **kw):
    return service.set_person(conn, family_bot, name=name, **kw)["person"]


@pytest.mark.parametrize(
    ("value", "code"),
    [
        ("he", "he"),
        ("HE", "he"),
        (" he ", "he"),
        ("heb", "he"),
        ("Hebrew", "he"),
        ("hebrew", "he"),
        ("Hebreeuws", "he"),
        (HEBREW_FOR_HEBREW, "he"),
        (IVRIT_VOWELED, "he"),
        ("iw", "he"),
        ("Ivrit", "he"),
        ("Nederlands", "nl"),
        ("Dutch", "nl"),
        ("dut", "nl"),
        ("Flemish", "nl"),
        ("jw", "jv"),
        ("in", "id"),
        ("ji", "yi"),
        # The accent does not matter.
        ("Māori", "mi"),
        ("maori", "mi"),
        ("Volapuk", "vo"),
        ("il", None),
        ("israel", None),
        ("xx", None),
        ("", None),
    ],
)
def test_language_code(conn, value, code):
    assert service.language_code(conn, value) == code


def test_the_language_data(conn, tmp_path):
    # The table and the data file hold the same rows: one row per line, and the codes
    # and the names are unique.
    if not (ROOT / "scripts" / "build_language_rows.py").exists():
        pytest.skip(
            "the build script is in the private scripts/ folder, which this build does not hold"
        )
    lines = list(csv.DictReader((ROOT / "data" / "languages.csv").open(encoding="utf-8")))
    languages = service.list_languages(conn)
    assert len(languages) == len(lines) > 150
    assert len({x["code"] for x in languages}) == len(languages)
    assert len({x["name"] for x in languages}) == len(languages)
    iso3 = conn.execute("SELECT count(DISTINCT iso3) AS n FROM languages").fetchone()["n"]
    assert iso3 == len(lines)
    assert {"code": "he", "name": "Hebrew", "native": HEBREW_FOR_HEBREW} in languages
    # Every language of the web app is in the table.
    codes = {x["code"] for x in languages}
    assert set(LANGS) <= codes and set(COMMON_LANGUAGES) <= codes
    # The foreign keys of the names and the term labels point at the table.
    rows = conn.execute(
        "SELECT conrelid::regclass::text AS t, confrelid::regclass::text AS f"
        " FROM pg_constraint WHERE contype = 'f' AND confrelid = 'languages'::regclass"
    ).fetchall()
    assert {(r["t"], r["f"]) for r in rows} == {
        ("names", "languages"),
        ("vocabulary_term_labels", "languages"),
    }
    # The migration holds the same rows as the build script makes: a hand edit of 0011,
    # or a change of data/ without a new migration, fails here.
    out = tmp_path / "rows.sql"
    script = ROOT / "scripts" / "build_language_rows.py"
    # Our own script with fixed arguments.
    subprocess.run([sys.executable, "-I", str(script), str(out)], check=True)  # noqa: S603
    assert out.read_text() == (ROOT / "migrations" / "0011_language_rows.sql").read_text()


def test_language_codes_in_name_writes(conn, scope_of):
    # A value that is a language and a country is the language: `se` is Northern Sami
    # and also the code of Sweden.
    assert service.country_code(conn, "se") == "SE"
    assert service.language_code(conn, "se") == "se"
    assert service.store_language(conn, "se") == "se"
    # A value that fits two languages is no match, and the message lists them.
    family_bot = scope_of("family-bot")
    person = new_person(conn, family_bot, "Dana Vos")
    conn.execute("UPDATE languages SET names = names || ARRAY['zzdup'] WHERE code IN ('he', 'nl')")
    assert service.language_code(conn, "zzdup") is None
    bad = [{"name": "Dani", "language": "zzdup"}]
    text = message_of(service.set_person, conn, family_bot, person["id"], add_names=bad)
    assert "is the name or the code of more than one language: Dutch, Hebrew." in text
    # A code wins over a name that fits other languages.
    conn.execute("UPDATE languages SET names = names || ARRAY['nl'] WHERE code = 'he'")
    assert service.language_code(conn, "nl") == "nl"
    # The name write stores the code, and the remove matches any form of the language.
    good = new_person(
        conn,
        family_bot,
        "Dana Vos",
        force_new=True,
        add_names=[{"name": "Dani", "language": "Hebrew"}],
    )
    assert good["aliases"][0]["language"] == "he"
    stored = conn.execute(
        "SELECT language FROM names WHERE entity_id = %s", (good["id"],)
    ).fetchall()
    assert [r["language"] for r in stored] == ["he"]
    out = service.set_person(
        conn, family_bot, good["id"], remove_names=[{"name": "dani", "language": "he"}]
    )
    assert out["person"]["aliases"] == []
    again = service.set_person(
        conn, family_bot, good["id"], add_names=[{"name": "Dani", "language": "heb"}]
    )
    assert again["person"]["aliases"][0]["language"] == "he"
    gone = service.set_person(
        conn, family_bot, good["id"], remove_names=[{"name": "Dani", "language": "Hebreeuws"}]
    )
    assert gone["person"]["aliases"] == []
    # An unknown language fails with the list message.
    person = new_person(conn, family_bot, "Dana Vos", force_new=True)
    bad = [{"name": "Dani", "language": "xx"}]
    assert (
        code_of(service.set_person, conn, family_bot, person["id"], add_names=bad)
        == "invalid_input"
    )
    text = message_of(service.set_person, conn, family_bot, person["id"], add_names=bad)
    assert text.startswith("The 'language' 'xx' is not a known language.")
    assert 'Example: {"language": "he"}' in text
    # A country gets the hint, in every form of the name.
    for value in ("il", "IL", "Israel"):
        add = [{"name": "Dani", "language": value}]
        text = message_of(service.set_person, conn, family_bot, person["id"], add_names=add)
        assert f"The 'language' '{value}' is a country, not a language." in text
        assert "Use the code of a language." in text
    # An empty language is no language.
    person = new_person(
        conn, family_bot, "Dana Vos", force_new=True, add_names=[{"name": "Dani", "language": "  "}]
    )
    assert person["aliases"][0]["language"] is None
    rows = conn.execute("SELECT language FROM names WHERE entity_id = %s", (person["id"],))
    assert [r["language"] for r in rows] == [None]
    # The remove with an unknown language fails.
    person = new_person(conn, family_bot, "Dana Vos", force_new=True)
    rule = [{"name": "Dani", "language": "xx"}]
    assert code_of(service.set_person, conn, family_bot, person["id"], remove_names=rule) == (
        "invalid_input"
    )


def test_the_shared_helper_picks_the_best_kind_and_refuses_a_tie(conn):
    def pick(codes, ranks):
        sql = "SELECT public.unique_best_match(%s::text[], %s::int[]) AS c"
        return conn.execute(sql, (codes, ranks)).fetchone()["c"]

    assert pick(["a", "b"], [1, 0]) == "b"
    assert pick(["a", "b"], [1, 1]) is None
    assert pick(["a", "b", "c"], [2, 0, 2]) == "b"
    assert pick(None, None) is None


def test_the_database_refuses_a_wrong_code(conn, scope_of):
    family_bot = scope_of("family-bot")
    person = new_person(conn, family_bot, "Dana Vos")
    with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
        conn.execute(
            "INSERT INTO names (entity_id, name, language, kind)"
            " VALUES (%s, 'Dani', 'Hebrew', 'alias')",
            (person["id"],),
        )
    term = conn.execute("SELECT id FROM vocabulary_terms LIMIT 1").fetchone()["id"]
    with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
        conn.execute(
            "INSERT INTO vocabulary_term_labels (term_id, language, label, kind)"
            " VALUES (%s, 'xx', 'word', 'alternative')",
            (term,),
        )


def test_a_merge_keeps_the_language_of_the_names(conn, scope_of):
    family_bot = scope_of("family-bot")
    keep = new_person(conn, family_bot, "Dana Vos")
    gone = new_person(
        conn, family_bot, "Dana Vos", force_new=True, add_names=[{"name": "Dani", "language": "nl"}]
    )

    merge.merge_person(conn, family_bot, keep["id"], gone["id"])
    aliases = service.get_person(conn, family_bot, keep["id"])["person"]["aliases"]
    assert [(a["name"], a["language"]) for a in aliases] == [("Dani", "nl")]


def test_the_vcard_import_keeps_the_language_of_a_name_that_is_there(conn, scope_of):
    family_bot = scope_of("family-bot")
    person = new_person(
        conn, family_bot, "Dana Vos", add_names=[{"name": "Dani", "language": "he"}]
    )
    card = vcard.parse("BEGIN:VCARD\nVERSION:3.0\nFN:Dana Vos\nNICKNAME:Dee\nEND:VCARD")[0]
    importer.apply(conn, family_bot, [card], {0: Decision(ADD, person["id"])})
    aliases = service.get_person(conn, family_bot, person["id"])["person"]["aliases"]
    assert {(a["name"], a["language"]) for a in aliases} == {("Dani", "he"), ("Dee", None)}
