"""SQL safety: the rules for query parameters in AGENTS.md, checked in CI.

1. Each `# noqa: S608` names its reason, so a review can check that only constants and
   names from a fixed list go into the SQL text.
2. Hostile text from a caller changes nothing: the store keeps it as text and never runs it.
"""

import re
from pathlib import Path

import psycopg
import pytest

from kenweave import events, service, vocabulary
from kenweave.errors import StoreError

SRC = Path(__file__).resolve().parents[1] / "src" / "kenweave"

# A reason in parentheses after the code, or a comment line `# SQL: ...` right above.
INLINE_REASON = re.compile(r"noqa: S608 \(\S.*\)")


def test_each_noqa_s608_names_its_reason():
    missing = []
    for path in sorted(SRC.rglob("*.py")):
        lines = path.read_text(encoding="utf-8").splitlines()
        for i, line in enumerate(lines):
            if "noqa: S608" not in line or INLINE_REASON.search(line):
                continue
            above = lines[i - 1].strip() if i > 0 else ""
            if not above.startswith("# SQL:"):
                missing.append(f"{path.relative_to(SRC.parent)}:{i + 1}")
    assert not missing, (
        "These lines silence S608 without a reason. Add '# SQL: <the constant or the "
        "fixed list>' on the line above: " + ", ".join(missing)
    )


# Text that would change a query if the store put it into the SQL text.
HOSTILE = [
    "x' OR '1'='1",
    "'; DROP TABLE entities; --",
    "Robert'); DELETE FROM relations; --",
    "%(labels)s",
    "%s",
    '" OR 1=1 --',
    "\\'; SELECT pg_sleep(5); --",
]

TABLES = ["entities", "relations", "names", "notes", "note_links", "entity_labels"]


def _counts(conn: psycopg.Connection) -> dict[str, int]:
    counts = {}
    for t in TABLES:
        # SQL: the table names come from the fixed list TABLES.
        counts[t] = conn.execute(f"SELECT count(*) AS n FROM {t}").fetchone()["n"]  # noqa: S608
    return counts


def _call(fn, *args, **kwargs):
    """Run a call. A store error is a fine answer, a database error is not."""
    try:
        return fn(*args, **kwargs)
    except StoreError:
        return None


@pytest.mark.parametrize("text", HOSTILE)
def test_hostile_text_in_a_search_finds_nothing_and_changes_nothing(conn, scope_of, text):
    family_bot = scope_of("family-bot")
    before = _counts(conn)
    _call(service.find_person, conn, family_bot, query=text)
    _call(service.search_notes, conn, family_bot, query=text)
    _call(service.find_place, conn, family_bot, query=text)
    _call(events.find_event, conn, family_bot, query=text)
    _call(service.find_place, conn, family_bot, category=text)
    _call(vocabulary.resolve, conn, "role", text)
    _call(vocabulary.get_scheme, conn, family_bot, text)
    assert _counts(conn) == before


@pytest.mark.parametrize("text", HOSTILE)
def test_hostile_text_is_stored_as_text(conn, scope_of, text):
    family_bot = scope_of("family-bot")
    before = _counts(conn)
    person = service.set_person(
        conn, family_bot, name=text, description=text, force_new=True,
        add_names=[{"name": text, "kind": "alias"}],
    )["person"]  # fmt: skip
    assert person["name"] == text
    assert person["description"] == text
    assert [a["name"] for a in person["aliases"]] == [text]
    note = service.add_note(conn, family_bot, text, linked_ids=[person["id"]])["note"]
    assert note["text"] == text
    # A bad language, category or role is refused or kept as text, never run.
    _call(service.set_person, conn, family_bot, person_id=person["id"],
          add_names=[{"name": "x", "language": text}])  # fmt: skip
    _call(service.set_place, conn, family_bot, name="Hostile place", category=text)
    after = _counts(conn)
    # Only the new person, its alias, its labels and the note came in.
    assert after["relations"] == before["relations"]
    assert after["entities"] - before["entities"] == 2
    assert after["names"] - before["names"] == 1
