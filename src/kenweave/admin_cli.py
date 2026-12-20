"""The commands `keys ...`, `labels ...`, `users ...`, `mcp ...`, `policy ...`,
`misses ...`, `countries ...` and `channels ...` of `kenweave`.

`channels fix --apply` writes an audit row for each person. The operator has no key, so the
key_id of the row is NULL (migration 0017). The other commands write no audit rows.
"""

import argparse
import json
import sys

import psycopg
from psycopg.rows import dict_row

from . import (
    ee_hook,
    ee_loader,
    init_cmd,
    install_settings,
    keys,
    login,
    mcp_check,
    members,
    search,
    service,
    users,
)
from .db import database_conninfo
from .errors import StoreError, invalid
from .migrate import migrate
from .settings import setting

# __main__ sends a command that starts with one of these words to run(). Keep the list
# equal to the groups of build_parser(). A test checks it. The groups of the paid
# features (ee/) register themselves through the hook, and `is_admin_command` reads
# their words from the hook.
ADMIN_COMMANDS = (
    "keys",
    "labels",
    "users",
    "mcp",
    "policy",
    "misses",
    "countries",
    "channels",
    "people",
    "settings",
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
        "--owner-name", default=None, help="the login name of the first user (default: owner)"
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
    mc.add_argument(
        "--bearer",
        action="store_true",
        help="send the key as Authorization: Bearer (the setting KENWEAVE_MCP_BEARER on)",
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
    add.add_argument("--kind", choices=["person", "agent"], default="agent")
    add.add_argument(
        "--user",
        help="the login of the user of the key; optional when the install has exactly one user",
    )
    k.add_parser("list", help="list the keys")
    disable = k.add_parser("disable", help="stop a key")
    disable.add_argument("--name", required=True)
    disable.add_argument("--user", help="the login of the user of the key")
    grant = k.add_parser("grant", help="add labels to a key")
    grant.add_argument("--name", required=True)
    grant.add_argument("--labels", type=_csv, required=True)
    grant.add_argument("--user", help="the login of the user of the key")
    enable = k.add_parser("enable", help="make a disabled key active")
    enable.add_argument("--name", required=True)
    enable.add_argument("--user", help="the login of the user of the key")
    revoke = k.add_parser("revoke", help="remove labels from a key")
    revoke.add_argument("--name", required=True)
    revoke.add_argument("--labels", type=_csv, required=True)
    revoke.add_argument("--user", help="the login of the user of the key")
    kdef = k.add_parser("default", help="change or clear the default label of a key")
    kdef.add_argument("--name", required=True)
    kdef.add_argument("--user", help="the login of the user of the key")
    kdef.add_argument("--label", help="the new default label (the key must hold the label)")
    kdef.add_argument(
        "--clear",
        action="store_true",
        help="clear the default label (only a key that reads may hold no default label)",
    )
    kind = k.add_parser("kind", help="change the kind of a key")
    kind.add_argument("--name", required=True)
    kind.add_argument("--kind", choices=["person", "agent"], required=True)
    kind.add_argument("--user", help="the login of the user of the key")
    person = k.add_parser("person", help="set or clear the person of a key")
    person.add_argument("key", help="the name of the key")
    person.add_argument("person_id", nargs="?", help="the ID of the person")
    person.add_argument("--clear", action="store_true", help="clear the person of the key")
    person.add_argument("--user", help="the login of the user of the key")

    rkey = k.add_parser("requester-key", help="set or clear the public key of a key")
    rkey.add_argument("key", help="the name of the key")
    rkey.add_argument(
        "public_key",
        nargs="?",
        help="the public key, the base64 of the raw key; without a value the key is cleared",
    )
    rkey.add_argument("--user", help="the login of the user of the key")

    opts = k.add_parser("options", help="change the access or the field groups of a key")
    opts.add_argument("--name", required=True)
    opts.add_argument("--access", choices=["read", "write"], help="the new access of the key")
    opts.add_argument(
        "--fields",
        type=_csv,
        help="comma list, or 'all'; an empty list holds no group; absent keeps the groups",
    )
    opts.add_argument("--user", help="the login of the user of the key")

    rotate = k.add_parser("rotate", help="give a key a new value and print it one time")
    rotate.add_argument("--name", required=True)
    rotate.add_argument("--user", help="the login of the user of the key")

    lab = top.add_parser("labels", help="make, list and rename labels").add_subparsers(
        dest="command", required=True
    )
    ladd = lab.add_parser("add", help="make a label")
    ladd.add_argument("name")
    ladd.add_argument(
        "--user", help="the login of the owner; optional when the install has exactly one user"
    )
    ladd.add_argument(
        "--shared",
        action="store_true",
        help="make a shared label; its owner becomes the first admin member",
    )
    lab.add_parser("list", help="list the labels")
    ren = lab.add_parser("rename", help="give a label a new name, and keep its people and keys")
    # `from` is a Python keyword, so the values go to old and new.
    ren.add_argument("--from", dest="old", required=True)
    ren.add_argument("--to", dest="new", required=True)
    ren.add_argument("--user", help="the login of the owner of the label")
    ent = lab.add_parser("entities", help="list the entities of a label")
    ent.add_argument("--name", required=True)
    ent.add_argument("--user", help="the login of the owner of the label")
    setp = lab.add_parser("set", help="replace the labels of one entity")
    setp.add_argument("--entity", required=True, help="the entity ID of `labels entities`")
    setp.add_argument("--labels", type=_csv, required=True)
    setp.add_argument("--user", help="the login of the owner of the labels")
    # The shared labels of step 3 of the multi-user plan. The CLI runs as the
    # operator, which acts for the owner and for the admin of the install.
    shr = lab.add_parser("share", help="make the private label of a user a shared label")
    shr.add_argument("label", help="the name of the private label")
    shr.add_argument("--user", required=True, help="the login of the owner of the label")
    inv = lab.add_parser("invite", help="invite a user to a shared label")
    inv.add_argument("label", help="the name of the shared label")
    inv.add_argument("--user", required=True, help="the login of the invited user")
    inv.add_argument(
        "--role", choices=["admin", "member"], default="member", help="the role of the invite"
    )
    endm = lab.add_parser("end", help="end the membership of a user in a shared label")
    endm.add_argument("label", help="the name of the shared label")
    endm.add_argument("--user", required=True, help="the login of the member")
    mem = lab.add_parser("members", help="list the members and the open invites of a shared label")
    mem.add_argument("label", help="the name of the shared label")
    # The label admin actions of step 5. The CLI runs as the operator, which acts
    # for the admin of the install; the last-admin guard lives in members.py.
    rol = lab.add_parser("role", help="change the role of a member in a shared label")
    rol.add_argument("label", help="the name of the shared label")
    rol.add_argument("--user", required=True, help="the login of the member")
    rol.add_argument("--role", choices=["admin", "member"], required=True, help="the new role")
    own = lab.add_parser("owner", help="give the owner role to another admin of a shared label")
    own.add_argument("label", help="the name of the shared label")
    own.add_argument("--user", required=True, help="the login of the new owner")
    pri = lab.add_parser(
        "private", help="change a shared label back to private (it has one member)"
    )
    pri.add_argument("label", help="the name of the shared label")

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
    pset.add_argument("--user", help="the login of the owner of the label")
    pshow = pol.add_parser("show", help="the policy of one label or of all the labels")
    pshow.add_argument("--label", help="the name of the label")
    pshow.add_argument("--user", help="the login of the owner of the label")
    pcl = pol.add_parser("clear", help="clear the policy of a label")
    pcl.add_argument("--label", required=True, help="the name of the label")
    pcl.add_argument("--user", help="the login of the owner of the label")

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
    # The users of the install (the multi-user plan, part 1). The role lives on the
    # user; `users role` takes the place of `keys role` of the key-kind plan.
    usr = top.add_parser("users", help="make, list and change the users").add_subparsers(
        dest="command", required=True
    )
    uadd = usr.add_parser("add", help="make a user")
    uadd.add_argument("login", help="the login name, in lower case")
    uadd.add_argument("--name", dest="full_name", help="the full name of the user")
    uadd.add_argument("--role", choices=["member", "admin"], default="member")
    uadd.add_argument("--person", help="the ID of the person record of the user")
    usr.add_parser("list", help="list the users")
    urole = usr.add_parser("role", help="change the role of a user")
    urole.add_argument("login")
    urole.add_argument("role", choices=["member", "admin"])
    uperson = usr.add_parser("person", help="set or clear the person of a user")
    uperson.add_argument("login")
    uperson.add_argument("person_id", nargs="?", help="the ID of the person")
    uperson.add_argument("--clear", action="store_true", help="clear the person of the user")
    udis = usr.add_parser("disable", help="stop a user: the keys of the user fail to authenticate")
    udis.add_argument("login")
    uen = usr.add_parser("enable", help="make a disabled user active")
    uen.add_argument("login")
    ulink = usr.add_parser(
        "link", help="make a one-time link for a user: a new password or a lost password"
    )
    ulink.add_argument("login", help="the login name of the user")
    # The install settings of the page "General" (step 1 of the help plan).
    s = top.add_parser("settings", help="the install settings of the page General").add_subparsers(
        dest="command", required=True
    )
    s.add_parser("list", help="list the settings with the value and the source")
    sset = s.add_parser("set", help="change one setting")
    sset.add_argument("name", help="the setting: page_card or paid_features")
    sset.add_argument("value", choices=["on", "off"], help="the new value")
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


def _users_command(conn: psycopg.Connection, args: argparse.Namespace) -> int:
    """The group `users`: the users of the install (the multi-user plan, part 1).

    The operator has no key, so these commands write no audit rows, as the key and
    label commands do. The store keeps one active admin: it refuses a disable or a
    demotion that would leave no active admin, and the error names the fix.
    """
    if args.command == "add":
        users.add_user(conn, args.login, args.full_name, args.role, args.person)
        print(f"User '{args.login.strip().lower()}' made.")
        return 0
    if args.command == "list":
        rows = users.list_users(conn)
        for row in rows:
            state = "active" if row["active"] else "disabled"
            print(
                f"{row['login_name']}\t{row['role']}\t{state}\tkeys={row['keys']}"
                f"\tperson={row['person'] or '-'}\tname={row['full_name'] or '-'}"
            )
        print(f"{len(rows)} users.", file=sys.stderr)
        return 0
    if args.command == "role":
        users.set_user_role(conn, args.login, args.role)
        print(f"User '{args.login.strip().lower()}' has the role {args.role}.")
        return 0
    if args.command == "person":
        if (args.person_id is not None) == args.clear:
            print(
                "Error: give the ID of a person, or use --clear to clear the person.",
                file=sys.stderr,
            )
            return 2
        _id, _old, new = users.set_user_person(conn, args.login, args.person_id)
        if new is None:
            print(f"The person of user '{args.login.strip().lower()}' is cleared.")
        else:
            print(f"User '{args.login.strip().lower()}' holds the person '{new}'.")
        return 0
    if args.command == "disable":
        users.disable_user(conn, args.login)
        print(
            f"User '{args.login.strip().lower()}' disabled. "
            "The keys of the user fail to authenticate."
        )
        return 0
    if args.command == "link":
        # The one-time link of step 2 (part 3): a new user or a lost password.
        # The store sends no mail: the admin gives the link to the user.
        user_id = users.resolve_user(conn, args.login)
        token = login.make_link(conn, user_id, login.utc_now())
        base = setting("KENWEAVE_WEB_URL")
        if base:
            print(f"{base.rstrip('/')}/link/{token}")
        else:
            print(f"/link/{token}")
            print(
                "Set KENWEAVE_WEB_URL to the public address of the web app to print the full link.",
                file=sys.stderr,
            )
        print(
            "The link works one time and ends after 24 hours."
            " A new link ends the older open links.",
            file=sys.stderr,
        )
        return 0
    users.enable_user(conn, args.login)
    print(f"User '{args.login.strip().lower()}' active.")
    return 0


def _policy_command(conn: psycopg.Connection, args: argparse.Namespace) -> int:
    """The group `policy`: the policy of a label (the GDPR plan, part 2).

    The operator has no key, so the audit rows of the set and the clear have no key_id
    (migration 0017), as `channels fix --apply` does. The label name resolves like
    `--user`: the labels of the user given, else the name must be unique in the install
    (migration 0030).
    """
    user_id = users.resolve_user(conn, args.user) if args.user else None
    label_id = None
    if args.label is not None:
        label_id = keys._find_label(conn, args.label, user_id)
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


def _shared_label_id(conn: psycopg.Connection, name: str) -> str:
    """The ID of a shared label by its name. The name of a shared label is unique in
    the install, so at most one row matches (the multi-user plan, part 2)."""
    row = conn.execute(
        "SELECT la.label_id FROM label_access la JOIN entities e ON e.id = la.label_id"
        " WHERE la.kind = 'shared' AND e.display_name = %s",
        (name,),
    ).fetchone()
    if row is None:
        raise invalid(f"The shared label '{name}' does not exist. See `labels list`.")
    return str(row["label_id"])


def _settings_command(conn: psycopg.Connection, args: argparse.Namespace) -> int:
    """The group `settings`: the install settings of the page "General" (step 1 of
    the help plan).

    The operator has no key, so the command writes no audit rows, like the other
    operator commands (keys, labels, users). Only the page "General" writes the
    audit row (the answer 2 of the build prompt). The value and the source of a
    setting come from install_settings.state, as on the page (the answer 4). A
    set writes the row only when the value changes: without a change the
    environment setting stays in charge.
    """
    if args.command == "list":
        for name in install_settings.SETTINGS:
            value, source = install_settings.state(conn, name)
            print(f"{name}\t{value}\t{source}")
        print(f"{len(install_settings.SETTINGS)} settings.", file=sys.stderr)
        return 0
    _row_id, old, new, changed, _source = install_settings.set_value(conn, args.name, args.value)
    if changed:
        print(f"The setting '{args.name}' is {new}.")
    else:
        print(f"The setting '{args.name}' keeps the value {old}.")
    return 0


def _dispatch(conn: psycopg.Connection, args: argparse.Namespace) -> int:
    # The groups of the paid features (ee/) dispatch through the hook, by group word.
    handler = ee_hook.cli_handler(args.group)
    if handler is not None:
        return handler(conn, args)
    if args.group == "people":
        return _people_command(conn, args)
    if args.group == "users":
        return _users_command(conn, args)
    if args.group == "settings":
        return _settings_command(conn, args)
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
            if getattr(args, "shared", False):
                owner_id = users.resolve_user(conn, args.user)
                members.add_shared_label(conn, args.name, owner_id)
                print(f"Shared label '{args.name}' made. Its owner is its first admin member.")
            else:
                keys.add_label(conn, args.name, users.resolve_user(conn, args.user))
                print(f"Label '{args.name}' made.")
        elif args.command == "share":
            owner_id = users.resolve_user(conn, args.user)
            members.share_label(conn, args.label, owner_id)
            print(
                f"The label '{args.label}' of '{args.user}' is a shared label now. "
                "The owner is its first admin member."
            )
        elif args.command == "invite":
            label_id = _shared_label_id(conn, args.label)
            invited_id = users.resolve_user(conn, args.user)
            members.invite(conn, label_id, invited_id, invited_by=None, role=args.role)
            # Change 5 of step 3: the answer is "invited" as every invite is. A name
            # clash of the invited user shows to the invited user only, at the accept.
            print(f"User '{args.user}' is invited to '{args.label}'.")
        elif args.command == "end":
            label_id = _shared_label_id(conn, args.label)
            target_id = users.resolve_user(conn, args.user)
            members.end_membership(conn, label_id, target_id)
            print(
                f"The membership of '{args.user}' in '{args.label}' ended. "
                "The keys of the user lost the label in the same transaction."
            )
        elif args.command == "members":
            label_id = _shared_label_id(conn, args.label)
            for row in members.list_members(conn, label_id):
                state = "active" if row["ended_at"] is None else f"ended {row['ended_at']:%Y-%m-%d}"
                print(
                    f"{row['login_name']}\t{row['full_name'] or '-'}\t{row['role']}\t{state}"
                    f"\tjoined={row['joined_at']:%Y-%m-%d}"
                )
            for row in members.list_invites(conn, label_id):
                if row["state"] == "invited":
                    print(
                        f"{row['login_name']}\t-\t{row['role']}\tinvited"
                        f"\tinvited_at={row['invited_at']:%Y-%m-%d}"
                    )
        elif args.command == "role":
            label_id = _shared_label_id(conn, args.label)
            target_id = users.resolve_user(conn, args.user)
            # The last-admin guard and the owner rule live in members.py, so
            # the web pages and the CLI use the same check (step 5).
            members.set_member_role(conn, label_id, target_id, args.role)
            print(f"The role of '{args.user}' in '{args.label}' is {args.role} now.")
        elif args.command == "owner":
            label_id = _shared_label_id(conn, args.label)
            target_id = users.resolve_user(conn, args.user)
            members.transfer_owner(conn, label_id, target_id)
            print(
                f"'{args.user}' is the owner of '{args.label}' now. "
                "The old owner keeps the membership."
            )
        elif args.command == "private":
            label_id = _shared_label_id(conn, args.label)
            members.make_private(conn, label_id)
            print(f"The label '{args.label}' is a private label now. Its owner keeps it.")
        elif args.command == "rename":
            user_id = users.resolve_user(conn, args.user) if args.user else None
            keys.rename_label(conn, args.old, args.new, user_id)
            print(f"Label '{args.old}' is now '{args.new}'.")
        elif args.command == "entities":
            user_id = users.resolve_user(conn, args.user) if args.user else None
            for row in keys.label_entities(conn, args.name, user_id):
                print(
                    f"{row['type']}\t{row['id']}\t{row['name']}\tlabels={','.join(row['labels'])}"
                )
        elif args.command == "set":
            user_id = users.resolve_user(conn, args.user) if args.user else None
            keys.set_entity_labels(conn, args.entity, args.labels, user_id)
            print(f"Labels set for entity {args.entity}.")
        else:
            for name in keys.list_labels(conn):
                print(name)
        return 0
    # The option --user names the user of the key. Without it the key name must be
    # unique in the install (migration 0030). `keys add` resolves the user on its own.
    # `keys list` has no --user: it lists every key with the user of each key.
    user_id = users.resolve_user(conn, args.user) if getattr(args, "user", None) else None
    if args.command == "add":
        key = keys.add_key(
            conn, args.name, args.access, args.labels, args.fields, args.default_label,
            args.kind, users.resolve_user(conn, args.user),
        )  # fmt: skip
        print(
            f"Key '{args.name}' made. Copy it now. The store cannot show it again.", file=sys.stderr
        )
        print(key)
    elif args.command == "list":
        for row in keys.list_keys(conn):
            state = "active" if row["active"] else "disabled"
            print(
                f"{row['name']}\t{row['access']}\t{row['user']}\t{row['kind']}\t{state}"
                f"\tlabels={','.join(row['labels'])}\tdefault={row['default_label'] or '-'}"
                f"\tperson={row['person'] or '-'}\tfields={','.join(row['fields'])}"
            )
    elif args.command == "disable":
        # The CLI runs as the operator, the admin of the install: the disable
        # marks the key (the review of PR 173).
        keys.disable_key(conn, args.name, user_id, by_admin=True)
        print(f"Key '{args.name}' disabled.")
    elif args.command == "enable":
        keys.enable_key(conn, args.name, user_id, by_admin=True)
        print(f"Key '{args.name}' active.")
    elif args.command == "kind":
        keys.set_key_kind(conn, args.name, args.kind, user_id)
        print(f"Key '{args.name}' has the kind {args.kind}.")
    elif args.command == "person":
        if (args.person_id is not None) == args.clear:
            print(
                "Error: give the ID of a person, or use --clear to clear the person.",
                file=sys.stderr,
            )
            return 2
        key_id, old, new = keys.set_key_person(conn, args.key, args.person_id, user_id)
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
        key_id, old, new = keys.set_key_requester_key(conn, args.key, args.public_key, user_id)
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
        keys.revoke_labels(conn, args.name, args.labels, user_id)
        print(f"Labels removed from key '{args.name}'.")
    elif args.command == "default":
        if args.clear == (args.label is not None):
            print(
                "Error: give the new default label with --label, or use --clear to clear it.",
                file=sys.stderr,
            )
            return 2
        if args.clear:
            keys.clear_default_label(conn, args.name, user_id)
            print(f"The key '{args.name}' has no default label.")
        else:
            keys.set_default_label(conn, args.name, args.label, user_id)
            print(f"The default label of the key '{args.name}' is now '{args.label}'.")
    elif args.command == "options":
        if args.access is None and args.fields is None:
            print("Error: give --access, --fields, or both.", file=sys.stderr)
            return 2
        keys.set_key_options(conn, args.name, args.access, args.fields, user_id)
        changes = []
        if args.access is not None:
            changes.append(f"the access {args.access}")
        if args.fields is not None:
            changes.append(f"the field groups {','.join(args.fields) or 'none'}")
        print(f"Key '{args.name}' has {' and '.join(changes)}.")
    elif args.command == "rotate":
        value = keys.rotate_key(conn, args.name, user_id)
        print(
            f"Key '{args.name}' has a new value. Copy it now. The store cannot show it again.",
            file=sys.stderr,
        )
        print(value)
    else:
        keys.grant_labels(conn, args.name, args.labels, user_id)
        print(f"Labels added to key '{args.name}'.")
    return 0
