"""The death date of a person (v0.24.0, part 5 of the birthday reminders plan).

A full date is in the column `death_date`. A year or `unknown` is in `properties.died`.
The store keeps one of the two. Each test is a work session through the tool functions.
Invented names only. The web routes are in tests/test_web.py.
"""

import datetime as dt

import psycopg
import pytest

from kenweave import importer, kinship, periods, service, vcard
from kenweave.errors import StoreError
from kenweave.importer import ADD, CREATE, Decision
from kenweave.merge import merge_person

from .test_birthdays import bdate_for, names_of

D = dt.date


def call(conn, scope, **kw) -> dict:
    return service.set_person(conn, scope, **kw)


def code_of(conn, scope, **kw) -> str:
    with pytest.raises(StoreError) as error:
        service.set_person(conn, scope, **kw)
    assert error.value.code == "invalid_input"
    return error.value.message


def row_of(conn, pid: str) -> dict:
    return conn.execute("SELECT * FROM entities WHERE id = %s", (pid,)).fetchone()


def audit_of(conn, pid: str) -> list[dict]:
    return conn.execute(
        "SELECT old_values, new_values FROM audit_log WHERE target_id = %s ORDER BY id", (pid,)
    ).fetchall()


# --- the three forms ---------------------------------------------------------------------


def test_a_work_session_with_the_three_forms_and_clear(conn, scope_of):
    family_bot = scope_of("family-bot")
    pid = call(conn, family_bot, name="Gerrit Aarts", birthday="1950-02-03")["person"]["id"]
    # A full date goes into the column. get_person shows it, and the answer says deceased.
    out = call(conn, family_bot, person_id=pid, died="2021-03-14")
    assert out["changed"] == ["died"]
    assert out["person"]["died"] == "2021-03-14" and out["person"]["deceased"] is True
    assert row_of(conn, pid)["death_date"] == D(2021, 3, 14)
    assert "died" not in row_of(conn, pid)["properties"]
    audit = audit_of(conn, pid)[-1]
    assert audit["old_values"] == {"death_date": None}
    assert audit["new_values"] == {"death_date": "2021-03-14"}
    # A year replaces the date. The store keeps one of the two, never both.
    out = call(conn, family_bot, person_id=pid, died="2019")
    assert out["person"]["died"] == "2019"
    assert row_of(conn, pid)["death_date"] is None
    assert row_of(conn, pid)["properties"]["died"] == "2019"
    audit = audit_of(conn, pid)[-1]
    assert audit["old_values"] == {"death_date": "2021-03-14", "died": None}
    assert audit["new_values"] == {"death_date": None, "died": "2019"}
    # The word `unknown`, in any case.
    out = call(conn, family_bot, person_id=pid, died="Unknown")
    assert out["person"]["died"] == "unknown" and out["person"]["deceased"] is True
    # A year is also fine for the full date, and the date replaces the year again.
    call(conn, family_bot, person_id=pid, died="2021-03-14")
    assert "died" not in row_of(conn, pid)["properties"]
    # An unchanged value changes nothing.
    assert call(conn, family_bot, person_id=pid, died="2021-03-14")["changed"] == []
    # `clear` takes `died`. Then the person is alive again in every answer.
    out = call(conn, family_bot, person_id=pid, clear=["died"])
    assert out["changed"] == ["died"]
    assert "died" not in out["person"] and "deceased" not in out["person"]
    assert row_of(conn, pid)["death_date"] is None
    assert "died" not in row_of(conn, pid)["properties"]
    # A new person can come with a death.
    new = call(conn, family_bot, name="Hanna Aarts", died="unknown")
    assert new["created"] and "died" in new["changed"]
    assert new["person"]["died"] == "unknown"


# These cases guard the input rules: another form, the future and a date before the birthday.
@pytest.mark.parametrize(
    "value",
    [
        "14-03-2021",
        "2021-3-14",
        "20210314",
        "soon",
        "21",
        "0000",
        "2021-02-30",
        "9999-01-01",
        "9999",
        "1949-12-31",
        "1949",
    ],
)
def test_a_wrong_value_gives_invalid_input_with_an_example_and_writes_nothing(
    conn, scope_of, value
):
    family_bot = scope_of("family-bot")
    pid = call(conn, family_bot, name="Gerrit Aarts", birthday="1950-02-03")["person"]["id"]
    audit_rows = len(audit_of(conn, pid))
    message = code_of(conn, family_bot, person_id=pid, died=value)
    assert '{"died": "2021-03-14"}' in message
    assert row_of(conn, pid)["death_date"] is None
    assert "died" not in row_of(conn, pid)["properties"]
    assert len(audit_of(conn, pid)) == audit_rows


def test_the_checks_cover_the_edges_and_the_order_of_the_two_dates(conn, scope_of):
    family_bot = scope_of("family-bot")
    today = periods.today()
    pid = call(conn, family_bot, name="Gerrit Aarts", birthday="1950-02-03")["person"]["id"]
    # The edges are fine: the birthday itself, the birth year, today and this year.
    for value in ("1950-02-03", "1950", today.isoformat(), str(today.year)):
        assert call(conn, family_bot, person_id=pid, died=value)["person"]["died"] == value
    # A day after today is in the future.
    tomorrow = (today + dt.timedelta(days=1)).isoformat()
    if today.year == (today + dt.timedelta(days=1)).year:
        assert "future" in code_of(conn, family_bot, person_id=pid, died=tomorrow)
    # A birthday after a stored death fails too. The check looks at the final state.
    call(conn, family_bot, person_id=pid, died="1999-05-05")
    assert "before the birthday" in code_of(conn, family_bot, person_id=pid, birthday="2001-01-01")
    assert row_of(conn, pid)["birthday"] == D(1950, 2, 3)
    # In one call, the new pair is checked as a pair.
    out = call(conn, family_bot, person_id=pid, birthday="1990-01-01", died="2005")
    assert out["person"]["birthday"] == "1990-01-01" and out["person"]["died"] == "2005"
    assert "before the birthday" in code_of(conn, family_bot, person_id=pid, birthday="2010-01-01")
    # A birthday without a year has nothing to compare, so any past death is fine.
    other = call(conn, family_bot, name="Mira Aarts", birthday="--06-01", died="1850")["person"]
    assert other["died"] == "1850"
    # A new person with a death before the birthday is not made.
    count = conn.execute("SELECT count(*) AS n FROM entities").fetchone()["n"]
    assert "before the birthday" in code_of(
        conn, family_bot, name="Jonas Aarts", birthday="2000-01-01", died="1999"
    )
    assert conn.execute("SELECT count(*) AS n FROM entities").fetchone()["n"] == count
    # A value and the same field in `clear` fail, as for the other fields.
    assert "'died'" in code_of(conn, family_bot, person_id=pid, died="2020", clear=["died"])
    # An empty value fails. `clear` empties the field.
    assert "empty" in code_of(conn, family_bot, person_id=pid, died="  ")


# --- the answers -------------------------------------------------------------------------


def test_deceased_shows_in_the_lists_and_the_relations_stay(conn, scope_of):
    family_bot = scope_of("family-bot")
    father = call(conn, family_bot, name="Evert Dalen", gender="male", birthday="1940-01-01")
    son = call(conn, family_bot, name="Joost Dalen", gender="male", birthday="1970-01-01")
    father_id, son_id = father["person"]["id"], son["person"]["id"]
    service.add_relation(conn, family_bot, father_id, "parent", son_id)
    # Before the death, no answer has the flag.
    before = kinship.how_related(conn, family_bot, father_id, son_id)
    assert "deceased" not in before["a"]
    call(conn, family_bot, person_id=father_id, died="2021")
    # find_person, related, how_related and get_person show `deceased: true` for the father.
    found = service.find_person(conn, family_bot, "Evert Dalen")
    assert found[0]["person"]["deceased"] is True
    kids = service.related(conn, family_bot, son_id, "parent")
    assert kids["items"][0]["person"]["deceased"] is True
    assert "deceased" not in kids["person"]  # Joost is alive
    how = kinship.how_related(conn, family_bot, father_id, son_id)
    assert how["a"]["deceased"] is True and "deceased" not in how["b"]
    got = service.get_person(conn, family_bot, son_id, ["relations"])
    assert got["relations"][0]["other"]["deceased"] is True
    # The relation and the kinship word stay after the death: he is still the father.
    assert how["found"] and how["relation"] == "parent" and how["label"] == "father"
    assert how["sentence"] == "Evert Dalen is the father of Joost Dalen."
    assert got["relations"][0]["current"] is True
    assert service.related(conn, family_bot, son_id, "parent")["items"][0]["label"] == "father"


def test_a_key_without_the_group_birthday_sees_no_death(conn, scope_of, ids, custom_scope):
    # The leak rule: the death belongs to the field group `birthday` (decision 8).
    family_bot = scope_of("family-bot")
    father = call(conn, family_bot, name="Evert Dalen", gender="male", died="2021-03-14")
    son = call(conn, family_bot, name="Joost Dalen", gender="male")
    father_id, son_id = father["person"]["id"], son["person"]["id"]
    service.add_relation(conn, family_bot, father_id, "parent", son_id)
    world = ids | {"father": father_id, "son": son_id}
    fields = ("relations", "gender", "properties")
    scope = custom_scope(world, ["father", "son"], fields=fields, write=True)
    person = service.get_person(conn, scope, father_id, ["relations"])["person"]
    assert "died" not in person and "deceased" not in person
    assert "died" not in person["properties"]
    assert "deceased" not in service.find_person(conn, scope, "Evert Dalen")[0]["person"]
    assert "deceased" not in service.related(conn, scope, son_id, "parent")["items"][0]["person"]
    how = kinship.how_related(conn, scope, father_id, son_id)
    assert "deceased" not in how["a"] and "deceased" not in how["path"][0]["from"]
    rel = service.get_person(conn, scope, son_id, ["relations"])["relations"][0]
    assert "deceased" not in rel["other"]
    # The same key cannot write the death or clear it.
    for kw in ({"died": "2020"}, {"clear": ["died"]}):
        with pytest.raises(StoreError) as error:
            service.set_person(conn, scope, person_id=son_id, **kw)
        assert error.value.code == "forbidden_field"
    # A key with the group sees the death.
    wide = custom_scope(world, ["father", "son"], fields=(*fields, "birthday"))
    assert service.get_person(conn, wide, father_id)["person"]["died"] == "2021-03-14"


def test_birthdays_within_leaves_out_a_person_who_died_in_all_three_forms(conn, scope_of):
    family_bot = scope_of("family-bot")
    today = periods.today()
    born = bdate_for(2, today).isoformat()
    alive = call(conn, family_bot, name="Alive Bakker", birthday=born)["person"]["id"]
    for name, died in (
        ("Date Bakker", "2020-01-01"),
        ("Year Bakker", "2019"),
        ("Unk Bakker", "unknown"),
    ):
        call(conn, family_bot, name=name, birthday=born, died=died)
    # A birthday without a year is left out too.
    call(
        conn,
        family_bot,
        name="Noyear Bakker",
        birthday=f"--{(today + dt.timedelta(days=2)):%m-%d}",
        died="2018",
    )
    listed = names_of(service.find_person(conn, family_bot, birthdays_within=7, limit=50))
    assert "Alive Bakker" in listed
    assert not [n for n in listed if n.endswith("Bakker") and n != "Alive Bakker"]
    # A person who is alive again is back in the list.
    call(conn, family_bot, person_id=alive, died="2020")
    call(conn, family_bot, person_id=alive, clear=["died"])
    assert "Alive Bakker" in names_of(
        service.find_person(conn, family_bot, birthdays_within=7, limit=50)
    )


# --- merge -------------------------------------------------------------------------------


def test_a_merge_keeps_one_death_and_never_both_forms(conn, scope_of):
    family_bot = scope_of("family-bot")
    keep = call(conn, family_bot, name="Pat Merge")["person"]["id"]
    gone = call(conn, family_bot, name="Pat Merge", force_new=True, died="2020-05-05")["person"][
        "id"
    ]
    assert merge_person(conn, family_bot, keep, gone)["status"] == "merged"
    assert row_of(conn, keep)["death_date"] == D(2020, 5, 5)
    # The staying record keeps its own death, and the year of the other record is not added.
    keep2 = call(conn, family_bot, name="Pit Merge", died="2011")["person"]["id"]
    gone2 = call(conn, family_bot, name="Pit Merge", force_new=True, died="2020-05-05")["person"][
        "id"
    ]
    merge_person(conn, family_bot, keep2, gone2)
    row = row_of(conn, keep2)
    assert row["death_date"] is None and row["properties"]["died"] == "2011"
    # A year from the other record moves too, and the column stays empty.
    keep3 = call(conn, family_bot, name="Puk Merge")["person"]["id"]
    gone3 = call(conn, family_bot, name="Puk Merge", force_new=True, died="unknown")["person"]["id"]
    merge_person(conn, family_bot, keep3, gone3)
    row = row_of(conn, keep3)
    assert row["death_date"] is None and row["properties"]["died"] == "unknown"


# --- vCard -------------------------------------------------------------------------------


def parsed(text: str) -> vcard.Card:
    return vcard.parse("BEGIN:VCARD\nVERSION:4.0\nFN:Test Kaart\n" + text + "\nEND:VCARD")[0]


def test_deathdate_is_read_in_the_forms_of_rfc_6474():
    assert parsed("DEATHDATE:20210314").death_date == D(2021, 3, 14)
    assert parsed("DEATHDATE:2021-03-14T00:00:00Z").death_date == D(2021, 3, 14)
    card = parsed("DEATHDATE:2019")
    assert card.death_date is None and card.death_year == "2019"
    # A wrong value, a future date and a death before the birthday are not imported, and the
    # card says so. One card must not fail a whole file.
    for text in ("DEATHDATE:soon", "DEATHDATE:2021-13-45", "DEATHDATE:9999-01-01"):
        card = parsed(text)
        assert card.death_date is None and card.death_year is None
        assert "DEATHDATE (not valid)" in card.ignored
    card = parsed("BDAY:19800101\nDEATHDATE:19700101")
    assert card.death_date is None and "DEATHDATE (not valid)" in card.ignored
    assert "DEATHDATE" not in parsed("DEATHDATE:2019").ignored


def test_the_import_fills_the_death_only_when_it_is_empty(conn, scope_of):
    family_bot = scope_of("family-bot")
    cards = vcard.parse(
        "BEGIN:VCARD\nVERSION:4.0\nFN:Nieuw Kaartje\nBDAY:19400101\nDEATHDATE:20200202\nEND:VCARD\n"
    )
    report = importer.apply(conn, family_bot, cards, {0: Decision(CREATE)})
    new_id = report[0]["person_id"]
    assert service.get_person(conn, family_bot, new_id)["person"]["died"] == "2020-02-02"
    # "Add to a person" fills an empty death, with a year too.
    empty = call(conn, family_bot, name="Leeg Persoon")["person"]["id"]
    year = vcard.parse("BEGIN:VCARD\nVERSION:4.0\nFN:Leeg Persoon\nDEATHDATE:2015\nEND:VCARD\n")
    importer.apply(conn, family_bot, year, {0: Decision(ADD, empty)})
    assert service.get_person(conn, family_bot, empty)["person"]["died"] == "2015"
    # It does not change a death that is there.
    other = vcard.parse(
        "BEGIN:VCARD\nVERSION:4.0\nFN:Leeg Persoon\nDEATHDATE:20200202\nEND:VCARD\n"
    )
    importer.apply(conn, family_bot, other, {0: Decision(ADD, empty)})
    assert service.get_person(conn, family_bot, empty)["person"]["died"] == "2015"
    # A death before the stored birthday is left out, and the import does not fail.
    born = call(conn, family_bot, name="Geboren Persoon", birthday="1990-01-01")["person"]["id"]
    early = vcard.parse(
        "BEGIN:VCARD\nVERSION:4.0\nFN:Geboren Persoon\nDEATHDATE:19000101\nEND:VCARD\n"
    )
    importer.apply(conn, family_bot, early, {0: Decision(ADD, born)})
    assert "died" not in service.get_person(conn, family_bot, born)["person"]


def test_the_schema_keeps_the_death_date_on_persons_only(conn):
    # Migration 0019: the CHECK is like the one for the birthday. Postgres enforces it
    # also for a SQL that the code does not write.
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "INSERT INTO entities (type, display_name, death_date)"
            " VALUES ('place', 'Nowhere', '2020-01-01')"
        )
