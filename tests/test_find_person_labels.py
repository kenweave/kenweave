"""The `label` input of find_person as a string or a list of strings.

A person matches when it has one of the labels. The answer is one list, with each
person once. A string stays valid, so a call that works today still works.
Invented names only.
"""

import datetime as dt

import pytest

from kenweave import periods, service
from kenweave.errors import StoreError
from kenweave.seed import DEV_KEYS

from .test_http import base_url, client_for, world  # noqa: F401  (module fixtures)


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


def names_of(matches) -> list[str]:
    return [m["person"]["name"] for m in matches]


def bdate_for(offset_days: int, today: dt.date) -> dt.date:
    """The birth date of a person whose next birthday is today plus the days."""
    target = today + dt.timedelta(days=offset_days)
    year = target.year - 30
    while True:
        try:
            return dt.date(year, target.month, target.day)
        except ValueError:
            year -= 1


# --- two labels give one list without doubles ------------------------------------------------


def test_two_labels_give_one_list_without_doubles(conn, scope_of):
    family_bot = scope_of("family-bot")
    label_a = new_label(conn, family_bot.key_id, "multi-a")
    label_b = new_label(conn, family_bot.key_id, "multi-b")
    # Three people: one with each label, one with both.
    p1 = service.create_person(conn, family_bot, name="Arie Boon")["person"]["id"]
    p2 = service.create_person(conn, family_bot, name="Bep Maas")["person"]["id"]
    p3 = service.create_person(conn, family_bot, name="Cas Verdwen")["person"]["id"]
    tag(conn, p1, label_a)
    tag(conn, p2, label_b)
    tag(conn, p3, label_a)
    tag(conn, p3, label_b)
    family_bot = scope_of("family-bot")
    names = names_of(service.find_person(conn, family_bot, label=["multi-a", "multi-b"]))
    assert names == ["Arie Boon", "Bep Maas", "Cas Verdwen"]


def test_a_person_with_both_labels_shows_once(conn, scope_of):
    family_bot = scope_of("family-bot")
    label_a = new_label(conn, family_bot.key_id, "once-a")
    label_b = new_label(conn, family_bot.key_id, "once-b")
    p1 = service.create_person(conn, family_bot, name="Dini Kok")["person"]["id"]
    tag(conn, p1, label_a)
    tag(conn, p1, label_b)
    family_bot = scope_of("family-bot")
    matches = service.find_person(conn, family_bot, label=["once-a", "once-b"])
    assert names_of(matches) == ["Dini Kok"]


# --- a string works as before ------------------------------------------------------------------


def test_a_string_still_works(conn, scope_of):
    family_bot = scope_of("family-bot")
    label_x = new_label(conn, family_bot.key_id, "str-x")
    p1 = service.create_person(conn, family_bot, name="Evi Sant")["person"]["id"]
    tag(conn, p1, label_x)
    family_bot = scope_of("family-bot")
    names = names_of(service.find_person(conn, family_bot, label="str-x"))
    assert names == ["Evi Sant"]


# --- a label that the key does not hold fails --------------------------------------------------


def test_a_label_the_key_does_not_hold_fails(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    # The leak key holds the label 'leak-test', family-bot does not.
    with pytest.raises(StoreError) as err:
        service.find_person(conn, family_bot, label=["family", "leak-test"])
    assert err.value.code == "not_found"
    assert "leak-test" in err.value.message


# --- an empty list fails ------------------------------------------------------------------------


def test_an_empty_list_fails(conn, scope_of):
    family_bot = scope_of("family-bot")
    with pytest.raises(StoreError) as err:
        service.find_person(conn, family_bot, label=[])
    assert err.value.code == "invalid_input"
    assert "empty list" in err.value.message


# --- a list with birthdays_within gives the birthdays of both labels --------------------------


def test_a_list_with_birthdays_within_gives_both_labels(conn, scope_of):
    family_bot = scope_of("family-bot")
    label_a = new_label(conn, family_bot.key_id, "bday-a")
    label_b = new_label(conn, family_bot.key_id, "bday-b")
    today = periods.today()
    p1 = service.create_person(conn, family_bot, name="Fie Jansen", birthday=bdate_for(3, today))[
        "person"
    ]["id"]
    p2 = service.create_person(conn, family_bot, name="Gert de Boer", birthday=bdate_for(5, today))[
        "person"
    ]["id"]
    # A person with neither label: the call must leave it out.
    service.create_person(conn, family_bot, name="Hans de Rijs")
    tag(conn, p1, label_a)
    tag(conn, p2, label_b)
    family_bot = scope_of("family-bot")
    items = service.find_person(conn, family_bot, birthdays_within=7, label=["bday-a", "bday-b"])
    names = [i["person"]["name"] for i in items]
    assert "Fie Jansen" in names
    assert "Gert de Boer" in names
    assert "Hans de Rijs" not in names


# --- the leak rule ------------------------------------------------------------------------------


def test_a_key_cannot_see_a_person_that_has_one_of_the_labels(conn, scope_of, ids, custom_scope):
    # The leak rule: a person the key cannot see is not in a list of two labels,
    # also when the person has one of the labels of the store. The person gets the
    # default label of the other key, which the family bot does not hold.
    family_bot = scope_of("family-bot")
    other = custom_scope(ids, [], write=True, fields=("relations",))
    hidden = service.create_person(conn, other, name="Ines Krol")["person"]["id"]
    family_bot = scope_of("family-bot")
    assert not any(
        m["person"]["id"] == hidden
        for m in service.find_person(conn, family_bot, label=["family", "daycare"])
    )
    # Tag the person with a label the key holds: now the person shows once.
    tag(conn, hidden, new_label(conn, family_bot.key_id, "multi-leak"))
    family_bot = scope_of("family-bot")
    matches = service.find_person(conn, family_bot, label=["family", "multi-leak"])
    assert sum(1 for m in matches if m["person"]["id"] == hidden) == 1


def test_a_hidden_label_gives_the_same_text_as_an_unknown_label(conn, scope_of):
    # The leak rule: a label of the store that the key does not hold ('leak-test') and a
    # name that is no label give the same text. The answer does not show that it exists.
    family_bot = scope_of("family-bot")
    texts = []
    for name in ("leak-test", "no-such-label"):
        with pytest.raises(StoreError) as err:
            service.find_person(conn, family_bot, label=["family", name])
        assert err.value.code == "not_found"
        texts.append(err.value.message.replace(name, "<name>"))
    assert texts[0] == texts[1]


async def test_two_labels_in_one_text_get_the_list_form(base_url):  # noqa: F811
    # A small model may send two labels as one text. The answer shows the list form with
    # labels the key holds, and no ID hint: a label name is no ID.
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        result = await client.call_tool("find_person", {"label": "family, daycare"})
    error = result.structured_content["error"]
    assert error["code"] == "not_found"
    assert 'give a list: {"label": ["daycare", "family"]}' in error["message"]
    assert "Check the ID" not in error["message"]
    for sentence in error["message"].split(". "):
        assert len(sentence.split()) <= 20, sentence
