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
KENWEAVE_TAG=v0.3.1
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

Without `--yes`, the script asks for the login name of the first user and for the bots. With `--yes`, it takes the defaults: the user `owner` and both bots. For your own choices, give the options:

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
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8090/login
```

Expected: `200` (the login page). A visitor without a session goes to the login page with a `303` on every other page.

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
The store answered the tool call with the key 'family-bot'.
The store answered the tool call with the key 'network-bot'.
All the keys of keys.txt work with the store.
```

The command below lists the keys of the install, with the names, the roles, and the labels of each key:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml run --rm -T store kenweave keys list </dev/null
```

Expected: one line per key, with the name, the role, and the labels of the key. The list shows no key value.

The place form, the household form and the project form offer the labels that the web key of the session holds, and a new entity without a checked box gets its default label. Each label that a user makes goes to the web key of that user in the same transaction (step 2). So the web key holds each label that the user can use. The page "My keys" does not show the web key. Open "My labels" to see the labels that the user can use. A label that the web key does not hold gives an error in the form, and the entity keeps its labels.

When the check fails: a line with "the store refused the key" names a key that the store does not accept. A key that you disabled shows as refused, and that is correct. Then the check ends with the line "The check needs a key that the store accepts" and a non-zero exit code. Compare the refused names with `keys list`: each refused key must be disabled there, and each active key of keys.txt must show "the store answered". When the list shows a refused key as active, look at the logs of the store. A line with "the store did not answer" means that the store does not run. Do step 5, and run the check again.

## 9. Reach the web app (on a server)

The web app has a login (step 2), and it listens on the loopback address only. From the laptop, open a tunnel to the server:

```
ssh -L 8090:127.0.0.1:8090 <server>
```

Expected: `http://127.0.0.1:8090` shows the login page. The first user sets the password with the one-time link that the install printed in its output. The link works one time and ends after 24 hours. The store sends no mail. To make a new link, run `kenweave users link <login>` in the store container. The link page logs the user in at once: after the password the browser holds the session, and the start page shows. The login page serves a later visit, with the login name of the first user and the new password.

Check that the page shows the right install: after the login, the top of the page shows the login name of the user. The page of another program shows no such line.

When the check fails: the tunnel is on the wrong port, or the web app is down. Check the tunnel, then step 6 on the server.

When the local port 8090 is in use on the laptop, use another local port, for example 18090:

```
ssh -L 18090:127.0.0.1:8090 <server>
```

Pick a port that no program holds. When the port is in use, ssh can keep the session and bind the port on IPv6 only. Then `127.0.0.1` reaches the other program of the port, and the page shows no login page of the store.

The web app accepts only the hosts `127.0.0.1:8090` and `localhost:8090` by default. For the new port, put this line in `~/kenweave/.env`, with your port in place of `<port>`:

```
KENWEAVE_UI_ALLOWED_HOSTS=127.0.0.1:<port>,127.0.0.1:8090,localhost:8090
```

Then start the web app again, so it reads the new setting:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml up -d ui
```

The restart recreates each container whose config changed, and this command targets only the web app. It ends no session: the sessions live in the database, and the browser of a logged-in user keeps its session. A change of a setting that the store reads (`KENWEAVE_PAGE_CARD`, `KENWEAVE_PAID_FEATURES`) needs a restart that targets the store, for example a plain `up -d` without a service name. A change of `.env.secrets` recreates each container whose config holds the file. The data survives each of these restarts.

Check on the laptop (the check shows 200). The check asks the login page: the start page gives a 303 to a visitor without a session (step 6):

```
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:<port>/login
```

The three services of the install hold the restart policy `unless-stopped`. After a reboot of the host, Docker starts the stack again, and the store and the web app answer as before.

## The admin writes of the web app

The web app has a login (step 2). A visitor without a session reaches the login page only. A reader who logs in gets the rights of the user, and the writes on the admin pages stay off by default. The switch guards these writes:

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

Only the value 1 turns the writes on. To turn them off, remove the line from `.env`, and start the web app again. The settings of the web app go into `.env`, not into `.env.secrets`, because they are not secret. The restart ends no session (the note of step 9).

## The web app behind HTTPS

The web app listens on the loopback address only, and a server reaches it with an SSH tunnel (step 9). When the web app answers over HTTPS, for example behind a reverse proxy with TLS, put the line below in `~/kenweave/.env`, and start the web app again:

```
KENWEAVE_WEB_HTTPS=1
```

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml up -d ui
```

With the setting on, the session cookie and the form cookie get the flag Secure, and every answer gets the header Strict-Transport-Security. The web app also accepts the https form of its hosts for the Origin check of the forms.

Set the setting only when the web app answers over HTTPS. A browser drops the Secure cookies on plain http, and then the login does not work. Keep the setting off for the loopback install with the SSH tunnel. The restart ends no session (the note of step 9).

## The free limit and the license

The free core holds one active user and five active agent keys. A license key raises these limits and opens the paid pages. Without a license, the store holds the free numbers. The paid pages do not start. Those pages are the users page, the shared label pages and the invites. A GET of their paths gives the answer of a page that does not exist. The audit pages need a license that holds the feature `audit`.

The license key is a signed token. Kenweave signs it with a private key that never leaves the hands of Kenweave. The store checks it without a network. The token holds the customer, the plan, the features, the number of agent keys, the number of users and the end date. A token without the field `users` allows the free number of users. The start log of the store names the plan, the end date and the fingerprint of the token. It also names the numbers of users and agent keys. The log holds no token. The fingerprint is the first 12 characters of the sha256 of the token. It is not secret, and it names the token in a report without giving it away.

To use a license, put the line below in `~/kenweave/.env.secrets`, and restart the store and the web app:

```
KENWEAVE_LICENSE_KEY=<token>
```

The token is secret: the file `.env.secrets` has the mode 600, like the other secrets. The gate reads the license at the start: a new token needs a restart of the store and the web app:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml up -d store ui
```

The CLI reads the license on every call, so the CLI sees a new token at once. This restart recreates each container whose config changed, and the command targets the store and the web app. The db stays, because the command targets no db. It ends no session (the note of step 9).

At the limit, the store refuses a new user, or a user that becomes active again, with the error of the limit. The error gives the limit and the link of the licensing page, and it names no other user. No user stops when a license ends: each user keeps the login and the keys. Only a new user, or a user that becomes active again, needs the license.

In a free install the paid items stay in the menus, with the badge "Pro". They link to a feature page that says what the feature does. Only the install admin sees them. The setting `paid_features` off, on the page "General" below, hides the badges and the feature pages.

## The page General

The page "General" (`/admin/general`) holds the install settings. The item shows in the Settings menu. The Settings menu always shows for an admin of the install. The item General is a core item. A member gets the 403 of the other admin pages. The page shows no data of the store.

The page holds two toggles:

- **Show the page card** (`page_card`). The card at the right of each page shows what the page can do, and it links to the help pages. The toggle off hides the cards. The item Help and the help pages stay.
- **Show the paid features** (`paid_features`). In a free install the menus show the paid items with the badge "Pro", and they link to the feature pages. The toggle off hides the badges and the feature pages. A GET of a feature page then gives the plain 404.

An operator can set each setting without the web app, with the environment setting of the name below. The values are `on` and `off`, the same as `kenweave settings set`:

| Setting | Environment setting | Values |
|---|---|---|
| `page_card` | `KENWEAVE_PAGE_CARD` | `on`, `off` |
| `paid_features` | `KENWEAVE_PAID_FEATURES` | `on`, `off` |

Put the line in `~/kenweave/.env`, with your value in place of `<value>`, and start the install again:

```
KENWEAVE_PAGE_CARD=<value>
```

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml up -d
```

The restart ends no session (the note of step 9). The setting belongs to the store and the web app, so this command recreates each container whose config changed, and that is the store and the web app. The db stays, for its settings did not change.

The order of the sources stays: a row of the table `install_settings` (from the page or the CLI) wins, and the environment gives the default when there is no row. Without both the code holds the default. The default is `on` for the two toggles. A bad value stays out, and the default holds.

A change on the page works for the next page. No restart is necessary. The store keeps each setting in one row of the table `install_settings` (migration 0034). A row is made after a change, and only then: a save of the value that already holds writes no row. Each change on the page writes an audit row with the user of the session.

The page shows the source of each value: `default` (the code), `.env` (the environment setting) or `page` (a row of the table, from this page or the CLI). When a row exists and the environment sets another value, the page says so: the row wins. Change one of the two values, or remove the line from `.env`.

The CLI shows and sets the same values. The commands run in the store container:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml run --rm -T store kenweave settings list </dev/null
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml run --rm -T store kenweave settings set page_card off </dev/null
```

`settings list` shows the name, the value and the source of each setting, with the same three sources. A set writes the row only when the value changes. The CLI writes no audit rows, because the operator has no key. Only the page writes them.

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

Without `--yes`, the run asks for the login name of the first user and for the bots, when the step 2 did not set them. An agent run has no terminal for the prompt, so an agent uses `--yes`.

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

## A cloud bot (the Bearer header)

A cloud bot reaches the store over the public internet, and its client can send the key only as `Authorization: Bearer <key>`. Step 6 of the multi-user plan adds this header. The setting `KENWEAVE_MCP_BEARER` turns it on, with the value `1`. With the setting on, the store reads the key from `Authorization: Bearer <key>` or from `X-Kenweave-Key`. A request with both headers gets the one `401`, so a client cannot mix two keys.

The setting stays off behind a gateway such as LiteLLM. The test of 2026-11-17 showed that a client header cannot change the key of `static_headers`. It adds a separate `Authorization` header. With the setting on, such a request holds both headers and gets the `401`. The bots of an install with a gateway keep the setting off.

### The settings

Add both settings to the environment of the MCP server container and restart it. The settings hold the MCP server on port 8000, not the web app.

| Setting | Value |
|---|---|
| `KENWEAVE_MCP_BEARER` | `1`: the store reads the key from `Authorization: Bearer <key>` too. |
| `KENWEAVE_MCP_HOSTS` | the host names of the install, comma separated. |

The store refuses to start when `KENWEAVE_MCP_BEARER` is on and `KENWEAVE_MCP_HOSTS` is empty: a store that a cloud bot reaches needs the Host check.

The Host check refuses a request with a `Host` that is not in the list, with `421`. It refuses an `Origin` that is not `http://` or `https://` and a host of the list, with `403`. A request without `Origin` passes, because a cloud client sends none. `/health` stays open, as today.

Each entry of `KENWEAVE_MCP_HOSTS` must be the host as the client sends it, with the port when the port is not the default: the check compares the `Host` header with the list exactly, also the case. A client normally sends the host name in lower case and leaves out the default port. The form `host:*` allows any port, for example `store.example.net:*`. The list holds host names, not IP addresses: the `Host` header holds the name that the client called, so a public IP address that changes needs no change of the list.

The check of the step 8 runs inside the install and reaches the store as `store:8000`. Add that entry to the list too, so the check passes: `store.example.net,store:8000`.

### The reverse proxy

Put a reverse proxy in front of the MCP server, with HTTPS, and send only the path `/mcp` to the store. Nginx Proxy Manager (NPM) is a common choice for the proxy. Do not send the web app port through this proxy.

Set the rate limit for each IP address. Put the zone in `/data/nginx/custom/http_top.conf`:

```nginx
limit_req_zone $binary_remote_addr zone=kenweave_mcp:10m rate=60r/m;
```

and put this line in the advanced config of the proxy host, or in a custom location for `/mcp` only:

```nginx
limit_req zone=kenweave_mcp burst=120 nodelay;
```

An MCP client keeps one session open and retries a failed call. The burst gives room for a normal session and still stops a flood. Choose the numbers for your install.

### A narrow key

Make a key for the cloud bot with the labels it needs only, and read access where read is enough. A narrow key limits the damage of a leak.

```bash
docker exec <server> kenweave keys add --name cloud-bot --access read --labels family
```

### The config of a cloud client

In the config of the cloud client, the server with the Bearer header. Take the key of the bot from `~/kenweave/keys.txt` and put it in place of `<KEY>`:

```json
{
  "mcpServers": {
    "kenweave": {
      "type": "http",
      "url": "https://store.example.net/mcp",
      "headers": {
        "Authorization": "Bearer <KEY>"
      }
    }
  }
}
```

Send the key in one header only. A request with both headers gets the `401`.

### The check with the Bearer header

The check of the step 8 gets the option `--bearer`. It sends the key as `Authorization: Bearer` and proves the header with your own tool. The default stays `X-Kenweave-Key`.

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml run --rm -T --user "$(id -u):$(id -g)" --volume ~/kenweave:/work store kenweave mcp check --dir /work --bearer </dev/null
```

Expected: the line "The check sends the key as Authorization: Bearer.", then one line per key with the text "the store answered", and after them the line "All the keys of keys.txt work with the store.".

## The first useful query

1. In the web app (`http://127.0.0.1:8090`), add one person, for example the name `Eva`.
2. Ask the bot for that person. In the chat of the bot: `Find Eva.`
3. The bot calls `find_person` with the key of the bot, and answers with the person.

When the bot finds the person, the install is done. When the bot finds no one, check the key of the config of the client against `keys.txt`, and the label of the person against the label of the key. An agent without an AI client can stop after the step 8 (the store answers a tool call). That check proves that the store answers with the keys.

## Upgrade an install

The store runs the migrations at each start. The version of the images is in the image lines of `~/kenweave/docker-compose.yaml` (the default of `KENWEAVE_IMAGE`). To upgrade to a new tag:

Find the type of the install first. The line `COMPOSE_PROFILES=db` of `~/kenweave/.env` marks the normal install. Without it, the install is a --no-db install. Some steps below give the command of both types:

```
grep -q '^COMPOSE_PROFILES=db' ~/kenweave/.env && echo "normal install" || echo "--no-db install"
```

Expected: `normal install` or `--no-db install`.

1. Read the release notes of the new tag. The notes of one tag are on `https://github.com/kenweave/kenweave/releases/tag/<tag>`, for example [v0.1.0](https://github.com/kenweave/kenweave/releases/tag/v0.1.0). The notes of each tag between the old and the new version count. The [list of the releases](https://github.com/kenweave/kenweave/releases) shows them all. A release with a breaking change says so under "Breaking changes". The version that runs is in the image lines of the Compose file of the install.

2. Check that the stack runs, before the count. The check:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml ps
```

Expected: the containers of the install are running. When the stack does not run — the host was rebooted with an older Compose file without the restart policy, or a container stopped — start it:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml up -d
```

Then count the data, and make a dump of the database. The count shows the rows of the store per type, and the step 7 runs the count again and compares the two counts. Keep the output of the count. The count of the normal install:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml exec -T db psql -U kenweave -d kenweave -Atc 'SELECT type, count(*) FROM entities GROUP BY type ORDER BY type' </dev/null
```

For a --no-db install, run the count with the tools of your Postgres:

```
sudo -u postgres psql -p <port> -d kenweave -Atc 'SELECT type, count(*) FROM entities GROUP BY type ORDER BY type'
```

The dump holds the personal data of the store, so give it the mode 600 and keep it out of a shared folder. The `umask` in the command sets the mode before the file exists, so the file never has a wider mode. The dump of the normal install:

```
( umask 077 && docker compose -p kenweave -f ~/kenweave/docker-compose.yaml exec -T db pg_dump -U kenweave kenweave </dev/null > ~/kenweave-backup-$(date +%F-%H%M).sql && echo "dump: ok" )
```

The `echo` runs only when the dump succeeded, so it shows the exit code of the dump. The check prints a fixed line and no part of the dump, because the dump holds the personal data.

The name holds the date and the time, so a second dump on the same day does not replace the first.

Check the mode of the new dump. The command shows only the newest dump:

```
ls -lt ~/kenweave-backup-*.sql | head -n 1
```

Expected: one line, with the date and the time of now in the name, and the mode `-rw-------`.

For a --no-db install, make the dump with the tools of your Postgres.

3. Check the local changes of the Compose file. The download of the step 4 replaces the file, so find the local changes before it. The command below reads the old tag from the image lines of the file, downloads the Compose file of that tag, and compares the two. The URL is the raw URL, not the release URL: the old tag may be a release without files (the releases up to v0.1.0), and the raw URL of the tag always holds the file of that tag:

```
OLD_TAG=v$(grep -m 1 -o 'kenweave/kenweave:[^@}]*' ~/kenweave/docker-compose.yaml | cut -d: -f2) && echo "$OLD_TAG" && OLD_FILE=$(mktemp) && curl -fsSL -o "$OLD_FILE" "https://raw.githubusercontent.com/kenweave/kenweave/$OLD_TAG/docker-compose.install.yml" && diff "$OLD_FILE" ~/kenweave/docker-compose.yaml
rm "$OLD_FILE"
```

The command downloads the old Compose file to a file from `mktemp` first, and it runs the diff only when the download worked. When the download fails, the chain stops at the `curl`, and no diff appears. A failed download and a real difference stay apart. The second line removes the file after the diff. The line stands alone, so it runs whether the diff found a difference or not.

Expected: the old tag, for example `v0.1.0`, and no difference. A difference in a comment line (a line that starts with `#`) does not count. In a `--no-db` install, the diff also shows the block `networks:` at the end of the file. That is correct: `install.sh` wrote it, and the step 4 writes it again.

When the diff shows another change, move each setting into `.env` (Compose reads it there) and each secret into `.env.secrets`, before the download. Keep the Compose file of the install without local changes. The download of the old tag can fail, for example when the file has no image line with a tag. Then compare the file with your own copy. If you have no copy, read the file and look for the lines that you added.

4. Put the tag of the new release in `KENWEAVE_TAG`. Keep the old Compose file, and download the Compose file of the new tag from the release of the tag, in its place:

```
KENWEAVE_TAG=v0.3.1
if [ -e ~/kenweave/docker-compose.yaml.old ]
then
  echo "docker-compose.yaml.old exists. Move it aside first, because the step overwrites it."
else
  cp -p ~/kenweave/docker-compose.yaml ~/kenweave/docker-compose.yaml.old
  curl -fsSL -o ~/kenweave/docker-compose.yaml "https://github.com/kenweave/kenweave/releases/download/$KENWEAVE_TAG/docker-compose.install.yml"
fi
```

The `cp` runs only when `docker-compose.yaml.old` does not exist. When the file exists, an upgrade step ran before. The step prints the warning instead of overwriting the file. Move the file aside, and run the step again.

For a `--no-db` install, write the block `networks:` of the install again. It keeps the subnet of the network the same, and the line of `pg_hba.conf` allows that subnet. Without it, the subnet can change after a `down` and `up`, and Postgres refuses the store. The command reads the subnet from the line `KENWEAVE_SUBNET` of `.env`, and it writes nothing when the line is empty:

```
SUBNET=$(grep -m 1 '^KENWEAVE_SUBNET=' ~/kenweave/.env | cut -d= -f2) && [ -n "$SUBNET" ] && printf '\nnetworks:\n  default:\n    name: kenweave_default\n    ipam:\n      config:\n        - subnet: %s\n' "$SUBNET" >> ~/kenweave/docker-compose.yaml
```

5. Download the images of the new tag, and start the stack:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml pull
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml up -d
```

The store runs the new migrations at its start. The upgrade to this release recreates all three containers of the normal install one time, for the image line changed for the store and the web app, and the new file holds the restart policy line that the older file lacks, so the db sees a change too. The data survives.

The Compose file of the new tag holds the restart policy `unless-stopped` for the three services. After the upgrade, every service holds the policy, and after a reboot of the host, Docker starts the stack again. A later change of a setting recreates each container whose config changed, and no other container.

When the download of the step 4 or the pull fails, put the old Compose file back. The pull changes no container, so the old stack still runs:

```
mv ~/kenweave/docker-compose.yaml.old ~/kenweave/docker-compose.yaml
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml up -d
```

6. The first user and the login (an upgrade from Kenweave 0.2.0 or older).

This step is for an upgrade from Kenweave 0.2.0 or older. The step 3 shows the old tag. Kenweave 0.3.0 adds the users and the login. An install of Kenweave 0.2.0 or older has no users, and its web app used the key KENWEAVE_UI_KEY. The upgrade runs the migrations 0030 and 0031, and they make the first user, the web keys and the login. An install of Kenweave 0.3.0 or newer has the users already, and this step does not apply.

The migration makes the first user from the oldest key of the kind person with the role admin. The login is the name of that key in lower case. Without such a key the store makes the user owner. Each person key with the role member gets a user of its own, with the role member. The other keys belong to the admin user, also the keys of the bots. The user has no password.

Find the login name:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml run --rm -T store kenweave users list </dev/null
```

Expected: one line per user, with the login, the role, the state, the count of the keys, the person and the full name. The person column shows the person that the user is linked to, or `-` without a person, and the full name column shows the full name of the user, or `-`. The line of the first user shows the role admin.

Make the one-time link for the first user. Put the login in place of `<login>`:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml run --rm -T store kenweave users link <login> </dev/null
```

Expected: the path of the link, `/link/<token>`. The command prints the path only. The full link is `http://127.0.0.1:<port>/link/<token>`, with the port of the web app (8090 by default). The setting KENWEAVE_WEB_URL in `~/kenweave/.env` makes the command print the full link. The link works one time and ends after 24 hours. A new link ends the older open links. The store sends no mail.

After the upgrade, no one can log in to the web app yet. The first user has no password, and the login page refuses every password until the first user opens the one-time link, and the page sets the password. The one-time link is the way in.

Reach the web app before you open the link. Step 9 holds the tunnel, and the setting KENWEAVE_UI_ALLOWED_HOSTS in `~/kenweave/.env` serves a port other than 8090 (with the restart of the web app of step 9). Open the full link in the browser, and set the password of the first user. The link page logs the user in at once: after the password the browser holds the session, and the start page shows. The login page serves a later visit.

The key KENWEAVE_UI_KEY does nothing now. The upgrade found it at the start of the web app (step 5), and the web app wrote one notice in its log. The notice is in the log of the ui container, not of the store:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml logs ui
```

The notice reads: "KENWEAVE_UI_KEY does nothing now. The web app uses the login. Remove the line from .env.secrets." The older releases used the value of the setting as the token of the first person key, and the web app found that key at the start. The notice names the key, and it names no value. With the person key `main` of the example of step 7, the notice reads:

"The key 'main' was the key of the web app in an older release. Disable it unless a bot uses it."

The first person key belongs to the first user, and a bot of the install may use it. When no bot uses the key, disable it, with the name of the notice in place of `<name>`:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml run --rm -T store kenweave keys disable --name <name> </dev/null
```

The disabled key refuses every call, and `kenweave keys enable --name <name>` (in the store container, as the other key commands of this step) makes it active again.

The line can go from `~/kenweave/.env.secrets`. Remove it with the command below (the command prints nothing):

```
sed -i '/^KENWEAVE_UI_KEY=/d' ~/kenweave/.env.secrets
```

Check that the line is gone and that the mode of the file stays 600:

```
grep -c '^KENWEAVE_UI_KEY=' ~/kenweave/.env.secrets
stat -c '%a' ~/kenweave/.env.secrets
```

Expected: the grep prints `0` (the grep ends with a non-zero code when it finds no line, and that is correct here), and the stat prints `600`. Then start the web app again:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml up -d ui
```

The next start finds no setting, and the notice stays away. The command brings up the web app and its dependencies, and the sed changed `.env.secrets`, which each service of the normal install holds in its config, so the command recreates the web app, the store, and the db. The data and the sessions survive. The tunnel of the step 9 now shows the login page for a visitor without a session. The browser of the first user holds the session from the link already.

When the check fails: `users link` names a login that does not exist. Run `users list` again, and pick the login of the line with the role admin. The link page gives 404 when the link is used, ended or unknown: make a new link with `users link`.

7. Run the checks of the install steps 5, 6 and 8 (the sections "5. The store answers", "6. The web app answers" and "8. The store answers a tool call"). And list the keys:

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml run --rm -T store kenweave keys list </dev/null
```

Expected: the store answers. The old keys stay, and each user holds one new key: the key `web`. The migration 0031 made this hidden web key for each user, and a session acts through it. The page "My keys" shows no web key, and the command `keys list` shows it. The form of the list also changed: the third column shows the user of the key, and not the role. The role lives on the user now, and the command `users list` of step 6 shows it. For example, an install with the person key `main` and the two bot keys:

```
family-bot	write	main	agent	active	labels=family	default=family	person=-	fields=address,birthday,channels,gender,notes,properties,relations
network-bot	write	main	agent	active	labels=work	default=work	person=-	fields=address,birthday,channels,gender,notes,properties,relations
main	write	main	person	active	labels=family,work	default=family	person=-	fields=address,birthday,channels,gender,notes,properties,relations
web	write	main	person	active	labels=family,work	default=family	person=-	fields=address,birthday,channels,gender,notes,properties,relations
```

The columns are the name, the access, the user, the kind, the state, the labels, the default label, the person and the field groups. The count of the step 2 must show the same numbers as before (the end of this step).

An upgrade that changes the tools needs a restart and a new session for every agent that uses the store. The release notes of the new tag say so (the step 1).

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

8. Going back (the normal install): the migrations go forward only. To go back, put the old Compose file back, remove the database volume, restore the dump into the empty database, and start the stack. First pick the dump, before anything changes. The `down -v` below removes the database volume, so the dump must exist before it runs. The command takes the newest dump:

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

An install with an existing Postgres has no volume of its own. The command is correct for both installs. It removes the containers, and it removes the volume only when the install made one.

2. Check that the stack is down, while the Compose file still exists (the step 4 deletes it):

```
docker compose -p kenweave -f ~/kenweave/docker-compose.yaml ps
```

Expected: no container.

3. Undo the changes on the host Postgres. This step is only for an install with an existing Postgres (the section "Use an existing Postgres on this machine"). A normal install needs nothing on the host, because its database is in the volume that the step 1 removed. An install with an existing Postgres changed the host in the steps 1 and 3 of that section. This step undoes those changes. The step 4 deletes the install folder. The folder holds the line `KENWEAVE_SUBNET` of `~/kenweave/.env`. So read the subnet and the port of the cluster before the step 4:

```
grep -m 1 '^KENWEAVE_SUBNET=' ~/kenweave/.env
sudo pg_lsclusters
```

Expected: the first command shows the line `KENWEAVE_SUBNET=<subnet>`. The second shows the line of the cluster 18, with the port in the second column and the state `online` in the third column. Note the port. The commands below take it as `<port>`.

Drop the database and the role of the step 1 of that section. The role owns the database, so the database goes first:

```
sudo -u postgres psql -p <port> -c 'DROP DATABASE kenweave;'
sudo -u postgres psql -p <port> -c 'DROP ROLE kenweave;'
```

Expected: no error. The two checks below print `0`:

```
sudo -u postgres psql -p <port> -Atc "SELECT count(*) FROM pg_database WHERE datname = 'kenweave'"
sudo -u postgres psql -p <port> -Atc "SELECT count(*) FROM pg_roles WHERE rolname = 'kenweave'"
```

Remove the line of `pg_hba.conf` of the step 3 of that section, for the subnet of the install. The command reads the subnet from the line `KENWEAVE_SUBNET` of `~/kenweave/.env`, and it removes the line that the step 3 wrote. It stops without a write when the subnet is empty or the line is not in the file (a non-zero exit code means the chain stopped before the write). The `tee` keeps the mode 640 and the owner `postgres` of the file:

```
SUBNET=$(grep -m 1 '^KENWEAVE_SUBNET=' ~/kenweave/.env | cut -d= -f2) && [ -n "$SUBNET" ] && LINE="host    kenweave    kenweave    $SUBNET    scram-sha-256" && sudo grep -q -F "$LINE" /etc/postgresql/18/main/pg_hba.conf && sudo grep -v -F -x "$LINE" /etc/postgresql/18/main/pg_hba.conf > /tmp/kw-pg-hba.$$ && sudo tee /etc/postgresql/18/main/pg_hba.conf < /tmp/kw-pg-hba.$$ > /dev/null && rm /tmp/kw-pg-hba.$$ && ! sudo grep -q -F "$LINE" /etc/postgresql/18/main/pg_hba.conf && echo gone
```

Expected: `gone`. A non-zero exit code without the output means the chain stopped before the write, and the file holds no such line.

Remove the file of `listen_addresses` of the step 3 of that section. The step 3 wrote it to `/etc/postgresql/18/main/conf.d/kenweave.conf`:

```
sudo rm /etc/postgresql/18/main/conf.d/kenweave.conf
```

Expected: no error. The check below prints `gone`:

```
test ! -e /etc/postgresql/18/main/conf.d/kenweave.conf && echo gone
```

Restart the cluster, as the step 3 of that section did. The service name holds the version and the cluster name of `pg_lsclusters`, as that step explains (for the line `18/main`):

```
sudo systemctl restart postgresql@18-main
```

Expected: no error. The cluster is `active`, and the SHOW below prints the value of `postgresql.conf` without the address of the Docker network (for a clean Debian install, `localhost`):

```
sudo systemctl is-active postgresql@18-main
sudo -u postgres psql -p <port> -Atc 'SHOW listen_addresses'
```

4. Remove the install folder:

```
rm -rf ~/kenweave
```

An agent may need the OK of its user for the `rm` of the folder. Without the OK, move the folder instead:

```
mv ~/kenweave ~/kenweave-old-$(date +%Y%m%d-%H%M%S)
```

The script then accepts a new install, because the `down -v` of the step 1 removed the containers and the volume, and the folder is gone. The user removes the old folder later.

5. Check that no container of the install remains:

```
docker ps -a --filter name=kenweave
```

Expected: no container. The script refuses a folder that is not empty, so a new install needs the removal (or the move) of the folder.
