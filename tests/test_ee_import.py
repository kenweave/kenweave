"""The core never imports from the paid package (part 3 of the open-source release plan).

The core is released under Apache-2.0 without the folder ``ee/``: the public repo
exports the packages of ``src/``, and the folder stays out of the export until its
license text is ready. The store may hold ``ee/`` in the image; without a valid
license the paid features do not start. The core reaches the paid features through
one hook (``ee_hook``) and a guarded loader (``ee_loader``), never an import. The
package in the folder is ``kenweave_ee`` (the name ``ee`` collides with the Google
Earth Engine package). The test scans every Python file of the core for an import of
``kenweave_ee``, so a future change that takes a shortcut fails the suite.
"""

import ast
from pathlib import Path

import pytest

from kenweave import admin_cli

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "src"


def _imports_of(path: Path) -> list[tuple[int, str]]:
    """Every module name the file imports, with the line of the statement."""
    names = []
    tree = ast.parse(path.read_text(), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.append((node.lineno, node.module or ""))
    return names


def test_no_file_of_the_core_imports_the_paid_package():
    bad = []
    for path in sorted(CORE.rglob("*.py")):
        for line, name in _imports_of(path):
            if name == "kenweave_ee" or name.startswith("kenweave_ee."):
                bad.append(f"{path.relative_to(ROOT)}:{line} imports {name}")
    assert not bad, "\n".join(bad)


def test_the_core_builds_without_the_folder_ee(monkeypatch):
    """Without the folder ee (the public release), the core builds and the audit stays out."""
    from kenweave import ee_hook, ee_loader

    # The guarded loader finds no module: the same state as an install without ee.
    monkeypatch.setattr(ee_loader, "_module", None)
    monkeypatch.setattr(ee_loader, "_tried", True)
    monkeypatch.delenv("KENWEAVE_PAID", raising=False)
    monkeypatch.delenv("KENWEAVE_LICENSE_KEY", raising=False)
    ee_hook.reset()

    # The audit group is not a core command: the hook is empty, and the parser refuses it.
    assert admin_cli.is_admin_command("audit") is False
    with pytest.raises(SystemExit):
        admin_cli.build_parser().parse_args(["audit", "summary"])
