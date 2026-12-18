# Kenweave

The scoped people graph for AI agents. Private by default. One fact once. Different rights per bot.

Kenweave is a people store for AI agents. It holds the people, the places, the projects, the events and the notes of a household as one graph. It serves the graph to the agents over the Model Context Protocol (MCP).

## How it works

Each agent works with its own API key. The key carries the rights of the agent. The store checks the rights on every call. The agent sees only what the key allows. No answer exposes a person the key cannot see.

## What the code has

- A graph of people, places, projects and events, with one record per person.
- Reverse relations and derived family relations, for example the grandparents of a person.
- MCP tools for the search, the reads and the writes. The server runs over HTTP or stdio.
- An API key per agent. The client sends the key in the header X-Kenweave-Key. The store does not read the Authorization header.
- Field-level scopes, labels, note audiences and the leak rule.
- A vCard import in the web app, with a preview before the store writes.
- An export of one person, as JSON, for an access request.
- A web app for the operator of the store.
- The GDPR steps: forget a person, the notice, the review due list and the erasure request.
- A log of every write. The log holds the tool, the key of the bot and the old and new values.
- The install with Docker Compose and the kenweave command.

## The limit of the free core

The free core holds up to 5 active agent keys. A person key and a disabled key do not count. A license key sets its own number of agent keys.

## Planned features

The plan has no dates. Planned in the free core: the OAuth 2.1 server with the passkey login, the read log for 90 days and the vCard export.
The plan also holds the full JSON export as planned in the free core.
The plan marks the hosted service as planned in the paid version. The paid version holds more users, shared labels and the audit log. See the licensing page.

## Links

- Licensing: https://kenweave.com/licensing.html
- Roadmap: https://github.com/kenweave/kenweave/blob/main/ROADMAP.md
