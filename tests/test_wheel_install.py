"""The wheel ships the migrations.

A plain pip install of the wheel (not the checkout) must migrate a database: the
wheel ships the migrations as kenweave/migrations, and migrate() falls back to
that folder when the folder of the checkout is absent (the force-include in
pyproject.toml). An install that finds no migration files at all stops with a
clear error, not a silent empty start.

The dependency venv is cached on disk, under the home folder of the user of the
run (the cache key is the hash of requirements.txt and the Python version),
because the install of the dependencies from the index is not the purpose of
the test: a fresh install from the index still gets a test, in the install
tests of each Kenweave release on the clean VMs. The venv holds the
dependencies only, and it stays read-only after its build: the wheel of this
run installs into a folder of the run, outside the venv. So two runs at the
same time (the CI runner and a local run in the same home folder) never
change the venv of the other, and a run never imports the code of another
branch. KENWEAVE_TEST_FRESH_WHEEL=1 forces a fresh venv
(docs/test-verification.md).
"""

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import psycopg
import pytest

from kenweave import migrate as migrate_module

from .conftest import ROOT, _fresh_database

# A fresh venv resolves the dependencies of the wheel from the index.
INSTALL_TIMEOUT = 600


def _without_migrations_dir() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("KENWEAVE_MIGRATIONS_DIR", None)
    env.pop("PEOPLE_MIGRATIONS_DIR", None)
    return env


def _run(cmd: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        cmd, capture_output=True, text=True, env=env, timeout=INSTALL_TIMEOUT
    )


def _cache_root() -> Path:
    # Under the home folder of the user of the run, not in the repo: the CI
    # runner is self-hosted, and its cache stays between the runs.
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "kenweave-wheel-venv"


def _venv_key() -> str:
    # The hash of requirements.txt and the Python version (major and minor): a
    # new Python version must not use an old venv.
    digest = hashlib.sha256((ROOT / "requirements.txt").read_bytes()).hexdigest()[:16]
    return f"py{sys.version_info.major}{sys.version_info.minor}-{digest}"


def _build_venv(directory: Path, env: dict[str, str]) -> Path:
    """Make a venv in `directory` with the dependencies of requirements.txt."""
    r = _run([sys.executable, "-m", "venv", str(directory)], env)
    assert r.returncode == 0, r.stderr
    r = _run(
        [
            str(directory / "bin" / "python"),
            "-m",
            "pip",
            "install",
            "--no-cache-dir",
            "-r",
            str(ROOT / "requirements.txt"),
        ],
        env,
    )
    assert r.returncode == 0, r.stderr
    return directory / "bin" / "python"


@pytest.fixture(scope="session")
def wheel_venv(tmp_path_factory) -> Path:
    """The venv of the dependencies, cached on disk. The path of its python."""
    env = _without_migrations_dir()
    if os.environ.get("KENWEAVE_TEST_FRESH_WHEEL") == "1":
        # A forced fresh venv: it builds in the session temp folder and does not
        # touch the cache.
        directory = tmp_path_factory.mktemp("fresh-venv")
        return _build_venv(directory, env)
    root = _cache_root()
    root.mkdir(parents=True, exist_ok=True)
    final = root / _venv_key()
    if (final / "bin" / "python").is_file():
        return final / "bin" / "python"
    # Build in a temporary folder next to the cache, and move it into place with
    # one rename when it is complete: a stopped run leaves no half venv in the
    # cache. The rename is the atomic claim, so two runs at the same time never
    # write into one venv: the loser of the race finds the venv in place and
    # uses it, instead of a lock file that a stopped run could leave behind.
    temporary = Path(tempfile.mkdtemp(prefix="venv-", dir=root))
    try:
        _build_venv(temporary, env)
        try:
            os.rename(str(temporary), str(final))
        except OSError:
            # A concurrent run won the rename. The final path now holds the
            # venv of the winner (a rename is one move): use it.
            if not (final / "bin" / "python").is_file():
                raise
    finally:
        # The rename did not happen (a build error, or a concurrent run won
        # the race): the own build is still the temp folder, so the cache
        # never holds a half venv.
        if temporary.exists():
            shutil.rmtree(temporary, ignore_errors=True)
    return final / "bin" / "python"


def test_a_bare_wheel_install_migrates_an_empty_database(tmp_path, wheel_venv):
    # Build the wheel of this checkout.
    wheel_dir = tmp_path / "wheel"
    wheel_dir.mkdir()
    env = _without_migrations_dir()
    r = _run(
        [sys.executable, "-m", "pip", "wheel", str(ROOT), "--no-deps", "-w", str(wheel_dir)],
        env,
    )
    assert r.returncode == 0, r.stderr
    wheel = next(wheel_dir.glob("*.whl"))

    # The wheel of this run installs into a folder of the run, outside the venv:
    # the venv holds the dependencies only, and it stays read-only after its
    # build, so two runs at the same time never change the venv of the other.
    # The dependencies are in the venv from the cache (the key is the hash of
    # requirements.txt and the Python version), or from this build.
    site = tmp_path / "site"
    r = _run(
        [
            str(wheel_venv),
            "-m",
            "pip",
            "install",
            "--no-cache-dir",
            "--no-deps",
            "--target",
            str(site),
            str(wheel),
        ],
        env,
    )
    assert r.returncode == 0, r.stderr

    # Without the setting, the venv migrates a fresh database. The migrations must
    # come from the wheel (kenweave/migrations), not from the checkout. The folder
    # of this run comes first on the path, so the check imports the wheel of this
    # run.
    env["PYTHONPATH"] = str(site)
    url = _fresh_database("people_wheel_migrations")
    code = (
        "import sys\n"
        "import psycopg\n"
        "from kenweave.migrate import migrate\n"
        "with psycopg.connect(sys.argv[1], autocommit=True) as conn:\n"
        "    applied = migrate(conn)\n"
        "assert applied, 'the wheel install applied no migrations'\n"
        "print('migrated', len(applied))\n"
    )
    r = _run([str(wheel_venv), "-c", code, url], env)
    assert r.returncode == 0, r.stderr
    # The schema came from the migrations of the wheel: the table exists.
    with psycopg.connect(url, row_factory=psycopg.rows.dict_row) as conn:
        row = conn.execute("SELECT count(*) AS n FROM entities").fetchone()
    assert row["n"] == 0


def test_migrate_with_no_files_stops_with_a_clear_error(tmp_path):
    # An install that finds no migration files at all stops with a clear error,
    # instead of starting on an empty database.
    url = _fresh_database("people_mig_no_files")
    folder = tmp_path / "empty"
    folder.mkdir()
    with psycopg.connect(url) as conn, pytest.raises(RuntimeError, match="No migration files"):
        migrate_module.migrate(conn, folder)


def test_the_wheel_holds_the_guides(tmp_path, wheel_venv):
    # Step 1 of the help plan: the wheel ships docs/guides/ as kenweave/guides
    # (the force-include in pyproject.toml), and guides_dir() falls back to
    # that folder when the folder of the checkout is absent, as migrate() does
    # for the migrations.
    wheel_dir = tmp_path / "wheel"
    wheel_dir.mkdir()
    env = _without_migrations_dir()
    r = _run(
        [sys.executable, "-m", "pip", "wheel", str(ROOT), "--no-deps", "-w", str(wheel_dir)],
        env,
    )
    assert r.returncode == 0, r.stderr
    wheel = next(wheel_dir.glob("*.whl"))
    site = tmp_path / "site"
    r = _run(
        [
            str(wheel_venv),
            "-m",
            "pip",
            "install",
            "--no-cache-dir",
            "--no-deps",
            "--target",
            str(site),
            str(wheel),
        ],
        env,
    )
    assert r.returncode == 0, r.stderr
    # The guides sit in the package folder of the install.
    expected = [
        "a-family.md",
        "connect-a-bot.md",
        "duplicates.md",
        "get-started.md",
        "import-and-export.md",
        "labels-who-sees-what.md",
        "notes-and-follow-ups.md",
        "people.md",
        "places-and-projects.md",
        "shared-labels.md",
        "the-audit-log.md",
        "the-review-page.md",
    ]
    names = sorted(p.name for p in (site / "kenweave" / "guides").glob("*.md"))
    assert names == expected
    # guides_dir() resolves the package folder when the checkout is absent:
    # the run imports the wheel of this run (the folder of the run comes first
    # on the path), and the folder of the parents of the module holds no
    # docs/guides/.
    env["PYTHONPATH"] = str(site)
    code = (
        "from pathlib import Path\n"
        "from kenweave import guides\n"
        "folder = guides.guides_dir()\n"
        "assert folder == Path(guides.__file__).resolve().parent / 'guides', folder\n"
        "names = sorted(p.name for p in folder.glob('*.md'))\n"
        f"assert names == {expected!r}, names\n"
        "text = guides.load(guides.find('get-started', {}))\n"
        "assert text.startswith('Log in to the web app'), text[:40]\n"
        "print('guides ok', len(names))\n"
    )
    r = _run([str(wheel_venv), "-c", code], env)
    assert r.returncode == 0, r.stderr
