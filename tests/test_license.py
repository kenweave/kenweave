"""The license key and the limit of the free core (part 3 of the open-source release plan).

The license is a signed token from the setting ``KENWEAVE_LICENSE_KEY``: an Ed25519
signature over the payload, the customer, the plan, the features, the number of agent
keys and the end date. A wrong signature or an expired token counts as no license, and
the data always keeps working. The tests use their own test key pair (license_util.py).
The conftest holds a test license that raises the limit, so the tests that make keys
keep working; the limit tests below clear or change the token for their cases.
"""

import base64
import datetime as dt
import logging
from pathlib import Path

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from psycopg.rows import dict_row

from kenweave import admin_cli, keys, licensing, seed
from kenweave.db import make_pool
from kenweave.errors import StoreError
from kenweave.migrate import migrate
from kenweave.scope import authenticate

from . import license_util
from .conftest import World, _fresh_database, set_db_settings
from .test_web import make_client, post  # noqa: F401  (module helpers)


@pytest.fixture(scope="module")
def world():
    """A database of the module. The web routes commit their writes, so this module has
    its own, as test_web does."""
    url = _fresh_database("people_license_test")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        ids = seed.load(conn)
    return World(url, ids)


@pytest.fixture(scope="module")
def pool(world):
    pool = make_pool(world.conninfo)
    yield pool
    pool.close()


def _pub() -> Ed25519PublicKey:
    return Ed25519PublicKey.from_public_bytes(base64.b64decode(license_util.PUBLIC_KEY_B64))


def _license(monkeypatch, **kw) -> None:
    """Point the store at a license the test key signed."""
    monkeypatch.setenv("KENWEAVE_LICENSE_KEY", license_util.sign(**kw))
    monkeypatch.setenv("KENWEAVE_LICENSE_PUBLIC_KEY_PATH", str(license_util.PUBLIC_KEY_FILE))


def _no_license(monkeypatch) -> None:
    monkeypatch.delenv("KENWEAVE_LICENSE_KEY", raising=False)
    monkeypatch.delenv("KENWEAVE_PAID", raising=False)


# --- the token -----------------------------------------------------------------------------


def test_a_valid_token_checks():
    token = license_util.sign(
        customer="Acme", plan="pro", features=("audit",), agent_keys=10, end_date="2027-06-01"
    )
    license_ = licensing.evaluate(token, _pub())
    assert license_ is not None
    assert license_.customer == "Acme"
    assert license_.plan == "pro"
    assert license_.features == frozenset({"audit"})
    assert license_.agent_keys == 10
    assert license_.end_date == dt.date(2027, 6, 1)


def test_the_public_key_file_in_the_package_is_a_valid_ed25519_key():
    # Read the file of the package itself. The conftest points the setting at a test key
    # pair, so load_public_key() would not show a broken file in the package.
    path = Path(licensing.__file__).parent / "license_public_key.txt"
    lines = path.read_text().strip().splitlines()
    assert len(lines) == 1, "the file holds one line, the base64 of the raw public key"
    raw = base64.b64decode(lines[0], validate=True)
    assert len(raw) == 32
    Ed25519PublicKey.from_public_bytes(raw)


def test_a_wrong_signature_counts_as_no_license():
    token = license_util.sign()
    payload, signature = token.split(".")
    forged = base64.urlsafe_b64encode(b'{"customer":"someone else","plan":"pro"}').decode()
    assert licensing.evaluate(f"{forged}.{signature}", _pub()) is None


def test_an_expired_token_counts_as_no_license():
    assert licensing.evaluate(license_util.sign(end_date="2020-01-01"), _pub()) is None


def test_a_garbage_token_counts_as_no_license(monkeypatch):
    monkeypatch.setenv("KENWEAVE_LICENSE_KEY", "not-a-token")
    assert licensing.current_license() is None


def test_a_missing_public_key_file_counts_as_no_license(monkeypatch):
    monkeypatch.setenv("KENWEAVE_LICENSE_KEY", license_util.sign())
    monkeypatch.setenv("KENWEAVE_LICENSE_PUBLIC_KEY_PATH", "/nonexistent/public_key.txt")
    assert licensing.current_license() is None


def test_the_startup_check_logs_the_plan_and_the_end_date(monkeypatch, caplog):
    token = license_util.sign(customer="Acme", plan="pro", end_date="2027-06-01")
    _license(monkeypatch, customer="Acme", plan="pro", end_date="2027-06-01")
    with caplog.at_level(logging.INFO, logger="kenweave"):
        licensing.startup_check()
    text = caplog.text
    assert "pro" in text
    assert "2027-06-01" in text
    # The log never holds the token.
    assert token not in text


def test_the_old_switch_logs_one_warning_that_names_the_new_setting(monkeypatch, caplog):
    monkeypatch.delenv("KENWEAVE_LICENSE_KEY", raising=False)
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    # The warning is once per process. The test resets the flag of this process.
    was_warned = licensing._old_switch_warned
    try:
        licensing._old_switch_warned = False
        with caplog.at_level(logging.WARNING, logger="kenweave"):
            assert licensing.audit_feature_enabled() is True
            assert "KENWEAVE_LICENSE_KEY" in caplog.text
            caplog.clear()
            assert licensing.audit_feature_enabled() is True
            assert caplog.text == ""
    finally:
        licensing._old_switch_warned = was_warned


def test_without_a_license_and_the_old_switch_the_feature_is_off(monkeypatch):
    _no_license(monkeypatch)
    assert licensing.audit_feature_enabled() is False


def test_a_license_with_the_audit_feature_keeps_the_feature_on(monkeypatch):
    _license(monkeypatch, features=("audit",))
    monkeypatch.delenv("KENWEAVE_PAID", raising=False)
    assert licensing.audit_feature_enabled() is True


# --- the limit of the free core ----------------------------------------------------------------

# The seed of the world holds five active agent keys (family_bot, cos_bot, reader, leak and
# network_bot) and one key of the kind person (ui).


def test_without_a_license_the_sixth_active_agent_key_is_refused(conn, monkeypatch):
    _no_license(monkeypatch)
    with pytest.raises(StoreError) as exc:
        keys.add_key(conn, "sixth", "write", ["family"], [], "family", kind="agent")
    message = exc.value.message
    # The error names the limit and the licensing page, and never a key value.
    assert "5 active agent keys" in message
    assert licensing.LICENSE_PAGE_URL in message
    assert "ps_" not in message
    assert conn.execute("SELECT count(*) AS n FROM keys WHERE name = 'sixth'").fetchone()["n"] == 0


def test_a_valid_license_raises_the_limit_to_its_number(conn, monkeypatch):
    _license(monkeypatch, agent_keys=7)
    keys.add_key(conn, "sixth", "write", ["family"], [], "family", kind="agent")
    keys.add_key(conn, "seventh", "write", ["family"], [], "family", kind="agent")
    with pytest.raises(StoreError):
        keys.add_key(conn, "eighth", "write", ["family"], [], "family", kind="agent")


def test_a_person_key_and_a_disabled_key_do_not_count(conn, monkeypatch):
    _no_license(monkeypatch)
    # A key of the kind person never counts.
    keys.add_key(conn, "person-one", "read", ["family"], [], None, kind="person")
    # The seed holds five active agent keys. Disable one: a new agent key fits again.
    cos_bot = conn.execute("SELECT id FROM keys WHERE name = 'cos-bot'").fetchone()["id"]
    conn.execute("UPDATE keys SET active = false WHERE id = %s", (cos_bot,))
    keys.add_key(conn, "sixth", "write", ["family"], [], "family", kind="agent")


def test_a_kind_change_that_makes_the_sixth_active_agent_key_is_refused(conn, monkeypatch):
    _no_license(monkeypatch)
    keys.add_key(conn, "person-one", "read", ["family"], [], None, kind="person")
    with pytest.raises(StoreError):
        keys.set_key_kind(conn, "person-one", "agent")
    # The key is still a key of the kind person.
    row = conn.execute("SELECT kind FROM keys WHERE name = 'person-one'").fetchone()
    assert row["kind"] == "person"


def test_no_existing_key_stops_when_the_store_has_more_than_the_limit(conn, monkeypatch):
    # A license that holds six keys lets the store reach six active agent keys.
    _license(monkeypatch, agent_keys=6)
    value = keys.add_key(conn, "sixth", "write", ["family"], [], "family", kind="agent")
    # The license goes away. The store now has more active agent keys than the limit.
    _no_license(monkeypatch)
    # No existing key stops working: the sixth key authenticates.
    assert authenticate(conn, value) is not None
    # And a new key is refused at the free limit.
    with pytest.raises(StoreError):
        keys.add_key(conn, "seventh", "write", ["family"], [], "family", kind="agent")


def test_the_web_form_refuses_the_sixth_active_agent_key(pool, monkeypatch):
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    _no_license(monkeypatch)
    c = make_client(pool)
    r = post(
        c,
        "/admin/keys",
        {
            "name": "sixth-web",
            "access": "read",
            "labels": "family",
            "fields": "",
            "default_label": "",
            "role": "member",
            "kind": "agent",
        },
    )
    assert r.status_code == 400
    assert "5 active agent keys" in r.text
    assert licensing.LICENSE_PAGE_URL in r.text


def test_the_cli_refuses_the_sixth_active_agent_key(world, monkeypatch, capsys):
    _no_license(monkeypatch)
    set_db_settings(monkeypatch, world)
    code = admin_cli.run(
        [
            "keys",
            "add",
            "--name",
            "sixth-cli",
            "--access",
            "read",
            "--labels",
            "family",
            "--kind",
            "agent",
        ]
    )
    assert code == 1
    err = capsys.readouterr().err
    assert "5 active agent keys" in err
    assert licensing.LICENSE_PAGE_URL in err


# --- the enable gap ------------------------------------------------------------------------


def _set_up_enable_case(module_url: str) -> str:
    """Commit the setup of the enable tests to the module database: one disabled seed
    agent key and a sixth active agent key. Returns the name of the extra key."""
    name = "lic-extra"
    with psycopg.connect(module_url, row_factory=dict_row) as conn:
        conn.execute("UPDATE keys SET active = false WHERE name = 'leak'")
        keys.add_key(conn, name, "read", ["family"], [])
        conn.commit()
    return name


def _clean_up_enable_case(module_url: str, name: str) -> None:
    with psycopg.connect(module_url, row_factory=dict_row) as conn:
        conn.execute("DELETE FROM keys WHERE name = %s", (name,))
        conn.execute("UPDATE keys SET active = true WHERE name = 'leak'")
        conn.commit()


def test_enabling_a_disabled_agent_key_holds_the_limit(conn, monkeypatch):
    """The gap of the fix: five agent keys, disable one, add a sixth, enable the disabled one."""
    _no_license(monkeypatch)
    # The seed holds five active agent keys. Disable one: a new agent key fits.
    cos_bot = conn.execute("SELECT id FROM keys WHERE name = 'cos-bot'").fetchone()["id"]
    conn.execute("UPDATE keys SET active = false WHERE id = %s", (cos_bot,))
    keys.add_key(conn, "sixth", "write", ["family"], [], "family", kind="agent")
    # Enabling the disabled agent key would make six active: it is refused.
    with pytest.raises(StoreError) as exc:
        keys.enable_key(conn, "cos-bot")
    assert "5 active agent keys" in exc.value.message
    # The key stays disabled, and the store holds five active agent keys.
    row = conn.execute("SELECT active FROM keys WHERE name = 'cos-bot'").fetchone()
    assert row["active"] is False
    count = conn.execute(
        "SELECT count(*) AS n FROM keys WHERE kind = 'agent' AND active = true"
    ).fetchone()["n"]
    assert count == 5
    # A key that is already active stays allowed.
    keys.enable_key(conn, "family-bot")
    # A person key does not count: enabling one is allowed at the limit.
    keys.add_key(conn, "person-two", "read", ["family"], [], None, kind="person")
    conn.execute("UPDATE keys SET active = false WHERE name = 'person-two'")
    keys.enable_key(conn, "person-two")


def test_the_cli_enable_refuses_the_sixth_active_agent_key(world, monkeypatch, capsys):
    _no_license(monkeypatch)
    extra = _set_up_enable_case(world.conninfo)
    try:
        set_db_settings(monkeypatch, world)
        code = admin_cli.run(["keys", "enable", "--name", "leak"])
        assert code == 1
        err = capsys.readouterr().err
        assert "5 active agent keys" in err
        assert licensing.LICENSE_PAGE_URL in err
    finally:
        _clean_up_enable_case(world.conninfo, extra)


def test_the_web_enable_button_refuses_the_sixth_active_agent_key(pool, world, monkeypatch):
    monkeypatch.setenv("KENWEAVE_UI_ADMIN_WRITES", "1")
    _no_license(monkeypatch)
    extra = _set_up_enable_case(world.conninfo)
    try:
        c = make_client(pool)
        r = post(c, "/admin/keys/leak/enable", {})
        assert r.status_code == 400
        assert "5 active agent keys" in r.text
        assert licensing.LICENSE_PAGE_URL in r.text
    finally:
        _clean_up_enable_case(world.conninfo, extra)
