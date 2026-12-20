"""The license key of the paid features (part 3 of the open-source release plan).

The license key is a signed token in the setting ``KENWEAVE_LICENSE_KEY``. Kenweave
signs it with a private key that never leaves the hands of Kenweave. The core holds the
public key (a file in this package) and the check, under Apache-2.0, because the
limit of the free core uses it. The check needs no network, so a store without
internet works: the token is read from the environment, and only the end date
changes with the days.

A token with a wrong signature, a token that does not parse and an expired token all
count as no license. The data always keeps working: a license never locks the data.
The log holds the plan and the end date, never the token.

The token is two parts, base64url, joined by a dot: the payload and the signature.
The payload is the canonical JSON of a small object: the customer, the plan, the
features, the number of agent keys, the number of users and the end date. A token
without the field users allows the free number. The signature is the Ed25519
signature of the payload bytes, over the same code the requester proof uses.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import install_settings
from .errors import invalid
from .settings import setting

logger = logging.getLogger("kenweave")

# The setting that holds the token, and the setting that overrides the public key path
# (the tests point it at their own key pair). These are the names of the settings, not
# secret values (the token value itself never appears in code).
TOKEN_ENV = "KENWEAVE_LICENSE_KEY"  # noqa: S105  (a setting name, not a secret value)
PUBLIC_KEY_ENV = "KENWEAVE_LICENSE_PUBLIC_KEY_PATH"

# The public key of Kenweave, in the package. It is the public half of the key pair
# that signs the tokens. The private half never leaves the hands of Kenweave.
_PUBLIC_KEY_FILE = "license_public_key.txt"

# The limit of the free core: the active keys of the kind agent. Person keys and
# disabled keys do not count. A valid license sets its own number (part 3 of the plan).
FREE_AGENT_KEY_LIMIT = 5

# The limit of the free core: the active users. A disabled user does not count. A
# valid license sets its own number with the field users; a token without the field
# allows this number (part 6 of the multi-user plan, step 7).
FREE_USER_LIMIT = 1

# The licensing page of the landing site (part 3 of the plan). The error at the limit
# gives this link, so a user that reaches the limit knows the rule and where to buy.
LICENSE_PAGE_URL = "https://kenweave.com/licensing.html"

# The features page of the landing site (step 4 of the help plan, changed on
# 2026-12-18). A feature page links to its section of the page. The anchor of
# the section is the slug of the feature, and the anchors stay fixed after the
# release: an installed store links to them.
FEATURES_PAGE_URL = "https://kenweave.com/features.html"

# The contact page of the landing site (part 6 of the multi-user plan, the paid
# hints). A feature page links to it with a plain link: the web app sends nothing
# to kenweave.com and loads nothing from it.
CONTACT_PAGE_URL = "https://kenweave.com/contact.html"

# The feature word of the audit summary. A license that holds it keeps the audit pages
# and the audit command alive (part 3 of the plan).
AUDIT_FEATURE = "audit"


@dataclass(frozen=True)
class License:
    """A valid license key: the signed facts, checked against the public key."""

    customer: str
    plan: str
    features: frozenset[str]
    agent_keys: int | None
    users: int | None
    end_date: dt.date


def _b64url_decode(text: str) -> bytes:
    """Decode base64url with or without the padding, or raise ValueError."""
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def public_key_path() -> Path:
    """The path of the public key: the override of the tests, else the file in the package."""
    override = (os.environ.get(PUBLIC_KEY_ENV) or "").strip()
    if override:
        return Path(override)
    return Path(__file__).parent / _PUBLIC_KEY_FILE


def load_public_key() -> Ed25519PublicKey | None:
    """The public key from the file, or None when the file is missing or holds no key.

    A missing or unreadable file counts as no public key, and so as no license. The
    file in the package holds the real public key of Kenweave.
    """
    try:
        raw = public_key_path().read_text().strip()
        return Ed25519PublicKey.from_public_bytes(_b64url_decode(raw))
    except OSError, ValueError:
        return None


def _end_date(value: object) -> dt.date:
    text = str(value).strip()
    return dt.date.fromisoformat(text)


def evaluate(
    token: str, public_key: Ed25519PublicKey | None, today: dt.date | None = None
) -> License | None:
    """Check one token against one public key: the signature and the end date.

    The token is valid when the payload is the canonical JSON of a license object, the
    signature is valid for the public key and the end date is today or later. Anything
    else is no license. This function is pure: no environment, no log, no network.
    """
    if public_key is None:
        return None
    parts = (token or "").strip().split(".")
    if len(parts) != 2:
        return None
    payload_text, signature_text = parts
    try:
        payload = _b64url_decode(payload_text)
        signature = _b64url_decode(signature_text)
    except ValueError:
        return None
    try:
        data = json.loads(payload)
    except ValueError, UnicodeDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    try:
        public_key.verify(signature, payload)
    except InvalidSignature:
        return None
    customer = str(data.get("customer") or "").strip()
    plan = str(data.get("plan") or "").strip()
    if not customer or not plan:
        return None
    raw_features = data.get("features")
    if raw_features is None:
        features: frozenset[str] = frozenset()
    elif isinstance(raw_features, list):
        features = frozenset(str(f) for f in raw_features)
    else:
        return None
    raw_agent_keys = data.get("agent_keys")
    if raw_agent_keys is None:
        agent_keys = None
    elif (
        isinstance(raw_agent_keys, bool)
        or not isinstance(raw_agent_keys, int)
        or raw_agent_keys < 0
    ):
        return None
    else:
        agent_keys = raw_agent_keys
    # The field users follows the rule of agent_keys: it is missing in the tokens
    # of the releases before step 7, and a missing field allows the free number.
    # A value below 1 is invalid: a license must allow at least the free number,
    # or the store refuses the first user (the review of step 7).
    raw_users = data.get("users")
    if raw_users is None:
        users = None
    elif isinstance(raw_users, bool) or not isinstance(raw_users, int) or raw_users < 1:
        return None
    else:
        users = raw_users
    try:
        end_date = _end_date(data.get("end_date"))
    except TypeError, ValueError:
        return None
    today = today or dt.date.today()
    if end_date < today:
        return None
    return License(customer, plan, features, agent_keys, users, end_date)


# The check of the token of this process, keyed by the token and the public key path.
# The signature is checked once per token; the end date is checked on every read, so a
# long-running store sees the end date pass without a restart and without a network.
_check_cache: dict[str, License | None] = {}
_old_switch_warned = False


def _reset_cache() -> None:
    _check_cache.clear()


def current_license() -> License | None:
    """The license of this process, or None. The token comes from the environment."""
    token = (os.environ.get(TOKEN_ENV) or "").strip()
    if not token:
        return None
    key = f"{token}\x00{public_key_path()}"
    if key not in _check_cache:
        _check_cache[key] = evaluate(token, load_public_key())
    license_ = _check_cache[key]
    if license_ is None:
        return None
    if dt.date.today() > license_.end_date:
        return None
    return license_


def agent_key_limit() -> int:
    """The number of active agent keys the store may hold.

    A valid license sets its own number; without one the free limit of the core holds.
    """
    license_ = current_license()
    if license_ is not None and license_.agent_keys is not None:
        return license_.agent_keys
    return FREE_AGENT_KEY_LIMIT


def limit_error() -> str:
    """The error at the limit: the limit and the licensing page, never a key value."""
    license_ = current_license()
    if license_ is not None and license_.agent_keys is not None:
        base = f"The license allows {license_.agent_keys} active agent keys."
    else:
        base = f"The free core holds {FREE_AGENT_KEY_LIMIT} active agent keys."
    return f"{base} You have reached the limit. For more agent keys, see {LICENSE_PAGE_URL}."


def enforce_new_agent_key(conn) -> None:
    """Refuse one more active agent key when the limit is reached.

    The limit is the number of the free core or of a valid license. The count holds the
    active agent keys that exist now. A person key and a disabled key do not count, and
    no existing key stops working: the limit blocks a new key and a kind change that
    makes one more active agent key, nothing else.
    """
    count = conn.execute(
        "SELECT count(*) AS n FROM keys WHERE kind = 'agent' AND active = true"
    ).fetchone()["n"]
    if count >= agent_key_limit():
        raise invalid(limit_error())


def user_limit() -> int:
    """The number of active users the store may hold.

    A valid license sets its own number with the field users; without one the free
    limit of the core holds. A token without the field allows the free number (step 7
    of the multi-user plan).
    """
    license_ = current_license()
    if license_ is not None and license_.users is not None:
        return license_.users
    return FREE_USER_LIMIT


def multi_user_allowed() -> bool:
    """True when the license allows more than one user (the answer 1 of step 7).

    This is the one gate of the multi-user pages: the users page, the shared label
    pages and the invites start when this is true. The audit pages keep their own
    feature word and their own gate.
    """
    return user_limit() > 1


def user_limit_error() -> str:
    """The error at the user limit: the limit and the licensing page, never a user."""
    license_ = current_license()
    if license_ is not None and license_.users is not None:
        count = license_.users
        noun = "user" if count == 1 else "users"
        base = f"The license allows {count} active {noun}."
    else:
        base = f"The free core holds {FREE_USER_LIMIT} active user."
    return f"{base} You have reached the limit. For more users, see {LICENSE_PAGE_URL}."


# The advisory lock of the user limit (the review of the plan of step 7, 2026-12-17).
# The count and the add must run in one transaction: two adds at the same moment can
# both see a count below the limit, and the store then holds one user too many. The
# lock serializes them: a second add waits until the first one commits. The number is
# a fixed key of the code, not a value from a caller, so it goes in as a parameter
# like any other value.
USER_LIMIT_LOCK_KEY = 7312901


def enforce_new_user(conn) -> None:
    """Refuse one more active user when the limit is reached.

    The limit is the number of the free core or of a valid license. The count holds
    the active users that exist now. A transaction-level advisory lock runs before
    the count, so two adds at the same moment cannot both pass it: the second add
    waits until the first one commits. The call sites run in one transaction, so the
    lock lasts until the add commits. No existing user stops working: the limit
    blocks a new user and a user that becomes active again, nothing else.
    """
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (USER_LIMIT_LOCK_KEY,))
    count = conn.execute("SELECT count(*) AS n FROM users WHERE active").fetchone()["n"]
    if count >= user_limit():
        raise invalid(user_limit_error())


def audit_feature_enabled() -> bool:
    """The audit feature is on when a valid license holds it, or when the old switch is on.

    The old switch ``KENWEAVE_PAID=1`` (and ``PEOPLE_PAID=1``) keeps the audit feature on
    for one release, with one warning in the log that names ``KENWEAVE_LICENSE_KEY``. Then
    an install without a license key keeps its audit pages until a license key is put in.
    """
    global _old_switch_warned
    license_ = current_license()
    if license_ is not None and AUDIT_FEATURE in license_.features:
        return True
    if setting("KENWEAVE_PAID", "PEOPLE_PAID") == "1":
        if not _old_switch_warned:
            _old_switch_warned = True
            logger.warning(
                "KENWEAVE_PAID is a switch of the old release. Use KENWEAVE_LICENSE_KEY "
                "with a license that holds the audit feature instead."
            )
        return True
    return False


def paid_hints_hidden(conn) -> bool:
    """True when the install hides the paid hints: the badges and the feature pages.

    The setting ``paid_features`` of the page "General" holds the answer (the
    table ``install_settings``, migration 0034): hidden when its value is
    ``off``. Without a row the environment setting ``KENWEAVE_PAID_FEATURES``
    gives the default, and a row wins over the environment. The web app reads
    this at each request (step 1 of the help plan), so a change works at the
    next request, without a restart.
    """
    return install_settings.current(conn, "paid_features") == "off"


def token_fingerprint(token: str) -> str:
    """The first 12 hex characters of the sha256 of the token.

    The fingerprint is not secret. It matches the report of a customer to a
    line of the ledger of the license tool. The tool in ``scripts/`` holds its own
    copy of this function, because that tool runs in a venv with only
    ``cryptography``. A test checks that both give the same value.
    """
    return hashlib.sha256(token.encode()).hexdigest()[:12]


def startup_check() -> None:
    """Check the license at start, and log the plan, the end date and the numbers.

    The log holds the fingerprint, the numbers of users and agent keys, never the
    token. The fingerprint matches the report of a customer to a line of the ledger.
    """
    license_ = current_license()
    if license_ is None:
        logger.info(
            "No license key. The free core holds %d active user and %d active agent keys.",
            FREE_USER_LIMIT,
            FREE_AGENT_KEY_LIMIT,
        )
        return
    token = (os.environ.get(TOKEN_ENV) or "").strip()
    logger.info(
        "License: plan %s, end date %s, fingerprint %s. Active users: %d. Active agent keys: %d.",
        license_.plan,
        license_.end_date.isoformat(),
        token_fingerprint(token),
        user_limit(),
        agent_key_limit(),
    )
