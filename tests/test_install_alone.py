"""The install.sh of a release works alone.

Step 2 of the guide downloads only install.sh. The script of a release holds the
tag of its own release in the line RELEASE_TAG (the export of step 7 writes it),
and without the Compose file next to it it downloads the Compose file of that tag
from the kenweave repo. A failed run must not leave an empty install folder.

The Docker and curl checks of the script run against stubs on the PATH, so the
tests hold no daemon and no network: the stub curl logs the URL it was asked for
and fails for every URL by default, and a test can let the URLs of the release
or the raw URL succeed. The failure of a download must not leave the install
folder.
"""

import os
import re
import socket
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALL = ROOT / "install.sh"


def _free_ports(count: int) -> list[int]:
    """Free local ports, for the port check of the script in the tests.

    The script checks the fixed ports 8000 and 8090, and they may be in use on
    the machine of the test. The test gives the script other ports through
    KENWEAVE_TEST_PORTS. A bound port that no connection touches is free again
    when the socket closes.
    """
    ports: list[int] = []
    for candidate in range(20000, 21000):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", candidate))
        except OSError:
            s.close()
            continue
        s.close()
        ports.append(candidate)
        if len(ports) == count:
            return ports
    raise AssertionError("no free ports found for the test")


def _stub_dir(
    tmp_path: Path,
    curl_log: Path,
    stack: bool = False,
    subnet: str = "",
    log: Path | None = None,
    containers: str = "",
    volumes: str = "",
    curl_ok: str = "",
) -> Path:
    """A bin folder with a stub docker (it answers the checks) and a stub curl
    (it logs the URL and fails, so no network and no download). With stack, the
    stub docker also answers the run, the up and the health check, so the script
    reaches the wait of /health; a stub sleep does not wait, so the wait runs
    its tries without a delay. With subnet, the stub docker answers the network
    inspect with that subnet, as the run of a --no-db install reads it. With
    log, the stub docker writes every call to the file, so a test can check
    the arguments of a call. With containers or volumes, the stub docker
    answers the checks of the Compose project kenweave (the docker ps and the
    docker volume ls by the label) with that value, as a second install finds
    an existing container or volume of the project. With curl_ok, the stub curl
    succeeds for the named URLs (a space-separated list of "release" and/or
    "raw"): it writes the file of the -o option and exits 0 for them, as the
    release or the raw URL of the tag gives the Compose file. Without it, the
    stub curl fails for every URL, as before."""
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    lines = ["#!/usr/bin/env bash\n"]
    if log is not None:
        lines.append(f'echo "$*" >> "{log}"\n')
    lines += [
        'case "$*" in\n',
        '  "compose version --short") echo v2.20.2 ;;\n',
        '  "compose version") echo "Docker Compose version v2.20.2" ;;\n',
    ]
    if subnet:
        lines.append(f"  network*) echo {subnet} ;;\n")
    if stack:
        lines.append("  inspect*) echo healthy ;;\n")
    lines += [
        '  "ps -a -q --filter label=com.docker.compose.project=kenweave")'
        f' echo "{containers}" ;;\n',
        '  "volume ls -q --filter label=com.docker.compose.project=kenweave")'
        f' echo "{volumes}" ;;\n',
    ]
    lines.append("  *) exit 0 ;;\n")
    lines.append("esac\n")
    docker.write_text("".join(lines))
    docker.chmod(0o755)
    if stack:
        sleep = bin_dir / "sleep"
        sleep.write_text("#!/usr/bin/env bash\nexit 0\n")
        sleep.chmod(0o755)
    curl = bin_dir / "curl"
    curl_lines = [
        "#!/usr/bin/env bash\n",
        'out=""; prev=""\n',
        'for a in "$@"; do\n',
        '  case "$a" in http*) echo "$a" >> "' + str(curl_log) + '" ;; esac\n',
        '  if [ "$prev" = "-o" ]; then out="$a"; fi\n',
        '  prev="$a"\n',
        "done\n",
    ]
    if "release" in curl_ok:
        curl_lines += [
            'for a in "$@"; do\n',
            '  case "$a" in\n',
            "    https://github.com/kenweave/kenweave/releases/download/*)\n",
            '      echo "compose" > "$out"\n',
            "      exit 0\n",
            "      ;;\n",
            "  esac\n",
            "done\n",
        ]
    if "raw" in curl_ok:
        curl_lines += [
            'for a in "$@"; do\n',
            '  case "$a" in\n',
            "    https://raw.githubusercontent.com/*)\n",
            '      echo "compose" > "$out"\n',
            "      exit 0\n",
            "      ;;\n",
            "  esac\n",
            "done\n",
        ]
    curl_lines.append("exit 1\n")
    curl.write_text("".join(curl_lines))
    curl.chmod(0o755)
    return bin_dir


def _run(
    script: Path,
    args: list[str],
    tmp_path: Path,
    env: dict[str, str] | None = None,
    stack: bool = False,
    subnet: str = "",
    log: Path | None = None,
    containers: str = "",
    volumes: str = "",
    curl_ok: str = "",
):
    full_env = os.environ.copy()
    full_env.pop("KENWEAVE_TAG", None)
    # The port check of the script uses other ports in the test, because the
    # fixed ports 8000 and 8090 may be in use on the machine of the test.
    full_env["KENWEAVE_TEST_PORTS"] = " ".join(str(p) for p in _free_ports(2))
    bin_dir = _stub_dir(
        tmp_path,
        tmp_path / "curl.log",
        stack=stack,
        subnet=subnet,
        log=log,
        containers=containers,
        volumes=volumes,
        curl_ok=curl_ok,
    )
    full_env["PATH"] = str(bin_dir) + os.pathsep + full_env["PATH"]
    if env:
        full_env.update(env)
    return subprocess.run(  # noqa: S603 (the script of this repo, bash from the PATH)
        ["bash", str(script), *args],  # noqa: S607 (bash from the PATH)
        capture_output=True,
        text=True,
        env=full_env,
    )


def _alone_script(tmp_path: Path) -> Path:
    """A copy of the script of the checkout, alone in a folder: no Compose file
    next to it, as the download of step 2 holds. The line RELEASE_TAG is cleared, so
    the script has no tag in the checkout and in a release tree alike (the export
    writes a tag into the line of a release)."""
    text = INSTALL.read_text()
    new, n = re.subn(r"(?m)^RELEASE_TAG=.*$", 'RELEASE_TAG=""', text, count=1)
    assert n == 1, "the script must hold the line RELEASE_TAG that the export writes"
    dest = tmp_path / "install.sh"
    dest.write_text(new)
    return dest


def _release_script(tmp_path: Path, tag: str) -> Path:
    """A copy of the script of a release: the export has written the tag into it.
    The line holds the empty value in the checkout, and the tag in a release; the
    replacement holds for both."""
    text = INSTALL.read_text()
    new, n = re.subn(r"(?m)^RELEASE_TAG=.*$", f'RELEASE_TAG="{tag}"', text, count=1)
    assert n == 1, "the script must hold the line RELEASE_TAG that the export writes"
    dest = tmp_path / "install.sh"
    dest.write_text(new)
    return dest


def test_the_script_holds_exactly_one_release_tag_line():
    # The export replaces this one line with the tag of the release (so the script
    # of a release downloads the Compose file of its own release). The guard holds
    # the contract the export relies on: exactly one line, and the value is empty
    # (the checkout) or a tag (a release of the kenweave repo).
    lines = [line for line in INSTALL.read_text().splitlines() if line.startswith("RELEASE_TAG=")]
    assert len(lines) == 1
    value = lines[0].split("=", 1)[1]
    assert value == '""' or re.fullmatch(r'"[A-Za-z0-9][A-Za-z0-9._-]*"', value), (
        f"the value of the RELEASE_TAG line is not empty or a tag: {value}"
    )


def test_the_release_script_downloads_the_compose_file_of_its_tag(tmp_path):
    # Both downloads fail (the stub curl fails for every URL). The script tries
    # the release URL first, then the raw URL of the same tag, and it stops with
    # the same error as before. A count must never stop an install, but a
    # release that has no file and a raw URL that fails is a real failure.
    script = _release_script(tmp_path, "v0.0.0-fixture")
    out = tmp_path / "out"
    result = _run(script, ["--yes", "--dir", str(out)], tmp_path)
    assert result.returncode != 0
    assert "the download of the Compose file from the tag v0.0.0-fixture failed" in result.stderr
    # The script asks for the Compose file of its own release, from the release of
    # the tag first, and from the raw URL of the tag when the release has no file.
    log = (tmp_path / "curl.log").read_text().splitlines()
    assert log == [
        "https://github.com/kenweave/kenweave/releases/download/v0.0.0-fixture/docker-compose.install.yml",
        "https://raw.githubusercontent.com/kenweave/kenweave/v0.0.0-fixture/docker-compose.install.yml",
    ]
    # A failed run leaves no folder.
    assert not out.exists()


def test_the_release_script_downloads_the_compose_file_from_the_release_first(tmp_path):
    # The download takes the file from the release of the tag, so GitHub counts
    # the download. When the release download works, the script makes no raw
    # call: the run passes the download and the checks, and it stops at the wait
    # of /health (the stub curl answers no health).
    script = _release_script(tmp_path, "v0.0.0-fixture")
    out = tmp_path / "out"
    result = _run(script, ["--yes", "--dir", str(out)], tmp_path, stack=True, curl_ok="release")
    assert result.returncode != 0
    assert "the download of the Compose file" not in result.stderr
    log = (tmp_path / "curl.log").read_text().splitlines()
    assert log[0] == (
        "https://github.com/kenweave/kenweave/releases/download/v0.0.0-fixture/"
        "docker-compose.install.yml"
    )
    assert all("raw.githubusercontent.com" not in line for line in log)
    # The stub curl wrote the Compose file into the install folder.
    assert (out / "docker-compose.yaml").is_file()


def test_the_release_script_falls_back_to_the_raw_url_when_the_release_has_no_file(tmp_path):
    # A release without files (up to v0.1.0): the release URL fails, and the
    # script takes the Compose file from the raw URL of the same tag. It prints
    # one line about it, and the run goes on to the wait of /health, where the
    # stub curl answers no health.
    script = _release_script(tmp_path, "v0.0.0-fixture")
    out = tmp_path / "out"
    result = _run(script, ["--yes", "--dir", str(out)], tmp_path, stack=True, curl_ok="raw")
    assert result.returncode != 0
    assert "The release of the tag v0.0.0-fixture has no file" in result.stdout
    assert "the download of the Compose file" not in result.stderr
    log = (tmp_path / "curl.log").read_text().splitlines()
    assert log[:2] == [
        "https://github.com/kenweave/kenweave/releases/download/v0.0.0-fixture/docker-compose.install.yml",
        "https://raw.githubusercontent.com/kenweave/kenweave/v0.0.0-fixture/docker-compose.install.yml",
    ]
    # The stub curl wrote the Compose file into the install folder.
    assert (out / "docker-compose.yaml").is_file()


def test_the_environment_tag_overrides_the_release_tag(tmp_path):
    script = _release_script(tmp_path, "v0.0.0-fixture")
    out = tmp_path / "out"
    result = _run(
        script, ["--yes", "--dir", str(out)], tmp_path, env={"KENWEAVE_TAG": "v9.9.9-fixture"}
    )
    assert result.returncode != 0
    log = (tmp_path / "curl.log").read_text().splitlines()
    assert log == [
        "https://github.com/kenweave/kenweave/releases/download/v9.9.9-fixture/docker-compose.install.yml",
        "https://raw.githubusercontent.com/kenweave/kenweave/v9.9.9-fixture/docker-compose.install.yml",
    ]
    assert not out.exists()


def test_a_script_without_a_tag_says_what_it_needs(tmp_path):
    # The checkout, alone in a folder: the tag line is empty, the environment holds
    # no tag, and the Compose file is not next to the script. The error names both
    # options.
    script = _alone_script(tmp_path)
    out = tmp_path / "out"
    result = _run(script, ["--yes", "--dir", str(out)], tmp_path)
    assert result.returncode != 0
    assert "the Compose file of the release is not available" in result.stderr
    assert "--compose" in result.stderr and "KENWEAVE_TAG" in result.stderr
    # No download was tried, and no folder is left.
    assert not (tmp_path / "curl.log").exists()
    assert not out.exists()


def test_a_failed_run_keeps_a_folder_that_existed_before(tmp_path):
    # The trap removes only the folder that the run made. An empty folder that
    # existed before the run is kept, also when the run fails.
    out = tmp_path / "out"
    out.mkdir()
    script = _release_script(tmp_path, "v0.0.0-fixture")
    result = _run(script, ["--yes", "--dir", str(out)], tmp_path)
    assert result.returncode != 0
    assert "the download of the Compose file from the tag v0.0.0-fixture failed" in result.stderr
    assert out.exists()
    assert not any(out.iterdir()), "the run must not leave files in a folder it does not own"


def _hold_port(port: int) -> socket.socket | None:
    """Hold the local port, so the port check of the script finds it in use.

    When the port is in use already, the check finds it in use also, and the
    test holds without a listener of its own.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        s.listen(1)
        return s
    except OSError:
        s.close()
        return None


def _project_calls(call_log: Path) -> list[str]:
    """The compose calls of the Compose project kenweave (the run and the up).

    The checks of a new run must run before any of them.
    """
    if not call_log.exists():
        return []
    return [c for c in call_log.read_text().splitlines() if " -p kenweave " in c]


def test_a_container_of_the_project_stops_a_new_run(tmp_path):
    # A second install next to the first is not possible: the project name is
    # fixed to kenweave, and the ports are fixed in the Compose file. A container
    # of the project, also a stopped one, stops the run before any container
    # starts. The error points to the section 'Remove an install', and it gives
    # no --dir, because --dir makes no second install.
    script = _alone_script(tmp_path)
    (tmp_path / "docker-compose.install.yml").write_text("services: {}\n")
    out = tmp_path / "out"
    call_log = tmp_path / "docker.log"
    result = _run(
        script, ["--yes", "--dir", str(out)], tmp_path, log=call_log, containers="0123456789abcdef"
    )
    assert result.returncode != 0
    assert "a container of the Compose project kenweave exists" in result.stderr
    assert "Remove an install" in result.stderr
    assert "--dir" not in result.stderr
    # The check runs before the install folder is made, and before any compose
    # call of the project.
    assert not out.exists()
    assert not _project_calls(call_log)


def test_a_volume_of_the_project_stops_a_new_run(tmp_path):
    # A volume of the project is what stays after a down without -v: the data of
    # the first install. The run stops for it, also when the install folder is
    # gone.
    script = _alone_script(tmp_path)
    (tmp_path / "docker-compose.install.yml").write_text("services: {}\n")
    out = tmp_path / "out"
    call_log = tmp_path / "docker.log"
    result = _run(
        script,
        ["--yes", "--dir", str(out)],
        tmp_path,
        log=call_log,
        containers="",
        volumes="abcdef0123456789",
    )
    assert result.returncode != 0
    assert "a volume of the Compose project kenweave exists" in result.stderr
    assert "Remove an install" in result.stderr
    assert "--dir" not in result.stderr
    assert not out.exists()
    assert not _project_calls(call_log)


def test_finish_does_not_check_the_project_or_the_ports(tmp_path):
    # The --finish run runs on a --no-db install, and phase 1 made the project of
    # that install. The checks of a new run do not run: the stub that answers a
    # container of the project is never reached. The run stops at the
    # reachability check, because the Postgres on the port 1 does not answer.
    script = _alone_script(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    (out / ".env").write_text(
        "KENWEAVE_DB_HOST=127.0.0.1\nKENWEAVE_DB_PORT=1\nKENWEAVE_DB_NAME=kenweave\n"
    )
    (out / ".env.secrets").write_text(
        "KENWEAVE_DB_USER=kenweave\n" + "KENWEAVE_DB_PASSWORD" + "=x\n"
    )
    (out / "docker-compose.yaml").write_text("services: {}\n")
    call_log = tmp_path / "docker.log"
    result = _run(
        script,
        ["--finish", "--dir", str(out)],
        tmp_path,
        log=call_log,
        containers="0123456789abcdef",
    )
    assert result.returncode != 0
    assert "does not answer" in result.stderr
    assert "the Compose project kenweave exists" not in result.stderr
    calls = call_log.read_text().splitlines()
    assert not [c for c in calls if c.startswith("ps ") or c.startswith("volume ")], calls


def test_a_port_in_use_stops_the_run_before_any_compose_call(tmp_path):
    # The port check uses the /dev/tcp of the shell, so it needs no ss and no
    # lsof. It runs before the db container starts, so a port conflict shows
    # before any container starts, and the error names the port and the command
    # to find the process. It gives no --dir, because --dir makes no second
    # install.
    script = _alone_script(tmp_path)
    (tmp_path / "docker-compose.install.yml").write_text("services: {}\n")
    out = tmp_path / "out"
    call_log = tmp_path / "docker.log"
    free = _free_ports(2)
    held = _hold_port(free[0])
    try:
        result = _run(
            script,
            ["--yes", "--dir", str(out)],
            tmp_path,
            log=call_log,
            env={"KENWEAVE_TEST_PORTS": f"{free[0]} {free[1]}"},
        )
    finally:
        if held is not None:
            held.close()
    assert result.returncode != 0
    assert f"the port {free[0]} on 127.0.0.1 is in use" in result.stderr
    assert "ss -ltnp" in result.stderr
    assert "--dir" not in result.stderr
    assert not out.exists()
    assert not _project_calls(call_log)


def test_a_non_empty_folder_stops_the_run_without_the_dir_hint(tmp_path):
    # The error for a folder that is not empty points to the section 'Remove an
    # install'. It gives no --dir, because a second install next to the first is
    # not possible (the project name and the ports are fixed).
    script = _alone_script(tmp_path)
    (tmp_path / "docker-compose.install.yml").write_text("services: {}\n")
    out = tmp_path / "out"
    out.mkdir()
    (out / "a file").write_text("x")
    result = _run(script, ["--yes", "--dir", str(out)], tmp_path)
    assert result.returncode != 0
    assert "is not empty" in result.stderr
    assert "Remove an install" in result.stderr
    assert "--dir" not in result.stderr


def test_a_failed_health_check_keeps_the_folder(tmp_path):
    # After the first `up -d`, the run has started a container and the folder holds
    # the settings of this run. The failed /health keeps the folder (the trap is
    # off from the first `up -d`), so a rerun can finish against the same
    # database, and the error points to the section 'Remove an install' of the
    # guide.
    script = _alone_script(tmp_path)
    (tmp_path / "docker-compose.install.yml").write_text("services: {}\n")
    out = tmp_path / "out"
    call_log = tmp_path / "docker.log"
    result = _run(script, ["--yes", "--dir", str(out)], tmp_path, stack=True, log=call_log)
    assert result.returncode != 0
    assert "the store did not answer /health within 60 seconds" in result.stderr
    assert "Remove an install" in result.stderr
    assert out.exists()
    # The up calls that start the stack can pull the images, and they pass
    # --quiet-pull (Compose 2.20.2 holds the flag for up and run).
    calls = call_log.read_text().splitlines()
    up_calls = [c for c in calls if " up " in c]
    assert up_calls
    assert all("--quiet-pull" in c for c in up_calls)


def test_no_db_writes_the_subnet_into_the_env_and_the_compose_file(tmp_path):
    # The --no-db run reads the subnet that Docker gave the network, writes it
    # into .env as KENWEAVE_SUBNET, and pins it in the Compose file of the
    # install (a networks block, ipam.config.subnet), so a later down and up
    # gets the same subnet for the line of pg_hba.conf. The stub answers the
    # inspect with a subnet that the files of the repo do not hold, so the
    # value can only come from the run.
    script = _alone_script(tmp_path)
    (tmp_path / "docker-compose.install.yml").write_text("services: {}\n")
    out = tmp_path / "out"
    result = _run(script, ["--no-db", "--yes", "--dir", str(out)], tmp_path, subnet="172.21.0.0/16")
    assert result.returncode == 0
    env_text = (out / ".env").read_text()
    assert "KENWEAVE_SUBNET=172.21.0.0/16" in env_text
    compose = (out / "docker-compose.yaml").read_text()
    assert "ipam" in compose and "subnet: 172.21.0.0/16" in compose
    assert not (out / "docker-compose.override.yml").exists()


def test_the_run_call_pulling_the_image_is_quiet(tmp_path):
    # The pull of the images prints hundreds of progress lines, so the next
    # steps of the script are hard to find. The compose calls that can pull
    # (the run of the phases and the up) pass --quiet-pull (Compose 2.20.2
    # holds the flag for both commands). This test checks the run of phase 1;
    # the up calls are checked in test_a_failed_health_check_keeps_the_folder.
    script = _alone_script(tmp_path)
    (tmp_path / "docker-compose.install.yml").write_text("services: {}\n")
    out = tmp_path / "out"
    call_log = tmp_path / "docker.log"
    result = _run(
        script,
        ["--no-db", "--yes", "--dir", str(out)],
        tmp_path,
        subnet="172.21.0.0/16",
        log=call_log,
    )
    assert result.returncode == 0
    calls = call_log.read_text().splitlines()
    run_calls = [c for c in calls if " run " in c]
    assert run_calls
    assert all("--quiet-pull" in c for c in run_calls)


def test_the_guide_password_block_reads_the_value_from_the_environment(tmp_path):
    # The block of the step 2 of the section "Use an existing Postgres on this
    # machine" is one command, and it must work when it is sent as one command,
    # for example over ssh. It makes the password, writes it into the empty line
    # of .env.secrets (the awk reads the value from the environment, so no
    # argument of a process holds it), and sets it on the role over the stdin of
    # psql (printf is a builtin of the shell). It changes only the empty line,
    # keeps the other lines and the mode of the file, and leaves no temp file.
    # The test runs the exact block of the guide as one bash -c command, with
    # stubs for sudo and psql that record their arguments and the stdin.
    guide = (ROOT / "docs" / "install.md").read_text()
    blocks = re.findall(r"```\n(.*?)```", guide, flags=re.DOTALL)
    block = next(b for b in blocks if "export DB_PASSWORD" in b and "ENVIRON" in b)
    ui_line = "KENWEAVE_UI_" + "KEY=" + "ui-abc"
    empty_line = "KENWEAVE_DB_" + "PASS" + "WORD" + "="
    env_secrets = tmp_path / "env.secrets"
    env_secrets.write_text(ui_line + "\n" + empty_line + "\nKEEP=stay\n")
    env_secrets.chmod(0o600)
    sudo_log = tmp_path / "sudo.log"
    psql_args_log = tmp_path / "psql-args.log"
    psql_stdin_log = tmp_path / "psql-stdin.log"
    stub = tmp_path / "stubs"
    stub.mkdir()
    sudo_stub = stub / "sudo"
    sudo_stub.write_text(
        f'#!/usr/bin/env bash\necho "$*" >> "{sudo_log}"\nshift 3\nexec psql "$@"\n'
    )
    sudo_stub.chmod(0o755)
    psql_stub = stub / "psql"
    psql_stub.write_text(
        f'#!/usr/bin/env bash\necho "$*" >> "{psql_args_log}"\ncat > "{psql_stdin_log}"\nexit 0\n'
    )
    psql_stub.chmod(0o755)
    code = (
        block.replace("~/kenweave/.env.secrets", str(env_secrets))
        .replace(
            "/tmp/kw-env",  # noqa: S108 (the path of the guide, not a file)
            str(tmp_path) + "/kw-env",
        )
        .replace("<port>", "5433")
    )
    full_env = os.environ.copy()
    full_env["PATH"] = str(stub) + os.pathsep + full_env["PATH"]
    result = subprocess.run(  # noqa: S603 (the block of this repo, bash from the PATH)
        ["bash", "-c", code],  # noqa: S607 (bash from the PATH)
        env=full_env,
        capture_output=True,
        text=True,
        cwd=str(tmp_path),
    )
    assert result.returncode == 0, result.stderr
    lines = env_secrets.read_text().splitlines()
    assert lines[0] == ui_line and lines[2] == "KEEP=stay"
    assert lines[1].startswith(empty_line)
    value = lines[1][len(empty_line) :]
    assert len(value) == 32, "the 32 hex digits of openssl rand -hex 16"
    assert (env_secrets.stat().st_mode & 0o777) == 0o600
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith("kw-env")] == []

    # The check after the block must print 1 for the line with a value, and it
    # must print no value.
    check = next(b for b in blocks if "grep -c" in b and empty_line in b)
    checked = subprocess.run(  # noqa: S603 (the block of this repo, bash from the PATH)
        ["bash", "-c", check.replace("~/kenweave/.env.secrets", str(env_secrets))],  # noqa: S607
        capture_output=True,
        text=True,
    )
    assert checked.stdout.strip() == "1"
    assert value not in checked.stdout

    # No argument of any process holds the value. The value reaches psql on
    # stdin, and the SQL on stdin is the ALTER ROLE.
    assert value not in sudo_log.read_text()
    assert value not in psql_args_log.read_text()
    stdin = psql_stdin_log.read_text()
    assert "ALTER ROLE kenweave PASSWORD" in stdin
    assert value in stdin


def test_the_upgrade_section_names_the_install_compose_file():
    # The section "Upgrade an install" of the guide: the commands name the Compose
    # file of the install (~/kenweave/docker-compose.yaml), and the section holds no
    # `kenweave admin`, because the commands run through the Compose file. The section
    # holds a pg_dump command, so the check for a password in a URL runs on it.
    guide = (ROOT / "docs" / "install.md").read_text()
    start = guide.index("## Upgrade an install")
    end = guide.index("## Remove an install")
    assert start < end
    section = guide[start:end]
    blocks = re.findall(r"```\n(.*?)```", section, flags=re.DOTALL)
    assert blocks
    for block in blocks:
        for line in block.splitlines():
            if "docker compose" in line:
                assert "-f ~/kenweave/docker-compose.yaml" in line
    # The dump and the restore run in the db container of the install, and the
    # download puts the Compose file of the new tag in the place of the old one.
    # The umask 077 of the dump sets the mode 600 before the file exists.
    assert "pg_dump -U kenweave kenweave" in section
    assert "umask 077" in section
    # Going back picks the dump before the down -v, and the down -v runs only when
    # the dump exists: a missing dump must not leave the install without its data.
    down = next(line for b in blocks for line in b.splitlines() if "down -v" in line)
    assert down.startswith('[ -s "$DUMP" ] && ')
    assert '< "$DUMP"' in section
    assert "docker-compose.yaml.old" in section
    assert "docker-compose.install.yml" in section
    assert "kenweave admin" not in section
    # A password in a URL, also in the form of the mask that the file tooling of the
    # build machine can leave in its place (the mask matches the character classes).
    assert re.search(r"postgres(ql)?://[^/@\s]+:[^@\s]+@", section) is None


def test_each_compose_run_of_the_guide_reads_no_stdin():
    # docker compose run and exec keep the standard input open, also with -T. In a
    # script (a here document over ssh) they read the rest of the script, and the
    # commands after them do not run. So each run, and each exec that takes no
    # input, ends with </dev/null. The restore reads the dump on its stdin.
    guide = (ROOT / "docs" / "install.md").read_text()
    blocks = re.findall(r"```\n(.*?)```", guide, flags=re.DOTALL)
    lines = [
        line
        for block in blocks
        for line in block.splitlines()
        if re.search(r"docker compose .* (run|exec) ", line)
    ]
    assert lines
    for line in lines:
        assert "</dev/null" in line or '< "$DUMP"' in line, line


def test_the_upgrade_writes_the_networks_block_of_install_sh():
    # A --no-db install fixes the subnet of its network with a networks block at the
    # end of the Compose file. The download of the upgrade replaces the file, so the
    # guide writes the block again. It must be the block that install.sh writes.
    script = (ROOT / "install.sh").read_text()
    guide = (ROOT / "docs" / "install.md").read_text()
    block = re.search(r"printf '(\\nnetworks:[^']*)' \"\$SUBNET\"", script)
    assert block, "install.sh writes no networks block"
    start = guide.index("## Upgrade an install")
    section = guide[start : guide.index("## Remove an install")]
    assert f"printf '{block.group(1)}' \"$SUBNET\"" in section
