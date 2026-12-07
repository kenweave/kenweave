"""The key command: make, list, disable and grant."""

import psycopg
import pytest
from psycopg.rows import dict_row

from kenweave import admin_cli, keys, vocabulary
from kenweave.errors import StoreError
from kenweave.scope import FIELD_GROUPS, authenticate, hash_key


def test_add_key_returns_a_working_key_and_stores_only_the_hash(conn):
    keys.add_label(conn, "friends")
    key = keys.add_key(conn, "owner", "write", ["friends"], ["all"], "friends")
    assert key.startswith("ps_")
    scope = authenticate(conn, key)
    assert scope is not None
    assert scope.can_write and scope.fields == FIELD_GROUPS
    # The role is member by default.
    assert scope.role == "member"
    stored = conn.execute("SELECT key_hash FROM keys WHERE name = 'owner'").fetchone()
    assert stored["key_hash"] == hash_key(key)
    assert key not in str(conn.execute("SELECT * FROM keys WHERE name = 'owner'").fetchall())


def test_add_key_takes_a_role(conn):
    keys.add_label(conn, "friends")
    key = keys.add_key(conn, "boss", "read", ["friends"], [], None, "admin", "person")
    scope = authenticate(conn, key)
    assert scope is not None and scope.role == "admin"
    with pytest.raises(StoreError, match="member or admin"):
        keys.add_key(conn, "bad", "read", ["friends"], [], None, "boss")


def test_set_key_role_changes_the_role_at_once(conn):
    keys.add_label(conn, "friends")
    key = keys.add_key(conn, "owner", "read", ["friends"], [], None, "member", "person")
    scope = authenticate(conn, key)
    assert scope is not None and scope.role == "member"
    keys.set_key_role(conn, "owner", "admin")
    scope = authenticate(conn, key)
    assert scope is not None and scope.role == "admin"
    # The role is a check column: an unknown role is an error, and no key is an error.
    with pytest.raises(StoreError, match="member or admin"):
        keys.set_key_role(conn, "owner", "boss")
    with pytest.raises(StoreError, match="No key named"):
        keys.set_key_role(conn, "nope", "admin")


def test_each_key_is_different(conn):
    keys.add_label(conn, "friends")
    a = keys.add_key(conn, "a", "read", ["friends"], [])
    b = keys.add_key(conn, "b", "read", ["friends"], [])
    assert a != b


def test_write_key_needs_a_default_label(conn):
    keys.add_label(conn, "friends")
    with pytest.raises(StoreError, match="default label"):
        keys.add_key(conn, "w", "write", ["friends"], [])


def test_default_label_must_be_one_of_the_labels(conn):
    keys.add_label(conn, "friends")
    keys.add_label(conn, "gym")
    with pytest.raises(StoreError, match="one of the labels"):
        keys.add_key(conn, "w", "write", ["friends"], [], "gym")


def test_unknown_label_field_and_duplicate_name_are_refused(conn):
    keys.add_label(conn, "friends")
    with pytest.raises(StoreError, match="does not exist"):
        keys.add_key(conn, "w", "read", ["nope"], [])
    with pytest.raises(StoreError, match="Unknown field"):
        keys.add_key(conn, "w", "read", ["friends"], ["secrets"])
    keys.add_key(conn, "w", "read", ["friends"], [])
    with pytest.raises(StoreError, match="exists"):
        keys.add_key(conn, "w", "read", ["friends"], [])


def test_all_labels_means_every_label_now(conn):
    keys.add_label(conn, "friends")
    keys.add_key(conn, "wide", "read", ["all"], [])
    row = next(k for k in keys.list_keys(conn) if k["name"] == "wide")
    assert set(row["labels"]) == set(keys.list_labels(conn))


def test_grant_adds_a_label_made_later(conn):
    keys.add_label(conn, "friends")
    key = keys.add_key(conn, "owner", "write", ["friends"], [], "friends")
    keys.add_label(conn, "later")
    keys.grant_labels(conn, "owner", ["later"])
    keys.grant_labels(conn, "owner", ["later"])
    scope = authenticate(conn, key)
    assert scope is not None and len(scope.label_ids) == 2


def test_disable_stops_the_key(conn):
    keys.add_label(conn, "friends")
    key = keys.add_key(conn, "owner", "read", ["friends"], [])
    keys.disable_key(conn, "owner")
    assert authenticate(conn, key) is None
    with pytest.raises(StoreError):
        keys.disable_key(conn, "missing")


def test_list_shows_no_key_and_no_hash(conn):
    keys.add_label(conn, "friends")
    key = keys.add_key(conn, "owner", "read", ["friends"], [])
    text = str(keys.list_keys(conn))
    assert key not in text and hash_key(key) not in text
    assert "owner" in text


def test_label_names_are_unique_and_not_empty(conn):
    keys.add_label(conn, "friends")
    with pytest.raises(StoreError):
        keys.add_label(conn, "friends")
    with pytest.raises(StoreError):
        keys.add_label(conn, "  ")


def test_cli_prints_the_key_on_stdout_only(conn, capsys):
    keys.add_label(conn, "friends")
    args = admin_cli.build_parser().parse_args(
        ["keys", "add", "--name", "cli", "--access", "read", "--labels", "friends"]
    )
    assert admin_cli._dispatch(conn, args) == 0
    out = capsys.readouterr()
    assert out.out.strip().startswith("ps_")
    assert "ps_" not in out.err


def test_the_command_end_to_end(monkeypatch, capsys):
    """Run the real entry point against a database of its own. It commits its writes."""
    from .conftest import World, _fresh_database, set_db_settings

    set_db_settings(monkeypatch, World(_fresh_database("people_cli_test"), {}))

    def run(*argv: str) -> tuple[int, str, str]:
        code = admin_cli.run(list(argv))
        out = capsys.readouterr()
        return code, out.out, out.err

    assert run("labels", "add", "family")[0] == 0
    code, out, err = run(
        "keys", "add", "--name", "owner", "--access", "write", "--labels", "all",
        "--fields", "all", "--default-label", "family", "--kind", "person",
    )  # fmt: skip
    assert code == 0 and out.strip().startswith("ps_") and "ps_" not in err
    key = out.strip()
    code, out, _ = run("keys", "list")
    assert "owner\twrite\tmember\tperson\tactive" in out and key not in out
    code, out, _ = run(
        "keys", "add", "--name", "ada", "--access", "read", "--labels", "family",
        "--role", "admin", "--kind", "person",
    )  # fmt: skip
    assert code == 0
    code, out, _ = run("keys", "list")
    assert "ada\tread\tadmin\tperson\tactive" in out
    # A key of the kind agent (the default) cannot get the role admin.
    code, _, err = run(
        "keys", "add", "--name", "bot", "--access", "read", "--labels", "family", "--role", "admin",
    )  # fmt: skip
    assert code == 1 and "kind agent" in err
    code, out, _ = run("keys", "role", "--name", "owner", "--role", "admin")
    assert code == 0 and "role admin" in out
    code, out, _ = run("keys", "list")
    assert "owner\twrite\tadmin\tperson\tactive" in out
    code, _, err = run("keys", "role", "--name", "nope", "--role", "admin")
    assert code == 1 and "No key named" in err
    code, _, err = run("keys", "add", "--name", "bad", "--access", "write", "--labels", "family")
    assert code == 1 and "default label" in err
    assert run("keys", "disable", "--name", "owner")[0] == 0
    assert "disabled" in run("keys", "list")[1]
    assert run("labels", "list")[1].strip() == "family"


def test_the_misses_commands(monkeypatch, capsys):
    from kenweave.migrate import migrate

    from .conftest import World, _fresh_database, set_db_settings

    # A database of its own, because the commands commit.
    url = _fresh_database("people_misses_cli_test")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        keys.add_label(conn, "friends")
        keys.add_key(conn, "owner", "read", ["friends"], [])
        key = conn.execute("SELECT id FROM keys").fetchone()["id"]
        conn.execute(
            "INSERT INTO search_misses (key_id, tool, query)"
            " VALUES (%s, 'find_person', 'Cli Miss')",
            (key,),
        )
        conn.commit()
    set_db_settings(monkeypatch, World(url, {}))
    assert admin_cli.run(["misses", "list", "--days", "1"]) == 0
    assert "cli miss" in capsys.readouterr().out
    assert admin_cli.run(["misses", "prune", "--days", "30"]) == 0
    assert "0 misses deleted" in capsys.readouterr().out
    assert admin_cli.run(["misses", "prune", "--days", "0"]) == 0
    assert "1 misses deleted" in capsys.readouterr().out


def _label_term(conn, code: str) -> str:
    """A term of the scheme `label` with the code and an English label, as the seed makes."""
    row = conn.execute(
        "INSERT INTO vocabulary_terms (scheme_id, code, definition)"
        " SELECT id, %s, 'A test label.' FROM vocabulary_schemes WHERE code = 'label'"
        " RETURNING id",
        (code,),
    ).fetchone()
    conn.execute(
        "INSERT INTO vocabulary_term_labels (term_id, language, label, kind)"
        " VALUES (%s, 'en', %s, 'preferred'), (%s, 'nl', 'buurt', 'preferred')",
        (row["id"], code, row["id"]),
    )
    return str(row["id"])


def test_rename_keeps_the_people_the_keys_and_the_vocabulary_term(conn):
    label_id = keys.add_label(conn, "around")
    key = keys.add_key(conn, "renamer", "read", ["around"], [])
    person = conn.execute(
        "INSERT INTO entities (type, display_name) VALUES ('person', 'Noa Vos') RETURNING id"
    ).fetchone()["id"]
    conn.execute(
        "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)", (person, label_id)
    )
    term_id = _label_term(conn, "around")

    keys.rename_label(conn, "around", "family-circle")

    assert "family-circle" in keys.list_labels(conn) and "around" not in keys.list_labels(conn)
    scope = authenticate(conn, key)
    assert scope is not None and scope.label_ids == (label_id,)
    row = next(r for r in keys.list_keys(conn) if r["name"] == "renamer")
    assert row["labels"] == ["family-circle"]
    linked = conn.execute(
        "SELECT label_id FROM entity_labels WHERE entity_id = %s", (person,)
    ).fetchone()
    assert str(linked["label_id"]) == label_id
    term = conn.execute("SELECT code FROM vocabulary_terms WHERE id = %s", (term_id,)).fetchone()
    assert term["code"] == "family-circle"
    labels = conn.execute(
        "SELECT language, label FROM vocabulary_term_labels WHERE term_id = %s ORDER BY language",
        (term_id,),
    ).fetchall()
    # The English label follows the name. The Dutch label stays for the Vocabulary page.
    assert [(r["language"], r["label"]) for r in labels] == [
        ("en", "family-circle"),
        ("nl", "buurt"),
    ]
    assert vocabulary._visible_label_codes(conn, scope) == {"family-circle"}


def test_rename_without_a_vocabulary_term_works(conn):
    keys.add_label(conn, "plain")
    keys.rename_label(conn, "plain", "  plain-two  ")
    assert "plain-two" in keys.list_labels(conn)


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("missing", "anything", "does not exist"),
        ("first", "second", "exists"),
        ("first", "  ", "empty"),
        ("first", "taken-word", "vocabulary has a word"),
    ],
)
def test_rename_refuses_and_changes_nothing(conn, old, new, message):
    keys.add_label(conn, "first")
    keys.add_label(conn, "second")
    _label_term(conn, "taken-word")
    before = keys.list_labels(conn)
    with pytest.raises(StoreError, match=message):
        keys.rename_label(conn, old, new)
    assert keys.list_labels(conn) == before


def test_cli_renames_a_label(conn, capsys):
    keys.add_label(conn, "household-test")
    args = admin_cli.build_parser().parse_args(
        ["labels", "rename", "--from", "household-test", "--to", "circle-test"]
    )
    assert admin_cli._dispatch(conn, args) == 0
    assert "is now 'circle-test'" in capsys.readouterr().out
    assert "circle-test" in keys.list_labels(conn)


# --- the new commands of the admin pages plan (docs/plans/admin-pages-plan.md) -------------


def _entity(conn, type_, name):
    row = conn.execute(
        "INSERT INTO entities (type, display_name) VALUES (%s, %s) RETURNING id", (type_, name)
    ).fetchone()
    return str(row["id"])


def _label_id(conn, name):
    row = conn.execute(
        "SELECT id FROM entities WHERE type = 'label' AND display_name = %s", (name,)
    ).fetchone()
    return str(row["id"])


def test_label_entities_lists_the_entities_of_a_label(conn):
    keys.add_label(conn, "friends")
    keys.add_label(conn, "gym")
    sam = _entity(conn, "person", "Sam Deen")
    tia = _entity(conn, "person", "Tia Fenn")
    hall = _entity(conn, "place", "Gym Hall")  # a household is a place
    friends = _label_id(conn, "friends")
    gym = _label_id(conn, "gym")
    conn.execute("INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)", (sam, friends))
    conn.execute("INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)", (tia, friends))
    conn.execute("INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)", (hall, friends))
    conn.execute("INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)", (tia, gym))
    rows = keys.label_entities(conn, "friends")
    assert {r["id"] for r in rows} == {sam, tia, hall}
    by_id = {r["id"]: r for r in rows}
    assert by_id[sam]["type"] == "person" and by_id[sam]["labels"] == ["friends"]
    assert by_id[tia]["labels"] == ["friends", "gym"]
    assert by_id[hall]["type"] == "place"


def test_label_entities_refuses_an_unknown_label(conn):
    with pytest.raises(StoreError, match="does not exist"):
        keys.label_entities(conn, "nope")


def test_keys_enable_makes_a_disabled_key_active_at_once(conn):
    keys.add_label(conn, "friends")
    key = keys.add_key(conn, "sam", "read", ["friends"], [])
    keys.disable_key(conn, "sam")
    assert authenticate(conn, key) is None
    keys.enable_key(conn, "sam")
    assert authenticate(conn, key) is not None
    # A call on an active key changes nothing.
    keys.enable_key(conn, "sam")
    assert authenticate(conn, key) is not None


def test_keys_enable_refuses_an_unknown_key(conn):
    with pytest.raises(StoreError, match="No key named"):
        keys.enable_key(conn, "nope")


def test_keys_revoke_removes_a_label_at_once(conn):
    keys.add_label(conn, "friends")
    keys.add_label(conn, "gym")
    key = keys.add_key(conn, "sam", "read", ["friends", "gym"], [])
    keys.revoke_labels(conn, "sam", ["gym"])
    row = next(k for k in keys.list_keys(conn) if k["name"] == "sam")
    assert row["labels"] == ["friends"]
    scope = authenticate(conn, key)
    assert scope is not None
    assert set(scope.label_ids) == {_label_id(conn, "friends")}


def test_keys_revoke_refuses_the_last_label_and_unknown_names(conn):
    keys.add_label(conn, "friends")
    keys.add_key(conn, "sam", "read", ["friends"], [])
    with pytest.raises(StoreError, match="no label"):
        keys.revoke_labels(conn, "sam", ["friends"])
    with pytest.raises(StoreError, match="No key named"):
        keys.revoke_labels(conn, "nope", ["friends"])
    with pytest.raises(StoreError, match="does not exist"):
        keys.revoke_labels(conn, "sam", ["gym"])


def test_keys_revoke_refuses_the_default_label(conn):
    keys.add_label(conn, "friends")
    keys.add_label(conn, "gym")
    keys.add_label(conn, "sailing")
    keys.add_key(conn, "sam", "write", ["friends", "gym", "sailing"], [], "friends")
    with pytest.raises(StoreError, match="default label"):
        keys.revoke_labels(conn, "sam", ["friends"])
    # The other labels of the key stay revocable.
    keys.revoke_labels(conn, "sam", ["gym"])
    row = next(k for k in keys.list_keys(conn) if k["name"] == "sam")
    assert row["labels"] == ["friends", "sailing"]
    # The check is gone once the default is another label of the key.
    sailing = _label_id(conn, "sailing")
    conn.execute("UPDATE keys SET default_label_id = %s WHERE name = 'sam'", (sailing,))
    keys.revoke_labels(conn, "sam", ["friends"])
    row = next(k for k in keys.list_keys(conn) if k["name"] == "sam")
    assert row["labels"] == ["sailing"]


def test_keys_default_sets_a_label_the_key_holds(conn):
    keys.add_label(conn, "friends")
    keys.add_label(conn, "gym")
    keys.add_key(conn, "sam", "write", ["friends", "gym"], [], "friends")
    keys.set_default_label(conn, "sam", "gym")
    row = next(k for k in keys.list_keys(conn) if k["name"] == "sam")
    assert row["default_label"] == "gym"
    # The key without a default label may hold one now, and a write key may not.
    keys.add_key(conn, "ria", "read", ["friends", "gym"], [])
    keys.set_default_label(conn, "ria", "friends")
    row = next(k for k in keys.list_keys(conn) if k["name"] == "ria")
    assert row["default_label"] == "friends"
    # The unknown key and the unknown label are errors.
    with pytest.raises(StoreError, match="No key named"):
        keys.set_default_label(conn, "nope", "friends")
    with pytest.raises(StoreError, match="does not exist"):
        keys.set_default_label(conn, "sam", "nope")


def test_keys_default_refuses_a_label_the_key_does_not_hold(conn):
    keys.add_label(conn, "friends")
    keys.add_label(conn, "gym")
    keys.add_key(conn, "sam", "read", ["friends"], [])
    with pytest.raises(StoreError, match="does not hold the label"):
        keys.set_default_label(conn, "sam", "gym")


def test_keys_default_clear_leaves_no_default_on_a_key_that_reads(conn):
    keys.add_label(conn, "friends")
    keys.add_key(conn, "ria", "read", ["friends"], [])
    keys.clear_default_label(conn, "ria")
    row = next(k for k in keys.list_keys(conn) if k["name"] == "ria")
    assert row["default_label"] is None
    # A key that writes needs a default label, so the clear is refused.
    keys.add_key(conn, "sam", "write", ["friends"], [], "friends")
    with pytest.raises(StoreError, match="default label"):
        keys.clear_default_label(conn, "sam")
    with pytest.raises(StoreError, match="No key named"):
        keys.clear_default_label(conn, "nope")


def test_cli_keys_default_sets_and_clears_the_default_label(conn, capsys):
    keys.add_label(conn, "friends")
    keys.add_label(conn, "gym")
    keys.add_key(conn, "sam", "write", ["friends", "gym"], [], "friends")
    args = admin_cli.build_parser().parse_args(
        ["keys", "default", "--name", "sam", "--label", "gym"]
    )
    assert admin_cli._dispatch(conn, args) == 0
    assert "The default label of the key 'sam' is now 'gym'." in capsys.readouterr().out
    keys.add_key(conn, "ria", "read", ["friends"], [])
    args = admin_cli.build_parser().parse_args(["keys", "default", "--name", "ria", "--clear"])
    assert admin_cli._dispatch(conn, args) == 0
    assert "The key 'ria' has no default label." in capsys.readouterr().out
    # The two forms do not go together.
    args = admin_cli.build_parser().parse_args(
        ["keys", "default", "--name", "ria", "--label", "friends", "--clear"]
    )
    assert admin_cli._dispatch(conn, args) == 2


def test_keys_revoke_the_default_label_names_the_fix(conn):
    keys.add_label(conn, "friends")
    keys.add_label(conn, "gym")
    keys.add_key(conn, "sam", "write", ["friends", "gym"], [], "friends")
    with pytest.raises(StoreError, match="kenweave keys default"):
        keys.revoke_labels(conn, "sam", ["friends"])
    # Change the default label, and the revoke of the old default works.
    keys.set_default_label(conn, "sam", "gym")
    keys.revoke_labels(conn, "sam", ["friends"])
    row = next(k for k in keys.list_keys(conn) if k["name"] == "sam")
    assert row["labels"] == ["gym"]


def test_labels_set_replaces_the_label_list(conn):
    keys.add_label(conn, "friends")
    keys.add_label(conn, "gym")
    sam = _entity(conn, "person", "Sam Deen")
    conn.execute(
        "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
        (sam, _label_id(conn, "friends")),
    )
    keys.set_entity_labels(conn, sam, ["gym"])
    assert keys.label_entities(conn, "gym") == [
        {"type": "person", "id": sam, "name": "Sam Deen", "labels": ["gym"]}
    ]


def test_labels_set_refuses_an_empty_list_an_unknown_entity_and_an_unknown_label(conn):
    keys.add_label(conn, "friends")
    sam = _entity(conn, "person", "Sam Deen")
    with pytest.raises(StoreError, match="at least one label"):
        keys.set_entity_labels(conn, sam, [])
    with pytest.raises(StoreError, match="No entity"):
        keys.set_entity_labels(conn, "not-a-uuid", ["friends"])
    with pytest.raises(StoreError, match="No entity"):
        keys.set_entity_labels(conn, "00000000-0000-0000-0000-000000000000", ["friends"])
    with pytest.raises(StoreError, match="does not exist"):
        keys.set_entity_labels(conn, sam, ["gym"])


def test_cli_labels_entities_and_keys_enable_and_revoke_and_labels_set(conn, capsys):
    keys.add_label(conn, "friends")
    keys.add_label(conn, "gym")
    sam = _entity(conn, "person", "Sam Deen")
    conn.execute(
        "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
        (sam, _label_id(conn, "friends")),
    )
    args = admin_cli.build_parser().parse_args(["labels", "entities", "--name", "friends"])
    assert admin_cli._dispatch(conn, args) == 0
    out = capsys.readouterr().out
    assert "person" in out and sam in out and "Sam Deen" in out

    key = keys.add_key(conn, "sam", "read", ["friends", "gym"], [])
    keys.disable_key(conn, "sam")
    args = admin_cli.build_parser().parse_args(["keys", "enable", "--name", "sam"])
    assert admin_cli._dispatch(conn, args) == 0
    assert "active" in capsys.readouterr().out
    assert authenticate(conn, key) is not None

    args = admin_cli.build_parser().parse_args(
        ["keys", "revoke", "--name", "sam", "--labels", "gym"]
    )
    assert admin_cli._dispatch(conn, args) == 0
    row = next(k for k in keys.list_keys(conn) if k["name"] == "sam")
    assert row["labels"] == ["friends"]

    args = admin_cli.build_parser().parse_args(
        ["labels", "set", "--entity", sam, "--labels", "gym"]
    )
    assert admin_cli._dispatch(conn, args) == 0
    assert [r["id"] for r in keys.label_entities(conn, "gym")] == [sam]
