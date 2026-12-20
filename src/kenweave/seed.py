"""Invented seed data for local runs and tests. It holds no real people.

Run `python -m kenweave.seed` to load it into an empty database.
"""

import datetime as dt
import sys

import psycopg
import psycopg.rows
from psycopg.types.json import Jsonb

from . import login, service, users
from .db import database_conninfo
from .scope import FIELD_GROUPS, hash_key
from .settings import setting

# Fixed development keys. Use them for a local run only.
DEV_KEYS = {
    "family-bot": "dev-key-family-bot",
    "cos-bot": "dev-key-cos-bot",
    "reader": "dev-key-reader",
    "leak": "dev-key-leak",
    "network-bot": "dev-key-network-bot",
    # The web app of the local run. It sees everything except the test label of the tests.
    "ui": "dev-key-ui",
}

# The dev password of the seed user (step 2): the tests and the local run log in
# with it, through the real login route. The seed is for development only.
DEV_PASSWORD = "dev-seed-password"

D = dt.date

# short id: (name, gender, birthday, description)
PEOPLE = {
    "hendrik": ("Hendrik Vos", "male", D(1952, 3, 9), None),
    "maria": ("Maria Vos", "female", D(1954, 7, 21), None),
    "jan": ("Jan Vos", "male", D(1980, 5, 14), None),
    "els": ("Els Vos", "female", D(1983, 11, 2), None),
    "sanne": ("Sanne Mulder", "female", D(1982, 1, 30), None),
    "cor": ("Cor Mulder", "male", D(1950, 9, 5), None),
    "ria": ("Ria Mulder", "female", D(1956, 4, 17), None),
    "noa": ("Noa Vos", "female", D(2014, 6, 8), None),
    "daan": ("Daan Vos", "male", D(2017, 2, 19), None),
    "finn": ("Finn Peters", "male", D(2008, 8, 12), None),
    "karin": ("Karin Peters", "other", D(1981, 12, 24), None),
    "tim": ("Tim Bakker", "male", D(1981, 10, 3), None),
    "gerrit": ("Gerrit Bakker", "male", D(1951, 5, 28), None),
    "mila": ("Mila Bakker", "female", D(2015, 9, 15), None),
    "anna": ("Anna de Wit", "female", D(1984, 3, 3), None),
    "lars": ("Lars de Wit", "other", D(2013, 7, 7), None),
    "dana": ("Dana Haddad", "female", D(1985, 4, 9), None),
    "yara": ("Yara Haddad", None, D(2018, 10, 1), None),
    "dov": ("Dov Haddad", "male", D(1955, 1, 15), None),
    "sophie": ("Sophie Peters", "female", D(1975, 4, 17), None),
    "victor": ("Victor Mulder", "male", D(1988, 2, 11), None),
    "unnamed": (None, None, None, "the father from the daycare"),
}

FAMILY = [p for p in PEOPLE if p not in ("dana", "yara", "dov", "unnamed", "sophie", "victor")]
DAYCARE = ["dana", "yara", "dov", "unnamed", "sophie", "victor"]


def _entity(conn, type_, name=None, gender=None, birthday=None, props=None) -> str:
    row = conn.execute(
        "INSERT INTO entities (type, display_name, gender, birthday, properties)"
        " VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (type_, name, gender, birthday, Jsonb(props or {})),
    ).fetchone()
    return str(row["id"])


def _label_term(conn, code: str) -> None:
    """Add the label term that names the label of the same name (the plan, section 10).

    The term links to the label by ID (vocabulary_label_terms, migration 0032): the
    visibility of a label term follows the link, not the name (the review of PR 169,
    bug 1). The lookup takes the exact name: no label, or more than one label with
    the name, is an error, and the link never goes to the first match. The link goes
    in with ON CONFLICT DO NOTHING, so a second seed load does not fail.
    """
    labels = conn.execute(
        "SELECT id FROM entities WHERE type = 'label' AND display_name = %s", (code,)
    ).fetchall()
    if len(labels) != 1:
        raise RuntimeError(
            f"The seed needs one label '{code}' for its label term; it found {len(labels)}."
        )
    sid = conn.execute("SELECT id FROM vocabulary_schemes WHERE code = 'label'").fetchone()["id"]
    row = conn.execute(
        "INSERT INTO vocabulary_terms (scheme_id, code, definition) VALUES (%s, %s, %s)"
        " RETURNING id",
        (sid, code, f"The label '{code}' of the dev install."),
    ).fetchone()
    conn.execute(
        "INSERT INTO vocabulary_label_terms (term_id, label_id) VALUES (%s, %s)"
        " ON CONFLICT DO NOTHING",
        (row["id"], str(labels[0]["id"])),
    )
    conn.execute(
        "INSERT INTO vocabulary_term_labels (term_id, language, label, kind)"
        " VALUES (%s, 'en', %s, 'preferred')",
        (row["id"], code),
    )


def load(conn: psycopg.Connection) -> dict[str, str]:
    """Load the seed data. Return the IDs by short name. The caller owns the transaction."""
    ids: dict[str, str] = {}
    for label in ("family", "daycare", "leak-test", "work"):
        ids[f"label:{label}"] = _entity(conn, "label", label)
    # The user of the install (migration 0030): every key belongs to it, and every
    # label is a private label of it. The login is a role, not a name of the live
    # install. A fresh database runs the migrations before the seed, so the backfill
    # of 0030 saw no keys and made no user; the seed makes the user and the label
    # rows itself.
    row = conn.execute(
        "INSERT INTO users (login_name, full_name, role)"
        " VALUES ('owner', 'Owner', 'admin') RETURNING id"
    ).fetchone()
    ids["user:owner"] = str(row["id"])
    conn.execute(
        "INSERT INTO label_access (label_id, kind, owner_id)"
        " SELECT id, 'private', %s FROM entities WHERE type = 'label'",
        (ids["user:owner"],),
    )
    # The label terms of the dev labels (the plan, section 10). A real install adds
    # them on the Vocabulary page, one per label.
    for code in ("family", "daycare", "work"):
        _label_term(conn, code)
    for short, (name, gender, birthday, desc) in PEOPLE.items():
        ids[short] = _entity(
            conn, "person", name, gender, birthday, {"description": desc} if desc else {}
        )
    # One person has a middle name, as the example of the name parts (the plan, part B).
    # The name stays "Daan Vos"; the middle name is an extra of the name.
    conn.execute("UPDATE entities SET middle_name = %s WHERE id = %s", ("Fokke", ids["daan"]))
    ids["daycare"] = _entity(conn, "place", "Zonnebloem Daycare", props={"category": "daycare"})
    ids["kindergarten"] = _entity(conn, "place", "De Regenboog", props={"category": "kindergarten"})
    ids["gym"] = _entity(conn, "place", "Fit Gym", props={"category": "gym"})
    ids["party"] = _entity(conn, "event", "Daycare summer party 2026", props={"date": "2026-06-20"})
    # The project of the network plan (docs/plans/network-plan.md): the description holds
    # the goal, the status is active, and the links use the rules of the profile links.
    ids["project_harbor"] = _entity(
        conn,
        "project",
        "Harbor Bridge",
        props={
            "description": "A planning tool for the harbor club",
            "status": "active",
            "links": [{"site": "website", "url": "https://harbor-bridge.example.org"}],
        },
    )

    def home(name, street, city):
        return _entity(
            conn,
            "place",
            name,
            props={"category": "household", "address": {"street": street, "city": city}},
        )

    ids["h_linden"] = home("Linden Street 4", "Linden Street 4", "Utrecht")
    ids["h_park"] = home("Park Road 9", "Park Road 9", "Utrecht")
    ids["h_bakker"] = home("Canal Lane 12", "Canal Lane 12", "Amersfoort")
    ids["h_vos"] = home("Mill Road 1", "Mill Road 1", "Zeist")

    def label(entity, name):
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
            (ids[entity], ids[f"label:{name}"]),
        )

    for e in FAMILY + ["h_linden", "h_park", "h_bakker", "h_vos"]:
        label(e, "family")
    for e in DAYCARE + ["daycare", "kindergarten", "gym", "party"]:
        label(e, "daycare")
    for e in ("noa", "daan", "hendrik", "maria"):
        label(e, "leak-test")
    # The network plan: the project has the label work, and jan is in both labels. The
    # network bot sees jan through work, and sees no family fact of jan.
    for e in ("project_harbor", "jan"):
        label(e, "work")

    def rel(a, pred, b, qualifier=None, start=None, end=None, role=None):
        s, o = ids[a], ids[b]
        if pred in ("spouse", "sibling", "friend", "knows") and s > o:
            s, o = o, s
        conn.execute(
            "INSERT INTO relations (subject_id, predicate, object_id, qualifier, start_date,"
            " end_date, role) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (s, pred, o, qualifier, start, end, role),
        )

    bio = "biological"
    for parent, child in [
        ("hendrik", "jan"), ("maria", "jan"), ("hendrik", "els"), ("maria", "els"),
        ("jan", "noa"), ("sanne", "noa"), ("jan", "finn"), ("karin", "finn"),
        ("els", "mila"), ("tim", "mila"), ("anna", "lars"), ("dana", "yara"),
        ("unnamed", "yara"), ("dov", "dana"), ("cor", "sanne"), ("gerrit", "tim"),
    ]:  # fmt: skip
        rel(parent, "parent", child, bio)
    rel("jan", "parent", "daan", "adoptive")
    rel("sanne", "parent", "daan", "adoptive")
    rel("ria", "parent", "sanne", "step")
    rel("hendrik", "spouse", "maria", start=D(1976, 6, 1))
    rel("cor", "spouse", "ria", start=D(1990, 5, 5))
    rel("jan", "spouse", "sanne", start=D(2012, 8, 18))
    rel("els", "spouse", "tim", start=D(2010, 4, 24), end=D(2023, 6, 30))
    rel("tim", "spouse", "anna", start=D(2024, 5, 11))
    for person, home_ in [
        ("hendrik", "h_vos"), ("maria", "h_vos"), ("jan", "h_linden"), ("sanne", "h_linden"),
        ("noa", "h_linden"), ("daan", "h_linden"), ("els", "h_park"), ("tim", "h_bakker"),
        ("anna", "h_bakker"), ("lars", "h_bakker"),
    ]:  # fmt: skip
        rel(person, "lives_at", home_)
    # A child of divorced parents lives at two households. Each link has dates.
    rel("mila", "lives_at", "h_park", start=D(2023, 7, 1))
    rel("mila", "lives_at", "h_bakker", start=D(2024, 1, 1))
    rel("yara", "member_of", "daycare", role="pupil")
    rel("daan", "member_of", "daycare", role="pupil")
    # The kindergarten (docs/plans/done/answers-over-time-plan.md): the teachers change in 2022,
    # and the stays of the pupils overlap the stays of exactly one teacher each.
    rel(
        "sophie",
        "member_of",
        "kindergarten",
        role="teacher",
        start=D(2019, 8, 1),
        end=D(2022, 6, 30),
    )
    rel("victor", "member_of", "kindergarten", role="teacher", start=D(2022, 8, 1))
    rel("noa", "member_of", "kindergarten", role="pupil", start=D(2020, 8, 1), end=D(2022, 6, 30))
    rel("lars", "member_of", "kindergarten", role="pupil", start=D(2022, 8, 1), end=D(2024, 6, 30))
    rel("dana", "member_of", "gym", role="trainer")
    rel("dana", "met_at", "party")
    # The members of the project (docs/plans/network-plan.md, the seed).
    rel("jan", "member_of", "project_harbor", role="founder")
    rel("dana", "member_of", "project_harbor", role="developer")
    rel("sophie", "member_of", "project_harbor", role="advisor")

    # The enrichment of the lookup filter (docs/plans/network-plan.md, the seed). The
    # dates are relative, so the six-month rule of the test stays true. Jan has a recent
    # search, Dana a search older than six months, Sophie none.
    today = dt.date.today()
    for short, days in (("jan", 1), ("dana", 210)):
        conn.execute(
            "UPDATE entities SET properties = properties || %s WHERE id = %s",
            (
                Jsonb(
                    {
                        "enrichment": {
                            "status": "found",
                            "checked_at": (today - dt.timedelta(days=days)).isoformat(),
                            "sources": ["https://harbor-bridge.example.org"],
                        }
                    }
                ),
                ids[short],
            ),
        )

    # The web lookups of the seed get a source, as the backfill of the migration 0023
    # gives the old data (the GDPR plan, decision 5): the kind web, proposed. In a fresh
    # database the seed runs after the migration, so the backfill sees no data, and the
    # seed adds the rows. The created_by is empty, as in the backfill: no key makes the
    # seed.
    for short, days in (("jan", 1), ("dana", 210)):
        conn.execute(
            "INSERT INTO fact_sources (target_type, target_id, field, kind, url,"
            " obtained_on, status, created_by)"
            " VALUES ('entity', %s, 'enrichment', 'web', %s, %s, 'proposed', NULL)",
            (
                ids[short],
                "https://harbor-bridge.example.org",
                (today - dt.timedelta(days=days)).isoformat(),
            ),
        )

    # Aliases, nicknames and channels.
    def name(entity, text, kind, language, used_by=()):
        row = conn.execute(
            "INSERT INTO names (entity_id, name, language, kind) VALUES (%s, %s, %s, %s)"
            " RETURNING id",
            (ids[entity], text, language, kind),
        ).fetchone()
        for user in used_by:
            conn.execute(
                "INSERT INTO name_users (name_id, entity_id) VALUES (%s, %s)",
                (row["id"], ids[user]),
            )

    name("dov", "Saba Dov", "alias", "he", ["yara"])
    name("hendrik", "Opa Hendrik", "alias", "nl", ["noa", "daan"])
    name("jan", "Janneman", "nickname", "nl")
    name("dana", "Danah", "alias", "en")

    def channel(entity, kind, value, preferred=False):
        # The normal form, as the store makes it on each write.
        if kind in ("phone", "whatsapp"):
            value = service.normalize_phone(conn, ids[entity], value)
        conn.execute(
            "INSERT INTO channels (entity_id, kind, value, preferred) VALUES (%s, %s, %s, %s)",
            (ids[entity], kind, value, preferred),
        )

    channel("jan", "phone", "+31 6 0000 0001", True)
    channel("jan", "mail", "jan@example.invalid")
    channel("dana", "whatsapp", "+31 6 0000 0002", True)

    # Notes. Each note gets the label of the key that wrote it. Option 2b of the
    # migration (docs/plans/done/note-audiences-plan.md) adds a label of a key to a note only
    # when the key reads the note today, holds none of the note labels, and the key has
    # the notes field group. For the seed keys no such key exists, so the writer label
    # stands. The second note links a person of each label, so only a wide scope sees it.
    def note(key, text, date, linked, label_name="family"):
        nid = _entity(conn, "note")
        conn.execute(
            "INSERT INTO notes (entity_id, date, text) VALUES (%s, %s, %s)", (nid, date, text)
        )
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)",
            (nid, ids[f"label:{label_name}"]),
        )
        for e in linked:
            conn.execute(
                "INSERT INTO note_links (note_id, entity_id) VALUES (%s, %s)", (nid, ids[e])
            )
        ids[key] = nid

    note("note_gym", "Dana is the new trainer at Fit Gym.", D(2026, 9, 1), ["dana", "gym"])
    note("note_both", "Jan met Dana at the summer party.", D(2026, 6, 20), ["jan", "dana", "party"])
    note("note_jan", "Jan prefers a call after 18:00.", D(2026, 10, 2), ["jan"])
    # The real case (docs/plans/done/note-audiences-plan.md): a note on the kindergarten holds
    # the entry code. Its label is family only, so a key that sees the kindergarten but
    # not the family reads no code.
    note("note_code", "The entry code for De Regenboog is 4417.", D(2026, 10, 15), ["kindergarten"])

    # Keys. The web key of the install is the key of a person: the user of the
    # install holds the role admin, and a key of the kind agent never opens an admin
    # page (the key-kind plan, part 1; migration 0030). Every key belongs to the
    # user of the install. The column keys.role takes its default `member`, as the
    # backfill of migration 0030 gives it (step 1, D): the code does not read it.
    def key(name, access, labels, fields, default=None, kind="agent"):
        row = conn.execute(
            "INSERT INTO keys (name, key_hash, access, kind, default_label_id, fields,"
            " user_id) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (
                name,
                hash_key(DEV_KEYS[name]),
                access,
                kind,
                ids.get(f"label:{default}"),
                sorted(fields),
                ids["user:owner"],
            ),
        ).fetchone()
        ids[f"key:{name}"] = str(row["id"])
        for lab in labels:
            conn.execute(
                "INSERT INTO key_labels (key_id, label_id) VALUES (%s, %s)",
                (row["id"], ids[f"label:{lab}"]),
            )

    key("family-bot", "write", ["family", "daycare"], FIELD_GROUPS, "family")
    key("cos-bot", "read", ["family"], {"relations", "notes"})
    key("reader", "read", ["daycare"], set())
    key("ui", "write", ["family", "daycare"], FIELD_GROUPS, "family", kind="person")
    key("leak", "write", ["leak-test"], {"relations", "gender"}, "leak-test")
    key("network-bot", "write", ["work"], FIELD_GROUPS, "work")
    # The web key of the user (step 2): a session acts through it. It copies from
    # the oldest person key (`ui`), so the web app sees what it sees today.
    users.make_web_key(conn, ids["user:owner"])
    # The dev password of the user, for the tests and the local run (step 2).
    conn.execute(
        "UPDATE users SET password_hash = %s WHERE id = %s",
        (login.hash_password(DEV_PASSWORD), ids["user:owner"]),
    )
    return ids


def main() -> None:
    if setting("KENWEAVE_SEED", "PEOPLE_SEED") != "1":
        print("Set KENWEAVE_SEED=1 to load the seed data.", file=sys.stderr)
        return
    with psycopg.connect(database_conninfo(), row_factory=psycopg.rows.dict_row) as conn:
        if conn.execute("SELECT 1 FROM entities LIMIT 1").fetchone():
            print("The database has data. The seed data is not loaded.", file=sys.stderr)
            return
        load(conn)
    print("Seed data loaded.", file=sys.stderr)


if __name__ == "__main__":
    main()
