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


def test_the_reader_keeps_the_parts_of_the_n_line():
    card = vcard.parse("BEGIN:VCARD\nVERSION:3.0\nN:Bakker;Tim;Jan;;\nFN:Tim Bakker\nEND:VCARD")[0]
    # The name stays the FN. The parts come from the N, in the RFC order.
    assert card.name == "Tim Bakker"
    assert (card.given_name, card.middle_name, card.family_name) == ("Tim", "Jan", "Bakker")


def test_a_card_without_an_n_line_has_no_parts():
    card = vcard.parse("BEGIN:VCARD\nVERSION:3.0\nFN:Cher\nEND:VCARD")[0]
    assert card.name == "Cher"
    assert (card.given_name, card.middle_name, card.family_name) == (None, None, None)


def test_an_escaped_semicolon_stays_in_the_part():
    card = vcard.parse(
        "BEGIN:VCARD\nVERSION:3.0\nN:;Jan\\; The Second;;\nFN:Jan\\; The Second\nEND:VCARD"
    )[0]
    assert card.name == "Jan; The Second" and card.given_name == "Jan; The Second"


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


# --- the writer ---------------------------------------------------------------------------


def sample_data() -> dict:
    """The answer of `service.get_person` for one person, with every field group."""
    return {
        "person": {
            "id": "11111111-1111-1111-1111-111111111111",
            "name": "Jan Vos",
            "birthday": "1980-05-14",
            "aliases": [{"name": "Janje", "kind": "nickname", "language": "nl", "used_by": []}],
            "properties": {
                "vcard_uid": "abc-123",
                "profiles": [{"site": "twitter", "url": "https://twitter.com/jan"}],
            },
        },
        "channels": [
            {"kind": "phone", "value": "+31 6 1234 5678", "preferred": True},
            {"kind": "mail", "value": "jan@example.invalid", "preferred": False},
        ],
        "households": [
            {
                "current": True,
                "place": {
                    "id": "22222222-2222-2222-2222-222222222222",
                    "type": "place",
                    "name": "Vos",
                },
                "address": {
                    "street": "Linden Street 4",
                    "unit": "12",
                    "postal_code": "3511 AB",
                    "city": "Utrecht",
                    "country": "NL",
                    "country_name": "Netherlands",
                },
            }
        ],
        "relations": [
            {
                "predicate": "member_of",
                "current": True,
                "other": {
                    "id": "33333333-3333-3333-3333-333333333333",
                    "type": "place",
                    "name": "Voorbeeld BV",
                },
                "role": "Adviseur",
                "category": "company",
            }
        ],
    }


def test_render_card_round_trip():
    card = vcard.parse(vcard.render_card(sample_data()))[0]
    assert card.name == "Jan Vos"
    assert card.uid == "abc-123"
    assert card.nicknames == ["Janje"]
    assert card.birthday == dt.date(1980, 5, 14)
    assert card.channels == [
        {"kind": "phone", "value": "+31 6 1234 5678", "preferred": True},
        {"kind": "mail", "value": "jan@example.invalid", "preferred": False},
    ]
    assert card.address == {
        "street": "Linden Street 4",
        "unit": "12",
        "postal_code": "3511 AB",
        "city": "Utrecht",
        "country": "Netherlands",
    }
    assert card.company == "Voorbeeld BV"
    assert card.title == "Adviseur"
    # The profiles come back, with the site from the X-ABLABEL of the same group.
    assert card.profiles == [{"site": "twitter", "url": "https://twitter.com/jan"}]
    assert card.ignored == []


def test_render_card_writes_the_n_line():
    # vCard 3.0 requires N, and the iPhone builds the name it shows from N. Without N,
    # it showed the nickname as the name.
    data = sample_data()
    assert "\r\nN:Vos;Jan;;;\r\n" in vcard.render_card(data)
    data["person"]["name"] = "Jan de Vries"
    assert "\r\nN:de Vries;Jan;;;\r\n" in vcard.render_card(data)
    data["person"]["name"] = "Cher"
    assert "\r\nN:;Cher;;;\r\n" in vcard.render_card(data)
    data["person"]["name"] = "Anna; van Dijk, jr"
    text = vcard.render_card(data)
    assert "\r\nN:van Dijk\\, jr;Anna\\;;;;\r\n" in text
    # The reader still takes the name from FN.
    assert vcard.parse(text)[0].name == "Anna; van Dijk, jr"


def test_render_card_writes_the_n_line_from_the_parts():
    # The person with the parts: the N is the parts, in the RFC order. The name stays from FN.
    data = sample_data()
    data["person"]["given_name"] = "Jan"
    data["person"]["middle_name"] = "Fokke"
    data["person"]["family_name"] = "Vos"
    text = vcard.render_card(data)
    assert "\r\nN:Vos;Jan;Fokke;;\r\n" in text and "\r\nFN:Jan Vos\r\n" in text
    card = vcard.parse(text)[0]
    assert (card.given_name, card.middle_name, card.family_name) == ("Jan", "Fokke", "Vos")
    # A person with the middle name only: the other parts stay empty in the N.
    data = sample_data()
    data["person"]["middle_name"] = "Fokke"
    assert "\r\nN:;;Fokke;;\r\n" in vcard.render_card(data)
    # A person without the parts keeps the split at the first space, as now.
    assert "\r\nN:Vos;Jan;;;\r\n" in vcard.render_card(sample_data())


def test_render_card_birthday_without_a_year():
    data = sample_data()
    data["person"]["birthday"] = "--05-14"
    text = vcard.render_card(data)
    # The Apple form: the plain form makes the iPhone show the year 1604.
    assert "BDAY;X-APPLE-OMIT-YEAR=1604:1604-05-14" in text
    card = vcard.parse(text)[0]
    assert card.birthday_no_year == "--05-14" and card.birthday is None


def test_render_card_death_date_and_unknown():
    data = sample_data()
    data["person"]["died"] = "1999-06-07"
    assert vcard.parse(vcard.render_card(data))[0].death_date == dt.date(1999, 6, 7)
    data["person"]["died"] = "1999"
    assert vcard.parse(vcard.render_card(data))[0].death_year == "1999"
    # The value `unknown` has no form in vCard 3.0, so it does not go out.
    data["person"]["died"] = "unknown"
    assert "DEATHDATE" not in vcard.render_card(data)


def test_render_card_escapes_special_characters():
    data = sample_data()
    data["person"]["name"] = "Jan, de Tester; Senior"
    assert vcard.parse(vcard.render_card(data))[0].name == "Jan, de Tester; Senior"


def test_render_card_fold_at_octet_boundaries():
    # A Hebrew letter is two octets, an emoji is four. The fold goes at 75 octets,
    # never inside a UTF-8 sequence.
    for name in ("אבגדהוזחטיכלמנצ פקרשת" * 8, "🙂" * 30 + " Naam"):
        data = sample_data()
        data["person"]["name"] = name
        text = vcard.render_card(data)
        for line in text.split("\r\n"):
            assert len(line.encode("utf-8")) <= 75, line
        assert vcard.parse(text)[0].name == name


def test_render_card_uid_falls_back_to_the_person_id():
    data = sample_data()
    data["person"]["properties"] = {}
    card = vcard.parse(vcard.render_card(data))[0]
    assert card.uid == data["person"]["id"]


def test_render_card_without_a_field_group():
    data = sample_data()
    del data["households"]
    del data["channels"]
    text = vcard.render_card(data)
    assert "ADR" not in text and "TEL" not in text and "EMAIL" not in text


def test_render_card_member_of_outside_a_company_does_not_go_out():
    data = sample_data()
    data["relations"][0]["category"] = "household"
    text = vcard.render_card(data)
    assert "ORG" not in text and "TITLE" not in text


def test_render_card_skips_the_old_household():
    data = sample_data()
    data["households"][0]["current"] = False
    assert "ADR" not in vcard.render_card(data)


def test_render_cards_joins_the_cards():
    text = vcard.render_cards([vcard.render_card(sample_data()), vcard.render_card(sample_data())])
    assert len(vcard.parse(text)) == 2


def test_render_card_folds_a_long_profile_url():
    # Every line of the card goes through the fold, also the profile lines.
    data = sample_data()
    url = "https://example.invalid/keuze/" + "a" * 100
    data["person"]["properties"]["profiles"] = [{"site": "website", "url": url}]
    text = vcard.render_card(data)
    for line in text.split("\r\n"):
        assert len(line.encode("utf-8")) <= 75, line
    card = vcard.parse(text)[0]
    assert card.profiles == [{"site": "website", "url": url}]


def test_render_card_whatsapp_and_telegram_round_trip():
    # The whatsapp channel goes out as a phone number the phone can call, with the flag.
    # The telegram channel keeps the form the iPhone writes, with the link as value.
    data = sample_data()
    data["channels"] = [
        {"kind": "phone", "value": "+31 6 1234 5678", "preferred": False},
        {"kind": "whatsapp", "value": "+31 6 1234 5678", "preferred": True},
        {"kind": "telegram", "value": "jvos", "preferred": False},
    ]
    card = vcard.parse(vcard.render_card(data))[0]
    assert card.channels == [
        {"kind": "phone", "value": "+31 6 1234 5678", "preferred": False},
        {"kind": "whatsapp", "value": "+31 6 1234 5678", "preferred": True},
        {"kind": "telegram", "value": "jvos", "preferred": False},
    ]


def test_render_card_skips_a_profile_without_a_url():
    data = sample_data()
    data["person"]["properties"]["profiles"] = [
        {"site": "nolink", "url": ""},
        {"site": "twitter", "url": "https://twitter.com/jan"},
    ]
    text = vcard.render_card(data)
    assert "item1.URL:https://twitter.com/jan" in text
    assert "nolink" not in text
    card = vcard.parse(text)[0]
    assert card.profiles == [{"site": "twitter", "url": "https://twitter.com/jan"}]


def test_reader_reads_the_profile_link_of_item_n():
    card = vcard.parse(
        "BEGIN:VCARD\nVERSION:3.0\nFN:Ann\n"
        "item1.X-ABLABEL:linkedin\nitem1.URL:https://linkedin.com/in/ann\n"
        "item2.URL:https://example.org\n"
        "URL:nota-link\nEND:VCARD"
    )[0]
    assert card.profiles == [
        {"site": "linkedin", "url": "https://linkedin.com/in/ann"},
        {"site": "website", "url": "https://example.org"},
    ]
    # A URL line without a link stays not read. The label of a profile link is consumed.
    assert card.ignored == ["URL"]


def test_reader_reads_the_profile_form_of_an_iphone():
    # The iPhone escapes the URL and uses the label `_$!<HomePage>!$_` for the home page.
    card = vcard.parse(
        "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ann\r\n"
        "item1.X-ABLABEL:_$!<HomePage>!$_\r\nitem1.URL;type=pref:http\\://ann.example\r\n"
        "item2.X-ABLABEL:_$!<HomePage>!$_\r\nitem2.URL;type=pref:http://ann.example\r\n"
        "END:VCARD\r\n"
    )[0]
    # The escaped URL is read, unescaped. The Apple label maps to the site `website`.
    assert card.profiles == [
        {"site": "website", "url": "http://ann.example"},
        {"site": "website", "url": "http://ann.example"},
    ]
    assert card.ignored == []
