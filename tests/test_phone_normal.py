"""Phone numbers in the normal form (plan part 4).

The normal form is a '+', then digits only. A local number is completed with the phone code of
the country of the current household of the person. The commands channels check and channels
fix read and change the numbers of a live store.
"""

import pytest

from kenweave import admin_cli, importer, service, vcard
from kenweave.errors import StoreError
from kenweave.importer import CREATE, Decision


def normal(raw: str, code: str | None = None) -> str:
    """The normal form of the raw number, as the store makes it.

    A local number (a single `0` at the front) is completed with the phone code of the
    country of the household. A `+` or a `00` at the front already holds the code.
    """
    digits = "".join(ch for ch in raw if ch not in " -().")
    if digits.startswith("00"):
        return "+" + digits[2:]
    if digits.startswith("0"):
        return "+" + (code or "") + digits[1:]
    return digits


def code_of(call, *args, **kw):
    with pytest.raises(StoreError) as error:
        call(*args, **kw)
    return error.value.code


def test_a_local_number_is_completed_with_the_household_country(conn, scope_of):
    family_bot = scope_of("family-bot")
    place = service.create_household(
        conn,
        family_bot,
        name="Test House P1",
        address={"street": "Testweg 10", "city": "Teststad", "country": "Netherlands"},
    )["place"]["id"]
    person = service.create_person(conn, family_bot, name="Tess T1")["person"]["id"]
    service.add_relation(conn, family_bot, person, "lives_at", place)
    raw = "06 9988 7766"
    out = service.set_person(
        conn, family_bot, person_id=person, add_channels=[{"kind": "phone", "value": raw}]
    )  # fmt: skip
    assert out["person"]["channels"] == [
        {"kind": "phone", "value": normal(raw, "31"), "preferred": False}
    ]


def test_a_local_number_without_a_household_is_refused_and_writes_nothing(conn, scope_of):
    family_bot = scope_of("family-bot")
    person = service.create_person(conn, family_bot, name="Tess T2")["person"]["id"]
    raw = "06 1111 2222"
    assert (
        code_of(
            service.set_person,
            conn,
            family_bot,
            person_id=person,
            add_channels=[{"kind": "phone", "value": raw}],
        )
        == "invalid_input"
    )
    assert (
        conn.execute(
            "SELECT count(*) AS n FROM channels WHERE entity_id = %s", (person,)
        ).fetchone()["n"]
        == 0
    )


def test_a_zero_zero_prefix_is_an_already_given_code(conn, scope_of):
    family_bot = scope_of("family-bot")
    person = service.create_person(conn, family_bot, name="Tess T3")["person"]["id"]
    raw = "0031 6 1234 5678"
    out = service.set_person(
        conn, family_bot, person_id=person, add_channels=[{"kind": "whatsapp", "value": raw}]
    )  # fmt: skip
    assert out["person"]["channels"] == [
        {"kind": "whatsapp", "value": normal(raw), "preferred": False}
    ]


def test_separators_leave_the_number_and_the_value_is_not_duplicated(conn, scope_of):
    family_bot = scope_of("family-bot")
    person = service.create_person(conn, family_bot, name="Tess T4")["person"]["id"]
    raw = "+972 50-123-4567"
    out = service.set_person(
        conn, family_bot, person_id=person, add_channels=[{"kind": "phone", "value": raw}]
    )  # fmt: skip
    stored = out["person"]["channels"]
    assert stored == [{"kind": "phone", "value": normal(raw), "preferred": False}]
    # An add of the same number in another form is a no-op, not a second channel.
    out = service.set_person(  # fmt: skip
        conn,
        family_bot,
        person_id=person,
        add_channels=[{"kind": "phone", "value": stored[0]["value"]}],
    )
    assert out["changed"] == [] and len(out["person"]["channels"]) == 1


def test_set_channels_gives_the_same_error_for_a_number_it_cannot_complete(conn, scope_of):
    family_bot = scope_of("family-bot")
    person = service.create_person(conn, family_bot, name="Tess T5")["person"]["id"]
    raw = "06 3333 4444"
    # The person has no household, so the store cannot complete the number, and it writes nothing.
    assert (
        code_of(service.set_channels, conn, family_bot, person, [{"kind": "phone", "value": raw}])
        == "invalid_input"
    )
    assert (
        conn.execute(
            "SELECT count(*) AS n FROM channels WHERE entity_id = %s", (person,)
        ).fetchone()["n"]
        == 0
    )
    # A number the store can complete is stored in the normal form.
    place = service.create_household(
        conn,
        family_bot,
        name="Test House P4",
        address={"street": "Testweg 14", "city": "Teststad", "country": "Netherlands"},
    )["place"]["id"]
    service.add_relation(conn, family_bot, person, "lives_at", place)
    out = service.set_channels(conn, family_bot, person, [{"kind": "phone", "value": raw}])
    assert out["channels"] == [{"kind": "phone", "value": normal(raw, "31"), "preferred": False}]


def _dispatch_channels(conn, argv: list[str]):
    return admin_cli._dispatch(conn, admin_cli.build_parser().parse_args(argv))  # noqa: SLF001


def test_a_zero_in_parentheses_after_the_code_is_removed(conn, scope_of, capsys):
    family_bot = scope_of("family-bot")
    person = service.create_person(conn, family_bot, name="Tess T12")["person"]["id"]
    raw_nl = "+31 (0)6 1234 5678"
    out = service.set_person(
        conn, family_bot, person_id=person, add_channels=[{"kind": "phone", "value": raw_nl}]
    )  # fmt: skip
    # The '(0)' after the country code is gone, and the number is in the normal form.
    assert out["person"]["channels"] == [
        {"kind": "phone", "value": "+316" + "12345678", "preferred": False}
    ]
    raw_il = "+972 (0)50 123 4567"
    out = service.set_person(
        conn, family_bot, person_id=person, add_channels=[{"kind": "whatsapp", "value": raw_il}]
    )  # fmt: skip
    assert out["person"]["channels"] == [
        {"kind": "phone", "value": "+316" + "12345678", "preferred": False},
        {"kind": "whatsapp", "value": "+972" + "501234567", "preferred": False},
    ]


def test_a_zero_after_the_code_without_brackets_stays(conn, scope_of):
    # A `0` after the country code without brackets is part of the number, for example
    # in Italy. The store keeps it.
    family_bot = scope_of("family-bot")
    person = service.create_person(conn, family_bot, name="Tess T20")["person"]["id"]
    raw_it = "+39 06 6982 1234"
    out = service.set_person(
        conn, family_bot, person_id=person, add_channels=[{"kind": "phone", "value": raw_it}]
    )  # fmt: skip
    assert out["person"]["channels"] == [
        {"kind": "phone", "value": "+390" + "669821234", "preferred": False}
    ]
    raw_ci = "+225 07 0123 4567"
    out = service.set_person(
        conn, family_bot, person_id=person, add_channels=[{"kind": "phone", "value": raw_ci}]
    )  # fmt: skip
    # The answer lists the channels by value, so the Italian number is second.
    assert out["person"]["channels"] == [
        {"kind": "phone", "value": "+225" + "0701234567", "preferred": False},
        {"kind": "phone", "value": "+390" + "669821234", "preferred": False},
    ]


def test_a_stored_number_with_the_parenthesized_zero_is_listed_and_fixed(conn, scope_of, capsys):
    family_bot = scope_of("family-bot")
    person = service.create_person(conn, family_bot, name="Tess T15")["person"]["id"]
    # A value that a version of the store before the normal form stored as it was written.
    old = "+31 (0)6 1234 5678"
    conn.execute(
        "INSERT INTO channels (entity_id, kind, value, preferred) VALUES (%s, 'phone', %s, false)",
        (person, old),
    )
    _dispatch_channels(conn, ["channels", "check"])
    out = capsys.readouterr().out
    assert old in out
    # check changes nothing.
    value = conn.execute("SELECT value FROM channels WHERE entity_id = %s", (person,)).fetchone()[
        "value"
    ]
    assert value == old
    _dispatch_channels(conn, ["channels", "fix", "--apply"])
    capsys.readouterr()
    value = conn.execute("SELECT value FROM channels WHERE entity_id = %s", (person,)).fetchone()[
        "value"
    ]
    assert value == "+316" + "12345678"


def test_a_remove_in_the_local_form_finds_the_stored_normal_form(conn, scope_of):
    family_bot = scope_of("family-bot")
    place = service.create_household(
        conn,
        family_bot,
        name="Test House P8",
        address={"street": "Testweg 17", "city": "Teststad", "country": "Israel"},
    )["place"]["id"]
    person = service.create_person(conn, family_bot, name="Tess T16")["person"]["id"]
    service.add_relation(conn, family_bot, person, "lives_at", place)
    raw = "+972 50 123 4567"
    out = service.set_person(
        conn, family_bot, person_id=person, add_channels=[{"kind": "phone", "value": raw}]
    )  # fmt: skip
    assert out["person"]["channels"] == [
        {"kind": "phone", "value": normal(raw), "preferred": False}
    ]
    # A remove in the local form finds the stored normal form, as a write does.
    out = service.set_person(  # fmt: skip
        conn,
        family_bot,
        person_id=person,
        remove_channels=[{"kind": "phone", "value": "050-123-4567"}],
    )
    assert out["person"]["channels"] == []
    # A person without a household: the store cannot complete the number, so the channel stays.
    other = service.create_person(conn, family_bot, name="Tess T17")["person"]["id"]
    service.set_channels(conn, family_bot, other, [{"kind": "phone", "value": raw}])
    out = service.set_person(  # fmt: skip
        conn,
        family_bot,
        person_id=other,
        remove_channels=[{"kind": "phone", "value": "050-123-4567"}],
    )
    assert out["person"]["channels"] == [
        {"kind": "phone", "value": normal(raw), "preferred": False}
    ]


def test_the_fix_summary_without_apply_counts_both_sides(conn, scope_of, capsys):
    family_bot = scope_of("family-bot")
    place = service.create_household(
        conn,
        family_bot,
        name="Test House P9",
        address={"street": "Testweg 18", "city": "Teststad", "country": "Netherlands"},
    )["place"]["id"]
    person = service.create_person(conn, family_bot, name="Tess T18")["person"]["id"]
    service.add_relation(conn, family_bot, person, "lives_at", place)
    raw = "06 5555 6666"
    conn.execute(
        "INSERT INTO channels (entity_id, kind, value, preferred) VALUES (%s, 'phone', %s, false)",
        (person, raw),
    )
    # A number the store cannot complete, because the person has no household.
    other = service.create_person(conn, family_bot, name="Tess T19")["person"]["id"]
    stuck = "06 7777 8888"
    conn.execute(
        "INSERT INTO channels (entity_id, kind, value, preferred) VALUES (%s, 'phone', %s, false)",
        (other, stuck),
    )

    _dispatch_channels(conn, ["channels", "fix"])
    result = capsys.readouterr()
    assert (
        "1 phone numbers that the store can change, 1 that the store cannot change." in result.err
    )
    # fix without --apply changes nothing.
    value = conn.execute("SELECT value FROM channels WHERE entity_id = %s", (person,)).fetchone()[
        "value"
    ]
    assert value == raw

    _dispatch_channels(conn, ["channels", "fix", "--apply"])
    result = capsys.readouterr()
    assert "1 phone numbers changed, 1 that the store cannot change." in result.err
    value = conn.execute("SELECT value FROM channels WHERE entity_id = %s", (person,)).fetchone()[
        "value"
    ]
    assert value == normal(raw, "31")


def test_the_channels_check_and_fix_commands(conn, scope_of, capsys):
    family_bot = scope_of("family-bot")
    place = service.create_household(
        conn,
        family_bot,
        name="Test House P2",
        address={"street": "Testweg 11", "city": "Teststad", "country": "Netherlands"},
    )["place"]["id"]
    person = service.create_person(conn, family_bot, name="Tess T6")["person"]["id"]
    service.add_relation(conn, family_bot, person, "lives_at", place)
    # An old number, as a version of the store before the normal form wrote it.
    raw = "06 5555 6666"
    conn.execute(
        "INSERT INTO channels (entity_id, kind, value, preferred) VALUES (%s, 'phone', %s, false)",
        (person, raw),
    )
    # A number the store cannot complete, because the person has no household.
    other = service.create_person(conn, family_bot, name="Tess T7")["person"]["id"]
    stuck = "06 7777 8888"
    conn.execute(
        "INSERT INTO channels (entity_id, kind, value, preferred) VALUES (%s, 'phone', %s, false)",
        (other, stuck),
    )

    _dispatch_channels(conn, ["channels", "check"])
    out = capsys.readouterr().out
    assert raw in out and stuck in out
    assert "cannot change" in out
    # check changes nothing.
    assert (
        conn.execute("SELECT value FROM channels WHERE entity_id = %s", (person,)).fetchone()[
            "value"
        ]
        == raw
    )

    _dispatch_channels(conn, ["channels", "fix"])
    out = capsys.readouterr().out
    assert "->" in out and normal(raw, "31") in out
    assert (
        conn.execute("SELECT value FROM channels WHERE entity_id = %s", (person,)).fetchone()[
            "value"
        ]
        == raw
    )

    _dispatch_channels(conn, ["channels", "fix", "--apply"])
    capsys.readouterr()
    assert conn.execute("SELECT value FROM channels WHERE entity_id = %s", (person,)).fetchone()[
        "value"
    ] == normal(raw, "31")
    # The operator writes an audit row per person, with no key.
    row = conn.execute(
        "SELECT key_id, tool, target_id, old_values, new_values FROM audit_log"
        " WHERE tool = 'channels_fix'"
    ).fetchone()
    assert row["key_id"] is None and str(person) == str(row["target_id"])
    assert row["old_values"]["channels"] == [{"kind": "phone", "value": raw}]
    assert row["new_values"]["channels"] == [{"kind": "phone", "value": normal(raw, "31")}]
    # The stuck number stays, and it has no audit row.
    assert (
        conn.execute("SELECT value FROM channels WHERE entity_id = %s", (other,)).fetchone()[
            "value"
        ]
        == stuck
    )
    _dispatch_channels(conn, ["channels", "check"])
    out = capsys.readouterr().out
    assert stuck in out and normal(raw, "31") not in out


def test_the_import_keeps_a_number_it_cannot_complete_and_fix_repairs_it(conn, scope_of):
    family_bot = scope_of("family-bot")
    raw = "030 111 2222"
    card = vcard.parse(
        "BEGIN:VCARD\nVERSION:3.0\n"
        "FN:Tess T8\nTEL;TYPE=pref:" + raw + "\nADR:;;Testweg 12;Gent;;9000;België\n"
        "END:VCARD"
    )[0]
    report = importer.apply(conn, family_bot, [card], {0: Decision(CREATE, use_address=True)})
    person = report[0]["person_id"]
    # The person had no household when the channels were merged, so the number stays as it is.
    value = conn.execute("SELECT value FROM channels WHERE entity_id = %s", (person,)).fetchone()[
        "value"
    ]
    assert value == raw
    # The household is linked now, so the fix can complete the number.
    _dispatch_channels(conn, ["channels", "fix", "--apply"])
    fixed = conn.execute("SELECT value FROM channels WHERE entity_id = %s", (person,)).fetchone()[
        "value"
    ]
    assert fixed == normal(raw, "32")


def test_a_local_card_number_matches_the_normal_form_of_the_household_country(conn, scope_of):
    family_bot = scope_of("family-bot")
    raw = "06 9999 9999"

    def card(name: str) -> vcard.Card:
        return vcard.parse(
            "BEGIN:VCARD\nVERSION:3.0\nFN:" + name + "\nTEL;TYPE=pref:" + raw + "\nEND:VCARD"
        )[0]

    def phone_matches(matches: list[dict], person_id: str) -> bool:
        return any(
            m["person"]["id"] == str(person_id) and any("same phone" in r for r in m["reasons"])
            for m in matches
        )

    # A person whose household country completes the number, with the normal form stored.
    place_nl = service.create_household(
        conn,
        family_bot,
        name="Test House P5",
        address={"street": "Testweg 15", "city": "Teststad", "country": "Netherlands"},
    )["place"]["id"]
    person_nl = service.create_person(conn, family_bot, name="Tess T10")["person"]["id"]
    service.add_relation(conn, family_bot, person_nl, "lives_at", place_nl)
    conn.execute(
        "INSERT INTO channels (entity_id, kind, value, preferred) VALUES (%s, 'phone', %s, false)",
        (person_nl, normal(raw, "31")),
    )
    # A person in Belgium with the same Dutch number. The local card number completes with
    # the Belgian code, so the Dutch number does not match.
    place_be = service.create_household(
        conn,
        family_bot,
        name="Test House P6",
        address={"street": "Testweg 16", "city": "Teststad", "country": "Belgium"},
    )["place"]["id"]
    person_be = service.create_person(conn, family_bot, name="Tess T11")["person"]["id"]
    service.add_relation(conn, family_bot, person_be, "lives_at", place_be)
    conn.execute(
        "INSERT INTO channels (entity_id, kind, value, preferred) VALUES (%s, 'phone', %s, false)",
        (person_be, normal(raw, "31")),
    )

    matches = importer.find_matches(conn, family_bot, card("Tess T9"))
    assert phone_matches(matches, person_nl)
    assert not phone_matches(matches, person_be)
