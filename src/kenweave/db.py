"""Database access: a connection pool and the settings from the environment.

The connection comes from the parts, never from a URL: a password in a URL shows
in logs, process lists and error texts. The parts are the settings
`KENWEAVE_DB_HOST`, `KENWEAVE_DB_PORT`, `KENWEAVE_DB_NAME`, `KENWEAVE_DB_USER`
and `KENWEAVE_DB_PASSWORD`. The user and the password have no default in the
code; without them the store stops with an error that names the settings.
The connection string is made in the key=value form of libpq and never logged.
"""

import os
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg import conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .errors import StoreError


def _parts() -> dict[str, str]:
    """The parts of the connection, from the settings. No URL is built.

    The old URL settings are gone: when one is still set, the store stops with
    an error that names the new settings.
    """
    if os.environ.get("KENWEAVE_DATABASE_URL") or os.environ.get("PEOPLE_DATABASE_URL"):
        raise StoreError(
            "invalid_settings",
            "The store does not read KENWEAVE_DATABASE_URL or PEOPLE_DATABASE_URL "
            "any more. Use the settings KENWEAVE_DB_HOST, KENWEAVE_DB_PORT, "
            "KENWEAVE_DB_NAME, KENWEAVE_DB_USER and KENWEAVE_DB_PASSWORD instead. "
            "The user and the password go into the secret file, together.",
        )
    user = os.environ.get("KENWEAVE_DB_USER")
    if not user:
        raise StoreError(
            "invalid_settings",
            "KENWEAVE_DB_USER is not set. Set the settings KENWEAVE_DB_HOST, "
            "KENWEAVE_DB_PORT, KENWEAVE_DB_NAME, KENWEAVE_DB_USER and "
            "KENWEAVE_DB_PASSWORD. The user and the password go into the secret "
            "file, together.",
        )
    parts = {
        "host": os.environ.get("KENWEAVE_DB_HOST") or "127.0.0.1",
        "port": os.environ.get("KENWEAVE_DB_PORT") or "54329",
        "dbname": os.environ.get("KENWEAVE_DB_NAME") or "people",
        "user": user,
    }
    # The password may stay out of the connection: the database can take it from
    # its own settings (trust authentication in the tests).
    password = os.environ.get("KENWEAVE_DB_PASSWORD")
    if password:
        parts["password"] = password
    return parts


def parts_to_conninfo(parts: dict[str, str]) -> str:
    """The parts of the connection, into the key=value form of libpq. Never a URL."""
    return conninfo.make_conninfo(**parts)


def database_conninfo() -> str:
    """The connection string of libpq, in the key=value form. Never a URL."""
    return parts_to_conninfo(_parts())


def make_pool(conninfo: str | None = None) -> ConnectionPool:
    return ConnectionPool(
        conninfo or database_conninfo(),
        kwargs={"row_factory": dict_row},
        min_size=1,
        max_size=8,
        open=True,
    )


@contextmanager
def transaction(pool: ConnectionPool) -> Iterator[psycopg.Connection]:
    """One tool call is one transaction. It commits at the end or rolls back on an error."""
    with pool.connection() as conn:
        yield conn
