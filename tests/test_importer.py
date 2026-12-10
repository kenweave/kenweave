"""vCard import: preview matches, confirm, and the rules that protect the data."""

import datetime as dt
from pathlib import Path

import pytest

from kenweave import importer, service, vcard
from kenweave.errors import StoreError
from kenweave.importer import ADD, CREATE, SKIP, Decision

SAMPLES = Path(__file__).parent / "samples"


def cards(name: str) -> list[vcard.Card]:
    return vcard.parse_bytes((SAMPLES / name).read_bytes())


def card(text: str) -> vcard.Card:
    return vcard.parse("BEGIN:VCARD\nVERSION:3.0\n" + text + "\nEND:VCARD")[0]


def test_preview_writes_nothing(conn, scope_of):
    family_bot = scope_of("family-bot")
    before = conn.execute("SELECT count(*) AS n FROM entities").fetchone()["n"]
    audit = conn.execute("SELECT count(*) AS n FROM audit_log").fetchone()["n"]
    out = importer.preview(conn, family_bot, cards("google.vcf") + cards("iphone.vcf"))
    assert len(out) == 4
    assert conn.execute("SELECT count(*) AS n FROM entities").fetchone()["n"] == before
    assert conn.execute("SELECT count(*) AS n FROM audit_log").fetchone()["n"] == audit


def test_preview_matches_by_name_channel_and_uid(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    by_name = importer.find_matches(conn, family_bot, card("FN:Jan Vos"))
    assert by_name[0]["person"]["id"] == ids["jan"]
    assert "similar name" in by_name[0]["reasons"][0]
    # The phone number of Jan in the seed has other spaces.
    by_phone = importer.find_matches(conn, family_bot, card("FN:Iemand Anders\nTEL:+31600000001"))
    assert [m["person"]["id"] for m in by_phone] == [ids["jan"]]
    assert by_phone[0]["strength"] == 2
    by_mail = importer.find_matches(conn, family_bot, card("FN:Z\nEMAIL:JAN@example.invalid"))
    assert [m["person"]["id"] for m in by_mail] == [ids["jan"]]
    by_alias = importer.find_matches(conn, family_bot, card("FN:Janneman"))
    assert by_alias[0]["person"]["id"] == ids["jan"]
    assert importer.find_matches(conn, family_bot, card("FN:Zzyzx Qwerty")) == []


def test_preview_does_not_match_a_person_outside_the_scope(conn, scope_of, ids):
    cos_bot = scope_of("cos-bot")
    assert importer.find_matches(conn, cos_bot, card("FN:Dana Haddad")) == []
    # the cos bot has no channel field, so a phone number tells nothing.
    assert importer.find_matches(conn, cos_bot, card("FN:Z\nTEL:+31 6 0000 0001")) == []


def test_create_add_and_skip(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    parsed = cards("google.vcf")
    report = importer.apply(conn, family_bot, parsed, {0: Decision(CREATE), 1: Decision(SKIP)})
    assert [r["action"] for r in report] == [CREATE]
    pid = report[0]["person_id"]
    data = service.get_person(conn, family_bot, pid, ["channels", "household"])
    assert data["person"]["name"] == "Pieter van Dijk"
    assert data["person"]["birthday"] == "1979-03-21"
    assert {a["name"] for a in data["person"]["aliases"]} == {"Piet", "Pietje"}
    assert len(data["channels"]) == 4
    assert data["households"][0]["address"]["street"] == "Voorbeeldstraat 12"
    assert data["person"]["properties"].get("vcard_uid") is None
    # Fatima was skipped.
    assert importer.find_matches(conn, family_bot, parsed[1]) == []


def test_add_to_a_match_only_fills_empty_fields(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    c = card(
        "FN:Jan Vos\nBDAY:1999-09-09\nNICKNAME:Janneman,Jantje\nUID:abc-1\n"
        "TEL;TYPE=pref:+31 6 9999 9999\nEMAIL:jan@example.invalid\nEMAIL:jan2@example.invalid"
    )
    before = service.get_person(conn, family_bot, ids["jan"], ["channels"])
    importer.apply(conn, family_bot, [c], {0: Decision(ADD, ids["jan"], use_address=False)})
    after = service.get_person(conn, family_bot, ids["jan"], ["channels"])
    # The birthday stays. The old alias stays. Only Jantje is new.
    assert after["person"]["birthday"] == before["person"]["birthday"] == "1980-05-14"
    assert {a["name"] for a in after["person"]["aliases"]} == {"Janneman", "Jantje"}

    # The existing preferred channel stays preferred. The new phone is not preferred.
    # The store keeps both numbers in the normal form: a '+', then the digits only.
    def normal(raw: str) -> str:
        return "+" + "".join(ch for ch in raw[1:] if ch not in " -().")

    kinds = {(ch["value"], ch["preferred"]) for ch in after["channels"]}
    assert (normal("+31 6 0000 0001"), True) in kinds
    assert (normal("+31 6 9999 9999"), False) in kinds
    assert ("jan2@example.invalid", False) in kinds
    assert len(after["channels"]) == len(before["channels"]) + 2
    assert after["person"]["properties"]["vcard_uid"] == "abc-1"
    last = conn.execute(
        "SELECT tool FROM audit_log WHERE target_id = %s ORDER BY id DESC LIMIT 1", (ids["jan"],)
    ).fetchone()
    assert last["tool"] in ("set_channels", "set_aliases", "update_person")


def test_add_fills_an_empty_birthday(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    c = card("FN:Yara Haddad\nBDAY:--03-04")
    importer.apply(conn, family_bot, [c], {0: Decision(ADD, ids["unnamed"], use_address=False)})
    props = service.get_person(conn, family_bot, ids["unnamed"])["person"]["properties"]
    assert props["birthday_no_year"] == "--03-04"


def test_the_import_fills_the_parts_from_the_n_line(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    # The name stays from FN, and the parts come from the N line.
    c = card("FN:Jan Vos\nN:Vos;Jan;Fokke;;\n")
    report = importer.apply(conn, family_bot, [c], {0: Decision(CREATE, use_address=False)})
    pid = report[0]["person_id"]
    p = service.get_person(conn, family_bot, pid)["person"]
    assert p["name"] == "Jan Vos"
    assert (p["given_name"], p["middle_name"], p["family_name"]) == ("Jan", "Fokke", "Vos")
    # Add to keeps the stored parts. It fills the empty ones only.
    other = card("FN:Jan Vos\nN:Vos;Jan;Alone;;\n")
    importer.apply(conn, family_bot, [other], {0: Decision(ADD, pid, use_address=False)})
    p = service.get_person(conn, family_bot, pid)["person"]
    assert (p["given_name"], p["middle_name"], p["family_name"]) == ("Jan", "Fokke", "Vos")
    # A stored person without parts gets them from the N, as add to fills the empty fields.
    add_jan = card("FN:Jan Vos\nN:Vos;Jan;Fokke;;\n")
    importer.apply(conn, family_bot, [add_jan], {0: Decision(ADD, ids["jan"], use_address=False)})
    p = service.get_person(conn, family_bot, ids["jan"])["person"]
    assert (p["given_name"], p["middle_name"], p["family_name"]) == ("Jan", "Fokke", "Vos")


def test_second_import_finds_the_same_uid(conn, scope_of):
    family_bot = scope_of("family-bot")
    parsed = cards("android.vcf")
    first = importer.apply(conn, family_bot, parsed[:1], {0: Decision(CREATE)})
    pid = first[0]["person_id"]
    assert service.get_person(conn, family_bot, pid)["person"]["properties"] == {
        "birthday_no_year": "--09-02",
        "vcard_uid": "7e1f3d52-0000-4000-8000-000000000301",
    }
    matches = importer.find_matches(conn, family_bot, parsed[0])
    assert matches[0]["person"]["id"] == pid and matches[0]["strength"] == 3
    assert "same vCard UID" in matches[0]["reasons"]


def test_two_cards_with_one_address_share_a_household(conn, scope_of):
    family_bot = scope_of("family-bot")
    a = card("FN:Eerste Bewoner\nADR:;;Gedeelde Laan 7;Delft;;2600 AA;NL")
    b = card("FN:Tweede Bewoner\nADR:;;gedeelde laan 7;DELFT;;2600 AA;NL")
    report = importer.apply(conn, family_bot, [a, b], {0: Decision(CREATE), 1: Decision(CREATE)})
    assert report[0]["household"]["created"] is True
    assert report[1]["household"] == {"id": report[0]["household"]["id"], "created": False}
    members = service.get_place(conn, family_bot, report[0]["household"]["id"])["members"]
    assert len(members) == 2


def test_existing_household_is_found_in_the_preview(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    c = card("FN:Nieuw Bij Linden\nADR:;;Linden Street 4;Utrecht;;;")
    entry = importer.preview(conn, family_bot, [c])[0]
    assert entry["household"]["id"] == ids["h_linden"]


def test_chosen_labels_for_new_people_and_households(conn, scope_of):
    family_bot = scope_of("family-bot")
    daycare = next(x["id"] for x in service.list_labels(conn, family_bot) if x["name"] == "daycare")
    c = card("FN:Met Label\nADR:;;Labelstraat 1;Zeist;;;")
    report = importer.apply(conn, family_bot, [c], {0: Decision(CREATE)}, labels=[daycare])
    names = {x["name"] for x in service.entity_labels(conn, family_bot, report[0]["person_id"])}
    # The chosen label replaces the default label "family".
    assert names == {"daycare"}
    place = service.entity_labels(conn, family_bot, report[0]["household"]["id"])
    assert {x["name"] for x in place} == {"daycare"}


def test_an_error_rolls_back_every_card(conn, scope_of):
    family_bot = scope_of("family-bot")
    good = card("FN:Komt Er Niet")
    bad = vcard.parse("BEGIN:VCARD\nVERSION:2.1\nFN:Slecht\nEND:VCARD")[0]
    before = conn.execute("SELECT count(*) AS n FROM entities").fetchone()["n"]
    with pytest.raises(StoreError):
        importer.apply(conn, family_bot, [good, bad], {0: Decision(CREATE), 1: Decision(CREATE)})
    assert conn.execute("SELECT count(*) AS n FROM entities").fetchone()["n"] == before


def test_apply_needs_write_and_a_valid_action(conn, scope_of, ids):
    with pytest.raises(StoreError) as err:
        importer.apply(conn, scope_of("cos-bot"), [card("FN:X")], {0: Decision(CREATE)})
    assert err.value.code == "read_only"
    with pytest.raises(StoreError):
        importer.apply(conn, scope_of("family-bot"), [card("FN:X")], {0: Decision(ADD)})
    # A person outside the scope cannot be the target of "add".
    with pytest.raises(StoreError) as err:
        importer.apply(conn, scope_of("leak"), [card("FN:X")], {0: Decision(ADD, ids["jan"])})
    assert err.value.code == "not_found"


def test_a_key_without_field_groups_drops_what_it_cannot_write(conn, custom_scope, ids):
    scope = custom_scope(ids, ["jan"], fields=("relations",), write=True)
    c = card("FN:Weinig Rechten\nBDAY:1990-01-01\nTEL:+31 6 1\nADR:;;Straat 1;Stad;;;")
    report = importer.apply(conn, scope, [c], {0: Decision(CREATE)})
    pid = report[0]["person_id"]
    row = conn.execute("SELECT birthday FROM entities WHERE id = %s", (pid,)).fetchone()
    assert row["birthday"] is None
    assert (
        conn.execute("SELECT count(*) AS n FROM channels WHERE entity_id = %s", (pid,)).fetchone()[
            "n"
        ]
        == 0
    )
    assert report[0]["household"] is None


def test_birthday_is_kept(conn, scope_of):
    family_bot = scope_of("family-bot")
    pid = importer.apply(conn, family_bot, cards("google.vcf")[:1], {0: Decision(CREATE)})[0][
        "person_id"
    ]
    row = conn.execute("SELECT birthday FROM entities WHERE id = %s", (pid,)).fetchone()
    assert row["birthday"] == dt.date(1979, 3, 21)


def company_count(conn) -> int:
    return conn.execute(
        "SELECT count(*) AS n FROM entities WHERE type = 'place' AND display_name = %s",
        ("Nordwind Turbines",),
    ).fetchone()["n"]


def test_org_with_units_makes_the_company_from_the_name_only(conn, scope_of):
    family_bot = scope_of("family-bot")
    c = card("FN:Maren Visser\nORG:Nordwind Turbines;Sales;Team 2")
    entry = importer.preview(conn, family_bot, [c])[0]
    assert entry["company"]["name"] == "Nordwind Turbines"
    assert c.ignored == ["ORG: Sales", "ORG: Team 2"]
    c = card("FN:Koen Visser\nORG:Example, Inc.")
    assert importer.preview(conn, family_bot, [c])[0]["company"]["name"] == "Example, Inc."


def test_org_and_title_make_a_new_company_with_the_role(conn, scope_of):
    family_bot = scope_of("family-bot")
    c = card("FN:Maren Visser\nORG:Nordwind Turbines\nTITLE:Adviseur")
    entry = importer.preview(conn, family_bot, [c])[0]
    assert entry["company"] == {"name": "Nordwind Turbines", "role": "Adviseur", "status": "new"}
    report = importer.apply(conn, family_bot, [c], {0: Decision(CREATE)})
    assert report[0]["company"]["created"] is True
    place = service.get_place(conn, family_bot, report[0]["company"]["id"])["place"]
    assert place["name"] == "Nordwind Turbines"
    assert place["category"] == "company"
    # The role is free text: the store keeps it lower case, one word as written.
    row = conn.execute(
        "SELECT role FROM relations WHERE subject_id = %s AND predicate = 'member_of'",
        (report[0]["person_id"],),
    ).fetchone()
    assert row["role"] == "adviseur"
    # A title that matches a word of the role scheme becomes its code.
    report = importer.apply(
        conn,
        family_bot,
        [card("FN:Wil Visser\nORG:Nordwind Turbines\nTITLE:Employee")],
        {0: Decision(CREATE)},
    )
    assert report[0]["company"]["created"] is False
    row = conn.execute(
        "SELECT role FROM relations WHERE subject_id = %s AND predicate = 'member_of'",
        (report[0]["person_id"],),
    ).fetchone()
    assert row["role"] == "employee"


def test_a_new_company_gets_the_chosen_label(conn, scope_of):
    family_bot = scope_of("family-bot")
    daycare = next(x["id"] for x in service.list_labels(conn, family_bot) if x["name"] == "daycare")
    c = card("FN:Maren Visser\nORG:Nordwind Turbines\nTITLE:Adviseur")
    report = importer.apply(conn, family_bot, [c], {0: Decision(CREATE)}, labels=[daycare])
    assert report[0]["company"]["created"] is True
    place = service.entity_labels(conn, family_bot, report[0]["company"]["id"])
    # The chosen label replaces the default label "family", as for the new person.
    assert {x["name"] for x in place} == {"daycare"}


def test_add_to_with_org_and_chosen_label_makes_the_company_and_the_link(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    daycare = next(x["id"] for x in service.list_labels(conn, family_bot) if x["name"] == "daycare")
    c = card("FN:Jan Vos\nORG:Vos Energie")
    report = importer.apply(conn, family_bot, [c], {0: Decision(ADD, ids["jan"])}, labels=[daycare])
    assert report[0]["company"]["created"] is True
    place = service.entity_labels(conn, family_bot, report[0]["company"]["id"])
    assert {x["name"] for x in place} == {"daycare"}
    row = conn.execute(
        "SELECT 1 FROM relations WHERE subject_id = %s AND predicate = 'member_of'"
        " AND object_id = %s AND end_date IS NULL",
        (ids["jan"], report[0]["company"]["id"]),
    ).fetchone()
    assert row is not None


def test_a_new_company_gets_the_two_chosen_labels(conn, scope_of):
    family_bot = scope_of("family-bot")
    held = {x["name"]: x["id"] for x in service.list_labels(conn, family_bot)}
    c = card("FN:Maren Visser\nORG:Nordwind Turbines")
    report = importer.apply(
        conn, family_bot, [c], {0: Decision(CREATE)}, labels=[held["family"], held["daycare"]]
    )
    place = service.entity_labels(conn, family_bot, report[0]["company"]["id"])
    assert {x["name"] for x in place} == {"family", "daycare"}


def test_a_label_the_key_does_not_hold_gives_an_error_and_writes_nothing(conn, scope_of):
    family_bot = scope_of("family-bot")
    # The key family_bot holds family and daycare, not the label "work".
    row = conn.execute(
        "SELECT id FROM entities WHERE type = 'label' AND display_name = 'work'"
    ).fetchone()
    c = card("FN:Maren Visser\nORG:Nordwind Turbines")
    before = conn.execute("SELECT count(*) AS n FROM entities").fetchone()["n"]
    with pytest.raises(StoreError) as err:
        importer.apply(conn, family_bot, [c], {0: Decision(CREATE)}, labels=[row["id"]])
    assert err.value.code == "not_found"
    # The person of the card is not written either.
    assert conn.execute("SELECT count(*) AS n FROM entities").fetchone()["n"] == before


def test_second_card_joins_the_same_company_across_case(conn, scope_of):
    family_bot = scope_of("family-bot")
    a = card("FN:Maren Visser\nORG:Nordwind Turbines\nTITLE:Adviseur")
    b = card("FN:Koen Visser\nORG:nordwind turbines")
    report = importer.apply(conn, family_bot, [a, b], {0: Decision(CREATE), 1: Decision(CREATE)})
    assert report[0]["company"]["created"] is True
    assert report[1]["company"] == {"id": report[0]["company"]["id"], "created": False}
    members = service.get_place(conn, family_bot, report[0]["company"]["id"])["members"]
    assert len(members) == 2


def test_two_places_with_the_same_name_give_a_warning_and_no_link(conn, scope_of):
    family_bot = scope_of("family-bot")
    service.set_place(conn, family_bot, name="Nordwind Turbines", category="company")
    service.set_place(conn, family_bot, name="Nordwind Turbines", category="workplace")
    c = card("FN:Maren Visser\nORG:Nordwind Turbines")
    entry = importer.preview(conn, family_bot, [c])[0]
    assert entry["company"]["status"] == "ambiguous"
    assert len(entry["company"]["places"]) == 2
    report = importer.apply(conn, family_bot, [c], {0: Decision(CREATE)})
    assert report[0]["company"] is None
    assert company_count(conn) == 2


def test_work_address_fills_an_empty_company_address(conn, scope_of):
    family_bot = scope_of("family-bot")
    c = card(
        "FN:Maren Visser\nORG:Nordwind Turbines\n"
        "ADR;TYPE=WORK:;;Molenweg 3;Enschede;;7500 AB;Netherlands"
    )
    report = importer.apply(conn, family_bot, [c], {0: Decision(CREATE)})
    place = service.get_place(conn, family_bot, report[0]["company"]["id"])["place"]
    assert place["address"]["street"] == "Molenweg 3"
    assert place["address"]["country"] == "NL"
    # A card with only a work address gets no household.
    assert report[0]["household"] is None


def test_work_address_does_not_change_an_existing_company_address(conn, scope_of):
    family_bot = scope_of("family-bot")
    place = service.set_place(
        conn,
        family_bot,
        name="Nordwind Turbines",
        category="company",
        address={"street": "Oude Straat 1", "city": "Delft"},
    )["place"]
    c = card(
        "FN:Maren Visser\nORG:Nordwind Turbines\n"
        "ADR;TYPE=WORK:;;Molenweg 3;Enschede;;7500 AB;Netherlands"
    )
    report = importer.apply(conn, family_bot, [c], {0: Decision(CREATE)})
    assert report[0]["company"] == {"id": place["id"], "created": False}
    after = service.get_place(conn, family_bot, place["id"])["place"]
    assert after["address"]["street"] == "Oude Straat 1"


def test_add_to_adds_no_second_open_company_link(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    place = service.set_place(conn, family_bot, name="Nordwind Turbines", category="company")[
        "place"
    ]
    service.add_relation(conn, family_bot, ids["jan"], "member_of", place["id"], role="Adviseur")
    c = card("FN:Jan Vos\nORG:Nordwind Turbines\nTITLE:Adviseur")
    report = importer.apply(
        conn, family_bot, [c], {0: Decision(ADD, ids["jan"], use_address=False)}
    )
    assert report[0]["company"] == {"id": place["id"], "created": False}
    n = conn.execute(
        "SELECT count(*) AS n FROM relations WHERE subject_id = %s AND predicate = 'member_of'"
        " AND object_id = %s AND end_date IS NULL",
        (ids["jan"], place["id"]),
    ).fetchone()["n"]
    assert n == 1


def test_skip_the_company_link(conn, scope_of):
    family_bot = scope_of("family-bot")
    c = card("FN:Maren Visser\nORG:Nordwind Turbines")
    report = importer.apply(conn, family_bot, [c], {0: Decision(CREATE, None, use_company=False)})
    assert report[0]["company"] is None
    assert company_count(conn) == 0


def test_a_key_without_relations_makes_no_company_link(conn, custom_scope, ids):
    scope = custom_scope(ids, ["jan"], fields=("channels",), write=True)
    c = card("FN:Nieuw Werkendam\nORG:Nordwind Turbines\nTEL:+31 6 4444 5555")
    report = importer.apply(conn, scope, [c], {0: Decision(CREATE, None, use_address=False)})
    assert report[0]["company"] is None
    assert company_count(conn) == 0


def test_a_key_that_cannot_see_the_company_makes_a_new_one(conn, scope_of, custom_scope, ids):
    family_bot = scope_of("family-bot")
    service.set_place(conn, family_bot, name="Nordwind Turbines", category="company")
    # The key of the scope below does not hold the label of the company. It sees no
    # place with the name, so the preview says "new" and the import makes a new
    # company, as the name guard of the store allows. Nothing in the preview names
    # the hidden place.
    scope = custom_scope(ids, ["jan"], fields=("relations",), write=True)
    c = card("FN:Nieuw Werkendam\nORG:Nordwind Turbines")
    entry = importer.preview(conn, scope, [c])[0]
    assert entry["company"] == {"name": "Nordwind Turbines", "role": None, "status": "new"}
    report = importer.apply(conn, scope, [c], {0: Decision(CREATE, None, use_address=False)})
    assert report[0]["company"]["created"] is True
    assert company_count(conn) == 2
