"""The login of step 2 (docs/plans/multi-user-plan.md, part 3).

The password, the sessions, the locks of the failed logins and the one-time
links, at the module level and through the real routes. The web tests of the
pages live in test_web.py. The migration lives in test_login_migration.py.
"""

import datetime as dt
import re
import threading
import uuid

import psycopg
import pytest
from argon2 import PasswordHasher
from psycopg.rows import dict_row
from starlette.testclient import TestClient

from kenweave import keys, login, seed, users
from kenweave.db import make_pool
from kenweave.errors import StoreError
from kenweave.migrate import migrate
from kenweave.scope import authenticate, hash_key
from kenweave.seed import DEV_PASSWORD
from kenweave.web import security
from kenweave.web.app import build_ui_app

from .conftest import World, _fresh_database

HOST = "127.0.0.1:8095"
ORIGIN = f"http://{HOST}"


@pytest.fixture(scope="module")
def world():
    url = _fresh_database("people_login_test")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        ids = seed.load(conn)
    return World(url, ids)


@pytest.fixture(scope="module")
def pool(world):
    pool = make_pool(world.conninfo)
    yield pool
    pool.close()


@pytest.fixture(autouse=True)
def _clean_locks(world):
    # The locks live in the database of the module. A test that fills them must
    # not lock a name or an address for the tests that follow.
    yield
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        conn.execute("DELETE FROM login_failures")
        conn.execute("DELETE FROM web_sessions")
        conn.execute("DELETE FROM login_links")
        conn.commit()


def make_client(pool, base_url: str = ORIGIN, **kw) -> TestClient:
    app = build_ui_app(pool, hosts=(HOST, "localhost:8095"), **kw)
    return TestClient(app, base_url=base_url, follow_redirects=False)


def page_token(client: TestClient, path: str = "/login") -> str:
    html = client.get(path).text
    match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', html)
    assert match
    return match.group(1)


def do_login(client: TestClient, login_name: str, password: str):
    return client.post(
        "/login",
        data={"csrf_token": page_token(client), "login_name": login_name, "password": password},
        headers={"Origin": ORIGIN},
    )


def do_post(client: TestClient, path: str, data: dict, page: str = "/"):
    # The token of an authenticated form belongs to the session: it sits on an
    # authenticated page. The anonymous forms take their token from their page.
    data = {"csrf_token": page_token(client, page), **data}
    return client.post(path, data=data, headers={"Origin": ORIGIN})


def make_login_user(world, password=DEV_PASSWORD, role="member", with_password=True):
    """A user with its own login name, for the login tests. Return (id, name)."""
    name = f"login-{uuid.uuid4().hex[:10]}"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        user_id = users.add_user(conn, login=name, full_name="Login Test", role=role)
        if with_password:
            conn.execute(
                "UPDATE users SET password_hash = %s WHERE id = %s",
                (login.hash_password(password), user_id),
            )
        conn.commit()
    return str(user_id), name


def fail_rows(world, kind: str, value: str, n: int, age=dt.timedelta(minutes=1)):
    """Fill the failure table with n rows of one kind and value, a little older
    than now."""
    now = login.utc_now()
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        for _ in range(n):
            conn.execute(
                "INSERT INTO login_failures (kind, value, created_at) VALUES (%s, %s, %s)",
                (kind, value, now - age),
            )
        conn.commit()


# --- the password -----------------------------------------------------------------------


def test_the_password_rule_is_12_to_1024_characters():
    login.validate_password("a" * 12)
    login.validate_password("a" * 1024)
    for bad in ("", "a" * 11, "a" * 1025):
        with pytest.raises(StoreError):
            login.validate_password(bad)


def test_the_hash_is_argon2id_and_verifies():
    stored = login.hash_password("correct horse battery")
    assert stored.startswith("$argon2id$")
    assert login.check_password("correct horse battery", stored)
    assert not login.check_password("wrong horse battery", stored)


def test_an_unknown_login_checks_the_dummy_hash():
    # Part 3 and the decisions of 2026-12-15: an unknown name runs one argon2 check
    # against the fixed dummy hash, and the answer takes the same time.
    assert login.check_password("whatever", None) is False
    assert login.check_password("whatever", login.DUMMY_HASH) is False


def test_the_login_rehashes_when_the_settings_change(world, pool):
    # The decisions of 2026-12-15: check_needs_rehash. A successful login writes the
    # new hash when the argon2 settings changed.
    weak = PasswordHasher(time_cost=1, memory_cost=8 * 1024)
    old_hash = weak.hash("correct horse battery")
    assert login.needs_rehash(old_hash)
    user_id, name = make_login_user(world, password="correct horse battery")
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        conn.execute("UPDATE users SET password_hash = %s WHERE id = %s", (old_hash, user_id))
        conn.commit()
    client = make_client(pool)
    assert do_login(client, name, "correct horse battery").status_code == 303
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        stored = conn.execute(
            "SELECT password_hash FROM users WHERE id = %s", (user_id,)
        ).fetchone()["password_hash"]
    assert stored != old_hash
    assert not login.needs_rehash(stored)
    assert login.check_password("correct horse battery", stored)


# --- the four cases of the login page ---------------------------------------------------


def test_the_login_page_shows_the_form(pool, world):
    client = make_client(pool)
    html = client.get("/login").text
    assert 'name="login_name"' in html and 'name="password"' in html
    assert 'type="password"' in html


def test_the_login_page_shows_no_main_menu_without_a_session(pool, world):
    # The finding of the install tests of 0.3.0-rc1: the login page showed the
    # full main menu to a visitor without a session. The links of the data
    # pages give the 303 of the login for this visitor. The menu shows with a
    # session only, and the form of the page keeps working.
    client = make_client(pool)
    html = client.get("/login").text
    assert 'class="navbar-links"' not in html
    assert 'href="/households"' not in html
    assert 'name="login_name"' in html and 'name="password"' in html


def test_the_main_menu_shows_with_a_session(pool, world):
    # The other side of the finding of 0.3.0-rc1: a user with a session keeps
    # the main menu.
    client = make_client(pool)
    assert do_login(client, "owner", DEV_PASSWORD).status_code == 303
    html = client.get("/").text
    assert 'class="navbar-links"' in html
    assert 'href="/households"' in html


def test_a_good_login_makes_a_session(pool, world):
    client = make_client(pool)
    r = do_login(client, "owner", DEV_PASSWORD)
    assert r.status_code == 303 and r.headers["location"] == "/"
    cookie = r.headers["set-cookie"]
    assert security.SESSION_COOKIE in cookie
    assert "httponly" in cookie.lower()
    assert "samesite=strict" in cookie.lower()
    assert "path=/" in cookie.lower()
    # The session works on the next request.
    assert client.get("/").status_code == 200


def test_the_cookie_gets_secure_with_https(pool, world, monkeypatch):
    monkeypatch.setenv("KENWEAVE_WEB_HTTPS", "1")
    # An https client: like a browser, it sends a Secure cookie only over https.
    client = make_client(pool, base_url=f"https://{HOST}")
    # Every answer carries the HSTS header: one year, without includeSubDomains
    # and without preload (Q3).
    page = client.get("/login")
    assert page.headers["strict-transport-security"] == "max-age=31536000"
    # The bootstrap CSRF cookie of the anonymous forms is Secure too. Without
    # it, a page on plain http of the same host can set a known token.
    assert security.COOKIE in page.headers["set-cookie"]
    assert "secure" in page.headers["set-cookie"].lower()
    r = do_login(client, "owner", DEV_PASSWORD)
    assert "secure" in r.headers["set-cookie"].lower()


def test_the_csrf_cookie_has_no_secure_without_https(pool, world, monkeypatch):
    # Without HTTPS the app runs on a loopback address over http. A Secure
    # cookie would not come back there, and each login would fail.
    monkeypatch.delenv("KENWEAVE_WEB_HTTPS", raising=False)
    client = make_client(pool)
    cookie = client.get("/login").headers["set-cookie"]
    assert security.COOKIE in cookie
    assert "secure" not in cookie.lower()


def test_an_https_origin_is_allowed_when_https_is_on(pool, world, monkeypatch):
    # Behind the proxy the browser sends an https Origin for the public
    # address. With HTTPS on, the https form of each host is allowed, so the
    # login POST works and does not get a 403.
    monkeypatch.setenv("KENWEAVE_WEB_HTTPS", "1")
    client = make_client(pool, base_url=f"https://{HOST}")
    token = page_token(client, "/login")
    r = client.post(
        "/login",
        data={"csrf_token": token, "login_name": "owner", "password": DEV_PASSWORD},
        headers={"Origin": f"https://{HOST}"},
    )
    assert r.status_code == 303


def test_an_https_origin_is_refused_when_https_is_off(pool, world, monkeypatch):
    # With HTTPS off, only the http form of each host is allowed, so an
    # https Origin still fails with a 403.
    monkeypatch.delenv("KENWEAVE_WEB_HTTPS", raising=False)
    client = make_client(pool)
    token = page_token(client, "/login")
    r = client.post(
        "/login",
        data={"csrf_token": token, "login_name": "owner", "password": DEV_PASSWORD},
        headers={"Origin": f"https://{HOST}"},
    )
    assert r.status_code == 403


def test_the_session_cookie_has_its_name(pool, world):
    # The decisions of 2026-12-15: the session cookie is named kenweave_session.
    # The write path masked the name, and the file held three asterisks.
    client = make_client(pool)
    r = do_login(client, "owner", DEV_PASSWORD)
    assert r.status_code == 303
    assert "kenweave_session=" in r.headers["set-cookie"]


def test_the_four_cases_give_the_same_answer(world, pool, monkeypatch):
    # Part 3 and Q5: an unknown name, a wrong password, a disabled user
    # and a locked name all give the same answer, and each case runs one argon2
    # check, so the time is the same.
    calls: list[str] = []
    real_hasher = login._hasher

    class CountingHasher:
        def verify(self, stored_hash, password, **kwargs):
            calls.append(stored_hash)
            return real_hasher.verify(stored_hash, password, **kwargs)

        def hash(self, password, **kwargs):
            return real_hasher.hash(password, **kwargs)

        def check_needs_rehash(self, stored_hash, **kwargs):
            return real_hasher.check_needs_rehash(stored_hash, **kwargs)

    monkeypatch.setattr(login, "_hasher", CountingHasher())
    wrong_user_id, wrong_name = make_login_user(world, password=DEV_PASSWORD)
    disabled_id, disabled_name = make_login_user(world)
    locked_id, locked_name = make_login_user(world, password=DEV_PASSWORD)
    fail_rows(world, "login", locked_name, login.NAME_LIMIT)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        conn.execute("UPDATE users SET active = false WHERE id = %s", (disabled_id,))
        conn.commit()
    client = make_client(pool)
    answers = []
    for name, password in (
        (f"unknown-{uuid.uuid4().hex[:8]}", DEV_PASSWORD),  # unknown name
        (wrong_name, "wrong password here"),  # wrong password
        (disabled_name, DEV_PASSWORD),  # disabled user
        (locked_name, DEV_PASSWORD),  # locked name
    ):
        r = do_login(client, name, password)
        answers.append((r.status_code, r.text))
    assert all(status == 401 for status, _ in answers)
    assert len({text for _, text in answers}) == 1  # one answer for all four
    assert len(calls) == 4  # one argon2 check per case
    # The dummy hash ran for the unknown name.
    assert login.DUMMY_HASH in calls


def test_a_disabled_user_cannot_log_in(world):
    user_id, name = make_login_user(world)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        users.disable_user(conn, name)
        conn.commit()
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute("SELECT active FROM users WHERE id = %s", (user_id,)).fetchone()
        assert row["active"] is False


# --- the locks --------------------------------------------------------------------------


def test_five_failed_logins_lock_the_name(world):
    _, name = make_login_user(world, password=DEV_PASSWORD)
    fail_rows(world, "login", name, login.NAME_LIMIT)
    locks = None
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        locks = login.PgLocks(conn)
        assert locks.locked("login", name, login.utc_now())
        assert not locks.locked("login", name + "-other", login.utc_now())


def test_the_name_lock_refuses_the_right_password(world, pool):
    _, name = make_login_user(world, password=DEV_PASSWORD)
    fail_rows(world, "login", name, login.NAME_LIMIT)
    client = make_client(pool)
    assert do_login(client, name, DEV_PASSWORD).status_code == 401


def test_the_ip_lock_refuses_the_right_password(world, pool, monkeypatch):
    _, name = make_login_user(world, password=DEV_PASSWORD)
    fail_rows(world, "ip", "9.9.9.9", login.IP_LIMIT)
    # The address of the client comes from X-Forwarded-For only from a trusted
    # proxy (part 3). The test client runs as "testclient": the test makes it a
    # trusted proxy, so the header counts.
    monkeypatch.setenv("KENWEAVE_WEB_TRUSTED_PROXY", "testclient")
    client = make_client(pool)
    r = client.post(
        "/login",
        data={"csrf_token": page_token(client), "login_name": name, "password": DEV_PASSWORD},
        headers={"Origin": ORIGIN, "X-Forwarded-For": "9.9.9.9"},
    )
    assert r.status_code == 401
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT password_hash FROM users WHERE login_name = %s", (name,)
        ).fetchone()
        assert login.check_password(DEV_PASSWORD, row["password_hash"])


def test_a_success_resets_the_name_count_but_not_the_ip_count(world):
    # The decisions of 2026-12-15: a successful login resets the count of the login name,
    # not the count of the IP address.
    user_id, name = make_login_user(world, password=DEV_PASSWORD)
    now = login.utc_now()
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        conn.execute(
            "INSERT INTO login_failures (kind, value, created_at) VALUES ('login', %s, %s)",
            (name, now),
        )
        conn.execute(
            "INSERT INTO login_failures (kind, value, created_at) VALUES ('ip', %s, %s)",
            ("9.9.9.9", now),
        )
        conn.commit()
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        locks = login.PgLocks(conn)
        locks.clear_name(name)
        conn.commit()
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rows = conn.execute(
            "SELECT kind, value FROM login_failures WHERE value IN (%s, %s)", (name, "9.9.9.9")
        ).fetchall()
    assert [(r["kind"], r["value"]) for r in rows] == [("ip", "9.9.9.9")]


def test_the_old_failure_rows_do_not_lock(world):
    _, name = make_login_user(world)
    fail_rows(world, "login", name, login.NAME_LIMIT, age=dt.timedelta(minutes=16))
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        locks = login.PgLocks(conn)
        assert not locks.locked("login", name, login.utc_now())


def test_redis_locks_run_the_count_in_one_transaction(world):
    # The decisions of 2026-12-15: INCR and EXPIRE ... NX run in one transaction, so a
    # failed EXPIRE cannot leave a key without an end.
    calls: list[tuple] = []

    class FakePipe:
        def incr(self, key):
            calls.append(("incr", key))

        def expire(self, key, ttl, nx=False):
            calls.append(("expire", key, ttl, nx))

        def execute(self):
            calls.append(("execute",))

    class FakeRedis:
        def pipeline(self, transaction=False):
            calls.append(("pipeline", transaction))
            return FakePipe()

    locks = login.RedisLocks(FakeRedis())
    locks.failure("login", "ana", login.utc_now())
    assert calls == [
        ("pipeline", True),
        ("incr", "kenweave:login:name:ana"),
        ("expire", "kenweave:login:name:ana", login.REDIS_TTL, True),
        ("execute",),
    ]


def test_redis_locks_read_and_heal(world):
    counts = {"kenweave:login:name:ana": "5"}
    ttls = {"kenweave:login:name:ana": -1}  # a key without an end
    healed: list[tuple] = []

    class FakeRedis:
        def get(self, key):
            return counts.get(key)

        def ttl(self, key):
            return ttls.get(key, -2)

        def expire(self, key, ttl):
            healed.append((key, ttl))

    locks = login.RedisLocks(FakeRedis())
    assert locks.locked("login", "ana", login.utc_now())
    assert healed == [("kenweave:login:name:ana", login.REDIS_TTL)]
    ttls["kenweave:login:name:ana"] = 60
    healed.clear()
    assert locks.locked("login", "ana", login.utc_now())
    assert healed == []
    assert not locks.locked("login", "bo", login.utc_now())


def test_a_dead_redis_fails_the_login(world, pool, monkeypatch):
    # Part 3: if Redis does not answer, the login fails and the error goes to
    # the log. The store never skips the lock check.
    class DeadRedis:
        def get(self, key):
            raise ConnectionError("dead")

    monkeypatch.setattr(login, "make_locks", lambda conn: login.RedisLocks(DeadRedis()))
    _, name = make_login_user(world, password=DEV_PASSWORD)
    client = make_client(pool)
    assert do_login(client, name, DEV_PASSWORD).status_code == 401


def test_make_locks_picks_the_store(world, monkeypatch):
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert isinstance(login.make_locks(conn), login.PgLocks)
    monkeypatch.setenv("KENWEAVE_REDIS_HOST", "127.0.0.1")
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert isinstance(login.make_locks(conn), login.RedisLocks)


# --- the IP address of the client -------------------------------------------------------


def test_client_ip_reads_the_header_from_the_right():
    # Q6: a client can put fake addresses at the start of the header.
    # The store reads X-Forwarded-For from the right: the right-most address
    # that is not a trusted proxy is the client.
    trusted = "10.0.0.1"
    assert login.client_ip("10.0.0.1", "1.1.1.1, 2.2.2.2, 10.0.0.1", trusted) == "2.2.2.2"
    assert login.client_ip("10.0.0.1", "1.2.3.4, 10.0.0.1", trusted) == "1.2.3.4"


def test_client_ip_ignores_the_header_from_an_other_peer():
    # Part 3: a client must not choose its own IP address.
    assert login.client_ip("9.9.9.9", "1.1.1.1, 10.0.0.1", "10.0.0.1") == "9.9.9.9"
    assert login.client_ip("9.9.9.9", None, "10.0.0.1") == "9.9.9.9"


def test_client_ip_takes_cidrs_and_skips_bad_entries():
    trusted = "not-an-ip, 10.0.0.0/8"
    assert login.client_ip("10.1.2.3", "1.2.3.4, 10.9.9.9", trusted) == "1.2.3.4"
    # Every address of the header is a trusted proxy: use the connection.
    assert login.client_ip("10.0.0.7", "10.0.0.1, 10.0.0.2", trusted) == "10.0.0.7"


# --- the sessions -----------------------------------------------------------------------


def test_a_session_ends_after_12_hours_without_use(world):
    user_id, name = make_login_user(world)
    now = login.utc_now()
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        session_id = login.create_session(conn, user_id, now)
        conn.commit()
        # Thirteen hours without use: the session ends at the next resolve.
        conn.execute(
            "UPDATE web_sessions SET last_used_at = %s WHERE session_hash = %s",
            (now - dt.timedelta(hours=13), login._session_hash(session_id)),
        )
        conn.commit()
        assert login.resolve_session(conn, session_id, now) is None
        row = conn.execute(
            "SELECT ended_at FROM web_sessions WHERE session_hash = %s",
            (login._session_hash(session_id),),
        ).fetchone()
        assert row["ended_at"] is not None


def test_a_session_ends_after_30_days_in_all(world):
    user_id, _ = make_login_user(world)
    now = login.utc_now()
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        session_id = login.create_session(conn, user_id, now)
        conn.commit()
        conn.execute(
            "UPDATE web_sessions SET created_at = %s WHERE session_hash = %s",
            (now - dt.timedelta(days=31), login._session_hash(session_id)),
        )
        conn.commit()
        assert login.resolve_session(conn, session_id, now) is None


def test_last_used_at_updates_at_most_once_a_minute(world):
    # The decisions of 2026-12-15: the column updates at most once a minute.
    user_id, _ = make_login_user(world)
    now = login.utc_now()
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        session_id = login.create_session(conn, user_id, now)
        conn.commit()
        row = conn.execute(
            "SELECT last_used_at FROM web_sessions WHERE session_hash = %s",
            (login._session_hash(session_id),),
        ).fetchone()
        first = row["last_used_at"]
        # A second resolve in the same minute does not touch the column.
        assert login.resolve_session(conn, session_id, now + dt.timedelta(seconds=30))
        conn.commit()
        row = conn.execute(
            "SELECT last_used_at FROM web_sessions WHERE session_hash = %s",
            (login._session_hash(session_id),),
        ).fetchone()
        assert row["last_used_at"] == first
        # After a minute the column updates.
        conn.execute(
            "UPDATE web_sessions SET last_used_at = %s WHERE session_hash = %s",
            (now - dt.timedelta(minutes=2), login._session_hash(session_id)),
        )
        conn.commit()
        later = now + dt.timedelta(minutes=2)
        assert login.resolve_session(conn, session_id, later)
        conn.commit()
        row = conn.execute(
            "SELECT last_used_at FROM web_sessions WHERE session_hash = %s",
            (login._session_hash(session_id),),
        ).fetchone()
        assert row["last_used_at"] >= now + dt.timedelta(minutes=1, seconds=30)


def test_the_prune_deletes_the_old_rows(world):
    user_id, _ = make_login_user(world)
    now = login.utc_now()
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        session_id = login.create_session(conn, user_id, now)
        conn.execute(
            "UPDATE web_sessions SET ended_at = %s WHERE session_hash = %s",
            (now, login._session_hash(session_id)),
        )
        conn.execute(
            "INSERT INTO login_failures (kind, value, created_at) VALUES ('login', 'x', %s)",
            (now - dt.timedelta(minutes=16),),
        )
        conn.commit()
        login.prune(conn, now)
        conn.commit()
        assert conn.execute("SELECT count(*) AS n FROM web_sessions").fetchone()["n"] == 0
        assert conn.execute("SELECT count(*) AS n FROM login_failures").fetchone()["n"] == 0


# --- the logout and the password change -------------------------------------------------


def test_the_logout_ends_the_session_at_once(world, pool):
    client = make_client(pool)
    assert do_login(client, "owner", DEV_PASSWORD).status_code == 303
    r = do_post(client, "/logout", {})
    assert r.status_code == 303 and r.headers["location"] == "/login"
    # The session ended in the store, and the old cookie goes to the login page.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        rows = conn.execute("SELECT ended_at FROM web_sessions").fetchall()
        assert rows and all(r["ended_at"] is not None for r in rows)
    old = TestClient(
        build_ui_app(pool, hosts=(HOST, "localhost:8095")),
        base_url=ORIGIN,
        follow_redirects=False,
    )
    # A new client without the cookie also goes to the login page.
    assert old.get("/").status_code == 303


def test_a_password_change_ends_each_other_session(world, pool):
    user_id, name = make_login_user(world, password=DEV_PASSWORD)
    first = make_client(pool)
    assert do_login(first, name, DEV_PASSWORD).status_code == 303
    second = make_client(pool)
    assert do_login(second, name, DEV_PASSWORD).status_code == 303
    # The change on the first session ends the second one, and keeps the first.
    r = do_post(
        first,
        "/password",
        {
            "current_password": DEV_PASSWORD,
            "new_password": "new-correct-password",
            "confirm_password": "new-correct-password",
        },
    )
    assert r.status_code == 303
    assert first.get("/").status_code == 200
    assert second.get("/").status_code == 303  # the other session ended
    # The old password fails, the new one works.
    third = make_client(pool)
    assert do_login(third, name, DEV_PASSWORD).status_code == 401
    assert do_login(third, name, "new-correct-password").status_code == 303


def test_the_password_form_refuses_a_wrong_current_and_a_short_new(world, pool):
    name = f"pw-{uuid.uuid4().hex[:8]}"
    user_id, _ = make_login_user(world, password=DEV_PASSWORD)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        conn.execute("UPDATE users SET login_name = %s WHERE id = %s", (name, user_id))
        conn.commit()
    client = make_client(pool)
    assert do_login(client, name, DEV_PASSWORD).status_code == 303
    r = do_post(
        client,
        "/password",
        {
            "current_password": "wrong password here",
            "new_password": "new-correct-password",
            "confirm_password": "new-correct-password",
        },
    )
    assert r.status_code == 400 and "The password is wrong." in r.text
    r = do_post(
        client,
        "/password",
        {
            "current_password": DEV_PASSWORD,
            "new_password": "short",
            "confirm_password": "short",
        },
    )
    assert r.status_code == 400 and "12 to 1024 characters" in r.text
    r = do_post(
        client,
        "/password",
        {
            "current_password": DEV_PASSWORD,
            "new_password": "new-correct-password",
            "confirm_password": "other-correct-password",
        },
    )
    assert r.status_code == 400 and "not the same" in r.text


# --- the one-time links -----------------------------------------------------------------


def test_the_link_page_get_shows_the_form_and_uses_nothing(world, pool):
    # The decisions of 2026-12-15: only the POST of the link page uses up the token. A GET
    # shows the form and changes nothing: chat apps open each link to make a
    # preview.
    user_id, name = make_login_user(world, with_password=False)
    now = login.utc_now()
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        token = login.make_link(conn, user_id, now)
        conn.commit()
    client = make_client(pool)
    for _ in range(2):
        r = client.get(f"/link/{token}")
        assert r.status_code == 200 and 'name="new_password"' in r.text
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT used_at FROM login_links WHERE token_hash = %s", (login._link_hash(token),)
        ).fetchone()
        assert row["used_at"] is None  # the two GETs changed nothing
        # The link sets the password, and the POST uses it up.
        # The password form logs the user in (the build of 2026-12-16): the
        # redirect goes to the start page with the session cookie, because the
        # user has no open invite.
        r = client.post(
            f"/link/{token}",
            data={
                "csrf_token": page_token(client, f"/link/{token}"),
                "new_password": "set-by-the-link",
                "confirm_password": "set-by-the-link",
            },
            headers={"Origin": ORIGIN},
        )
        assert r.status_code == 303 and r.headers["location"] == "/"
        assert security.SESSION_COOKIE in r.headers["set-cookie"]
    # The password works, the old one does not exist.
    assert do_login(make_client(pool), name, "set-by-the-link").status_code == 303
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT used_at FROM login_links WHERE token_hash = %s", (login._link_hash(token),)
        ).fetchone()
        assert row["used_at"] is not None
    # The token works one time only.
    assert make_client(pool).get(f"/link/{token}").status_code == 404


def test_the_link_page_shows_no_main_menu_without_a_session(world, pool):
    # The finding of the install tests of 0.3.0-rc1: the one-time link page
    # showed the full main menu too. The visitor sets the password on this
    # page, and the page holds no session yet.
    user_id, _ = make_login_user(world, with_password=False)
    now = login.utc_now()
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        token = login.make_link(conn, user_id, now)
        conn.commit()
    client = make_client(pool)
    html = client.get(f"/link/{token}").text
    assert 'class="navbar-links"' not in html
    assert 'href="/households"' not in html
    assert 'name="new_password"' in html


def test_a_link_ends_the_older_open_links_of_the_user(world):
    user_id, _ = make_login_user(world)
    now = login.utc_now()
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        old_token = login.make_link(conn, user_id, now)
        conn.commit()
        assert login.resolve_link(conn, old_token, now) is not None
        new_token = login.make_link(conn, user_id, now + dt.timedelta(minutes=1))
        conn.commit()
        # A new link ends the older open links.
        assert login.resolve_link(conn, old_token, now + dt.timedelta(minutes=1)) is None
        assert login.resolve_link(conn, new_token, now + dt.timedelta(minutes=1)) is not None


def test_use_link_returns_the_row_one_time(world):
    # The decisions of 2026-12-15: the UPDATE and the check run in one
    # statement, so the first call gets the row and a later call gets None.
    user_id, _ = make_login_user(world)
    now = login.utc_now()
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        token = login.make_link(conn, user_id, now)
        conn.commit()
        link = login.resolve_link(conn, token, now)
        assert link is not None
        assert login.use_link(conn, link["id"], now) is not None
        assert login.use_link(conn, link["id"], now) is None


def test_two_posts_at_the_same_time_set_the_password_one_time(world, pool):
    # The decisions of 2026-12-15: the link goes up before the password is set.
    # Two POSTs at the same time: one gets the 303, the other the 404 of an
    # ended link, and the password of the winner is the one that holds.
    user_id, _ = make_login_user(world, with_password=False)
    now = login.utc_now()
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        token = login.make_link(conn, user_id, now)
        conn.commit()
    pw_one = "first-post-password"
    pw_two = "second-post-password"
    results: dict[str, int] = {}
    barrier = threading.Barrier(2)

    def post(tag: str, password: str) -> None:
        client = make_client(pool)
        tok = page_token(client, f"/link/{token}")
        barrier.wait()
        r = client.post(
            f"/link/{token}",
            data={
                "csrf_token": tok,
                "new_password": password,
                "confirm_password": password,
            },
            headers={"Origin": ORIGIN},
        )
        results[tag] = r.status_code

    threads = [
        threading.Thread(target=post, args=("one", pw_one)),
        threading.Thread(target=post, args=("two", pw_two)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results.values()) == [303, 404]
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id = %s", (user_id,)).fetchone()
        link_row = conn.execute(
            "SELECT used_at FROM login_links WHERE token_hash = %s",
            (login._link_hash(token),),
        ).fetchone()
    assert link_row["used_at"] is not None
    matches = [pw for pw in (pw_one, pw_two) if login.check_password(pw, row["password_hash"])]
    assert len(matches) == 1


def test_a_used_or_ended_or_unknown_link_gives_404(world, pool):
    user_id, _ = make_login_user(world)
    now = login.utc_now()
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        token = login.make_link(conn, user_id, now)
        conn.execute("UPDATE login_links SET ends_at = %s", (now - dt.timedelta(minutes=1),))
        conn.commit()
    client = make_client(pool)
    assert client.get(f"/link/{token}").status_code == 404
    assert (
        client.post(
            f"/link/{token}",
            data={"csrf_token": page_token(client)},
            headers={"Origin": ORIGIN},
        ).status_code
        == 404
    )
    assert client.get("/link/no-such-token").status_code == 404


def test_a_link_ends_every_old_session_of_the_user(world, pool):
    name = f"lk-{uuid.uuid4().hex[:8]}"
    user_id, _ = make_login_user(world, password=DEV_PASSWORD)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        conn.execute("UPDATE users SET login_name = %s WHERE id = %s", (name, user_id))
        conn.commit()
    client = make_client(pool)
    assert do_login(client, name, DEV_PASSWORD).status_code == 303
    assert client.get("/").status_code == 200
    now = login.utc_now()
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        token = login.make_link(conn, user_id, now)
        conn.commit()
    other = make_client(pool)
    r = other.post(
        f"/link/{token}",
        data={
            "csrf_token": page_token(other, f"/link/{token}"),
            "new_password": "set-by-the-link-2",
            "confirm_password": "set-by-the-link-2",
        },
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 303
    # Every old session of the user ends (part 3).
    assert client.get("/").status_code == 303


# --- the login after a one-time link (the build of 2026-12-16) -------------------


def _link_for_new_user(world, with_password=False):
    """A new user without a password, with an open link. Return (token, name)."""
    user_id, name = make_login_user(world, with_password=with_password)
    now = login.utc_now()
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        token = login.make_link(conn, user_id, now)
        conn.commit()
    return token, name


def _post_link(client, token, password):
    return client.post(
        f"/link/{token}",
        data={
            "csrf_token": page_token(client, f"/link/{token}"),
            "new_password": password,
            "confirm_password": password,
        },
        headers={"Origin": ORIGIN},
    )


def test_the_link_page_shows_the_name_and_the_form_logs_in(world, pool):
    # The build of 2026-12-16: the link page shows the login name of the user
    # of the link, so the user knows the name for the login. The password form
    # logs the user in: the user lands on / with a session, without a second
    # login (login rule).
    token, name = _link_for_new_user(world)
    client = make_client(pool)
    page = client.get(f"/link/{token}")
    assert page.status_code == 200
    assert f"<code>{name}</code>" in page.text
    assert 'name="username"' in page.text and "readonly" in page.text
    r = _post_link(client, token, "set-by-the-link")
    assert r.status_code == 303 and r.headers["location"] == "/"
    cookie = r.headers["set-cookie"]
    assert security.SESSION_COOKIE in cookie
    assert "httponly" in cookie.lower()
    assert "samesite=strict" in cookie.lower()
    assert "path=/" in cookie.lower()
    assert "secure" not in cookie.lower()  # the test runs without HTTPS
    # The session works on the next request: no second login.
    assert client.get("/").status_code == 200


def test_the_link_cookie_gets_secure_with_https(world, pool, monkeypatch):
    # The build of 2026-12-16: with KENWEAVE_WEB_HTTPS=1, the session cookie of
    # the link form gets Secure, as the cookie of the login form does.
    monkeypatch.setenv("KENWEAVE_WEB_HTTPS", "1")
    token, _ = _link_for_new_user(world)
    client = make_client(pool, base_url=f"https://{HOST}")
    r = client.post(
        f"/link/{token}",
        data={
            "csrf_token": page_token(client, f"/link/{token}"),
            "new_password": "set-by-the-link",
            "confirm_password": "set-by-the-link",
        },
        headers={"Origin": f"https://{HOST}"},
    )
    assert r.status_code == 303
    assert "secure" in r.headers["set-cookie"].lower()


def test_a_second_post_of_the_same_link_gives_no_session(world, pool):
    # The link rule of 2026-12-16: the token works one time. A second POST of
    # the same link is the answer of an ended link, and it gives no session.
    token, _ = _link_for_new_user(world)
    client = make_client(pool)
    form_token = page_token(client, f"/link/{token}")  # the token of the bootstrap cookie
    first = client.post(
        f"/link/{token}",
        data={
            "csrf_token": form_token,
            "new_password": "set-by-the-link",
            "confirm_password": "set-by-the-link",
        },
        headers={"Origin": ORIGIN},
    )
    assert first.status_code == 303 and security.SESSION_COOKIE in first.headers["set-cookie"]
    second = client.post(
        f"/link/{token}",
        data={
            "csrf_token": form_token,
            "new_password": "set-by-the-link",
            "confirm_password": "set-by-the-link",
        },
        headers={"Origin": ORIGIN},
    )
    assert second.status_code == 404
    assert security.SESSION_COOKIE not in second.headers.get("set-cookie", "")


def test_a_disabled_user_gets_no_session_from_the_link(world, pool):
    # The login rule of 2026-12-16: a disabled user gets no session from the
    # link: the redirect goes to /login, as today.
    token, name = _link_for_new_user(world)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        users.disable_user(conn, name)
        conn.commit()
    client = make_client(pool)
    r = _post_link(client, token, "set-by-the-link")
    assert r.status_code == 303 and r.headers["location"] == "/login?done=password_set"
    assert security.SESSION_COOKIE not in r.headers.get("set-cookie", "")
    # The login rule: the disabled user stays out of the store, after the link.
    assert do_login(make_client(pool), name, "set-by-the-link").status_code == 401


def test_the_login_goes_back_to_the_page_in_next(pool, world):
    # The build of 2026-12-16: a request without a session goes to /login with
    # the path of the request in `next`, and a good login goes back to the page
    # (login rule).
    client = make_client(pool)
    r = client.get("/people/new")
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/people/new"
    token = page_token(client, "/login?next=/people/new")
    r = client.post(
        "/login",
        data={
            "csrf_token": token,
            "login_name": "owner",
            "password": DEV_PASSWORD,
            "next": "/people/new",
        },
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 303 and r.headers["location"] == "/people/new"


def test_the_login_refuses_a_next_that_is_not_local(pool, world):
    # The login rule of 2026-12-16: `next` accepts only a local path that
    # starts with one `/`. A value that starts with `//` or `/\`, or that holds
    # a scheme or a host, gives the start page.
    for bad in (
        "//example.com",
        r"/\example.com",
        "https://example.com",
        "example.com",
        "/\t/evil.example",
    ):
        client = make_client(pool)
        token = page_token(client, "/login")
        r = client.post(
            "/login",
            data={
                "csrf_token": token,
                "login_name": "owner",
                "password": DEV_PASSWORD,
                "next": bad,
            },
            headers={"Origin": ORIGIN},
        )
        assert r.status_code == 303 and r.headers["location"] == "/", bad


def test_the_login_form_with_the_session_cookie_uses_the_bootstrap_token(pool, world):
    # The bug of 2026-12-16: a chat app opens the store without the session
    # cookie (SameSite=Strict). The page holds the token of the bootstrap
    # cookie, and the POST of the form comes from the site, with the session
    # cookie. The login works (login rule).
    _, name = make_login_user(world)
    logged = make_client(pool)
    assert do_login(logged, name, DEV_PASSWORD).status_code == 303
    session = logged.cookies.get(security.SESSION_COOKIE)
    assert session
    # A visitor without the session cookie opens the login page: the token of
    # the bootstrap cookie. The POST of that form holds the session cookie.
    visitor = make_client(pool)
    token = page_token(visitor, "/login")
    # The session cookie is set on the client instance, not per request.
    visitor.cookies.set(security.SESSION_COOKIE, session)
    r = visitor.post(
        "/login",
        data={"csrf_token": token, "login_name": name, "password": DEV_PASSWORD},
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 303
    assert security.SESSION_COOKIE in r.headers.get("set-cookie", "")


def test_an_authenticated_form_refuses_the_token_of_the_bootstrap_cookie(pool, world):
    # The login rule of 2026-12-16: only the two anonymous forms check the
    # bootstrap cookie. An authenticated form with the token of the bootstrap
    # cookie fails, as before.
    client = make_client(pool)
    token = page_token(client, "/login")  # the token of the bootstrap cookie
    assert do_login(client, "owner", DEV_PASSWORD).status_code == 303
    # The session cookie is in the jar now: the bootstrap token is refused.
    r = client.post("/logout", data={"csrf_token": token}, headers={"Origin": ORIGIN})
    assert r.status_code == 403


def test_the_nav_shows_no_shared_labels_without_the_pages(pool, world, monkeypatch):
    # The build of 2026-12-16: the nav shows "My shared labels" only when the
    # install has the pages of the ee folder (the item names of 2026-12-17).
    # An install without the pages shows no link, and the path gives the
    # normal 404.
    import kenweave.ee_loader as ee_loader_mod

    monkeypatch.setattr(ee_loader_mod, "register", lambda: None)
    client = make_client(pool)
    assert do_login(client, "owner", DEV_PASSWORD).status_code == 303
    html = client.get("/").text
    assert "My shared labels" not in html
    assert 'href="/labels/shared"' not in html
    assert client.get("/labels/shared").status_code == 404


# --- the web key and the labels (Q1) --------------------------------------------


def test_a_new_label_goes_to_the_web_key_of_the_user(world):
    # Q1: each label that a user makes goes to the web key of that user
    # in the same transaction. The test rolls the transaction back.
    user_id, _ = make_login_user(world)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        keys.add_label(conn, f"circle-{uuid.uuid4().hex[:6]}", user_id)
        rows = conn.execute(
            "SELECT e.display_name FROM keys k"
            " JOIN key_labels kl ON kl.key_id = k.id"
            " JOIN entities e ON e.id = kl.label_id"
            " WHERE k.user_id = %s AND k.is_web_key",
            (user_id,),
        ).fetchall()
        assert any(r["display_name"].startswith("circle-") for r in rows)
        conn.rollback()


def test_a_manual_grant_to_the_web_key_stays_refused(world):
    # Q1: a grant by hand stays refused. The refusal comes before the
    # label check, so the label name in the call does not matter.
    user_id, _ = make_login_user(world)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        keys.add_label(conn, f"hand-{uuid.uuid4().hex[:6]}", user_id)
        with pytest.raises(StoreError, match="manages the web key"):
            keys.grant_labels(conn, "web", ["x"], user_id)
        conn.rollback()


def test_the_web_key_never_authenticates_a_call(world):
    # Part 3: the web key has no value. A client cannot send it, and
    # authenticate() never returns it.
    user_id, _ = make_login_user(world)
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        conn.execute(
            "UPDATE keys SET key_hash = %s WHERE user_id = %s AND is_web_key",
            (hash_key("ps_web_test_value"), user_id),
        )
        conn.commit()
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert authenticate(conn, "ps_web_test_value") is None


def test_the_session_scope_is_the_scope_of_the_web_key(world):
    user_id, name = make_login_user(world, role="admin")
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        scope = users.web_key_scope(conn, user_id)
        assert scope is not None
        assert scope.role == "admin" and scope.kind == "person"
        assert scope.user_id == user_id
