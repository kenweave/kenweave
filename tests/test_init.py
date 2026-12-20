"""The `kenweave init` command: the phases, the two files, and the refusal on a store
with data.

Part 2 of the open-source release plan: the command works in the order of install.sh.
Phase 1 runs before Postgres starts (it needs no database), and phase 2 after the
database answers. Phase 1 writes the .env with the settings that are not secret and
the .env.secrets with the mode 600 (the credential pair of the database). Phase 2
connects with the parts of the connection, never with a URL.
"""

import stat
import subprocess
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from kenweave import admin_cli, init_cmd
from kenweave.db import parts_to_conninfo
from kenweave.migrate import migrate
from kenweave.scope import authenticate

from .conftest import World, _fresh_database, set_db_settings


def _args(*argv: str):
    """One init namespace, through the real parser, so the wiring is tested too."""
    return admin_cli.build_parser().parse_args(["init", *argv])


def _write_env(folder: Path, conninfo: str) -> None:
    """The two files of the install, pointing at the database of the test."""
    val = conninfo_to_dict(conninfo)
    (folder / ".env").write_text(
        "KENWEAVE_DB_HOST=" + val["host"] + "\n"
        "KENWEAVE_DB_PORT=" + val["port"] + "\n"
        "KENWEAVE_DB_NAME=" + val["dbname"] + "\n"
    )
    secrets_text = "KENWEAVE_DB_USER=" + val["user"] + "\n"
    if "password" in val:
        secrets_text += "KENWEAVE_DB_PASSWORD=" + val["password"] + "\n"
    (folder / ".env.secrets").write_text(secrets_text)


def _keys_from_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text().splitlines():
        if line.startswith("#") or not line.strip():
            continue
        name, _, value = line.partition("  ")
        out[name.strip()] = value.strip()
    return out


def _labels_of(conn: psycopg.Connection, key_name: str) -> set[str]:
    """The labels the key holds, by name."""
    rows = conn.execute(
        "SELECT e.display_name AS name FROM keys k"
        " JOIN key_labels kl ON kl.key_id = k.id"
        " JOIN entities e ON e.id = kl.label_id AND e.type = 'label'"
        " WHERE k.name = %s",
        (key_name,),
    ).fetchall()
    return {row["name"] for row in rows}


def _default_label_of(conn: psycopg.Connection, key_name: str) -> str | None:
    """The default label of the key, by name. None when the key holds no default."""
    row = conn.execute(
        "SELECT e.display_name AS name FROM keys k"
        " LEFT JOIN entities e ON e.id = k.default_label_id AND e.type = 'label'"
        " WHERE k.name = %s",
        (key_name,),
    ).fetchone()
    return row["name"] if row and row["name"] is not None else None


@pytest.fixture()
def empty_db():
    """A fresh, migrated database for one test."""
    conninfo = _fresh_database("init_test")
    with psycopg.connect(conninfo) as conn:
        migrate(conn)
    return conninfo


def test_phase_one_writes_the_two_files(tmp_path, capsys):
    rc = init_cmd.execute(_args("--phase", "1", "--dir", str(tmp_path), "--yes"))
    assert rc == 0
    env_path = tmp_path / ".env"
    secrets_path = tmp_path / ".env.secrets"
    assert env_path.exists()
    assert secrets_path.exists()
    assert stat.S_IMODE(secrets_path.stat().st_mode) == 0o600
    values = init_cmd.read_env(secrets_path)
    assert values["POSTGRES_USER"] == "kenweave"
    assert values["KENWEAVE_DB_USER"] == "kenweave"
    assert len(values["POSTGRES_PASSWORD"]) >= 24
    # The credential pair: both names hold the same value.
    assert values["POSTGRES_PASSWORD"] == values["KENWEAVE_DB_PASSWORD"]
    # The settings that are not secret go to the other file, with the names of the
    # install Compose file.
    non_secret = init_cmd.read_env(env_path)
    assert non_secret["KENWEAVE_DB_HOST"] == "db"
    assert non_secret["KENWEAVE_DB_PORT"] == "5432"
    assert non_secret["KENWEAVE_DB_NAME"] == "kenweave"
    # The password never goes into the file that is not secret.
    assert values["POSTGRES_PASSWORD"] not in env_path.read_text()
    # The paths go to the output, never the password.
    out = capsys.readouterr()
    assert str(env_path) in out.out
    assert str(secrets_path) in out.out
    assert values["POSTGRES_PASSWORD"] not in out.out
    assert values["POSTGRES_PASSWORD"] not in out.err


def test_phase_one_passwords_are_random(tmp_path):
    one = tmp_path / "a"
    two = tmp_path / "b"
    one.mkdir()
    two.mkdir()
    assert init_cmd.execute(_args("--phase", "1", "--dir", str(one), "--yes")) == 0
    assert init_cmd.execute(_args("--phase", "1", "--dir", str(two), "--yes")) == 0
    assert (
        init_cmd.read_env(one / ".env.secrets")["POSTGRES_PASSWORD"]
        != init_cmd.read_env(two / ".env.secrets")["POSTGRES_PASSWORD"]
    )


def test_phase_one_works_without_a_home(tmp_path, monkeypatch):
    # The install runs init as the user of the machine: a uid that has no entry in
    # /etc/passwd and no HOME. Phase 1 must not read HOME or the user name.
    monkeypatch.delenv("HOME", raising=False)
    rc = init_cmd.execute(_args("--phase", "1", "--dir", str(tmp_path), "--yes"))
    assert rc == 0
    assert (tmp_path / ".env").exists()
    assert (tmp_path / ".env.secrets").exists()


def test_phase_one_refuses_over_an_existing_env(tmp_path, capsys):
    rc = init_cmd.execute(_args("--phase", "1", "--dir", str(tmp_path), "--yes"))
    assert rc == 0
    before = (tmp_path / ".env").read_text()
    before_secrets = (tmp_path / ".env.secrets").read_text()
    rc = init_cmd.execute(_args("--phase", "1", "--dir", str(tmp_path), "--yes"))
    assert rc == 1
    out = capsys.readouterr()
    assert "exists" in out.err
    assert (tmp_path / ".env").read_text() == before
    assert (tmp_path / ".env.secrets").read_text() == before_secrets
    # With --force the settings stay, because the password of a running database stays.
    assert init_cmd.execute(_args("--phase", "1", "--dir", str(tmp_path), "--yes", "--force")) == 0
    assert (tmp_path / ".env").read_text() == before
    assert (tmp_path / ".env.secrets").read_text() == before_secrets


def test_phase_one_takes_the_empty_files_of_the_install(tmp_path):
    # The install script makes the secret file empty before phase 1, because the
    # Compose file lists it for every service. Phase 1 fills the empty files.
    (tmp_path / ".env.secrets").write_text("")
    rc = init_cmd.execute(_args("--phase", "1", "--dir", str(tmp_path), "--yes"))
    assert rc == 0
    assert len(init_cmd.read_env(tmp_path / ".env.secrets")) == 4


def test_init_is_dispatched_without_a_database(tmp_path):
    # Phase 1 must not open the connection of the other admin commands.
    rc = admin_cli.run(["init", "--phase", "1", "--dir", str(tmp_path), "--yes"])
    assert rc == 0
    assert (tmp_path / ".env").exists()
    assert (tmp_path / ".env.secrets").exists()


def test_phase_two_makes_the_keys_and_files(tmp_path, capsys, empty_db):
    _write_env(tmp_path, empty_db)
    rc = init_cmd.execute(
        _args(
            "--phase",
            "2",
            "--dir",
            str(tmp_path),
            "--yes",
            "--owner-name",
            "owner",
            "--bots",
            "family",
        )
    )
    assert rc == 0
    keys_path = tmp_path / "keys.txt"
    assert keys_path.exists()
    assert stat.S_IMODE(keys_path.stat().st_mode) == 0o600
    made = _keys_from_file(keys_path)
    # Step 2: no web app key in the file. The first user holds a hidden web key.
    assert set(made) == {"family-bot"}
    with psycopg.connect(empty_db, row_factory=dict_row) as conn:
        user = conn.execute("SELECT id, role FROM users WHERE login_name = 'owner'").fetchone()
        assert user is not None and user["role"] == "admin"
        web = conn.execute(
            "SELECT kind, access FROM keys WHERE user_id = %s AND is_web_key",
            (user["id"],),
        ).fetchone()
        assert web is not None and web["kind"] == "person" and web["access"] == "write"
        assert _labels_of(conn, "web") == {"family"}
        assert _default_label_of(conn, "web") == "family"
        bot_scope = authenticate(conn, made["family-bot"])
        assert bot_scope is not None
        assert bot_scope.role == "member" and bot_scope.kind == "agent"
        assert _labels_of(conn, "family-bot") == {"family"}
        assert _default_label_of(conn, "family-bot") == "family"
        label = conn.execute(
            "SELECT id FROM entities WHERE type = 'label' AND display_name = 'family'"
        ).fetchone()
        assert label is not None
        assert str(label["id"]) in bot_scope.label_ids
    # The secret file holds no web app key any more, and the key values stay out
    # of the log.
    secrets = init_cmd.read_env(tmp_path / ".env.secrets")
    assert "KENWEAVE_UI_KEY" not in secrets
    out = capsys.readouterr()
    for value in made.values():
        assert value not in out.out
        assert value not in out.err
    assert str(keys_path) in out.out
    # The one-time link prints one time (part 3): the link is the secret of the
    # first password, and the store sends no mail.
    assert "One-time link" in out.out and "/link/" in out.out


def test_phase_two_bots_network_makes_the_network_key(tmp_path, empty_db):
    # --bots network: the label work, the key network-bot with the default label
    # work, and the web key of the first user with the label work and the default
    # label work.
    _write_env(tmp_path, empty_db)
    rc = init_cmd.execute(
        _args("--phase", "2", "--dir", str(tmp_path), "--yes", "--bots", "network")
    )
    assert rc == 0
    made = _keys_from_file(tmp_path / "keys.txt")
    assert set(made) == {"network-bot"}
    with psycopg.connect(empty_db, row_factory=dict_row) as conn:
        assert _labels_of(conn, "network-bot") == {"work"}
        assert _default_label_of(conn, "network-bot") == "work"
        assert _labels_of(conn, "web") == {"work"}
        assert _default_label_of(conn, "web") == "work"
        assert authenticate(conn, made["network-bot"]) is not None


def test_phase_two_bots_both_is_the_default(tmp_path, empty_db):
    # Without --bots the default is both. The web key of the first user gets every
    # label that init made, and its default label is family. Each bot key holds its
    # label only.
    _write_env(tmp_path, empty_db)
    rc = init_cmd.execute(_args("--phase", "2", "--dir", str(tmp_path), "--yes"))
    assert rc == 0
    made = _keys_from_file(tmp_path / "keys.txt")
    # One line per key that init made.
    assert set(made) == {"family-bot", "network-bot"}
    with psycopg.connect(empty_db, row_factory=dict_row) as conn:
        assert _labels_of(conn, "web") == {"family", "work"}
        assert _default_label_of(conn, "web") == "family"
        assert _labels_of(conn, "family-bot") == {"family"}
        assert _default_label_of(conn, "family-bot") == "family"
        assert _labels_of(conn, "network-bot") == {"work"}
        assert _default_label_of(conn, "network-bot") == "work"


def test_phase_two_bots_the_value_both(tmp_path, empty_db):
    # The value both names the two bots, as the default does.
    _write_env(tmp_path, empty_db)
    rc = init_cmd.execute(_args("--phase", "2", "--dir", str(tmp_path), "--yes", "--bots", "both"))
    assert rc == 0
    made = _keys_from_file(tmp_path / "keys.txt")
    assert set(made) == {"family-bot", "network-bot"}


def test_phase_two_bots_a_wrong_value_stops_with_one_line(tmp_path, capsys, empty_db):
    _write_env(tmp_path, empty_db)
    rc = init_cmd.execute(
        _args("--phase", "2", "--dir", str(tmp_path), "--yes", "--bots", "family,other")
    )
    assert rc == 1
    out = capsys.readouterr()
    assert "other" in out.err
    assert "Traceback" not in out.err
    assert not (tmp_path / "keys.txt").exists()


def test_phase_two_refuses_on_a_store_with_data(tmp_path, capsys, empty_db):
    with psycopg.connect(empty_db) as conn:
        conn.execute("INSERT INTO entities (type, display_name) VALUES ('person', 'Eva')")
        conn.commit()
    _write_env(tmp_path, empty_db)
    rc = init_cmd.execute(_args("--phase", "2", "--dir", str(tmp_path), "--yes"))
    assert rc == 1
    out = capsys.readouterr()
    assert "data" in out.err and "--force" in out.err
    assert not (tmp_path / "keys.txt").exists()
    with psycopg.connect(empty_db) as conn:
        assert conn.execute("SELECT count(*) FROM keys").fetchone()[0] == 0


def test_force_keeps_all_data(tmp_path, empty_db):
    # A store with data: a label and a person. init with --force may make new keys,
    # but it never deletes or changes data.
    with psycopg.connect(empty_db) as conn:
        conn.execute("INSERT INTO entities (type, display_name) VALUES ('label', 'work')")
        conn.execute("INSERT INTO entities (type, display_name) VALUES ('person', 'Eva')")
        conn.commit()
    _write_env(tmp_path, empty_db)
    rc = init_cmd.execute(_args("--phase", "2", "--dir", str(tmp_path), "--yes", "--force"))
    assert rc == 0
    made = _keys_from_file(tmp_path / "keys.txt")
    assert set(made) == {"family-bot", "network-bot"}
    with psycopg.connect(empty_db, row_factory=dict_row) as conn:
        name = conn.execute("SELECT display_name FROM entities WHERE type = 'person'").fetchone()[
            "display_name"
        ]
        assert name == "Eva"
        assert conn.execute("SELECT count(*) FROM entities").fetchone()["count"] == 3
        # A second run with --force makes nothing new, and changes nothing.
        keys_before = conn.execute("SELECT count(*) FROM keys").fetchone()["count"]
    rc = init_cmd.execute(_args("--phase", "2", "--dir", str(tmp_path), "--yes", "--force"))
    assert rc == 0
    with psycopg.connect(empty_db, row_factory=dict_row) as conn:
        assert conn.execute("SELECT count(*) FROM keys").fetchone()["count"] == keys_before
        assert conn.execute("SELECT count(*) FROM entities").fetchone()["count"] == 3
        # The keys of the first run still work. The store kept the hashes.
        assert authenticate(conn, made["family-bot"]) is not None
        assert authenticate(conn, made["network-bot"]) is not None


def test_phase_two_without_env_uses_the_environment(tmp_path, monkeypatch, empty_db):
    # Without the files the settings come from the environment, and the command says so.
    set_db_settings(monkeypatch, World(empty_db, {}))
    # No --yes: without a terminal the defaults are taken and nothing is asked.
    rc = init_cmd.execute(_args("--phase", "2", "--dir", str(tmp_path)))
    assert rc == 0
    made = _keys_from_file(tmp_path / "keys.txt")
    assert set(made) == {"family-bot", "network-bot"}
    # Phase 2 writes no secrets any more: the web app key is gone (step 2). The
    # one-time link prints one time, and the store sends no mail.
    assert not (tmp_path / ".env.secrets").exists()


def test_phase_two_without_the_user_refuses(tmp_path, capsys, monkeypatch):
    # The files are missing and the environment holds no user: the command refuses
    # with an error that names the settings.
    monkeypatch.delenv("KENWEAVE_DB_USER", raising=False)
    rc = init_cmd.execute(_args("--phase", "2", "--dir", str(tmp_path), "--yes"))
    assert rc == 1
    out = capsys.readouterr()
    assert "KENWEAVE_DB_USER" in out.err and "KENWEAVE_DB_PASSWORD" in out.err


def test_no_tracked_file_holds_a_password_in_a_url():
    # No URL with a password, in any form: a real credential, or the mask of three
    # stars that the file tooling of the build machine can leave in its place. The
    # guard greps every tracked file, and it fails also when src/ holds the text of a
    # URL at all, so code that joins a URL from strings is caught too. The store
    # builds the connection from the parts, never from a URL.
    root = Path(__file__).resolve().parent.parent
    # All the arguments are constants of this test, and git is on the CI PATH.
    result = subprocess.run(  # noqa: S603 (constant args, git from the PATH)
        ["git", "grep", "-n", "-E", r"postgres(ql)?://[^/@\s]+:[^@\s]+@"],  # noqa: S607
        cwd=root,
        capture_output=True,
    )
    assert result.returncode == 1, (
        "A tracked file holds a password in a URL:\n" + result.stdout.decode()
    )
    result = subprocess.run(  # noqa: S603 (constant args, git from the PATH)
        ["git", "grep", "-n", "-F", "postgresql://", "src/"],  # noqa: S607
        cwd=root,
        capture_output=True,
    )
    assert result.returncode == 1, "src/ holds the text of a URL:\n" + result.stdout.decode()


def test_password_with_space_quote_and_backslash_round_trips():
    # phase 2 of init builds the connection with parts_to_conninfo, not by joining
    # "key=value" text. A password with a space, a single quote and a backslash must
    # survive the trip into the libpq form and back, unchanged.
    password = "a b'c\\d"
    parts = {
        "host": "db",
        "port": "5432",
        "dbname": "kenweave",
        "user": "kenweave",
        "password": password,
    }
    conninfo = parts_to_conninfo(parts)
    back = conninfo_to_dict(conninfo)
    assert back["password"] == password


def test_version_text_holds_the_major_and_the_minor():
    # Since Postgres 10, server_version_num holds the major times 10000, plus the
    # minor: 17.12 is 170012, and 18.3 is 180003.
    assert init_cmd._version_text(170012) == "17.12"
    assert init_cmd._version_text(160008) == "16.8"
    assert init_cmd._version_text(180003) == "18.3"
    assert init_cmd._version_text(180000) == "18.0"


def test_check_version_accepts_the_postgres_18_of_the_tests():
    # The test database is Postgres 18: the check passes, and phase 2 may run.
    conninfo = _fresh_database("init_version_test")
    with psycopg.connect(conninfo) as conn:
        assert init_cmd.check_version(conn) is None


def test_check_version_stops_an_old_server_with_one_line():
    # A server that holds no uuidv7 (17 or older): the check gives one line with the
    # version of the server, and no traceback.
    class _FakeResult:
        def __init__(self, num: int):
            self._num = num

        def fetchone(self):
            return [self._num]

    class _FakeConn:
        def __init__(self, num: int):
            self._num = num

        def execute(self, sql: str):
            assert "server_version_num" in sql
            return _FakeResult(self._num)

    assert init_cmd.check_version(_FakeConn(170012)) == (
        "Postgres 18 or newer is required. This server is 17.12."
    )
    assert init_cmd.check_version(_FakeConn(160008)) == (
        "Postgres 18 or newer is required. This server is 16.8."
    )
    assert init_cmd.check_version(_FakeConn(180000)) is None


def test_phase_two_checks_the_version_before_the_migrations(tmp_path, capsys, monkeypatch):
    # An old server: phase 2 stops with the one line, before a migration runs.
    conninfo = _fresh_database("init_version_gate")
    monkeypatch.setattr(
        init_cmd,
        "check_version",
        lambda conn: "Postgres 18 or newer is required. This server is 17.12.",
    )
    _write_env(tmp_path, conninfo)
    rc = init_cmd.execute(_args("--phase", "2", "--dir", str(tmp_path), "--yes"))
    assert rc == 1
    out = capsys.readouterr()
    assert "Postgres 18 or newer is required. This server is 17.12." in out.err
    assert "Traceback" not in out.err
    with psycopg.connect(conninfo) as conn:
        row = conn.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_name = 'schema_migrations'"
        ).fetchone()
    assert row is None
