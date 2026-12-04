# Security

## Report a problem

Do not report a security problem in a public issue.

Report it with the private report form of GitHub:

1. Open the [Security tab](https://github.com/kenweave/kenweave/security) of this repo.
2. Select "Report a vulnerability".
3. Write what you found, the version, and the steps that show the problem.

Only the maintainers see the report. We answer the report and tell you what we will do. When we release the fix, we publish an advisory. We name you in it, if you want.

## Supported versions

We fix security problems in the latest release only.

## How the store protects the data

Read this before you install the store. Some parts must stay on the server.

- **The MCP server.** Each request needs a valid key in the header `X-Kenweave-Key`. The store keeps only a SHA-256 hash of each key. A key sees only the labels and the field groups of its scope. The server listens on `127.0.0.1:8000`. If an agent connects over a network, put a reverse proxy with TLS in front of it. Never send a key over plain HTTP.
- **The web app has no login.** It acts with the key in the setting `KENWEAVE_UI_KEY`. Each person or process that can open a connection to its port gets the rights of that key. The app listens on `127.0.0.1:8090`. Open it through an SSH tunnel, as the install guide says.
- **Do not put the web app behind a reverse proxy.** The setting `KENWEAVE_UI_ALLOWED_HOSTS` changes the host check, but it adds no login. With a proxy, each person who reaches the proxy reads all data that the key of the app can see.
- **The browser checks of the web app.** The app checks the `Host` header on each request. It checks the `Origin` header and a CSRF token on each form. These checks stop a web page in the same browser from using the SSH tunnel. They do not replace a login.
- **The secrets of the install.** `kenweave init` writes the database password and the key of the web app into the file `.env` of the install folder. The file has mode 600. Keep this file on the server.

## Out of scope

- A problem that needs access to the server, the database or the file `.env`.
- A web app that is reachable from a network, against the guide.
