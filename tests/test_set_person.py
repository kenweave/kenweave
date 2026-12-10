"""set_person: make or change a person with the MCP tool (docs/mcp-tools.md)."""

import pytest

from kenweave import service


def code_of(*args, **kw):
    with pytest.raises(service.StoreError) as error:
        service.set_person(*args, **kw)
    return error.value.code


def audit_of(conn, target_id):
    rows = conn.execute(
        "SELECT tool, action FROM audit_log WHERE target_id = %s ORDER BY id", (target_id,)
    )
    return [(r["tool"], r["action"]) for r in rows]


def test_make_a_person(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    # The make with all the parts, and the audit rows of the write.
    out = service.set_person(
        conn,
        family_bot,
        name="Tamar Set",
        gender="female",
        birthday="--07-03",
        add_names=[{"name": "Tami", "language": "he"}],
        add_channels=[
            {"kind": "phone", "value": "+31 6 1111 2222"},
            {"kind": "mail", "value": "tamar@example.invalid", "preferred": True},
        ],
    )
    p = out["person"]
    assert out["created"]
    assert out["changed"] == ["birthday", "channels", "gender", "name", "names"]
    assert p["name"] == "Tamar Set" and p["gender"] == "female" and p["birthday"] == "--07-03"
    assert p["aliases"] == [{"name": "Tami", "language": "he", "kind": "nickname", "used_by": []}]
    assert p["channels"][0] == {
        "kind": "mail",
        "value": "tamar@example.invalid",
        "preferred": True,
    }  # fmt: skip
    assert p["properties"] == {"birthday_no_year": "--07-03"}
    assert audit_of(conn, p["id"]) == [
        ("create_person", "create"),
        ("set_aliases", "update"),
        ("set_channels", "update"),
    ]
    labels = conn.execute("SELECT label_id FROM entity_labels WHERE entity_id = %s", (p["id"],))
    assert [str(r["label_id"]) for r in labels] == [family_bot.default_label_id]
    # A new person needs a name or a description.
    assert code_of(conn, family_bot, gender="male") == "invalid_input"
    out = service.set_person(conn, family_bot, description="the new neighbour")
    assert out["person"]["name"] is None and out["person"]["description"] == "the new neighbour"
    # A second person with the same name needs force_new, and the refusal names the
    # first person.
    first = service.set_person(conn, family_bot, name="Lior Twice")["person"]["id"]
    with pytest.raises(service.StoreError) as error:
        service.set_person(conn, family_bot, name="lior TWICE")
    assert error.value.code == "invalid_input" and first in error.value.message
    second = service.set_person(conn, family_bot, name="Lior Twice", force_new=True)
    assert second["created"] and second["person"]["id"] != first
    # The same-name guard ignores the hidden people: the scope cannot see Jan, so a
    # new "Jan" is no double for it. The refusal would leak Jan.
    scope = custom_scope(ids, ["dana"], fields=(), write=True)
    jan_name = service.get_person(conn, custom_scope(ids, ["jan"]), ids["jan"])["person"]["name"]
    assert service.set_person(conn, scope, name=jan_name)["created"]


def test_change_fields_and_clear(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    # The change keeps the parts that the call leaves out.
    pid = service.set_person(conn, family_bot, name="Omer Change", gender="male")["person"]["id"]
    out = service.set_person(conn, family_bot, person_id=pid, birthday="1985-02-10")
    assert not out["created"] and out["changed"] == ["birthday"]
    assert out["person"]["gender"] == "male" and out["person"]["birthday"] == "1985-02-10"
    # One form of the birthday replaces the other.
    out = service.set_person(conn, family_bot, person_id=pid, birthday="--02-10")
    assert out["person"]["birthday"] == "--02-10"
    row = conn.execute("SELECT birthday FROM entities WHERE id = %s", (pid,)).fetchone()
    assert row["birthday"] is None
    # The clear empties the fields, and a person keeps a name or a description.
    pid = service.set_person(
        conn,
        family_bot,
        name="Noam Clear",
        description="from the gym",
        gender="other",
        birthday="1990-01-01",
    )["person"]["id"]  # fmt: skip
    out = service.set_person(
        conn, family_bot, person_id=pid, clear=["description", "gender", "birthday"]
    )
    p = out["person"]
    assert out["changed"] == ["birthday", "description", "gender"]
    assert p["description"] is None and p["gender"] is None and p["birthday"] is None
    assert code_of(conn, family_bot, person_id=pid, clear=["name"]) == "invalid_input"
    # A field with a value and in the clear fails, and a bad value fails.
    jan = ids["jan"]
    assert (
        code_of(conn, family_bot, person_id=jan, gender="male", clear=["gender"]) == "invalid_input"
    )
    assert code_of(conn, family_bot, person_id=jan, name="  ") == "invalid_input"
    assert code_of(conn, family_bot, person_id=jan, clear=["phone"]) == "invalid_input"
    assert code_of(conn, family_bot, person_id=jan, birthday="14-05-1980") == "invalid_input"
    # A repeat call changes nothing, and a remove of nothing changes nothing. The
    # calls write no audit row.
    call = {
        "name": "Shira Repeat",
        "birthday": "2001-09-09",
        "add_names": [{"name": "Shiri"}],
        "add_channels": [{"kind": "telegram", "value": "@shira", "preferred": True}],
    }
    pid = service.set_person(conn, family_bot, **call)["person"]["id"]
    rows = len(audit_of(conn, pid))
    again = service.set_person(conn, family_bot, person_id=pid, **call)
    assert again["changed"] == [] and not again["created"]
    assert len(audit_of(conn, pid)) == rows
    removed = {
        "remove_names": [{"name": "nobody"}],
        "remove_channels": [{"kind": "phone", "value": "0"}],
    }
    assert service.set_person(conn, family_bot, person_id=pid, **removed)["changed"] == []
    assert len(audit_of(conn, pid)) == rows


def test_channels(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    jan = ids["jan"]
    # An add of the existing mail in another case changes nothing.
    out = service.set_person(
        conn,
        family_bot,
        person_id=jan,
        add_channels=[{"kind": "mail", "value": "JAN@example.invalid"}],
    )
    assert out["changed"] == []
    # The add and the remove of one channel, and the move of the preferred flag.
    out = service.set_person(
        conn,
        family_bot,
        person_id=jan,
        add_channels=[{"kind": "whatsapp", "value": "+31 6 0000 0001", "preferred": True}],
        remove_channels=[{"kind": "mail", "value": "JAN@example.invalid"}],
    )  # fmt: skip
    assert out["changed"] == ["channels"]
    # The store keeps the number in the normal form: a '+', then the digits only.
    raw = "+31 6 0000 0001"
    normal = "+" + "".join(ch for ch in raw[1:] if ch not in " -().")
    assert out["person"]["channels"] == [
        {"kind": "whatsapp", "value": normal, "preferred": True},
        {"kind": "phone", "value": normal, "preferred": False},
    ]
    # An add of an existing channel without `preferred` keeps the flag where it is.
    out = service.set_person(
        conn,
        family_bot,
        person_id=jan,
        add_channels=[{"kind": "whatsapp", "value": "+31 6 0000 0001"}],
    )
    assert out["changed"] == [] and out["person"]["channels"][0]["preferred"] is True
    out = service.set_person(conn, family_bot, person_id=jan, clear=["preferred_channel"])
    assert out["changed"] == ["channels"]
    assert not any(c["preferred"] for c in out["person"]["channels"])
    assert len(out["person"]["channels"]) == 2
    # The bad calls fail, and a kind outside the list fails.
    same = {"kind": "phone", "value": "+31 6 0000 0001"}
    assert code_of(
        conn, family_bot, person_id=jan, add_channels=[same], remove_channels=[same]
    ) == ("invalid_input")
    two = [
        {"kind": "phone", "value": "1", "preferred": True},
        {"kind": "phone", "value": "2", "preferred": True},
    ]
    assert code_of(conn, family_bot, person_id=jan, add_channels=two) == "invalid_input"
    bad_mail = [{"kind": "mail", "value": "no-at-sign"}]
    assert code_of(conn, family_bot, person_id=jan, add_channels=bad_mail) == "invalid_input"
    assert (
        code_of(
            conn,
            family_bot,
            person_id=jan,
            clear=["preferred_channel"],
            add_channels=[{**same, "preferred": True}],
        )  # fmt: skip
        == "invalid_input"
    )
    assert (
        code_of(conn, family_bot, person_id=jan, add_channels=[{"kind": "fax", "value": "1"}])
        == "invalid_input"
    )


def test_names(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    jan = ids["jan"]
    # A name kind outside the list fails, and a nickname takes no users.
    assert (
        code_of(conn, family_bot, person_id=jan, add_names=[{"name": "X", "kind": "title"}])
        == "invalid_input"
    )
    assert (
        code_of(
            conn,
            family_bot,
            person_id=jan,
            add_names=[{"name": "X", "kind": "nickname", "used_by": [ids["noa"]]}],
        )
        == "invalid_input"
    )
    # The add and the remove of one name, and the audit row of the write.
    out = service.set_person(
        conn,
        family_bot,
        person_id=jan,
        add_names=[{"name": "Papa Jan", "language": "nl", "used_by": [ids["noa"]]}],
        remove_names=[{"name": "janneman"}],
    )  # fmt: skip
    assert out["changed"] == ["names"]
    aliases = out["person"]["aliases"]
    assert [(a["name"], a["kind"]) for a in aliases] == [("Papa Jan", "alias")]
    assert [u["id"] for u in aliases[0]["used_by"]] == [ids["noa"]]
    assert audit_of(conn, jan)[-1] == ("set_aliases", "update")
    # An existing alias gets the new users, and keeps the hidden users. The scope sees
    # Hendrik, Noa and Mila, but not Daan. Daan also uses "Opa Hendrik".
    scope = custom_scope(ids, ["hendrik", "noa", "mila"], fields=(), write=True)
    out = service.set_person(
        conn,
        scope,
        person_id=ids["hendrik"],
        add_names=[
            {
                "name": "opa hendrik",
                "kind": "alias",
                "language": "nl",
                "used_by": [ids["mila"]],
            }
        ],
    )  # fmt: skip
    alias = out["person"]["aliases"][0]
    assert alias["name"] == "Opa Hendrik"
    assert {u["id"] for u in alias["used_by"]} == {ids["noa"], ids["mila"]}
    users = conn.execute(
        "SELECT u.entity_id FROM name_users u JOIN names n ON n.id = u.name_id"
        " WHERE n.entity_id = %s",
        (ids["hendrik"],),
    )
    assert {str(r["entity_id"]) for r in users} == {ids["noa"], ids["daan"], ids["mila"]}
    # A hidden person gives not_found, the same as an unknown ID.
    scope = custom_scope(ids, ["jan"], fields=("channels",), write=True)
    assert code_of(conn, scope, person_id=ids["dana"], name="X") == "not_found"
    assert code_of(conn, scope, person_id=ids["dana"], add_names=[{"name": "X"}]) == "not_found"
    hidden_user = [{"name": "Y", "used_by": [ids["dana"]]}]
    assert code_of(conn, scope, person_id=ids["jan"], add_names=hidden_user) == "not_found"
    assert code_of(conn, scope, person_id="not-a-uuid", name="X") == "not_found"
    # Field rule: a key without the field group gets forbidden_field, and the answer
    # leaves out the parts that the key cannot read. A read key cannot write.
    scope = custom_scope(ids, ["jan"], fields=(), write=True)
    assert code_of(conn, scope, person_id=jan, gender="male") == "forbidden_field"
    assert code_of(conn, scope, person_id=jan, clear=["birthday"]) == "forbidden_field"
    assert code_of(conn, scope, person_id=jan, clear=["preferred_channel"]) == "forbidden_field"
    phone = [{"kind": "phone", "value": "1"}]
    assert code_of(conn, scope, person_id=jan, add_channels=phone) == "forbidden_field"
    # Names need no field group.
    out = service.set_person(conn, scope, person_id=jan, add_names=[{"name": "JJ"}])
    assert out["changed"] == ["names"]
    assert not {"gender", "birthday", "channels"} & set(out["person"])
    assert code_of(conn, scope_of("cos-bot"), person_id=jan, name="X") == "read_only"


def test_the_name_parts_of_a_person(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    # The parts go in as optional strings, and the answer holds them, as it holds the name.
    out = service.set_person(
        conn,
        family_bot,
        name="Ruth Part",
        given_name="Ruth",
        middle_name="Miriam",
        family_name="Part",
    )  # fmt: skip
    p = out["person"]
    assert out["created"] and out["changed"] == ["family_name", "given_name", "middle_name", "name"]
    assert p["given_name"] == "Ruth" and p["middle_name"] == "Miriam" and p["family_name"] == "Part"
    pid = p["id"]
    row = conn.execute(
        "SELECT given_name, middle_name, family_name FROM entities WHERE id = %s", (pid,)
    ).fetchone()
    assert (row["given_name"], row["middle_name"], row["family_name"]) == ("Ruth", "Miriam", "Part")
    # A call that leaves a part out keeps it. A call that names one part changes only that one.
    out = service.set_person(conn, family_bot, person_id=pid, middle_name="Noor")
    assert out["changed"] == ["middle_name"]
    assert out["person"]["middle_name"] == "Noor" and out["person"]["given_name"] == "Ruth"
    # An empty string is refused with the same error as an empty name.
    assert code_of(conn, family_bot, person_id=pid, given_name="") == "invalid_input"
    # The clear empties a part, as the clear of the name.
    out = service.set_person(conn, family_bot, person_id=pid, clear=["middle_name"])
    assert out["changed"] == ["middle_name"] and out["person"]["middle_name"] is None
    # get_person holds the parts, as it holds the name, for a key without field groups.
    jan = ids["jan"]
    service.set_person(conn, family_bot, person_id=jan, middle_name="Fokke")
    scope = custom_scope(ids, ["jan"], fields=())
    got = service.get_person(conn, scope, jan)["person"]
    assert got["name"] == "Jan Vos" and got["middle_name"] == "Fokke"
    assert not {"gender", "birthday", "channels"} & set(got)


def test_a_new_person_gets_the_name_from_the_parts(conn, scope_of, ids, custom_scope):
    family_bot = scope_of("family-bot")
    # A call that gives the parts and no name and no description gets the name from the
    # given, middle and family name, when the given name or the family name is set (the
    # plan, part B, open question 3).
    out = service.set_person(
        conn, family_bot, given_name="Yael", middle_name="Ada", family_name="Part"
    )
    p = out["person"]
    assert out["created"] and out["changed"] == ["family_name", "given_name", "middle_name", "name"]
    assert p["name"] == "Yael Ada Part" and p["given_name"] == "Yael"
    # A call with only a middle name gets the same error as today.
    assert code_of(conn, family_bot, middle_name="Alone") == "invalid_input"
    # A call that gives the name and the parts keeps the name.
    out = service.set_person(conn, family_bot, name="Yael Part", family_name="Part")
    assert out["created"] and out["person"]["name"] == "Yael Part"
    assert out["person"]["family_name"] == "Part"


def test_the_parts_do_not_rename_an_existing_person(conn, scope_of):
    family_bot = scope_of("family-bot")
    # A change of a part on an existing person keeps the name (the plan, part B: the
    # name from the parts is for a new person only).
    pid = service.set_person(conn, family_bot, name="Dina Levi")["person"]["id"]
    out = service.set_person(conn, family_bot, person_id=pid, family_name="Levi")
    assert out["changed"] == ["family_name"]
    assert out["person"]["name"] == "Dina Levi" and out["person"]["family_name"] == "Levi"
    out = service.set_person(conn, family_bot, person_id=pid, given_name="Dina")
    assert out["changed"] == ["given_name"]
    assert out["person"]["name"] == "Dina Levi" and out["person"]["given_name"] == "Dina"
