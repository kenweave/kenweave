"""The scope rules of set_labels and the people list, through the web app.

The other write functions are tested through the tools set_person and set_household,
or through the web routes. See tests/test_set_person.py, tests/test_set_household.py
and tests/test_web.py.
"""

import pytest

from kenweave import service
from kenweave.errors import StoreError


def audit_rows(conn, target_id):
    return conn.execute(
        "SELECT tool, action, target_type, old_values, new_values FROM audit_log"
        " WHERE target_id = %s ORDER BY id",
        (target_id,),
    ).fetchall()


def make(conn, scope, **kw):
    return service.create_person(conn, scope, **kw)["person"]["id"]


# --- labels ------------------------------------------------------------------------------


def test_set_labels_changes_only_labels_of_the_key(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    # Noa has "family" and "leak-test". The leak key holds only "leak-test".
    leak = scope_of("leak")
    assert [x["name"] for x in service.entity_labels(conn, leak, ids["noa"])] == ["leak-test"]
    with pytest.raises(StoreError) as err:
        service.set_labels(conn, leak, ids["noa"], [])
    assert err.value.code == "invalid_input"
    both = custom_scope(ids, ["noa"], fields=("relations",), write=True)
    extra = both.label_ids[0]
    service.set_labels(conn, both, ids["noa"], [extra])
    names = {x["name"] for x in service.entity_labels(conn, family_bot, ids["noa"])}
    assert "family" in names


def test_set_labels_refuses_a_label_of_another_key(conn, scope_of, ids):
    with pytest.raises(StoreError) as err:
        service.set_labels(conn, scope_of("leak"), ids["noa"], [ids["label:family"]])
    assert err.value.code == "not_found"


def test_set_labels_audit(conn, scope_of):
    family_bot = scope_of("family-bot")
    pid = make(conn, family_bot, name="Labels")
    daycare = next(x["id"] for x in service.list_labels(conn, family_bot) if x["name"] == "daycare")
    service.set_labels(conn, family_bot, pid, [daycare])
    last = audit_rows(conn, pid)[-1]
    assert last["old_values"] == {"labels": ["family"]}
    assert last["new_values"] == {"labels": ["daycare"]}


# --- lists -------------------------------------------------------------------------------


def test_list_people_order_filter_and_scope(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    page = service.list_people(conn, family_bot, limit=5)
    assert page["total"] >= 20 and len(page["people"]) == 5
    names = [p["name"] for p in page["people"]]
    assert names == sorted(names, key=str.lower)
    # Unnamed people come last.
    last = service.list_people(conn, family_bot, offset=page["total"] - 1, limit=1)["people"][0]
    assert last["name"] is None
    # A read key for family only never lists the daycare people.
    cos_bot = service.list_people(conn, scope_of("cos-bot"), limit=100)
    assert ids["dana"] not in {p["id"] for p in cos_bot["people"]}
    found = service.list_people(conn, family_bot, query="Vos", limit=100)
    assert found["total"] >= 5
    with pytest.raises(StoreError):
        service.list_people(conn, scope_of("cos-bot"), label_id=ids["label:daycare"])
