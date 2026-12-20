"""The install settings of the page "General" (step 1 of the help plan).

Each setting is one row of the table ``install_settings`` (migration 0034): a
name from the fixed list below and the value ``on`` or ``off``. No row holds a
default: the code holds the defaults, and a row exists only after someone
changed the setting.

The environment holds a setting for each install setting, so an operator can
set everything without the web app: ``KENWEAVE_PAGE_CARD`` and
``KENWEAVE_PAID_FEATURES``, with the values ``on`` and ``off``, the same as
``kenweave settings set``. The order of the sources stays: a row of the table
(from the page or the CLI) wins, the environment gives the default when there
is no row, and the code holds the default of the fixed list.

The page "General", its POST handler and the CLI ``kenweave settings`` ask
this one module, so the three agree on what the store shows and what a change
means (the answer 4 of the build prompt).

The page and the CLI write the table. Only the page writes an audit row: the
operator of the CLI has no key, like the other operator commands (the answer 2
of the build prompt).

A name goes into SQL only from the fixed list below: the code checks a name
against the list before it uses it, as the rule of the build prompt holds.
"""

from __future__ import annotations

import uuid

import psycopg

from .errors import invalid
from .settings import setting

# The fixed list of the settings: the name to the default value. The CHECK of
# the table mirrors this list (migration 0034). A later setting widens the list
# and the CHECK in one change, as the audit target list does (0016, 0022). The
# order of the list is the order of the CLI output.
SETTINGS: dict[str, str] = {
    "page_card": "on",
    "paid_features": "on",
}

# The environment setting of each install setting. The operator sets it in
# .env, with the value on or off, the same as `kenweave settings set`. The
# order of the sources: a row of the table wins, and the environment gives
# the default when there is no row.
ENV_NAMES: dict[str, str] = {
    "page_card": "KENWEAVE_PAGE_CARD",
    "paid_features": "KENWEAVE_PAID_FEATURES",
}

# The values of a setting: both settings of step 1 are on/off toggles.
VALUES = ("on", "off")


def _known(name: str) -> None:
    """Refuse a name that is not in the fixed list, with the list in the error."""
    if name not in SETTINGS:
        names = " and ".join(SETTINGS)
        raise invalid(f"No setting named '{name}'. The store holds {names}.")


def env_value(name: str) -> str | None:
    """The value of the environment setting of one name, or None.

    A value that is neither ``on`` nor ``off`` stays out, as the other boolean
    settings of the store do: the default holds. An empty value stays out too.
    """
    _known(name)
    value = (setting(ENV_NAMES[name]) or "").strip()
    return value if value in VALUES else None


def state(conn: psycopg.Connection, name: str) -> tuple[str, str]:
    """The value and the source of one setting: ``page``, ``.env`` or ``default``.

    The source tells where the value comes from: a row of the table ``page``
    (made from the page or the CLI), the environment setting of the name
    ``.env``, or the default of the fixed list ``default``. The row wins, and
    the environment gives the default when there is no row.
    """
    _known(name)
    row = conn.execute("SELECT value FROM install_settings WHERE name = %s", (name,)).fetchone()
    if row is not None:
        return str(row["value"]), "page"
    env = env_value(name)
    if env is not None:
        return env, ".env"
    return SETTINGS[name], "default"


def current(conn: psycopg.Connection, name: str) -> str:
    """The value the store shows at this moment: the ``state`` value only."""
    return state(conn, name)[0]


def env_clash(conn: psycopg.Connection, name: str) -> bool:
    """True when a row exists and the environment sets another value.

    The page "General" says so: the row wins, and the operator may want one
    value in the end. Without a row the environment holds the value, and no
    clash exists. A bad environment value stays out, as ``env_value`` holds.
    """
    row = conn.execute("SELECT value FROM install_settings WHERE name = %s", (name,)).fetchone()
    if row is None:
        return False
    env = env_value(name)
    return env is not None and env != str(row["value"])


def set_value(
    conn: psycopg.Connection, name: str, value: str
) -> tuple[uuid.UUID | None, str, str, bool, str]:
    """Set one setting: the row id, the old value, the new value, changed?, source?

    The store reads the old value and the source with ``state`` at the same
    request. It writes a row when the value changes: a row that does not exist
    gets made, and a row that holds another value gets the new one. Without a
    change the store keeps no row, so an install that never changed a setting
    holds no row and the environment stays in charge. The row id is None only
    when nothing changed and no row exists; the caller needs it for the audit
    row of a change only.
    """
    _known(name)
    if value not in VALUES:
        values = " or ".join(VALUES)
        raise invalid(f"The value of a setting is {values}.")
    old, source = state(conn, name)
    row = conn.execute("SELECT id FROM install_settings WHERE name = %s", (name,)).fetchone()
    if row is None:
        if old == value:
            return None, old, value, False, source
        made = conn.execute(
            "INSERT INTO install_settings (name, value) VALUES (%s, %s) RETURNING id",
            (name, value),
        ).fetchone()
        return made["id"], old, value, True, source
    if old == value:
        return row["id"], old, value, False, source
    conn.execute(
        "UPDATE install_settings SET value = %s, updated_at = now() WHERE id = %s",
        (value, row["id"]),
    )
    return row["id"], old, value, True, source
