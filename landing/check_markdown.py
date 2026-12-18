#!/usr/bin/env python3
"""Check that the Markdown twins hold the same key facts as the HTML pages.

The landing site has a hand-written Markdown twin for each public page
(landing/index.md, landing/licensing.md) and an index file (landing/llms.txt).
This check keeps the twins and the pages in sync on the key facts:

1. The agent key limit, in the same words in every file: the free core holds
   up to 5 active agent keys, and a person key and a disabled key do not
   count.
2. The key header: the client sends the key in `X-Kenweave-Key`. The word
   `Bearer` must not appear anywhere, because the store ignores the
   `Authorization` header.
3. Each planned mark: a unit (a table row, a list item, a paragraph or a
   Markdown line) that names a planned feature must carry the mark
   "planned". The check compares each page with its own twin, so a mark in
   one file does not cover the other. A unit that names a planned feature
   without the mark claims more than the code has, in either format.

Standard library only. Exit 0 when all facts agree, 1 otherwise.
"""

import re
import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# The limit, in the same words in every file (case-insensitive).
LIMIT_PHRASES = ["5 active agent keys", "a person key and a disabled key do not count"]

# The files that hold the key facts.
TEXT_FILES = [
    "README.md",
    "landing/index.html",
    "landing/licensing.html",
    "landing/index.md",
    "landing/licensing.md",
]

# The HTML pages and their Markdown twins.
PAGE_FILES = ["landing/index.html", "landing/licensing.html", "landing/features.html"]
TWIN_FILES = ["landing/index.md", "landing/licensing.md", "landing/features.md"]

# The planned features. A unit that names a feature must also carry the mark.
# A feature that no file names is a bug in this check, not in the text.
# More users and shared spaces left this list on 2026-12-18: the multi-user
# build holds them, and the paid version names them without the mark.
KNOWN_PLANNED = [
    "oauth 2.1",
    "read log",
    "vcard export",
    "full json export",
    "sso",
    "retention",
    "per-space client encryption",
    "managed cloud",
]

# A unit in the HTML: a table row, a list item or a paragraph.
HTML_UNIT = re.compile(r"<(?:tr|li|p)\b[^>]*>.*?</(?:tr|li|p)>", re.DOTALL)


def normalize(text: str) -> str:
    """Lowercase text, without tags, with one space between words."""
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).lower()


def html_units(text: str) -> list[str]:
    return [normalize(unit) for unit in HTML_UNIT.findall(text)]


def md_units(text: str) -> list[str]:
    return [normalize(line) for line in text.splitlines() if line.strip()]


def check_limit_and_header(files: dict[str, str], errors: list[str]) -> None:
    for rel, text in files.items():
        norm = normalize(text)
        for phrase in LIMIT_PHRASES:
            if phrase not in norm:
                errors.append(f"{rel}: the limit text is missing or different: {phrase!r}")
        if "x-kenweave-key" not in norm:
            errors.append(f"{rel}: the header X-Kenweave-Key is missing")
        if "bearer" in norm:
            errors.append(f"{rel}: the word Bearer must not appear")


def check_planned_marks(files: dict[str, str], errors: list[str]) -> None:
    # Each file is checked on its own units: a mark in one unit does not
    # cover another unit of the same file that names the feature without the
    # mark (the page would claim the feature in one place and mark it planned
    # in another).
    checks: list[tuple[str, Callable[[str], list[str]]]] = [(rel, html_units) for rel in PAGE_FILES]
    checks += [(rel, md_units) for rel in TWIN_FILES]
    for rel, units_fn in checks:
        for term in KNOWN_PLANNED:
            mentioned = [unit for unit in units_fn(files.get(rel, "")) if term in unit]
            if mentioned and not all("planned" in unit for unit in mentioned):
                errors.append(
                    f"{rel}: feature {term!r}: named in {len(mentioned)} unit(s) "
                    "without the mark 'planned'"
                )

    # Each planned feature is documented in at least one format.
    all_units: list[str] = []
    for rel in PAGE_FILES:
        all_units.extend(html_units(files.get(rel, "")))
    for rel in TWIN_FILES:
        all_units.extend(md_units(files.get(rel, "")))
    for term in KNOWN_PLANNED:
        if not any(term in unit for unit in all_units):
            errors.append(f"feature {term!r}: no unit in the HTML or the Markdown names it")


def check_llms(files: dict[str, str], errors: list[str]) -> None:
    llms = ROOT / "landing" / "llms.txt"
    if not llms.is_file():
        errors.append("landing/llms.txt: the index file is missing")
        return
    text = normalize(llms.read_text(encoding="utf-8"))
    for name in ("index.md", "licensing.md", "features.md", "privacy.md", "contact.md"):
        if name not in text:
            errors.append(f"landing/llms.txt: no line for {name}")


def main() -> int:
    errors: list[str] = []
    files: dict[str, str] = {}
    for rel in TEXT_FILES:
        path = ROOT / rel
        if not path.is_file():
            errors.append(f"missing file: {rel}")
        else:
            files[rel] = path.read_text(encoding="utf-8")

    if not errors:
        check_limit_and_header(files, errors)
        check_planned_marks(files, errors)
        check_llms(files, errors)

    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        print(f"{len(errors)} error(s)", file=sys.stderr)
        return 1
    print("the Markdown twins hold the same key facts as the HTML pages")
    return 0


if __name__ == "__main__":
    sys.exit(main())
