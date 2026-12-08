# Kenweave

**The scoped people graph for AI agents. Private by default, one fact once, different rights per bot.**

Kenweave is a people store for AI agents. It holds the people, the places, the projects, the events and the notes of a household as one graph. It serves the graph to the agents over the Model Context Protocol (MCP). Each agent works with its own API key and its own scope. The agent sees only what the scope allows, and no answer exposes a person or an entity that the key cannot see.

## What the code has

* **Scoped agents.** The permissions map to the bot through its API key, not to a human user. Keys hold labels, field groups and note audiences. One graph serves a family bot, a work bot and a travel bot with different rights.
* **One fact once.** The store holds one record per person. It keeps the reverse of each relation. If A is the parent of B, B is a child of A. It derives the family ties, for example the grandparents of a person.
* **MCP tools.** A tool for each operation: the search, the reads, the writes, the notes and the merge. The server runs over HTTP or stdio.
* **The key and the header.** The client sends the key in the header `X-Kenweave-Key`. The store reads only that header. It does not read the `Authorization` header.
* **The limit of the free core.** The free core holds up to 5 active agent keys. A person key and a disabled key do not count. A license key sets its own number of agent keys.
* **The vCard import.** The web app imports a `.vcf` file, with a preview before the store writes.
* **The export for an access request.** The command `kenweave people export` gives the file of one person, as JSON, for a request under the data protection law. The file holds only what the key can see.
* **The web app.** A local operator app on Starlette and Jinja. It holds the records, the keys, the labels, the vCard import, the merge decisions and the GDPR steps.
* **The GDPR steps.** Forget a person (a placeholder keeps the shape of the graph), the notice, the review due list and the erasure request.
* **The audit log.** The store logs every write: the tool, the key of the bot and the old and new values.
* **The install.** The command `kenweave` starts the server and holds the admin commands: `kenweave --transport http`, `kenweave init`, `kenweave keys`. Docker Compose starts the store and PostgreSQL with one file, and `install.sh` does the first install.

## Planned features

The code does not have these yet. The [roadmap](ROADMAP.md) lists them in two groups, the free core and the paid version, with no dates:

* The OAuth 2.1 server with the passkey login.
* The read log of the agents, for 90 days.
* The vCard export of one person or of a label.
* The full JSON export of the store.
* The users, the shared spaces and the hosted service.

To install Kenweave, follow the [install guide](docs/install.md). The guide is for a person and for an agent. The [tool list](docs/mcp-tools.md) describes each MCP tool.

## Links

* [Kenweave](https://kenweave.com) — the site.
* [Licensing](https://kenweave.com/licensing.html) — the free core and the paid version.
* [Roadmap](ROADMAP.md) — the planned features.
* [Contributing](CONTRIBUTING.md) — how to send a change, with the DCO sign-off.
* [Security](SECURITY.md) — how to report a problem, and what must stay on the server.

## License

Apache-2.0. See [LICENSE](LICENSE).
