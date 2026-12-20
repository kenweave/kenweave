"""Step 2 of the GDPR plan (docs/plans/done/gdpr-support-plan.md, part 1): the source of a
fact.

The tests run through the tool functions, as test_networking.py does, on the shared test
database of the seed. Each test runs in a transaction that rolls back. The lines of the
plan are "The source" and "The export". The leak rule has one test per line, and each
check is commented with the rule it checks.
"""

import json
import uuid
from datetime import date
from pathlib import Path

import pytest

from kenweave import periods, service
from kenweave.errors import StoreError
from kenweave.merge import merge_person
from kenweave.scope import Scope

from .conftest import make_key

# The page of the seed enrichment, and a second page for the sources of this module.
PAGE = "https://harbor-bridge.example.org"
OTHER_PAGE = "https://linden-street.example.org"
# The field groups of a key that sees everything, for the controls of the leak rule.
ALL_FIELDS = ("gender", "birthday", "channels", "address", "properties", "relations", "notes")


def code_of(func, *args, **kw):
    """The error code of a call that must fail."""
    with pytest.raises(StoreError) as error:
        func(*args, **kw)
    return error.value.code


def message_of(func, *args, **kw) -> str:
    with pytest.raises(StoreError) as error:
        func(*args, **kw)
    return error.value.message


def sources_of(conn, target_type: str, target_id: str) -> list[dict]:
    """The source rows of one target, in a stable order."""
    rows = conn.execute(
        "SELECT field, item, kind, url, purpose, obtained_on, status, created_by, notice_due,"
        " notice_given_on FROM fact_sources WHERE target_type = %s AND target_id = %s"
        " ORDER BY field, coalesce(item, '')",
        (target_type, target_id),
    ).fetchall()
    return [
        {
            "field": r["field"],
            "item": r["item"],
            "kind": r["kind"],
            "url": r["url"],
            "purpose": r["purpose"],
            "obtained_on": r["obtained_on"],
            "status": r["status"],
            "created_by": r["created_by"],
            "notice_due": r["notice_due"],
            "notice_given_on": r["notice_given_on"],
        }
        for r in rows
    ]


def person_sources(conn, scope, person_id: str) -> list[dict]:
    return service.get_person(conn, scope, person_id)["sources"]


def grant(conn, entity_ids: list[str], fields, extra_labels: list[str] | tuple = ()) -> Scope:
    """A read key of the transaction that sees exactly the entities of `entity_ids`.

    It holds one new label and the field groups of `fields`, as the keys of the leak-rule
    cases in the conftest. `extra_labels` are the labels of a note the key must hold for
    the note rule. The key rolls back with the test.
    """
    label = conn.execute(
        "INSERT INTO entities (type, display_name) VALUES ('label', %s) RETURNING id",
        (f"src-{uuid.uuid4()}",),
    ).fetchone()["id"]
    # The label needs an owner, as every label has: make_key without a user_id gives
    # the key to the one user of the database, and the key can use a private label
    # only when that user owns it (the guard on key_labels, migration 0032).
    user_id = str(conn.execute("SELECT id FROM users").fetchone()["id"])
    conn.execute(
        "INSERT INTO label_access (label_id, kind, owner_id) VALUES (%s, 'private', %s)",
        (label, user_id),
    )
    for entity_id in entity_ids:
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)", (entity_id, label)
        )
    key = make_key(
        conn,
        f"k-{uuid.uuid4()}",
        key_hash=uuid.uuid4().hex,
        fields=fields,
        labels=[str(label), *extra_labels],
    )
    return Scope(
        key_id=str(key),
        name="src",
        can_write=False,
        default_label_id=None,
        label_ids=(str(label), *extra_labels),
        fields=frozenset(fields),
    )


# --- the migration of the old data (decision 5) ---------------------------------------


def test_the_migration_gives_a_web_source_for_each_old_enrichment(conn, ids):
    # The seed has two persons with an enrichment: jan and dana. Each gets one source row
    # of the kind web, proposed, with no notice deadline (decision 5). The seed makes
    # exactly two of these rows.
    jan = sources_of(conn, "entity", ids["jan"])
    dana = sources_of(conn, "entity", ids["dana"])
    assert [(s["field"], s["kind"], s["status"]) for s in jan] == [
        ("enrichment", "web", "proposed")
    ]
    assert [(s["field"], s["kind"], s["status"]) for s in dana] == [
        ("enrichment", "web", "proposed")
    ]
    assert sources_of(conn, "entity", ids["sophie"]) == []
    rows = conn.execute("SELECT count(*) AS n FROM fact_sources WHERE field = 'enrichment'")
    assert rows.fetchone()["n"] == 2
    # The url is the first source of the enrichment, and the day is the day of the
    # search. The notice of part 3 is not in the old data: both columns are empty.
    for s in jan + dana:
        assert s["url"] == PAGE
        assert s["purpose"] is None and s["created_by"] is None
    due = conn.execute(
        "SELECT count(*) AS n FROM fact_sources WHERE notice_due IS NOT NULL"
        " OR notice_given_on IS NOT NULL"
    ).fetchone()
    assert due["n"] == 0


def test_the_backfill_of_the_migration_runs_on_old_data(conn, scope_of):
    # Decision 5, the backfill of the migration 0023, on the old data it is for. The
    # seed rows are made by the seed, not by the backfill, so this test writes an
    # old-style enrichment by hand, runs the backfill statement of the file by itself,
    # and finds the web/proposed row with no notice deadline. A second run makes no
    # second row.
    family_bot = scope_of("family-bot")
    ada = service.set_person(conn, family_bot, name="Ada de Wit", interests=["Jazz"])["person"][
        "id"
    ]
    conn.execute(
        "UPDATE entities SET properties = properties || %s::jsonb WHERE id = %s",
        (
            json.dumps(
                {
                    "enrichment": {
                        "status": "found",
                        "checked_at": "2026-05-01",
                        "sources": ["https://old-bridge.example.org"],
                    }
                }
            ),
            ada,
        ),
    )
    assert sources_of(conn, "entity", ada) == []
    # The backfill is the last statement of the file. Run it by itself, as the migration
    # runs it on a store that has the data and not yet the table rows. The two cases the
    # backfill leaves out: a search that found nothing, and a found search with an empty
    # sources list. Neither gave a value from the web, so neither gets a row.
    ben = service.set_person(conn, family_bot, name="Ben Vos")["person"]["id"]
    conn.execute(
        "UPDATE entities SET properties = properties || %s::jsonb WHERE id = %s",
        (
            json.dumps(
                {"enrichment": {"status": "not_found", "checked_at": "2026-05-01", "sources": []}}
            ),
            ben,
        ),
    )
    cyra = service.set_person(conn, family_bot, name="Cyra de Jong")["person"]["id"]
    conn.execute(
        "UPDATE entities SET properties = properties || %s::jsonb WHERE id = %s",
        (
            json.dumps(
                {"enrichment": {"status": "found", "checked_at": "2026-05-01", "sources": []}}
            ),
            cyra,
        ),
    )
    text = (
        Path(__file__).resolve().parents[1] / "migrations" / "0023_fact_sources.sql"
    ).read_text()
    start = text.index("INSERT INTO fact_sources")
    backfill = text[start : text.index(";", start) + 1]
    conn.execute(backfill)
    (s,) = sources_of(conn, "entity", ada)
    assert (s["field"], s["kind"], s["status"]) == ("enrichment", "web", "proposed")
    assert s["url"] == "https://old-bridge.example.org"
    assert s["obtained_on"] == date(2026, 5, 1)
    # The notice of part 3 is not in the old data, and no key makes the backfill.
    assert s["notice_due"] is None and s["notice_given_on"] is None
    assert s["created_by"] is None
    # The two left-out cases have no row: no value came from the web.
    assert sources_of(conn, "entity", ben) == []
    assert sources_of(conn, "entity", cyra) == []
    # A second run makes no second row: the NOT EXISTS of the backfill guards the pair.
    conn.execute(backfill)
    assert len(sources_of(conn, "entity", ada)) == 1
    assert sources_of(conn, "entity", ben) == [] and sources_of(conn, "entity", cyra) == []


# --- the source input of a call (the plan line "The source") ---------------------------


def test_a_web_source_without_a_url_fails(conn, scope_of, ids):
    # The line: a web source without url fails. The call changes nothing.
    family_bot = scope_of("family-bot")
    jan = ids["jan"]
    assert (
        code_of(
            service.set_person, conn, family_bot, jan, interests=["Sailing"], source={"kind": "web"}
        )
        == "invalid_input"
    )
    assert (
        code_of(
            service.add_relation,
            conn,
            family_bot,
            jan,
            "member_of",
            ids["gym"],
            source={"kind": "web"},
        )
        == "invalid_input"
    )
    # The call without a url changes nothing.
    props = service.get_person(conn, family_bot, jan, ["properties"])["person"]["properties"]
    assert not props.get("interests")


def test_an_unknown_kind_fails(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    text = message_of(
        service.set_person,
        conn,
        family_bot,
        ids["jan"],
        interests=["Sailing"],
        source={"kind": "the radio", "url": PAGE},
    )
    # The error names the closed list, so the bot can correct the call.
    for term in ("from_person", "web", "other_person", "import"):
        assert term in text


def test_a_call_without_source_works_as_before_and_records_nothing(conn, scope_of, ids):
    # The line: a call without source works as before. It records nothing new.
    family_bot = scope_of("family-bot")
    ada = service.set_person(conn, family_bot, name="Ada Bakker", interests=["Chess"])["person"][
        "id"
    ]
    assert sources_of(conn, "entity", ada) == []
    # The person that the migration gave a source keeps it: the call changes nothing of
    # the source.
    jan = ids["jan"]
    service.set_person(conn, family_bot, jan, interests=["Jazz"])
    assert [s["kind"] for s in sources_of(conn, "entity", jan)] == ["web"]


def test_the_store_fills_obtained_on_and_the_key(conn, scope_of):
    family_bot = scope_of("family-bot")
    ada = service.set_person(
        conn,
        family_bot,
        name="Ada de Boer",
        interests=["Jazz"],
        source={"kind": "from_person", "purpose": "She said it at the party."},
    )["person"]["id"]
    (s,) = sources_of(conn, "entity", ada)
    assert s["kind"] == "from_person" and s["status"] == "confirmed"
    assert s["obtained_on"] == periods.today()
    assert str(s["created_by"]) == str(family_bot.key_id)
    assert s["purpose"] == "She said it at the party." and s["url"] is None


def test_a_web_source_is_proposed_and_get_person_marks_it(conn, scope_of):
    family_bot = scope_of("family-bot")
    ada = service.set_person(
        conn,
        family_bot,
        name="Ada Jansen",
        interests=["Chess"],
        source={"kind": "web", "url": PAGE, "purpose": "To find a club."},
    )["person"]["id"]
    (s,) = sources_of(conn, "entity", ada)
    assert s["status"] == "proposed"
    # The line: get_person marks a proposed value. proposed is true for a web value.
    (entry,) = person_sources(conn, family_bot, ada)
    assert entry == {
        "field": "interests",
        "item": "Chess",
        "kind": "web",
        "obtained_on": periods.today().isoformat(),
        "proposed": True,
    }
    # The fields of the person keep their shape: the interest is still in properties.
    assert service.get_person(conn, family_bot, ada, ["properties"])["person"]["properties"][
        "interests"
    ] == ["Chess"]


# --- the recording per tool -------------------------------------------------------------


def test_set_person_records_the_source_of_the_values(conn, scope_of):
    family_bot = scope_of("family-bot")
    ada = service.set_person(
        conn,
        family_bot,
        name="Ada van Dijk",
        profiles=[{"site": "linkedin", "url": OTHER_PAGE}],
        interests=["Jazz"],
        skills=["Python"],
        location={"city": "Utrecht", "country": "NL"},
        add_channels=[{"kind": "mail", "value": "ada@example.invalid"}],
        source={"kind": "from_person"},
    )["person"]["id"]
    # One source row per value: the item is the url of the profile and the value of the
    # channel, and empty for the fields with one value.
    got = {(s["field"], s["item"]) for s in sources_of(conn, "entity", ada)}
    assert got == {
        ("channels", "ada@example.invalid"),
        ("interests", "Jazz"),
        ("location", None),
        ("profiles", OTHER_PAGE),
        ("skills", "Python"),
    }


def test_an_update_keeps_the_source_of_the_values_it_does_not_change(conn, scope_of):
    # The update rule of part 1, for every (field, item): a value in old and new keeps
    # its source, a value only in old loses its source, a value only in new gets the
    # source of the call. A field with one value (location) follows the same rule.
    family_bot = scope_of("family-bot")
    ada = service.set_person(
        conn,
        family_bot,
        name="Ada de Zwaan",
        interests=["Jazz", "Chess"],
        profiles=[{"site": "linkedin", "url": PAGE}],
        location={"city": "Utrecht", "country": "NL"},
        add_channels=[{"kind": "mail", "value": "adez@example.invalid"}],
        source={"kind": "web", "url": PAGE},
    )["person"]["id"]
    by_pair = {(s["field"], s["item"]): s for s in sources_of(conn, "entity", ada)}
    assert set(by_pair) == {
        ("interests", "Jazz"),
        ("interests", "Chess"),
        ("profiles", PAGE),
        ("location", None),
        ("channels", "adez@example.invalid"),
    }

    # The list: Chess is in old and new and keeps its source, Jazz is only in old and
    # loses its source, Sailing is only in new and gets the source of the call.
    service.set_person(
        conn,
        family_bot,
        ada,
        interests=["Chess", "Sailing"],
        source={"kind": "from_person", "purpose": "She said it at the party."},
    )
    by_pair = {(s["field"], s["item"]): s for s in sources_of(conn, "entity", ada)}
    assert ("interests", "Jazz") not in by_pair
    assert (by_pair[("interests", "Chess")]["kind"], by_pair[("interests", "Chess")]["url"]) == (
        "web",
        PAGE,
    )
    assert by_pair[("interests", "Sailing")]["kind"] == "from_person"
    assert by_pair[("interests", "Sailing")]["purpose"] == "She said it at the party."

    # The profile URL: the new URL gets the source of the call, the old URL keeps its
    # source, and the dropped URL loses its source.
    service.set_person(
        conn,
        family_bot,
        ada,
        profiles=[
            {"site": "linkedin", "url": PAGE},
            {"site": "github", "url": OTHER_PAGE},
        ],
        source={"kind": "from_person"},
    )
    by_pair = {(s["field"], s["item"]): s for s in sources_of(conn, "entity", ada)}
    assert by_pair[("profiles", PAGE)]["kind"] == "web"
    assert by_pair[("profiles", OTHER_PAGE)]["kind"] == "from_person"
    service.set_person(conn, family_bot, ada, profiles=[{"site": "github", "url": OTHER_PAGE}])
    by_pair = {(s["field"], s["item"]): s for s in sources_of(conn, "entity", ada)}
    assert ("profiles", PAGE) not in by_pair
    assert by_pair[("profiles", OTHER_PAGE)]["kind"] == "from_person"

    # The location, the field with one value: an unchanged value keeps its source, a
    # changed value gets the source of the call, and a change without a source leaves
    # no source.
    by_pair = {(s["field"], s["item"]): s for s in sources_of(conn, "entity", ada)}
    assert by_pair[("location", None)]["kind"] == "web"
    service.set_person(
        conn,
        family_bot,
        ada,
        location={"city": "Utrecht", "country": "NL"},
        source={"kind": "from_person"},
    )
    by_pair = {(s["field"], s["item"]): s for s in sources_of(conn, "entity", ada)}
    assert by_pair[("location", None)]["kind"] == "web"
    service.set_person(
        conn,
        family_bot,
        ada,
        location={"city": "Utrecht", "country": "BE"},
        source={"kind": "from_person", "purpose": "The move."},
    )
    by_pair = {(s["field"], s["item"]): s for s in sources_of(conn, "entity", ada)}
    assert by_pair[("location", None)]["kind"] == "from_person"
    service.set_person(conn, family_bot, ada, location={"city": "Amsterdam", "country": "NL"})
    by_pair = {(s["field"], s["item"]): s for s in sources_of(conn, "entity", ada)}
    assert ("location", None) not in by_pair

    # The channel: the new channel gets the source, the old channel keeps its source,
    # and the dropped channel loses its source.
    service.set_person(
        conn,
        family_bot,
        ada,
        add_channels=[{"kind": "mail", "value": "new@example.invalid"}],
        source={"kind": "from_person"},
    )
    by_pair = {(s["field"], s["item"]): s for s in sources_of(conn, "entity", ada)}
    assert by_pair[("channels", "adez@example.invalid")]["kind"] == "web"
    assert by_pair[("channels", "new@example.invalid")]["kind"] == "from_person"
    service.set_person(
        conn,
        family_bot,
        ada,
        remove_channels=[{"kind": "mail", "value": "adez@example.invalid"}],
    )
    by_pair = {(s["field"], s["item"]): s for s in sources_of(conn, "entity", ada)}
    assert ("channels", "adez@example.invalid") not in by_pair
    assert by_pair[("channels", "new@example.invalid")]["kind"] == "from_person"

    # An update without a source keeps the sources of the unchanged values.
    service.set_person(conn, family_bot, ada, interests=["Chess"])
    by_pair = {(s["field"], s["item"]): s for s in sources_of(conn, "entity", ada)}
    assert ("interests", "Sailing") not in by_pair
    assert by_pair[("interests", "Chess")]["kind"] == "web"


def test_set_channels_keeps_the_source_while_a_kind_keeps_the_number(conn, scope_of):
    # One number as phone and as whatsapp, one shared source. Removing the whatsapp
    # leaves the source, as the phone with the same number stays.
    family_bot = scope_of("family-bot")
    raw = "+31 6 0000 0101"
    ada = service.set_person(
        conn,
        family_bot,
        name="Two Kinds One",
        add_channels=[
            {"kind": "phone", "value": raw},
            {"kind": "whatsapp", "value": raw},
        ],
        source={"kind": "from_person"},
    )["person"]["id"]
    # Both kinds hold the same number, and there is one source row for it.
    num = conn.execute(
        "SELECT value FROM channels WHERE entity_id = %s LIMIT 1", (ada,)
    ).fetchone()["value"]
    assert [
        r["kind"]
        for r in conn.execute(
            "SELECT kind FROM channels WHERE entity_id = %s ORDER BY kind", (ada,)
        ).fetchall()
    ] == ["phone", "whatsapp"]
    assert [(s["field"], s["item"]) for s in sources_of(conn, "entity", ada)] == [("channels", num)]
    # Remove only the whatsapp: the phone keeps the number, so the source stays.
    service.set_channels(conn, family_bot, ada, [{"kind": "phone", "value": raw}])
    assert [(s["field"], s["item"]) for s in sources_of(conn, "entity", ada)] == [("channels", num)]
    assert [
        r["kind"] for r in conn.execute("SELECT kind FROM channels WHERE entity_id = %s", (ada,))
    ] == ["phone"]


def test_set_channels_removes_the_source_when_no_kind_keeps_the_number(conn, scope_of):
    # One number as phone and as whatsapp, one shared source. Removing both channels
    # removes the source, as no channel keeps the number.
    family_bot = scope_of("family-bot")
    raw = "+31 6 0000 0101"
    ada = service.set_person(
        conn,
        family_bot,
        name="Two Kinds Two",
        add_channels=[
            {"kind": "phone", "value": raw},
            {"kind": "whatsapp", "value": raw},
        ],
        source={"kind": "from_person"},
    )["person"]["id"]
    num = conn.execute(
        "SELECT value FROM channels WHERE entity_id = %s LIMIT 1", (ada,)
    ).fetchone()["value"]
    assert [(s["field"], s["item"]) for s in sources_of(conn, "entity", ada)] == [("channels", num)]
    # Remove both channels: no channel keeps the number, so the source goes.
    service.set_channels(conn, family_bot, ada, [])
    assert sources_of(conn, "entity", ada) == []
    assert not conn.execute("SELECT 1 FROM channels WHERE entity_id = %s", (ada,)).fetchone()


def test_set_place_records_the_source_of_the_member_of_link(conn, scope_of):
    family_bot = scope_of("family-bot")
    ada = service.set_person(conn, family_bot, name="Ada de Vries")["person"]["id"]
    # A new place with a member: the member_of link gets the source.
    out = service.set_place(
        conn,
        family_bot,
        name="Ferry Club",
        add_members=[{"person_id": ada}],
        source={"kind": "web", "url": OTHER_PAGE},
    )
    place_id = out["place"]["id"]
    rel = conn.execute(
        "SELECT id FROM relations WHERE subject_id = %s AND predicate = 'member_of'"
        " AND object_id = %s",
        (ada, place_id),
    ).fetchone()
    (s,) = sources_of(conn, "relation", str(rel["id"]))
    assert (s["field"], s["item"], s["kind"]) == ("member_of", None, "web")
    assert s["url"] == OTHER_PAGE
    # A household links its people with lives_at, not member_of: a source is refused, as
    # the link is not a found fact.
    ada2 = service.set_person(conn, family_bot, name="Ada de Groot")["person"]["id"]
    assert (
        code_of(
            service.set_place,
            conn,
            family_bot,
            name="Ferry Street 2",
            category="household",
            address={"street": "Ferry Street 2", "city": "Utrecht"},
            add_members=[{"person_id": ada2}],
            source={"kind": "from_person"},
        )
        == "invalid_input"
    )


def test_add_relation_records_the_source_only_for_member_of(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    ada = service.set_person(conn, family_bot, name="Ada Smit")["person"]["id"]
    # A source on a relation that is not member_of gives invalid_input.
    assert (
        code_of(
            service.add_relation,
            conn,
            family_bot,
            ada,
            "knows",
            ids["jan"],
            source={"kind": "from_person"},
        )
        == "invalid_input"
    )
    out = service.add_relation(
        conn,
        family_bot,
        ada,
        "member_of",
        ids["gym"],
        role="pupil",
        source={"kind": "from_person"},
    )
    (s,) = sources_of(conn, "relation", out["relation"]["id"])
    assert (s["field"], s["kind"]) == ("member_of", "from_person")
    # The link stays, and the key is the writer.
    assert str(s["created_by"]) == str(family_bot.key_id)


def test_add_note_records_the_source_of_the_note(conn, scope_of):
    family_bot = scope_of("family-bot")
    ada = service.set_person(conn, family_bot, name="Ada van den Berg")["person"]["id"]
    out = service.add_note(
        conn,
        family_bot,
        "Ada met the trainer at the gym.",
        linked_ids=[ada],
        source={"kind": "from_person", "purpose": "The family asked."},
    )
    (s,) = sources_of(conn, "entity", out["note"]["id"])
    assert (s["field"], s["kind"], s["purpose"]) == ("note", "from_person", "The family asked.")


# --- the leak rule for a source: one test per line of the plan -------------------------


def test_a_source_of_a_field_group_needs_that_group(conn, scope_of, ids):
    # The line: the source of a value of a field group needs that group, for example
    # channels for a channel and properties for a skill.
    family_bot = scope_of("family-bot")
    ada = service.set_person(
        conn,
        family_bot,
        name="Ada de Groot",
        interests=["Jazz"],
        add_channels=[{"kind": "mail", "value": "ade@example.invalid"}],
        source={"kind": "web", "url": OTHER_PAGE},
    )["person"]["id"]
    no_channels = grant(
        conn, [ada], ("relations", "properties", "gender", "birthday", "address", "notes")
    )
    got = person_sources(conn, no_channels, ada)
    # The skill is in, and its source is in, because the group properties is in. The
    # channel is out with its source, because the group channels is out.
    assert [(s["field"], s["item"]) for s in got] == [("interests", "Jazz")]
    # The control: the key with the group channels sees the channel source too.
    with_channels = grant(conn, [ada], ALL_FIELDS)
    got = person_sources(conn, with_channels, ada)
    assert {(s["field"], s["item"]) for s in got} == {
        ("channels", "ade@example.invalid"),
        ("interests", "Jazz"),
    }


def test_a_member_of_source_needs_both_ends_visible(conn, scope_of, ids):
    # The line: the source of a member_of link needs the group relations and both ends
    # visible.
    family_bot = scope_of("family-bot")
    ada = service.set_person(conn, family_bot, name="Ada de Bruin")["person"]["id"]
    service.add_relation(
        conn,
        family_bot,
        ada,
        "member_of",
        ids["gym"],
        source={"kind": "web", "url": PAGE},
    )
    # The key sees ada and the gym: the source shows.
    both = grant(conn, [ada, ids["gym"]], ALL_FIELDS)
    got = person_sources(conn, both, ada)
    assert [(s["field"], s["item"]) for s in got] == [("member_of", None)]
    # The key sees ada but not the gym: the source hides with the link.
    only_ada = grant(conn, [ada], ALL_FIELDS)
    got = person_sources(conn, only_ada, ada)
    assert all(s["field"] != "member_of" for s in got)
    # The line: the group relations is needed too. The key sees both ends, but not the
    # group: no source.
    no_relations = grant(
        conn,
        [ada, ids["gym"]],
        ("properties", "gender", "birthday", "channels", "address", "notes"),
    )
    assert person_sources(conn, no_relations, ada) == []


def test_a_note_source_needs_the_note_rule(conn, scope_of):
    # The line: the source of a note needs the note rule.
    family_bot = scope_of("family-bot")
    ada = service.set_person(conn, family_bot, name="Ada Smit")["person"]["id"]
    out = service.add_note(
        conn,
        family_bot,
        "Ada started at the club.",
        linked_ids=[ada],
        source={"kind": "from_person"},
    )
    note_id = out["note"]["id"]
    # The family_bot key holds the label of the note and the group notes: the source shows.
    got = person_sources(conn, family_bot, ada)
    assert [(s["field"], s["kind"]) for s in got] == [("note", "from_person")]
    # The key sees ada and has the group notes, but it holds no label of the note: the
    # note rule hides the note, and with it the source.
    no_label = grant(conn, [ada], ALL_FIELDS)
    got = person_sources(conn, no_label, ada)
    assert all(s["field"] != "note" for s in got)
    # The group notes is needed too. The key holds the label of the note, so the note
    # shows by the note rule, but the key has no group notes: the source hides.
    note_label = conn.execute(
        "SELECT label_id FROM entity_labels WHERE entity_id = %s", (note_id,)
    ).fetchone()["label_id"]
    no_notes = grant(
        conn,
        [ada],
        ("relations", "gender", "birthday", "channels", "address", "properties"),
        extra_labels=[str(note_label)],
    )
    got = person_sources(conn, no_notes, ada)
    assert all(s["field"] != "note" for s in got)


def test_the_url_and_the_purpose_hide_with_the_source(conn, scope_of):
    # The line: the url and the purpose are part of the source, so they hide with it.
    # get_person gives them nowhere: not in the sources list and not in the person.
    family_bot = scope_of("family-bot")
    ada = service.set_person(
        conn,
        family_bot,
        name="Ada Bakker",
        interests=["Jazz"],
        source={"kind": "web", "url": OTHER_PAGE, "purpose": "To find a club."},
    )["person"]["id"]
    blob = service.get_person(conn, family_bot, ada, list(ALL_FIELDS))
    assert OTHER_PAGE not in blob["person"].get("properties", {}).get("interests", [])
    for entry in blob["sources"]:
        assert "url" not in entry and "purpose" not in entry
    # The export of an access request gives them: the file holds the url and the purpose
    # of each source.
    file = service.export_person(conn, family_bot, ada)
    (s,) = file["sources"]
    assert s["url"] == OTHER_PAGE and s["purpose"] == "To find a club."


# --- the life of a source ---------------------------------------------------------------


def test_the_delete_of_a_value_deletes_its_source(conn, scope_of):
    family_bot = scope_of("family-bot")
    ada = service.set_person(
        conn,
        family_bot,
        name="Ada van der Berg",
        interests=["Jazz"],
        add_channels=[{"kind": "mail", "value": "adv@example.invalid"}],
        source={"kind": "web", "url": OTHER_PAGE},
    )["person"]["id"]
    # The clear of a list removes the source of the item.
    service.set_person(conn, family_bot, ada, clear=["interests"])
    got = sources_of(conn, "entity", ada)
    assert [(s["field"], s["item"]) for s in got] == [("channels", "adv@example.invalid")]
    # The remove of a channel removes its source, and the delete of a person removes the
    # rest.
    service.set_channels(conn, family_bot, ada, [])
    assert sources_of(conn, "entity", ada) == []
    service.delete_person(conn, family_bot, ada)
    assert sources_of(conn, "entity", ada) == []


def test_the_delete_of_a_link_or_a_note_deletes_its_source(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    ada = service.set_person(conn, family_bot, name="Ada de Vries")["person"]["id"]
    out = service.add_relation(
        conn,
        family_bot,
        ada,
        "member_of",
        ids["gym"],
        role="pupil",
        source={"kind": "from_person"},
    )
    rel_id = out["relation"]["id"]
    assert len(sources_of(conn, "relation", rel_id)) == 1
    service.delete_relation(conn, family_bot, rel_id)
    assert sources_of(conn, "relation", rel_id) == []
    # The note: the delete of the note removes its source.
    note = service.add_note(
        conn,
        family_bot,
        "Ada left the gym.",
        linked_ids=[ada],
        source={"kind": "from_person"},
    )
    note_id = note["note"]["id"]
    assert len(sources_of(conn, "entity", note_id)) == 1
    service.delete_note(conn, family_bot, note_id)
    assert sources_of(conn, "entity", note_id) == []


def test_a_merge_moves_the_sources_to_the_kept_person(conn, scope_of):
    family_bot = scope_of("family-bot")
    keep = service.set_person(
        conn,
        family_bot,
        name="Ada Jansen",
        interests=["Jazz"],
        source={"kind": "web", "url": PAGE},
    )["person"]["id"]
    merge = service.set_person(
        conn,
        family_bot,
        name="Ada Bakker",
        interests=["Chess"],
        add_channels=[{"kind": "mail", "value": "adj@example.invalid"}],
        source={"kind": "from_person"},
    )["person"]["id"]
    # The merged person gets the same interest the kept person has, with its own source.
    # The pair (interests, Jazz) is in both persons, so the merge must keep the source of
    # the kept person and remove the source of the merged person.
    service.set_person(
        conn,
        family_bot,
        merge,
        interests=["Jazz", "Chess"],
        source={"kind": "web", "url": OTHER_PAGE},
    )
    assert {s["url"] for s in sources_of(conn, "entity", merge) if s["url"]} == {OTHER_PAGE}
    merge_person(conn, family_bot, keep, merge, resolve={"name": "keep"})
    got = sources_of(conn, "entity", keep)
    by_pair = {(s["field"], s["item"]): s for s in got}
    # The kept person keeps its own source of the pair it already had, with its url.
    assert by_pair[("interests", "Jazz")]["url"] == PAGE
    # The other sources of the merged person moved to the kept person.
    assert by_pair[("interests", "Chess")]["kind"] == "from_person"
    assert ("channels", "adj@example.invalid") in by_pair
    assert sources_of(conn, "entity", merge) == []


def test_delete_and_forget_remove_the_sources_of_the_person_and_its_relations(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    ada = service.set_person(
        conn,
        family_bot,
        name="Ada van Dijk",
        interests=["Jazz"],
        add_channels=[{"kind": "mail", "value": "advd@example.invalid"}],
        source={"kind": "web", "url": OTHER_PAGE, "purpose": "To find a club."},
    )["person"]["id"]
    rel = service.add_relation(
        conn,
        family_bot,
        ada,
        "member_of",
        ids["gym"],
        role="pupil",
        source={"kind": "from_person", "purpose": "The gym asked."},
    )
    rel_id = rel["relation"]["id"]
    note = service.add_note(
        conn,
        family_bot,
        "Ada came to the gym.",
        linked_ids=[ada],
        source={"kind": "from_person"},
    )
    note_id = note["note"]["id"]
    assert sources_of(conn, "entity", ada)
    assert sources_of(conn, "relation", rel_id)
    assert sources_of(conn, "entity", note_id)
    # The forget removes the sources of the person, of its relations and of its notes.
    service.forget_person(conn, family_bot, ada, "A. van Dijk, forgotten")
    assert sources_of(conn, "entity", ada) == []
    assert sources_of(conn, "relation", rel_id) == []
    assert sources_of(conn, "entity", note_id) == []
    # The redact covers the audit rows of the sources: no audit row of the person or of
    # its relations or notes holds a value of a source after the forget. The one row that
    # keeps values is the redact count row: the number of rows, with no data of the
    # person, as the same rule in the GDPR suite.
    rows = conn.execute(
        "SELECT action, old_values, new_values FROM audit_log WHERE"
        " ((target_type = 'entity' AND target_id = %s::uuid)"
        " OR (target_type = 'relation' AND target_id IN"
        "     (SELECT id FROM relations WHERE subject_id = %s::uuid)))"
        " AND (old_values IS NOT NULL OR new_values IS NOT NULL)",
        (ada, ada),
    ).fetchall()
    for r in rows:
        assert r["action"] == "redact" and r["old_values"] is None
        assert set(r["new_values"]) == {"rows"}
    # The delete does the same, on a second person.
    ada2 = service.set_person(
        conn,
        family_bot,
        name="Ada Bakker",
        interests=["Jazz"],
        source={"kind": "web", "url": OTHER_PAGE},
    )["person"]["id"]
    rel2 = service.add_relation(
        conn,
        family_bot,
        ada2,
        "member_of",
        ids["gym"],
        role="pupil",
        source={"kind": "from_person"},
    )
    assert sources_of(conn, "relation", rel2["relation"]["id"])
    service.delete_person(conn, family_bot, ada2)
    assert sources_of(conn, "entity", ada2) == []
    assert sources_of(conn, "relation", rel2["relation"]["id"]) == []


# --- the export (the plan line "The export") -------------------------------------------


def test_the_export_gives_each_value_with_its_source(conn, scope_of):
    # The line: the file holds each value with its source and nothing outside the scope
    # of the web key.
    family_bot = scope_of("family-bot")
    ada = service.set_person(
        conn,
        family_bot,
        name="Ada van der Berg",
        interests=["Jazz"],
        add_channels=[{"kind": "mail", "value": "advb@example.invalid"}],
        source={"kind": "web", "url": OTHER_PAGE, "purpose": "To find a club."},
    )["person"]["id"]
    file = service.export_person(conn, family_bot, ada)
    by_field = {(s["field"], s["item"]): s for s in file["sources"]}
    assert set(by_field) == {("interests", "Jazz"), ("channels", "advb@example.invalid")}
    # The source row gives the url and the purpose, which get_person holds back.
    assert by_field[("interests", "Jazz")]["url"] == OTHER_PAGE
    assert by_field[("interests", "Jazz")]["purpose"] == "To find a club."
    assert by_field[("interests", "Jazz")]["status"] == "proposed"
    # Nothing outside the scope: the key without the group properties sees the channel
    # source, but not the skill source. The web key of the export holds the group.
    no_props = grant(
        conn, [ada], ("relations", "gender", "birthday", "channels", "address", "notes")
    )
    file = service.export_person(conn, no_props, ada)
    assert {(s["field"], s["item"]) for s in file["sources"]} == {
        ("channels", "advb@example.invalid")
    }
    # The person part of the file keeps its shape, without the url and the purpose.
    assert "url" not in file["person"].get("properties", {}).get("interests", [])
