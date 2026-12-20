#!/usr/bin/env bash
# The install script of Kenweave (the open-source release plan, part 2).
#
# It checks Docker and Docker Compose, an existing install of the Compose
# project kenweave, and the ports 8000 and 8090 on 127.0.0.1 (a new run only),
# makes the install folder (default ~/kenweave), copies the Compose file of the
# release, runs `kenweave init` in the image (phase 1, then Postgres, then
# phase 2), starts the stack and waits for /health. It prints the next steps:
# the web app URL, the path of keys.txt and the MCP config for the first client.
#
# The option --no-db installs with the Postgres of this machine: it writes the
# settings files and stops. It makes no database and starts no db container.
# The user edits the files, makes the role and the database, and runs the
# script with --finish. A Postgres on a remote server is not supported: for it,
# use the normal install.
#
# It needs no root. It makes the install folder, one Docker network, one
# volume (the normal install only), the images, three containers (two with
# --no-db) and the two ports 8000 and 8090 on 127.0.0.1. Do not run it with
# `curl | sh`: download the script, read it, and then run it.
#
# Options for the tests now: --image REF uses a local image, and --compose PATH
# a local Compose file. The environment KENWEAVE_TEST_PORTS, two space-separated
# ports, uses other ports for the port check of a new run, because the fixed
# ports 8000 and 8090 may be in use on the machine of the test.
#
# The script needs a Compose version that holds required: false of the
# depends_on of the install Compose file. The minimum version is 2.20.2.

set -euo pipefail

# The tag of the kenweave release that ships this script. The export script (step 7)
# writes the tag of the release into this line, so the script downloads the Compose
# file of its own release. The checkout holds the empty value: there the Compose file
# sits next to the script, or the user gives --compose or sets KENWEAVE_TAG.
RELEASE_TAG="v0.3.1"

# The standard input of the two `docker compose run` calls. docker compose run keeps
# stdin open, also with -T. When a script runs install.sh (for example a here
# document over ssh), the run would read the rest of that script, and the commands
# after install.sh would not run. Without a terminal, the runs get /dev/null: init
# asks nothing then, and takes its defaults. With a terminal, init can ask its
# questions. The script does not redirect its own stdin, because bash reads the
# script from stdin in `curl | bash`.
RUN_STDIN=/dev/stdin
[ -t 0 ] || RUN_STDIN=/dev/null

DIR="$HOME/kenweave"
IMAGE=""
COMPOSE=""
NO_DB=0
FINISH=0
INIT_ARGS=()
BOTS_VALUE=""
OWNER_VALUE=""
# The minimum Compose version, for the required: false of the depends_on.
COMPOSE_MIN="2.20.2"

fail() {
  echo "Error: $*" >&2
  exit 1
}

# A failed run leaves no folder that comes before the stack starts. The trap
# removes the folder that this run made, until the first `up -d` (the line sets
# CREATED_FOLDER=0). After a container starts, a failed run keeps the folder,
# and the error says how to remove the install. The script refuses a non-empty
# folder, so a folder that existed before the run is never removed.
CREATED_FOLDER=0
cleanup() {
  status=$?
  if [ "$CREATED_FOLDER" = 1 ] && [ "$status" -ne 0 ]; then
    rm -rf -- "$DIR"
  fi
}
trap cleanup EXIT

usage() {
  # A quoted heredoc: the text holds backticks, and an unquoted heredoc runs them.
  cat <<'EOF'
Usage: install.sh [--dir FOLDER] [--image REF] [--compose PATH] [--yes]
                  [--owner-name NAME] [--bots family,network]
                  [--no-db] [--finish]

Installs the store in FOLDER (default: ~/kenweave). It refuses to run over an
existing install. The choices go to `kenweave init`; with --yes the defaults
are taken and nothing is asked.

  --no-db   The Postgres of this machine. The script writes the settings files
            and stops: no database is made, and no db container starts. Edit
            the two files, make the role and the database, and run the script
            again with --finish --dir FOLDER.
  --finish  Run the rest of a --no-db install: the migrations, the keys and the
            start of the stack. It runs on a --no-db install only.
EOF
}

# The rule of parse_bots of `kenweave init`, in bash: a comma list of family and
# network, or both. Both alone gives the two; both mixed with one of the two is a
# wrong value, as in the Python rule. A --no-db run stops after phase 1, so a
# wrong value must fail in this run, not at --finish.
check_bots_value() {
  local value=$1 token both=0 others=0 unknown=""
  local -a tokens
  # Split on the commas only, and trim each part, as the Python rule does. A space
  # inside a part is part of the value: "family network" is one unknown value.
  IFS=',' read -r -a tokens <<< "$(printf '%s' "$value" | tr '[:upper:]' '[:lower:]')"
  for token in ${tokens[@]+"${tokens[@]}"}; do
    token=$(printf '%s' "$token" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')
    [ -n "$token" ] || continue
    case $token in
      both) both=1 ;;
      family|network) others=1 ;;
      *) unknown="${unknown:+$unknown, }$token" ;;
    esac
  done
  if [ "$both" = 1 ] && [ "$others" = 1 ]; then
    unknown="${unknown:+$unknown, }both"
  fi
  if [ -n "$unknown" ]; then
    fail "the value of --bots must be a comma list of family and network, or both. The unknown value: $unknown."
  fi
}

while [ $# -gt 0 ]; do
  case "$1" in
    --dir) DIR="$2"; shift 2 ;;
    --image) IMAGE="$2"; shift 2 ;;
    --compose) COMPOSE="$2"; shift 2 ;;
    --yes) INIT_ARGS+=("--yes"); shift ;;
    --owner-name) INIT_ARGS+=("--owner-name" "$2"); OWNER_VALUE="$2"; shift 2 ;;
    --bots) INIT_ARGS+=("--bots" "$2"); BOTS_VALUE="$2"; shift 2 ;;
    --no-db) NO_DB=1; shift ;;
    --finish) FINISH=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *)
      echo "Error: unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

if [ "$NO_DB" = 1 ] && [ "$FINISH" = 1 ]; then
  fail "--no-db and --finish do not go together. One run makes the files, the other finishes them. Use one at a time."
fi

# A --no-db run stops after phase 1, and --finish takes the bots from .env (the
# line KENWEAVE_BOTS). A wrong value fails here, before phase 1 writes files.
if [ "$NO_DB" = 1 ] && [ -n "$BOTS_VALUE" ]; then
  check_bots_value "$BOTS_VALUE"
fi
# The name of the web app key goes into .env as well (the line KENWEAVE_OWNER_NAME).
# Compose reads .env, so the name keeps to plain characters: a quote, a $ or a line
# break would change the parse of the file.
if [ "$NO_DB" = 1 ] && [ -n "$OWNER_VALUE" ]; then
  case $OWNER_VALUE in
    *[!A-Za-z0-9._\ -]*)
      fail "in a --no-db run, the value of --owner-name may hold only letters, digits, spaces, '.', '_' and '-'. The run keeps the name in .env for --finish." ;;
  esac
fi

# The mode finish: the folder and the two files, before anything starts.
# The checks read the files only; the password is checked without being shown.
if [ "$FINISH" = 1 ]; then
  [ -d "$DIR" ] ||
    fail "the folder $DIR is missing. Run the script with --no-db first, or use --dir for the install folder."
  [ -f "$DIR/.env" ] ||
    fail "the folder $DIR holds no .env. It is not a --no-db install. Run the script with --no-db first, or use --dir."
  [ -f "$DIR/.env.secrets" ] ||
    fail "the folder $DIR holds no .env.secrets. It is not a --no-db install. Run the script with --no-db first, or use --dir."
  if grep -q '^POSTGRES_' "$DIR/.env.secrets"; then
    fail "the .env.secrets of $DIR holds the lines POSTGRES_USER and POSTGRES_PASSWORD. That is an install that starts its own Postgres, and --finish runs on a --no-db install only. Use the normal install for that folder."
  fi
  # The password of the role, from the file. It stays in this shell and never
  # goes on a command line, so it never shows in the process list. The line holds
  # the name, the = and the value; cut takes the value.
  value=$(grep -m1 '^KENWEAVE_DB_PASSWORD' "$DIR/.env.secrets" | cut -d= -f2- || true)
  [ -n "$value" ] ||
    fail "KENWEAVE_DB_PASSWORD in $DIR/.env.secrets is empty. Set the password of the role of your Postgres in the file, and run the script with --finish again."
fi

# The local image of the tests now. Compose reads the setting from the shell first,
# so the export reaches every compose command of this script. The choice also goes
# to the .env after phase 1, so the Compose file of the release keeps its own default.
if [ -n "$IMAGE" ]; then
  export KENWEAVE_IMAGE="$IMAGE"
fi

# 1. Docker, Docker Compose (the minimum version 2.20.2) and curl.
command -v docker >/dev/null 2>&1 ||
  fail "Docker is not in the PATH. Install Docker from https://www.docker.com, start it, and run this script again."
if docker compose version >/dev/null 2>&1; then
  COMPOSE_CMD=(docker compose)
else
  fail "docker compose (v2) is not in the PATH. The old docker-compose v1 is end of life and is not supported. Install the Docker Compose v2 plugin, and run this script again."
fi
# The version as a number, for the comparison with the minimum.
compose_version=$(docker compose version --short 2>/dev/null || true)
compose_version=${compose_version#v}
[ -n "$compose_version" ] ||
  fail "the version of docker compose could not be read. Update Docker, and run this script again."
if [ "$(printf '%s\n%s\n' "$COMPOSE_MIN" "$compose_version" | sort -V | head -n 1)" != "$COMPOSE_MIN" ]; then
  fail "docker compose $compose_version is too old. The install needs Compose $COMPOSE_MIN or newer, for the required: false of the depends_on of the install Compose file. Update Docker (and the Compose plugin), and run this script again."
fi
docker info >/dev/null 2>&1 ||
  fail "Docker is not running. Start the Docker daemon (or the Docker app), and run this script again."
command -v curl >/dev/null 2>&1 ||
  fail "curl is not in the PATH. The script needs curl to wait for /health. Install curl, and run this script again."

if [ "$FINISH" = 0 ]; then
  # 2. An existing install of the Compose project, and the two ports, before any
  #    container starts. A second install next to the first is not possible: the
  #    project name is fixed to kenweave, and the ports 8000 and 8090 are fixed
  #    in the Compose file. The check finds the containers and the volumes of the
  #    project by the Compose label, and the ports on the loopback, so a port
  #    conflict shows before the db container starts. The --finish run skips the
  #    check, because phase 1 made the project of that install.
  if [ -n "$(docker ps -a -q --filter label=com.docker.compose.project=kenweave)" ]; then
    fail "a container of the Compose project kenweave exists. An install of Kenweave exists, and the script does not run a second install next to it. Remove the install first (the section 'Remove an install' in the guide: https://github.com/kenweave/kenweave/blob/main/docs/install.md), and run the script again."
  fi
  if [ -n "$(docker volume ls -q --filter label=com.docker.compose.project=kenweave)" ]; then
    fail "a volume of the Compose project kenweave exists. An install of Kenweave exists, and the script does not run a second install next to it. Remove the install first (the section 'Remove an install' in the guide: https://github.com/kenweave/kenweave/blob/main/docs/install.md), and run the script again."
  fi
  for port in ${KENWEAVE_TEST_PORTS:-8000 8090}; do
    if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
      fail "the port $port on 127.0.0.1 is in use. The store needs the port 8000 and the web app the port 8090, free on 127.0.0.1. Find the process with: ss -ltnp | grep :$port. Free the port, and run the script again."
    fi
  done

  # 3. The install folder. The script does not run over an existing install.
  if [ -d "$DIR" ] && [ -n "$(ls -A "$DIR" 2>/dev/null)" ]; then
    fail "the folder $DIR is not empty. An install exists there, and the script does not run over an existing install. Remove the install first (the section 'Remove an install' in the guide: https://github.com/kenweave/kenweave/blob/main/docs/install.md), and run the script again."
  fi
  if [ ! -d "$DIR" ]; then
    mkdir -p "$DIR"
    CREATED_FOLDER=1
  fi
  echo "The install folder: $DIR"

  # 4. The Compose file of the release. The order: the file given with --compose,
  # the file next to the script (a checkout), and the download of the release.
  # The script of a release holds its own tag (the export writes it), so the
  # downloaded script takes the file of its own release. KENWEAVE_TAG is an override.
  # The download takes the file from the release of the tag, so GitHub counts the
  # download. A release without files (up to v0.1.0) gives the raw URL of the tag.
  # A count must never stop an install: the raw URL is the fallback, and both
  # failures give the same error as before.
  COMPOSE_IN="$DIR/docker-compose.yaml"
  if [ -n "$COMPOSE" ]; then
    [ -f "$COMPOSE" ] || fail "the Compose file $COMPOSE is missing."
    cp "$COMPOSE" "$COMPOSE_IN"
  else
    SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
    if [ -f "$SCRIPT_DIR/docker-compose.install.yml" ]; then
      cp "$SCRIPT_DIR/docker-compose.install.yml" "$COMPOSE_IN"
    else
      TAG="${KENWEAVE_TAG:-$RELEASE_TAG}"
      [ -n "$TAG" ] ||
        fail "the Compose file of the release is not available. Use --compose <file> (the file docker-compose.install.yml of a checkout of the repo), or set KENWEAVE_TAG to the tag of the release."
      release_url="https://github.com/kenweave/kenweave/releases/download/$TAG/docker-compose.install.yml"
      raw_url="https://raw.githubusercontent.com/kenweave/kenweave/$TAG/docker-compose.install.yml"
      if ! curl -fsSL "$release_url" -o "$COMPOSE_IN"; then
        rm -f -- "$COMPOSE_IN"
        echo "The release of the tag $TAG has no file. The script downloads the Compose file from the raw URL of the tag."
        if ! curl -fsSL "$raw_url" -o "$COMPOSE_IN"; then
          rm -f -- "$COMPOSE_IN"
          fail "the download of the Compose file from the tag $TAG failed."
        fi
      fi
    fi
  fi

  # 5. Phase 1: the settings and the password of the database, before Postgres starts.
  # The Compose file lists .env.secrets for every service, and Compose needs the file
  # to exist to parse the project. The script makes it empty here (the mode 600), and
  # `kenweave init` fills it in phase 1.
  if [ ! -f "$DIR/.env.secrets" ]; then
    ( umask 077; : > "$DIR/.env.secrets" )
  fi
  # The container runs as the user of this machine (the uid and gid of the caller), so
  # the files it writes are owned by that user. The image runs as uid 10001 by default,
  # and on Linux that user cannot write to the install folder of the user.
  init_args=()
  [ "$NO_DB" = 1 ] && init_args+=(--no-db)
  "${COMPOSE_CMD[@]}" -p kenweave -f "$COMPOSE_IN" run --quiet-pull --no-deps --rm \
    --user "$(id -u):$(id -g)" -v "$DIR:/work" store \
    kenweave init --phase 1 --dir /work ${init_args[@]+"${init_args[@]}"} <"$RUN_STDIN"
  if [ -n "$IMAGE" ]; then
    printf '\n# The image of the store, set by install.sh --image.\nKENWEAVE_IMAGE=%s\n' "$IMAGE" >> "$DIR/.env"
  fi

  if [ "$NO_DB" = 1 ]; then
    # 6. The --no-db install stops here: the Postgres of this machine is not
    #    touched.
    # The subnet of the network, for the line of pg_hba.conf. The run of phase 1
    # made the network, and Docker picked the subnet from its pool. The install
    # fixes the subnet in the Compose file of the install (a networks block,
    # ipam.config.subnet), so a later down and up gets the same subnet. The
    # subnet goes into .env as KENWEAVE_SUBNET, so the reader finds it. The
    # normal install pins no subnet.
    SUBNET=$(docker network inspect kenweave_default -f '{{(index .IPAM.Config 0).Subnet}}')
    [ -n "$SUBNET" ] ||
      fail "the subnet of the network kenweave_default could not be read. Look at the output of: docker network inspect kenweave_default"
    printf '\n# The subnet of the network of the install, fixed by the Compose file of the install.\nKENWEAVE_SUBNET=%s\n' "$SUBNET" >> "$DIR/.env"
    if [ -n "$BOTS_VALUE" ]; then
      printf '\n# The bots of the run. A --finish without --bots reads the value.\nKENWEAVE_BOTS=%s\n' "$BOTS_VALUE" >> "$DIR/.env"
    fi
    if [ -n "$OWNER_VALUE" ]; then
      printf '\n# The name of the web app key. A --finish without --owner-name reads the value.\nKENWEAVE_OWNER_NAME=%s\n' "$OWNER_VALUE" >> "$DIR/.env"
    fi
    printf '\nnetworks:\n  default:\n    name: kenweave_default\n    ipam:\n      config:\n        - subnet: %s\n' "$SUBNET" >> "$DIR/docker-compose.yaml"
    echo
    echo "The settings files are written. The Postgres of this machine is not touched:"
    echo "no database is made, and no db container starts."
    echo
    echo "The next steps (the guide holds the full text, with the requirements):"
    echo
    echo "1. Make the role and the database, with psql as the user postgres. The"
    echo "   role has no password yet; the block of the step 2 sets it:"
    echo
    echo "     sudo -u postgres psql -p <port> -c 'CREATE ROLE kenweave LOGIN;'"
    echo "     sudo -u postgres psql -p <port> -c 'CREATE DATABASE kenweave OWNER kenweave;'"
    echo
    echo "   <port> is the port of the cluster of 18 in pg_lsclusters (5432 for"
    echo "   the default cluster)."
    echo
    echo "2. Run the password block of the guide (the section 'Use an existing"
    echo "   Postgres on this machine', the step 2). It makes the password,"
    echo "   writes it in $DIR/.env.secrets, and sets it on the role."
    echo
    echo "3. When the cluster is not on the port 5432, put the port of the"
    echo "   cluster (the line of pg_lsclusters) in KENWEAVE_DB_PORT of"
    echo "   $DIR/.env (this run wrote 5432):"
    echo
    echo "     sed -i \"s/^KENWEAVE_DB_PORT=.*/KENWEAVE_DB_PORT=<port>/\" $DIR/.env"
    echo
    echo "4. Let Postgres accept the connections from the Docker network: the"
    echo "   listen_addresses of postgresql.conf, and one line of pg_hba.conf for"
    echo "   the subnet of the network of the install (the line KENWEAVE_SUBNET"
    echo "   of $DIR/.env holds it, and the Compose file of the install fixes"
    echo "   it), with scram-sha-256. Check the subnet with:"
    echo
    echo "     docker network inspect kenweave_default -f '{{(index .IPAM.Config 0).Subnet}}'"
    echo
    echo "   The section 'Use an existing Postgres on this machine' in the guide:"
    echo "   https://github.com/kenweave/kenweave/blob/${RELEASE_TAG:-main}/docs/install.md"
    echo
    echo "5. Finish the install:"
    echo "   bash install.sh --finish --yes --dir $DIR"
    exit 0
  fi
else
  # The mode finish: the Compose file of the --no-db run.
  COMPOSE_IN="$DIR/docker-compose.yaml"
  [ -f "$COMPOSE_IN" ] ||
    fail "the folder $DIR holds no docker-compose.yaml. It is not a --no-db install. Use --dir for the install folder."
fi

# 7. Start Postgres (the normal install) or check that the Postgres of this
#    machine answers (the --no-db install), before phase 2.
if [ "$FINISH" = 0 ]; then
  # From here on, the run has started a container (the db, then the stack). A
  # failure keeps the install folder, and the error says how to remove the
  # install: the section 'Remove an install' of the guide.
  CREATED_FOLDER=0
  "${COMPOSE_CMD[@]}" -p kenweave -f "$COMPOSE_IN" up --quiet-pull -d db
  state=""
  for _ in $(seq 1 30); do
    state=$(docker inspect --format '{{.State.Health.Status}}' kenweave-db-1 2>/dev/null || true)
    [ "$state" = "healthy" ] && break
    sleep 2
  done
  [ "$state" = "healthy" ] ||\
    fail "Postgres did not answer within 60 seconds. Look at the logs: ${COMPOSE_CMD[*]} -p kenweave -f $COMPOSE_IN logs db. The install folder stays, with the settings of this run. Remove the install before a new run: the section 'Remove an install' in the guide: https://github.com/kenweave/kenweave/blob/main/docs/install.md"
else
  # The reachability check, before phase 2: a TCP connection to the host and the
  # port of the .env, with no password and no Postgres client. It finds a Postgres
  # that does not run. It does not find a Postgres that runs but refuses the
  # containers (a listen_addresses on localhost only, or a pg_hba.conf without the
  # line for the subnet): the probe goes to the loopback of this machine, and the
  # container fails later, in phase 2, with the fix for the case.
  db_host=$(grep -m1 '^KENWEAVE_DB_HOST=' "$DIR/.env" 2>/dev/null | cut -d= -f2- || true)
  db_port=$(grep -m1 '^KENWEAVE_DB_PORT=' "$DIR/.env" 2>/dev/null | cut -d= -f2- || true)
  [ -n "$db_host" ] && [ -n "$db_port" ] ||
    fail "the .env of $DIR holds no KENWEAVE_DB_HOST or KENWEAVE_DB_PORT. Edit the file, and run the script with --finish again."
  # From this machine, the name of this machine is the loopback. The name
  # host.docker.internal is for the containers, and it does not resolve here.
  probe_host=$db_host
  [ "$db_host" = "host.docker.internal" ] && probe_host=127.0.0.1
  if ! (exec 3<>"/dev/tcp/$probe_host/$db_port") 2>/dev/null; then
    fail "the Postgres at $db_host:$db_port does not answer. It must accept the connections from the Docker network: the listen_addresses of postgresql.conf, and one line of pg_hba.conf for the subnet of the network, with scram-sha-256. The section 'Use an existing Postgres on this machine' in the guide: https://github.com/kenweave/kenweave/blob/main/docs/install.md"
  fi
fi

# 8. Phase 2: the migrations and the first keys, after the database answers.
# As the user of this machine, as phase 1: the keys.txt is owned by that user.
# In the --finish mode the phase 2 gets --force: a rerun after a partial run
# finds the rows of the first run. The --force makes no new row that exists,
# and never deletes or changes data.
# A --no-db run keeps the bots in .env (the line KENWEAVE_BOTS). This run without
# --bots on the command line reads the value back. An explicit --bots wins.
if [ -z "$BOTS_VALUE" ]; then
  bots_from_env=$(grep -m1 '^KENWEAVE_BOTS=' "$DIR/.env" 2>/dev/null | cut -d= -f2- || true)
  if [ -n "$bots_from_env" ]; then
    INIT_ARGS+=("--bots" "$bots_from_env")
  fi
fi
# The same for the name of the web app key (the line KENWEAVE_OWNER_NAME).
if [ -z "$OWNER_VALUE" ]; then
  owner_from_env=$(grep -m1 '^KENWEAVE_OWNER_NAME=' "$DIR/.env" 2>/dev/null | cut -d= -f2- || true)
  if [ -n "$owner_from_env" ]; then
    INIT_ARGS+=("--owner-name" "$owner_from_env")
  fi
fi
finish_args=()
[ "$FINISH" = 1 ] && finish_args+=(--force)
"${COMPOSE_CMD[@]}" -p kenweave -f "$COMPOSE_IN" run --quiet-pull --no-deps --rm \
  --user "$(id -u):$(id -g)" -v "$DIR:/work" store \
  kenweave init --phase 2 --dir /work ${INIT_ARGS[@]+"${INIT_ARGS[@]}"} ${finish_args[@]+"${finish_args[@]}"} <"$RUN_STDIN"

# 9. Start the stack and wait until /health answers.
# The db container shows "Recreate" in this up. That is harmless: phase 2 wrote
# the key of the web app into .env.secrets, and the env_file of the db container
# changed, so Compose applies the new file. The data of the db is in a volume
# that stays, and the password of the database is the same. The db starts again
# healthy before the store starts (the depends_on of the store).
"${COMPOSE_CMD[@]}" -p kenweave -f "$COMPOSE_IN" up --quiet-pull -d
ok=""
for _ in $(seq 1 60); do
  [ "$(curl -fsS http://127.0.0.1:8000/health 2>/dev/null || true)" = "ok" ] && { ok=1; break; }
  sleep 1
done
[ -n "$ok" ] ||\
  fail "the store did not answer /health within 60 seconds. Look at the logs: ${COMPOSE_CMD[*]} -p kenweave -f $COMPOSE_IN logs store. The install folder stays, with the keys and the settings of this run. Remove the install before a new run: the section 'Remove an install' in the guide: https://github.com/kenweave/kenweave/blob/main/docs/install.md"
# The web app check. The start page "/" gives a 303 to a visitor without a
# session (the login page), so the check asks the login page and expects 200.
code=""
for _ in $(seq 1 10); do
  code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8090/login 2>/dev/null || true)
  [ "$code" = "200" ] && break
  sleep 1
done
if [ "$code" != "200" ]; then
  echo "Warning: the web app did not answer yet (HTTP $code). Look at the logs: ${COMPOSE_CMD[*]} -p kenweave -f $COMPOSE_IN logs ui" >&2
fi

# 10. The next steps.
echo
echo "The install is done. The next steps:"
echo
echo "1. The web app: http://127.0.0.1:8090"
echo "   The first visit shows the login page. The one-time link above sets the"
echo "   password of the first user, and it logs the browser in at once."
echo "   On a server, reach it from the laptop with an SSH tunnel:"
echo "   ssh -L 8090:127.0.0.1:8090 <server>"
echo
echo "2. The keys: $DIR/keys.txt (the mode 600). Give the key of the bot to the client"
echo "   of the bot, as the header X-Kenweave-Key."
echo
echo "3. The MCP config for the first client. Put the key of the bot in <KEY>:"
cat <<'EOF'
{
  "mcpServers": {
    "kenweave": {
      "url": "http://127.0.0.1:8000/mcp",
      "headers": {
        "X-Kenweave-Key": "<KEY>"
      }
    }
  }
}
EOF
echo
echo "The guide with the checks and the client configs: https://github.com/kenweave/kenweave/blob/main/docs/install.md"
