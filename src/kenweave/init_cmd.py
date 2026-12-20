"""The `kenweave init` command: the first install of a store (the open-source release
plan, part 2).

It works in the order of install.sh:

- Phase 1 runs before Postgres starts: it makes a random database password and writes
  two files: `.env` with the settings that are not secret, and `.env.secrets` with the
  mode 600 (the database password and, after phase 2, the key of the web app). It
  needs no database.
- Phase 2 runs after the database answers: it connects with the parts of the
  connection (never a URL), runs the migrations, makes the first user with the
  role `admin` (the multi-user plan, step 1) with its hidden web key (step 2),
  and makes an agent key for each bot of `--bots` (the default both: family and
  network), with the label of the bot (family, work). Each key belongs to the
  first user. It writes `keys.txt` with the mode 600 and prints a one-time link
  to set the password of the first user (part 3), in place of the web key of
  today.

It prints the path of `keys.txt`, never a key value, and no key value goes to the
log. The one-time link prints one time: it is the secret of the first password.
On a store with data it refuses to run. With `--force` it may make new keys, but it
never deletes or changes data.

Phase 1 has the mode `--no-db`: the install uses the Postgres of this machine. It
writes the two settings files without a password and without the lines of the db
container. The user makes the role and the database, sets the password, and runs
phase 2 (the install script, `--finish`).
"""

import os
import secrets
import sys
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from . import keys, login, users
from .db import parts_to_conninfo
from .errors import StoreError
from .migrate import migrate
from .settings import setting

# The user and the database name of the install. They are fixed, because the Compose
# file of the install and the .env of phase 1 use them. The host and the port are the
# name of the db service of the install Compose file and its internal port.
DB_USER = "kenweave"
DB_NAME = "kenweave"
DB_HOST = "db"
DB_PORT = "5432"
# The host of the --no-db install: the name of this machine in the containers. The
# Compose file of the install adds the name on Linux, and Docker Desktop has it.
NO_DB_HOST = "host.docker.internal"

# The default choices. Without an option the command asks; with --yes it takes the
# defaults and asks nothing.
DEFAULT_OWNER = "owner"
# The two use cases of the store, with a different audience: the family bot and the
# network bot. Each bot key holds exactly one label. The label of the network bot
# is work, as the network plan names it.
BOTS = ("family", "network")
BOT_LABEL = {"family": "family", "network": "work"}
BOT_KEY = {"family": "family-bot", "network": "network-bot"}

# The minimum version of Postgres of the store. The migrations use the function
# uuidv7(), which Postgres holds since 18. A server without it fails in the middle
# of the migration with a traceback, so the init checks the version before the
# migrations and stops with one line.
MIN_POSTGRES_VERSION_NUM = 180000


def fail(message: str) -> None:
    print(f"Error: {message}", file=sys.stderr)


def execute(args) -> int:
    """The entry of the command group `init`. Phase 1 needs no database, so it does
    not use the connection that the other admin commands open."""
    if getattr(args, "no_db", False) and args.phase == "2":
        fail(
            "--no-db is an option of phase 1. Phase 2 reads the settings of the "
            "install folder, and it takes no mode option."
        )
        return 1
    if args.phase == "1":
        return phase_one(args)
    return phase_two(args)


def _folder(args) -> Path:
    return Path(args.dir) if args.dir else Path.cwd()


def _choice(value: str | None, default: str, question: str, yes: bool) -> str:
    """One choice: the option wins, then --yes takes the default, then it asks.
    Without a terminal it takes the default, so a script can run it with no prompt."""
    if value:
        return value.strip()
    if yes:
        return default
    if sys.stdin is None or not sys.stdin.isatty():
        return default
    answer = input(f"{question} [{default}]: ").strip()
    return answer or default


def parse_bots(text: str) -> list[str]:
    """The bots of the install from one value: a comma list of family and network,
    or both for the two. An empty value gives both, as the default of the prompt."""
    parts = {part.strip().lower() for part in text.split(",") if part.strip()}
    if not parts or parts == {"both"}:
        return list(BOTS)
    unknown = parts - set(BOTS)
    if unknown:
        raise StoreError(
            "invalid_input",
            "The value of the bots must be a comma list of family and network, or both. "
            f"The unknown value: {', '.join(sorted(unknown))}.",
        )
    return [bot for bot in BOTS if bot in parts]


def _bots_choice(args) -> list[str]:
    """The bots of the install. The option --bots wins; without it, --yes and a
    non-terminal take both, and the command asks for the rest."""
    if args.bots:
        return parse_bots(args.bots)
    if args.yes or sys.stdin is None or not sys.stdin.isatty():
        return list(BOTS)
    answer = input("Which bots: family, network or both? [both]: ").strip()
    return parse_bots(answer)


def _write_600(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as file:
        file.write(text)
    os.chmod(path, 0o600)


def _append_600(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "w") as file:
        file.write(text)
    os.chmod(path, 0o600)


def read_env(path: Path) -> dict[str, str]:
    """The key = value lines of one .env file. The store writes only simple lines."""
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        values[name.strip()] = value.strip()
    return values


def _is_existing_install(*paths: Path) -> bool:
    """An install exists when one of its files holds lines. The install script makes
    the secret file empty before phase 1, because the Compose file lists it for every
    service and Compose needs the file to parse the project: an empty file is not
    an install."""
    return any(path.exists() and path.stat().st_size > 0 for path in paths)


def phase_one(args) -> int:
    """The settings and the password of the database, before Postgres starts."""
    folder = _folder(args)
    env_path = folder / ".env"
    secrets_path = folder / ".env.secrets"
    if _is_existing_install(env_path, secrets_path):
        if not args.force:
            fail(
                f"{env_path} and {secrets_path} exist. This looks like an install that "
                "already exists. Remove the folder first, or pass --force to keep the "
                "settings."
            )
            return 1
        print("The files exist. They are unchanged; the password of the database stays.")
        return 0
    if getattr(args, "no_db", False):
        return _write_no_db_files(folder, env_path, secrets_path)
    db_password = secrets.token_urlsafe(32)
    # The credential pair, under the two names that read it: the db container and the
    # store. Both names hold the same value, written from one generated value.
    secrets_lines = [
        "# The secrets of this Kenweave install, made by `kenweave init`.",
        "# The database password, under the two names that read it: the db container",
        "# reads POSTGRES_USER and POSTGRES_PASSWORD, the store reads KENWEAVE_DB_USER",
        "# and KENWEAVE_DB_PASSWORD.",
        "POSTGRES_USER=" + DB_USER,
        # Split, so that the line of the file reads like every other env line.
        "POSTGRES_PASSWORD" + "=" + db_password,
        "KENWEAVE_DB_USER=" + DB_USER,
        "KENWEAVE_DB_PASSWORD" + "=" + db_password,
    ]
    _write_600(secrets_path, "\n".join(secrets_lines) + "\n")
    env_lines = [
        "# The settings of this Kenweave install, made by `kenweave init`.",
        "# The settings are not secret. The secrets are in .env.secrets, next to this",
        "# file, with the mode 600.",
        "# COMPOSE_PROFILES starts the db service of the install Compose file (the",
        "# service is in the profile db).",
        "COMPOSE_PROFILES=db",
        "KENWEAVE_DB_HOST=" + DB_HOST,
        "KENWEAVE_DB_PORT=" + DB_PORT,
        "KENWEAVE_DB_NAME=" + DB_NAME,
    ]
    env_path.write_text("\n".join(env_lines) + "\n")
    print(f"Wrote {secrets_path} with the mode 600: the password of the database.")
    print(f"Wrote {env_path}: the settings that are not secret.")
    print("Phase 1 is done. Start Postgres, then run phase 2.")
    return 0


def _write_no_db_files(folder: Path, env_path: Path, secrets_path: Path) -> int:
    """Phase 1 without a db container: the Postgres of this machine.

    This run makes no database, no role and no password. The user makes the role and
    the database with the SQL of the docs, sets the password of the role in the
    secret file, and finishes the install with the install script (`--finish`)."""
    secrets_lines = [
        "# The secrets of this Kenweave install, made by `kenweave init --no-db`.",
        "# The Postgres is on this machine; this install starts no db container.",
        "# EDIT KENWEAVE_DB_PASSWORD below: the password of the role kenweave of your",
        "# Postgres. You make the role and the database, with the SQL of the docs (the",
        "# section 'Use an existing Postgres on this machine' in install.md).",
        "KENWEAVE_DB_USER=" + DB_USER,
        "KENWEAVE_DB_PASSWORD" + "=",
    ]
    _write_600(secrets_path, "\n".join(secrets_lines) + "\n")
    env_lines = [
        "# The settings of this Kenweave install, made by `kenweave init --no-db`.",
        "# The Postgres is on this machine; this install starts no db container.",
        "# EDIT the lines below to match your Postgres: the host, the port and the",
        "# database name. The host is the name of this machine in the containers.",
        "KENWEAVE_DB_HOST=" + NO_DB_HOST,
        "KENWEAVE_DB_PORT=" + DB_PORT,
        "KENWEAVE_DB_NAME=" + DB_NAME,
    ]
    env_path.write_text("\n".join(env_lines) + "\n")
    print(f"Wrote {secrets_path} with the mode 600: the user of the database.")
    print(f"Wrote {env_path}: the settings that are not secret.")
    print("The password line of the secret file is empty. Edit the two files, make the")
    print("role and the database in your Postgres, and finish the install with the")
    print("install script, as --finish. The install script prints the command, with")
    print("the path of the install folder on your machine.")
    return 0


def _first_user(conn: psycopg.Connection, owner: str) -> str:
    """The first user of the install, made before the first keys (multi-user plan,
    step 1). The login is the owner name in lower case, and the role is `admin`.

    The user adopts each label without a `label_access` row, as a private label
    (users.add_user): a store with labels but no keys gets no user in the backfill of
    migration 0030. A store that has users already (a migrated store, or a run with
    --force) uses its one user. Several users refuse the run: `init` names no user
    option, and the error names the fix.
    """
    rows = conn.execute("SELECT id FROM users").fetchall()
    if len(rows) == 1:
        return str(rows[0]["id"])
    if len(rows) > 1:
        raise StoreError(
            "invalid_input",
            "The store has more than one user. The command `kenweave init` names no user"
            " option. Make the keys with `kenweave keys add --user <login>`.",
        )
    return users.add_user(conn, owner, full_name=owner, role="admin")


def _make_first_keys(
    conn: psycopg.Connection, bots: list[str], user_id: str
) -> tuple[dict[str, str], list[str]]:
    """The label and the key of each bot. The web key of the user comes with
    users.add_user (step 2). _sync_web_key gives it the labels and the default
    label of the install. Each key belongs to the first user (migration 0030). A
    row that already exists is unchanged, so a run with --force may make new keys
    and never deletes or changes data. Return the keys that this run made, and the
    notes for the output."""
    created: dict[str, str] = {}
    notes: list[str] = []
    for bot in bots:
        label = BOT_LABEL[bot]
        if keys._label_id(conn, label, user_id) is None:
            keys.add_label(conn, label, user_id)
            notes.append(f"Label '{label}' made.")
        else:
            notes.append(f"Label '{label}' exists. It is unchanged.")
    for bot in bots:
        name, label = BOT_KEY[bot], BOT_LABEL[bot]
        if conn.execute("SELECT 1 FROM keys WHERE name = %s", (name,)).fetchone():
            notes.append(f"Key '{name}' exists. It is unchanged; its value is not shown.")
        else:
            # The key of the bot: the kind agent, write access to the label of the bot.
            # A key of the kind agent gets the role member in its scope, whatever the
            # role of the user is (multi-user plan, part 1).
            created[name] = keys.add_key(
                conn, name, "write", [label], ["all"], label, "agent", user_id
            )
            notes.append(f"Key '{name}' made: the key of the {bot} bot.")
    return created, notes


def _sync_web_key(conn: psycopg.Connection, user_id: str, bots: list[str]) -> None:
    """The web key of the first user gets write access and the default label of
    the install: family when family is in the bots, else work (the rule of the
    old web app key).

    The labels came with keys.add_label (step 2): each label that a user makes
    goes to the web key of that user in the same transaction. A web key of a user
    without a label stays read (2026-12-15). The install gives the first
    user the labels of the bots, so it gets write access.
    """
    row = conn.execute(
        "SELECT k.id, (SELECT count(*) FROM key_labels kl WHERE kl.key_id = k.id) AS n"
        " FROM keys k WHERE k.user_id = %s AND k.is_web_key",
        (user_id,),
    ).fetchone()
    if row is None or row["n"] == 0:
        return
    default = "family" if "family" in bots else "work"
    conn.execute(
        "UPDATE keys SET access = 'write', default_label_id = ("
        " SELECT kl.label_id FROM key_labels kl JOIN entities e ON e.id = kl.label_id"
        " WHERE kl.key_id = keys.id AND e.display_name = %s LIMIT 1)"
        " WHERE id = %s",
        (default, row["id"]),
    )


def _no_db_connection_error(exc: Exception, host: str, port: str, dbname: str, user: str) -> str:
    """The connection error of a --no-db install, from the text that psycopg reports.

    It gives the host, the port and the database name that the connection tried, and
    the fix for each case. It never holds the password: the message does not read the
    files, and the text of Postgres does not hold the password. The match is without
    case, because Postgres writes its errors in the language of lc_messages."""
    tried = f"the connection to {host}:{port} (database '{dbname}', user '{user}') failed. "
    text = str(exc)
    low = text.lower()
    if "password authentication failed" in low:
        return (
            tried + "The password of the role is wrong. Set the password of the role in Postgres "
            "and put the same value in KENWEAVE_DB_PASSWORD of the secret file. The "
            "password is not shown here. The files and the keys of this run are unchanged."
        )
    if "no pg_hba.conf entry" in low:
        return (
            tried + "Postgres has no line in pg_hba.conf for the address of the container. Add "
            "the line for the subnet of the Docker network, with the method "
            "scram-sha-256, and restart Postgres. The section 'Use an existing Postgres "
            "on this machine' of the guide has the line and the command to find the "
            "subnet. The files and the keys of this run are unchanged."
        )
    if f'database "{dbname}" does not exist' in text:
        return (
            tried
            + "The database is missing. Make it, as an admin user of your Postgres: "
            + f"CREATE DATABASE {dbname} OWNER {user}; "
            + "The section 'Use an existing Postgres on this machine' of the guide has "
            "the step. The password is not shown here. The files and the keys of this "
            "run are unchanged."
        )
    if f'role "{user}" does not exist' in text:
        return (
            tried
            + "The role is missing. Make it, as an admin user of your Postgres: "
            + f"CREATE ROLE {user} LOGIN PASSWORD '<password>'; "
            + "Put your own password in place of '<password>', and put the same value in "
            "KENWEAVE_DB_PASSWORD of the secret file. The password is not shown here. "
            "The files and the keys of this run are unchanged."
        )
    if any(
        t in low
        for t in (
            "connection refused",
            "timeout expired",
            "could not connect",
            "connection timed out",
        )
    ):
        # The connection failed before Postgres answered: the server is not reachable.
        return (
            tried + "Postgres does not accept the connection from here. On Linux it listens on "
            "localhost only by default: set listen_addresses of postgresql.conf to the "
            "address of the Docker network or '*', add the line for the subnet in "
            "pg_hba.conf, and restart Postgres. The section 'Use an existing Postgres on "
            "this machine' of the guide has both settings. The files and the keys of this "
            "run are unchanged."
        )
    # Any other text: Postgres answered, in another language or with a case that the
    # install does not know. List the four causes, and the first line of the error.
    first = text.strip().splitlines()[0] if text.strip() else "an unknown error"
    return (
        tried
        + "Postgres gave an error that the install does not know. The first line of the "
        + f"error: {first} The causes: the role or the database is missing, the "
        + "password of the role is wrong, pg_hba.conf has no line for the subnet of "
        + "the Docker network, or listen_addresses does not hold the address of the "
        + "Docker network. The password is not shown here. The files and the keys of "
        + "this run are unchanged."
    )


def _version_num(conn: psycopg.Connection) -> int:
    row = conn.execute("SELECT current_setting('server_version_num')::int AS v").fetchone()
    return int(row[0])


def _version_text(num: int) -> str:
    """170012 -> 17.12: the major and the minor. Since Postgres 10,
    server_version_num holds the major times 10000, plus the minor."""
    return f"{num // 10000}.{num % 10000}"


def check_version(conn: psycopg.Connection) -> str | None:
    """The error line when the server is older than the minimum, else None."""
    num = _version_num(conn)
    if num >= MIN_POSTGRES_VERSION_NUM:
        return None
    return f"Postgres 18 or newer is required. This server is {_version_text(num)}."


def phase_two(args) -> int:
    """The migrations and the first keys, after the database answers.

    It connects with the parts of the connection, never with a URL: the host, the
    port and the database name from the .env, the user and the password from the
    .env.secrets of the install folder, or the settings of the environment."""
    folder = _folder(args)
    env_path = folder / ".env"
    secrets_path = folder / ".env.secrets"
    env = read_env(env_path) if env_path.exists() else {}
    secret_values = read_env(secrets_path) if secrets_path.exists() else {}
    if not env and not secret_values:
        # Without the files the settings come from the environment. Say so, because
        # the install of the plan reads them from the files.
        print(
            f"Note: {env_path} and {secrets_path} are missing. The store uses the "
            "settings KENWEAVE_DB_HOST, KENWEAVE_DB_PORT, KENWEAVE_DB_NAME, "
            "KENWEAVE_DB_USER and KENWEAVE_DB_PASSWORD of the environment."
        )
    user = secret_values.get("KENWEAVE_DB_USER") or os.environ.get("KENWEAVE_DB_USER")
    if not user:
        fail(
            "the user of the database is missing. The install reads it from "
            f"{secrets_path} (KENWEAVE_DB_USER). Without the file, set the settings "
            "KENWEAVE_DB_HOST, KENWEAVE_DB_PORT, KENWEAVE_DB_NAME, KENWEAVE_DB_USER "
            "and KENWEAVE_DB_PASSWORD in the environment."
        )
        return 1
    parts = {
        "host": env.get("KENWEAVE_DB_HOST") or os.environ.get("KENWEAVE_DB_HOST") or "127.0.0.1",
        "port": env.get("KENWEAVE_DB_PORT") or os.environ.get("KENWEAVE_DB_PORT") or "54329",
        "dbname": env.get("KENWEAVE_DB_NAME") or os.environ.get("KENWEAVE_DB_NAME") or "people",
        "user": user,
    }
    # The password may stay out of the connection: the database can take it from its
    # own settings (trust authentication in the tests).
    password = secret_values.get("KENWEAVE_DB_PASSWORD") or os.environ.get("KENWEAVE_DB_PASSWORD")
    if password:
        parts["password"] = password
    conninfo = parts_to_conninfo(parts)

    owner = _choice(args.owner_name, DEFAULT_OWNER, "Login name of the first user", args.yes)
    try:
        bots = _bots_choice(args)
    except StoreError as exc:
        fail(exc.message)
        return 1

    created: dict[str, str] = {}
    notes: list[str] = []
    try:
        with psycopg.connect(conninfo) as conn:
            version_error = check_version(conn)
            if version_error is None:
                migrate(conn)
        if version_error is not None:
            fail(version_error)
            return 1
        with psycopg.connect(conninfo, row_factory=dict_row) as conn:
            count = conn.execute("SELECT count(*) AS n FROM entities").fetchone()["n"]
            if count > 0 and not args.force:
                fail(
                    f"the store has data ({count} entities). `init` runs on an empty "
                    "store, so it refuses. Use --force to make new keys; it never "
                    "deletes or changes data."
                )
                return 1
            # The first user comes before the first keys (multi-user plan, step 1).
            # The user gets a hidden web key with users.add_user (step 2).
            user_id = _first_user(conn, owner)
            created, notes = _make_first_keys(conn, bots, user_id)
            _sync_web_key(conn, user_id, bots)
            # The one-time link of the first user, in place of the web key of
            # today (part 3): the user sets the password with it.
            link_token = login.make_link(conn, user_id, login.utc_now())
    except StoreError as exc:
        fail(exc.message)
        return 1
    except psycopg.OperationalError as exc:
        if "POSTGRES_USER" in secret_values:
            # The normal install runs its own db container, and it may still start.
            # The --no-db install gets the fix for the case, from the text of the error.
            fail(
                "the database does not answer yet. Start Postgres and run phase 2 again. "
                "The files and the keys of this run are unchanged."
            )
        else:
            fail(_no_db_connection_error(exc, parts["host"], parts["port"], parts["dbname"], user))
        return 1

    if created:
        keys_path = folder / "keys.txt"
        fresh = not keys_path.exists()
        header = (
            "# The keys of this Kenweave store, made by `kenweave init`.\n"
            "# The store keeps only a hash of each key. Copy each key now.\n"
            if fresh
            else "\n"
        )
        body = "".join(f"{name}  {value}\n" for name, value in created.items())
        _append_600(keys_path, header + body)
    for note in notes:
        print(note)
    if created:
        print(f"The keys of this run are in {folder / 'keys.txt'} with the mode 600.")
    # The one-time link of the first user (part 3). The link prints one time: it
    # is the secret of the first password, and the store sends no mail.
    base = setting("KENWEAVE_WEB_URL")
    if base:
        print(f"One-time link for the first user: {base.rstrip('/')}/link/{link_token}")
    else:
        print(f"One-time link for the first user: /link/{link_token}")
        print(
            "Set KENWEAVE_WEB_URL to the public address of the web app to print the full link.",
            file=sys.stderr,
        )
    print("The link works one time and ends after 24 hours.")
    print("Phase 2 is done.")
    return 0
