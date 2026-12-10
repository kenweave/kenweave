# Install Kenweave

One guide for a person and an agent. It installs the store on a server with Docker, or on a laptop for a try. The install takes 1 to 4 minutes on a fast network, without the build of the image. The script needs no root. The install of Docker and the group of Docker need root. The script makes the install folder, by default `~/kenweave`, one Docker network, one volume (the normal install only), the images, three containers (two with `--no-db`) and the two ports 8000 and 8090 on 127.0.0.1.

## The rule for an agent

Run the commands of this guide one by one. Do not read `keys.txt` or `.env.secrets`, and do not print their content. The user pastes each key into the place that uses it. A key of a bot belongs in the config of that bot, not in a chat.

After each step, run the check and look for the expected result. When a check fails, do the step of the part "When the check fails".

When you send several commands in one script (for example a here document over ssh), add `</dev/null` to each command of `docker compose run`, `docker compose exec` and `install.sh`. These commands read the standard input. Without `</dev/null`, they read the rest of the script, and the commands after them do not run. The commands of this guide that need no input already end with `</dev/null`.

## The requirements

The install needs the items below. Each item has a check. The step 1 covers Docker, Compose and curl, and it holds the install for the package that is missing.

The check commands are for Linux. On macOS, Docker Desktop shows the memory and the disk of Docker, in the menu Settings, Resources.

- Docker with Docker Compose v2.20.2 or newer:
```
docker compose version
```
Expected: a Compose version line with the version `v2.20.2` or newer.
- curl:
```
curl --version
```
Expected: a curl version line.
- the free ports 8000 and 8090 on 127.0.0.1:
```
ss -ltn
```
Expected: no line that holds `:8000` or `:8090`.
- about 0.6 GiB of free memory:
```
free -h
```
Expected: the line `Mem:` holds about 0.6 GiB or more in the column `available`.
- about 2 GiB of free disk space for the images:
```
df -h /var
```
Expected: the line of the disk holds about 2 GiB or more in the column `Avail`. The images go to /var/lib/docker by default. The check reads /var, because /var/lib/docker does not exist before Docker is installed.
- access to Docker Hub:
```
curl -s -o /dev/null -w '%{http_code}\n' https://registry-1.docker.io/v2/
```
Expected: `401`, the answer of the registry without an auth token. A `000` is no access to the Hub.

## 1. Docker, Docker Compose and curl are present

```
docker compose version
curl --version
```

Expected: a Compose version line with the version `v2.20.2` or newer, for example `Docker Compose version v5.8.1`, and a curl version line. The old `docker-compose` (v1) is end of life and is not supported.

When the check fails: install Docker and the Compose plugin, and install curl. On Debian and Ubuntu, from the official apt repository of Docker. The block holds the distro from `$ID` of `/etc/os-release`, so it runs on both:

```
sudo apt-get update
sudo apt-get install -y ca-certificates curl gnupg
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL "https://download.docker.com/linux/$(. /etc/os-release && echo "$ID")/gpg" | sudo gpg --dearmor --yes -o /etc/apt/keyrings/docker.gpg
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/$(. /etc/os-release && echo "$ID") $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

Start the Docker daemon if it is not active. The package starts it on both distros.

The install of Docker runs with root. The user uses Docker without root through the group `docker`. When `docker ps` fails with "permission denied", add the user to the group:

```
sudo usermod -aG docker $USER
```

Then log out and log in again, or open a new SSH session. The new session sees the group. Run the commands of this step again.

## 2. Download the install script

Run the download in the home folder, never in the install folder. The step 4 refuses an install folder that is not empty, and the download must not put a file into it.

Download `install.sh` from the release of the tag in the [kenweave repo](https://github.com/kenweave/kenweave). Put the tag of the release in the variable `KENWEAVE_TAG`. The variable is only for the URL of the download. The script holds the tag of its own release, so the download of the script is the script of the tag in the URL. The releases page of the repo holds the tags. Until the first release, take the file from a checkout of the repo.

```
cd ~
KENWEAVE_TAG=v0.2.0
curl -fsSL -o install.sh "https://github.com/kenweave/kenweave/releases/download/$KENWEAVE_TAG/install.sh"
```

The script of a release holds the tag of its own release. Without a Compose file next to it, the script downloads the Compose file of that release from the kenweave repo. The script works alone.

Expected: the file exists in the home folder, and the command below shows it with a size of more than 0:

```
ls -l ~/install.sh
```

When the check fails: check the network and the tag of the release. Until the first release, copy `install.sh` from a checkout of the repo instead.

## 3. Read the script

Open `~/install.sh` and read it. The script checks Docker, an existing install of the Compose project, the two ports on 127.0.0.1, makes the install folder, runs `kenweave init` in the image, starts the stack and waits for `/health`. It needs no root. Do not run a script that you have not read.

## 4. Run the script

```
bash ~/install.sh --yes
```

Without `--yes`, the script asks for the name of the web app key and for the bots. With `--yes`, it takes the defaults: the key `owner` and both bots. For your own choices, give the options:

```
bash ~/install.sh --owner-name <name> --bots family,network
```

The value of `--bots` is a comma list of `family` and `network`, or `both`. The default is both. Each bot gets a key: `family` makes the key `family-bot` with the label `family`, and `network` makes the key `network-bot` with the label `work`.

Over SSH, apt and Docker can print the debconf warning `unable to initialize frontend`. The warning is harmless, and the run continues.

Expected: the script ends with the next steps, and the exit code is 0.

The script runs `kenweave init` inside the image as the user who runs it (the uid and gid of that user), so the files it writes in the install folder are owned by that user.

When the check fails: read the last lines of the output.

- "Docker is not in the PATH" or "Docker is not running": start Docker, and run the script again.
- "the download of the Compose file from the tag ... failed": the tag holds no Compose file, or the network failed. Check the tag of the release (step 2), or run the script with `--compose` and the file `docker-compose.install.yml` of a checkout.
- "a container of the Compose project kenweave exists" or "a volume of the Compose project kenweave exists": an install of Kenweave exists, also when the install folder is empty. The script does not run a second install next to the first, because the project name and the ports are fixed. Remove the install (the section "Remove an install"), and run the script again.
- "the folder ... is not empty": an install exists in the folder. The script does not run over it. Remove the install (the section "Remove an install"), and run the script again.
- "the port 8000 on 127.0.0.1 is in use" (or 8090): the script stops before it starts a container. Find the process with `ss -ltnp | grep :8000` (or `ss -ltnp | grep :8090`), free the port, and run the script again.
- "Postgres did not answer within 60 seconds": look at the logs: `docker compose -p kenweave -f ~/kenweave/docker-compose.yaml logs db`. The install folder stays, with the settings of this run. Remove the install (the section "Remove an install"), and run the script again.
- "the store did not answer /health within 60 seconds": look at the logs: `docker compose -p kenweave -f ~/kenweave/docker-compose.yaml logs store`. The install folder stays, with the keys and the settings of this run. Remove the install (the section "Remove an install"), and run the script again.

## 5. The store answers

```
curl -s http://127.0.0.1:8000/health
```

Expected: `ok`

The script pulls the image by its digest, so `docker images` shows the tag as `<none>`. That is normal.

When the check fails: the store waits for Postgres. Wait one minute, and run the check again. If it still fails, look at the logs of the store and the logs of Postgres (step 4).

## 6. The web app answers

```
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8090/
```

Expected: `200`

When the check fails: look at the logs of the web app: `docker compose -p kenweave -f ~/kenweave/docker-compose.yaml logs ui`

## 7. The keys are written

```
ls -l ~/kenweave/keys.txt ~/kenweave/.env ~/kenweave/.env.secrets
```

Expected: the three files exist, and the owner of each is the user who ran the script (the name in the `ls -l` line). The file `.env` has the mode 644, the digits `-rw-r--r--`, and it holds only the settings that are not secret. The files `keys.txt` and `.env.secrets` have the mode 600, the digits `-rw-------`. Do not print their content (the rule for an agent, and the rule for everyone).

When the check fails: the script did not finish phase 2. Look at the output of the script and the logs, and run phase 2 again by hand:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml run --rm -T --user "$(id -u):$(id -g)" -v ~/kenweave:/work store kenweave init --phase 2 --yes --dir /work </dev/null
```

The option `-T` gives the container no terminal. The `</dev/null` at the end gives it no standard input. Without it, the command reads the rest of a script that runs it, and the commands after it do not run.

## 8. The store answers a tool call

The command below runs in the store container. It reads the keys of `keys.txt` itself, and it makes a tool call to the store with each key. It shows the name of the key, never the value. It needs no AI client, and the agent that runs it never reads `keys.txt`. The option `--volume` mounts the install folder as `/work` in the run, and `--user` is the user of the machine, for the file `keys.txt` with the mode 600.

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml run --rm -T --user "$(id -u):$(id -g)" --volume ~/kenweave:/work store kenweave mcp check --dir /work </dev/null
```

Expected: at the end of the output, one line per key of `keys.txt`, each with the text "the store answered", and after them the line "All the keys of keys.txt work with the store.". Before them, lines of Compose and an INFO line of the license can show. For example:

```
The store answered the tool call with the key 'owner'.
The store answered the tool call with the key 'family-bot'.
The store answered the tool call with the key 'network-bot'.
All the keys of keys.txt work with the store.
```

The command below lists the keys of the install, with the names, the roles, and the labels of each key:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml run --rm -T store kenweave keys list </dev/null
```

Expected: one line per key, with the name, the role, and the labels of the key. The list shows no key value.

The place form, the household form and the project form offer the labels that the web key holds, and a new entity without a checked box gets the default label of the web key. So the web key must hold each label that the forms should offer. Check the web key in the list: its labels column must name each of them. A label that the web key does not hold gives an error in the form, and the entity keeps its labels.

When the check fails: a line with "the store refused the key" names a key that the store does not accept. A key that you disabled shows as refused, and that is correct. Then the check ends with the line "The check needs a key that the store accepts" and a non-zero exit code. Compare the refused names with `keys list`: each refused key must be disabled there, and each active key of keys.txt must show "the store answered". When the list shows a refused key as active, look at the logs of the store. A line with "the store did not answer" means that the store does not run. Do step 5, and run the check again.

## 9. Reach the web app (on a server)

The web app has no login, and it listens on the loopback address only. From the laptop, open a tunnel to the server:

```
ssh -L 8090:127.0.0.1:8090 <server>
```

Expected: `http://127.0.0.1:8090` shows the list of the people. The web app uses the key from `.env.secrets`; `init` put it there, as `KENWEAVE_UI_KEY`.

Check that the page shows the right install: the top of the page holds the line "Key:", with the name of the web key of the install. The page of another program shows no such line.

When the check fails: the tunnel is on the wrong port, or the web app is down. Check the tunnel, then step 6 on the server.

When the local port 8090 is in use on the laptop, use another local port, for example 18090:

```
ssh -L 18090:127.0.0.1:8090 <server>
```

Pick a port that no program holds. When the port is in use, ssh can keep the session and bind the port on IPv6 only. Then `127.0.0.1` reaches the other program of the port, and the page shows no "Key:" line.

The web app accepts only the hosts `127.0.0.1:8090` and `localhost:8090` by default. For the new port, put this line in `~/kenweave/.env`, with your port in place of `<port>`:

```
KENWEAVE_UI_ALLOWED_HOSTS=127.0.0.1:<port>,127.0.0.1:8090,localhost:8090
```

Then start the web app again, so it reads the new setting:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml up -d ui
```

Check on the laptop (the check shows 200):

```
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:<port>/
```

## The admin writes of the web app

The web app has no login. A reader who reaches the port of the web app gets the rights of the key of the web app. For that reason, the writes on the admin pages are off by default. The switch guards these writes:

- The delete and the forget of a person.
- The keys: make and change a key, grant and revoke its labels, and change its role, its kind, its default label, its person and its public key. Enable and disable a key.
- The labels: save a label, and save or clear the policy of a label.
- The review actions on the review page: keep, confirm, record a notice, delete a value, and close.

To turn the writes on, put the line below in `~/kenweave/.env`, and start the web app again:

```
KENWEAVE_UI_ADMIN_WRITES=1
```

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml up -d ui
```

Only the value 1 turns the writes on. To turn them off, remove the line from `.env`, and start the web app again. The settings of the web app go into `.env`, not into `.env.secrets`, because they are not secret.

## Use an existing Postgres on this machine

The normal install starts a Postgres in a container of the install. If a Postgres already runs on this machine, the install uses it: it starts no db container, makes no database and makes no password. You make the role and the database, and you set the password of the role.

A Postgres on a remote server is not supported by this option. For a Postgres on a remote server, use the normal install (the steps 1 to 9 above).

### The requirements

- Postgres 18 or newer on this machine. The check looks at the server, not the client: `psql --version` holds the client, and the PGDG repository can put a newer client on the machine (for example 19) with a server of 18:

```
sudo pg_lsclusters
```

Expected: one line per cluster, for example `18/main  5433  online  ...`. The major before the `/` holds the version of the server, and the third column holds the state `online`. When the check gives `command not found`, the machine has no Postgres packages of Debian or Ubuntu. Then install Postgres 18 with the block below, or use the normal install (the steps 1 to 9 above).
- No superuser is needed. The role of the store makes the extensions `pg_trgm` and `unaccent` itself, because both are trusted since Postgres 13, and the role owns its database.
- The names are fixed: the role `kenweave` and the database `kenweave`. The script writes them into the settings files.

When the Postgres of this machine is older than 18, or the check gave `command not found` (the machine has no Postgres packages of Debian or Ubuntu), install Postgres 18. On Debian and Ubuntu, from the PGDG repository:

```
sudo apt-get update
sudo apt-get install -y postgresql-common
sudo /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh -y
sudo apt-get install -y postgresql-18
```

When the package makes no cluster, make one and start it:

```
sudo pg_createcluster 18 main --start
```

When a Postgres already runs on the port 5432, a second cluster gets another port, for example 5433. The port goes into the line `KENWEAVE_DB_PORT` in `.env` (the step 2 below), and into the psql commands of the step 1 with `-p`.

### 1. Make the role and the database

Make the role and the database. The role has no password yet; the block of the step 2 makes the password and sets it on the role. Run the two commands below, one statement each (the `-c` form runs the statement and leaves, so no interactive psql is needed). Put the port of your cluster in place of `<port>`: the port of the cluster of 18 in `pg_lsclusters`, for example 5432.

```
sudo -u postgres psql -p <port> -c 'CREATE ROLE kenweave LOGIN;'
sudo -u postgres psql -p <port> -c 'CREATE DATABASE kenweave OWNER kenweave;'
```

Expected: no error, and the list of the databases (`sudo -u postgres psql -l`, with `-p <port>` when the cluster is not on 5432) holds the database `kenweave`.

### 2. Run the install without a db container

```
bash ~/install.sh --no-db --yes
```

This run asks nothing. The questions for the name of the web app key and for the bots come in the `--finish` run of the step 4. Put `--owner-name` and `--bots` in this run or in the `--finish` run. This run keeps both values in `~/kenweave/.env` (the lines `KENWEAVE_OWNER_NAME` and `KENWEAVE_BOTS`), and `--finish` uses them. A value on the command line of `--finish` wins.

Over SSH, apt and Docker can print the debconf warning `unable to initialize frontend`. The warning is harmless, and the run continues.

Expected: the script writes the two settings files, makes the network `kenweave_default` of the install, and stops, with the next steps. It starts no container, and it makes no password.

The script writes the line `KENWEAVE_DB_PASSWORD=` into `.env.secrets` without a value. The block below makes the password, writes it into the line, and sets it on the role. It is one command, and it works when you send it as one command, for example over ssh. The password is in the environment (the awk reads it with `ENVIRON`) and on the stdin of psql (printf is a builtin of the shell, and it starts no process). It is in no argument of any process. Put the port of your cluster in place of `<port>` (the line of `pg_lsclusters`):

```
export DB_PASSWORD=$(openssl rand -hex 16) && ( umask 077 && awk '$0 == "KENWEAVE_DB_PASSWORD=" { print "KENWEAVE_DB_PASSWORD=" ENVIRON["DB_PASSWORD"]; next } 1' ~/kenweave/.env.secrets > /tmp/kw-env.$$ ) && cat /tmp/kw-env.$$ > ~/kenweave/.env.secrets && rm /tmp/kw-env.$$ && printf "ALTER ROLE kenweave PASSWORD '%s';\n" "$DB_PASSWORD" | sudo -u postgres psql -p <port> && unset DB_PASSWORD
```

Expected: no error. The check below prints `1`, and it shows no value:

```
grep -c '^KENWEAVE_DB_PASSWORD=.' ~/kenweave/.env.secrets
```

A person who wants to choose the password runs the block in the same terminal, and replaces the first part of the block (up to the first `&&`) with `export DB_PASSWORD` and `read -rs DB_PASSWORD` (the input is hidden, and it stays out of the shell history). The password must not hold the single quote (`'`), because the block puts it in a single-quoted SQL string.

When your cluster is not on the port 5432, put the port of the cluster (the line of `pg_lsclusters`) in the line `KENWEAVE_DB_PORT` of `~/kenweave/.env`. The run of `--no-db` wrote 5432:

```
sed -i "s/^KENWEAVE_DB_PORT=.*/KENWEAVE_DB_PORT=5433/" ~/kenweave/.env
```

The file `.env` holds only the settings that are not secret.

### 3. Let Postgres accept the connection from the Docker network

The container of the store connects to your Postgres over the network of Docker. Your Postgres must listen on that network, and its `pg_hba.conf` must allow the subnet of the network.

The two settings name two different networks, and that is correct. The address of `docker0` (for example `172.17.0.1`) goes into `listen_addresses` (the container reaches the machine over it, as `host.docker.internal`), and the subnet of `kenweave_default` (for example `172.18.0.0/16`) goes into `pg_hba.conf` (the address of the container that connects).

- `listen_addresses` (in `postgresql.conf`) must hold the interface of the Docker network, or `*`. The default `localhost` is not enough, because the container reaches the machine over the network. With `*`, Postgres also listens on the address of the LAN of the machine. The safer way is the address of the Docker bridge (for example `172.17.0.1`, the address of `docker0`), or a firewall rule that allows only the subnet of the network. On Debian and Ubuntu, put the setting in a file in `/etc/postgresql/<version>/main/conf.d/`. Put the address of your machine in place of `<docker0 address>` in the command below:

```
echo "listen_addresses = 'localhost,<docker0 address>'" | sudo tee /etc/postgresql/18/main/conf.d/kenweave.conf
```

The command below shows the address of `docker0`; `172.17.0.1` is the usual value:

```
ip -4 addr show docker0
```

- `pg_hba.conf`: add one line for the subnet of `kenweave_default`, with `scram-sha-256`. The file is in the same folder as `postgresql.conf`, for example `/etc/postgresql/18/main/pg_hba.conf`. Put the line at the end of the file, or before any `reject` line. The command below reads the subnet from the line `KENWEAVE_SUBNET` of `~/kenweave/.env` (the `--no-db` run of the step 2 wrote it, and the Compose file of the install fixes it, so it does not change after a down and up). It stops without a write when the value is empty, or the line is already in the file (a non-zero exit code means the chain stopped before the write). The file has the mode 640 and the owner `postgres`, so the check reads it with `sudo`:

```
SUBNET=$(grep -m 1 '^KENWEAVE_SUBNET=' ~/kenweave/.env | cut -d= -f2) && [ -n "$SUBNET" ] && ! sudo grep -q -F "$SUBNET" /etc/postgresql/18/main/pg_hba.conf && printf 'host    kenweave    kenweave    %s    scram-sha-256\n' "$SUBNET" | sudo tee -a /etc/postgresql/18/main/pg_hba.conf
```

The line in the file:

```
host    kenweave    kenweave    <subnet>    scram-sha-256
```

You can also read the subnet from the network of the install:

```
docker network inspect kenweave_default -f '{{(index .IPAM.Config 0).Subnet}}'
```

After the change of `postgresql.conf` or `pg_hba.conf`, restart the cluster. On Debian and Ubuntu, the service name holds the version and the cluster name of `pg_lsclusters` (the version before the `/`, and the name after it; for the line `18/main` on port 5433):

```
sudo systemctl restart postgresql@18-main
```

The service `postgresql` restarts all clusters at once. The name of one cluster restarts that one.

### 4. Finish the install

```
bash ~/install.sh --finish --yes --dir ~/kenweave
```

Without `--yes`, the run asks for the name of the web app key and for the bots, when the step 2 did not set them. An agent run has no terminal for the prompt, so an agent uses `--yes`.

Expected: the script runs the migrations, makes the keys, starts the store and the web app, waits for `/health` and prints the next steps, as the step 4 above.

When the check fails, the error names the host and the port that it tried, and it never shows the password. The cases:

- "Postgres 18 or newer is required. This server is 17.12." (the version of your Postgres): the Postgres that the install reaches is older than 18. Install Postgres 18 (the requirements above), make the role and the database in it (the step 1), put the port of the new cluster in `KENWEAVE_DB_PORT` of `~/kenweave/.env`, and run the script with `--finish` again.
- "The database is missing" or "The role is missing": the SQL of the step 1 did not run, or it ran on another Postgres. Make the database and the role (the step 1), and run the block of the step 2 (it makes the password, and it sets it on the role).
- "The password of the role is wrong": the role and the line `KENWEAVE_DB_PASSWORD` of `~/kenweave/.env.secrets` have different passwords. Make the value of the line empty with `sed -i 's/^KENWEAVE_DB_PASSWORD=.*/KENWEAVE_DB_PASSWORD=/' ~/kenweave/.env.secrets`, and run the block of the step 2 again (it makes a new password, and it sets it on the role). The command keeps the name of the line, so the block of the step 2 finds it. The check of the step 2 prints `1` again after the block. The old value is in no argument.
- "Postgres has no line in pg_hba.conf for the address of the container": add the line for the subnet of the network, with `scram-sha-256`, and restart Postgres (the step 3).
- "Postgres does not accept the connection from here": the connection failed before Postgres answered (refused or timed out). Postgres runs, but the container cannot reach it. Look at `listen_addresses` (the step 3): it must hold the address of the Docker network, not only `localhost`.
- any other error (Postgres writes its errors in another language, or the case is new): the error lists the four causes (the role or the database is missing, the password of the role is wrong, `pg_hba.conf` has no line for the subnet, or `listen_addresses` does not hold the address of the Docker network) and holds the first line of the Postgres error.

The steps 5 to 9 above (the store answers, the web app answers, the keys are written, the store answers a tool call, and the web app on a server) are the same, and the rest of this guide is the same.

## The config of a client

Take the key of the bot from `~/kenweave/keys.txt` (the line of the bot). Put it in the config below, in place of `<KEY>`. The header is `X-Kenweave-Key`.

### Claude Code

In the folder of the project, the file `.mcp.json`:

```json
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
```

When the store runs on a server, reach the port with an SSH tunnel, for example `ssh -L 8000:127.0.0.1:8000 <server>`, and keep the URL `http://127.0.0.1:8000/mcp`.

### Claude Desktop

In the config file `claude_desktop_config.json` of your platform, the same server under `mcpServers`, with the same `url` and the header `X-Kenweave-Key`.

### A gateway with static_headers (for example LiteLLM)

In the config of your gateway, the server and the header, in the form of the gateway:

```json
{
  "name": "kenweave",
  "url": "http://127.0.0.1:8000/mcp",
  "static_headers": {
    "X-Kenweave-Key": "<KEY>"
  }
}
```

### Hermes

A Hermes bot connects to the server through the gateway, and the tools reach the bot with the prefix of the gateway. The write tools need a requester that the gateway sets. Install the plugin `people-requester` of the store, as in [docs/howtos/hermes-requester.md](https://github.com/kenweave/kenweave/blob/main/docs/howtos/hermes-requester.md). The key of the bot goes in the config of the gateway, as the `static_headers` above.

## The first useful query

1. In the web app (`http://127.0.0.1:8090`), add one person, for example the name `Eva`.
2. Ask the bot for that person. In the chat of the bot: `Find Eva.`
3. The bot calls `find_person` with the key of the bot, and answers with the person.

When the bot finds the person, the install is done. When the bot finds no one, check the key of the config of the client against `keys.txt`, and the label of the person against the label of the key. An agent without an AI client can stop after the step 8 (the store answers a tool call). That check proves that the store answers with the keys.

## Upgrade an install

The store runs the migrations at each start. The version of the images is in the image lines of `~/kenweave/docker-compose.yaml` (the default of `KENWEAVE_IMAGE`). To upgrade to a new tag:

1. Read the release notes of the new tag. The notes of one tag are on `https://github.com/kenweave/kenweave/releases/tag/<tag>`, for example [v0.1.0](https://github.com/kenweave/kenweave/releases/tag/v0.1.0). The notes of each tag between the old and the new version count. The [list of the releases](https://github.com/kenweave/kenweave/releases) shows them all. A release with a breaking change says so under "Breaking changes". The version that runs is in the image lines of the Compose file of the install.

2. Count the data first, and make a dump of the database. The count shows the rows of the store per type, and the step 6 runs the count again and compares the two counts. Keep the output of the count. The count of the normal install:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml exec -T db psql -U kenweave -d kenweave -Atc 'SELECT type, count(*) FROM entities GROUP BY type ORDER BY type' </dev/null
```

For a --no-db install, run the count with the tools of your Postgres:

```
sudo -u postgres psql -p <port> -d kenweave -Atc 'SELECT type, count(*) FROM entities GROUP BY type ORDER BY type'
```

The dump holds the personal data of the store, so give it the mode 600 and keep it out of a shared folder. The `umask` in the command sets the mode before the file exists, so the file never has a wider mode. The dump of the normal install:

```
( umask 077 && docker compose -p kenweave -f ~/kenweave/docker-compose.yaml exec -T db pg_dump -U kenweave kenweave </dev/null > ~/kenweave-backup-$(date +%F-%H%M).sql )
```

The name holds the date and the time, so a second dump on the same day does not replace the first.

Check the mode of the new dump. The command shows only the newest dump:

```
ls -lt ~/kenweave-backup-*.sql | head -n 1
```

Expected: one line, with the date and the time of now in the name, and the mode `-rw-------`.

For a --no-db install, make the dump with the tools of your Postgres.

3. Check the local changes of the Compose file. The download of the step 4 replaces the file, so find the local changes before it. The command below reads the old tag from the image lines of the file, downloads the Compose file of that tag, and compares the two. The URL is the raw URL, not the release URL: the old tag may be a release without files (the releases up to v0.1.0), and the raw URL of the tag always holds the file of that tag:

```
OLD_TAG=v$(grep -m 1 -o 'kenweave/kenweave:[^@}]*' ~/kenweave/docker-compose.yaml | cut -d: -f2) && echo "$OLD_TAG" && curl -fsSL "https://raw.githubusercontent.com/kenweave/kenweave/$OLD_TAG/docker-compose.install.yml" | diff - ~/kenweave/docker-compose.yaml
```

Expected: the old tag, for example `v0.1.0`, and no difference. A difference in a comment line (a line that starts with `#`) does not count. In a `--no-db` install, the diff also shows the block `networks:` at the end of the file. That is correct: `install.sh` wrote it, and the step 4 writes it again.

When the diff shows another change, move each setting into `.env` (Compose reads it there) and each secret into `.env.secrets`, before the download. Keep the Compose file of the install without local changes. The download of the old tag can fail, for example when the file has no image line with a tag. Then compare the file with your own copy. If you have no copy, read the file and look for the lines that you added.

4. Put the tag of the new release in `KENWEAVE_TAG`. Keep the old Compose file, and download the Compose file of the new tag from the release of the tag, in its place:

```
KENWEAVE_TAG=v0.2.0
cp -p ~/kenweave/docker-compose.yaml ~/kenweave/docker-compose.yaml.old
curl -fsSL -o ~/kenweave/docker-compose.yaml "https://github.com/kenweave/kenweave/releases/download/$KENWEAVE_TAG/docker-compose.install.yml"
```

For a `--no-db` install, write the block `networks:` of the install again. It keeps the subnet of the network the same, and the line of `pg_hba.conf` allows that subnet. Without it, the subnet can change after a `down` and `up`, and Postgres refuses the store. The command reads the subnet from the line `KENWEAVE_SUBNET` of `.env`, and it writes nothing when the line is empty:

```
SUBNET=$(grep -m 1 '^KENWEAVE_SUBNET=' ~/kenweave/.env | cut -d= -f2) && [ -n "$SUBNET" ] && printf '\nnetworks:\n  default:\n    name: kenweave_default\n    ipam:\n      config:\n        - subnet: %s\n' "$SUBNET" >> ~/kenweave/docker-compose.yaml
```

5. Download the images of the new tag, and start the stack:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml pull
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml up -d
```

The store runs the new migrations at its start.

When the download of the step 4 or the pull fails, put the old Compose file back. The pull changes no container, so the old stack still runs:

```
mv ~/kenweave/docker-compose.yaml.old ~/kenweave/docker-compose.yaml
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml up -d
```

6. Run the checks of the install steps 5, 6 and 8 (the sections "5. The store answers", "6. The web app answers" and "8. The store answers a tool call"). And list the keys:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml run --rm -T store kenweave keys list </dev/null
```

Expected: the store answers, and the keys and the data are the same as before.

Check that the migrations ran. The `kenweave` command has no migrate command, so the check runs the migrate module in the store container:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml run --rm -T store python -m kenweave.migrate </dev/null
```

Expected: `Applied migrations: none`. The store ran the new migrations at its start (the step 5), and no migration waits. The command works for a --no-db install too: the store container holds the migrations of its image, and it reaches your Postgres with the settings of the install.

Then run the count of the step 2 again, and compare the two counts. They must be the same. The count of the normal install:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml exec -T db psql -U kenweave -d kenweave -Atc 'SELECT type, count(*) FROM entities GROUP BY type ORDER BY type' </dev/null
```

A key that you disabled since the install shows as refused in the check, and that is correct. Then the check ends with the line "The check needs a key that the store accepts" and a non-zero exit code. To see the exit code, run `echo "exit: $?"` as the next command after the check. Compare the refused names with `keys list`: each refused key must be disabled there, and each active key of keys.txt must show "the store answered".

7. Going back (the normal install): the migrations go forward only. To go back, put the old Compose file back, remove the database volume, restore the dump into the empty database, and start the stack. First pick the dump, before anything changes. The `down -v` below removes the database volume, so the dump must exist before it runs. The command takes the newest dump:

```
DUMP=$(ls -t ~/kenweave-backup-*.sql | head -n 1) && ls -l "$DUMP"
```

Expected: one line, with the dump of the step 2 and the mode `-rw-------`. When it shows another file, set `DUMP` to the path of the dump of the step 2. When it shows no file, stop: there is no dump to go back to.

Then run the commands below in the same shell, because they use `DUMP`. The first line removes nothing when `DUMP` is empty or names an empty file. If it removes nothing, stop and do not run the next lines. The option `--wait` waits until Postgres answers, and `ON_ERROR_STOP` stops the restore at the first error:

```
[ -s "$DUMP" ] && mv ~/kenweave/docker-compose.yaml.old ~/kenweave/docker-compose.yaml && docker compose -p kenweave -f ~/kenweave/docker-compose.yaml down -v
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml up -d --wait db
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml exec -T db psql -v ON_ERROR_STOP=1 -U kenweave -d kenweave < "$DUMP"
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml up -d
```

The store of the old image finds the migrations already applied, and it answers with the data of the dump. After a restart of the store, an MCP client can keep an old session. If a client shows a session error, restart the client or start a new session in it.

## Remove an install

1. Stop the stack and remove the volume of the database:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml down -v
```

2. Check that the stack is down, while the Compose file still exists (the step 3 deletes it):

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml ps
```

Expected: no container.

3. Remove the install folder:

```
rm -rf ~/kenweave
```

An agent may need the OK of its user for the `rm` of the folder. Without the OK, move the folder instead:

```
mv ~/kenweave ~/kenweave-old-$(date +%Y%m%d-%H%M%S)
```

The script then accepts a new install, because the `down -v` of the step 1 removed the containers and the volume, and the folder is gone. The user removes the old folder later.

4. Check that no container of the install remains:

```
docker ps -a --filter name=kenweave
```

Expected: no container. The script refuses a folder that is not empty, so a new install needs the removal (or the move) of the folder.
