"""The login of the web app (docs/plans/multi-user-plan.md, part 3).

The password hash, the sessions, the locks of the failed logins and the one-time
links live here. The web app uses them through the routes in web/app.py, and the
CLI makes the one-time links with `users link`.

A password has 12 to 1024 characters, with no other rule (the plan). The hash is
argon2id with the package argon2-cffi. For an unknown login name the store checks
the password against a fixed dummy hash, and each of the four cases of the login
runs one argon2 check, so the answer takes the same time.

The locks count the failed logins per login name and per IP address. With
KENWEAVE_REDIS_HOST the counts go into Redis. Without it they go into the table
login_failures, and a free install needs only Postgres. If Redis does not answer,
the login fails and the error goes to the log: the store never skips the lock
check.

The IP address of the client reads X-Forwarded-For only from the address of
KENWEAVE_WEB_TRUSTED_PROXY, and from the right: a client can put fake addresses
at the start of the header.
"""

import contextlib
import datetime as dt
import hashlib
import ipaddress
import logging
import secrets

import psycopg
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError

from .errors import invalid
from .settings import setting

logger = logging.getLogger("kenweave")

# The argon2id hasher with the defaults of the package (argon2-cffi 25.1.0).
_hasher = PasswordHasher()

# The fixed dummy hash of an unknown login name: the argon2id hash of a random
# value that no one holds. The login checks a password against it, so the answer
# takes the same time as for a wrong password (part 3). The parameters match the
# defaults of the hasher above. When they change, check_needs_rehash covers the
# real hashes, and the dummy stays a fixed time target.
DUMMY_HASH = (
    "$argon2id$v=19$m=65536,t=3,p=4$+1PVnzlBavLLhENXH4QQqQ"
    "$Wwbr6FkyfZCfOBzzGw34l24RpLuviDq8oKtQAZrVb4E"
)

# The rule of the plan (part 3): 12 to 1024 characters, with no other rule.
PASSWORD_MIN = 12
PASSWORD_MAX = 1024

# The life of a session (part 3): 12 hours without use, 30 days in all. The
# `last_used_at` column updates at most once a minute (2026-12-15).
SESSION_IDLE = dt.timedelta(hours=12)
SESSION_MAX = dt.timedelta(days=30)
SESSION_TOUCH = dt.timedelta(minutes=1)
# The life of a one-time link (part 3): 24 hours.
LINK_LIFE = dt.timedelta(hours=24)

# The locks of the failed logins (part 3): 5 failed logins for one login name in
# 15 minutes, and 20 from one IP address in 15 minutes. Each lock lasts 15
# minutes. The Redis keys hold the prefix kenweave:login: and an expiry of
# 15 minutes, so the store shares a Redis with other apps safely.
NAME_LIMIT = 5
IP_LIMIT = 20
LOCK_WINDOW = dt.timedelta(minutes=15)
REDIS_PREFIX = "kenweave:login:"
REDIS_TTL = 900


def utc_now() -> dt.datetime:
    """The clock of the store: UTC, with the time zone."""
    return dt.datetime.now(dt.UTC)


def hash_password(password: str) -> str:
    """The argon2id hash of a password. The store keeps the hash and nothing else."""
    return _hasher.hash(password)


def check_password(password: str, stored: str | None) -> bool:
    """One argon2 check per login (2026-12-15).

    An unknown login name checks the fixed dummy hash, a wrong password checks
    the stored hash, and a locked name still runs the check: the answer takes the
    same time in each case. The return value is true only for the right password
    of an existing user.
    """
    if stored:
        try:
            return bool(_hasher.verify(stored, password))
        except VerificationError:
            return False
    # The dummy hash never matches: the store runs it for its time, and the
    # result stays false. The error of the mismatch is part of the flow, not a failure.
    with contextlib.suppress(VerificationError):
        _hasher.verify(DUMMY_HASH, password)
    return False


def needs_rehash(stored: str) -> bool:
    """True when the stored hash uses other argon2 settings than the hasher of
    the store (2026-12-15): a successful login then writes the new hash."""
    return _hasher.check_needs_rehash(stored)


def validate_password(password: str) -> None:
    """The rule of the plan (part 3): 12 to 1024 characters, no other rule."""
    if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
        raise invalid(f"The password must have {PASSWORD_MIN} to {PASSWORD_MAX} characters.")


# --- the sessions ---------------------------------------------------------------------


def _session_hash(session_id: str) -> str:
    # The session IDs are long random strings, so a plain SHA-256 is enough, as
    # the key hashes of scope.py. The store keeps only the hash (part 3).
    return hashlib.sha256(session_id.encode()).hexdigest()


def create_session(conn: psycopg.Connection, user_id: str, now: dt.datetime) -> str:
    """Make a session for the user. Return the session ID: the cookie of the
    browser holds it, and the store keeps only its hash (part 3)."""
    session_id = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO web_sessions (session_hash, user_id, created_at, last_used_at)"
        " VALUES (%s, %s, %s, %s)",
        (_session_hash(session_id), user_id, now, now),
    )
    return session_id


def resolve_session(conn: psycopg.Connection, session_id: str | None, now: dt.datetime):
    """The open session of a cookie value, with the user, or None.

    A session ends after 12 hours without use and after 30 days in all (part 3),
    and a user that the store refuses (inactive) loses each session at the next
    request (decision C of step 1). The function ends such a session at once. The
    `last_used_at` column updates at most once a minute (2026-12-15).
    """
    if not session_id:
        return None
    row = conn.execute(
        "SELECT s.id, s.user_id, s.created_at, s.last_used_at,"
        " u.login_name, u.role, u.active"
        " FROM web_sessions s JOIN users u ON u.id = s.user_id"
        " WHERE s.session_hash = %s AND s.ended_at IS NULL",
        (_session_hash(session_id),),
    ).fetchone()
    if row is None:
        return None
    expired = (
        not row["active"]
        or now - row["last_used_at"] > SESSION_IDLE
        or now - row["created_at"] > SESSION_MAX
    )
    if expired:
        end_session(conn, str(row["id"]), now)
        return None
    if now - row["last_used_at"] >= SESSION_TOUCH:
        conn.execute(
            "UPDATE web_sessions SET last_used_at = %s WHERE id = %s",
            (now, row["id"]),
        )
    return row


def find_session(conn: psycopg.Connection, session_id: str | None):
    """The open session row of a cookie value, or None. The logout uses it: it
    ends the session and checks nothing else."""
    if not session_id:
        return None
    return conn.execute(
        "SELECT id, user_id FROM web_sessions WHERE session_hash = %s AND ended_at IS NULL",
        (_session_hash(session_id),),
    ).fetchone()


def end_session(conn: psycopg.Connection, session_row_id, now: dt.datetime) -> None:
    """End one session at once (a logout, part 3)."""
    conn.execute(
        "UPDATE web_sessions SET ended_at = %s WHERE id = %s AND ended_at IS NULL",
        (now, session_row_id),
    )


def end_other_sessions(
    conn: psycopg.Connection, user_id: str, keep_session_id, now: dt.datetime
) -> None:
    """End each session of the user but one: a password change keeps the current
    session (part 3)."""
    conn.execute(
        "UPDATE web_sessions SET ended_at = %s"
        " WHERE user_id = %s AND id <> %s AND ended_at IS NULL",
        (now, user_id, keep_session_id),
    )


def end_all_sessions(conn: psycopg.Connection, user_id: str, now: dt.datetime) -> None:
    """End each session of the user: the one-time link sets a new password, and
    every old session ends (part 3)."""
    conn.execute(
        "UPDATE web_sessions SET ended_at = %s WHERE user_id = %s AND ended_at IS NULL",
        (now, user_id),
    )


def prune(conn: psycopg.Connection, now: dt.datetime) -> None:
    """Delete the sessions that ended or expired, and the failure rows older than
    the window (part 3). Each login runs it: the store holds no cron job."""
    conn.execute(
        "DELETE FROM web_sessions WHERE ended_at IS NOT NULL"
        " OR last_used_at < %s OR created_at < %s",
        (now - SESSION_IDLE, now - SESSION_MAX),
    )
    conn.execute("DELETE FROM login_failures WHERE created_at < %s", (now - LOCK_WINDOW,))


# --- the locks of the failed logins ----------------------------------------------------


class LockStoreError(Exception):
    """The lock store does not answer: the login fails (part 3). The store never
    skips the lock check, and it never falls back to the other store."""


class PgLocks:
    """The locks in the table login_failures (part 3): a free install needs only
    Postgres. The count is the rows of the window, and the prune deletes the old
    rows."""

    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def locked(self, kind: str, value: str, now: dt.datetime) -> bool:
        limit = NAME_LIMIT if kind == "login" else IP_LIMIT
        row = self.conn.execute(
            "SELECT count(*) AS n FROM login_failures"
            " WHERE kind = %s AND value = %s AND created_at > %s",
            (kind, value, now - LOCK_WINDOW),
        ).fetchone()
        assert row is not None
        return row["n"] >= limit

    def failure(self, kind: str, value: str, now: dt.datetime) -> None:
        self.conn.execute(
            "INSERT INTO login_failures (kind, value, created_at) VALUES (%s, %s, %s)",
            (kind, value, now),
        )

    def clear_name(self, value: str) -> None:
        """A successful login resets the count of the login name, not the count of
        the IP address (2026-12-15): the address stays under its count."""
        self.conn.execute(
            "DELETE FROM login_failures WHERE kind = 'login' AND value = %s", (value,)
        )


class RedisLocks:
    """The locks in Redis (part 3): the counts go into Redis when
    KENWEAVE_REDIS_HOST has a value.

    Each key gets the prefix kenweave:login: and an expiry of 15 minutes. INCR
    and EXPIRE ... NX run in one transaction, so a failed EXPIRE cannot leave a
    key without an end (2026-12-15). A key that holds no expiry heals at
    the read. The first failure sets the end of the window: a later failure does
    not extend it. If Redis does not answer, the login fails and the error goes
    to the log (part 3).
    """

    def __init__(self, client):
        self.client = client

    def _key(self, kind: str, value: str) -> str:
        part = "name" if kind == "login" else "ip"
        return f"{REDIS_PREFIX}{part}:{value}"

    def _call(self, fn, *args):
        # A dead server raises many types: redis errors, socket errors and the
        # errors of a fake client of the tests. Any of them means: Redis does not
        # answer, and the login fails.
        try:
            return fn(*args)
        except Exception as exc:
            logger.error("Redis does not answer for the login lock: %s", exc)
            raise LockStoreError("the login lock does not answer") from exc

    def locked(self, kind: str, value: str, now: dt.datetime) -> bool:
        limit = NAME_LIMIT if kind == "login" else IP_LIMIT
        key = self._key(kind, value)
        count = self._call(self.client.get, key)
        if count is None:
            return False
        if self._call(self.client.ttl, key) == -1:
            # A key without an end: heal it (the rule of 2026-12-15).
            self._call(self.client.expire, key, REDIS_TTL)
        try:
            return int(count) >= limit
        except TypeError, ValueError:
            raise LockStoreError("the login lock holds no count") from None

    def failure(self, kind: str, value: str, now: dt.datetime) -> None:
        key = self._key(kind, value)
        pipe = self.client.pipeline(transaction=True)
        pipe.incr(key)
        # EXPIRE ... NX sets the end once, at the first failure: the window is
        # fixed from the first failure.
        pipe.expire(key, REDIS_TTL, nx=True)
        self._call(pipe.execute)

    def clear_name(self, value: str) -> None:
        self._call(self.client.delete, self._key("login", value))


def make_locks(conn: psycopg.Connection):
    """The lock store of the install (part 3): Redis when KENWEAVE_REDIS_HOST has
    a value, else the table login_failures.

    The Redis settings are separate: KENWEAVE_REDIS_HOST, KENWEAVE_REDIS_PORT,
    KENWEAVE_REDIS_DB and the optional KENWEAVE_REDIS_PASSWORD in .env.secrets.
    No setting holds a URL (the rule for database connections of the home repo).
    """
    host = setting("KENWEAVE_REDIS_HOST")
    if not host:
        return PgLocks(conn)
    try:
        import redis  # the free install needs only Postgres: the import stays lazy

        port = int(setting("KENWEAVE_REDIS_PORT") or 6379)
        db = int(setting("KENWEAVE_REDIS_DB") or 0)
    except (ImportError, ValueError) as exc:
        logger.error("The Redis settings of the login lock are not usable: %s", exc)
        raise LockStoreError("the Redis settings are not usable") from exc
    # The kwargs go into a dict, so the secret stays in its own variable and the
    # line holds no value (the rule for secrets of the home repo).
    options = {
        "host": host,
        "port": port,
        "db": db,
        "socket_timeout": 2,
        "socket_connect_timeout": 2,
    }
    redis_extra = setting("KENWEAVE_REDIS_PASSWORD")
    if redis_extra:
        options["password"] = redis_extra
    client = redis.Redis(**options)
    return RedisLocks(client)


# The answer of a failed login: the same text for a wrong password, an unknown
# login name, a disabled user and a locked name (part 3).
LOGIN_FAILED = "Login name or password is wrong."

# The answer of a wrong password inside a session (the review of PR 173): the
# user of a session knows the login name, so the text of the login form would
# confuse them. A locked name and a wrong password give the one text, so a
# stolen session gets no signal beyond the lock.
SESSION_PASSWORD_WRONG = "The password is wrong."  # noqa: S105 (the error text of the constant, not a password)


def check_session_password(
    conn: psycopg.Connection,
    user_id: str,
    password: str,
    ip: str,
    now: dt.datetime,
) -> None:
    """Check the password of the user of a session, with the login locks.

    One helper for the password checks inside a session (the build of step 4,
    the answer 2): the form that makes a key and the password page of step 2.
    The wrong answer counts toward the lock of the login name and of the IP
    address, as a wrong login does; a right answer clears the count of the
    login name, and the count of the IP address stays (the change 4 of step 2).
    A locked name is refused, also with a right password. The lock never skips:
    if the lock store does not answer, the check fails. The answer is the one
    text of the session check (SESSION_PASSWORD_WRONG), for a locked name and
    for a wrong password, so a stolen session gets no signal beyond the lock.
    The login form keeps its own text (LOGIN_FAILED).

    The caller runs the check where the error reaches the page with the count:
    the forms catch the StoreError and answer with it, and the transaction of
    the request commits with the page (the test of the build of step 4 covers
    the count and the lock).
    """
    try:
        locks = make_locks(conn)
        row = conn.execute(
            "SELECT login_name, password_hash FROM users WHERE id = %s", (user_id,)
        ).fetchone()
        login_name = str(row["login_name"]) if row else ""
        locked = locks.locked("login", login_name, now) or locks.locked("ip", ip, now)
    except LockStoreError:
        logger.error("The login lock does not answer: the password check fails.")
        raise invalid(SESSION_PASSWORD_WRONG) from None
    # One argon2 check, as the login does: a locked name still checks, so the
    # answer takes the same time (the decisions of 2026-12-15).
    password_ok = check_password(password, row["password_hash"] if row else None)
    if locked:
        raise invalid(SESSION_PASSWORD_WRONG)
    if not password_ok or row is None:
        locks.failure("login", login_name, now)
        locks.failure("ip", ip, now)
        logger.warning("Failed password check for '%s' from %s.", login_name, ip)
        raise invalid(SESSION_PASSWORD_WRONG)
    locks.clear_name(login_name)


# --- the one-time links ---------------------------------------------------------------


def _link_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def make_link(conn: psycopg.Connection, user_id: str, now: dt.datetime) -> str:
    """Make a one-time link for a user: a new user or a lost password (part 3).
    Return the token. The page of the link holds it, and the CLI prints it.

    The link works one time and ends after 24 hours. The store keeps only the
    hash of the token. A new link ends the older open links of the user (the decisions:
    the store sends no mail, so the admin gives the link to the user).
    """
    conn.execute(
        "UPDATE login_links SET ends_at = %s"
        " WHERE user_id = %s AND used_at IS NULL AND ends_at > %s",
        (now, user_id, now),
    )
    token = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO login_links (token_hash, user_id, created_at, ends_at)"
        " VALUES (%s, %s, %s, %s)",
        (_link_hash(token), user_id, now, now + LINK_LIFE),
    )
    return token


def resolve_link(conn: psycopg.Connection, token: str, now: dt.datetime):
    """The open link of a token, with the user. The return is None for a link
    that the store already used, that ended, or that no one knows.

    The GET of the link page runs this and changes nothing: only the POST uses up
    the token (2026-12-15: chat apps open each link to make a preview).
    """
    return conn.execute(
        "SELECT l.id, l.user_id, u.login_name, u.active"
        " FROM login_links l JOIN users u ON u.id = l.user_id"
        " WHERE l.token_hash = %s AND l.used_at IS NULL AND l.ends_at > %s",
        (_link_hash(token), now),
    ).fetchone()


def use_link(conn: psycopg.Connection, link_row_id, now: dt.datetime) -> str | None:
    """Use up the link: it works one time (part 3). Return the row id when this
    call used it, and None when an earlier call used it. The UPDATE and the check
    run in one statement, so two POSTs at the same time set the password one time
    only (the decisions of 2026-12-15)."""
    row = conn.execute(
        "UPDATE login_links SET used_at = %s WHERE id = %s AND used_at IS NULL RETURNING id",
        (now, link_row_id),
    ).fetchone()
    return str(row["id"]) if row else None


# --- the IP address of the client ------------------------------------------------------


def client_ip(peer: str | None, forwarded: str | None, trusted: str | None) -> str | None:
    """The IP address of the client for the lock (part 3).

    The store reads X-Forwarded-For only when the request comes from the address
    of KENWEAVE_WEB_TRUSTED_PROXY. Otherwise it uses the address of the
    connection, so a client cannot choose its own IP address. A client can put
    fake addresses at the start of the header, so the store reads the header from
    the right: the right-most address that is not a trusted proxy is the client
    (2026-12-15). `trusted` is a comma-separated list of exact IPs and
    CIDRs. A bad entry of the list skips, and a config error does not break the
    login.
    """
    trusted = trusted or ""
    if forwarded and peer is not None and _trusted(peer, trusted):
        for part in reversed(forwarded.split(",")):
            address = part.strip()
            if address and not _trusted(address, trusted):
                return address
        # Every address of the header is a trusted proxy: use the connection.
    return peer


def _trusted(address: str, trusted: str) -> bool:
    for entry in (e.strip() for e in trusted.split(",") if e.strip()):
        try:
            if "/" in entry:
                if ipaddress.ip_address(address) in ipaddress.ip_network(entry, strict=False):
                    return True
            elif address == entry:
                return True
        except ValueError:
            continue
    return False
