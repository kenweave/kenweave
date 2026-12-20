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
import json
import logging
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from psycopg.rows import dict_row

from kenweave import admin_cli, keys, licensing, login, seed, users
from kenweave.db import make_pool
from kenweave.errors import StoreError
from kenweave.migrate import migrate
from kenweave.scope import authenticate

from . import license_util
from .conftest import ROOT, World, _fresh_database, set_db_settings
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


@pytest.fixture(scope="module")
def fresh_world():
    """A migrated database with no user and no seed: the new install (step 7)."""
    url = _fresh_database("people_license_fresh")
    with psycopg.connect(url, row_factory=psycopg.rows.dict_row) as conn:
        migrate(conn)
    return World(url, {})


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
    token = license_util.sign(customer="Acme", plan="pro", users=4, end_date="2027-06-01")
    _license(monkeypatch, customer="Acme", plan="pro", users=4, end_date="2027-06-01")
    with caplog.at_level(logging.INFO, logger="kenweave"):
        licensing.startup_check()
    text = caplog.text
    assert "pro" in text
    assert "2027-06-01" in text
    # The log names the number of users, never the token (step 7).
    assert "Active users: 4" in text
    assert token not in text


def test_the_startup_check_without_a_license_names_the_free_numbers(monkeypatch, caplog):
    _no_license(monkeypatch)
    with caplog.at_level(logging.INFO, logger="kenweave"):
        licensing.startup_check()
    text = caplog.text
    assert "1 active user" in text
    assert "5 active agent keys" in text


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
    # Step 4: the form posts to /keys and asks the password again (the answer 2);
    # the kind is agent (the answer 3), and the form has no kind or role field.
    r = post(
        c,
        "/keys",
        {
            "name": "sixth-web",
            "access": "read",
            "labels": "family",
            "fields": "",
            "default_label": "",
            "password": seed.DEV_PASSWORD,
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
        # Step 4: the owner enables the own key, on /keys (the answer of
        # 2026-12-16: the admin has no enable).
        r = post(c, "/keys/leak/enable", {})
        assert r.status_code == 400
        assert "5 active agent keys" in r.text
        assert licensing.LICENSE_PAGE_URL in r.text
    finally:
        _clean_up_enable_case(world.conninfo, extra)


# --- the user limit of the free core (step 7 of the multi-user plan) -------------------------

# The seed of the world holds one user (owner). The free core holds one active
# user; a valid license sets its own number with the field users.


def test_a_token_without_the_users_field_allows_the_free_number(monkeypatch):
    # A token of the releases before step 7 holds no field users: the store
    # allows the free number, and the multi-user pages stay closed.
    _license(monkeypatch, agent_keys=10)
    license_ = licensing.current_license()
    assert license_ is not None
    assert license_.users is None
    assert licensing.user_limit() == licensing.FREE_USER_LIMIT
    assert licensing.multi_user_allowed() is False


def test_the_users_field_sets_the_number(monkeypatch):
    _license(monkeypatch, users=3)
    license_ = licensing.current_license()
    assert license_ is not None
    assert license_.users == 3
    assert licensing.user_limit() == 3
    assert licensing.multi_user_allowed() is True


@pytest.mark.parametrize(
    "bad", [-1, 0, True, "3", 1.5], ids=["negative", "zero", "bool", "string", "float"]
)
def test_a_bad_users_field_makes_the_token_invalid(bad):
    # The field follows the rule of agent_keys: a bool, a number below 1 and the
    # wrong types make the token invalid, and an invalid token counts as no
    # license. A license must allow at least the free number (the review of
    # step 7): users 0 would refuse the first user of the store.
    assert licensing.evaluate(license_util.sign(users=bad), _pub()) is None


def test_a_free_install_makes_the_first_user_and_refuses_a_second(fresh_world, monkeypatch, capsys):
    # The scenario of step 7 on a new install: the first user works, and the
    # CLI refuses a second active user. The error gives the link of the
    # licensing page and names no other user.
    _no_license(monkeypatch)
    set_db_settings(monkeypatch, fresh_world)
    assert admin_cli.run(["users", "add", "ana"]) == 0
    code = admin_cli.run(["users", "add", "bo"])
    assert code == 1
    err = capsys.readouterr().err
    assert "1 active user" in err
    assert licensing.LICENSE_PAGE_URL in err
    # No second user exists.
    with psycopg.connect(fresh_world.conninfo, row_factory=dict_row) as conn:
        count = conn.execute("SELECT count(*) AS n FROM users").fetchone()["n"]
    assert count == 1


def test_a_license_with_three_users_refuses_a_fourth(conn, monkeypatch):
    _license(monkeypatch, users=3)
    # The seed holds one user (owner). Ana and Bo make three active users.
    users.add_user(conn, "ana", role="member")
    users.add_user(conn, "bo", role="member")
    # The fourth is refused: the error names the number of the license and the
    # link, and names no other user (the leak rule of the build prompt).
    with pytest.raises(StoreError) as exc:
        users.add_user(conn, "cal", role="member")
    assert "3 active users" in exc.value.message
    assert licensing.LICENSE_PAGE_URL in exc.value.message
    # No fourth user exists.
    row = conn.execute("SELECT 1 FROM users WHERE login_name = 'cal'").fetchone()
    assert row is None


def test_the_error_uses_the_singular_for_one_license_user(conn, monkeypatch):
    # The review of step 7: with users 1 the error says "1 active user", not
    # "1 active users". The seed holds one user (owner), so the limit is reached.
    _license(monkeypatch, users=1)
    with pytest.raises(StoreError) as exc:
        users.add_user(conn, "ana", role="member")
    assert "The license allows 1 active user." in exc.value.message
    assert "1 active users" not in exc.value.message
    # No second user exists.
    row = conn.execute("SELECT 1 FROM users WHERE login_name = 'ana'").fetchone()
    assert row is None


def test_a_disabled_user_that_becomes_active_again_needs_room(conn, monkeypatch):
    # The scenario of step 7: a license with two users holds a second user. The
    # license ends (an expired token counts as no license): the store refuses
    # the re-activation at the free limit. No user stops: the owner keeps the
    # keys, and Ana keeps the disabled state.
    _license(monkeypatch, users=2)
    users.add_user(conn, "ana", role="member")
    users.disable_user(conn, "ana")
    _license(monkeypatch, users=5, end_date="2020-01-01")
    assert licensing.current_license() is None
    with pytest.raises(StoreError) as exc:
        users.enable_user(conn, "ana")
    assert "1 active user" in exc.value.message
    assert licensing.LICENSE_PAGE_URL in exc.value.message
    # Ana stays disabled, and the owner keeps the keys.
    row = conn.execute("SELECT active FROM users WHERE login_name = 'ana'").fetchone()
    assert row["active"] is False
    assert authenticate(conn, seed.DEV_KEYS["ui"]) is not None


def test_a_license_that_ends_keeps_the_login_and_the_keys(conn, monkeypatch):
    # Step 7: when a license ends, each user keeps the login and the keys. The
    # store refuses a new user at the free limit.
    _license(monkeypatch, users=5)
    users.add_user(conn, "ana", role="member")
    ana_id = str(conn.execute("SELECT id FROM users WHERE login_name = 'ana'").fetchone()["id"])
    # Ana holds a session and a web key, as a logged-in user does.
    session_id = login.create_session(conn, ana_id, login.utc_now())
    # The license ends: an expired token counts as no license.
    _license(monkeypatch, users=5, end_date="2020-01-01")
    assert licensing.current_license() is None
    # Ana keeps the session and the scope of the web key.
    assert login.resolve_session(conn, session_id, login.utc_now()) is not None
    assert users.web_key_scope(conn, ana_id) is not None
    # The owner keeps the keys too.
    assert authenticate(conn, seed.DEV_KEYS["ui"]) is not None
    # A new user is refused at the free limit.
    with pytest.raises(StoreError) as exc:
        users.add_user(conn, "bo", role="member")
    assert "1 active user" in exc.value.message
    assert licensing.LICENSE_PAGE_URL in exc.value.message


def test_the_cli_enable_refuses_a_user_that_would_break_the_limit(conn, monkeypatch):
    # The CLI keeps the same rule as the pages: a re-activation above the limit
    # fails with the limit error and the link.
    _license(monkeypatch, users=2)
    users.add_user(conn, "ana", role="member")
    users.disable_user(conn, "ana")
    _no_license(monkeypatch)
    args = admin_cli.build_parser().parse_args(["users", "enable", "ana"])
    # The dispatch runs in the test transaction; the error is the StoreError of
    # the limit.
    with pytest.raises(StoreError) as exc:
        admin_cli._dispatch(conn, args)
    assert "1 active user" in exc.value.message
    assert licensing.LICENSE_PAGE_URL in exc.value.message


# --- the license tool (scripts/kenweave_license.py, step 7) -------------------------------------

LICENSE_TOOL = ROOT / "scripts" / "kenweave_license.py"


def _make_key_pair(tmp_path: Path) -> str:
    """Run the tool `keygen` with a private key in the temp folder. Return the
    public key as the base64 of the raw bytes, as the tool prints it."""
    out = subprocess.run(  # noqa: S603 (the license tool of this repo, python from the venv)
        [sys.executable, str(LICENSE_TOOL), "keygen", "--out", str(tmp_path / "private.key")],
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


def _sign(tmp_path: Path, *extra: str) -> str:
    """Run the tool `sign` with the key pair of the temp folder. Return the token."""
    out = subprocess.run(  # noqa: S603 (the license tool of this repo, python from the venv)
        [
            sys.executable,
            str(LICENSE_TOOL),
            "sign",
            "--key",
            str(tmp_path / "private.key"),
            "--customer",
            "Acme",
            "--plan",
            "pro",
            "--end-date",
            "2027-06-01",
            *extra,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


def test_the_license_tool_signs_a_token_with_users(tmp_path):
    # Step 7: sign gets --users. The payload holds the field, and the store
    # checks the token and reads the number.
    if not LICENSE_TOOL.exists():
        pytest.skip("the license tool is in the private scripts/ folder")
    public_b64 = _make_key_pair(tmp_path)
    token = _sign(tmp_path, "--users", "5", "--features", "audit")
    public_key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_b64))
    license_ = licensing.evaluate(token, public_key)
    assert license_ is not None
    assert license_.users == 5
    assert license_.features == frozenset({"audit"})
    assert license_.agent_keys is None


def test_the_license_tool_without_users_allows_the_free_number(tmp_path):
    # A token without --users holds the field users null: the store allows the
    # free number, as for a token of the releases before step 7 (the plan).
    if not LICENSE_TOOL.exists():
        pytest.skip("the license tool is in the private scripts/ folder")
    public_b64 = _make_key_pair(tmp_path)
    token = _sign(tmp_path, "--agent-keys", "10")
    public_key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_b64))
    license_ = licensing.evaluate(token, public_key)
    assert license_ is not None
    assert license_.users is None
    assert license_.agent_keys == 10


# --- the ledger of the license tool -------------------------------------------------------------

LEDGER_FILE = "license_ledger.jsonl"


def _run_tool(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run the license tool with the python of the venv. Return the result."""
    return subprocess.run(  # noqa: S603 (the license tool of this repo, python from the venv)
        [sys.executable, str(LICENSE_TOOL), *args],
        capture_output=True,
        text=True,
        check=check,
    )


def _ledger_rows(tmp_path: Path) -> list[dict]:
    """The lines of the ledger of the temp folder, in file order."""
    text = (_ledger_file(tmp_path)).read_text()
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _ledger_file(tmp_path: Path) -> Path:
    """The default ledger file of the temp folder: the folder of the private key."""
    return tmp_path / LEDGER_FILE


def _base_line(tmp_path: Path) -> dict:
    """Make the key pair and sign the base line of the --from tests. Return its row."""
    _make_key_pair(tmp_path)
    proc = _run_tool(
        "sign",
        "--key",
        str(tmp_path / "private.key"),
        "--customer",
        "Acme",
        "--plan",
        "pro",
        "--features",
        "audit",
        "--agent-keys",
        "7",
        "--users",
        "3",
        "--end-date",
        "2027-06-01",
        "--reason",
        "new",
    )
    assert proc.returncode == 0, proc.stderr
    return _ledger_rows(tmp_path)[0]


@pytest.mark.parametrize(
    "reason", ["new", "renewal", "upgrade", "other"], ids=["new", "renewal", "upgrade", "other"]
)
def test_sign_records_the_reason(tmp_path, reason):
    # The option --reason marks the line. The four words are the only values.
    if not LICENSE_TOOL.exists():
        pytest.skip("the license tool is in the private scripts/ folder")
    _make_key_pair(tmp_path)
    _sign(tmp_path, "--reason", reason)
    assert _ledger_rows(tmp_path)[0]["reason"] == reason


def test_sign_with_a_bad_reason_gives_the_error(tmp_path):
    # The error names the four words.
    if not LICENSE_TOOL.exists():
        pytest.skip("the license tool is in the private scripts/ folder")
    _make_key_pair(tmp_path)
    proc = _run_tool(
        "sign",
        "--key",
        str(tmp_path / "private.key"),
        "--customer",
        "Acme",
        "--plan",
        "pro",
        "--end-date",
        "2027-06-01",
        "--reason",
        "gift",
        check=False,
    )
    assert proc.returncode == 1
    for word in ("new", "renewal", "upgrade", "other"):
        assert word in proc.stderr


def test_sign_appends_one_line_to_the_ledger(tmp_path):
    # The ledger: every sign appends one line. The tool makes the file with the
    # mode 600, like the private key.
    if not LICENSE_TOOL.exists():
        pytest.skip("the license tool is in the private scripts/ folder")
    _make_key_pair(tmp_path)
    token = _sign(
        tmp_path,
        "--features",
        "audit",
        "--agent-keys",
        "10",
        "--users",
        "5",
        "--end-date",
        "2028-12-31",
        "--reason",
        "upgrade",
    )
    rows = _ledger_rows(tmp_path)
    assert len(rows) == 1
    row = rows[0]
    assert row["customer"] == "Acme"
    assert row["plan"] == "pro"
    assert row["features"] == ["audit"]
    assert row["agent_keys"] == 10
    assert row["users"] == 5
    assert row["end_date"] == "2028-12-31"
    assert row["reason"] == "upgrade"
    # The fingerprint is the first 12 hex characters of the sha256 of the token.
    # It is the same value the store logs at the start.
    assert row["fingerprint"] == licensing.token_fingerprint(token)
    assert len(row["fingerprint"]) == 12
    # The date of the signature is a full timestamp in UTC.
    dt.datetime.strptime(row["signed_at"], "%Y-%m-%dT%H:%M:%SZ")
    assert (_ledger_file(tmp_path).stat().st_mode & 0o777) == 0o600


def test_the_ledger_holds_no_token(tmp_path):
    # The ledger never holds the token or the private key.
    if not LICENSE_TOOL.exists():
        pytest.skip("the license tool is in the private scripts/ folder")
    _make_key_pair(tmp_path)
    token = _sign(tmp_path, "--users", "5")
    text = _ledger_file(tmp_path).read_text()
    assert token not in text
    assert token.split(".")[0] not in text
    assert "PRIVATE KEY" not in text


def test_sign_with_the_ledger_option_uses_the_other_file(tmp_path):
    # The option --ledger sets another ledger file. The default file stays away.
    if not LICENSE_TOOL.exists():
        pytest.skip("the license tool is in the private scripts/ folder")
    _make_key_pair(tmp_path)
    other = tmp_path / "records.jsonl"
    _run_tool(
        "sign",
        "--key",
        str(tmp_path / "private.key"),
        "--customer",
        "Acme",
        "--plan",
        "pro",
        "--end-date",
        "2027-06-01",
        "--ledger",
        str(other),
    )
    assert json.loads(other.read_text())["customer"] == "Acme"
    assert not _ledger_file(tmp_path).exists()


def test_sign_from_copies_the_values_of_the_line(tmp_path):
    # sign --from reads the line and copies its values. The reason is not copied:
    # it marks this signature, so the option --reason is needed.
    if not LICENSE_TOOL.exists():
        pytest.skip("the license tool is in the private scripts/ folder")
    base = _base_line(tmp_path)
    proc = _run_tool(
        "sign",
        "--key",
        str(tmp_path / "private.key"),
        "--from",
        base["fingerprint"],
        "--reason",
        "renewal",
        "--end-date",
        "2029-12-31",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    rows = _ledger_rows(tmp_path)
    assert len(rows) == 2
    row = rows[1]
    assert row["customer"] == "Acme"
    assert row["plan"] == "pro"
    assert row["features"] == ["audit"]
    assert row["agent_keys"] == 7
    assert row["users"] == 3
    assert row["end_date"] == "2029-12-31"
    assert row["reason"] == "renewal"


@pytest.mark.parametrize(
    "option",
    ["--customer", "--plan", "--features", "--agent-keys", "--users", "--end-date"],
    ids=["customer", "plan", "features", "agent-keys", "users", "end-date"],
)
def test_sign_from_let_one_option_replace_one_value(tmp_path, option):
    # Each option that follows replaces one value of the line.
    if not LICENSE_TOOL.exists():
        pytest.skip("the license tool is in the private scripts/ folder")
    base = _base_line(tmp_path)
    values = {
        "--customer": ("Beta", "customer", "Beta"),
        "--plan": ("team", "plan", "team"),
        "--features": ("beta", "features", ["beta"]),
        "--agent-keys": ("12", "agent_keys", 12),
        "--users": ("9", "users", 9),
        "--end-date": ("2029-01-31", "end_date", "2029-01-31"),
    }
    value, field, expected = values[option]
    proc = _run_tool(
        "sign",
        "--key",
        str(tmp_path / "private.key"),
        "--from",
        base["fingerprint"],
        "--reason",
        "new",
        option,
        value,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    row = _ledger_rows(tmp_path)[1]
    assert row[field] == expected
    for other in ("customer", "plan", "features", "agent_keys", "users", "end_date"):
        if other != field:
            assert row[other] == base[other]


def test_sign_from_without_reason_gives_the_error(tmp_path):
    # The reason marks this signature, not the old one. --from needs --reason.
    if not LICENSE_TOOL.exists():
        pytest.skip("the license tool is in the private scripts/ folder")
    base = _base_line(tmp_path)
    proc = _run_tool(
        "sign",
        "--key",
        str(tmp_path / "private.key"),
        "--from",
        base["fingerprint"],
        check=False,
    )
    assert proc.returncode == 1
    assert "--reason" in proc.stderr
    for word in ("new", "renewal", "upgrade", "other"):
        assert word in proc.stderr


def test_sign_from_with_an_unknown_fingerprint_gives_the_error(tmp_path):
    # The error names the command ledger. It names it also without a ledger file.
    if not LICENSE_TOOL.exists():
        pytest.skip("the license tool is in the private scripts/ folder")
    _base_line(tmp_path)
    proc = _run_tool(
        "sign",
        "--key",
        str(tmp_path / "private.key"),
        "--from",
        "000000000000",
        "--reason",
        "new",
        check=False,
    )
    assert proc.returncode == 1
    assert "000000000000" in proc.stderr
    assert "ledger" in proc.stderr
    proc = _run_tool(
        "sign",
        "--key",
        str(tmp_path / "private.key"),
        "--from",
        "000000000000",
        "--reason",
        "new",
        "--ledger",
        str(tmp_path / "none.jsonl"),
        check=False,
    )
    assert proc.returncode == 1
    assert "ledger" in proc.stderr


def test_ledger_prints_the_table_and_filters_by_customer(tmp_path):
    # The command ledger prints one line for each token. The option --customer
    # shows one customer.
    if not LICENSE_TOOL.exists():
        pytest.skip("the license tool is in the private scripts/ folder")
    _make_key_pair(tmp_path)
    _sign(tmp_path, "--reason", "new")
    proc = _run_tool(
        "sign",
        "--key",
        str(tmp_path / "private.key"),
        "--customer",
        "Beta",
        "--plan",
        "team",
        "--features",
        "audit,beta",
        "--users",
        "4",
        "--end-date",
        "2028-06-01",
        "--reason",
        "upgrade",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    rows = _ledger_rows(tmp_path)
    out = _run_tool("ledger", "--key", str(tmp_path / "private.key"))
    lines = out.stdout.splitlines()
    assert len(lines) == 3
    header = lines[0]
    for column in (
        "DATE",
        "CUSTOMER",
        "PLAN",
        "USERS",
        "AGENT KEYS",
        "FEATURES",
        "END DATE",
        "REASON",
        "FINGERPRINT",
    ):
        assert column in header
    # One line for each token, in the order of the signs.
    assert "Acme" in lines[1]
    assert "Beta" in lines[2]
    assert rows[0]["fingerprint"] in lines[1]
    assert rows[1]["fingerprint"] in lines[2]
    assert "2027-06-01" in lines[1]
    assert "2028-06-01" in lines[2]
    assert "new" in lines[1]
    assert "upgrade" in lines[2]
    assert "audit,beta" in lines[2]
    # The first token holds no users, no agent keys and no features: the cells
    # show '-'.
    assert " - " in lines[1]
    # The filter shows one customer.
    out = _run_tool("ledger", "--key", str(tmp_path / "private.key"), "--customer", "Acme")
    assert "Acme" in out.stdout
    assert "Beta" not in out.stdout
    assert rows[1]["fingerprint"] not in out.stdout


def test_ledger_without_a_file_and_without_a_match(tmp_path):
    # No ledger file: a note on stderr and the exit code 0. The first sign makes
    # the file. A customer with no line: the header and a note on stderr.
    if not LICENSE_TOOL.exists():
        pytest.skip("the license tool is in the private scripts/ folder")
    _make_key_pair(tmp_path)
    proc = _run_tool("ledger", "--key", str(tmp_path / "private.key"), check=False)
    assert proc.returncode == 0
    assert "No ledger at" in proc.stderr
    _sign(tmp_path)
    proc = _run_tool(
        "ledger",
        "--key",
        str(tmp_path / "private.key"),
        "--customer",
        "Nobody",
        check=False,
    )
    assert proc.returncode == 0
    assert "Nobody" in proc.stderr
    assert "DATE" in proc.stdout


def test_ledger_without_key_and_ledger_gives_the_error(tmp_path):
    # The error names both options.
    if not LICENSE_TOOL.exists():
        pytest.skip("the license tool is in the private scripts/ folder")
    proc = _run_tool("ledger", check=False)
    assert proc.returncode == 1
    assert "--ledger" in proc.stderr
    assert "--key" in proc.stderr


@pytest.mark.parametrize("command", ["ledger", "sign-from"], ids=["ledger", "sign-from"])
def test_a_broken_line_stops_the_command_with_the_line_number(tmp_path, command):
    # A line that is not valid JSON stops ledger and sign --from. The error names
    # the line number. The tool never rewrites the file, it only appends.
    if not LICENSE_TOOL.exists():
        pytest.skip("the license tool is in the private scripts/ folder")
    _make_key_pair(tmp_path)
    ledger = _ledger_file(tmp_path)
    good = json.dumps({"customer": "Acme", "plan": "pro", "fingerprint": "3fa2c19d0b7e"})
    ledger.write_text(good + "\n" + "{broken\n")
    before = ledger.read_text()
    if command == "ledger":
        proc = _run_tool("ledger", "--key", str(tmp_path / "private.key"), check=False)
    else:
        proc = _run_tool(
            "sign",
            "--key",
            str(tmp_path / "private.key"),
            "--from",
            "3fa2c19d0b7e",
            "--reason",
            "new",
            check=False,
        )
    assert proc.returncode == 1
    assert "line 2" in proc.stderr
    assert ledger.read_text() == before


def test_the_store_logs_the_same_fingerprint_that_the_tool_writes(tmp_path, monkeypatch, caplog):
    # The tool and the store hold their own copy of the fingerprint function. The
    # test signs with the tool and logs with the store, and checks the same value.
    if not LICENSE_TOOL.exists():
        pytest.skip("the license tool is in the private scripts/ folder")
    public_b64 = _make_key_pair(tmp_path)
    public_key_file = tmp_path / "public_key.txt"
    public_key_file.write_text(public_b64 + "\n")
    token = _sign(tmp_path, "--users", "5", "--reason", "renewal")
    fingerprint = _ledger_rows(tmp_path)[0]["fingerprint"]
    assert fingerprint == licensing.token_fingerprint(token)
    monkeypatch.setenv("KENWEAVE_LICENSE_KEY", token)
    monkeypatch.setenv("KENWEAVE_LICENSE_PUBLIC_KEY_PATH", str(public_key_file))
    with caplog.at_level(logging.INFO, logger="kenweave"):
        licensing.startup_check()
    text = caplog.text
    assert fingerprint in text
    assert "2027-06-01" in text
    assert token not in text


@pytest.mark.parametrize(
    "option, value, minimum",
    [
        ("--users", "0", "1 or more"),
        ("--users", "-1", "1 or more"),
        ("--agent-keys", "-1", "0 or more"),
    ],
    ids=["users-zero", "users-negative", "agent-keys-negative"],
)
def test_sign_refuses_a_value_the_store_refuses(tmp_path, option, value, minimum):
    # The store refuses users below 1 (the review of step 7) and agent keys
    # below 0 (the rule of part 3). The tool refuses them before the signature:
    # the ledger never holds a token that the store refuses.
    if not LICENSE_TOOL.exists():
        pytest.skip("the license tool is in the private scripts/ folder")
    _make_key_pair(tmp_path)
    proc = _run_tool(
        "sign",
        "--key",
        str(tmp_path / "private.key"),
        "--customer",
        "Acme",
        "--plan",
        "pro",
        "--end-date",
        "2027-06-01",
        option,
        value,
        check=False,
    )
    assert proc.returncode == 1
    assert option in proc.stderr
    assert minimum in proc.stderr
    # No line in the ledger: the refusal happens before the signature.
    assert not _ledger_file(tmp_path).exists()


@pytest.mark.parametrize(
    "field, value, option",
    [
        ("users", 0, "--users"),
        ("agent_keys", -1, "--agent-keys"),
    ],
    ids=["users-zero", "agent-keys-negative"],
)
def test_sign_from_refuses_a_value_the_store_refuses(tmp_path, field, value, option):
    # The check applies to the values of the line too: a hand-written line with
    # a bad value never reaches the signature.
    if not LICENSE_TOOL.exists():
        pytest.skip("the license tool is in the private scripts/ folder")
    _make_key_pair(tmp_path)
    row = {
        "customer": "Acme",
        "plan": "pro",
        "end_date": "2027-06-01",
        "fingerprint": "3fa2c19d0b7e",
        field: value,
    }
    _ledger_file(tmp_path).write_text(json.dumps(row) + "\n")
    proc = _run_tool(
        "sign",
        "--key",
        str(tmp_path / "private.key"),
        "--from",
        "3fa2c19d0b7e",
        "--reason",
        "new",
        check=False,
    )
    assert proc.returncode == 1
    assert option in proc.stderr
    # The tool only appends: the line stays as it is.
    assert _ledger_rows(tmp_path)[0][field] == value


def test_sign_with_the_smallest_values_works(tmp_path):
    # users 1 and agent keys 0: the store allows both, so the tool signs and
    # the ledger holds the line.
    if not LICENSE_TOOL.exists():
        pytest.skip("the license tool is in the private scripts/ folder")
    _make_key_pair(tmp_path)
    _sign(tmp_path, "--users", "1", "--agent-keys", "0")
    row = _ledger_rows(tmp_path)[0]
    assert row["users"] == 1
    assert row["agent_keys"] == 0
