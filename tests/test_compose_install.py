"""The install Compose file of the release (docker-compose.install.yml).

The db service is in the profile db: the normal install activates the profile
with COMPOSE_PROFILES=db in the .env, and the --no-db install activates no
profile. The store and the ui depend on the db with required: false, so Compose
starts them without the db service, and reaches the Postgres of this machine
with host.docker.internal. The check runs `docker compose config`, so it sees
the file the way the install runs it.
"""

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMPOSE_FILE = ROOT / "docker-compose.install.yml"


def _base_env() -> dict[str, str]:
    """The environment for the compose check, with no profiles of the shell."""
    env = os.environ.copy()
    env.pop("COMPOSE_PROFILES", None)
    return env


def _config(tmp_path: Path, env: dict[str, str]) -> dict:
    """The install file through `docker compose config`, as JSON.

    The file is copied to a folder without a .env, so no .env of the checkout
    reaches the check. The folder gets an empty .env.secrets, as the install
    script makes before it runs Compose. The --format flag needs a current
    Compose; the install itself needs 2.20.2 or newer.
    """
    dest = tmp_path / "docker-compose.yaml"
    dest.write_text(COMPOSE_FILE.read_text())
    (tmp_path / ".env.secrets").write_text("")
    result = subprocess.run(  # noqa: S603 (constant args, docker from the PATH)
        [  # noqa: S607 (docker from the PATH)
            "docker",
            "compose",
            "-p",
            "kw-install-test",
            "-f",
            str(dest),
            "config",
            "--format",
            "json",
        ],
        cwd=tmp_path,
        capture_output=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr.decode()
    return json.loads(result.stdout)


def test_without_the_profile_there_is_no_db_service_and_no_hard_dependency(tmp_path):
    config = _config(tmp_path, _base_env())
    services = config["services"]
    # The db service stays out: the --no-db install starts no db container.
    assert "db" not in services
    assert "store" in services and "ui" in services
    # store and ui have no hard dependency on db: the dependency is soft
    # (required: false), so Compose starts them without the db service.
    for name in ("store", "ui"):
        dep = services[name].get("depends_on", {}).get("db")
        if dep is not None:
            assert dep.get("required") is False
    # The name of this machine in the containers, for a Postgres on this machine.
    for name in ("store", "ui"):
        assert "host.docker.internal=host-gateway" in services[name].get("extra_hosts", [])


def test_with_the_profile_the_file_is_as_before(tmp_path):
    config = _config(tmp_path, {**_base_env(), "COMPOSE_PROFILES": "db"})
    services = config["services"]
    # The normal install activates the profile, and starts the db service.
    assert "db" in services
    assert "db" in services["store"].get("depends_on", {})
    assert "db" in services["ui"].get("depends_on", {})


def test_with_the_profile_in_the_env_file_the_db_is_there(tmp_path):
    # The normal install writes COMPOSE_PROFILES=db into the .env next to the
    # Compose file. Compose reads the variable from that file, and starts the db
    # service as before.
    (tmp_path / ".env").write_text("COMPOSE_PROFILES=db\n")
    config = _config(tmp_path, _base_env())
    assert "db" in config["services"]


def test_each_service_has_the_restart_policy(tmp_path):
    # The host may reboot, and the stack must start again (the guide): every
    # service of the install file holds the policy unless-stopped.
    config = _config(tmp_path, {**_base_env(), "COMPOSE_PROFILES": "db"})
    for name in ("db", "store", "ui"):
        assert config["services"][name].get("restart") == "unless-stopped"


def _env_map(config: dict, service: str) -> dict[str, str]:
    """The environment of a service as a dict (the config holds a dict or a list)."""
    env = config["services"][service]["environment"]
    if isinstance(env, list):
        return dict(item.split("=", 1) for item in env)
    return dict(env)


def test_the_ui_service_reads_the_allowed_hosts_setting(tmp_path):
    # A tunnel to another local port (the guide, the step 9): the setting
    # KENWEAVE_UI_ALLOWED_HOSTS from the .env of the install folder goes to the
    # ui service. Without the line in the .env, the value is empty, and the app
    # falls back to the default hosts (a test in test_web).
    config = _config(tmp_path, _base_env())
    assert _env_map(config, "ui")["KENWEAVE_UI_ALLOWED_HOSTS"] == ""
    (tmp_path / ".env").write_text("KENWEAVE_UI_ALLOWED_HOSTS=127.0.0.1:18090\n")
    config = _config(tmp_path, _base_env())
    assert _env_map(config, "ui")["KENWEAVE_UI_ALLOWED_HOSTS"] == "127.0.0.1:18090"


def test_the_ui_service_reads_the_admin_writes_setting(tmp_path):
    # The admin writes of the web app (the guide, after the step 9): the setting
    # KENWEAVE_UI_ADMIN_WRITES from the .env of the install folder goes to the ui
    # service. Without the line in the .env, the value is empty, and the writes
    # stay off (the app turns them on only for the value 1).
    config = _config(tmp_path, _base_env())
    assert _env_map(config, "ui")["KENWEAVE_UI_ADMIN_WRITES"] == ""
    (tmp_path / ".env").write_text("KENWEAVE_UI_ADMIN_WRITES=1\n")
    config = _config(tmp_path, _base_env())
    assert _env_map(config, "ui")["KENWEAVE_UI_ADMIN_WRITES"] == "1"
