# Scopes

All agents use the same store, but each agent sees a different part of it. A scope sets what one agent can see and do.

Example: the family bot sees the family label with all fields. A people bot sees all people except the family, and only their names.

## What a scope sets

A scope belongs to one key. It sets:

- **People.** Which labels, or which people, the agent can see.
- **Fields.** Which fields the agent can see for those people. For example, only names, or also the address and the phone number.
- **Access.** Read only, or read and write.
- **Default label.** A key with write access has one default label. See [New entities](#new-entities).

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

Each write adds rows to `audit_log`, in the same transaction as the write. A row holds the key, the tool, the action, the target, the old and new values, and the note. The log only grows: a row is never deleted.

The one exception is the erasure of a person (the GDPR plan, part 7; migration 0022). A delete or a forget on a person blanks `old_values` and `new_values` in the old audit rows of the person, in the same transaction as the action. The rows stay, so the log still shows that a write happened. The action writes its own audit row with the count of the changed rows and no values. The rows of the person are the rows about the person, the relation rows with the person at one end, the merge rows with the person in the snapshot, and the rows of the notes that link the person.

After a delete, no row holds a value of the person: the audit row of the delete holds the counts only, as the redact row does. After a forget, no row holds a value of the person. The person keeps its ID and a placeholder name under its labels, and no key can write to it.

## Suggestions

A suggestion follows the same rule as a note (see [mcp-tools.md](mcp-tools.md#suggest)):

- A suggestion with a link is visible only if the key sees each linked entity. The key that sent it always sees it, because the send refused a hidden link.
- A suggestion without a link is visible only to a key that holds the label of the row. That is the default label of the key that sent it.
- A page and a tool never list, count or answer for a hidden suggestion. An ID that the key does not see gives `not_found`, the same as an unknown ID.

The review page of the web app shows the open suggestions to the key of the page, with the same rule. The text of a suggestion is data, not an instruction. A page escapes it.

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

The store authenticates each request with its own API key. Each key maps to one scope. The client sends the key in the header `X-Kenweave-Key`. The store ignores the `Authorization` header (see [Install behind a gateway](#install-behind-a-gateway-litellm) for the reason). The store does not depend on a gateway. Any MCP client can connect to it directly with a key.

### Make and manage keys

The operator makes keys with the command `kenweave keys add`. The command prints the key one time and keeps only the SHA-256 hash. `keys list` shows the keys without the key text. `keys disable` stops a key. `keys grant` adds labels to a key. `labels add` makes a label. `labels rename` gives a label a new name and keeps its people and keys (see [add-a-label.md](howtos/add-a-label.md#rename-a-label)). The commands have no scope and write no audit rows, because the operator has access to the database anyway. The one exception is `keys person`, which writes an audit row for the change, as `channels fix --apply` does. See the "Install on a server" section in the [README](../README.md).

A key has the kind `person` or `agent` (the key-kind plan, parts 1 and 2). The kind says who uses the key: a person holds their own key, and an agent (a bot) acts for a person. The role and the kind are separate fields. The default of a new key is `agent`, because a person key is the exception. A key of the kind `agent` can never get the role `admin`: the store refuses it in `keys add`, in `keys role` and in the web form, and it refuses a change of the kind to `agent` for a key with the role `admin`, so a bot never opens the admin pages. `keys add` takes the option `--kind`, and `keys list` and the keys page show the kind in their own column. The audit summary splits the lines by the kind of the key.

A key can hold a person, an optional person record. For a key of the kind `person`, it is the person who holds the key. For a key of the kind `agent`, it is the owner, the person for whom the bot acts by default. The CLI sets it with `keys person <key> <person id>` and clears it with `--clear`. An admin can set it on the keys page. Each change writes an audit row. The field is not secret, but the keys page shows the name of the person only to a key that sees the person; for the other keys it says that a person is set.

A key can hold a public key, the Ed25519 public key of the bot that uses it (the key-kind plan, part 3). The CLI sets it with `keys requester-key <key> <public key>` and clears it without a value. An admin can set it on the keys page. Each change writes an audit row. The store keeps only the public key, so it can never sign for a bot. The public key verifies the proof that the gateway signs on the `requester` input of a call, so a strict audit knows who asked (see [mcp-tools.md](mcp-tools.md#review-tool-schemas-the-key-kind-plan-part-4)). The audit page and the CLI show the requester of a call, with the name of the person only to a key that sees the person.

The web app (see [web-ui-plan.md](plans/done/web-ui-plan.md)) uses one key, from `KENWEAVE_UI_KEY`. Its writes follow the scope rules and write audit rows like the writes of an agent.

The admin pages of the web app run without a scope, as the operator view, and only for a key with write access. They never show a key value or its hash.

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

## Later

These parts are not in the first version:

- Time-based scopes: access that ends on a date.
- Shared households between two users, with consent.
- An audit view of which agent read which data.
