"""The review through a bot (docs/plans/done/key-kind-requester-plan.md, part 4).

`review_action` uses the same service functions as the Keep and Confirm buttons of the
review page. The store allows the call only when all the rules of part 4 hold: the key
has the kind agent and write access, the store verified the requester, the requester
matches a person, that person holds an admin key of the kind person, and both keys see
the target person. The errors name no person and no key.
"""

import base64
import datetime as dt
import json
import secrets
import uuid
from types import SimpleNamespace

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from psycopg.rows import dict_row

from kenweave.seed import DEV_KEYS

from .conftest import make_key
from .test_http import base_url, client_for, world  # noqa: F401  (module fixtures)

TELEGRAM_ID = "424242"
FORBIDDEN = (
    "This person may not review this record through a bot. Use the review page of the web app."
)
NEEDS_REQUESTER = (
    "review_action needs a requester that the gateway sets. Install the "
    "people-requester plugin, see docs/howtos/hermes-requester.md. Do not set the "
    "requester yourself."
)


@pytest.fixture(scope="module")
def setup(world):
    """The channels, the admin key of jan, the admin key of otto, and the public key
    of family-bot."""
    family_bot_key = Ed25519PrivateKey.generate()
    pub = base64.b64encode(family_bot_key.public_key().public_bytes_raw()).decode("ascii")
    with psycopg.connect(world.conninfo, row_factory=dict_row, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO channels (entity_id, kind, value) VALUES (%s, 'telegram', %s)",
            (world.ids["jan"], TELEGRAM_ID),
        )
        # Maria holds no admin key, for the rule 4 case.
        conn.execute(
            "INSERT INTO channels (entity_id, kind, value) VALUES (%s, 'telegram', %s)",
            (world.ids["maria"], "555555"),
        )
        # The person key of jan, as part 2 of the plan gives it.
        conn.execute("UPDATE keys SET person_id = %s WHERE name = 'ui'", (world.ids["jan"],))
        # the network bot, the other bot, holds jan as its person, as the bot keys of the store
        # do: a `bot:network-bot` requester maps to jan, who holds the admin key. The
        # telegram rule of part 4 refuses a review asked over a bot.
        conn.execute(
            "UPDATE keys SET person_id = %s WHERE name = 'network-bot'", (world.ids["jan"],)
        )
        # Otto holds an admin key of his own, for the rule 5 cases. The key holds the
        # label work, and otto holds the labels work and daycare, so the key sees otto,
        # and family_bot, the bot, sees otto through daycare.
        otto = conn.execute(
            "INSERT INTO entities (type, display_name) VALUES ('person', 'Otto van Otter')"
            " RETURNING id"
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
            (otto, world.ids["label:work"]),
        )
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
            (otto, world.ids["label:daycare"]),
        )
        conn.execute(
            "INSERT INTO channels (entity_id, kind, value) VALUES (%s, 'telegram', '777777')",
            (otto,),
        )
        # A key that writes must have a label for the entities that it makes. The
        # user of the key holds the role admin (migration 0030), and the key is of
        # the kind person, so the review check of the plan holds.
        make_key(
            conn,
            "otto_admin",
            world.ids["user:owner"],
            access="write",
            key_hash=uuid.uuid4().hex,
            kind="person",
            default_label_id=world.ids["label:work"],
            person_id=otto,
            labels=[world.ids["label:work"]],
        )
        # The public key of family_bot, the bot key of the tests, and of network_bot, the other
        # bot of decision 2 of the plan.
        from kenweave import keys

        network_bot_pub = base64.b64encode(family_bot_key.public_key().public_bytes_raw()).decode(
            "ascii"
        )
        keys.set_key_requester_key(conn, "family-bot", pub)
        keys.set_key_requester_key(conn, "network-bot", network_bot_pub)
    return SimpleNamespace(family_bot_key=family_bot_key, pub=pub, otto=str(otto))


def _proof(private_key, tool, req, args):
    """The proof `<time>.<nonce>.<signature>`, as the plugin makes it."""
    plain = {k: v for k, v in args.items() if k not in ("requester", "requester_proof")}
    time_value = int(dt.datetime.now(dt.UTC).timestamp())
    nonce = secrets.token_hex(16)
    text = (
        f"{tool}\n{req}\n{time_value}\n{nonce}\n"
        f"{json.dumps(plain, sort_keys=True, separators=(',', ':'), ensure_ascii=True)}"
    )
    signature = base64.b64encode(private_key.sign(text.encode("utf-8"))).decode("ascii")
    return f"{time_value}.{nonce}.{signature}"


async def _call(base_url, key, args):
    async with client_for(base_url, key) as client:
        return await client.call_tool("review_action", args)


def _error_of(result):
    data = result.structured_content
    return data["error"]["code"], data["error"]["message"]


def _jan_args(setup, world, action, field=None, item=None):
    """A call of family-bot, the verified requester of jan, and the target dana."""
    req = f"telegram:{TELEGRAM_ID}"
    args = {"person_id": world.ids["dana"], "action": action, "requester": req}
    if field is not None:
        args["field"] = field
    if item is not None:
        args["item"] = item
    args["requester_proof"] = _proof(
        setup.family_bot_key,
        "review_action",
        req,
        {k: v for k, v in args.items() if k not in ("requester", "requester_proof")},
    )
    return args


# --- keep and confirm give the same rows as the buttons ---------------------------------


async def test_keep_sets_reviewed_on_as_the_keep_button(setup, world, base_url):
    args = _jan_args(setup, world, "keep")
    result = await _call(base_url, DEV_KEYS["family-bot"], args)
    assert not result.is_error, result.structured_content
    day = dt.datetime.now(dt.UTC).date().isoformat()
    with psycopg.connect(world.conninfo, row_factory=dict_row, autocommit=True) as conn:
        row = conn.execute(
            "SELECT reviewed_on FROM entities WHERE id = %s", (world.ids["dana"],)
        ).fetchone()
        audit = conn.execute(
            "SELECT tool, old_values, new_values, on_behalf_of, requester_verified"
            " FROM audit_log WHERE tool = 'review_action' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row["reviewed_on"].isoformat() == day
    # The row names the call and the action, and it holds the requester, as the plan
    # says. The value is the same as the Keep button gives, with the action added.
    assert audit["tool"] == "review_action"
    assert audit["new_values"] == {"reviewed_on": day, "action": "keep"}
    assert audit["on_behalf_of"]["person_id"] == world.ids["jan"]
    assert audit["requester_verified"] is True


async def test_confirm_sets_the_source_to_confirmed_as_the_confirm_button(setup, world, base_url):
    # Dana holds a proposed enrichment source from the seed.
    args = _jan_args(setup, world, "confirm", field="enrichment")
    result = await _call(base_url, DEV_KEYS["family-bot"], args)
    assert not result.is_error, result.structured_content
    with psycopg.connect(world.conninfo, row_factory=dict_row, autocommit=True) as conn:
        source = conn.execute(
            "SELECT fs.status, fs.confirmed_by, k.name FROM fact_sources fs"
            " LEFT JOIN keys k ON k.id = fs.confirmed_by"
            " WHERE fs.target_id = %s AND fs.field = 'enrichment'",
            (world.ids["dana"],),
        ).fetchone()
        audit = conn.execute(
            "SELECT old_values, new_values FROM audit_log WHERE tool = 'review_action'"
            " AND target_type = 'entity' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert source["status"] == "confirmed" and source["name"] == "family-bot"
    assert audit["old_values"]["status"] == "proposed"
    assert audit["new_values"]["status"] == "confirmed"
    assert audit["new_values"]["action"] == "confirm"


# --- the rules refuse on their own --------------------------------------------------------


async def test_a_call_without_a_verified_requester_gives_the_text_of_part_4(setup, world, base_url):
    # No requester at all, and a requester without a proof, both give the text.
    result = await _call(
        base_url, DEV_KEYS["family-bot"], {"person_id": world.ids["dana"], "action": "keep"}
    )
    code, message = _error_of(result)
    assert code == "invalid_input" and message == NEEDS_REQUESTER
    req = f"telegram:{TELEGRAM_ID}"
    result = await _call(
        base_url,
        DEV_KEYS["family-bot"],
        {"person_id": world.ids["dana"], "action": "keep", "requester": req},
    )
    code, message = _error_of(result)
    assert code == "invalid_input" and message == NEEDS_REQUESTER


async def test_a_requester_with_no_match_gives_forbidden(setup, world, base_url):
    req = "telegram:999999"
    args = {"person_id": world.ids["dana"], "action": "keep", "requester": req}
    args["requester_proof"] = _proof(
        setup.family_bot_key,
        "review_action",
        req,
        {k: v for k, v in args.items() if k not in ("requester", "requester_proof")},
    )
    code, message = _error_of(await _call(base_url, DEV_KEYS["family-bot"], args))
    assert code == "forbidden" and message == FORBIDDEN
    # The error names no person.
    assert "Dana" not in message and "Haddad" not in message


async def test_a_bot_requester_gives_forbidden(setup, world, base_url):
    # the network bot's key holds jan as its person, and jan holds the admin key: without the
    # telegram rule, the review would count as the review of jan.
    req = "bot:network-bot"
    args = {"person_id": world.ids["dana"], "action": "keep", "requester": req}
    args["requester_proof"] = _proof(
        setup.family_bot_key,
        "review_action",
        req,
        {k: v for k, v in args.items() if k not in ("requester", "requester_proof")},
    )
    code, message = _error_of(await _call(base_url, DEV_KEYS["family-bot"], args))
    assert code == "forbidden" and message == FORBIDDEN


async def test_a_schedule_requester_gives_forbidden(setup, world, base_url):
    # A schedule matches no person, and the telegram rule refuses it too, also on a
    # bot key that holds the admin as its person.
    req = "schedule:job-123"
    args = {"person_id": world.ids["dana"], "action": "keep", "requester": req}
    args["requester_proof"] = _proof(
        setup.family_bot_key,
        "review_action",
        req,
        {k: v for k, v in args.items() if k not in ("requester", "requester_proof")},
    )
    code, message = _error_of(await _call(base_url, DEV_KEYS["family-bot"], args))
    assert code == "forbidden" and message == FORBIDDEN


@pytest.mark.parametrize(
    ("requester", "target"),
    [
        # Maria holds no admin key, for the rule 4 case.
        ("telegram:555555", "maria"),
        # Otto's admin key holds the label work only. The target dana holds the
        # label daycare, and the key does not see it. The bot key family_bot sees dana.
        ("telegram:777777", "dana"),
    ],
    ids=["person without an admin key", "person key that does not see the target"],
)
async def test_a_person_key_that_fails_rule_four_gives_forbidden(
    setup, world, base_url, requester, target
):
    # Rule 4 of the review: the requester matches a person, and that person holds
    # an admin key of the kind person that sees the target. The cases fail the
    # rule, and the error names no person and no key.
    args = {"person_id": world.ids[target], "action": "keep", "requester": requester}
    args["requester_proof"] = _proof(
        setup.family_bot_key,
        "review_action",
        requester,
        {k: v for k, v in args.items() if k not in ("requester", "requester_proof")},
    )
    code, message = _error_of(await _call(base_url, DEV_KEYS["family-bot"], args))
    assert code == "forbidden" and message == FORBIDDEN


async def test_the_review_check_ignores_the_key_of_an_inactive_user(setup, world, base_url):
    # Step 1, C (the multi-user plan): the review check joins the users. The key of
    # an inactive user does not count, also when the user holds the role admin. The
    # admin key of vera belongs to the user `boss`; the disable makes it vanish.
    from kenweave import users

    with psycopg.connect(world.conninfo, row_factory=dict_row, autocommit=True) as conn:
        boss = users.add_user(conn, "boss", role="admin")
        vera = conn.execute(
            "INSERT INTO entities (type, display_name) VALUES ('person', 'Vera Test') RETURNING id"
        ).fetchone()["id"]
        # The key of `boss` must see dana (rule 5 of the review check), and the guard
        # on key_labels (0032) lets a key hold a label only when its user can use it.
        # The test gives `boss` its own private label and puts it on vera and dana, so
        # the key holds a label its user owns and sees dana, without a change of the
        # seed labels of the install.
        boss_label = conn.execute(
            "INSERT INTO entities (type, display_name) VALUES ('label', 'boss-review') RETURNING id"
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO label_access (label_id, kind, owner_id) VALUES (%s, 'private', %s)",
            (boss_label, boss),
        )
        for entity_id in (vera, world.ids["dana"]):
            conn.execute(
                "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
                (entity_id, boss_label),
            )
        conn.execute(
            "INSERT INTO channels (entity_id, kind, value) VALUES (%s, 'telegram', '888888')",
            (vera,),
        )
        # The admin key of vera, of the kind person, for the user `boss`. The key
        # holds the label of `boss`, so it sees dana, as the bot family-bot does.
        make_key(
            conn,
            "vera-admin",
            boss,
            kind="person",
            person_id=vera,
            labels=[boss_label],
        )
        # boss is not the last active admin: the disable goes.
        users.disable_user(conn, "boss")

    def args_of():
        req = "telegram:888888"
        args = {"person_id": world.ids["dana"], "action": "keep", "requester": req}
        args["requester_proof"] = _proof(
            setup.family_bot_key,
            "review_action",
            req,
            {k: v for k, v in args.items() if k not in ("requester", "requester_proof")},
        )
        return args

    code, message = _error_of(await _call(base_url, DEV_KEYS["family-bot"], args_of()))
    assert code == "forbidden" and message == FORBIDDEN
    # The user goes active: the key counts again, and the review goes through.
    with psycopg.connect(world.conninfo, row_factory=dict_row, autocommit=True) as conn:
        users.enable_user(conn, "boss")
    result = await _call(base_url, DEV_KEYS["family-bot"], args_of())
    assert not result.is_error, result.structured_content
    # Restore the world: the review set the date on dana, and vera stays without a
    # use in the other tests of the module.
    with psycopg.connect(world.conninfo, row_factory=dict_row, autocommit=True) as conn:
        conn.execute("UPDATE entities SET reviewed_on = NULL WHERE id = %s", (world.ids["dana"],))


async def test_a_bot_key_that_does_not_see_the_target_gives_forbidden(setup, world, base_url):
    # the network bot holds the label work only, and does not see dana. The admin key of jan
    # (ui) sees dana, so only the bot key fails the rule.
    req = f"telegram:{TELEGRAM_ID}"
    args = {"person_id": world.ids["dana"], "action": "keep", "requester": req}
    args["requester_proof"] = _proof(
        setup.family_bot_key,
        "review_action",
        req,
        {k: v for k, v in args.items() if k not in ("requester", "requester_proof")},
    )
    code, message = _error_of(await _call(base_url, DEV_KEYS["network-bot"], args))
    assert code == "forbidden" and message == FORBIDDEN


async def test_an_open_erasure_request_refuses_the_call(setup, world, base_url):
    with psycopg.connect(world.conninfo, row_factory=dict_row, autocommit=True) as conn:
        family_bot_id = conn.execute("SELECT id FROM keys WHERE name = 'family-bot'").fetchone()[
            "id"
        ]
        rid = conn.execute(
            "INSERT INTO proposals (kind, suggestion_type, text, label_id, created_by, status)"
            " VALUES ('suggestion', 'erasure_request', 'erase', %s, %s, 'open') RETURNING id",
            (world.ids["label:daycare"], family_bot_id),
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO proposal_links (proposal_id, entity_id) VALUES (%s, %s)",
            (rid, world.ids["dana"]),
        )
    args = _jan_args(setup, world, "keep")
    code, message = _error_of(await _call(base_url, DEV_KEYS["family-bot"], args))
    assert code == "forbidden"
    assert "open erasure request" in message
    # The request goes closed, so the later tests of the module work as they stand.
    with psycopg.connect(world.conninfo, row_factory=dict_row, autocommit=True) as conn:
        conn.execute("UPDATE proposals SET status = 'closed' WHERE id = %s", (rid,))


# --- the rules 1: the kind and the access of the key --------------------------------------


async def test_a_key_of_the_kind_person_cannot_call_it(setup, world, base_url):
    req = f"telegram:{TELEGRAM_ID}"
    args = {"person_id": world.ids["dana"], "action": "keep", "requester": req}
    args["requester_proof"] = _proof(
        setup.family_bot_key,
        "review_action",
        req,
        {k: v for k, v in args.items() if k not in ("requester", "requester_proof")},
    )
    code, message = _error_of(await _call(base_url, DEV_KEYS["ui"], args))
    assert code == "invalid_input"
    assert "kind person" in message


async def test_a_key_with_read_access_cannot_call_it(setup, world, base_url):
    req = f"telegram:{TELEGRAM_ID}"
    args = {"person_id": world.ids["dana"], "action": "keep", "requester": req}
    args["requester_proof"] = _proof(
        setup.family_bot_key,
        "review_action",
        req,
        {k: v for k, v in args.items() if k not in ("requester", "requester_proof")},
    )
    code, message = _error_of(await _call(base_url, DEV_KEYS["cos-bot"], args))
    assert code == "read_only"
    assert message == "This key has read access only."


# --- the confirm without the value gives its own error ------------------------------------


async def test_a_confirm_without_a_field_gives_invalid_input(setup, world, base_url):
    args = _jan_args(setup, world, "confirm")
    code, message = _error_of(await _call(base_url, DEV_KEYS["family-bot"], args))
    assert code == "invalid_input"
    assert "field" in message


# --- a second bot can review the same person (decision 2 of the plan) ---------------------


async def test_the_other_bot_can_review_the_same_person(setup, world, base_url):
    # Jan holds the labels family and work: family_bot and network_bot both see jan, and either
    # bot may review for jan. the network bot is the bot here, with its public key in the store
    # from the setup.
    req = f"telegram:{TELEGRAM_ID}"
    args = {"person_id": world.ids["jan"], "action": "keep", "requester": req}
    args["requester_proof"] = _proof(
        setup.family_bot_key,
        "review_action",
        req,
        {k: v for k, v in args.items() if k not in ("requester", "requester_proof")},
    )
    result = await _call(base_url, DEV_KEYS["network-bot"], args)
    assert not result.is_error, result.structured_content
    with psycopg.connect(world.conninfo, row_factory=dict_row, autocommit=True) as conn:
        row = conn.execute(
            "SELECT reviewed_on FROM entities WHERE id = %s", (world.ids["jan"],)
        ).fetchone()
    assert row["reviewed_on"] is not None
