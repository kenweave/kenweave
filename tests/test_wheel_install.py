"""The wheel ships the migrations.

A plain pip install of the wheel (not the checkout) must migrate a database: the
wheel ships the migrations as kenweave/migrations, and migrate() falls back to
that folder when the folder of the checkout is absent (the force-include in
pyproject.toml). An install that finds no migration files at all stops with a
clear error, not a silent empty start.
"""

import os
import subprocess
import sys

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


def test_a_bare_wheel_install_migrates_an_empty_database(tmp_path):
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

    # A fresh venv, and the wheel in it, as a plain user installs it. The requirements
    # go with it: in people-store the dependencies of the wheel are empty (they are in
    # requirements.txt), and in the export the wheel pins the same requirements.
    venv = tmp_path / "venv"
    r = _run([sys.executable, "-m", "venv", str(venv)], env)
    assert r.returncode == 0, r.stderr
    py = venv / "bin" / "python"
    r = _run(
        [
            str(py),
            "-m",
            "pip",
            "install",
            "--no-cache-dir",
            str(wheel),
            "-r",
            str(ROOT / "requirements.txt"),
        ],
        env,
    )
    assert r.returncode == 0, r.stderr

    # Without the setting, the venv migrates a fresh database. The migrations must
    # come from the wheel (kenweave/migrations), not from the checkout.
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
    r = _run([str(py), "-c", code, url], env)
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
