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
features, the number of agent keys and the end date. The signature is the Ed25519
signature of the payload bytes, over the same code the requester proof uses.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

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

# The licensing page of the landing site (part 3 of the plan). The error at the limit
# gives this link, so a user that reaches the limit knows the rule and where to buy.
LICENSE_PAGE_URL = "https://kenweave.com/licensing.html"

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
    try:
        end_date = _end_date(data.get("end_date"))
    except TypeError, ValueError:
        return None
    today = today or dt.date.today()
    if end_date < today:
        return None
    return License(customer, plan, features, agent_keys, end_date)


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


def startup_check() -> None:
    """Check the license at start, and log the plan and the end date, never the token."""
    license_ = current_license()
    if license_ is None:
        logger.info(
            "No license key. The free core holds %d active agent keys.", FREE_AGENT_KEY_LIMIT
        )
        return
    logger.info("License: plan %s, end date %s.", license_.plan, license_.end_date.isoformat())
