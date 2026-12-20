"""The requester and the proof (docs/plans/done/key-kind-requester-plan.md, part 3).

The write tools hold the optional inputs `requester` and `requester_proof`. The store
checks the form, matches the Telegram ID to a person over all records, and verifies
the proof: the signature of the public key of the calling key, a time less than five
minutes old, and a new nonce. The audit row gets `on_behalf_of`, `requester_verified`
and `requester_key`, and the page and the CLI show the requester with the name of the
person only to a key that sees the person.
"""

import base64
import datetime as dt
import json
import secrets
from types import SimpleNamespace

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from psycopg.rows import dict_row

from kenweave import admin_cli, keys, requester, service, users
from kenweave.migrate import migrate
from kenweave.scope import authenticate, hash_key
from kenweave.seed import DEV_KEYS

from .conftest import ROOT, World, _fresh_database, make_key, set_db_settings
from .test_http import base_url, client_for, world  # noqa: F401  (module fixtures)

# The paid module of the folder ee (part 3 of the open-source release plan). The repo
# holds the folder, the public release does not. Skip the display tests only when the
# folder is absent; when it is present, the import is unguarded, so a broken import
# fails in the repo.
if (ROOT / "ee").is_dir():
    from kenweave_ee import audit_summary
else:
    audit_summary = None

_paid = pytest.mark.skipif(
    not (ROOT / "ee").is_dir(),
    reason="the audit summary is in the paid ee/ folder, which this build does not hold",
)

TELEGRAM_ID = "424242"
UNMATCHED_ID = "999999"


@pytest.fixture(scope="module")
def setup(world):
    """The channel of jan, the channel of maria, and the public key of family-bot."""
    family_bot_key = Ed25519PrivateKey.generate()
    other_key = Ed25519PrivateKey.generate()
    pub = base64.b64encode(family_bot_key.public_key().public_bytes_raw()).decode("ascii")
    with psycopg.connect(world.conninfo, row_factory=dict_row, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO channels (entity_id, kind, value) VALUES (%s, 'telegram', %s)",
            (world.ids["jan"], TELEGRAM_ID),
        )
        conn.execute(
            "INSERT INTO channels (entity_id, kind, value) VALUES (%s, 'telegram', %s)",
            (world.ids["maria"], "555555"),
        )
        # Jan and maria both hold the ID 666666: the ID matches no one, so the store
        # never guesses which of them asked (the review of the PR, 2026-12-02).
        conn.execute(
            "INSERT INTO channels (entity_id, kind, value) VALUES (%s, 'telegram', %s)",
            (world.ids["jan"], "666666"),
        )
        conn.execute(
            "INSERT INTO channels (entity_id, kind, value) VALUES (%s, 'telegram', %s)",
            (world.ids["maria"], "666666"),
        )
        keys.set_key_requester_key(conn, "family-bot", pub)
    return SimpleNamespace(family_bot_key=family_bot_key, other_key=other_key, pub=pub)


def _proof(private_key, tool, req, args, time_value=None, nonce=None, signature=None):
    """The proof `<time>.<nonce>.<signature>`, as the plugin makes it."""
    plain = {k: v for k, v in args.items() if k not in ("requester", "requester_proof")}
    if time_value is None:
        time_value = int(dt.datetime.now(dt.UTC).timestamp())
    if nonce is None:
        nonce = secrets.token_hex(16)
    text = (
        f"{tool}\n{req}\n{time_value}\n{nonce}\n"
        f"{json.dumps(plain, sort_keys=True, separators=(',', ':'), ensure_ascii=True)}"
    )
    if signature is None:
        signature = base64.b64encode(private_key.sign(text.encode("utf-8"))).decode("ascii")
    return f"{time_value}.{nonce}.{signature}"


def _note_args(world, text, req=None, signer=None, linked=("dana",), audience=None):
    """The wire arguments of an add_note call. With a requester and a signer, the
    proof is over the same arguments, as the plugin makes it."""
    args = {"text": text, "linked_ids": [world.ids[short] for short in linked]}
    if audience is not None:
        args["audience"] = audience
    if req is not None:
        args["requester"] = req
    if signer is not None:
        args["requester_proof"] = _proof(signer, "add_note", req, args)
    return args


async def _call(base_url, key, tool, args):
    async with client_for(base_url, key) as client:
        return await client.call_tool(tool, args)


def _error_of(result):
    data = result.structured_content
    return data["error"]["code"], data["error"]["message"]


def _latest_audit(world, tool):
    with psycopg.connect(world.conninfo, row_factory=dict_row, autocommit=True) as conn:
        return conn.execute(
            "SELECT * FROM audit_log WHERE tool = %s ORDER BY id DESC LIMIT 1", (tool,)
        ).fetchone()


# --- the audit row of a write of an agent --------------------------------------------------


async def test_a_write_of_an_agent_keeps_the_requester_in_the_audit_row(setup, world, base_url):
    req = f"telegram:{TELEGRAM_ID}"
    args = _note_args(world, "A note about Dana.", req, setup.family_bot_key)
    result = await _call(base_url, DEV_KEYS["family-bot"], "add_note", args)
    assert not result.is_error, result.structured_content
    # The answer to the bot never names the matched person.
    assert "Jan" not in json.dumps(result.structured_content)
    row = _latest_audit(world, "add_note")
    assert row["on_behalf_of"] == {"requester": req, "person_id": world.ids["jan"]}
    assert row["requester_verified"] is True
    assert row["requester_key"] == keys._public_key_fingerprint(setup.pub)


# --- the form and the kind of the key ------------------------------------------------------


async def test_a_key_of_the_kind_person_cannot_name_a_requester(setup, world, base_url):
    req = f"telegram:{TELEGRAM_ID}"
    args = _note_args(world, "A note from the person key.", req, setup.family_bot_key)
    result = await _call(base_url, DEV_KEYS["ui"], "add_note", args)
    code, message = _error_of(result)
    assert code == "invalid_input"
    assert "kind person" in message


@pytest.mark.parametrize(
    "req",
    [
        "user:424242",
        "telegram:abc",
        "telegram:",
        "telegram:42a",
        "bot:",
        "schedule:",
        "telegram 424242",
    ],
)
async def test_a_wrong_form_fails_with_invalid_input(setup, world, base_url, req):
    args = _note_args(world, f"A note, the form {req}.", req)
    result = await _call(base_url, DEV_KEYS["family-bot"], "add_note", args)
    code, message = _error_of(result)
    assert code == "invalid_input"
    assert message == (
        "The 'requester' has a wrong form. "
        "Use 'telegram:<id>', 'bot:<name>' or 'schedule:<job id>'."
    )


# --- the proof -----------------------------------------------------------------------------


async def test_a_valid_proof_is_accepted(setup, world, base_url):
    req = f"bot:{'cos-bot'}"
    args = _note_args(world, "A note, the proof of a bot.", req, setup.family_bot_key)
    result = await _call(base_url, DEV_KEYS["family-bot"], "add_note", args)
    assert not result.is_error, result.structured_content
    row = _latest_audit(world, "add_note")
    assert row["requester_verified"] is True and row["on_behalf_of"]["requester"] == req


async def test_each_proof_failure_fails(setup, world, base_url):
    """The cases of the plan: a wrong signature, a proof of another key, a changed
    argument, a changed tool name, a time older than five minutes, and a nonce used
    before. Each gets the proof error."""
    req = f"telegram:{TELEGRAM_ID}"
    proof_error = (
        "The requester has no valid proof. Make sure that the people-requester plugin "
        "of this bot works."
    )
    now = int(dt.datetime.now(dt.UTC).timestamp())

    # 1. A wrong signature: a signature of another key.
    plain = _note_args(world, "The proof, wrong signature.")
    code, message = _error_of(
        await _call(
            base_url,
            DEV_KEYS["family-bot"],
            "add_note",
            {
                **plain,
                "requester": req,
                "requester_proof": _proof(setup.other_key, "add_note", req, plain),
            },
        )
    )
    assert (code, message) == ("invalid_input", proof_error)

    # 3. A changed argument: the signature is over other arguments.
    plain = _note_args(world, "The proof, changed argument.")
    good = _proof(setup.family_bot_key, "add_note", req, {"text": "signed text"})
    code, message = _error_of(
        await _call(
            base_url,
            DEV_KEYS["family-bot"],
            "add_note",
            {**plain, "requester": req, "requester_proof": good},
        )
    )
    assert (code, message) == ("invalid_input", proof_error)

    # 4. A changed tool name: the signature is over another tool.
    plain = _note_args(world, "The proof, changed tool.")
    good = _proof(setup.family_bot_key, "set_person", req, plain)
    code, message = _error_of(
        await _call(
            base_url,
            DEV_KEYS["family-bot"],
            "add_note",
            {**plain, "requester": req, "requester_proof": good},
        )
    )
    assert (code, message) == ("invalid_input", proof_error)

    # 5. A time older than five minutes.
    old = now - 6 * 60
    plain = _note_args(world, "The proof, an old time.")
    good = _proof(setup.family_bot_key, "add_note", req, plain, time_value=old)
    code, message = _error_of(
        await _call(
            base_url,
            DEV_KEYS["family-bot"],
            "add_note",
            {**plain, "requester": req, "requester_proof": good},
        )
    )
    assert (code, message) == ("invalid_input", proof_error)

    # 6. A nonce used before: the first call keeps the nonce, the second fails.
    plain = _note_args(world, "The proof, a nonce.")
    good = _proof(setup.family_bot_key, "add_note", req, plain)
    first = await _call(
        base_url,
        DEV_KEYS["family-bot"],
        "add_note",
        {**plain, "requester": req, "requester_proof": good},
    )
    assert not first.is_error, first.structured_content
    code, message = _error_of(
        await _call(
            base_url,
            DEV_KEYS["family-bot"],
            "add_note",
            {**plain, "requester": req, "requester_proof": good},
        )
    )
    assert (code, message) == ("invalid_input", proof_error)


async def test_a_requester_without_a_proof_fails_on_a_key_with_a_public_key(setup, world, base_url):
    req = f"telegram:{TELEGRAM_ID}"
    args = _note_args(world, "A note, no proof.", req)
    code, message = _error_of(await _call(base_url, DEV_KEYS["family-bot"], "add_note", args))
    assert code == "invalid_input"
    assert "no valid proof" in message


async def test_a_key_without_a_public_key_keeps_the_requester_as_said_by_the_client(
    setup, world, base_url
):
    req = f"telegram:{TELEGRAM_ID}"
    # the network bot sees jan through the label work: the note holds the label work, and the
    # name of jan shows to network_bot.
    args = _note_args(
        world, "A note, a client without a key.", req, linked=("jan",), audience="work"
    )
    result = await _call(base_url, DEV_KEYS["network-bot"], "add_note", args)
    assert not result.is_error, result.structured_content
    row = _latest_audit(world, "add_note")
    assert row["requester_verified"] is False
    assert row["on_behalf_of"] == {"requester": req, "person_id": world.ids["jan"]}
    assert row["requester_key"] is None
    # The display of the requester is in the paid ee/ folder.
    if audit_summary is None:
        pytest.skip("the audit display is in the paid ee/ folder, which this build does not hold")
    day = _day_rows(setup, world, "network-bot")
    assert any(
        row_["requester"] == f"telegram:{TELEGRAM_ID} for Jan Vos, said by the client"
        for row_ in day
    )


# --- the display: the name only to a key that sees the person ------------------------------


def _day_rows(setup, world, viewer, key_name=None):
    with psycopg.connect(world.conninfo, row_factory=dict_row, autocommit=True) as conn:
        scope = authenticate(conn, DEV_KEYS[viewer])
        zone = audit_summary.display_zone()[1]
        day = audit_summary.zone_day(dt.datetime.now(dt.UTC), zone)
        return audit_summary.day_rows(conn, scope, day, key_name or viewer)


async def test_the_telegram_id_shows_the_name_only_to_a_key_that_sees_the_person(
    setup, world, base_url
):
    req = f"telegram:{TELEGRAM_ID}"
    # The note holds the label daycare, so both viewers see the row. ui sees jan
    # through family, and reader does not see jan.
    args = _note_args(
        world,
        "A note for the display.",
        req,
        setup.family_bot_key,
        linked=("dana",),
        audience="daycare",
    )
    result = await _call(base_url, DEV_KEYS["family-bot"], "add_note", args)
    assert not result.is_error, result.structured_content
    # The display is in the paid ee/ folder.
    if audit_summary is None:
        pytest.skip("the audit display is in the paid ee/ folder, which this build does not hold")
    # ui holds the label family: it sees jan, and gets the name.
    rows_ui = _day_rows(setup, world, "ui", "family-bot")
    assert any(
        row_["requester"] == f"telegram:{TELEGRAM_ID} for Jan Vos, set by the gateway"
        for row_ in rows_ui
    )
    # reader holds the label daycare: it sees the note, but not jan.
    rows_reader = _day_rows(setup, world, "reader", "family-bot")
    assert any(
        row_["requester"] == f"telegram:{TELEGRAM_ID} for unknown, set by the gateway"
        for row_ in rows_reader
    )


async def test_an_unmatched_telegram_id_shows_unknown(setup, world, base_url):
    req = f"telegram:{UNMATCHED_ID}"
    args = _note_args(world, "A note for an unmatched ID.", req, setup.family_bot_key)
    result = await _call(base_url, DEV_KEYS["family-bot"], "add_note", args)
    assert not result.is_error, result.structured_content
    row = _latest_audit(world, "add_note")
    assert row["on_behalf_of"]["person_id"] is None
    # The display is in the paid ee/ folder.
    if audit_summary is None:
        pytest.skip("the audit display is in the paid ee/ folder, which this build does not hold")
    rows_ui = _day_rows(setup, world, "ui", "family-bot")
    assert any(
        row_["requester"] == f"telegram:{UNMATCHED_ID} for unknown, set by the gateway"
        for row_ in rows_ui
    )


async def test_a_telegram_id_of_two_persons_matches_no_one(setup, world, base_url):
    # Jan and maria both hold the ID 666666: the ID matches no one, so the store
    # never guesses which of them asked.
    req = "telegram:666666"
    args = _note_args(world, "A note for a shared ID.", req, setup.family_bot_key)
    result = await _call(base_url, DEV_KEYS["family-bot"], "add_note", args)
    assert not result.is_error, result.structured_content
    row = _latest_audit(world, "add_note")
    assert row["on_behalf_of"]["person_id"] is None
    # The display is in the paid ee/ folder.
    if audit_summary is None:
        pytest.skip("the audit display is in the paid ee/ folder, which this build does not hold")
    rows_ui = _day_rows(setup, world, "ui", "family-bot")
    assert any(
        row_["requester"] == "telegram:666666 for unknown, set by the gateway" for row_ in rows_ui
    )


def test_a_bot_name_resolves_among_the_keys_of_the_calling_user(world):
    # A key name is unique for each user only (migration 0030). The bot:<name>
    # requester resolves among the keys of the user of the calling key. Two users
    # each hold a key `twin-bot`, with a different person: the call of each user
    # matches the person of its own twin. A user without a key of that name
    # matches no one, as an unmatched telegram ID does.
    with psycopg.connect(world.conninfo, row_factory=dict_row, autocommit=True) as conn:
        ana = users.add_user(conn, "ana")
        lonely = users.add_user(conn, "lonely")
        make_key(
            conn,
            "twin-bot",
            world.ids["user:owner"],
            key_hash=hash_key("k-twin-owner"),
            person_id=world.ids["jan"],
        )
        make_key(
            conn,
            "twin-bot",
            ana,
            key_hash=hash_key("k-twin-ana"),
            person_id=world.ids["maria"],
        )
        make_key(conn, "caller-ana", ana, key_hash=hash_key("k-caller-ana"))
        make_key(conn, "caller-lonely", lonely, key_hash=hash_key("k-caller-lonely"))
        # The call of ana matches the twin of ana, not the twin of the owner user.
        scope = authenticate(conn, "k-caller-ana")
        out = requester.check(conn, scope, "add_note", {}, "bot:twin-bot", None)
        assert out is not None
        assert out["on_behalf_of"]["person_id"] == world.ids["maria"]
        # The call of the owner matches its own twin.
        scope = authenticate(conn, "k-twin-owner")
        out = requester.check(conn, scope, "add_note", {}, "bot:twin-bot", None)
        assert out is not None
        assert out["on_behalf_of"]["person_id"] == world.ids["jan"]
        # A user without a key of that name matches no one.
        scope = authenticate(conn, "k-caller-lonely")
        out = requester.check(conn, scope, "add_note", {}, "bot:twin-bot", None)
        assert out is not None
        assert out["on_behalf_of"]["person_id"] is None


async def test_a_write_without_a_requester_shows_not_given(setup, world, base_url):
    args = _note_args(world, "A note, no requester.")
    result = await _call(base_url, DEV_KEYS["family-bot"], "add_note", args)
    assert not result.is_error, result.structured_content
    row = _latest_audit(world, "add_note")
    assert row["on_behalf_of"] is None and row["requester_verified"] is None
    # The display is in the paid ee/ folder.
    if audit_summary is None:
        pytest.skip("the audit display is in the paid ee/ folder, which this build does not hold")
    assert any(
        row_["requester"] == "not given" for row_ in _day_rows(setup, world, "ui", "family-bot")
    )


# --- the redact ---------------------------------------------------------------------------


async def test_the_redact_blanks_the_on_behalf_of(setup, world, base_url):
    # The test writes its own row with a requester of jan, so the redact has a row of
    # jan to blank. It does not rely on the rows of the earlier tests of this module:
    # under pytest-xdist each worker has its own database, and those tests may run on
    # another worker. The redact of jan blanks the rows, as the GDPR plan says (the
    # redact of part 7 of that plan, extended by part 3 of the key-kind plan).
    req = f"telegram:{TELEGRAM_ID}"
    args = _note_args(world, "A note for the redact.", req, setup.family_bot_key)
    result = await _call(base_url, DEV_KEYS["family-bot"], "add_note", args)
    assert not result.is_error, result.structured_content
    conn = psycopg.connect(world.conninfo, row_factory=dict_row, autocommit=True)
    with conn.transaction():
        count = service._redact_person_rows(conn, world.ids["jan"])
    conn.close()
    assert count >= 1
    with psycopg.connect(world.conninfo, row_factory=dict_row, autocommit=True) as conn:
        left = conn.execute(
            "SELECT count(*) AS n FROM audit_log WHERE on_behalf_of::text LIKE %s",
            (f"%%{world.ids['jan']}%%",),
        ).fetchone()
    assert left["n"] == 0


# --- the CLI -----------------------------------------------------------------------------


@_paid
def test_the_cli_audit_rows_show_the_requester(monkeypatch, capsys):
    url = _fresh_database("people_cli_requester")
    with psycopg.connect(url, row_factory=dict_row, autocommit=True) as conn:
        migrate(conn)
        from kenweave.seed import load

        load(conn)
        key_id = conn.execute("SELECT id FROM keys WHERE name = 'family-bot'").fetchone()["id"]
        jan = str(
            conn.execute("SELECT id FROM entities WHERE display_name = 'Jan Vos'").fetchone()["id"]
        )
        # The row targets a real note, as the add_note row of the store does.
        note = str(
            conn.execute(
                "SELECT id FROM entities WHERE type = 'note' ORDER BY id LIMIT 1"
            ).fetchone()["id"]
        )
        conn.execute(
            "INSERT INTO audit_log (key_id, tool, action, target_type, target_id,"
            " on_behalf_of, requester_verified, requester_key)"
            " VALUES (%s, 'add_note', 'create', 'entity', %s,"
            " %s, true, 'abcd1234abcd1234')",
            (
                key_id,
                note,
                psycopg.types.json.Jsonb(
                    {"requester": f"telegram:{TELEGRAM_ID}", "person_id": jan}
                ),
            ),
        )
    monkeypatch.setenv("KENWEAVE_PAID", "1")
    set_db_settings(monkeypatch, World(url, {}))
    code = admin_cli.run(
        [
            "audit",
            "rows",
            "--day",
            dt.datetime.now(dt.UTC).date().isoformat(),
            "--key",
            "family-bot",
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert f"telegram:{TELEGRAM_ID} for Jan Vos, set by the gateway" in out
