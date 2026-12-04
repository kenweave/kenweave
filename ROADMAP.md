# Roadmap

The planned features of Kenweave, in two groups: the free core and the paid version. The free core stays under the Apache-2.0 license. The paid version sits in the folder `ee/` under the commercial license. Each item says what it does. This file has no dates.

## The free core

* **The OAuth 2.1 server with the passkey login.** The store runs its own OAuth 2.1 server. A person signs in with a passkey, and the MCP client gets a token instead of a static key.
* **The read log.** The store logs which agent read which value, and it keeps the log for 90 days.
* **The full JSON export.** A file with the whole store, as JSON. The code has the vCard export and the export for an access request.

## The paid version

* **The audit summary.** The code has the audit summary. It sits in the paid code and needs a license key.
* **More users and agent keys.** A license key sets its own number of agent keys. The users and the shared spaces come with the multi-user design: the member roles, the share proposals and the per-user provenance.
* **The admin portals.** The family admin app, the system admin app and a self-serve invite page.
* **Enterprise governance.** The long-retention audit log, external SSO and per-space client encryption.
* **The managed cloud.** Hosted plans, automated backups, point-in-time recovery and support.
