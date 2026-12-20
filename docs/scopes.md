# Scopes

All agents use the same store, but each agent sees a different part of it. A scope sets what one agent can see and do.

Example: the family bot sees the family label with all fields. A people bot sees all people except the family, and only their names.

## What a scope sets

A scope belongs to one key. It sets:

- **People.** Which labels, or which people, the agent can see.
- **Fields.** Which fields the agent can see for those people. For example, only names, or also the address and the phone number.
- **Access.** Read only, or read and write.
- **Default label.** A key with write access has one default label. See [New entities](#new-entities).
- **Role.** The role of the user of the key: `admin` or `member` (the multi-user plan, step 1). A key of the kind `agent` always gets the role `member`, whatever the role of its user is.

The optional field groups are `gender`, `birthday`, `channels`, `address`, `properties`, `relations` and `notes`. The ID and the name are always visible. A tool that needs a group that the key cannot read returns the error `forbidden_field`, or leaves the part out (see [mcp-tools.md](mcp-tools.md#phase-0-tool-schemas)). The group `birthday` also covers the death: the field `died` and the flag `deceased` (decision of 2026-11-27). A key without the group does not see them, and `properties` does not show `died` either. Without the group `gender`, the tools use neutral words for relations, so that a word does not leak the gender.

The data of children can get a stricter scope. This also applies to the children of other families, for example from the daycare.

Field-level scopes are part of the free core. The first users (the bots of the first install) need them from day one.

## The leak rule for derived relations

A derived relation walks through other people. Example: a grandparent is the parent of a parent. If the agent cannot see the middle person, the result can still tell the agent something about that person.

Example:

1. The scope of a bot includes A and C, but not B.
2. B is the parent of A, and C is the parent of B.
3. The bot calls `related(A, "grandparent")`.

If the store returns C, the bot learns that A has a parent outside its scope, and that this parent is a child of C.

**The rule:** a derived relation uses only paths where each entity on the path is inside the scope. In the example, the store returns no grandparent.

This rule can hide true facts from an agent. That is the correct result: the scope is the limit of what the agent knows.

A half-sibling needs one shared parent, and each of the two needs a parent that the other does not have. The store counts only the parents that are inside the scope. If a parent is hidden, the store shows no half-sibling. It does not turn a full sibling into a half-sibling.

The tools that write a relation need the field group `relations`, because a write can return an existing relation.

The household hint of `how_related` and the relations on the household page follow the same rule. The hint needs a visible household, a visible housemate and a visible relation of the housemate. The page shows a relation only if both members are visible and the relation does not go through a hidden person. A member with only a hidden relation shows in the list "Members without a relation to another member". So it looks the same as a member with no relation at all.

The overlap of `get_place` (the input `person_id`) follows the same rule. A hidden person or place gives `not_found`, the same as an unknown ID. The list holds only visible members. A hidden member is absent from the list, and the list has no count, so it gives no sign of a hidden member. The date of `related` and `how_related` changes which links are active, not which links are visible. The edge queries join the visible set on both ends, as the current answers do.

The same rule applies to:

- `find_person` with a relation in the query.
- `export_vcard`: the export writes only fields and people inside the scope.

## Projects

A project is visible only through its labels, as a place is. The `vis` CTE in `scope.py` handles the type with no change.

- The member list of `get_project` and the search of `find_person` with `at` hold only visible members. A hidden member is absent from the list, and the list has no count, so it gives no sign of a hidden member (the leak rule above).
- The `member_of` link of a person to a project appears in the `relations` of `get_person` only if the key sees the person and the project.
- A note that links a project follows the note rule below. The key must see the project to read the note.
- A project ID that the key does not see gives `not_found` in the three project tools, the same as an unknown ID. The duplicate-name check of `set_project` counts only visible projects. The answer is the same with and without a hidden project.
- A key that holds a label of a project but not the field group `properties` sees the name, the description and the status. The `links` are absent from `find_project` and `get_project`.

Added on 2026-11-24, decided in [network-plan.md](plans/done/network-plan.md).

## Notes

A note is visible to an agent only if the agent holds one of the labels of the note. The agent must also see each entity that the note links to. If one linked entity is outside the scope, the store hides the full note.

The reason: the exact text of a note can name the hidden person. A note without the hidden link still leaks the text.

The label of a note is its audience. It limits which keys read the note. It does not limit which people in a chat hear the answer.

A note with no links follows its own label. The key that made it, and each key with the same label, can see it.

This rule can hide useful notes from an agent with a narrow scope. That is the correct result.

The links say what a note is about. The label says who reads it. `add_note` takes an optional `audience`, the name of a label the key holds. The web app chooses the audience when a person makes a note, and a person changes it later on the note (see [mcp-tools.md](mcp-tools.md#add_note)). Done on 2026-11-23, decided on 2026-11-20 (see [roadmap.md](roadmap.md#audiences-for-notes-done)).

A follow-up is a note with a due date (v0.40.0, the follow-up plan). The rule of the note applies to the follow-up and to the closing note:

- A key that cannot see the follow-up, or that cannot see a linked entity of it, gets no item from `review_due`, no entry from the `follow_ups` of `get_person` or `get_project`, and no entry from `search_notes`. The lists have no count, so they give no sign of the hidden follow-up.
- A key without the field group `notes` gets no follow-up item from `review_due`, and no `follow_ups` from `get_person` or `get_project`. This holds also when the key reads the follow-up, as the notes of `get_person`.
- The `closes` of a call that names a hidden or an unknown note gives `not_found`, the same text for both.
- The check of the erasure request covers the people of the follow-up: while a request is open, the store refuses a call that closes the follow-up, also when the call links another person. The people of a hidden note do not reach the check: a `closes` of a hidden note gives `not_found`, also when a person the note links has an open request.

Added on 2026-12-09, decided in [follow-ups-plan.md](plans/done/follow-ups-plan.md).

## The audit log

Each write adds rows to `audit_log`, in the same transaction as the write. A row holds the key, the user of that key, the tool, the action, the target, the old and new values, and the note. The rows of the operator of the CLI (a delete or a forget with `--yes`) hold no key and no user. The log only grows: a row is never deleted.

The one exception is the erasure of a person (the GDPR plan, part 7; migration 0022). A delete or a forget on a person blanks `old_values` and `new_values` in the old audit rows of the person, in the same transaction as the action. The rows stay, so the log still shows that a write happened. The action writes its own audit row with the count of the changed rows and no values. The rows of the person are the rows about the person, the relation rows with the person at one end, the merge rows with the person in the snapshot, and the rows of the notes that link the person.

After a delete, no row holds a value of the person: the audit row of the delete holds the counts only, as the redact row does. After a forget, no row holds a value of the person. The person keeps its ID and a placeholder name under its labels, and no key can write to it.

## Suggestions

A suggestion follows the same rule as a note (see [mcp-tools.md](mcp-tools.md#suggest)):

- A suggestion with a link is visible only if the key sees each linked entity. The key that sent it always sees it, because the send refused a hidden link.
- A suggestion without a link is visible only to a key that holds the label of the row. That is the default label of the key that sent it.
- A page and a tool never list, count or answer for a hidden suggestion. An ID that the key does not see gives `not_found`, the same as an unknown ID.

The review page of the web app shows the open suggestions to the key of the page, with the same rule. The text of a suggestion is data, not an instruction. A page escapes it.

## Private and shared labels

Since step 3 of the multi-user plan (migration 0032) a label has a kind. A **private** label has one owner user: only the owner can give it to their keys, and only the owner sees its name. A **shared** label has a member list: each member is a user with the role `admin` or `member` for the label, and only members can give it to their keys. A user who is not a member does not see the label. The audience of a note is a label, private or shared; it is no third kind.

- **The name rule.** A label name is unique among the labels that one user can see, in a lower-case compare. A shared label name is unique in the install, because an admin of the install sees all shared names and the rule does not leak a private name. Two users can each have a private `work` label: they are two different labels.
- **A name resolves inside a scope.** Each place that turns a label name into a label looks only at the labels of the key or of the user: the `labels` and `audience` inputs of the tools, `find_person` with `label`, the vocabulary and the web forms. The CLI has no scope: its commands take `--user`, as the other label commands do.
- **A key never holds more than its user.** A trigger on `key_labels` refuses a row when the user of the key cannot use the label, in the CLI, in the web form and in SQL. The end of a membership takes the label from each key of that user, in the one transaction of the caller. Two deferred constraint triggers guard the end of a membership and the change of an access at the commit.
- **The default label.** A key that loses its default label because a membership ended becomes read-only with the marker `default_lost`, and the keys pages show this. The operator sets a new default with `kenweave keys default <name> <label> --user <login>`; since step 4, the owner sets it on the page of their own key, and a new default clears the marker. The web key of a user picks the oldest private label of the user as the new default; it never picks a shared label by itself, and without a private label it becomes read-only with the marker. The web key gets write access with the first label of the user (change 3 of the build plan).
- **The invites.** A user joins a shared label through an invite that the user accepts; the invite gives no access. An invite never shows a name clash to the inviter: the accept of a user who holds a private label with the same name fails, with the message to the invited user only, and it works after the rename.
- **A delete of a shared record.** A delete by a user takes away only the labels that the user can use. The store deletes the record only when no label stays, so a delete by a member never deletes a record that another user keeps in a private label. The answer to the user is the same in both cases. The notes that link the record follow the rule: a note with only the removable labels goes with the delete, through the delete path of a note; a note with other labels loses only those labels. The relations stay.
- **A merge.** The staying record gets only the labels of the merged record that the key holds. A merge where the merged record has other labels is refused with the same answer as a hidden record, until a later plan proposes more (plan line 117).

Since step 5 of the multi-user plan (2026-12-17) a user administers a shared label. Each action works on the web page and in the CLI, and the CLI stays complete. The guards live in the code. Each guard locks the active memberships of the label with a row lock. This stops two requests at the same time from leaving a label without an admin.

- **The share and the make.** Each user shares a private label or makes a shared label. The page My shared labels holds two forms. "Share a label" picks a private label of the user, and it hides when the user has none. "Make a shared label" takes a name and makes a new private label in one transaction. The CLI keeps `labels share` and `labels add --shared`. A clash of a shared name gives a neutral error. It names no other user and does not say "shared".
- **The role of a member.** An admin of the label changes the role of a member with `labels role`. The label keeps one admin. The store refuses an end or a role change that would leave the label without an active admin. This holds for any caller, on the web and in the CLI. The owner keeps the admin role, and a role change on the owner is refused. An admin of the install changes a role with the CLI only.
- **The owner role.** The owner gives the owner role to another admin of the label with `labels owner`. An admin of the install does it too, on the page All shared labels. The old owner keeps the membership. The target must be an active admin member. The owner rights need an active membership: an owner who left keeps no right on the pages, and the admin of the install keeps both forms (the review of PR 181).
- **The end of a membership.** An admin of the label ends a member only. An active owner and an admin of the install end any membership (an owner who left keeps no right). The member ends themself. The last admin cannot end themself, and no caller ends the last admin.
- **The policy of a shared label.** An admin of the label sets and clears the policy on the page My shared labels. The CLI `policy set` and `policy clear` stay for the operator.
- **The change back to private.** An admin of the install changes a shared label back to private with `labels private`. This works only when the label has one member and that member is the owner. The owner keeps the label and every key holds it. The change revokes the open invites of the label in the same transaction, and an accept of an old invite gives the answer of an invite that is not open (the review of PR 181).
- **The invite by an admin of the install who is not a member.** Such an admin invites with the CLI only (`labels invite`). An unknown login and a disabled login give the same error. The page shows a typed login, and no list of the users.
- **The menus and the banner.** The item My shared labels shows for each user with the paid pages, also without a membership. The page shows the memberships and the invites of the user only, also for an admin of the install. The page All shared labels shows all shared labels. A user with open invites sees a banner on each page, except My shared labels. A login without `next` goes to My shared labels when the user has an open invite.

## The label scheme

A key must not learn about a label outside its scope through the vocabulary. A label is an access rule, and its name and its definition can be sensitive.

- The tool `vocabulary_list` and the vocabulary page list the word lists of the store, the schemes. A key sees a term of the scheme `label` only if it holds the label that the term names.
- The code of a label term is the name of a label entity. A term that names no label entity stays hidden from every key.
- A key with no labels sees the scheme `label` and zero terms of it.
- The list and the count hold no term that the key does not see. The tool and the web page use the same filter.

The other schemes (`place_category`, `role`, `relation_predicate`, `relation_qualifier` and `suggestion_type`) stay readable for every key. Their words appear in the tool descriptions and the answers already, and they name no person.

## New entities

A bot can make a new person, place or event, for example with `add_note`. Often the new person has no name yet, for example "the father from the daycare".

The store gives each new entity the default label of the key that made it. The bot that made the entity can then see it. Each other scope with that label can also see it. A user can change the label later.

The web app and the vCard import let the user choose the labels of a new person or household. The chosen labels replace the default label. Each one must be a label of the key. If the user chooses no label, the default label applies (decision of 2026-11-17, after a test with friends that got the label "family").

## Writes outside the scope

A bot can want to write about an entity that it cannot see. Example: the family bot learns that Dana is the parent of a child that only the cos bot can see.

The bot cannot give the ID of that child, because it cannot see the child. So the write becomes a proposal:

1. The bot calls the write tool with the entities that it can see, and a text description of the other entity. Example: "the child of Dana at the daycare".
2. The store keeps the write as a pending proposal. It does not change the graph.
3. The store answers that the proposal waits for approval. It gives the same answer if no matching entity exists. The bot does not learn if the hidden entity exists.
4. A key with enough scope resolves the proposal with `resolve_proposal`. It approves or rejects it. On approval, it selects the entity that matches the description.
5. The store applies the write and logs the approval in the audit table, with a link to the proposal.

A write where all entities are inside the scope goes into the graph at once. It does not need approval.

The pending proposals use the same table, the same statuses and the same review page as the suggestions of the feedback flow (see [mcp-tools.md](mcp-tools.md#suggest)). A proposal is a row of `proposals` with the kind `write`, `change` or `share`. When the feature comes, it adds behavior to the existing service functions, not a new table (see [docs/plans/done/feedback-plan.md](plans/done/feedback-plan.md), section 9).

### Who can see and resolve a proposal

A key can see a proposal with `list_proposals` only if all of these are true:

- The key has write access.
- The scope of the key includes each entity that the proposal names.

Otherwise the proposal itself leaks data about the people that it names.

To approve, the key must also see the entity that it selects. The store refuses an approval that selects an entity outside the scope of the key.

### The approval channel is outside the store

The store keeps the proposals and gives the two tools. It does not decide who calls them, or when. The install decides. Examples:

- **Forward by the user.** The family bot tells the user that it cannot see the person. The user forwards the message in Telegram to the cos bot, which has the scope. The cos bot resolves the proposal.
- **Bot to bot.** The family bot sends the proposal ID to the cos bot. The cos bot resolves it, or asks the user if it is not sure.
- **Chief of Staff.** A bot with a wide scope checks the open proposals and resolves them.
- **Web UI.** A later web UI calls the same functions.

A bot with enough scope can also write the data directly with the normal tools. The proposal then stays open until a key rejects it.

The store has no separate approval channel and no CLI for approvals.

## Keys and authentication

The store authenticates each request with its own API key. Each key belongs to one user and maps to one scope. The role of the scope comes from the user of the key (the multi-user plan, step 1, migration 0030). The keys of an inactive user fail to authenticate. The client sends the key in the header `X-Kenweave-Key`. The store ignores the `Authorization` header, unless the setting `KENWEAVE_MCP_BEARER` is on (step 6 of the multi-user plan). With the setting on, the store reads the key from `Authorization: Bearer <key>` or from `X-Kenweave-Key`, and a request with both headers gets the one `401` (see [Install behind a gateway](#install-behind-a-gateway-litellm) for the reason the setting stays off behind a gateway). A missing, unknown, disabled and wrong-form key give the one `401` text, which names both headers and no value (the leak rule). The setting `KENWEAVE_MCP_HOSTS` lists the host names of the MCP server: with a value, the server refuses a wrong `Host` (`421`) and a wrong `Origin` (`403`), and it accepts a request without `Origin`. `/health` stays open. The store refuses to start with the Bearer setting on and the hosts setting empty. The store does not depend on a gateway. Any MCP client can connect to it directly with a key. The web app does not use a key: it uses the login and the session cookie (step 2, see below).

### Make and manage keys

The operator makes keys with the command `kenweave keys add`. The command prints the key one time and keeps only the SHA-256 hash. `keys list` shows the keys without the key text. `keys disable` stops a key. `keys grant` adds labels to a key. `labels add` makes a label. `labels rename` gives a label a new name and keeps its people and keys (see [add-a-label.md](howtos/add-a-label.md#rename-a-label)). The commands have no scope and write no audit rows, because the operator has access to the database anyway. The one exception is `keys person`, which writes an audit row for the change, as `channels fix --apply` does. The operator manages the users with the command group `kenweave users`: `add`, `list`, `role`, `person`, `link`, `disable` and `enable` (the multi-user plan, steps 1 and 2). The store keeps one active admin: it refuses the disable and the demotion of the last active admin, and the error names the fix. See the "Install on a server" section in the [README](../README.md).

Since step 4 of the multi-user plan, each user manages their own keys on the page "My keys" (`/keys`), in the user menu of every logged-in user (the menus build of 2026-12-16). The page needs the session only: no role, no `KENWEAVE_UI_ADMIN_WRITES` and no write access of the web key. The user makes a key of the kind `agent` with a name, the labels they can use, the field groups, read or write and a default label; the form asks the password again, and a wrong answer counts toward the lock of step 2, like a wrong current password on the password form. The page shows the key value one time and gives an example of the MCP client settings, with the header `X-Kenweave-Key`, `"type": "http"` and the URL of the setting `KENWEAVE_MCP_URL`, or a placeholder with the name of the setting. With the setting `KENWEAVE_MCP_BEARER` on, the example shows a second block with `Authorization: Bearer` (step 6); the client sends one key in one header only, because the store refuses a request with both. The user also changes the labels, the field groups, the access and the default label, sets the person, and enables and disables the own key; the web key shows as a read-only card. The user also gives a key a new value, the action "New value" and the CLI `keys rotate`: the store replaces the hash, the old value fails at once, and the name, the labels, the default label, the field groups, the person and the requester key stay. The page shows the new value one time, with the example of the client settings. A disable by an admin of the install marks the key: the owner cannot enable a marked key, and the page tells the owner to make a new value or to ask an admin. A new value clears the mark, and the key stays disabled until the owner enables it. The CLI command `keys options` changes the access and the field groups of a key, as the form on the page does. The CLI command `keys rotate --name <key> [--user <login>]` gives a key a new value and prints it one time. The CLI runs as the operator, the admin of the install: `keys disable` marks the key and `keys enable` clears the mark. A disabled key fails at once. The limit of active agent keys holds for the whole install, and the error of the page names no key and no user. Each change on the page writes an audit row, with the user of the session. The person keys stay with the CLI, and the kind and the requester key stay with an admin of the install.

An admin of the install sees the keys of the other users on the page "All keys" (`/admin/keys`, in the Settings menu; the list moved there from the page `/keys` in the menus build of 2026-12-16), with the name, the user, the kind and the state only: no labels, no default label and no field groups, because a label name can be a private name of that user. The page `/keys` shows the own keys only, also for an admin of the install. The web keys show as rows with the state only and no button. The admin disables and enables a key of another user, and changes its kind and the requester key, on the restricted page of the key; the admin routes find the key by its ID, because a key name is unique for each user only, and an unknown ID and an ID of a web key give the same answer. The disable marks the key, for example after a leak: the owner cannot enable a marked key. The enable clears the mark and holds the limit of agent keys. The admin page shows a warning when the key got no new value after the disable: the old value works again. A key name of another user gives, on the GET, the answer of a key that does not exist, and on the POST, the error of an unknown name; both are the same as for a key that does not exist.

The menus build of 2026-12-16 put the user pages and the settings pages into two menus in the header: the user menu (the login name as the trigger) holds My keys, My labels, My shared labels, Help, Change password and Log out; the Settings menu (an admin of the install only) holds General (`/admin/general`), All shared labels (`/admin/labels/shared`), All keys (`/admin/keys`) and Audit log. Step 1 of the help plan (2026-12-17) made the menu always show. The item General is a core item, and before that the menu hid when it held no items. The page General is for the role admin. A member gets the 403 of the other admin pages. The page shows no data of the store. The page `/admin` is gone. The page My labels (`/labels`) belongs to every user: its rows are bound to the scope, a label that the key does not hold gives `not_found`, and the form "Make a label" and the policy pages stay for an admin of the install. The page All shared labels shows every shared label with its owner, its members and its open invites; private labels never show. The item names and the style changed on 2026-12-17: each page item of the user menu starts with "My", each page item of the Settings menu starts with "All", and an action is a verb, for example "Change password". The title of each page is the same as its menu item. The item of the current page is bold and holds `aria-current="page"`; `/labels/shared` marks "My shared labels" and not "My labels", and a label page `/labels/<id>` marks "My labels". Step 1 of the help plan (2026-12-18) adds the item Help to the user menu, and it marks `/help` and `/help/<name>`. The item is the one page item that does not start with "My": it holds the task guides of the install. The page `/help` lists the guides, and `/help/<name>` shows one guide; both are for each user with a session and hold no data of the store. A guide of a paid feature shows only when the install has the feature (step 3 of the help plan builds the first one). The page card shows at the right of the pages of step 1 and below the page heading on a narrow screen: it holds the role and the flags of the page only, so it adds no data (the leak rule), and the setting `page_card` of the page General hides it.

A key has the kind `person` or `agent` (the key-kind plan, parts 1 and 2). The kind says who uses the key: a person holds their own key, and an agent (a bot) acts for a person. The default of a new key is `agent`, because a person key is the exception. Each key belongs to one user, and the role lives on the user (the multi-user plan, step 1): the scope of a key takes the role of its user, but a key of the kind `agent` always gets the role `member`, so a bot never opens the admin pages. The old rule "an agent key never gets the role `admin`" lives in the scope now; the database keeps the check `keys_agent_never_admin` as the backstop. The CLI changes the role of a user with `users role`, and `keys role` is gone. `keys add` takes the options `--kind` and `--user`, and `keys list` shows the user and the kind in their own columns. The keys page of step 4 shows the kind of each own key; the page All keys shows the user and the kind of the keys of the other users. The audit log splits the lines by the kind of the key.

A key can hold a person, an optional person record. For a key of the kind `person`, it is the person who holds the key. For a key of the kind `agent`, it is the owner, the person for whom the bot acts by default. The CLI sets it with `keys person <key> <person id>` and clears it with `--clear`. The owner sets it on the page of their own key (step 4), with only the persons the user can see; a hidden or forged person ID gives the one error of an unknown person, so the page cannot tell a hidden person from an unknown one. Each change writes an audit row. The field is not secret, but the keys page shows the name of the person only to a key that sees the person; for the other keys it says that a person is set, and the page of the key offers the keep option.

A key can hold a public key, the Ed25519 public key of the bot that uses it (the key-kind plan, part 3). The CLI sets it with `keys requester-key <key> <public key>` and clears it without a value. An admin of the install sets it on the restricted admin page of the key (step 4), which finds the key by its ID; the owner does not touch it. Each change writes an audit row. The store keeps only the public key, so it can never sign for a bot. The public key verifies the proof that the gateway signs on the `requester` input of a call, so a strict audit knows who asked (see [mcp-tools.md](mcp-tools.md#review-tool-schemas-the-key-kind-plan-part-4)). The audit page and the CLI show the requester of a call, with the name of the person only to a key that sees the person.

The web app uses the login (the multi-user plan, step 2). Each user holds one hidden web key: the flag `is_web_key`, the kind `person`, a random hash that nobody can send, and the store manages it. A session maps to one user, and the scope comes from the web key of that user and the role of that user. `authenticate` never returns the web key, so the MCP path never sees it. Each label that a user makes goes to the web key of that user in the same transaction; a grant by hand, an enable and a disable of a web key stay refused. The writes of a session follow the scope rules and write audit rows like the writes of an agent, with the user and the web key.

The admin pages of the web app run without a scope, as the operator view, and only for a session of a user with the role admin and the writes turned on. They never show a key value or its hash.

### Install behind a gateway (LiteLLM)

In this install, bots reach MCP servers only through the LiteLLM gateway. LiteLLM holds the key of the bot and calls the MCP server itself. So the store cannot see which bot calls.

The install therefore registers the store in LiteLLM one time for each bot:

| LiteLLM MCP server | Store key | LiteLLM team |
|---|---|---|
| `people_family_bot` | the store key of the family bot | the family bot |
| `people_cos_bot` | the store key of the cos bot | the cos bot |

Each entry sends its own store key to the store. The `object_permission` of each LiteLLM team lists only its own entry.

Each entry sets the key with `static_headers`, for example:

```yaml
mcp_servers:
  people_robin:
    url: http://people-store:8000/mcp
    transport: http
    static_headers:
      X-Kenweave-Key: os.environ/KENWEAVE_KEY_ROBIN
```

Tests on 2026-11-17 with LiteLLM v1.106.6 showed why:

- `auth_type: bearer_token` also works, but a client header `x-mcp-<server>-authorization` can replace that key.
- No client header could change a key in `static_headers`.

A third test on 2026-11-17 showed that LiteLLM reads `os.environ/` values inside `static_headers`. So the keys stay in a file that git does not track, and the config in git holds only the variable names.

The test scripts of this check stay in the private part of the repo.

### Other installs

A user without LiteLLM gives each agent its own store key. The agent connects to the store directly. The store works the same way.

Remote MCP clients can also use OAuth. The scope then maps to the OAuth client. This comes after phase 1.

## The users page and the gate

Step 7 of the multi-user plan makes the users page and the shared label pages paid. The gate is the license: the pages start only when the license allows more than one user (`licensing.multi_user_allowed()`). A token without the field `users` allows the free number, so the pages stay closed. Without the gate the routes do not exist, and a GET gives the plain 404 of an unknown page. The audit pages keep their own gate: the feature `audit`.

The users page (`/admin/users`) shows the users of the install to the install admin only. It shows the role, the state and the count of the keys of each user. An admin adds a user, disables a user, makes a user active again, changes a role and makes a one-time link. The page shows the link one time, as "My keys" shows a new key. It never goes into a log and never into an audit row.

The answer of the page to a member differs from the other admin pages. A member gets the answer of a page that does not exist (404), not the 403 of the other admin pages. This is the build prompt of step 7, decided on 2026-12-17. The error of the user limit names no other user.

The CLI stays complete: the commands `users add`, `users list`, `users role`, `users person`, `users disable`, `users enable` and `users link` work without a license. The user limit applies to them too. The commands `users add` and `users enable` check the limit of the free core or of the license. A transaction-level advisory lock runs before the count, so two adds at the same moment cannot pass the limit together.

## Later

These parts are not in the first version:

- Time-based scopes: access that ends on a date.
- Shared households between two users, with consent.
- An audit view of which agent read which data.
