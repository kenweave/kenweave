"""The commands `keys ...`, `labels ...`, `mcp ...`, `policy ...`, `misses ...`,
`countries ...` and `channels ...` of `kenweave`.

`channels fix --apply` writes an audit row for each person. The operator has no key, so the
key_id of the row is NULL (migration 0017). The other commands write no audit rows.
"""

import argparse
import json
import sys

import psycopg
from psycopg.rows import dict_row

from . import ee_hook, ee_loader, init_cmd, keys, mcp_check, search, service
from .db import database_conninfo
from .errors import StoreError
from .migrate import migrate

# __main__ sends a command that starts with one of these words to run(). Keep the list
# equal to the groups of build_parser(). A test checks it. The groups of the paid
# features (ee/) register themselves through the hook, and `is_admin_command` reads
# their words from the hook.
ADMIN_COMMANDS = (
    "keys",
    "labels",
    "mcp",
    "policy",
    "misses",
    "countries",
    "channels",
    "people",
    "init",
)


def is_admin_command(word: str) -> bool:
    """True if `word` starts an admin command of this process."""
    if word in ADMIN_COMMANDS:
        return True
    return word in ee_hook.registered_groups()


def _csv(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def build_parser() -> argparse.ArgumentParser:
    # The paid features register their command groups through the hook. The gate reads
    # the license of the moment, so the build resets the hook and registers again.
    ee_hook.reset()
    ee_loader.register()
    parser = argparse.ArgumentParser(prog="kenweave")
    top = parser.add_subparsers(dest="group", required=True)

    # The first install of a store (the open-source release plan, part 2). Phase 1
    # runs before Postgres starts and phase 2 after the database answers.
    ini = top.add_parser("init", help="the first install: the settings and the first keys")
    ini.add_argument(
        "--phase",
        choices=["1", "2"],
        required=True,
        help="1: the settings and the password, before Postgres starts; "
        "2: the migrations and the first keys, after the database answers",
    )
    ini.add_argument(
        "--dir",
        default=None,
        help="the install folder for .env and keys.txt (default: the current folder)",
    )
    ini.add_argument(
        "--owner-name", default=None, help="the name of the key for the web app (default: owner)"
    )
    ini.add_argument(
        "--bots",
        default=None,
        help="the bots of the install: a comma list of family and network, or both "
        "(default: both). Each bot gets a key with the label of the bot (family, work).",
    )
    ini.add_argument(
        "--no-db",
        action="store_true",
        help="phase 1: the Postgres of this machine, not a container of the install. "
        "No db container is made, and no password is made. Finish with the "
        "install script, as --finish.",
    )
    ini.add_argument("--yes", action="store_true", help="take the defaults and ask nothing")
    ini.add_argument(
        "--force",
        action="store_true",
        help="run on a store with data: make new keys, never delete or change data",
    )

    mcp = top.add_parser(
        "mcp", help="the check of the install over the MCP endpoint"
    ).add_subparsers(dest="command", required=True)
    mc = mcp.add_parser("check", help="the store answers a tool call with each key of keys.txt")
    mc.add_argument(
        "--dir",
        default=None,
        help="the install folder with keys.txt (default: the current folder)",
    )
    mc.add_argument(
        "--url",
        default=None,
        help="the MCP endpoint (default: the store of the install)",
    )

    k = top.add_parser("keys", help="make, list and change keys").add_subparsers(
        dest="command", required=True
    )
    add = k.add_parser("add", help="make a key and print it one time")
    add.add_argument("--name", required=True)
    add.add_argument("--access", choices=["read", "write"], required=True)
    add.add_argument("--labels", type=_csv, required=True, help="comma list, or 'all'")
    add.add_argument("--fields", type=_csv, default=[], help="comma list, or 'all'")
    add.add_argument("--default-label")
    add.add_argument("--role", choices=["member", "admin"], default="member")
    add.add_argument("--kind", choices=["person", "agent"], default="agent")
    k.add_parser("list", help="list the keys")
    disable = k.add_parser("disable", help="stop a key")
    disable.add_argument("--name", required=True)
    grant = k.add_parser("grant", help="add labels to a key")
    grant.add_argument("--name", required=True)
    grant.add_argument("--labels", type=_csv, required=True)
    enable = k.add_parser("enable", help="make a disabled key active")
    enable.add_argument("--name", required=True)
    revoke = k.add_parser("revoke", help="remove labels from a key")
    revoke.add_argument("--name", required=True)
    revoke.add_argument("--labels", type=_csv, required=True)
    kdef = k.add_parser("default", help="change or clear the default label of a key")
    kdef.add_argument("--name", required=True)
    kdef.add_argument("--label", help="the new default label (the key must hold the label)")
    kdef.add_argument(
        "--clear",
        action="store_true",
        help="clear the default label (only a key that reads may hold no default label)",
    )
    role = k.add_parser("role", help="change the role of a key")
    role.add_argument("--name", required=True)
    role.add_argument("--role", choices=["member", "admin"], required=True)
    kind = k.add_parser("kind", help="change the kind of a key")
    kind.add_argument("--name", required=True)
    kind.add_argument("--kind", choices=["person", "agent"], required=True)
    person = k.add_parser("person", help="set or clear the person of a key")
    person.add_argument("key", help="the name of the key")
    person.add_argument("person_id", nargs="?", help="the ID of the person")
    person.add_argument("--clear", action="store_true", help="clear the person of the key")

    rkey = k.add_parser("requester-key", help="set or clear the public key of a key")
    rkey.add_argument("key", help="the name of the key")
    rkey.add_argument(
        "public_key",
        nargs="?",
        help="the public key, the base64 of the raw key; without a value the key is cleared",
    )

    lab = top.add_parser("labels", help="make, list and rename labels").add_subparsers(
        dest="command", required=True
    )
    lab.add_parser("add", help="make a label").add_argument("name")
    lab.add_parser("list", help="list the labels")
    ren = lab.add_parser("rename", help="give a label a new name, and keep its people and keys")
    # `from` is a Python keyword, so the values go to old and new.
    ren.add_argument("--from", dest="old", required=True)
    ren.add_argument("--to", dest="new", required=True)
    ent = lab.add_parser("entities", help="list the entities of a label")
    ent.add_argument("--name", required=True)
    setp = lab.add_parser("set", help="replace the labels of one entity")
    setp.add_argument("--entity", required=True, help="the entity ID of `labels entities`")
    setp.add_argument("--labels", type=_csv, required=True)

    # The policy of a label (the GDPR plan, part 2): set, show and clear.
    pol_help = "the policy of a label (the GDPR plan, part 2)"
    pol = top.add_parser("policy", help=pol_help).add_subparsers(dest="command", required=True)
    pset = pol.add_parser(
        "set",
        help="set the policy of a label (replaces the full row: a value not given is cleared)",
    )
    pset.add_argument("--label", required=True, help="the name of the label")
    pset.add_argument(
        "--review-no-contact-days", type=int, help="review after this many days without contact"
    )
    pset.add_argument(
        "--review-web-days", type=int, help="review a web source after this many days"
    )
    pset.add_argument("--notice-days", type=int, help="the notice goes out within this many days")
    pset.add_argument(
        "--lookup-needs-purpose",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="a web source needs a purpose (default: false)",
    )
    pset.add_argument("--policy-url", help="the URL of the policy the notice names")
    pshow = pol.add_parser("show", help="the policy of one label or of all the labels")
    pshow.add_argument("--label", help="the name of the label")
    pcl = pol.add_parser("clear", help="clear the policy of a label")
    pcl.add_argument("--label", required=True, help="the name of the label")

    mis = top.add_parser("misses", help="read the log of empty searches").add_subparsers(
        dest="command", required=True
    )
    ml = mis.add_parser("list", help="group the misses by search text")
    ml.add_argument("--days", type=int, help="only the last N days")
    ml.add_argument("--limit", type=int, default=50)
    mis.add_parser("prune", help="delete old misses").add_argument(
        "--days", type=int, required=True
    )
    cty = top.add_parser("countries", help="check the countries of the addresses").add_subparsers(
        dest="command", required=True
    )
    cty.add_parser("check", help="list the addresses with a country that is not a known code")
    ch = top.add_parser("channels", help="check the phone numbers of the people").add_subparsers(
        dest="command", required=True
    )
    ch.add_parser("check", help="list the numbers that are not in the normal form")
    fix = ch.add_parser("fix", help="change the numbers to the normal form")
    fix.add_argument(
        "--apply", action="store_true", help="change the numbers. Without it, list only."
    )
    people_parser = top.add_parser("people", help="the rights of a person: delete, forget, export")
    ppl = people_parser.add_subparsers(dest="command", required=True)
    pd = ppl.add_parser("delete", help="delete a person and the rows of the person")
    pd.add_argument("--id", required=True, help="the ID of the person")
    pd.add_argument(
        "--yes", action="store_true",
        help="do it. Without it, the command only says what it would do.",
    )  # fmt: skip
    pf = ppl.add_parser("forget", help="forget a person under a placeholder name")
    pf.add_argument("--id", required=True, help="the ID of the person")
    pf.add_argument("--name", required=True, help="the placeholder name the keys see")
    pf.add_argument(
        "--yes", action="store_true",
        help="do it. Without it, the command only says what it would do.",
    )  # fmt: skip
    pe = ppl.add_parser("export", help="the file of an access request, as JSON")
    pe.add_argument("--id", required=True, help="the ID of the person")
    # The groups of the paid features (ee/) register themselves through the hook.
    # Without the feature the hook holds no builders, and the groups do not exist.
    for builder in ee_hook.cli_builders():
        builder(top)
    return parser


def unknown_countries(conn: psycopg.Connection) -> list[dict]:
    """Places whose address has a country that is not a code of the country list."""
    return conn.execute(
        "SELECT e.id, e.display_name AS name, e.properties #>> '{address,country}' AS country"
        " FROM entities e WHERE e.properties #>> '{address,country}' IS NOT NULL"
        " AND NOT EXISTS (SELECT 1 FROM countries c"
        "                 WHERE c.iso2 = e.properties #>> '{address,country}')"
        " ORDER BY lower(e.display_name), e.id"
    ).fetchall()


def non_normal_channels(conn: psycopg.Connection) -> list[dict]:
    """The phone numbers that are not in the normal form: a `+`, then digits only."""
    return conn.execute(
        "SELECT c.entity_id, e.display_name AS name, c.kind, c.value"
        " FROM channels c JOIN entities e ON e.id = c.entity_id"
        " WHERE c.kind IN ('phone', 'whatsapp')"
        "   AND NOT c.value ~ '^[+][0-9]+$'"
        " ORDER BY lower(e.display_name) NULLS LAST, e.id, c.kind, c.value"
    ).fetchall()


def run(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    # `init` runs before the database answers (phase 1) or against the .env it wrote
    # (phase 2), so it does not use the connection of this process. `mcp check` talks
    # to the running store over the endpoint, so it opens no connection of its own.
    if args.group == "init":
        return init_cmd.execute(args)
    if args.group == "mcp":
        return mcp_check.execute(args)
    try:
        with psycopg.connect(database_conninfo()) as conn:
            migrate(conn)
        # The key code reads rows as dicts.
        with psycopg.connect(database_conninfo(), row_factory=dict_row) as conn:
            code = _dispatch(conn, args)
    except StoreError as exc:
        print(f"Error: {exc.message}", file=sys.stderr)
        return 1
    return code


def _people_command(conn: psycopg.Connection, args: argparse.Namespace) -> int:
    """The group `people`: the rights of a person (the GDPR plan, part 7).

    The operator has no key, so the audit rows of the actions have no key_id (migration
    0017), as `channels fix --apply` does. Delete and forget are destructive and run only
    with `--yes`.
    """
    if args.command == "delete":
        if not args.yes:
            print(
                "This deletes the person, its relations and its notes, and blanks the audit "
                "rows of the person in the same transaction. The store cannot undo it, and a "
                "database dump keeps the person until the dump goes.\n"
                "Run again with --yes to be sure.",
                file=sys.stderr,
            )
            return 2
        with conn.transaction():
            service.delete_person(conn, None, args.id)
        print(f"Person {args.id} deleted.")
        return 0
    if args.command == "forget":
        if not args.yes:
            print(
                f"This forgets person {args.id} under the name '{args.name}'. The names, the "
                "aliases, the channels, the properties and the notes of the person go, the "
                "relations stay without their dates, and no key can write to the person. The "
                "store cannot undo it, and a database dump keeps the person until the dump "
                "goes.\nRun again with --yes to be sure.",
                file=sys.stderr,
            )
            return 2
        with conn.transaction():
            service.forget_person(conn, None, args.id, args.name)
        print(f"Person {args.id} forgotten as '{args.name}'.")
        return 0
    data = service.export_person(conn, None, args.id)
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
    return 0


def _policy_command(conn: psycopg.Connection, args: argparse.Namespace) -> int:
    """The group `policy`: the policy of a label (the GDPR plan, part 2).

    The operator has no key, so the audit rows of the set and the clear have no key_id
    (migration 0017), as `channels fix --apply` does.
    """
    label_id = None
    if args.label is not None:
        label_id = keys._label_id(conn, args.label)
        if label_id is None:
            msg = f"Error: the label '{args.label}' does not exist. See `labels list`."
            print(msg, file=sys.stderr)
            return 2
    if args.command == "set":
        with conn.transaction():
            service.set_label_policy(
                conn,
                None,
                label_id,
                review_no_contact_days=args.review_no_contact_days,
                review_web_days=args.review_web_days,
                notice_days=args.notice_days,
                lookup_needs_purpose=args.lookup_needs_purpose,
                policy_url=args.policy_url,
            )
        print(f"Policy of label '{args.label}' set.")
        return 0
    if args.command == "clear":
        with conn.transaction():
            service.clear_label_policy(conn, None, label_id)
        print(f"Policy of label '{args.label}' cleared.")
        return 0
    if args.label is None:
        rows = service.label_policies(conn)
        if not rows:
            print("No policy of a label.", file=sys.stderr)
            return 0
    else:
        row = service.get_label_policy(conn, None, label_id)
        if row is None:
            print(f"Label '{args.label}' has no policy.", file=sys.stderr)
            return 0
        rows = [row]
    for row in rows:
        print(
            f"{row['label']}\t"
            f"no_contact={row['review_no_contact_days'] or '-'}\t"
            f"web={row['review_web_days'] or '-'}\t"
            f"notice={row['notice_days'] or '-'}\t"
            f"purpose={'yes' if row['lookup_needs_purpose'] else 'no'}\t"
            f"url={row['policy_url'] or '-'}"
        )
    print(f"{len(rows)} policies.", file=sys.stderr)
    return 0


def _dispatch(conn: psycopg.Connection, args: argparse.Namespace) -> int:
    # The groups of the paid features (ee/) dispatch through the hook, by group word.
    handler = ee_hook.cli_handler(args.group)
    if handler is not None:
        return handler(conn, args)
    if args.group == "people":
        return _people_command(conn, args)
    if args.group == "countries":
        rows = unknown_countries(conn)
        for row in rows:
            print(f"{row['id']}\t{row['name']}\t{row['country']}")
        print(f"{len(rows)} addresses with an unknown country.", file=sys.stderr)
        return 0
    if args.group == "channels":
        rows = non_normal_channels(conn)
        # The operator has no key. The audit row of a fix has no key_id (migration 0017).
        by_person: dict[str, dict] = {}
        can_change = 0
        for row in rows:
            person_id = str(row["entity_id"])
            try:
                fixed = service.normalize_phone(conn, person_id, row["value"])
            except StoreError:
                # The number has no '+' and the person has no household with a country.
                print(f"{person_id}\t{row['name']}\t{row['kind']}\t{row['value']}\tcannot change")
                continue
            if fixed != row["value"]:
                can_change += 1
            if args.command == "check":
                print(f"{person_id}\t{row['name']}\t{row['kind']}\t{row['value']}")
            else:
                if args.apply:
                    conn.execute(
                        "UPDATE channels SET value = %s WHERE entity_id = %s AND kind = %s"
                        " AND value = %s",
                        (fixed, row["entity_id"], row["kind"], row["value"]),
                    )
                    entry = by_person.setdefault(
                        person_id, {"name": row["name"], "old": [], "new": []}
                    )
                    entry["old"].append({"kind": row["kind"], "value": row["value"]})
                    entry["new"].append({"kind": row["kind"], "value": fixed})
                print(f"{person_id}\t{row['name']}\t{row['kind']}\t{row['value']}\t->\t{fixed}")
        if args.command == "check":
            print(f"{len(rows)} phone numbers that are not in the normal form.", file=sys.stderr)
        else:
            if args.apply:
                for person_id, entry in by_person.items():
                    keys.audit_write(
                        conn, None, "channels_fix", "update", "entity", person_id,
                        old={"channels": entry["old"], "name": entry["name"]},
                        new={"channels": entry["new"]},
                    )  # fmt: skip
                changed = sum(len(e["old"]) for e in by_person.values())
                print(
                    f"{changed} phone numbers changed, "
                    f"{len(rows) - changed} that the store cannot change.",
                    file=sys.stderr,
                )
            else:
                print(
                    f"{can_change} phone numbers that the store can change, "
                    f"{len(rows) - can_change} that the store cannot change.",
                    file=sys.stderr,
                )
        return 0
    if args.group == "misses":
        if args.command == "list":
            for row in search.list_misses(conn, args.days, args.limit):
                print(
                    f"{row['misses']}\t{row['tool']}\t{row['query']}"
                    f"\twith_filters={row['with_filters']}\tlast={row['last_at']:%Y-%m-%d}"
                )
        else:
            print(f"{search.prune_misses(conn, args.days)} misses deleted.")
        return 0
    if args.group == "policy":
        return _policy_command(conn, args)
    if args.group == "labels":
        if args.command == "add":
            keys.add_label(conn, args.name)
            print(f"Label '{args.name}' made.")
        elif args.command == "rename":
            keys.rename_label(conn, args.old, args.new)
            print(f"Label '{args.old}' is now '{args.new}'.")
        elif args.command == "entities":
            for row in keys.label_entities(conn, args.name):
                print(
                    f"{row['type']}\t{row['id']}\t{row['name']}\tlabels={','.join(row['labels'])}"
                )
        elif args.command == "set":
            keys.set_entity_labels(conn, args.entity, args.labels)
            print(f"Labels set for entity {args.entity}.")
        else:
            for name in keys.list_labels(conn):
                print(name)
        return 0
    if args.command == "add":
        key = keys.add_key(
            conn, args.name, args.access, args.labels, args.fields, args.default_label,
            args.role, args.kind,
        )  # fmt: skip
        print(
            f"Key '{args.name}' made. Copy it now. The store cannot show it again.", file=sys.stderr
        )
        print(key)
    elif args.command == "list":
        for row in keys.list_keys(conn):
            state = "active" if row["active"] else "disabled"
            print(
                f"{row['name']}\t{row['access']}\t{row['role']}\t{row['kind']}\t{state}"
                f"\tlabels={','.join(row['labels'])}\tdefault={row['default_label'] or '-'}"
                f"\tperson={row['person'] or '-'}\tfields={','.join(row['fields'])}"
            )
    elif args.command == "disable":
        keys.disable_key(conn, args.name)
        print(f"Key '{args.name}' disabled.")
    elif args.command == "enable":
        keys.enable_key(conn, args.name)
        print(f"Key '{args.name}' active.")
    elif args.command == "role":
        keys.set_key_role(conn, args.name, args.role)
        print(f"Key '{args.name}' has the role {args.role}.")
    elif args.command == "kind":
        keys.set_key_kind(conn, args.name, args.kind)
        print(f"Key '{args.name}' has the kind {args.kind}.")
    elif args.command == "person":
        if (args.person_id is not None) == args.clear:
            print(
                "Error: give the ID of a person, or use --clear to clear the person.",
                file=sys.stderr,
            )
            return 2
        key_id, old, new = keys.set_key_person(conn, args.key, args.person_id)
        # The change writes an audit row with a NULL key, as `channels fix --apply` does.
        keys.audit_write(
            conn, None, "set_key_person", "update", "key", key_id,
            old={"name": args.key, "person": old}, new={"person": new},
        )  # fmt: skip
        if new is None:
            print(f"The person of key '{args.key}' is cleared.")
        else:
            print(f"Key '{args.key}' holds the person '{new}'.")
    elif args.command == "requester-key":
        key_id, old, new = keys.set_key_requester_key(conn, args.key, args.public_key)
        # The change writes an audit row with a NULL key, as `channels fix --apply` does.
        keys.audit_write(
            conn, None, "set_key_requester_key", "update", "key", key_id,
            old={"name": args.key, "public_key": old}, new={"public_key": new},
        )  # fmt: skip
        if new is None:
            print(f"The public key of key '{args.key}' is cleared.")
        else:
            print(f"Key '{args.key}' holds the public key with the fingerprint {new}.")
    elif args.command == "revoke":
        keys.revoke_labels(conn, args.name, args.labels)
        print(f"Labels removed from key '{args.name}'.")
    elif args.command == "default":
        if args.clear == (args.label is not None):
            print(
                "Error: give the new default label with --label, or use --clear to clear it.",
                file=sys.stderr,
            )
            return 2
        if args.clear:
            keys.clear_default_label(conn, args.name)
            print(f"The key '{args.name}' has no default label.")
        else:
            keys.set_default_label(conn, args.name, args.label)
            print(f"The default label of the key '{args.name}' is now '{args.label}'.")
    else:
        keys.grant_labels(conn, args.name, args.labels)
        print(f"Labels added to key '{args.name}'.")
    return 0
