"""The `birthdays_within` input of find_person (the plan of the birthday reminders).

The date work sits in the store. The list holds the people with a birthday from today
until today plus the days, in date order, with the date, the days and the new age.
Invented names only.
"""

import datetime as dt

import pytest

from kenweave import periods, service
from kenweave.errors import StoreError


def bdate_for(offset_days: int, today: dt.date) -> dt.date:
    """The birth date of a person whose next birthday is today plus the days."""
    target = today + dt.timedelta(days=offset_days)
    year = target.year - 30
    while True:
        try:
            return dt.date(year, target.month, target.day)
        except ValueError:
            # 29 February: a step back to a year with that day.
            year -= 1


def make_birthday_person(conn, scope, name: str, offset_days: int) -> str:
    """A person with a birthday today plus the days. The key's default label makes it visible."""
    return service.create_person(
        conn, scope, name=name, birthday=bdate_for(offset_days, periods.today())
    )["person"]["id"]


def new_label(conn, key_id: str, name: str) -> str:
    """A label named `name` that the key holds. The test rolls back after the call."""
    row = conn.execute(
        "INSERT INTO entities (type, display_name) VALUES ('label', %s) RETURNING id", (name,)
    ).fetchone()
    user_id = conn.execute("SELECT user_id FROM keys WHERE id = %s", (key_id,)).fetchone()[
        "user_id"
    ]
    conn.execute(
        "INSERT INTO label_access (label_id, kind, owner_id) VALUES (%s, 'private', %s)",
        (row["id"], user_id),
    )
    conn.execute("INSERT INTO key_labels (key_id, label_id) VALUES (%s, %s)", (key_id, row["id"]))
    return str(row["id"])


def tag(conn, entity_id: str, label_id: str) -> None:
    conn.execute(
        "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)", (entity_id, label_id)
    )


def item_of(matches, name: str):
    for m in matches:
        if m["person"]["name"] == name:
            return m
    raise AssertionError(f"{name} is not in the list")


def names_of(matches) -> list[str]:
    return [m["person"]["name"] for m in matches]


# --- the date work of the store -----------------------------------------------------------


def test_29_february_is_on_28_february_in_a_year_without_that_day():
    assert periods.next_birthday(2, 29, dt.date(2026, 1, 1)) == dt.date(2026, 2, 28)
    assert periods.next_birthday(2, 29, dt.date(2028, 1, 1)) == dt.date(2028, 2, 29)
    # After 28 February of a year without that day, the birthday is in the next year.
    assert periods.next_birthday(2, 29, dt.date(2026, 3, 1)) == dt.date(2027, 2, 28)
    assert periods.next_birthday(1, 2, dt.date(2026, 12, 28)) == dt.date(2027, 1, 2)


# --- the window ----------------------------------------------------------------------------


def test_the_person_with_a_birthday_today_is_listed(conn, scope_of):
    family_bot = scope_of("family-bot")
    d = periods.today()
    pid = make_birthday_person(conn, family_bot, "Berta Bakker", 0)
    item = item_of(service.find_person(conn, family_bot, birthdays_within=7), "Berta Bakker")
    assert item["person"]["id"] == pid
    assert item["next_birthday"] == d.isoformat()
    assert item["days_until"] == 0
    assert item["turns"] == d.year - bdate_for(0, d).year


def test_the_seven_day_window_with_the_value_seven(conn, scope_of):
    family_bot = scope_of("family-bot")
    d = periods.today()
    make_birthday_person(conn, family_bot, "Fie Jansen", 7)
    make_birthday_person(conn, family_bot, "Gert de Boer", 8)
    item = item_of(service.find_person(conn, family_bot, birthdays_within=7), "Fie Jansen")
    t7 = d + dt.timedelta(days=7)
    assert item["next_birthday"] == t7.isoformat()
    assert item["days_until"] == 7
    assert item["turns"] == t7.year - bdate_for(7, d).year
    seven = names_of(service.find_person(conn, family_bot, birthdays_within=7))
    assert "Gert de Boer" not in seven
    eight = names_of(service.find_person(conn, family_bot, birthdays_within=8))
    assert "Gert de Boer" in eight


def test_zero_is_today_only(conn, scope_of):
    family_bot = scope_of("family-bot")
    make_birthday_person(conn, family_bot, "Berta Bakker", 0)
    make_birthday_person(conn, family_bot, "Cees de Vries", 1)
    zero = names_of(service.find_person(conn, family_bot, birthdays_within=0))
    assert "Berta Bakker" in zero
    assert "Cees de Vries" not in zero


def test_the_list_is_in_date_order(conn, scope_of):
    family_bot = scope_of("family-bot")
    make_birthday_person(conn, family_bot, "Fie Jansen", 7)
    make_birthday_person(conn, family_bot, "Berta Bakker", 0)
    names = names_of(service.find_person(conn, family_bot, birthdays_within=7))
    assert names.index("Berta Bakker") < names.index("Fie Jansen")


# --- the forms of the birthday --------------------------------------------------------------


def test_a_birthday_without_a_year_has_no_turns(conn, scope_of):
    family_bot = scope_of("family-bot")
    t = periods.today() + dt.timedelta(days=7)
    pid = service.create_person(
        conn, family_bot, name="Ivar van den Berg", birthday_no_year=f"--{t.month:02d}-{t.day:02d}"
    )["person"]["id"]
    item = item_of(service.find_person(conn, family_bot, birthdays_within=7), "Ivar van den Berg")
    assert item["next_birthday"] == t.isoformat()
    assert item["days_until"] == 7
    assert "turns" not in item
    assert not any(
        m["person"]["id"] == pid for m in service.find_person(conn, family_bot, birthdays_within=6)
    )


def test_the_29th_of_february_follows_the_day_of_the_store(conn, scope_of):
    family_bot = scope_of("family-bot")
    d = periods.today()
    service.create_person(conn, family_bot, name="Femke Jansen", birthday=dt.date(1980, 2, 29))
    nb = periods.next_birthday(2, 29, d)
    within = (nb - d).days
    item = item_of(service.find_person(conn, family_bot, birthdays_within=within), "Femke Jansen")
    assert item["next_birthday"] == nb.isoformat()
    assert item["days_until"] == within
    assert item["turns"] == nb.year - 1980


def test_the_turn_of_the_year(conn, scope_of, monkeypatch):
    """A call on 28 December finds the birthday of 2 January of the next year."""
    family_bot = scope_of("family-bot")
    monkeypatch.setattr(periods, "today", lambda: dt.date(2026, 12, 28))
    pid = service.create_person(
        conn, family_bot, name="Hans de Groot", birthday=dt.date(1990, 1, 2)
    )["person"]["id"]
    item = item_of(service.find_person(conn, family_bot, birthdays_within=7), "Hans de Groot")
    assert item["next_birthday"] == "2027-01-02"
    assert item["days_until"] == 5
    assert item["turns"] == 37
    assert not any(
        m["person"]["id"] == pid for m in service.find_person(conn, family_bot, birthdays_within=4)
    )


# --- the scope ------------------------------------------------------------------------------


def test_the_label_filter_keeps_the_people_of_the_label(conn, scope_of):
    family_bot = scope_of("family-bot")
    other = new_label(conn, family_bot.key_id, "bday-other")
    other2 = new_label(conn, family_bot.key_id, "bday-other2")
    in_label = make_birthday_person(conn, family_bot, "Fie Jansen", 7)
    tag(conn, in_label, other)
    out_label = make_birthday_person(conn, family_bot, "Gert de Boer", 7)
    tag(conn, out_label, other2)
    lid = new_label(conn, family_bot.key_id, "bday-label")
    tag(conn, in_label, lid)
    # The scope reads the labels of the key at the start of the call.
    family_bot = scope_of("family-bot")
    names = names_of(service.find_person(conn, family_bot, birthdays_within=7, label="bday-label"))
    assert names == ["Fie Jansen"]


def test_a_person_the_key_cannot_see_is_not_listed(conn, scope_of, ids, custom_scope):
    # A write key without the default labels of family_bot makes the person invisible to family_bot.
    other = custom_scope(ids, [], write=True, fields=("relations", "birthday"))
    hidden = service.create_person(
        conn, other, name="Hilda Visser", birthday=bdate_for(0, periods.today())
    )["person"]["id"]
    family_bot = scope_of("family-bot")
    assert not any(
        m["person"]["id"] == hidden
        for m in service.find_person(conn, family_bot, birthdays_within=7)
    )
    tag(conn, hidden, new_label(conn, family_bot.key_id, "bday-hilda"))
    family_bot = scope_of("family-bot")
    assert any(
        m["person"]["id"] == hidden
        for m in service.find_person(conn, family_bot, birthdays_within=7)
    )


def test_a_key_without_the_birthday_field_group_fails(conn, scope_of, ids, custom_scope):
    no_bday = custom_scope(ids, ["dana"], fields=("relations",))
    with pytest.raises(StoreError) as err:
        service.find_person(conn, no_bday, birthdays_within=7)
    assert err.value.code == "forbidden_field"
    assert "field group 'birthday'" in err.value.message
    assert "['birthday', 'relations']" in err.value.message


def test_the_call_with_another_search_fails(conn, scope_of):
    family_bot = scope_of("family-bot")
    with pytest.raises(StoreError) as err:
        service.find_person(conn, family_bot, query="Dana", birthdays_within=7)
    assert err.value.code == "invalid_input"
    assert "alone" in err.value.message
    with pytest.raises(StoreError):
        service.find_person(conn, family_bot, needs_lookup=True, label="family", birthdays_within=7)
