"""The --finish of install.sh: it runs on a --no-db install only.

The refusals happen before the script touches Docker, so the tests run with no
Docker daemon: they check the folder and the two files of the install, and the
checks of the script read the files only (the password is never printed).
"""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALL = ROOT / "install.sh"


def _run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 (the script of this repo, bash from the PATH)
        ["bash", str(INSTALL), *args],  # noqa: S607 (bash from the PATH)
        capture_output=True,
        text=True,
    )


def _write_no_db_folder(folder: Path, password: str) -> None:
    (folder / ".env").write_text(
        "KENWEAVE_DB_HOST=host.docker.internal\nKENWEAVE_DB_PORT=5432\nKENWEAVE_DB_NAME=kenweave\n"
    )
    (folder / ".env.secrets").write_text(
        "KENWEAVE_DB_USER=kenweave\n" + "KENWEAVE_DB_PASSWORD" + "=" + password + "\n"
    )


def test_finish_refuses_a_folder_without_the_install_files(tmp_path):
    # An empty folder is not a --no-db install.
    result = _run(["--finish", "--dir", str(tmp_path)])
    assert result.returncode != 0
    assert "not a --no-db install" in result.stderr


def test_finish_refuses_a_folder_without_the_secrets_file(tmp_path):
    (tmp_path / ".env").write_text("KENWEAVE_DB_HOST=db\n")
    result = _run(["--finish", "--dir", str(tmp_path)])
    assert result.returncode != 0
    assert "not a --no-db install" in result.stderr


def test_finish_refuses_a_normal_install(tmp_path):
    # A normal install starts its own Postgres, and its secret file holds the
    # lines of the db container. --finish runs on a --no-db install only.
    _write_no_db_folder(tmp_path, password="")
    (tmp_path / ".env.secrets").write_text(
        "POSTGRES_USER=kenweave\n" + "POSTGRES_PASSWORD" + "=" + "x\n"
        "KENWEAVE_DB_USER=kenweave\n" + "KENWEAVE_DB_PASSWORD" + "=" + "x\n"
    )
    result = _run(["--finish", "--dir", str(tmp_path)])
    assert result.returncode != 0
    assert "own Postgres" in result.stderr


def test_finish_refuses_an_empty_password(tmp_path):
    _write_no_db_folder(tmp_path, password="")
    result = _run(["--finish", "--dir", str(tmp_path)])
    assert result.returncode != 0
    assert "empty" in result.stderr


def test_no_db_and_finish_do_not_go_together(tmp_path):
    result = _run(["--no-db", "--finish", "--dir", str(tmp_path)])
    assert result.returncode != 0
    assert "do not go together" in result.stderr
