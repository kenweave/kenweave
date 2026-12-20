"""The Docker build gets each folder that the wheel force-includes.

The wheel ships some folders from outside the package tree, through the
force-include in pyproject.toml. `pip install .` in the Dockerfile stops when
one of them is not in the build context. The test suite builds no image, so
this check guards the rule: the build of v0.51.0 failed on 2026-12-18, because
the Dockerfile did not copy docs/guides and .dockerignore excluded docs.
"""

import fnmatch
import tomllib

import pytest

from .conftest import ROOT


def _force_include_sources() -> list[str]:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    build = data["tool"]["hatch"]["build"]
    # people-store holds the rule for the whole build; kenweave holds it for the
    # wheel only, because its publish workflow builds the wheel from the sdist.
    # The export of a release brings this test to kenweave, so it reads both.
    wheel = build.get("targets", {}).get("wheel", {})
    return sorted(build.get("force-include") or wheel.get("force-include") or {})


def _copied_paths() -> list[str]:
    paths = []
    for line in (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if parts[:1] == ["COPY"] and len(parts) >= 3:
            paths.extend(p.rstrip("/") for p in parts[1:-1])
    return paths


def _ignored(path: str) -> bool:
    """The last matching line of .dockerignore wins, as in Docker; `!` keeps a path.
    Without a .dockerignore, Docker excludes nothing, so the answer is False. The
    kenweave tree holds no .dockerignore, and the export leaves the file out."""
    ignore = ROOT / ".dockerignore"
    if not ignore.is_file():
        return False
    result = False
    for raw in ignore.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        keep = line.startswith("!")
        pattern = line.lstrip("!").rstrip("/")
        # A pattern also covers the paths below a matching folder.
        parts = path.split("/")
        if any(fnmatch.fnmatch("/".join(parts[: n + 1]), pattern) for n in range(len(parts))):
            result = not keep
    return result


@pytest.mark.parametrize("source", _force_include_sources())
def test_the_dockerfile_copies_each_force_included_folder(source):
    # The rule: the image build needs each force-included folder.
    assert source in _copied_paths(), f"The Dockerfile does not copy {source}."


@pytest.mark.parametrize("source", _force_include_sources())
def test_dockerignore_keeps_each_force_included_folder(source):
    # The rule: .dockerignore must not take a force-included folder out of the context.
    assert not _ignored(source), f".dockerignore excludes {source}."
