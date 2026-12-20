"""The task guides of the help pages (step 1 of the help plan).

The guides are Markdown files in docs/guides/. The web app shows them on
/help, and the wheel ships them as kenweave/guides, as it ships the
migrations (the force-include in pyproject.toml). guides_dir() reads the
folder of the checkout first, then the folder of the package, as
migrations_dir() in migrate.py does for the migrations.

The registry GUIDES holds each guide: its name in the address /help/<name>,
its title, one short text for the list on /help, its file and the condition
of the paid features. A free install shows only the guides of the features
that it has (the decision 3 of 2026-12-17). The three guides of step 1 hold
no condition. Step 3 adds the two paid guides "Shared labels" and "The audit
log" with the conditions of the menus (the answer 4 of 2026-12-17); the seven
free guides of step 3 hold no condition.

The renderer is markdown-it-py with raw HTML off (the decision 1 of
2026-12-17): HTML in a guide shows as text, and the CSP stays clean. Each
h2 heading gets an id, and the cards link to the id of a heading (part 3 of
the plan).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from markdown_it import MarkdownIt

# The renderer: commonmark, and raw HTML off (the decision 1 of 2026-12-17):
# the commonmark preset holds raw HTML on, so the option turns it off.
_md = MarkdownIt("commonmark", {"html": False})


@dataclass(frozen=True)
class Guide:
    """One task guide: the registry row of a Markdown file."""

    name: str  # the word of the address /help/<name>
    title: str  # the heading of the page and of the list
    blurb: str  # one short text in the list on /help
    file: str  # the Markdown file in docs/guides/
    condition: str | None  # the flag of the paid features, or None


GUIDES: tuple[Guide, ...] = (
    Guide(
        "get-started",
        "Get started",
        "Log in, learn the menus, add the first person and search.",
        "get-started.md",
        None,
    ),
    Guide(
        "connect-a-bot",
        "Connect a bot",
        "Make a key for a bot and put it in the config of the bot.",
        "connect-a-bot.md",
        None,
    ),
    Guide(
        "labels-who-sees-what",
        "Labels: who sees what",
        "A label is a group of people. A key sees the people of its labels.",
        "labels-who-sees-what.md",
        None,
    ),
    # The seven free guides of step 3 (the plan, part 3): they hold no
    # condition, and a free install shows them.
    Guide(
        "people",
        "People",
        "Add a person, change a person, the name parts and the labels of a person.",
        "people.md",
        None,
    ),
    Guide(
        "a-family",
        "A family",
        "Add a household, add relations and see the relation between two people.",
        "a-family.md",
        None,
    ),
    Guide(
        "places-and-projects",
        "Places and projects",
        "Add a place or a project and link people to it.",
        "places-and-projects.md",
        None,
    ),
    Guide(
        "notes-and-follow-ups",
        "Notes and follow-ups",
        "Add a note, its audience and a follow-up with a due date.",
        "notes-and-follow-ups.md",
        None,
    ),
    Guide(
        "import-and-export",
        "Import and export",
        "Import a vCard file, check the preview and export one person or more.",
        "import-and-export.md",
        None,
    ),
    Guide(
        "duplicates",
        "Duplicates",
        "Find two records of one person and merge them.",
        "duplicates.md",
        None,
    ),
    Guide(
        "the-review-page",
        "The review page",
        "Confirm a value, record a notice, keep a person and carry out an erasure request.",
        "the-review-page.md",
        None,
    ),
    # The two paid guides of step 3 (the plan, part 3): a free install does
    # not show them. The conditions are the flags that the menus use, as
    # _guide_flags of web/app.py gives them.
    Guide(
        "shared-labels",
        "Shared labels",
        "Share a label, invite a user, accept an invite and end a membership.",
        "shared-labels.md",
        "shared_labels",
    ),
    Guide(
        "the-audit-log",
        "The audit log",
        "Read the summary of the writes and open the rows of one day.",
        "the-audit-log.md",
        "show_audit",
    ),
)


def guides_dir() -> Path:
    """The folder of the guides: the checkout first, then the wheel.

    The same order as migrations_dir() in migrate.py (step 1 of the help
    plan): a checkout reads docs/guides/ of the repo, and a wheel install
    reads kenweave/guides of the package.
    """
    # The checkout: the repo root holds docs/guides/.
    repo = Path(__file__).resolve().parents[2] / "docs" / "guides"
    if repo.is_dir():
        return repo
    # The wheel install: the wheel ships the guides in the package folder.
    return Path(__file__).resolve().parent / "guides"


def visible(flags: dict[str, bool]) -> list[Guide]:
    """The guides that an install shows.

    A guide without a condition shows always. A guide with a condition shows
    only when the flag of the condition is on (the plan, part 3: the flags
    are the flags that the menus use). An unknown condition hides the guide:
    the safe side for a free install.
    """
    return [g for g in GUIDES if g.condition is None or flags.get(g.condition, False)]


def find(name: str, flags: dict[str, bool]) -> Guide | None:
    """The guide of one name in the list of the visible guides, or None.

    The registry holds the only names that the app reads: a name of a request
    never reaches the file system (the test list of the plan).
    """
    for guide in visible(flags):
        if guide.name == name:
            return guide
    return None


def load(guide: Guide) -> str:
    """The text of one guide, from the folder of the guides."""
    return (guides_dir() / guide.file).read_text(encoding="utf-8")


_SLUG = re.compile(r"[^a-z0-9]+")


def render(text: str) -> str:
    """Render one guide to HTML: raw HTML off, and an id on each h2.

    The cards link to the id of a heading (part 3 of the plan). The id is
    the slug of the text of the heading: lower case, the other characters
    become hyphens.
    """
    html = _md.render(text)
    return _heading_ids(html)


def _heading_ids(html: str) -> str:
    def add_id(match: re.Match[str]) -> str:
        inner = match.group(1)
        plain = re.sub(r"<[^>]*>", "", inner)
        slug = _SLUG.sub("-", plain.lower()).strip("-")
        return f'<h2 id="{slug}">{inner}</h2>'

    return re.sub(r"<h2>(.*?)</h2>", add_id, html, flags=re.S)
