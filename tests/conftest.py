"""Test setup: a real Postgres from docker-compose.yml. No mocks of the database.

Start it with `docker compose up -d test-db`. A session fixture makes a fresh database, runs the
migrations and loads the seed data. Each test runs in a transaction that rolls back.

With `-n 4` (pytest-xdist) each worker gets its own databases: the worker ID (gw0, gw1, ...)
is appended to every fixed database name. Without xdist the names stay as they are.
"""

import os
import re
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from kenweave import login, seed
from kenweave.db import parts_to_conninfo
from kenweave.migrate import migrate
from kenweave.scope import Scope, authenticate, hash_key
from kenweave.users import add_user


def _admin_parts() -> dict[str, str]:
    """The parts of the admin database of the test Postgres. The settings are
    KENWEAVE_TEST_DB_HOST, KENWEAVE_TEST_DB_PORT and KENWEAVE_TEST_DB_USER, and the
    password comes from PGPASSWORD. With the local test database (trust
    authentication) the password is unset, and the part stays out of the connection."""
    parts = {
        "host": os.environ.get("KENWEAVE_TEST_DB_HOST", "127.0.0.1"),
        "port": os.environ.get("KENWEAVE_TEST_DB_PORT", "54330"),
        "user": os.environ.get("KENWEAVE_TEST_DB_USER", "people"),
    }
    password = os.environ.get("PGPASSWORD")
    if password:
        parts["password"] = password
    return parts


ADMIN_PARTS = _admin_parts()

ROOT = Path(__file__).resolve().parents[1]


def _conninfo(dbname: str) -> str:
    """The admin connection with the given database name. Each fresh database is made
    with the dbname part, not by editing a URL."""
    return parts_to_conninfo({**ADMIN_PARTS, "dbname": dbname})


def _full_name(name: str) -> str:
    # Under pytest-xdist each worker gets its own databases (gw0, gw1, ...).
    worker = os.environ.get("PYTEST_XDIST_WORKER", "")
    return f"{name}_{worker}" if worker else name


# The databases this test process made, in the order it made them. The fixtures below
# drop each one at the end of the test or the module that made it. Without the drop, one
# run keeps a database of each module and each worker at the same time, and that filled
# the 1 GB tmpfs of the CI Postgres on 2026-12-09.
_made: list[str] = []
# The database of the session fixture `world`. Every module uses it, so it stays until
# the end of the session.
_kept: set[str] = set()


def _fresh_database(name: str, keep: bool = False) -> str:
    full = _full_name(name)
    # The admin connection goes to the default database "postgres", which every
    # Postgres holds (also the CI service container).
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{full}" WITH (FORCE)')
        admin.execute(f'CREATE DATABASE "{full}"')
    _made.append(full)
    if keep:
        _kept.add(full)
    return _conninfo(full)


def _drop_databases(names: list[str], keep: set[str]) -> None:
    names = [n for n in dict.fromkeys(names) if n not in keep]
    if not names:
        return
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        for full in names:
            # FORCE ends a connection that a fixture left open.
            admin.execute(f'DROP DATABASE IF EXISTS "{full}" WITH (FORCE)')


# Autouse fixtures start before the other fixtures of their scope and stop after them. So
# each one sees only the databases that its own scope made, and it drops them when the
# connections of those fixtures are closed.
@pytest.fixture(scope="session", autouse=True)
def _drop_session_databases():
    yield
    _drop_databases(_made, set())


@pytest.fixture(scope="module", autouse=True)
def _drop_module_databases():
    start = len(_made)
    yield
    _drop_databases(_made[start:], _kept)


@pytest.fixture(autouse=True)
def _drop_test_databases():
    start = len(_made)
    yield
    _drop_databases(_made[start:], _kept)


def _migrate_upto(conn: psycopg.Connection, tmp_path: Path, upto: int) -> None:
    """Copy the migrations up to number `upto` to a folder, and apply them."""
    folder = tmp_path / f"migrations_{upto}"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir()
    for f in (ROOT / "migrations").glob("[0-9]*_*.sql"):
        if int(f.name[:4]) <= upto:
            shutil.copy(f, folder / f.name)
    migrate(conn, folder)


@pytest.fixture(scope="session", autouse=True)
def test_license():
    """A valid test license that raises the key limit and the user limit of the session.

    Part 3 of the open-source release plan puts a limit in the code: without a valid
    license the store holds at most five active agent keys. The seed of every test world
    makes five, so a test that makes a key would hit the limit. Step 7 of the multi-user
    plan adds the user limit: without a valid license the store holds one active user,
    and the tests make a second user in the web tests and in the multi-user tests. The
    fixture holds a test license with a high number for both limits, so the existing
    tests test what they test and the multi-user pages start in the tests. The license
    holds no features, so the audit stays off unless a test sets the old switch. The
    license tests (test_license.py) clear or change the token for their cases.
    """
    import base64
    import json

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    folder = Path(tempfile.mkdtemp(prefix="kenweave-test-license-"))
    path = folder / "public_key.txt"
    path.write_text(base64.b64encode(key.public_key().public_bytes_raw()).decode() + "\n")

    data = {
        "customer": "test",
        "plan": "test",
        "features": [],
        "agent_keys": 100,
        "users": 100,
        "end_date": "2099-12-31",
    }
    payload = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    encoded_payload = base64.urlsafe_b64encode(payload).decode()
    encoded_signature = base64.urlsafe_b64encode(key.sign(payload)).decode()
    token = f"{encoded_payload}.{encoded_signature}"

    saved_token = os.environ.get("KENWEAVE_LICENSE_KEY")
    saved_path = os.environ.get("KENWEAVE_LICENSE_PUBLIC_KEY_PATH")
    os.environ["KENWEAVE_LICENSE_KEY"] = token
    os.environ["KENWEAVE_LICENSE_PUBLIC_KEY_PATH"] = str(path)
    yield
    if saved_token is None:
        os.environ.pop("KENWEAVE_LICENSE_KEY", None)
    else:
        os.environ["KENWEAVE_LICENSE_KEY"] = saved_token
    if saved_path is None:
        os.environ.pop("KENWEAVE_LICENSE_PUBLIC_KEY_PATH", None)
    else:
        os.environ["KENWEAVE_LICENSE_PUBLIC_KEY_PATH"] = saved_path


@dataclass
class World:
    conninfo: str
    ids: dict[str, str]

    @property
    def db_settings(self) -> dict[str, str]:
        """The settings of this database, the way the store reads them. The tests use
        them to fill the environment of a pool or a subprocess that reads the
        settings, not a connection."""
        val = conninfo_to_dict(self.conninfo)
        return {
            "KENWEAVE_DB_HOST": val["host"],
            "KENWEAVE_DB_PORT": val["port"],
            "KENWEAVE_DB_NAME": val["dbname"],
            "KENWEAVE_DB_USER": val["user"],
            "KENWEAVE_DB_PASSWORD": val.get("password", ""),
        }

    def name_of(self, entity_id: str) -> str:
        for short, value in self.ids.items():
            if value == entity_id and not short.startswith(("label:", "key:", "user:")):
                return short
        raise KeyError(entity_id)


def set_db_settings(monkeypatch, world: World) -> None:
    """Put the database settings of the world in the environment of the test process.
    For a pool or a subprocess that reads the settings, not a connection."""
    for name, value in world.db_settings.items():
        monkeypatch.setenv(name, value)


@pytest.fixture(scope="session")
def world() -> World:
    conninfo = _fresh_database("people_test", keep=True)
    with psycopg.connect(conninfo, row_factory=dict_row) as conn:
        migrate(conn)
        ids = seed.load(conn)
    return World(conninfo, ids)


@pytest.fixture
def conn(world: World):
    with psycopg.connect(world.conninfo, row_factory=dict_row) as connection:
        yield connection
        connection.rollback()


@pytest.fixture
def ids(world: World) -> dict[str, str]:
    return world.ids


@pytest.fixture
def scope_of(conn):
    def get(name: str) -> Scope:
        found = authenticate(conn, seed.DEV_KEYS[name])
        assert found is not None
        return found

    return get


@pytest.fixture
def custom_scope(conn):
    """Make a scope that sees exactly the given entities. Use it for leak-rule cases."""

    def make(ids: dict[str, str], visible: list[str], fields=("relations", "gender"), write=False):
        # The label and the key belong to the one user of the world (migration
        # 0030): every label is a private label of that user, and every key has a
        # user. The scope gets the user_id, as the scopes of the store do. The ids
        # dict of the caller holds the entities of the case only, so the user comes
        # from the database.
        user_id = str(conn.execute("SELECT id FROM users").fetchone()["id"])
        label = conn.execute(
            "INSERT INTO entities (type, display_name) VALUES ('label', %s) RETURNING id",
            (f"test-{uuid.uuid4()}",),
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO label_access (label_id, kind, owner_id) VALUES (%s, 'private', %s)",
            (label, user_id),
        )
        for short in visible:
            conn.execute(
                "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
                (ids[short], label),
            )
        key = conn.execute(
            "INSERT INTO keys (name, key_hash, access, default_label_id, fields, user_id)"
            " VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
            (
                f"k-{uuid.uuid4()}",
                uuid.uuid4().hex,
                "write" if write else "read",
                label if write else None,
                list(fields),
                user_id,
            ),
        ).fetchone()["id"]
        conn.execute("INSERT INTO key_labels (key_id, label_id) VALUES (%s, %s)", (key, label))
        return Scope(
            key_id=str(key),
            name="custom",
            can_write=write,
            default_label_id=str(label) if write else None,
            label_ids=(str(label),),
            fields=frozenset(fields),
            user_id=user_id,
        )

    return make


def make_key(
    conn,
    name: str,
    user_id: str | None = None,
    *,
    access: str = "read",
    key_hash: str | None = None,
    fields=(),
    default_label_id: str | None = None,
    kind: str = "agent",
    person_id: str | None = None,
    labels=(),
    active: bool = True,
) -> str:
    """Make a key row for one user, as the tests did with a direct INSERT before
    migration 0030 (step 1 of the multi-user plan). One shared helper keeps the
    test diff small.

    Without a user_id the key belongs to the one user of the database. Each entry
    of `labels` gets a key_labels row. The function returns the ID of the key.
    The database must run migration 0030 or later; the migration tests that run
    an older migration keep their direct INSERTs.
    """
    if user_id is None:
        row = conn.execute("SELECT id FROM users").fetchone()
        assert row is not None, "the database has no user; give the user_id"
        user_id = str(row["id"])
    if key_hash is None:
        key_hash = uuid.uuid4().hex
    row = conn.execute(
        "INSERT INTO keys (name, key_hash, access, kind, default_label_id, fields,"
        " person_id, active, user_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " RETURNING id",
        (name, key_hash, access, kind, default_label_id, list(fields), person_id, active, user_id),
    ).fetchone()
    key_id = str(row["id"])
    for label_id in labels:
        conn.execute(
            "INSERT INTO key_labels (key_id, label_id) VALUES (%s, %s)", (key_id, label_id)
        )
    return key_id


@pytest.fixture
def names(world: World):
    """Turn a related() answer into a set of short names."""

    def convert(answer: dict) -> set[str]:
        return {world.name_of(r["person"]["id"]) for r in answer["items"]}

    return convert


# --- the login of the web tests (step 2) -------------------------------------------------
#
# The web app acts through sessions, not through a key header. The web tests make
# a user whose web key copies the scope of an old key, give it the dev password,
# and log the client in through the real login route.


def web_user(pool, key_value: str, cache: dict) -> tuple[str, str]:
    """A user for a session that acts through the scope of the key with the given
    value. Return (login_name, password). The caller holds the cache: the helper
    makes each user once per key value.

    Two paths, as the store does it (step 2):

    - The key is of the kind person and belongs to a user that already holds a
      web key with the same scope (labels, access, fields, default label): the
      session acts through that web key, and the login is the user of the key.
      This is the seed user `owner` with its `ui` key: the user owns the labels,
      so the admin pages work. An agent key never takes this path: the cap of
      step 1 gives its session the role member.
    - Otherwise the helper makes a new user whose web key copies the scope of the
      key, and sets the dev password of the seed. An agent key acts as member.
      A person key takes the role of its user."""
    if key_value in cache:
        return cache[key_value]
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT k.id, k.kind, k.access, k.fields, k.default_label_id, k.user_id,"
            " u.login_name, u.role AS user_role, u.password_hash"
            " FROM keys k JOIN users u ON u.id = k.user_id"
            " WHERE k.key_hash = %s",
            (hash_key(key_value),),
        ).fetchone()
        assert row is not None, "the key value is not in the database"
        src_labels = {
            str(r["label_id"])
            for r in conn.execute("SELECT label_id FROM key_labels WHERE key_id = %s", (row["id"],))
        }
        web = conn.execute(
            "SELECT k.access, k.fields, k.default_label_id,"
            " coalesce(array_agg(kl.label_id) FILTER (WHERE kl.label_id IS NOT NULL),"
            " '{}') AS labels"
            " FROM keys k LEFT JOIN key_labels kl ON kl.key_id = k.id"
            " WHERE k.user_id = %s AND k.is_web_key"
            " GROUP BY k.id",
            (row["user_id"],),
        ).fetchone()
        if (
            web is not None
            and row["kind"] == "person"
            and {str(x) for x in web["labels"]} == src_labels
            and set(web["fields"]) == set(row["fields"])
            and web["access"] == row["access"]
            and (str(web["default_label_id"]) if web["default_label_id"] else None)
            == (str(row["default_label_id"]) if row["default_label_id"] else None)
        ):
            # The user of the key holds a web key with the same scope: log in as
            # this user. The seed user holds the dev password of the seed.
            if row["password_hash"] is None:
                conn.execute(
                    "UPDATE users SET password_hash = %s WHERE id = %s",
                    (login.hash_password(seed.DEV_PASSWORD), row["user_id"]),
                )
                conn.commit()
            cache[key_value] = (row["login_name"], seed.DEV_PASSWORD)
            return cache[key_value]
        role = "member" if row["kind"] == "agent" else row["user_role"]
        login_name = f"webtest-{uuid.uuid4().hex[:10]}"
        user_id = add_user(conn, login=login_name, full_name="Web Test", role=role)
        conn.execute(
            "UPDATE keys SET access = %s, fields = %s, default_label_id = %s"
            " WHERE user_id = %s AND is_web_key",
            (row["access"], list(row["fields"]), row["default_label_id"], user_id),
        )
        web_key_id = conn.execute(
            "SELECT id FROM keys WHERE user_id = %s AND is_web_key", (user_id,)
        ).fetchone()["id"]
        conn.execute("DELETE FROM key_labels WHERE key_id = %s", (web_key_id,))
        # The labels of the source key are private labels of its user. The new user
        # can hold them only when the label is shared and the new user is an active
        # member, as the guard on key_labels (migration 0032) holds. The helper makes
        # each label shared, gives its own user the role admin, so the user keeps the
        # label, and gives the new user the role member. This is the bridge of the
        # single-user seed into the multi-user world, and it is idempotent: a label
        # that is shared already keeps its state, and a member row stays.
        src_rows = conn.execute(
            "SELECT label_id FROM key_labels WHERE key_id = %s", (row["id"],)
        ).fetchall()
        for r in src_rows:
            conn.execute(
                "UPDATE label_access SET kind = 'shared' WHERE label_id = %s AND kind = 'private'",
                (r["label_id"],),
            )
            conn.execute(
                "INSERT INTO label_members (label_id, user_id, role) VALUES (%s, %s, 'admin')"
                " ON CONFLICT DO NOTHING",
                (r["label_id"], row["user_id"]),
            )
            conn.execute(
                "INSERT INTO label_members (label_id, user_id, role) VALUES (%s, %s, 'member')"
                " ON CONFLICT DO NOTHING",
                (r["label_id"], user_id),
            )
        conn.execute(
            "INSERT INTO key_labels (key_id, label_id)"
            " SELECT %s, label_id FROM key_labels WHERE key_id = %s",
            (web_key_id, row["id"]),
        )
        conn.execute(
            "UPDATE users SET password_hash = %s WHERE id = %s",
            (login.hash_password(seed.DEV_PASSWORD), user_id),
        )
        conn.commit()
    cache[key_value] = (login_name, seed.DEV_PASSWORD)
    return cache[key_value]


def login_as(client, login_name: str, password: str, origin: str) -> None:
    """Log the client in through the real login route (step 2). The login page
    gives the bootstrap token of the anonymous form."""
    html = client.get("/login").text
    match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', html)
    assert match
    answer = client.post(
        "/login",
        data={"csrf_token": match.group(1), "login_name": login_name, "password": password},
        headers={"Origin": origin},
    )
    assert answer.status_code == 303, answer.text
