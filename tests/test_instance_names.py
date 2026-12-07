"""The export has no names of the live install.

The names are in scripts/instance-names.txt, a private file outside the export:
scripts/ is not in kenweave-paths.txt, so it never reaches kenweave. The check runs
over every file of every path in kenweave-paths.txt, the list of the step 7 export,
with no exception. Rule of 2026-12-02, extended to the export (open-source release
plan, step 5).
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PATHS_FILE = ROOT / "kenweave-paths.txt"
# The names of the live install, in a private file outside the export.
NAMES_FILE = ROOT / "scripts" / "instance-names.txt"


def _list_lines(path: Path) -> list[str]:
    """The non-blank, non-comment lines of a file, one entry per line."""
    return [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def export_paths() -> list[str]:
    """The paths of the step 7 export, one per line, as in kenweave-paths.txt."""
    return _list_lines(PATHS_FILE)


def export_files() -> list[Path]:
    """Every file of every path in kenweave-paths.txt."""
    files: list[Path] = []
    for entry in export_paths():
        target = ROOT / entry
        if target.is_dir():
            files.extend(
                p for p in target.rglob("*") if p.is_file() and "__pycache__" not in p.parts
            )
        elif target.is_file():
            files.append(target)
    return files


def test_export_has_no_instance_names():
    # The rule of 2026-12-02: the names of the live install stay out of the export.
    if not NAMES_FILE.is_file():
        pytest.skip(
            "scripts/instance-names.txt is missing: the export has no scripts/ folder, "
            "so there is nothing to check here. In people-store the file is present and "
            "the check runs."
        )
    names = _list_lines(NAMES_FILE)
    # The rule: one of the names, as a whole word, in any case.
    name = re.compile(r"\b(?:" + "|".join(names) + r")\b", re.IGNORECASE)
    hits = []
    for path in export_files():
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue  # A binary file (an image, a font) has no words.
        rel = path.relative_to(ROOT).as_posix()
        for line_no, line in enumerate(text.splitlines(), start=1):
            match = name.search(line)
            if match:
                hits.append(f"{rel}:{line_no}: {match.group(0)!r} is a name of the live install")
    assert not hits, (
        "the export (every file of every path in kenweave-paths.txt) holds a name of the "
        "live install (rule of 2026-12-02):\n" + "\n".join(hits)
    )
