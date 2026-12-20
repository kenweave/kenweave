"""The kind of a key and the person of a key.

See docs/plans/done/key-kind-requester-plan.md, parts 1 and 2.

Part 1: the kind of a key. The rule that an agent key never opens an admin page lives
in the scope now (migration 0030, step 1 of the multi-user plan): the role lives on the
user, and a key of the kind agent keeps the role member, whatever the role of the user
is. The database holds the old rule as the check keys_agent_never_admin, and it stays as
it is. The migration 0026 gives the key of the owner the kind person, and all other
existing keys the kind agent. The audit summary splits its lines by the kind of the key.

Part 2: the person of a key. The CLI sets it with `keys person <key> <person id>` and
clears it with `--clear`. Each change writes an audit row.
"""

import datetime as dt

import psycopg
import pytest

from kenweave import admin_cli, keys, service
from kenweave.errors import StoreError
from kenweave.migrate import migrate
from kenweave.scope import authenticate

from .conftest import ROOT, World, _fresh_database, _migrate_upto, set_db_settings

# The paid module of the folder ee (part 3 of the open-source release plan). The repo
# holds the folder, the public release does not. Skip only when the folder is absent;
# when it is present, the import is unguarded, so a broken import fails in the repo.
if (ROOT / "ee").is_dir():
    from kenweave_ee import audit_summary
else:
    audit_summary = None


def test_the_database_holds_the_rule_that_an_agent_never_gets_the_role_admin(tmp_path):
    url = _fresh_database("people_mig26_check")
    with psycopg.connect(url, row_factory=psycopg.rows.dict_row, autocommit=True) as conn:
        _migrate_upto(conn, tmp_path, 26)
        conn.execute(
            "INSERT INTO keys (name, key_hash, access, kind)"
            " VALUES ('owner', 'h-owner', 'read', 'person')"
        )
        # A person key may hold the role admin. The move to agent hits the check.
        conn.execute("UPDATE keys SET role = 'admin' WHERE name = 'owner'")
        with pytest.raises(psycopg.IntegrityError):
            conn.execute("UPDATE keys SET kind = 'agent' WHERE name = 'owner'")
        conn.execute("UPDATE keys SET role = 'member' WHERE name = 'owner'")
        conn.execute("UPDATE keys SET kind = 'agent' WHERE name = 'owner'")
        # The other way: an agent key cannot take the role admin.
        with pytest.raises(psycopg.IntegrityError):
            conn.execute("UPDATE keys SET role = 'admin' WHERE name = 'owner'")
        # A kind that is not person or agent does not get in.
        with pytest.raises(psycopg.IntegrityError):
            conn.execute("UPDATE keys SET kind = 'bot' WHERE name = 'owner'")


# --- part 1: the kind of a key -------------------------------------------------------------


def test_add_key_takes_the_kind_and_the_default_is_agent(conn):
    keys.add_label(conn, "friends")
    key = keys.add_key(conn, "bot", "read", ["friends"], [])
    row = next(k for k in keys.list_keys(conn) if k["name"] == "bot")
    assert row["kind"] == "agent"
    assert authenticate(conn, key) is not None
    with pytest.raises(StoreError, match="person or agent"):
        keys.add_key(conn, "bad", "read", ["friends"], [], None, "bot")


def test_an_agent_key_of_an_admin_user_keeps_the_role_member(conn):
    # Part 1 of the plan lives in the scope now (migration 0030): the role of the
    # user is admin, but a key of the kind agent never opens an admin page. The key
    # of the kind person takes the role of its user.
    from kenweave import users

    user_id = users.add_user(conn, "boss", role="admin")
    keys.add_label(conn, "friends", user_id)
    agent_key = keys.add_key(conn, "bot", "read", ["friends"], [], None, "agent", user_id)
    person_key = keys.add_key(conn, "owner", "read", ["friends"], [], None, "person", user_id)
    scope = authenticate(conn, agent_key)
    assert scope is not None and scope.role == "member" and scope.user_id == user_id
    scope = authenticate(conn, person_key)
    assert scope is not None and scope.role == "admin" and scope.user_id == user_id


def test_the_kind_change_leaves_the_role_of_the_user(conn):
    # The role lives on the user (migration 0030): the kind of a key changes the role
    # of its scope only. `keys role` is gone; `users role` takes its place.
    from kenweave import users

    user_id = users.add_user(conn, "boss", role="admin")
    keys.add_label(conn, "friends", user_id)
    key = keys.add_key(conn, "tess", "read", ["friends"], [], None, "person", user_id)
    scope = authenticate(conn, key)
    assert scope is not None and scope.role == "admin"
    keys.set_key_kind(conn, "tess", "agent", user_id)
    scope = authenticate(conn, key)
    assert scope is not None and scope.role == "member"
    keys.set_key_kind(conn, "tess", "person", user_id)
    scope = authenticate(conn, key)
    assert scope is not None and scope.role == "admin"
    # The role of the user changes with `users role`, and the keys follow it. The
    # store keeps one active admin: a second admin makes the demotion valid.
    users.add_user(conn, "second", role="admin")
    users.set_user_role(conn, "boss", "member")
    scope = authenticate(conn, key)
    assert scope is not None and scope.role == "member"


def test_set_key_kind_changes_the_kind(conn):
    keys.add_label(conn, "friends")
    keys.add_key(conn, "tess", "read", ["friends"], [], None, "person")
    keys.set_key_kind(conn, "tess", "agent")
    row = next(k for k in keys.list_keys(conn) if k["name"] == "tess")
    assert row["kind"] == "agent"
    keys.set_key_kind(conn, "tess", "person")
    row = next(k for k in keys.list_keys(conn) if k["name"] == "tess")
    assert row["kind"] == "person"
    with pytest.raises(StoreError, match="person or agent"):
        keys.set_key_kind(conn, "tess", "bot")
    with pytest.raises(StoreError, match="No key named"):
        keys.set_key_kind(conn, "nope", "agent")


def test_the_cli_rejects_the_mistakes_of_part_1(conn, capsys):
    keys.add_label(conn, "friends")
    # The parser holds the closed list of the kinds; the store holds the rest: an
    # unknown label fails with a clear error, and the key stays.
    args = admin_cli.build_parser().parse_args(
        ["keys", "add", "--name", "owner", "--access", "read", "--labels", "nope"],
    )
    with pytest.raises(StoreError, match="does not exist"):
        admin_cli._dispatch(conn, args)
    args = admin_cli.build_parser().parse_args(
        ["keys", "add", "--name", "owner", "--access", "read", "--labels", "friends",
         "--kind", "person"],
    )  # fmt: skip
    assert admin_cli._dispatch(conn, args) == 0
    assert capsys.readouterr().out.startswith("ps_")
    # The role lives on the user now (migration 0030): `keys role` is gone, and
    # `users role` takes its place. The kind of the key changes without a role gate.
    from kenweave import users

    users.add_user(conn, "tess")
    args = admin_cli.build_parser().parse_args(["users", "role", "tess", "admin"])
    assert admin_cli._dispatch(conn, args) == 0
    args = admin_cli.build_parser().parse_args(
        ["keys", "kind", "--name", "owner", "--kind", "agent"]
    )
    assert admin_cli._dispatch(conn, args) == 0
    row = next(k for k in keys.list_keys(conn) if k["name"] == "owner")
    assert row["kind"] == "agent"


# --- part 2: the person of a key ------------------------------------------------------------


def _person(conn, name):
    row = conn.execute(
        "INSERT INTO entities (type, display_name) VALUES ('person', %s) RETURNING id", (name,)
    ).fetchone()
    return str(row["id"])


def test_set_key_person_sets_and_clears_the_person(conn):
    keys.add_label(conn, "friends")
    keys.add_key(conn, "otto", "write", ["friends"], [], "friends")
    noa = _person(conn, "Noa Vos")
    key_id, old, new = keys.set_key_person(conn, "otto", noa)
    assert old is None and new == "Noa Vos"
    row = next(k for k in keys.list_keys(conn) if k["name"] == "otto")
    assert row["person"] == "Noa Vos" and str(row["person_id"]) == noa
    key_id2, old2, new2 = keys.set_key_person(conn, "otto", None)
    assert key_id2 == key_id and old2 == "Noa Vos" and new2 is None
    row = next(k for k in keys.list_keys(conn) if k["name"] == "otto")
    assert row["person"] is None and row["person_id"] is None
    # A person that is no person, a value that is no ID, and a key that is no key.
    with pytest.raises(StoreError, match="not an ID"):
        keys.set_key_person(conn, "otto", "noa")
    with pytest.raises(StoreError, match="No person"):
        keys.set_key_person(conn, "otto", "00000000-0000-0000-0000-000000000000")
    with pytest.raises(StoreError, match="No key named"):
        keys.set_key_person(conn, "nope", noa)
    # A place is not a person: the store does not guess.
    hall = conn.execute(
        "INSERT INTO entities (type, display_name) VALUES ('place', 'Gym Hall') RETURNING id"
    ).fetchone()["id"]
    with pytest.raises(StoreError, match="No person"):
        keys.set_key_person(conn, "otto", str(hall))


def test_the_cli_person_command_writes_an_audit_row(monkeypatch, capsys):
    url = _fresh_database("people_cli_person")
    with psycopg.connect(url, row_factory=psycopg.rows.dict_row, autocommit=True) as conn:
        migrate(conn)
        # The keys belong to a user (migration 0030).
        from kenweave import users

        users.add_user(conn, "owner")
        keys.add_label(conn, "family")
        keys.add_key(conn, "network-bot", "read", ["family"], [])
        noa = str(
            conn.execute(
                "INSERT INTO entities (type, display_name)"
                " VALUES ('person', 'Noa Vos') RETURNING id"
            ).fetchone()["id"]
        )
    set_db_settings(monkeypatch, World(url, {}))

    def run(*argv: str) -> tuple[int, str, str]:
        code = admin_cli.run(list(argv))
        out = capsys.readouterr()
        return code, out.out, out.err

    # Neither an ID nor --clear: the command says what it needs.
    code, _, err = run("keys", "person", "network-bot")
    assert code == 2 and "--clear" in err
    # The ID that is no ID, and the key that is no key.
    code, _, err = run("keys", "person", "network-bot", "noa")
    assert code == 1 and "not an ID" in err
    code, _, err = run("keys", "person", "nope", noa)
    assert code == 1 and "No key named" in err
    # The set and the clear, and the audit row of each.
    code, out, _ = run("keys", "person", "network-bot", noa)
    assert code == 0 and "Noa Vos" in out
    with psycopg.connect(url, row_factory=psycopg.rows.dict_row, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT old_values, new_values FROM audit_log WHERE tool = 'set_key_person'"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["old_values"] == {"name": "network-bot", "person": None}
    assert rows[0]["new_values"] == {"person": "Noa Vos"}
    code, out, _ = run("keys", "person", "network-bot", "--clear")
    assert code == 0 and "cleared" in out
    with psycopg.connect(url, row_factory=psycopg.rows.dict_row, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT old_values, new_values FROM audit_log WHERE tool = 'set_key_person' ORDER BY at"
        ).fetchall()
    assert len(rows) == 2
    assert rows[1]["old_values"] == {"name": "network-bot", "person": "Noa Vos"}
    assert rows[1]["new_values"] == {"person": None}


# --- the audit summary: the split by kind ---------------------------------------------------


def test_the_audit_summary_splits_the_lines_by_the_kind_of_the_key(conn):
    keys.add_label(conn, "kind-split")
    agent_key = keys.add_key(conn, "kind-agent", "write", ["kind-split"], [], "kind-split", "agent")
    person_key = keys.add_key(
        conn, "kind-person", "write", ["kind-split"], [], "kind-split", "person"
    )
    a = authenticate(conn, agent_key)
    p = authenticate(conn, person_key)
    assert a is not None and p is not None
    service.create_person(conn, a, "Agent made")
    service.create_person(conn, p, "Person made")
    # The split of the audit summary is in the paid ee/ folder.
    if audit_summary is None:
        pytest.skip("the audit summary is in the paid ee/ folder, which this build does not hold")
    _, zone = audit_summary.display_zone()
    day = audit_summary.zone_day(dt.datetime.now(dt.UTC), zone)
    lines = audit_summary.summary_lines(conn, None, days=1)
    agent_lines = [line for line in lines if line["key"] == "kind-agent" and line["date"] == day]
    person_lines = [line for line in lines if line["key"] == "kind-person" and line["date"] == day]
    assert len(agent_lines) == 1 and agent_lines[0]["kind"] == "agent"
    assert len(person_lines) == 1 and person_lines[0]["kind"] == "person"
    # A line of one kind holds no row of the other.
    assert agent_lines[0]["count"] == 1 and person_lines[0]["count"] == 1


def test_the_cli_audit_summary_shows_the_kind_of_the_key(monkeypatch, capsys):
    url = _fresh_database("people_cli_kind_audit")
    with psycopg.connect(url, row_factory=psycopg.rows.dict_row, autocommit=True) as conn:
        migrate(conn)
        # The keys belong to a user (migration 0030).
        from kenweave import users

        users.add_user(conn, "owner")
        keys.add_label(conn, "kind-cli")
        agent_key = keys.add_key(conn, "kind-agent-cli", "write", ["kind-cli"], [], "kind-cli")
        person_key = keys.add_key(
            conn, "kind-person-cli", "write", ["kind-cli"], [], "kind-cli", "person"
        )
        a = authenticate(conn, agent_key)
        p = authenticate(conn, person_key)
        assert a is not None and p is not None
        service.create_person(conn, a, "Cli agent made")
        service.create_person(conn, p, "Cli person made")
    # The CLI audit commands are in the paid ee/ folder.
    if audit_summary is None:
        pytest.skip("the audit summary is in the paid ee/ folder, which this build does not hold")
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    set_db_settings(monkeypatch, World(url, {}))
    code = admin_cli.run(["audit", "summary", "--days", "1"])
    out = capsys.readouterr().out
    assert code == 0

    # The two keys of the day sit in their own lines, with their kind. The user of the
    # key sits between the key and the kind (step 3), so the test reads the fields.
    def _lines_with(key_name, kind):
        found = []
        for line in out.splitlines():
            fields = line.split("\t")
            if len(fields) >= 4 and fields[1] == key_name and fields[3] == kind:
                found.append(line)
        return found

    agent_lines = _lines_with("kind-agent-cli", "agent")
    person_lines = _lines_with("kind-person-cli", "person")
    assert agent_lines and person_lines
    # The rows of one line are the rows of the key, as before the split.
    day = dt.datetime.now(dt.UTC).date().isoformat()
    code = admin_cli.run(["audit", "rows", "--day", day, "--key", "kind-agent-cli"])
    assert code == 0
    assert "Cli agent made" in capsys.readouterr().out
