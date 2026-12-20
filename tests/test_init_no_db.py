"""The `kenweave init --no-db` mode: phase 1 without a db container.

The install uses the Postgres of this machine. Phase 1 writes the two settings
files without a password and without the lines of the db container, so the user
can make the role and the database, set the password, and finish with the install
script (`--finish`). The password line of the secret file is empty, and no
generated value appears in the output.
"""

import stat

import psycopg

from kenweave import admin_cli, init_cmd

# The mask of a credential in a URL, as the export script writes it. Built here, so
# the test file itself holds no masked credential.
MASK = "* * *".replace(" ", "")


def _args(*argv: str):
    """One init namespace, through the real parser, so the wiring is tested too."""
    return admin_cli.build_parser().parse_args(["init", *argv])


def test_phase_one_no_db_writes_the_two_files(tmp_path, capsys):
    # The files hold the settings for the user to edit, and no generated password.
    rc = init_cmd.execute(_args("--phase", "1", "--dir", str(tmp_path), "--yes", "--no-db"))
    assert rc == 0
    env_path = tmp_path / ".env"
    secrets_path = tmp_path / ".env.secrets"
    assert env_path.exists()
    assert secrets_path.exists()
    assert stat.S_IMODE(secrets_path.stat().st_mode) == 0o600
    secrets = init_cmd.read_env(secrets_path)
    assert secrets["KENWEAVE_DB_USER"] == "kenweave"
    # The password line is there, and it is empty: the user sets the password.
    assert "KENWEAVE_DB_PASSWORD" in secrets
    assert secrets["KENWEAVE_DB_PASSWORD"] == ""
    # No lines of the db container, and no generated password in any form.
    text = secrets_path.read_text()
    assert "POSTGRES_" not in text
    non_secret = init_cmd.read_env(env_path)
    assert non_secret["KENWEAVE_DB_HOST"] == "host.docker.internal"
    assert non_secret["KENWEAVE_DB_PORT"] == "5432"
    assert non_secret["KENWEAVE_DB_NAME"] == "kenweave"
    # No profile line: the --no-db install starts no db service.
    assert "COMPOSE_PROFILES" not in non_secret
    # The output names the finish, and the two files.
    out = capsys.readouterr()
    assert "--finish" in out.out
    assert str(env_path) in out.out
    assert str(secrets_path) in out.out


def test_phase_one_no_db_works_without_a_home(tmp_path, monkeypatch):
    # As the normal phase 1: the install runs init as the user of the machine,
    # a uid that has no entry in /etc/passwd and no HOME.
    monkeypatch.delenv("HOME", raising=False)
    rc = init_cmd.execute(_args("--phase", "1", "--dir", str(tmp_path), "--yes", "--no-db"))
    assert rc == 0
    assert (tmp_path / ".env").exists()
    assert (tmp_path / ".env.secrets").exists()


def test_phase_one_no_db_takes_the_empty_files_of_the_install(tmp_path):
    # The install script makes the secret file empty before phase 1, because the
    # Compose file lists it for every service. Phase 1 fills the empty file.
    (tmp_path / ".env.secrets").write_text("")
    rc = init_cmd.execute(_args("--phase", "1", "--dir", str(tmp_path), "--yes", "--no-db"))
    assert rc == 0
    values = init_cmd.read_env(tmp_path / ".env.secrets")
    assert set(values) == {"KENWEAVE_DB_USER", "KENWEAVE_DB_PASSWORD"}


def test_phase_one_no_db_refuses_over_an_existing_env(tmp_path):
    rc = init_cmd.execute(_args("--phase", "1", "--dir", str(tmp_path), "--yes", "--no-db"))
    assert rc == 0
    before = (tmp_path / ".env").read_text()
    before_secrets = (tmp_path / ".env.secrets").read_text()
    rc = init_cmd.execute(_args("--phase", "1", "--dir", str(tmp_path), "--yes", "--no-db"))
    assert rc == 1
    assert (tmp_path / ".env").read_text() == before
    assert (tmp_path / ".env.secrets").read_text() == before_secrets


def test_no_db_refuses_phase_two(tmp_path, capsys):
    # --no-db is a mode of phase 1. Phase 2 reads the settings of the folder.
    rc = init_cmd.execute(_args("--phase", "2", "--dir", str(tmp_path), "--yes", "--no-db"))
    assert rc == 1
    out = capsys.readouterr()
    assert "phase 1" in out.err
    assert not (tmp_path / "keys.txt").exists()


def test_phase_one_normal_writes_the_profile_line(tmp_path):
    # The db service of the install Compose file is in the profile db. The normal
    # install activates the profile with the line in the .env, so it starts the
    # db container as before.
    rc = init_cmd.execute(_args("--phase", "1", "--dir", str(tmp_path), "--yes"))
    assert rc == 0
    non_secret = init_cmd.read_env(tmp_path / ".env")
    assert non_secret["COMPOSE_PROFILES"] == "db"


def _no_db_folder(tmp_path, secrets_text: str) -> None:
    """The settings files of a --no-db install, pointing at a closed port."""
    (tmp_path / ".env").write_text(
        "KENWEAVE_DB_HOST=127.0.0.1\nKENWEAVE_DB_PORT=59999\nKENWEAVE_DB_NAME=kenweave\n"
    )
    (tmp_path / ".env.secrets").write_text(secrets_text)


class TestNoDbConnectionError:
    """The phase 2 error of a --no-db install. It names the host and the port that it
    tried, gives the fix for the case, and never shows the password."""

    def test_the_password_error(self):
        # The text of the FATAL that Postgres sends, for a wrong password.
        exc = psycopg.OperationalError(
            'connection to server at "host.docker.internal" (172.19.0.2), port 54331 '
            'failed: FATAL:  password authentication failed for user "kenweave"'
        )
        msg = init_cmd._no_db_connection_error(
            exc, "host.docker.internal", "54331", "kenweave", "kenweave"
        )
        assert "host.docker.internal:54331" in msg
        assert "database 'kenweave'" in msg
        assert "The password of the role is wrong" in msg
        assert "KENWEAVE_DB_PASSWORD" in msg
        assert "password authentication failed" not in msg

    def test_the_pg_hba_error(self):
        # The text of the FATAL that Postgres sends, for a missing hba line.
        exc = psycopg.OperationalError(
            'connection to server at "host.docker.internal" (172.19.0.2), port 54331 '
            'failed: FATAL:  no pg_hba.conf entry for host "172.19.0.2"'
        )
        msg = init_cmd._no_db_connection_error(
            exc, "host.docker.internal", "54331", "kenweave", "kenweave"
        )
        assert "host.docker.internal:54331" in msg
        assert "database 'kenweave'" in msg
        assert "Postgres has no line in pg_hba.conf" in msg
        assert "scram-sha-256" in msg

    def test_the_refused_connection(self):
        # The text of a connection that the host refuses: Postgres on localhost only.
        exc = psycopg.OperationalError(
            'connection to server at "host.docker.internal" (172.19.0.2), port 54331 '
            "failed: Connection refused"
        )
        msg = init_cmd._no_db_connection_error(
            exc, "host.docker.internal", "54331", "kenweave", "kenweave"
        )
        assert "host.docker.internal:54331" in msg
        assert "database 'kenweave'" in msg
        assert "listen_addresses" in msg
        assert "pg_hba.conf" in msg

    def test_the_missing_database(self):
        # The user skipped the SQL step: the database does not exist.
        exc = psycopg.OperationalError(
            'connection to server at "127.0.0.1", port 54331 failed: '
            'FATAL:  database "kenweave" does not exist'
        )
        msg = init_cmd._no_db_connection_error(exc, "127.0.0.1", "54331", "kenweave", "kenweave")
        assert "The database is missing" in msg
        assert "CREATE DATABASE kenweave OWNER kenweave;" in msg

    def test_the_missing_role(self):
        # The user skipped the SQL step: the role does not exist. The line holds the
        # placeholder, never a value.
        exc = psycopg.OperationalError(
            'connection to server at "127.0.0.1", port 54331 failed: '
            'FATAL:  role "kenweave" does not exist'
        )
        msg = init_cmd._no_db_connection_error(exc, "127.0.0.1", "54331", "kenweave", "kenweave")
        assert "The role is missing" in msg
        assert "CREATE ROLE kenweave LOGIN PASSWORD '<password>';" in msg
        assert "secret123" not in msg

    def test_the_other_language_gets_the_list_of_the_four_causes(self):
        # Postgres writes its errors in another language (lc_messages): no English
        # text matches. The message lists the four causes and holds the first line of
        # the error, not the rest.
        exc = psycopg.OperationalError(
            'connection to server at "host.docker.internal", port 54331 failed: '
            'FATAL:  Passwort-Authentifizierung für Benutzer "kenweave" fehlgeschlagen'
            "\nHINWEIS:  die Zeile in pg_hba.conf fehlt"
        )
        msg = init_cmd._no_db_connection_error(
            exc, "host.docker.internal", "54331", "kenweave", "kenweave"
        )
        assert "the role or the database is missing" in msg
        assert "password of the role is wrong" in msg
        assert "pg_hba.conf has no line" in msg
        assert "listen_addresses" in msg
        assert "Passwort-Authentifizierung" in msg  # the first line is included
        assert "pg_hba.conf fehlt" not in msg  # the second line is not included

    def test_the_password_never_shows(self):
        # The text of the error may hold a password (a conninfo in a log). The message
        # takes only the case, and never the value.
        exc = psycopg.OperationalError(
            "connection failed (user=kenweave password=*** host=host.docker.internal) "
            'FATAL:  password authentication failed for user "kenweave"'
        )
        msg = init_cmd._no_db_connection_error(
            exc, "host.docker.internal", "54331", "kenweave", "kenweave"
        )
        assert "secret123" not in msg

    def test_phase_two_gives_the_fix_for_the_refused_connection(self, tmp_path, capsys):
        # A real refused connection: the port holds no Postgres. The error of phase 2
        # gives the fix, and never the password of the secret file.
        secret = "secret123"
        _no_db_folder(
            tmp_path, "KENWEAVE_DB_USER=kenweave\nKENWEAVE_DB_PASSWORD=***" + MASK + secret + "\n"
        )
        rc = init_cmd.execute(_args("--phase", "2", "--dir", str(tmp_path), "--yes"))
        assert rc == 1
        out = capsys.readouterr()
        assert "127.0.0.1:59999" in out.err
        assert "database 'kenweave'" in out.err
        assert "listen_addresses" in out.err
        assert "secret123" not in out.err
        assert not (tmp_path / "keys.txt").exists()

    def test_phase_two_keeps_the_old_text_for_the_normal_install(self, tmp_path, capsys):
        # The POSTGRES_ lines of the normal install: its db container may still start.
        # The old text stays, and it never shows the generated password.
        generated = "gen9876"
        _no_db_folder(
            tmp_path,
            "POSTGRES_USER=kenweave\nKENWEAVE_DB_USER=kenweave\nPOSTGRES_PASSWORD=***"
            + MASK
            + generated
            + "\n",
        )
        rc = init_cmd.execute(_args("--phase", "2", "--dir", str(tmp_path), "--yes"))
        assert rc == 1
        out = capsys.readouterr()
        assert "the database does not answer yet" in out.err
        assert "gen9876" not in out.err
