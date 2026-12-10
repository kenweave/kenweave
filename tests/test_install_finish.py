"""The --finish of install.sh: it runs on a --no-db install only.

The refusals happen before the script touches Docker, so the tests run with no
Docker daemon: they check the folder and the two files of the install, and the
checks of the script read the files only (the password is never printed).
"""

import os
import socket
import subprocess
from pathlib import Path

import pytest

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


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _listener() -> socket.socket:
    # A TCP listener that stands in for the Postgres of the --no-db install. The
    # reachability check of --finish only needs a port that answers.
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(5)
    return s


def _fake_bin(bin_dir: Path, log: Path) -> None:
    # A fake docker and a fake curl on the PATH, without a daemon. The docker
    # answers the checks of the script (the version, the subnet) and the rest of
    # the calls lands in the log only. The curl answers the two checks of the
    # end of the script (the /health of the store, the http code of the web app).
    docker = bin_dir / "docker"
    docker.write_text(
        "#!/usr/bin/env bash\n"
        'if [ "${1:-}" = "compose" ] && [ "${2:-}" = "version" ]; then\n'
        '  if [ "${3:-}" = "--short" ]; then\n'
        '    echo "2.30.0"\n'
        "  else\n"
        '    echo "Docker Compose version v2.30.0"\n'
        "  fi\n"
        "  exit 0\n"
        "fi\n"
        'if [ "${1:-}" = "network" ]; then echo "172.18.0.0/16"; exit 0; fi\n'
        f'printf "%s\\n" "$*" >> {log}\n'
        # With FAKE_STDIN_LOG set, a run call reads its stdin, as the real one does.
        'if [ -n "${FAKE_STDIN_LOG:-}" ]; then\n'
        '  case " $* " in *" run "*) cat >> "$FAKE_STDIN_LOG" ;; esac\n'
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    curl = bin_dir / "curl"
    curl.write_text(
        "#!/usr/bin/env bash\n"
        'for a in "$@"; do\n'
        "  case $a in\n"
        "    http://127.0.0.1:8090/*) echo 200; exit 0 ;;\n"
        "  esac\n"
        "done\n"
        "echo ok\n"
        "exit 0\n",
        encoding="utf-8",
    )
    curl.chmod(0o755)


def _run_fake(
    args: list[str], tmp: Path, stdin_text: str | None = None, extra_env: dict | None = None
) -> tuple[subprocess.CompletedProcess, Path]:
    # The script with the fake docker and curl on the PATH, and a free port for
    # the port check of a new run (the fixed ports may be in use on the machine).
    # The fakes sit in a sibling folder: the install folder must stay empty, and
    # the script refuses a folder that is not empty.
    bin_dir = tmp.parent / (tmp.name + "-bin")
    bin_dir.mkdir(exist_ok=True)
    log = bin_dir / "docker.log"
    _fake_bin(bin_dir, log)
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["KENWEAVE_TEST_PORTS"] = str(_free_port())
    env.update(extra_env or {})
    return (
        subprocess.run(  # noqa: S603 (the script of this repo, bash from the PATH)
            ["bash", str(INSTALL), *args],  # noqa: S607 (bash from the PATH)
            capture_output=True,
            text=True,
            env=env,
            input=stdin_text,
        ),
        log,
    )


def _finish_ready(folder: Path, db_port: int) -> None:
    # The lines that `kenweave init --phase 1` writes in the image, and the
    # password of the role (the block of the step 2 of the guide). The fake docker
    # does not run the init, so the test completes the files it would have made.
    (folder / ".env").write_text(
        (folder / ".env").read_text(encoding="utf-8")
        + "KENWEAVE_DB_HOST=host.docker.internal\n"
        + f"KENWEAVE_DB_PORT={db_port}\n"
        + "KENWEAVE_DB_NAME=kenweave\n",
        encoding="utf-8",
    )
    (folder / ".env.secrets").write_text(
        "KENWEAVE_DB_USER=kenweave\n" + "KENWEAVE_DB_PASSWORD=***" + "x\n",
        encoding="utf-8",
    )


def _init_lines(log: Path) -> list[str]:
    return [
        line
        for line in log.read_text(encoding="utf-8").splitlines()
        if "kenweave init --phase 2" in line
    ]


def test_no_db_writes_the_bots_line_and_finish_reads_it(tmp_path):
    # A --no-db run keeps the choice of --bots in .env (the line KENWEAVE_BOTS),
    # and a --finish run without --bots on the command line passes the value to
    # phase 2.
    result, _ = _run_fake(["--no-db", "--bots", "network", "--dir", str(tmp_path)], tmp_path)
    assert result.returncode == 0, result.stderr
    env = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "KENWEAVE_BOTS=network" in env
    listener = _listener()
    try:
        _finish_ready(tmp_path, listener.getsockname()[1])
        result, log = _run_fake(["--finish", "--dir", str(tmp_path)], tmp_path)
    finally:
        listener.close()
    assert result.returncode == 0, result.stderr
    init = _init_lines(log)
    assert init, "the init of phase 2 is not in the log of docker"
    assert any("--bots network" in line for line in init)


def test_finish_an_explicit_bots_wins_over_the_env_line(tmp_path):
    # The --no-db run wrote KENWEAVE_BOTS=family. A --finish run with --bots on
    # the command line passes its own value to phase 2, not the line in .env.
    result, _ = _run_fake(["--no-db", "--bots", "family", "--dir", str(tmp_path)], tmp_path)
    assert result.returncode == 0, result.stderr
    listener = _listener()
    try:
        _finish_ready(tmp_path, listener.getsockname()[1])
        result, log = _run_fake(["--finish", "--bots", "network", "--dir", str(tmp_path)], tmp_path)
    finally:
        listener.close()
    assert result.returncode == 0, result.stderr
    init = _init_lines(log)
    assert any("--bots network" in line for line in init)
    assert not any("family" in line for line in init)


@pytest.mark.parametrize("value", ["nope", "both,family", "family network"])
def test_no_db_a_wrong_bots_value_fails_in_the_first_run(tmp_path, value):
    # The value is checked in the --no-db run, before phase 1 writes files. The
    # run fails there, not at --finish.
    result, _ = _run_fake(["--no-db", "--bots", value, "--dir", str(tmp_path)], tmp_path)
    assert result.returncode != 0
    assert "the value of --bots" in result.stderr
    assert not (tmp_path / ".env").exists()
    assert not (tmp_path / ".env.secrets").exists()
    assert not (tmp_path / "docker-compose.yaml").exists()


def test_finish_without_the_bots_line_keeps_the_default(tmp_path):
    # Without --bots in the --no-db run, .env holds no KENWEAVE_BOTS line, and a
    # --finish run passes no --bots to phase 2: init takes its default.
    result, _ = _run_fake(["--no-db", "--dir", str(tmp_path)], tmp_path)
    assert result.returncode == 0, result.stderr
    env = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "KENWEAVE_BOTS" not in env
    listener = _listener()
    try:
        _finish_ready(tmp_path, listener.getsockname()[1])
        result, log = _run_fake(["--finish", "--dir", str(tmp_path)], tmp_path)
    finally:
        listener.close()
    assert result.returncode == 0, result.stderr
    init = _init_lines(log)
    assert init, "the init of phase 2 is not in the log of docker"
    assert not any("--bots" in line for line in init)


def test_no_db_writes_the_owner_line_and_finish_reads_it(tmp_path):
    # A --no-db run keeps the name of the web app key in .env (the line
    # KENWEAVE_OWNER_NAME), and a --finish run without --owner-name passes it to
    # phase 2. An explicit --owner-name on the command line of --finish wins.
    result, _ = _run_fake(["--no-db", "--owner-name", "web app", "--dir", str(tmp_path)], tmp_path)
    assert result.returncode == 0, result.stderr
    env = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "KENWEAVE_OWNER_NAME=web app" in env
    listener = _listener()
    try:
        _finish_ready(tmp_path, listener.getsockname()[1])
        result, log = _run_fake(["--finish", "--dir", str(tmp_path)], tmp_path)
        assert result.returncode == 0, result.stderr
        assert any("--owner-name web app" in line for line in _init_lines(log))
        log.unlink()
        result, log = _run_fake(
            ["--finish", "--owner-name", "admin", "--dir", str(tmp_path)], tmp_path
        )
    finally:
        listener.close()
    assert result.returncode == 0, result.stderr
    init = _init_lines(log)
    assert any("--owner-name admin" in line for line in init)
    assert not any("web app" in line for line in init)


def test_no_db_an_owner_name_with_a_dollar_fails_in_the_first_run(tmp_path):
    # Compose reads .env, so a name with a $ or a quote must not go into the file.
    result, _ = _run_fake(["--no-db", "--owner-name", "a$b", "--dir", str(tmp_path)], tmp_path)
    assert result.returncode != 0
    assert "the value of --owner-name" in result.stderr
    assert not (tmp_path / ".env").exists()


def test_the_runs_read_no_stdin_of_a_calling_script(tmp_path):
    # A script that runs install.sh (a here document over ssh) shares its stdin.
    # docker compose run reads stdin, so without a terminal the runs get /dev/null:
    # the rest of the calling script must stay unread.
    stdin_log = tmp_path.parent / (tmp_path.name + "-stdin.log")
    stdin_log.write_text("", encoding="utf-8")
    result, log = _run_fake(
        ["--no-db", "--yes", "--dir", str(tmp_path)],
        tmp_path,
        stdin_text="echo the rest of the calling script\n",
        extra_env={"FAKE_STDIN_LOG": str(stdin_log)},
    )
    assert result.returncode == 0, result.stderr
    assert "kenweave init --phase 1" in log.read_text(encoding="utf-8")
    assert stdin_log.read_text(encoding="utf-8") == ""
