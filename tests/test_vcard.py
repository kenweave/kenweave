"""The vCard reader, with invented export samples in the style of each source."""

import datetime as dt
from pathlib import Path

from kenweave import vcard

SAMPLES = Path(__file__).parent / "samples"


def load(name: str) -> list[vcard.Card]:
    return vcard.parse_bytes((SAMPLES / name).read_bytes())


def test_google_export():
    pieter, fatima = load("google.vcf")
    assert pieter.name == "Pieter van Dijk"
    assert pieter.nicknames == ["Piet", "Pietje"]
    assert pieter.birthday == dt.date(1979, 3, 21)
    assert pieter.channels == [
        {"kind": "mail", "value": "pieter@example.invalid", "preferred": False},
        {"kind": "mail", "value": "p.vandijk@work.example.invalid", "preferred": False},
        {"kind": "phone", "value": "+31 6 0000 0101", "preferred": False},
        {"kind": "phone", "value": "030 000 0102", "preferred": False},
    ]
    # The home address wins over the work address.
    assert pieter.address == {
        "street": "Voorbeeldstraat 12",
        "postal_code": "3511 AB",
        "city": "Utrecht",
        "country": "Netherlands",
    }
    # One home and one work address are both read, so there is no warning.
    assert pieter.work_address == {
        "street": "Werkplein 1",
        "postal_code": "1011 AA",
        "city": "Amsterdam",
        "country": "Netherlands",
    }
    # ORG gives the company and TITLE the role of the link.
    assert pieter.company == "Voorbeeld BV"
    assert pieter.title == "Adviseur"
    assert pieter.ignored == ["CATEGORIES", "NOTE"]
    assert fatima.name == "Fatima El Amrani" and fatima.address is None and not fatima.error


def test_org_parts_beyond_the_name_go_to_not_imported():
    card = vcard.parse(
        "BEGIN:VCARD\nVERSION:3.0\nFN:Anna\nORG:Nordwind Turbines;Sales;Team 2\nEND:VCARD"
    )[0]
    # The first part of ORG is the name of the organization. The other parts, for
    # example the department, are not imported.
    assert card.company == "Nordwind Turbines"
    assert card.ignored == ["ORG: Sales", "ORG: Team 2"]


def test_org_comma_stays_in_the_name():
    # The separator of ORG is the semicolon, so a comma, escaped or not, is part of the name.
    for org in ("Example\\, Inc.", "Example, Inc."):
        card = vcard.parse(f"BEGIN:VCARD\nVERSION:3.0\nFN:B\nORG:{org}\nEND:VCARD")[0]
        assert card.company == "Example, Inc." and card.ignored == []


def test_org_with_only_a_unit_has_no_company():
    card = vcard.parse("BEGIN:VCARD\nVERSION:3.0\nFN:B\nORG:;Sales\nEND:VCARD")[0]
    assert card.company is None and card.ignored == ["ORG: Sales"]


def test_three_addresses_still_warn():
    card = vcard.parse(
        "BEGIN:VCARD\nVERSION:3.0\nFN:Anna\n"
        "ADR;TYPE=HOME:;;A 1;Gouda;;2800 AB;NL\n"
        "ADR;TYPE=HOME:;;A 2;Gouda;;2800 AB;NL\n"
        "ADR;TYPE=WORK:;;B 1;Rotterdam;;3011 CD;NL\nEND:VCARD"
    )[0]
    assert card.address is not None and card.work_address is not None
    assert "ADR (more than one)" in card.ignored


def test_iphone_export_groups_folding_and_no_year():
    marieke, company = load("iphone.vcf")[:2]
    assert marieke.name == "Marieke Anna Jansen"
    assert marieke.uid == "4B1A6C2E-0000-4000-8000-000000000201"
    assert marieke.birthday is None and marieke.birthday_no_year == "--05-14"
    # The grouped EMAIL is read. The preferred channel is the first one that says so.
    assert marieke.channels[0] == {
        "kind": "mail", "value": "marieke@example.invalid", "preferred": True
    }  # fmt: skip
    assert {"kind": "phone", "value": "+31 6 0000 0201", "preferred": False} in marieke.channels
    assert {"kind": "telegram", "value": "marieke_j", "preferred": False} in marieke.channels
    # A comma in an address is escaped in the file. The reader unescapes it.
    assert marieke.address is not None and marieke.address["street"] == "Kanaalweg 5, hoek 2"
    # The photo is folded over three lines and is ignored. The Twitter line is a profile.
    assert "PHOTO" in marieke.ignored and "X-SOCIALPROFILE" not in marieke.ignored
    assert marieke.profiles == [{"site": "twitter", "url": "https://twitter.com/mj"}]
    assert "X-ABLABEL" in marieke.ignored
    assert company.error == "The card is not for a person (company)."


def test_android_export_version_4():
    sofie, club, old = load("android.vcf")
    assert sofie.version == "4.0"
    assert sofie.birthday_no_year == "--09-02"
    assert sofie.channels[0] == {"kind": "phone", "value": "+31-6-0000-0301", "preferred": True}
    assert sofie.uid == "7e1f3d52-0000-4000-8000-000000000301"
    assert sofie.address is not None and sofie.address["city"] == "Zwolle"
    assert club.error == "The card is not for a person (KIND:org)."
    assert old.error == "vCard version '2.1' is not supported."


def test_line_folding_with_space_and_tab():
    cards = vcard.parse(
        "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Een Heel Lange\r\n  Naam Met Vouw\r\n"
        "NOTE:abc\r\n\tdef\r\nEND:VCARD\r\n"
    )
    assert cards[0].name == "Een Heel Lange Naam Met Vouw"


def test_escapes_in_names_and_nicknames():
    card = vcard.parse(
        "BEGIN:VCARD\nVERSION:3.0\nFN:Jan\\, de Tester\nN:de Tester;Jan\\; Piet;;;\n"
        "NICKNAME:Een\\,Twee,Drie\\\\vier\nEND:VCARD"
    )[0]
    assert card.name == "Jan, de Tester"
    assert card.nicknames == ["Een,Twee", "Drie\\vier"]


def test_the_extended_address_becomes_the_unit():
    card = vcard.parse(
        "BEGIN:VCARD\nVERSION:3.0\nFN:Flat Test\n"
        "ADR;TYPE=home:;402;Burgwal 4;Amersfoort;;6531 AB;Netherlands\nEND:VCARD"
    )[0]
    assert card.address == {
        "street": "Burgwal 4",
        "unit": "402",
        "postal_code": "6531 AB",
        "city": "Amersfoort",
        "country": "Netherlands",
    }
    # A card without an extended address has no unit.
    plain = vcard.parse(
        "BEGIN:VCARD\nVERSION:3.0\nFN:No Unit\n"
        "ADR;TYPE=home:;;Burgwal 4;Amersfoort;;6531 AB;Netherlands\nEND:VCARD"
    )[0]
    assert plain.address is not None and "unit" not in plain.address


def test_name_from_n_when_fn_is_empty():
    card = vcard.parse("BEGIN:VCARD\nVERSION:3.0\nN:Bakker;Tim;Jan;;\nEND:VCARD")[0]
    assert card.name == "Tim Jan Bakker"


def test_card_without_a_name_and_without_end():
    assert vcard.parse("BEGIN:VCARD\nVERSION:3.0\nTEL:1\nEND:VCARD")[0].error == (
        "The card has no name."
    )
    cards = vcard.parse(
        "BEGIN:VCARD\nVERSION:3.0\nFN:Een\nBEGIN:VCARD\nVERSION:3.0\nFN:Twee\nEND:VCARD"
    )
    assert cards[0].error == "The card has no END:VCARD line."
    assert cards[1].name == "Twee"


def test_birthday_formats():
    def bday(value: str) -> vcard.Card:
        text = f"BEGIN:VCARD\nVERSION:3.0\nFN:A\nBDAY:{value}\nEND:VCARD"
        return vcard.parse(text)[0]

    assert bday("19800514").birthday == dt.date(1980, 5, 14)
    assert bday("1980-05-14T00:00:00Z").birthday == dt.date(1980, 5, 14)
    assert bday("--05-14").birthday_no_year == "--05-14"
    assert bday("--0514").birthday_no_year == "--05-14"
    assert bday("1604-05-14").birthday_no_year == "--05-14"
    bad = bday("1980-13-45")
    assert bad.birthday is None and bad.birthday_no_year is None
    assert bday("nonsense").birthday is None


def test_duplicate_channels_are_merged():
    card = vcard.parse(
        "BEGIN:VCARD\nVERSION:3.0\nFN:A\nEMAIL:a@example.invalid\n"
        "EMAIL;TYPE=pref:A@example.invalid\nEND:VCARD"
    )[0]
    assert card.channels == [{"kind": "mail", "value": "a@example.invalid", "preferred": True}]


def test_latin1_style_file_falls_back_to_cp1252():
    data = "BEGIN:VCARD\nVERSION:3.0\nFN:Zoë Müller\nEND:VCARD".encode("cp1252")
    assert vcard.parse_bytes(data)[0].name == "Zoë Müller"


def test_a_byte_order_mark_and_empty_input():
    data = b"\xef\xbb\xbfBEGIN:VCARD\nVERSION:3.0\nFN:Met BOM\nEND:VCARD"
    assert vcard.parse_bytes(data)[0].name == "Met BOM"
    assert vcard.parse("") == []
    assert vcard.parse("just some text") == []
