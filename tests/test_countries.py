"""The country list: the lookup and the codes on each address write."""

import subprocess
import sys
from pathlib import Path

import pytest
from psycopg.types.json import Jsonb

from kenweave import admin_cli, importer, service, vcard
from kenweave.importer import CREATE, Decision

ROOT = Path(__file__).resolve().parents[1]


def code_of(call, *args, **kw):
    with pytest.raises(service.StoreError) as error:
        call(*args, **kw)
    return error.value.code


def card(text: str) -> vcard.Card:
    return vcard.parse("BEGIN:VCARD\nVERSION:3.0\n" + text + "\nEND:VCARD")[0]


def raw_place(conn, name: str, country: str) -> str:
    """A household as an old version of the store wrote it, with any text as the country."""
    return str(
        conn.execute(
            "INSERT INTO entities (type, display_name, properties) VALUES ('place', %s, %s)"
            " RETURNING id",
            (
                name,
                Jsonb({"category": "household", "address": {"street": name, "country": country}}),
            ),
        ).fetchone()["id"]
    )


@pytest.mark.parametrize(
    ("value", "code"),
    [
        ("NL", "NL"),
        ("nl", "NL"),
        ("NLD", "NL"),
        ("Netherlands", "NL"),
        ("The Netherlands", "NL"),
        ("  nederland ", "NL"),
        ("Holland", "NL"),
        ("Israël", "IL"),
        ("ישראל", "IL"),
        ("Duitsland", "DE"),
        ("UK", "GB"),
        ("USA", "US"),
        ("Ivoorkust", "CI"),
        ("Curacao", "CW"),
        ("Tel Aviv", None),
        # A name that the list gives to two countries is no match.
        ("密克罗尼西亚", None),
    ],
)
def test_country_code(conn, value, code):
    assert service.country_code(conn, value) == code


def test_the_list_has_250_countries_with_unique_names(conn):
    countries = service.list_countries(conn)
    assert len(countries) == 250
    assert {"code": "NL", "name": "Netherlands"} in countries
    assert len({c["name"] for c in countries}) == 250


def test_a_household_stores_the_code_and_shows_the_name(conn, scope_of):
    family_bot = scope_of("family-bot")
    place = service.create_household(
        conn,
        family_bot,
        address={"street": "Olive St. 12", "city": "Tel Aviv", "country": "Israel"},
    )["place"]
    assert place["address"]["country"] == "IL"
    assert place["address"]["country_name"] == "Israel"
    stored = conn.execute(
        "SELECT properties FROM entities WHERE id = %s", (place["id"],)
    ).fetchone()
    # The name is only in the answer. The store keeps the code.
    assert stored["properties"]["address"] == {
        "street": "Olive St. 12", "city": "Tel Aviv", "country": "IL"
    }  # fmt: skip


def test_an_unknown_country_is_refused(conn, scope_of):
    family_bot = scope_of("family-bot")
    bad = {"street": "Nowhere 1", "country": "Atlantis"}
    assert code_of(service.create_household, conn, family_bot, address=bad) == "invalid_input"
    assert (
        code_of(service.set_place, conn, family_bot, category="household", address=bad)
        == "invalid_input"
    )


def test_an_old_unknown_value_stays_but_a_new_one_is_refused(conn, scope_of):
    family_bot = scope_of("family-bot")
    pid = raw_place(conn, "Old Road 1", "Atlantis")
    conn.execute(
        "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
        (pid, family_bot.default_label_id),
    )
    # A change of the name sends the old address back. The old country does not stop it.
    out = service.set_place(conn, family_bot, place_id=pid, name="New Name")
    assert out["place"]["address"]["country"] == "Atlantis"
    assert out["place"]["address"]["country_name"] is None
    new = {"street": "Old Road 1", "country": "Lemuria"}
    assert code_of(service.update_household, conn, family_bot, pid, address=new) == "invalid_input"
    fixed = service.update_household(conn, family_bot, pid, address={**new, "country": "Belgium"})
    assert fixed["place"]["address"]["country"] == "BE"


def test_the_import_stores_the_code_and_leaves_out_an_unknown_country(conn, scope_of):
    family_bot = scope_of("family-bot")
    good = card("FN:Ada Land\nADR:;;Landweg 1;Gent;;9000;België")
    bad = card("FN:Bo Zee\nADR:;;Zeeweg 2;Poseidonia;;;Atlantis")
    preview = importer.preview(conn, family_bot, [good, bad])
    assert preview[0]["country"] == {"value": "België", "code": "BE"}
    assert preview[1]["country"] == {"value": "Atlantis", "code": None}
    report = importer.apply(
        conn, family_bot, [good, bad], {0: Decision(CREATE), 1: Decision(CREATE)}
    )
    first = service.get_place(conn, family_bot, report[0]["household"]["id"])["place"]["address"]
    second = service.get_place(conn, family_bot, report[1]["household"]["id"])["place"]["address"]
    assert first["country"] == "BE"
    assert "country" not in second and second["city"] == "Poseidonia"


def test_the_data_migration_matches_the_data_files(tmp_path):
    # A hand edit of 0004, or a change of data/ without a new migration, fails here.
    if not (ROOT / "scripts" / "build_country_rows.py").exists():
        pytest.skip(
            "the build script is in the private scripts/ folder, which this build does not hold"
        )
    out = tmp_path / "rows.sql"
    script = ROOT / "scripts" / "build_country_rows.py"
    # Our own script with fixed arguments.
    subprocess.run([sys.executable, "-I", str(script), str(out)], check=True)  # noqa: S603
    assert out.read_text() == (ROOT / "migrations" / "0004_country_rows.sql").read_text()


def test_each_admin_group_reaches_the_admin_command(monkeypatch, capsys):
    # v0.3.0 had "countries" in the parser but not in ADMIN_COMMANDS, so the server refused it.
    groups = admin_cli.build_parser()._subparsers._group_actions[0].choices
    assert set(groups) == set(admin_cli.ADMIN_COMMANDS)
    from kenweave import __main__ as entry

    calls = []
    monkeypatch.setattr(entry.admin_cli, "run", lambda argv: calls.append(argv) or 0)
    monkeypatch.setattr(sys, "argv", ["kenweave", "countries", "check"])
    with pytest.raises(SystemExit) as done:
        entry.main()
    assert done.value.code == 0 and calls == [["countries", "check"]]


def test_the_audit_group_is_registered_only_with_the_paid_setting(monkeypatch):
    # The paid split: without the setting the parser registers no `audit` group,
    # and the entry of the CLI does not send the word to the admin commands.
    if not (ROOT / "ee").is_dir():
        pytest.skip("the audit group is in the paid ee/ folder, which this build does not hold")
    monkeypatch.delenv("KENWEAVE_PAID", raising=False)
    groups = admin_cli.build_parser()._subparsers._group_actions[0].choices
    assert "audit" not in groups
    assert not admin_cli.is_admin_command("audit")
    # With the setting the group exists, and the entry sends it to the admin commands.
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    groups = admin_cli.build_parser()._subparsers._group_actions[0].choices
    assert "audit" in groups
    assert admin_cli.is_admin_command("audit")
    # The groups of the free core are reached in both states.
    assert admin_cli.is_admin_command("countries")
