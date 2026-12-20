"""The networking fields and the needs_lookup filter (docs/plans/network-plan.md, PR 2).

The lists live in `properties` as `interests`, `likes`, `dislikes` and `skills`. The
object `enrichment` holds the last automatic search of a person: the status, the day and
the sources. `find_person` has the `needs_lookup` filter and the `label` filter. A call
with `needs_lookup` needs the `label`.
"""

import datetime as dt

import pytest

from kenweave import periods, service
from kenweave.errors import StoreError


def code_of(*args, **kw):
    with pytest.raises(StoreError) as error:
        service.set_person(*args, **kw)
    return error.value.code


def find_code(*args, **kw):
    with pytest.raises(StoreError) as error:
        service.find_person(*args, **kw)
    return error.value.code


def work_label(conn, key_id: str, name: str = "work") -> str:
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


def props_of(conn, scope, person_id: str) -> dict:
    return service.get_person(conn, scope, person_id)["person"].get("properties") or {}


def names_of(conn, scope, **kw) -> list[str]:
    return [m["person"]["name"] for m in service.find_person(conn, scope, **kw)]


# --- the lists --------------------------------------------------------------------------


def test_the_networking_lists(conn, scope_of, ids):
    # The lists store the items with the case as it is and the spaces collapsed.
    family_bot = scope_of("family-bot")
    jan = ids["jan"]
    out = service.set_person(
        conn,
        family_bot,
        jan,
        interests=["  Sailing ", "Jazz  Club"],
        likes=["Dana"],
        dislikes=["  loud   music "],
    )
    assert out["changed"] == ["dislikes", "interests", "likes"]
    p = out["person"]["properties"]
    # The case stays, the spaces collapse. A like can be a name.
    assert p["interests"] == ["Sailing", "Jazz Club"]
    assert p["likes"] == ["Dana"]
    assert p["dislikes"] == ["loud music"]
    assert props_of(conn, family_bot, jan)["interests"] == ["Sailing", "Jazz Club"]
    # The list replaces the stored list, and an empty list clears it.
    service.set_person(conn, family_bot, jan, interests=["Sailing", "Jazz"])
    out = service.set_person(conn, family_bot, jan, interests=["Chess"])
    assert out["changed"] == ["interests"]
    assert props_of(conn, family_bot, jan)["interests"] == ["Chess"]
    out = service.set_person(conn, family_bot, jan, interests=[])
    assert out["changed"] == ["interests"]
    assert "interests" not in props_of(conn, family_bot, jan)
    # A field the call leaves out stays.
    out = service.set_person(conn, family_bot, jan, likes=["Dana"])
    assert "interests" not in props_of(conn, family_bot, jan)
    assert props_of(conn, family_bot, jan)["likes"] == ["Dana"]
    # A new person with the fields.
    out = service.set_person(
        conn,
        family_bot,
        name="Femke Smit",
        interests=["Kites"],
        enrichment={"status": "not_found", "checked_at": "2026-01-15"},
    )
    assert out["created"] is True
    p = out["person"]["properties"]
    assert p["interests"] == ["Kites"]
    assert p["enrichment"] == {"status": "not_found", "checked_at": "2026-01-15", "sources": []}
    assert "enrichment" in out["changed"] and "interests" in out["changed"]
    # Field rule: a key without the group cannot touch the fields.
    leak = scope_of("leak")
    # The leak key writes, but it holds no field group for properties.
    assert "properties" not in scope_of("leak").fields
    assert code_of(conn, leak, jan, interests=["Jazz"]) == "forbidden_field"
    assert (
        code_of(conn, leak, jan, enrichment={"status": "found", "checked_at": "2026-01-15"})
        == "forbidden_field"
    )
    assert code_of(conn, leak, jan, clear=["interests"]) == "forbidden_field"
    assert code_of(conn, leak, jan, clear=["enrichment"]) == "forbidden_field"


# The input rules of a list field. The four fields share the rules, so each field gets
# the same table. One row is the happy case; the rest fail with invalid_input.
LIST_FIELDS = ["interests", "likes", "dislikes", "skills"]
LIST_INPUT_RULES = [
    # An item that is empty after the trim fails.
    (["sailing", "   "], "invalid_input"),
    # A duplicate compared without case fails.
    (["Jazz", "jazz"], "invalid_input"),
    # An item with more than 100 characters fails.
    (["a" * 101], "invalid_input"),
    # An item with exactly 100 characters is kept as it is.
    (["a" * 100], None),
    # A list with more than 50 items fails.
    ([f"i{n}" for n in range(51)], "invalid_input"),
]


def _list_input(conn, family_bot, jan, field, items, expected):
    if expected:
        assert code_of(conn, family_bot, jan, **{field: items}) == expected
        return
    out = service.set_person(conn, family_bot, jan, **{field: items})
    assert out["person"]["properties"][field] == items


@pytest.mark.parametrize("field", LIST_FIELDS)
@pytest.mark.parametrize(("items", "expected"), LIST_INPUT_RULES)
def test_list_input_rules(conn, scope_of, ids, field, items, expected):
    _list_input(conn, scope_of("family-bot"), ids["jan"], field, items, expected)


# --- the enrichment object ----------------------------------------------------------------


def test_the_enrichment_object(conn, scope_of, ids):
    # The object stores the status, the day and the sources, with the spaces collapsed.
    family_bot = scope_of("family-bot")
    jan = ids["jan"]
    out = service.set_person(
        conn,
        family_bot,
        jan,
        enrichment={
            "status": "found",
            "checked_at": "2026-01-15",
            "sources": [" https://example.com/jan ", "https://news.example.com/jan"],
        },
    )
    assert out["person"]["properties"]["enrichment"] == {
        "status": "found",
        "checked_at": "2026-01-15",
        "sources": ["https://example.com/jan", "https://news.example.com/jan"],
    }
    # A call that leaves the field out keeps the object.
    out = service.set_person(conn, family_bot, jan, interests=["Chess"])
    assert "enrichment" in props_of(conn, family_bot, jan)
    # Clearing the field removes the object.
    out = service.set_person(conn, family_bot, jan, clear=["enrichment"])
    assert out["changed"] == ["enrichment"]
    assert "enrichment" not in props_of(conn, family_bot, jan)


# The input rules of the enrichment object. The day values come from the day of the store.
# One row is the happy case; the rest fail with invalid_input.
ENRICHMENT_INPUT_RULES = [
    # A status that is not one of the three words fails, and the error names the words.
    (
        {"status": "ok", "checked_at": "2026-01-15"},
        "invalid_input",
        "found, not_found, ambiguous",
    ),
    # A checked_at that is not a day fails, and a missing checked_at fails.
    ({"status": "found", "checked_at": "15-01-2026"}, "invalid_input", None),
    ({"status": "found"}, "invalid_input", None),
    # The day after the day of the store passes: the bot may run in another time zone.
    (
        {"status": "found", "checked_at": (periods.today() + dt.timedelta(days=1)).isoformat()},
        None,
        None,
    ),
    # A day more than one day ahead fails.
    (
        {"status": "found", "checked_at": (periods.today() + dt.timedelta(days=2)).isoformat()},
        "invalid_input",
        None,
    ),
    # A source that is not a link fails, a source that is longer than 2000 characters fails,
    # and a list with more than 20 sources fails.
    (
        {"status": "found", "checked_at": "2026-01-15", "sources": ["ftp://x.example"]},
        "invalid_input",
        None,
    ),
    (
        {"status": "found", "checked_at": "2026-01-15", "sources": ["https://" + "x" * 2001]},
        "invalid_input",
        None,
    ),
    (
        {
            "status": "found",
            "checked_at": "2026-01-15",
            "sources": [f"https://x.example/{n}" for n in range(21)],
        },
        "invalid_input",
        None,
    ),
]


@pytest.mark.parametrize(("enrichment", "expected", "message_part"), ENRICHMENT_INPUT_RULES)
def test_enrichment_input_rules(conn, scope_of, ids, enrichment, expected, message_part):
    family_bot = scope_of("family-bot")
    jan = ids["jan"]
    if expected:
        with pytest.raises(StoreError) as error:
            service.set_person(conn, family_bot, jan, enrichment=enrichment)
        assert error.value.code == expected
        if message_part:
            assert message_part in error.value.message
        return
    out = service.set_person(conn, family_bot, jan, enrichment=enrichment)
    # The store adds the empty source list.
    assert out["person"]["properties"]["enrichment"] == {**enrichment, "sources": []}


# --- the needs_lookup filter --------------------------------------------------------------


def test_the_needs_lookup_filter(conn, scope_of, ids):
    # The labels of the checks, made before the keys authenticate, so the keys hold
    # them. The scope holds the labels of the key as of the authentication.
    lid = work_label(conn, ids["key:family-bot"])
    young = work_label(conn, ids["key:family-bot"], name="young")
    team = work_label(conn, ids["key:family-bot"], name="team")
    work_label(conn, ids["key:family-bot"], name="friends")
    shadow = work_label(conn, ids["key:leak"], name="shadow")
    family_bot = scope_of("family-bot")
    # A call with needs_lookup needs a label. A name search needs no label.
    assert find_code(conn, family_bot, needs_lookup=True) == "invalid_input"
    out = service.find_person(conn, family_bot, query="Vos")
    assert out
    # The filter keeps the people without enrichment, and the people whose search is
    # older than six months.
    for who in ("jan", "els"):
        tag(conn, ids[who], lid)
    old = (periods.today() - dt.timedelta(days=210)).isoformat()
    recent = (periods.today() - dt.timedelta(days=10)).isoformat()
    # Jan has a recent search. Els has a search older than six months.
    jan_enrichment = {"status": "found", "checked_at": recent}
    els_enrichment = {"status": "found", "checked_at": old}
    service.set_person(conn, family_bot, ids["jan"], enrichment=jan_enrichment)
    service.set_person(conn, family_bot, ids["els"], enrichment=els_enrichment)
    # Femke has no search at all, and a missing birthday does not filter out.
    femke = service.set_person(conn, family_bot, name="Femke Smit")["person"]["id"]
    tag(conn, femke, lid)
    names = names_of(conn, family_bot, needs_lookup=True, label="work")
    assert names == ["Els Vos", "Femke Smit"]
    # A not_found search stays until six months too. Femke gets a recent search, so she
    # leaves the set of lookups.
    service.set_person(
        conn, family_bot, femke, enrichment={"status": "found", "checked_at": recent}
    )
    jan_enrichment = {"status": "not_found", "checked_at": recent, "sources": []}
    els_enrichment = {"status": "not_found", "checked_at": old, "sources": []}
    service.set_person(conn, family_bot, ids["jan"], enrichment=jan_enrichment)
    service.set_person(conn, family_bot, ids["els"], enrichment=els_enrichment)
    names = names_of(conn, family_bot, needs_lookup=True, label="work")
    assert names == ["Els Vos"]
    # The filter never returns a person under 18: Noa is born in 2014, less than 18
    # years before the day of the store. The label is a new one, so the check does not
    # mix with the work list of the other checks.
    tag(conn, ids["noa"], young)
    tag(conn, ids["els"], young)
    names = names_of(conn, family_bot, needs_lookup=True, label="young")
    assert "Noa Vos" not in names
    assert "Els Vos" in names
    # The filter combines with the name query.
    service.set_person(
        conn, family_bot, ids["jan"], enrichment={"status": "found", "checked_at": recent}
    )
    names = names_of(conn, family_bot, query="Vos", needs_lookup=True, label="work")
    assert names == ["Els Vos"]
    # The same query without the state filter returns both.
    names = names_of(conn, family_bot, query="Vos", label="work")
    assert names == ["Els Vos", "Jan Vos"]
    # The label input keeps only the people of the label. The label is a new one, so
    # only the two people the check tags are in the list. A label the key holds, but
    # that no person has, gives an empty list.
    tag(conn, ids["dana"], team)
    tag(conn, ids["els"], team)
    names = names_of(conn, family_bot, label="team")
    assert names == ["Dana Haddad", "Els Vos"]
    assert service.find_person(conn, family_bot, label="friends") == []
    assert service.find_person(conn, family_bot, needs_lookup=True, label="friends") == []
    # A label the key does not hold gives not_found. The label exists, but only the
    # leak key holds it.
    tag(conn, ids["jan"], shadow)
    assert find_code(conn, family_bot, label="shadow") == "not_found"
    assert find_code(conn, family_bot, needs_lookup=True, label="shadow") == "not_found"
    # Field rule: a key without the group gets forbidden_field. The label alone does
    # not need the group, and jan is visible through the label.
    leak = scope_of("leak")
    assert find_code(conn, leak, needs_lookup=True, label="shadow") == "forbidden_field"
    names = [m["person"]["name"] for m in service.find_person(conn, leak, label="shadow")]
    assert names == ["Jan Vos"]
    # A call with only the filter writes no miss row. Jan has a recent search, so the
    # call finds no one, and it finds no one by the filter, not by a text query.
    before = conn.execute("SELECT count(*) AS n FROM search_misses").fetchone()["n"]
    service.find_person(conn, family_bot, needs_lookup=True, label="work", log_miss=True)
    after = conn.execute("SELECT count(*) AS n FROM search_misses").fetchone()["n"]
    assert before == after
