# Install Kenweave

One guide for a person and an agent. It installs the store on a server with Docker, or on a laptop for a try. The install takes 2 to 4 minutes on a fast network, without the build of the image. The script needs no root. The install of Docker and the group of Docker need root. It changes nothing outside the install folder, by default `~/kenweave`.

## The rule for an agent

Run the commands of this guide one by one. Do not read `keys.txt` or `.env.secrets`, and do not print their content. The user pastes each key into the place that uses it. A key of a bot belongs in the config of that bot, not in a chat.

After each step, run the check and look for the expected result. When a check fails, do the step of the part "When the check fails".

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

Download `install.sh` from a release of the [kenweave repo](https://github.com/kenweave/kenweave). Put the tag of the release in the variable `KENWEAVE_TAG`. The releases page of the repo holds the tags. Until the first release, take the file from a checkout of the repo.

```
KENWEAVE_TAG=v0.1.0
curl -fsSL -o install.sh "https://raw.githubusercontent.com/kenweave/kenweave/$KENWEAVE_TAG/install.sh"
```

The script of a release holds the tag of its own release. Without a Compose file next to it, the script downloads the Compose file of that release from the kenweave repo. The script works alone.

Expected: the file exists, with size:

```
ls -l install.sh
```

When the check fails: check the network and the tag of the release. Until the first release, copy `install.sh` from a checkout of the repo instead.

## 3. Read the script

Open `install.sh` and read it. The script checks Docker, makes the install folder, runs `kenweave init` in the image, starts the stack and waits for `/health`. It needs no root, and it changes nothing outside the install folder. Do not run a script that you have not read.

## 4. Run the script

```
bash install.sh --yes
```

Without `--yes`, the script asks for the name of the web app key, the name of the first bot key and the label of the first bot. With `--yes`, it takes the defaults: `owner`, `first-bot` and `family`. For your own names, give the options:

```
bash install.sh --owner-name <name> --bot-name <name> --first-label <label>
```

Expected: the script ends with the next steps, and the exit code is 0.

The script runs `kenweave init` inside the image as the user who runs it (the uid and gid of that user), so the files it writes in the install folder are owned by that user.

When the check fails: read the last lines of the output.

- "Docker is not in the PATH" or "Docker is not running": start Docker, and run the script again.
- "the download of the Compose file from the tag ... failed": the tag holds no Compose file, or the network failed. Check the tag of the release (step 2), or run the script with `--compose` and the file `docker-compose.install.yml` of a checkout.
- "the folder ... is not empty": an install already exists. The script does not run over it. Remove the folder if you want a new install, or use `--dir` for another folder.
- "Postgres did not answer within 60 seconds": look at the logs: `docker compose -p kenweave -f ~/kenweave/docker-compose.yaml logs db`. The install folder stays, with the settings of this run. Remove the install (the section "Remove an install"), and run the script again.
- "the store did not answer /health within 60 seconds": look at the logs: `docker compose -p kenweave -f ~/kenweave/docker-compose.yaml logs store`. The install folder stays, with the keys and the settings of this run. Remove the install (the section "Remove an install"), and run the script again.
- a port is in use: find the process with `ss -ltnp | grep :8000`, free the port, and run the script again with `--dir`.

## 5. The store answers

```
curl -s http://127.0.0.1:8000/health
```

Expected: `ok`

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
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml run --rm --user "$(id -u):$(id -g)" -v ~/kenweave:/work store kenweave init --phase 2 --yes --dir /work
```

## 8. The store answers a tool call

The command below runs in the store container. It reads the keys of `keys.txt` itself, and it makes a tool call to the store with each key. It shows the name of the key, never the value. It needs no AI client, and the agent that runs it never reads `keys.txt`. The option `--volume` mounts the install folder as `/work` in the run, and `--user` is the user of the machine, for the file `keys.txt` with the mode 600.

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml run --rm --user "$(id -u):$(id -g)" --volume ~/kenweave:/work store kenweave mcp check --dir /work
```

Expected: one line per key of `keys.txt`, each with the text "the store answered", for example:

```
The store answered the tool call with the key 'owner'.
The store answered the tool call with the key 'first-bot'.
All the keys of keys.txt work with the store.
```

When the check fails: a line with "the store refused the key" names a key that the store does not accept. Look at the logs of the store. A line with "the store did not answer" means that the store does not run. Do step 5, and run the check again.

## 9. Reach the web app (on a server)

The web app has no login, and it listens on the loopback address only. From the laptop, open a tunnel to the server:

```
ssh -L 8090:127.0.0.1:8090 <server>
```

Expected: `http://127.0.0.1:8090` shows the list of the people. The web app uses the key from `.env.secrets`; `init` put it there, as `KENWEAVE_UI_KEY`.

When the check fails: the tunnel is on the wrong port, or the web app is down. Check the tunnel, then step 6 on the server.

## Use an existing Postgres on this machine

The normal install starts a Postgres in a container of the install. If a Postgres already runs on this machine, the install uses it: it starts no db container, makes no database and makes no password. You make the role and the database, and you set the password of the role.

A Postgres on a remote server is not supported by this option. For a Postgres on a remote server, use the normal install (the steps 1 to 9 above).

### The requirements

- Postgres 18 or newer on this machine. The check looks at the server, not the client: `psql --version` holds the client, and the PGDG repository can put a newer client on the machine (for example 19) with a server of 18:

```
sudo pg_lsclusters
```

Expected: one line per cluster, for example `18/main  5433  online  ...`. The major before the `/` holds the version of the server, and the third column holds the state `online`.
- No superuser is needed. The role of the store makes the extensions `pg_trgm` and `unaccent` itself, because both are trusted since Postgres 13, and the role owns its database.
- The names are fixed: the role `kenweave` and the database `kenweave`. The script writes them into the settings files.

When the Postgres of this machine is older than 18, install Postgres 18. On Debian and Ubuntu, from the PGDG repository:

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

Make the role and the database. The role has no password yet; the block of the step 2 makes the password and sets it on the role.

Start psql as the admin of your Postgres, with the user `postgres`. When your cluster is not on the port 5432, add the port to psql, for example `-p 5433`. The port is the one of the cluster of 18 in `pg_lsclusters`:

```
sudo -u postgres psql
sudo -u postgres psql -p 5433
```

Then run this SQL:

```
CREATE ROLE kenweave LOGIN;
CREATE DATABASE kenweave OWNER kenweave;
```

Expected: no error, and the list of the databases (`sudo -u postgres psql -l`, with `-p <port>` when the cluster is not on 5432) holds the database `kenweave`.

### 2. Run the install without a db container

```
bash install.sh --no-db
```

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

- In `postgresql.conf`, `listen_addresses` must hold the interface of the Docker network, or `*`. The default `localhost` is not enough, because the container reaches the machine over the network. With `*`, Postgres also listens on the address of the LAN of the machine. The safer way is the address of the Docker bridge (for example `172.17.0.1`, the address of `docker0`), or a firewall rule that allows only the subnet of the network. On Debian and Ubuntu, put the setting in a file in `/etc/postgresql/<version>/main/conf.d/`, for example the line in `/etc/postgresql/18/main/conf.d/kenweave.conf`:

```
listen_addresses = 'localhost,172.17.0.1'
```

Put the address of your machine in place of `172.17.0.1`. The command below shows the address of `docker0`; `172.17.0.1` is the usual value:

```
ip -4 addr show docker0
```

- In `pg_hba.conf`, add one line for the subnet of `kenweave_default`, with `scram-sha-256`. The file is in the same folder as `postgresql.conf`, for example `/etc/postgresql/18/main/pg_hba.conf`. Put the line at the end of the file, or before any `reject` line. The subnet is the line `KENWEAVE_SUBNET` in `~/kenweave/.env` (the `--no-db` run of the step 2 wrote it, and the Compose file of the install fixes it, so it does not change after a down and up). Put the subnet of your install in place of `<subnet>`:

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
bash install.sh --finish --dir ~/kenweave
```

Expected: the script runs the migrations, makes the keys, starts the store and the web app, waits for `/health` and prints the next steps, as the step 4 above.

When the check fails, the error names the host and the port that it tried, and it never shows the password. The cases:

- "Postgres 18 or newer is required. This server is 17.12." (the version of your Postgres): the Postgres that the install reaches is older than 18. Install Postgres 18 (the requirements above), make the role and the database in it (the step 1), put the port of the new cluster in `KENWEAVE_DB_PORT` of `~/kenweave/.env`, and run the script with `--finish` again.
- "The database is missing" or "The role is missing": the SQL of the step 1 did not run, or it ran on another Postgres. Make the database and the role (the step 1), and run the block of the step 2 (it makes the password, and it sets it on the role).
- "The password of the role is wrong": the role and the line `KENWEAVE_DB_PASSWORD` of `~/kenweave/.env.secrets` have different passwords. Make the line empty (`sed -i 's/^KENWEAVE_DB_PASSWORD=.*//' ~/kenweave/.env.secrets`; the value is in no argument), and run the block of the step 2 again (it makes a new password, and it sets it on the role).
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

## Remove an install

Stop the stack and remove the volume of the database:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml down -v
```

Expected: `docker compose -p kenweave -f ~/kenweave/docker-compose.yaml ps` shows no container. Run this check before the removal, because the removal deletes the Compose file.

Remove the install folder. An agent may need the OK of its user for the `rm` of the folder:

```
rm -rf ~/kenweave
```

Expected: the folder is gone, and `docker ps -a --filter name=kenweave` shows no container. The script refuses a folder that is not empty, so a new install needs the removal of the folder.
