# Kenweave licensing

Kenweave uses an open-core model. The free core is under the Apache-2.0 license. The paid version goes to the folder ee/, under the commercial license that comes with it.

## The free core

The free core runs on your own server. It holds:

- The full graph and the MCP tools.
- The scopes: the labels, the field groups, the note audiences and the leak rule.
- Static API keys. The client sends the key in the header X-Kenweave-Key. The store does not read the Authorization header.
- The GDPR steps: forget a person and the export for an access request.
- The vCard import in the web app.
- A log of every write.

Planned in the free core: the OAuth 2.1 server with the passkey login, the read log for 90 days and the vCard export.
The plan also holds the full JSON export as planned in the free core.

## The limit of the free core

The free core holds up to 5 active agent keys. A person key and a disabled key do not count. A license key sets its own number of agent keys.

## The paid version

The paid version goes to the folder ee/, under the commercial license that comes with it. It needs a license key. The license key is a signed token. It holds the number of agent keys, the number of users and the end date. The check needs no network.

The paid version holds three features: more users, shared labels and the audit log. Read about each paid feature on the [features page](https://kenweave.com/features.html).

Planned in the paid version, with no dates: the admin portals and the managed cloud.
Also planned: the long-retention audit log, external SSO and per-space client encryption.

## Data ownership

Your graph belongs to you. The plan holds the vCard export and the full JSON export as planned. When you run the store on your own server, your data stays on your server. You are the data controller of your store.
