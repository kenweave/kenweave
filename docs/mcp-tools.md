# MCP tools

The people store gives agents a small set of MCP tools. Each tool does one task. A small model never writes a query, and no tool accepts free-form SQL.

Each call runs inside the scope of the connection (see [scopes.md](scopes.md)). A tool never returns a person, a field or a relation outside that scope. A write tool fails if the scope does not allow writes.

The store gives 22 MCP tools: twelve read tools, nine write tools and the feedback tool `suggest`. The tools below have final input and output formats in the [Phase 0 tool schemas](#phase-0-tool-schemas) and [Phase 1 tool schemas](#phase-1-tool-schemas). The section [Planned tools](#planned-tools) lists the tools that are not in the MCP list yet. The tool list, its size and the rule that keeps it small are in the plan of the tool surface, section 5.

## Read tools

### `find_person`

Search for people. Return a list of matches with their IDs and names.

- Search names, nicknames, aliases and the description of an unnamed person, with fuzzy matching. Accents do not matter.
- Search by context: a place, a project, an event or a role. Example: the pupil at the kindergarten. A relation, for example the father of a child, is a question for `related`.
- A search at a place or a project finds only the current members.
- Return the newest matches first when the query uses a role or an event.
- The filter `needs_lookup` keeps only the people that need an automatic web search: the people with no `enrichment`, or with a `checked_at` older than six months. The filter never returns a person with a birthday less than 18 years before the day of the store. It needs the `label` input.
- The input `label` keeps only the people with a label of the key. A label name that the key does not hold gives `not_found`.
- The filter `skill` keeps only the people with a skill that has the text in it, without case and accents. A part of an item of the `skills` list is enough. The filter `location` keeps only the people in a city or country. Both need the field group `properties`.

### `get_person`

Return one person by ID, with all the parts that the key may read. A call can ask for fewer parts. The parts:

- Relations.
- Households.
- Channels and contact details.
- `notes_count`: the number of the notes about the person that the key may read.
- `follow_ups`: the open follow-ups that link the person (v0.40.0, the follow-up plan), with the due date.

The default answer has no note text. The note text comes with `include` and `notes`, or with `search_notes` and `about_id`. Every relation and household entry has a `current` flag.

A forgotten person (the GDPR plan, part 7) keeps its ID and a placeholder name. The answer holds the placeholder name, the flag `forgotten: true`, and no other value of the person. The relations keep their shape, without their dates. No write tool accepts a write to a forgotten person; the answer says so.

### `related`

Return the people that have a given relation to a person, with names and IDs. The relation can be a base relation or a derived relation. Example: the grandparents of a person. A date gives the answer for that day.

### `how_related`

Tell the relation between person A and person B. Return the closest relation name, the word with the gender, one sentence and the path with the people in between. A small model does not have to reason over the graph. A date gives the answer for that day. See the [schema](#how_related-1).

### `find_event`

Search events by name, date, place and people. See the [schema](#find_event-1).

### `find_project`

Find a project by name or by status. Use it before `get_project` and `set_project`. See the [schema](#find_project-1).

### `search_notes`

Search notes by text, person, place and date. Return the newest notes first. A key reads a note only if it sees each linked entity and it holds the label of the note (see [scopes.md](scopes.md#notes)). A call needs a `query`, an `about_id` or a date. The answer gives the due date of a note that has one (v0.40.0, the follow-up plan). See the [schema](#search_notes-1).

### `vocabulary_list`

Give the word lists of the store. A call without a scheme lists the schemes (place categories, roles, labels, relation names, qualifiers, source kinds and suggestion types). A call with a scheme gives the scheme and its words, each with a code and its meaning. The other tools use the codes (see the [schema](#vocabulary_list-1)).

A key reads the `label` scheme only through the labels it holds (see [scopes.md](scopes.md#the-label-scheme)).

### `review_due`

List the items that are due by the policy of a label (the GDPR plan, part 5), and the open follow-ups with their due date (v0.40.0, the follow-up plan). The bot calls it when the user asks what is due. The list gives the oldest date first. See the [schema](#review_due).

## Write tools

### `set_person`

Make a person, or change the name, the name parts, the description, the gender, the birthday, the nicknames, the aliases, the channels, the profile links and the networking fields. A call changes one name or one channel without the full list. The call can give a `source` for the values it writes, and `contacted_on` for the day of the last contact. See the [schema](#set_person-1).

### `add_relation`

Add one relation between two entities. The store keeps the reverse. The input can have a qualifier, a start date, an end date and a source. A `source` is for a `member_of` link only; for another predicate the call fails with `invalid_input` and the message names the rule.

### `set_project`

Make a project, or change its name, the description with the goal, the status and the links. Link people with a role. See the [schema](#set_project-1).

### `add_event`

Keep an event with the date, the place and the people. See the [schema](#add_event-1).

### `add_note`

Keep a note with the date, the source and the exact text. Link it to people, places and events. The optional `audience` is the label of the note. The label must be a label the key holds. The call can give a `source` for the note.

The call can give a `due` (v0.40.0, the follow-up plan): the note becomes a follow-up, and the store lists it in the due list. The call can give a `closes`, the ID of a follow-up: the note closes the follow-up. A call that gives both `closes` and a new `due` moves the follow-up to the new date.

The call can change the text of a note (the open question of 2026-12-18, option C). Give `note_id` with the new `text`: the date, the due date, the audience, the source, the links and the author stay. The tools change only a note that the same key wrote. A note of another key gives `forbidden`, and the text sends the user to the web app. The web app keeps the wide rule. See the [schema](#add_note-1).

If a person in the note is new, the tool can make the person, also without a full name. The tool returns what it saved, so the bot can show it to the user.

### `record_notice`

Record the notice the person got (the GDPR plan, part 3). The store keeps the deadline and the day of the notice; the bot calls the tool when the user says the person got the notice. See the [schema](#record_notice).

### `merge_person`

Make one record of two records of the same person. The tool moves all relations, notes, aliases and channels to the record that stays. If the two records have different values for one field, the merge stops. The tool returns the fields that disagree and does not choose a value. The bot asks the user. Then the bot calls `merge_person` again and says for each field which record wins. See the [schema](#merge_person-1).

### `review_action`

Keep a person or confirm a value of the review, as the review page does (the key-kind plan, part 4). The store allows the call only when the requester the gateway sets is a verified Telegram ID, that person holds an admin key, and both keys see the target person. See the [schema](#review_action-1).

## Feedback tools

A bot sends a suggestion to the admin, and the admin decides on a web page (see [docs/plans/done/feedback-plan.md](plans/done/feedback-plan.md)). The tool is one for all types, because a small model handles one tool easier than four.

### `suggest`

Send a short text with a type. The key needs write access, because the suggestion row gets the default label of the key.

Input: `type`, `text` (at most 1000 characters) and an optional `linked_ids` list.

- `type` is `category`, `missing_tool`, `data_correction`, `unclear_description` or `erasure_request`. A new type comes with a migration, not with a new tool.
- For `category`, the text is the word itself, in the category form, for example `swimming_school`. The tool refuses another form and gives an example in the error. The store stores the word in lower case.
- For `erasure_request`, the person goes in `linked_ids` (the GDPR plan, part 7). While the request is open, the store refuses each write about the person through the tools, with an error that names the open request. The web app can still write, so the user can act. The item shows in the due list until a person resolves it on the review page.
- The IDs in `linked_ids` are the entities that the text names. For `category`, the list holds the place that waits for the word. Each ID must be visible to the key, or the call gives `not_found`, the same as an unknown ID.
- The bot that has no word for a place stores the place with the category `other`. It sends a `category` suggestion with the word and the place. The bot never adds a word to the list itself.

Output: `{created, suggestion: {id, type, text, status, linked}}`. A repeat call with the same type, text and links while the row is open returns the existing row with `created: false` and writes no audit row. A call after a decision makes a new row.

The suggestion is visible only to a key that sees each linked entity, as with notes (see [scopes.md](scopes.md#suggestions)). The page of the web app and the one click of the Categories page apply the decision. The store logs the send and the decision in the audit table.

## The proposals

A write about an entity outside the scope becomes a pending proposal (see [scopes.md](scopes.md#writes-outside-the-scope)). The web review page lists the proposals and resolves them. The MCP tools `list_proposals` and `resolve_proposal` are in the section [Planned tools](#planned-tools).

## Planned tools

These tools are not in the MCP list yet.

### `export_vcard`

Make a `.vcf` file of one person or of a label. The file contains only the fields that the scope allows (see [vcard.md](vcard.md)).

### `import_vcard`

Add the data of a `.vcf` file to the store. This is an import, not a sync (see [vcard.md](vcard.md)). The web app already imports a `.vcf` file.

### `list_proposals`

Return the open proposals that the key can see, newest first. Each proposal has an ID, the proposing key, the date and the write. It also has the text description of the entity that the proposing bot could not see.

A key sees a proposal only if it has write access and its scope includes each entity that the proposal names.

### `resolve_proposal`

Approve or reject one proposal by ID.

- To approve, give the ID of the entity that matches the description. The entity must be inside the scope of the key. The store then applies the write.
- To reject, give an optional reason.

The store logs each result in the audit table, with a link to the proposal.

## Phase 0 tool schemas

The server publishes a JSON Schema for the input of each tool and an `outputSchema` for the result. The schemas in the code are the source of truth. This section describes them.

Rules for all tools:

- An ID is a UUID string. A date is `YYYY-MM-DD`.
- A result contains structured content. The text content holds the same JSON.
- `EntityRef` is `{id, type, name}`. `name` is `null` for a person with no name. Such a person also has a `description`.
- A field that the key cannot read is absent from the result. It is not `null`. A `null` gender means "empty".
- A call that fails returns `isError: true` and `{"error": {"code", "message"}}`. The codes are:

| Code | Meaning |
|---|---|
| `not_found` | No entity with this ID exists, or the key cannot see it. The answer is the same in both cases. |
| `forbidden_field` | The tool needs a field group that the key cannot read. |
| `read_only` | The tool writes, and the key has read access only. |
| `invalid_input` | The input is not valid, for example an unknown argument, an unknown tool or a value that the schema refuses. |
| `unauthorized` | The call has no scope. This happens only if the transport sets no key. |
| `internal_error` | A database error. The log of the server has the detail. |

The store answers a call that the JSON Schema refuses, also. It maps the error to its own text and the code `invalid_input`. The raw text of the SDK never reaches the client. Three answers:

- **Unknown argument.** The text names the argument and the real parameters of the tool. It gives an example call. Example: `Unknown argument 'name'. This tool accepts: query, at, limit, needs_lookup, label, birthdays_within, skill, location. Use 'query' for a name. Example: {"query": "Dana"}.`
- **Unknown tool.** The text names the tool. If the store has a tool for the job, the text names it. Example: `There is no tool called 'add_place'. To add or change a place, use set_place.` A job that the store has no tool for follows the rule of the instructions: the client sends a `suggest` with the type `data_correction`.
- **The not_found hint.** The base text stays. The answer adds one hint per tool. The hint tells the client how to find the right ID.

### `find_person`

Input. At least one of `query`, `at`, `needs_lookup`, `label`, `skill`, `location` and `birthdays_within`:

| Field | Type | Meaning |
|---|---|---|
| `query` | string | Part of a name, nickname or alias. Fuzzy. Send the word of the user, in any language. Do not translate it. |
| `at` | `{entity_id, role?}` | People linked to a place, an event or a project. `role` filters on the role. The search finds only the current members, with the definition in [data-model.md](data-model.md#the-definition-of-current). Get the `entity_id` of a place with `find_place` first. |
| `needs_lookup` | boolean, default `false` | Keep only the people that need a web search: no `enrichment`, or a `checked_at` older than six months before the day of the store. Never a person with a birthday less than 18 years before the day of the store. A person without a birthday stays. Needs the `label` input, else the call fails with `invalid_input`. |
| `label` | string or list of strings | The name of a label the key holds, as for the note audience of `add_note`. Keep only the people with one of the labels. A person matches when it has one of the labels, and the answer is one list with each person once. A name the key does not hold gives `not_found`. The text shows the list form with two labels the key holds, and it is the same for a hidden label and an unknown name. An empty list gives `invalid_input`. |
| `skill` | string | Keep only the people with a skill that has the text in it, without case and accents. A part of an item of the `skills` list is enough. |
| `location` | string | Keep only the people whose city or country matches. The city, or a country name or a code, as `Israel` or `IL`. A name that is neither a city nor a country finds nothing. |
| `birthdays_within` | integer, 0 to 60 | Days from the day of the store. 0 is today only. The list holds the people with a birthday from today until today plus the days, in date order. It leaves out a person who died, in all three forms of `died`. It fails with `query`, `at`, `needs_lookup`, `skill` or `location`. |
| `limit` | integer, 1 to 50, default 10 | |

`at` needs the field group `relations`. `needs_lookup`, `skill` and `location` need the field group `properties`. `birthdays_within` needs the field group `birthday`.

Output: `{items: [{person: EntityRef, score?, matched_on?}], count}`. An `EntityRef` of a person who died has `deceased: true`, for a key with the field group `birthday`. The flag is absent for a person who is alive, and for a key without the group. `matched_on` is `name`, `nickname`, `alias` or `description`. `score` and `matched_on` are present only with a `query`; the best score comes first. Without a query, the newest matches come first. With `at`, the newest relation comes first. With `birthdays_within`, each item has `next_birthday` (`YYYY-MM-DD`), `days_until` (0 is today) and `turns` (the new age, absent for a birthday without a year), and the items are in date order. 29 February is on 28 February in a year without that day. `count` is the number of items in the answer, not a total.

A filter call without a `query` writes no row to the miss log, as every other call without a text query. The filters combine: `query` finds a name among the people that pass the filter, and `at`, `label`, `skill` and `location` intersect with it.

How the score works (phase 1): the search ignores case and accents. A name scores 1.0 for an exact match, 0.9 if each query word is the start of a name word (in any order), up to 0.85 if each query word is close to a name word (a typo), the trigram similarity of the whole name, and 0.6 if the name contains the query. The description of a person with no name scores 0.5. A search with a `query` and no result goes to the miss log.

Example, one call with two labels. A person with both labels shows once:

```json
{"tool": "find_person", "arguments": {"label": ["family", "daycare"]}}
```

Example, a list with `birthdays_within`. The birthday task of the family bot asks for the coming birthdays of two labels in one call:

```json
{"tool": "find_person", "arguments": {"birthdays_within": 7, "label": ["family", "daycare"]}}
```

Example, two `work` labels (the multi-user plan, step 3). Two users each hold a private `work` label, and the bot of each user calls:

```json
{"tool": "find_person", "arguments": {"label": "work"}}
```

Each call resolves `work` inside the labels that the key holds, and gives only the people of the own `work` label of the user of that key. The two labels are two different labels, and one key never holds both: the store refuses a second label of one name for one user (the name rule in [scopes.md](scopes.md#private-and-shared-labels)). A name that the key does not hold gives `not_found`, the same as an unknown name.

### `get_person`

Input: `person_id`, and `include`, an optional array of `relations`, `household`, `channels` and `notes`. Without `include`, the answer has `relations`, `households`, `channels`, `notes_count` and `follow_ups`, and no note text. An empty array gives `person`, `notes_count`, `follow_ups` and `sources`. Each part needs a field group: `relations`, `address`, `channels` and `notes`. Without the field group, the part is absent.

Output: `{person, notes_count?, follow_ups?, relations?, households?, channels?, notes?, sources}`.

- `person`: `{id, name, given_name, middle_name, family_name, description, aliases, gender?, birthday?, died?, deceased?, properties?}`. The name parts follow the name (v0.41.0, the name parts plan): the answer holds them for every key that sees the person, without a field group. A part the person does not have is `null`. `birthday` is `YYYY-MM-DD`, or `--MM-DD` if the year is not known. `died` is `YYYY-MM-DD`, `YYYY` or `unknown`. `died` and `deceased: true` are present only for a person who died, and only for a key with the field group `birthday`. A bot speaks of this person in the past tense and does not suggest a call. `properties` has no `died`. In `properties` sits also `last_contact` (v0.27.0, the GDPR plan, part 4): the latest of the day the bot set with `contacted_on`, the date of an event the person `attends`, and the date of a note with the person as source. Only the events and the notes the key can see count; an event or a note the key cannot see does not move the day. `aliases` is a list of `{name, language, kind, used_by}`. `used_by` lists only the people that the key can see.
- `notes_count`: the number of the notes about the person that the key may read, with the note rule of [scopes.md](scopes.md#notes). It is present whenever the key has the field group `notes`, also with `include: []`. A key without the field group has no `notes_count`. The field is absent, not zero.
- `follow_ups`: the open follow-ups that link the person (v0.40.0, the follow-up plan), at most five, the oldest due date first. Each entry has the shape of a note, with the due date in `due`. A follow-up is in the list only if the note rule of [scopes.md](scopes.md#notes) holds for it. A key without the field group `notes` has no `follow_ups`. The list has no count, so it gives no sign of a hidden follow-up.
- `relations`: a list of `{link_id, predicate, direction, other, qualifier, role, start_date, end_date, current, label, category}`. `predicate` is the stored name. For `outgoing`, the person is the subject: "person —predicate→ other". For `incoming`, "other —predicate→ person". A symmetric predicate is always `outgoing`. `label` is the word of the relation from the point of view of the person, as the `related` tool gives it, for example `mother`. The list includes only relations where the key can see both ends. It includes ended relations and relations with the qualifier `step`. `current` is `true` if the relation is active on the day of the call, with the definition in [data-model.md](data-model.md#the-definition-of-current). The list also has the places and projects where the person is a member, for example a kindergarten: the predicate is `member_of`, with a role like `pupil`. `category` is the kind of place, for example `kindergarten`. It has the code of the term in the scheme `place_category`. It is present only when the other end is a place: an entry about a person or a project has no `category`, and a place without a category has none. The order of the list: the rows group by the relation and its direction, so each relation sits together. Inside a group, the order is the birth order of the people, as the `related` tool gives it, for a key with the field group `birthday`. For a key without the field group, the group sorts by the name, and the ID sorts the rest.
- `households`: a list of `{link_id, place, address, start_date, end_date, current}`, with the same meaning of `current`. The `link_id` of a `relations` or `household` entry is the ID of the stored link. The web app uses it to end the link. This part has only the home, the `lives_at` link.
- `channels`: a list of `{kind, value, preferred}`, with the preferred channel first.
- `notes`: a list of `{id, date, text, source, linked}`, newest first. A note is in the list only if the key sees each linked entity and holds one of the labels of the note (see [scopes.md](scopes.md#notes)).
- `sources`: a list of `{field, item?, kind, obtained_on, proposed}`, the source of each value the key sees (v0.26.0, the GDPR plan). `field` is `interests`, `skills`, `likes`, `dislikes`, `profiles`, `channels`, `location`, `enrichment`, `member_of` or `note`. `item` names the value inside the field, for example one item of `interests` or one url of `profiles`; it is absent for a single value and for a link. `kind` is a word of the scheme `source_kind`: `from_person`, `web`, `other_person` or `import`. `obtained_on` is a date `YYYY-MM-DD`. `proposed` is `true` for a source the person has not confirmed, the kind `web` among them. The answer gives no `url` and no `purpose`: they hide with the source, and the export of an access request gives them. A source shows only where its value shows: a source of a value of a field group needs that group; a source of a `member_of` link needs the group `relations` and both ends visible; a source of a note needs the note rule and the group `notes`.

### `related`

Input: `person_id` and `relation`. Optional: `date` (`YYYY-MM-DD`). With a date, the answer holds the relations that are active on that day, with the definition in [data-model.md](data-model.md#the-definition-of-current). Without a date, the answer is current. `relation` is one of:

- Base relations: `parent`, `child`, `spouse`, `partner`, `sibling`, `friend`, `knows`. `spouse` is married. `partner` is a couple that is not married. `friend` is a friend, `knows` an acquaintance. A `partner` counts in no derived relation: it gives no step-parent, step-child or in-law.
- Derived relations: `grandparent`, `grandchild`, `parents_sibling`, `siblings_child`, `cousin`, `half_sibling`, `step_parent`, `step_child`, `step_sibling`, `step_grandparent`, `step_grandchild`, `parent_in_law`, `grandparent_in_law`, `child_in_law`, `grandchild_in_law`, `sibling_in_law`.

Needs the field group `relations`. The base relations `parent` and `child` do not include a `parent` relation with the qualifier `step`. `step_parent` and `step_child` include it (see [data-model.md](data-model.md#relations)). For the places of a person, like a school or a kindergarten, use `get_person` or `get_place`, not `related`.

Output: `{person, relation, date, items: [{person: EntityRef, label}], count}`. `date` is the value of the input, or `null`. `label` is the word with the gender, for example `grandmother`. The store uses a gendered word only if the gender is `male` or `female` and the key can read the field group `gender`. Otherwise it uses the neutral word, for example `grandparent`. In `sibling`, a half-sibling has the half-sibling word, for example `half-brother`. `count` is the number of items in the answer, not a total.

A person who died has `deceased: true` in the `person` of the item, for a key with the field group `birthday`. The relation and the word stay after a death. `how_related` does the same for `a`, `b` and the people in `path`.

The order of the items: for a key with the field group `birthday`, the items are in birth order. A person with a full birthday comes first, the oldest first. A person without a birthday, or with a birthday without a year, comes after them, sorted by the name and then the ID. For a key without the field group, the items are in name order, and the ID sorts the rest.

| Relation | `male` | `female` | Other |
|---|---|---|---|
| `parent` | father | mother | parent |
| `child` | son | daughter | child |
| `spouse` | husband | wife | spouse |
| `partner` | partner | partner | partner |
| `sibling` | brother | sister | sibling |
| `friend` | friend | friend | friend |
| `knows` | acquaintance | acquaintance | acquaintance |
| `grandparent` | grandfather | grandmother | grandparent |
| `grandchild` | grandson | granddaughter | grandchild |
| `parents_sibling` | uncle | aunt | parent's sibling |
| `siblings_child` | nephew | niece | sibling's child |
| `cousin` | cousin | cousin | cousin |
| `half_sibling` | half-brother | half-sister | half-sibling |
| `step_parent` | stepfather | stepmother | step-parent |
| `step_child` | stepson | stepdaughter | stepchild |
| `step_sibling` | stepbrother | stepsister | step-sibling |
| `step_grandparent` | step-grandfather | step-grandmother | step-grandparent |
| `step_grandchild` | step-grandson | step-granddaughter | step-grandchild |
| `parent_in_law` | father-in-law | mother-in-law | parent-in-law |
| `grandparent_in_law` | grandfather-in-law | grandmother-in-law | grandparent-in-law |
| `child_in_law` | son-in-law | daughter-in-law | child-in-law |
| `grandchild_in_law` | grandson-in-law | granddaughter-in-law | grandchild-in-law |
| `sibling_in_law` | brother-in-law | sister-in-law | sibling-in-law |

### `add_relation`

Input: `subject_id`, `predicate` and `object_id`. Optional: `qualifier`, `role`, `start_date`, `end_date`, `source_id` and `source`.

- "A `parent` B" means that A is the parent of B. A call with `child` swaps the two. The predicates are in [data-model.md](data-model.md#relations).
- `qualifier` is only for `parent`. `role` is only for `member_of`. To link a person to a place or a project with a role, use `set_place` or `set_project` with `add_members`.
- `source` is the object of the write tools: `{kind, url?, purpose?}` (v0.26.0, the GDPR plan). It records where the bot learned the link. It is for a `member_of` link only, so a bot can find the workplace on the web. A `source` on another predicate fails with `invalid_input`. The message names the rule: `A source on a relation is for member_of only. Remove the 'source' and call again.`
- The tool also updates. If the relation exists, the tool changes the fields that the call gives. It does not clear a field. The tool finds the relation with the start date. If the call has no start date, the tool uses the relation with no end date. To end a marriage or a partnership, give an `end_date`. Use `spouse` for a married couple and `partner` for a couple that is not married.
- A new period after an ended relation needs a start date.
- The guard against a second current link. A call gives a start date that is in the open link of the same person, predicate and object. The call fails with `invalid_input`. The message names the open link and its start date. It gives `update_relation` as the way to end the link first. A period that ended before the open link started is allowed as a second row.
- A call gives the start date to an open link that has none. The call has no end date. It updates that row, and it makes no second row. A call with a start date and an end date refuses, so the open link stays open.
- The key needs write access and the field group `relations`. All entities must be visible to the key.

Output: `{created, relation: {id, subject, predicate, object, qualifier, role, start_date, end_date}}`. `created` is `false` if the relation existed.

### `add_note`

Input: `text`. Optional: `note_id`, `date` (default: today), `source_id`, `linked_ids`, `new_people`, `audience`, `source`, `due` and `closes` (v0.40.0, the follow-up plan). A new person is `{name?, description?, gender?}` and needs a name or a description. `audience` is the name of a label the key holds, case-insensitive. `source` is the object `{kind, url?, purpose?}` (v0.26.0, the GDPR plan), the source of the note text. `due` is a date `YYYY-MM-DD`: the note becomes a follow-up. `closes` is the ID of a note with a due date: the note closes it. `note_id` is the ID of a note the call may change: the text edit rules below.

The note gets the default label of the key, or the label of the `audience` if the call gives one. Each new person gets the default label of the key. The note links to `linked_ids` and to the new people. The key needs write access. All IDs must be visible to the key.

The links say what the note is about. The label of the note is its audience, and it limits which keys read the note (see [scopes.md](scopes.md#notes)). An `audience` the key does not hold gives `not_found`. The answer names only the value the call sent, and it tells the call to use a label the key holds. A note about a place links the place, so the place page and `search_notes` with `about_id` find it.

The follow-up rules (v0.40.0, the follow-up plan):

- A note with a `due` needs a person or a project in the final link set, or `invalid_input`. A note with a due date that is only about a place or an event is a note, not a follow-up. The due date is on or after the date of the note, or `invalid_input`.
- A `closes` that is no note ID, a note the key cannot see, or a note without a due date gives `not_found` or `invalid_input`, as the case is. A hidden or an unknown ID gives the same text: `not_found`.
- A follow-up that a note closes already gives `invalid_input`. The text names the day of the closing note if the key can read the closing note.
- A call that gives no `linked_ids` and a `closes` copies the links of the follow-up to the new note. A call that gives `linked_ids` uses only those links.
- A closing note with no `audience` gets the label of the follow-up, so it is visible to the same keys.
- A call that gives `closes` and a new `due` moves the follow-up: the old note closes, and the new note is open with the copied links and the new due date, in one transaction.
- A note with a due date is not a contact: it does not move `last_contact`. The closing note with the person as source moves it, as each other note.
- While an erasure request is open for a person the follow-up links, the store refuses the call with `forbidden`, as each other write about the person.

The text edit rules (the open question of 2026-12-18, option C):

- `note_id` is the ID of a note, and `text` holds the new text. The call changes the text of that note. A change changes only the text: the date, the due date, the audience, the source, the links and the author stay.
- The key needs write access and the field group `notes`. A note the key cannot see gives `not_found`, the same text as an unknown ID (the leak rule).
- The tools change only a note that the same key wrote (`entities.created_by`). A note of another key gives `forbidden`, and the text sends the user to the web app. This is no leak: the key already sees the note. The web app keeps the wide rule: each key with write access that sees the note may change the text.
- The text follows the checks of a new note. The store strips it, and an empty text gives `invalid_input`. A repeat call with the same text changes nothing and writes no audit row.
- Another write input with `note_id`, for example `date` or `audience`, gives `invalid_input`, and the message names the input.
- While an erasure request is open for a person the note links, the store refuses the call with `forbidden`. The rule is the same as for each other write about the person. The people of a note the key cannot see do not reach the check (the leak rule).
- One audit row for each change, with the old and the new text. The tool path writes the tool `add_note` with the action `update`. The web route writes `update_note`.
- The answer of a change holds the note and an empty `created_people` list: a change writes no new person.

Example: the case of 2026-12-18. The network bot wrote a note with "March 2025" for "last March", and the right year was 2026. The call `{"text": "Met Jan in March 2025 at the Fit Gym.", "linked_ids": ["<Jan>"], "audience": "work"}` saves the note. The bot gets the ID of the note from the answer of `add_note`, from `search_notes` or from `get_person`. It calls `{"note_id": "<the ID>", "text": "Met Jan in March 2026 at the Fit Gym."}`. The store changes the text, and the date, the audience and the source stay. The audit row holds the old and the new text. The bot does not add a second note for the correction.

Example: the bot promises to send Jan the slides of a talk. The call is `{"text": "Send Jan the slides.", "linked_ids": ["<Jan>"], "due": "2026-12-10", "audience": "work"}`. Jan does not answer, and the bot moves the follow-up with `{"text": "Jan did not answer. I check again.", "closes": "<the ID>", "due": "2026-12-13"}`: the store closes the old note, and the new note is open with the link to Jan and the new date. When the bot sends the slides, it calls `{"text": "Sent the slides.", "closes": "<the ID>"}`: the note closes the follow-up.

Example: a note on the kindergarten "De Regenboog" holds the entry code. The family key writes it with `{"audience": "family"}`. A key that sees the kindergarten but holds only `daycare` reads no code. A bot that reads the code gives it only to a person who asks for it.

Output: `{note: {id, date, due?, text, source, linked}, created_people: [EntityRef]}`. `due` is present only when the call gives a due date.

## Phase 1 tool schemas

The rules of the phase 0 schemas hold: UUID strings, dates as `YYYY-MM-DD`, structured output and an absent field for a part that the key cannot read. The new tools add no error code.

### The miss log

A search with a text query and no result writes one row to `search_misses`: the key, the tool, the text and the other inputs. This holds for `find_person`, `find_event` and `search_notes`. A search with only a relation or a date filter writes no row. A read-only key writes rows too. A name that exists outside the scope is also a miss, and the caller cannot tell the difference. The tools never read the log. The operator reads it with `kenweave misses list [--days N] [--limit N]` and deletes old rows with `misses prune --days N`.

### `set_place`

A household is a place of the category `household` (v0.21.0). There is no second tool for it: the same tool makes a household, a school, a club or any other place.

Input: all optional. `place_id` (without it, the tool makes a place), `name`, `category` (a word from the category list; send the word of the user, in any language, do not translate it; on an existing place, an empty value clears the category), `address` (`{street, unit, postal_code, city, country}`, replaces the address if given), `add_members` (`[{person_id, role?, start_date?, end_date?}]`), `end_members` (`[{person_id, end_date?}]`, the end date defaults to today) and `source` (the object `{kind, url?, purpose?}`, v0.26.0). A `source` records the source of the links the call makes, so a bot can find the workplace on the web. On a household the links are `lives_at`, and the call gives `invalid_input` with the message of `add_relation`.

Output: `{created, place: {id, name, category, address?}, members: [{link_id, person, role, start_date, end_date, current}], added: [EntityRef], ended: [EntityRef]}`. `members` is the full list after the call. `added` and `ended` list what this call changed.

- The key needs write access and the field group `address`. It needs the field group `relations` only if the call links or ends members.
- `category` takes a word from the list of the scheme `place_category`. A word that the store does not know fails with `invalid_input`, and the message names the word and points to `vocabulary_list` and `suggest`.
- `country` takes a country name or an ISO code. The store keeps the ISO 3166-1 alpha-2 code, and the answer adds `country_name`. An unknown country fails with `invalid_input`. See [data-model.md](data-model.md#countries).
- A new place needs a name or an address. A new place with the same name as a visible place of the same category fails with `invalid_input`, and the message gives the ID of the existing one. A place with the same name in another category is allowed.
- `labels` is a list of label names, only for a new place. A new place with the list gets the labels of the list instead of the default label of the key. A label name the key does not hold gives `not_found`, the same as a name that is no label. A call that changes a place, or a call that the name guard returns, gives `invalid_input` for `labels`. A bot cannot change the labels of a record; a person changes them in the web app.
- The members link with `lives_at` for the category `household`, and with `member_of` (with a `role` if the call gives one) for every other category.
- A person who already has an open link to the place stays as is. A link to another place stays too. A person in `end_members` needs an open link, or `invalid_input`.
- A person in `add_members` with the start date of an ended link to the place fails with `invalid_input`. Give another start date.
- A call in `add_members` gives a start date. When the person has an open link, the call updates that link. The guard of `add_relation` decides, and an overlapping period fails with `invalid_input`.
- A member in `add_members` with an `end_date` gets a new ended link, a past link, with the role, the start date and the end date. The open link of the same person stays as it is. The guard of `add_relation` decides, and a past link that overlaps the open link fails with `invalid_input`. So does an `end_date` before the `start_date`. A past link does not show in the `members` of a `get_place` call without `include_ended`.
- The place, a person or a `place_id` that the key cannot see gives `not_found`. A `place_id` that is a person gives `not_found`, also, so the answer leaks nothing.

### `find_place`

Input: all optional. `query` (part of the name, fuzzy; send the word of the user, in any language, do not translate it), `category` (a word from the category list) and `limit` (1 to 50, default 10).

Output: `{items: [{place: {id, name, category, address?}, score?}], count}`. `score` is present only with a `query`. `address` is present only with the field group `address`. With a `query`, the best match comes first. Without a `query`, the places are in name order. A call with no input lists all the visible places, up to the `limit`.

- A search with a `query` and no result goes to the miss log, with the tool name `find_place`. A call without a text query writes no row.
- Example:

```json
{"tool": "find_place", "arguments": {"query": "daycare", "category": "kindergarten"}}
```

### `add_event`

Input: `name`, and optional `date`, `end_date`, `description`, `place_id` (a place), `people_ids` and `source_id` (a note or person).

Output: `{created, event: {id, name, date, end_date, description, place, people}}`.

- The key needs write access and the field group `relations`. The event gets the default label of the key.
- The place is the relation `held_at`. Each person has the relation `attends`. Both have audit rows.
- If a visible event has the same name (case and accents ignored) and the same date, the tool returns it with `created: false`. It adds the people that are new, and the place if there is no visible place. It changes nothing else.

### `find_event`

Input: all optional. `query` (name or description, fuzzy), `date_from`, `date_to`, `place_id`, `person_id` and `limit` (1 to 50, default 10).

Output: `{items: [{event: {id, name, date, end_date, description, place, people}, score?}], count}`. `score` is present only with a `query`. The event sits under `event`; the item holds no other fields.

- With a `query`, the best match comes first. Without a query, the newest event comes first. Events with no date come last.
- The name, date and description are always visible. `place` and `people` need the field group `relations`, and the filters `place_id` and `person_id` need it too. Hidden people and a hidden place are not in the answer.

### `search_notes`

Input: `query`, `about_id` (a person, place or event), `date_from`, `date_to` and `limit` (1 to 50, default 10). A call needs a `query`, an `about_id` or a date, or it fails with `invalid_input` (v0.21.0).

Output: `{items: [{id, date, due?, text, source, linked, score?}], count}`. The newest note comes first. `score` is present only with a `query`. `due` is present only for a note that has a due date (v0.40.0, the follow-up plan).

- The key needs the field group `notes`. A key reads a note only if it sees each linked entity and it holds one of the labels of the note (see [scopes.md](scopes.md#notes)).
- The text search drops stop words and stems words in English and Dutch. If it finds nothing, it tries a match that allows typos.

### `merge_person`

Input: `keep_id`, `merge_id` and `resolve`, an optional map from a field (`name`, `gender`, `birthday`, `description` or `relations`) to `keep` or `merge`. The value says which record wins.

Output: `{status: "merged", person, moved: {relations, names, channels, notes, labels}}`, or `{status: "conflict", conflicts: [{field, keep, merge}]}`. A conflict is a normal result, and the store changes nothing. A conflict in a relation also has `predicate`, `other` and `relation_field`.

- The key needs write access and the field groups `gender`, `birthday`, `channels`, `relations` and `notes`. Both records must be visible people, or `not_found`.
- An empty field takes the value of the other record. Names that differ only in case or accents are equal. The name that loses stays as a nickname.
- The death (`died`) is not a conflict. The record that stays keeps its own death. It takes the death of the other record only if it has none. The store keeps a date or a year, never both.
- All relations move to the record that stays, also those to people that the key cannot see. The answer counts only what the key can see. A relation between the two records is deleted. Two equal relations join. Different values in two equal relations are a conflict, unless the other end is hidden. Then the staying record wins.
- Names, channels, notes and `source_id` links move. The staying record gets the labels of the merged record that the key holds.
- The sources of a value move with the value (v0.26.0, the GDPR plan). The source rows of the merged person go to the staying person; a pair `(field, item)` the staying person already has keeps its own source, so no pair collides. The sources of the relations that move go with them.
- The store deletes the merged record. The audit table keeps a full copy of it. The merged ID gives `not_found` afterwards.

### `set_person`

Input: all optional.

| Field | Meaning |
|---|---|
| `person_id` | The person to change. Without it, the tool makes a new person. |
| `name`, `description` | Set the value. |
| `given_name`, `middle_name`, `family_name` | The parts of the name (v0.41.0, the name parts plan). Free text. A new person with the parts and no name and no description gets the name from the given, middle and family name, in that order. |
| `gender` | `male`, `female` or `other`. |
| `birthday` | `YYYY-MM-DD`, or `--MM-DD` if the year is not known. One form replaces the other. |
| `died` | `YYYY-MM-DD`, `YYYY` or `unknown`. A full date goes into the column `death_date`, a year or `unknown` into `properties.died`. One form replaces the other. Another form, a day or a year after today, and a day or a year before the birthday give `invalid_input` with an example, and the call writes nothing. A birthday that a call sets after a stored death is checked in the same way. Needs the field group `birthday`. |
| `clear` | A list of fields to empty: `name`, `description`, `gender`, `birthday`, `died`, `given_name`, `middle_name`, `family_name`, `preferred_channel`, `interests`, `skills`, `likes`, `dislikes`, `enrichment` and `location`. |
| `add_names` | `[{name, kind?, language?, used_by?}]`. `kind` is `nickname` or `alias`. The default is `alias` if `used_by` is given, otherwise `nickname`. `language` is a language code such as `he`, or the name of a language, for example `Hebrew`. The store keeps the code. |
| `remove_names` | `[{name, kind?, language?}]`. The match ignores case. `kind` and `language` limit the match. `language` takes the same values as in `add_names`. |
| `add_channels` | `[{kind, value, preferred?}]`. `kind` is `phone`, `whatsapp`, `telegram` or `mail`. |
| `remove_channels` | `[{kind, value}]`. The match ignores case. |
| `force_new` | `true` makes a new person also if a visible person has the same name. Default `false`. |
| `profiles` | `[{site, url}]`, the profile links: a page of the person on a site. `site` is free text in lower case, for example `linkedin` or `website`. `url` starts with `http://` or `https://`. The list replaces the stored list. An empty list clears it. Two entries with the same `site` and `url` fail. |
| `interests`, `skills`, `likes`, `dislikes` | A list of strings. The item is trimmed, the spaces collapse, and the case stays. A like can be a name. At most 50 items, at most 100 characters per item. A duplicate, compared without case, fails. The list replaces the stored list. An empty list clears it. |
| `location` | `{city, country}`, the place where the person lives or works, not the address of a household. `city` is free text. `country` takes a country name or an ISO code, as in an address; the store keeps the code. An object with neither a city nor a country fails with `invalid_input`. An empty object clears it. |
| `enrichment` | `{status, checked_at, sources}`, the last automatic search of the person. `status` is `found`, `not_found` or `ambiguous`. `checked_at` is a date `YYYY-MM-DD`, at most one day after the day of the store, because the bot may run in another time zone. `sources` is a list of at most 20 links, each starts with `http://` or `https://`. A search that finds nothing writes `{"status": "not_found", "checked_at": "the day", "sources": []}`. `clear` on `enrichment` is only to remove a wrong result. |
| `labels` | A list of label names, only for a new person. Each name is a label the key holds. On a new person, the list replaces the default label of the key. On a call that changes a person, the input gives `invalid_input`. |
| `source` | `{kind, url?, purpose?}`, the source of the values the call writes (v0.26.0, the GDPR plan). `kind` is a word of the scheme `source_kind`: `from_person`, `web`, `other_person` or `import`. A `kind` of `web` needs a `url`. `purpose` is a short text, why the user wanted the fact. The source is recorded for each value the call writes. See the rules below. |
| `contacted_on` | `YYYY-MM-DD`, the day of the last meeting, call or mail with the person (v0.27.0, the GDPR plan, part 4). The store keeps the latest date only. Needs the field group `properties`. A day after today and a value that is no date give `invalid_input`. |

Output: `{created, person: {id, name, given_name, middle_name, family_name, description, aliases, gender?, birthday?, died?, deceased?, channels?, properties?}, changed}`. `changed` lists the parts that this call changed: `name`, `given_name`, `middle_name`, `family_name`, `description`, `gender`, `birthday`, `died`, `names`, `channels`, `profiles`, `interests`, `skills`, `likes`, `dislikes`, `enrichment` and `location`.

- The key needs write access. It needs the field group `gender`, `birthday`, `channels` or `properties` only if the call sets or clears that part. Names and the name parts need no field group. A part that the key cannot read is absent from the answer.
- A field that the call leaves out stays. To empty a field, put it in `clear`. A field with a value that is also in `clear` fails with `invalid_input`. So does an empty string. A person keeps a name or a description.
- The name parts (v0.41.0, the name parts plan) are stored as they are, without a check against `name`. The main use is a middle name that is not in the name. A new person with the parts and no name and no description gets the name from the given, middle and family name, in that order, only when `given_name` or `family_name` is set. A call with only `middle_name` fails with `invalid_input`, as a call without a name and a description. A call that gives the name and the parts keeps the name. Example: `{"given_name": "Yael", "middle_name": "Ada", "family_name": "Part"}` makes a person with the name `Yael Ada Part`.
- `preferred_channel` in `clear` takes the preferred flag away and keeps the channels.
- A new person needs a name or a description, and gets the default label of the key. With `labels`, the new person gets the labels of the list instead. A label name the key does not hold gives `not_found`, the same as a name that is no label. `labels` works only on a new person: a call that changes a person gives `invalid_input`, and a call that the name guard returns gives the same error. A bot cannot change the labels of a record; a person changes them in the web app. On a new person, `clear` and the remove lists do nothing.
- A new person with the name of a visible person fails with `invalid_input`, and the message gives the ID of that person. The name match ignores case and accents. To make a second person with the same name, give `force_new`. A person that the key cannot see does not count.
- An alias that exists gets the users in `used_by`, and its spelling stays. A user that the key cannot see stays linked to an alias that stays. A removed alias loses all its users.
- A channel with `preferred: true` becomes the preferred one, and the old preferred channel loses the flag. An add without `preferred` does not change the flag.
- A phone number is kept in the normal form: a `+`, then the digits only. The tool makes the normal form on each write: it deletes the written separators, and it removes a `(0)` that follows the country code, for example `+31 (0)6 1234 5678` is stored as `+31612345678`. A `0` that follows the code without brackets is part of the number, for example `+390669821234` in Italy, and it stays. It completes a local number that starts with a single `0` with the phone code of the country of the current household of the person. A number the store cannot complete gives `invalid_input`, and the error asks for a number with the country code. The same number in two forms is one channel.
- A remove in the local form finds the stored normal form, as a write does: the store completes the number with the household country. A number the store cannot complete is not found, and the channel stays.
- An unknown `language` fails with `invalid_input`. The message names the value, says what to use and gives an example. Example: `The 'language' 'xx' is not a known language. Use a language code such as 'he', 'nl' or 'en', or the name of the language. Example: {"language": "he"}.` A country, for example `IL`, gets a hint to use the code of a language. See [data-model.md](data-model.md#languages).
- A channel or a name in the add list and in the remove list fails with `invalid_input`. A remove of an item that does not exist does nothing.
- A profile without a `site` or a `url`, a `url` without `http://` or `https://`, and an exact duplicate of `site` and `url` fail with `invalid_input`. The site is stored in lower case. The list goes into `properties.profiles` and is in the answer of `get_person` with the field group `properties`. See [vcard.md](vcard.md) for the import and the export of the links.
- An item that is empty after the trim, an item with more than 100 characters, a list with more than 50 items, and a duplicate of an item, compared without case, fail with `invalid_input`. The lists go into `properties.interests`, `properties.skills`, `properties.likes` and `properties.dislikes` and are in the answer of `get_person` with the field group `properties`.
- A `status` outside `found`, `not_found` and `ambiguous`, a `checked_at` that is not a date, a `checked_at` more than one day after the day of the store, more than 20 sources, and a source without `http://` or `https://` fail with `invalid_input`. The object goes into `properties.enrichment`. A call that leaves `enrichment` out keeps the stored object. A search that finds nothing is stored with the status `not_found` and no sources, so `needs_lookup` skips the person until the search is old. To remove a wrong result, put `enrichment` in `clear`.
- A hidden or unknown `person_id`, or a hidden person in `used_by`, gives `not_found`.
- The tool uses the functions of the web app, so the audit rows are the same: `create_person`, `update_person`, `set_aliases` and `set_channels`. A repeat call changes nothing, returns `changed: []` and writes no audit row. A failed call writes nothing.
- The source of a value (v0.26.0, the GDPR plan). A call with a `source` records it for each value the call writes. The rule is per value, not per field: a value the person keeps keeps its own source, a value the person drops loses its source, and a value the person gets gets the source of the call. For a list field such as `interests` or `profiles`, the value is one item; for a single field such as `location`, the value is the field. A call without a `source` records nothing new and keeps the sources of the values it does not change. The source of a value the bot writes stays until the value is dropped, the record is deleted or forgotten, or a merge moves it. The source of a `web` value is `proposed`; the other kinds are confirmed. `get_person` gives the source with the value, and the export of an access request gives the `url` and the `purpose`.
- `contacted_on` (v0.27.0, the GDPR plan, part 4). The day goes into the column `contacted_on` of the person, and the store keeps the latest date only: a call with an earlier date does not move the day, and it writes no audit row for it. `get_person` gives the day with `last_contact` in the field group `properties`. A merge keeps the latest of the two days, a forget clears it, and the export of an access request gives it.

### `how_related`

Input: `a_id` and `b_id`, two person IDs. Optional: `date` (`YYYY-MM-DD`). With a date, every link in the answer is active on that day, with the definition in [data-model.md](data-model.md#the-definition-of-current). The household and place hints follow the date, so the answer never mixes two times. Without a date, the answer is current. The tool tells what A is to B.

Output: `{a, b, found, relation, label, date, sentence, path, household_hint, place_hint}`. `date` is the value of the input, or `null`. Example for the husband of a sister:

```json
{
  "found": true,
  "relation": "sibling_in_law",
  "label": "brother-in-law",
  "sentence": "Rik Smit is the brother-in-law of Jan Vos.",
  "path": [
    {"from": {"name": "Rik Smit"}, "relation": "spouse", "label": "husband", "to": {"name": "Els Vos"}},
    {"from": {"name": "Els Vos"}, "relation": "sibling", "label": "sister", "to": {"name": "Jan Vos"}}
  ],
  "household_hint": null
}
```

- `relation` is a base or derived relation of the `related` tool, or `null`. It is the relation that A has to B: A is in the answer of `related(B, relation)`. If more than one relation fits, the first one wins. The order is: `spouse`, `partner`, `parent`, `child`, `half_sibling`, `sibling`, `step_parent`, `step_child`, `step_sibling`, `grandparent`, `grandchild`, `step_grandparent`, `step_grandchild`, `parents_sibling`, `siblings_child`, `parent_in_law`, `grandparent_in_law`, `child_in_law`, `grandchild_in_law`, `sibling_in_law`, `cousin`, `friend`, `knows`.
- `label` is the word for `relation` with the gender of A, as in the table of `related`. It is `null` if `relation` is `null`.
- `path` is a shortest path from A to B, at most 4 steps. A step `{from, relation, label, to}` means "from is the label of to". `relation` is `spouse`, `partner`, `parent`, `child`, `sibling`, `step_parent`, `step_child`, `friend` or `knows`. The words for `step_child` are stepson, stepdaughter and stepchild. If two paths have the same length, a step of a kind earlier in that list wins.
- `sentence` says the relation in one line. If no relation name fits, a path of one step gives that step. A longer path gives "A is related to B through …" with the people in between. With no path, `found` is `false`, `path` is empty and the sentence is "No relation found between A and B."
- `household_hint` is `null`, or a hint that A or B lives in one household with a person who is related to the other. The tool gives a hint only if `found` is `false`. The hint is not a relation, and it never changes `found`, `relation` or `path`. Example: `{"housemate": {"name": "Els Vos"}, "household": {"name": "Canal Lane 12"}, "relation": "sibling", "label": "sister", "text": "Bas Smit lives in one household with Els Vos, who is the sister of Jan Vos."}`. The sentence then ends with the text of the hint, after "No relation found between A and B."
  - Two cases give a hint. If A and B live now in the same household, `text` says so, and `relation` and `label` are `null`. A can also live now with a person M who has a relation to B, or the other way round. Then `relation` and `label` say what M is to the other person. If more than one housemate fits, the closest relation wins, then A before B.
  - Only a `lives_at` link that is active on the reference day counts, with the definition in [data-model.md](data-model.md#the-definition-of-current). The household, the housemate and the relation of the housemate must be visible. A relation of the housemate that goes through a hidden person does not count. `friend` and `knows` count as relations of the housemate.
- The path uses the same edges as the derived relations. It uses only the spouses and partners that are active on the reference day. It uses a parent with the qualifier `step` only as `step_parent` or `step_child`. So an ex-spouse shows only through a shared child or another path.
- The key needs the field group `relations`. The words have a gender only with the field group `gender`. A person with no name shows with the description.
- The search reads only the people within two steps of A and of B. So the time does not grow with the size of the store. The test used 5,206 generated people and 10,314 relations. A call took about 130 ms in the median and 150 to 200 ms at most (`scripts/bench_how_related.py`). Before this change, the median was 280 ms.
- The leak rule holds for the name and the path (see [scopes.md](scopes.md#the-leak-rule-for-derived-relations)). Each step has both ends visible, so a hidden person never makes a path shorter. A hidden A or B gives `not_found`, the same as an unknown ID. The same ID for A and B gives `invalid_input`.

### `get_place`

Input: `place_id`, a place ID. Optional: `person_id`, `role` and `include_ended`.

Output: `{place, notes_count?, members: [{link_id, person, role, start_date, end_date, current}], person_stays?}`. `place` is `{id, name, category, address?}`. The `link_id` of a member entry is the ID of the stored link.

- `notes_count` is the number of the notes about the place that the key may read, with the note rule of [scopes.md](scopes.md#notes), as in `get_person`. It is present whenever the key has the field group `notes`. A key without the field group has no `notes_count`. The field is absent, not zero. The bot reads the notes with `search_notes` and the `about_id` of the place.

- By default, the list holds the current members: the links that are active on the day of the call, with the definition in [data-model.md](data-model.md#the-definition-of-current). `include_ended` adds the ended members. `role` limits the list to one role, case-insensitive.
- `person_id` gives the members who were at the place at the same time as the person, the overlap in [data-model.md](data-model.md#the-overlap-at-a-place). The list holds the overlapping links, also the ended ones. `include_ended` has no effect in this case.
- With `person_id`, the answer also has `person_stays: [{id, predicate, role, start_date, end_date, current}]`, the links of the person to the place. The `current` flag of a member tells only if that member is at the place now. `person_stays` tells if the person is at the place now. A small model needs both to find the current teacher of a child.
- A hidden person or place gives `not_found`, the same as an unknown ID. The list holds only visible members, and it has no count (see [scopes.md](scopes.md#the-leak-rule-for-derived-relations)).

### `set_project`

Input: all optional. `project_id` (without it, the tool makes a project), `name`, `description` (the goal, replaces the stored text), `status` (`active`, `paused` or `ended`; default `active` on a new project), `links` (a list of `{site, url}`, the same rules as the profile links of `set_person`; an empty list clears it), `add_members` (`[{person_id, role?, start_date?, end_date?}]`) and `end_members` (`[{person_id, end_date?}]`, the end date defaults to today).

Output: `{created, project: {id, name, description, status, links?}, members: [{link_id, person, role, start_date, end_date, current}], added: [EntityRef], ended: [EntityRef]}`. The `link_id` of a `members` entry is the ID of the stored link. `added` and `ended` hold the relation IDs.

- A new project needs a name, and it gets the default label of the key. With `labels`, the new project gets the labels of the list instead. A label name the key does not hold gives `not_found`, the same as a name that is no label. A call that changes a project, or a call that the name guard returns, gives `invalid_input` for `labels`. A bot cannot change the labels of a record; a person changes them in the web app. A visible project with the same name (case and accents ignored) fails with `invalid_input`, and the message gives the ID, as `set_place` does. A hidden project does not count, so the answer leaks nothing.
- A person that the key cannot see, in `add_members` or `end_members`, gives `not_found`, the same as an unknown ID. A hidden project ID gives `not_found` too.
- `end_members` needs an open `member_of` link, or it fails with `invalid_input`, as in `set_place`.
- A member in `add_members` with an `end_date` gets a new ended link, a past link, with the role, the start date and the end date. The open link of the same person stays as it is. The guard of `add_relation` decides, and a past link that overlaps the open link fails with `invalid_input`. So does an `end_date` before the `start_date`. A past link does not show in the `members` of a `get_project` call without `include_ended`.
- The key needs write access. It needs the field group `relations` only if the call gives members, and `properties` only if the call sets or clears `links`.
- A repeat call that changes nothing writes no audit row. The audit rows: one for the project, one for each member link.
- Example:

```json
{"tool": "set_project", "arguments": {"name": "Harbor Bridge", "description": "A planning tool for the harbor club", "status": "active", "links": [{"site": "website", "url": "https://harbor-bridge.example.org"}], "add_members": [{"person_id": "…jan…", "role": "founder"}]}}
```

### `find_project`

Input: all optional. `query` (part of the name, fuzzy), `status` (one of the three words) and `limit` (1 to 50, default 10).

Output: `{items: [{project: {id, name, description, status, links?}, score?}], count}`. The project sits under `project`. `links` are present only with the field group `properties`. `score` is present only with a `query`. With a `query`, the best match comes first. Without a `query`, the projects are in name order. A call with no input lists all the visible projects.

- A search with a `query` and no result goes to the miss log, with the tool name `find_project`. A call without a text query writes no row.
- Example:

```json
{"tool": "find_project", "arguments": {"query": "harbor"}}
```

### `get_project`

Input: `project_id`, a project ID. Optional: `include_ended`.

Output: `{project: {id, name, description, status, links?}, notes_count?, follow_ups?, members: [{link_id, person, role, start_date, end_date, current}]}`. The `link_id` of a member entry is the ID of the stored link. `links` are present only with the field group `properties`.

- `notes_count` is the number of the notes about the project that the key may read, with the note rule of [scopes.md](scopes.md#notes), as in `get_person`. It is present whenever the key has the field group `notes`. A key without the field group has no `notes_count`. The field is absent, not zero. The bot reads the notes with `search_notes` and the `about_id` of the project.
- `follow_ups` is the open follow-ups that link the project (v0.40.0, the follow-up plan), at most five, the oldest due date first, with the note rule of [scopes.md](scopes.md#notes), as in `get_person`. The list has no count, so it gives no sign of a hidden follow-up.

- The default list holds the current members, with the definition in [data-model.md](data-model.md#the-definition-of-current). `include_ended` adds the ended members.
- A hidden ID gives `not_found`, the same as an unknown ID. The list holds only visible members, and it has no count (see [scopes.md](scopes.md#the-leak-rule-for-derived-relations)).
- The tool has no `person_id` input. The overlap question, "who was at the place at the same time", is a question of a place, not of a project.
- Example:

```json
{"tool": "get_project", "arguments": {"project_id": "…"}}
```

### `suggest`

Input:

| Field | Meaning |
|---|---|
| `type` | `category`, `missing_tool`, `data_correction`, `unclear_description` or `erasure_request`. |
| `text` | The short text, at most 1000 characters. For `category`, the word itself in the category form. |
| `linked_ids` | Optional. The IDs of the entities that the text names. For `category`, the place that waits for the word. |

Output: `{created, suggestion: {id, type, text, status, linked}}`. `linked` holds the short form of each named entity. `status` is `open` in the answer of the tool.

- A repeat call that matches an open row of the same key (same type, text and links) returns that row with `created: false`. The store writes no audit row for it.
- A `category` text outside the form, a text over 1000 characters, an unknown type or a key without write access gives an error. The codes are stable: `invalid_input`, `invalid_input`, `invalid_input` or `read_only`.
- A link to a hidden or unknown entity gives `not_found`. The store writes nothing for a failed call.
- The audit row of the send has the tool name `suggest`. The audit row of the decision has the name `resolve_proposal`, the name of the later MCP tool (see [Planned tools](#planned-tools)).
- The description of the tool stays short, under 350 characters. A small model reads the description.

### `vocabulary_list`

Input: `scheme` and `language`, both optional. Without a scheme, the answer lists the schemes. With a scheme code, the answer holds the scheme and its active terms. With `language` (a language code, for example `nl`), the labels and the alternatives of the other languages go out.

Output without a scheme: `{schemes: [{code, label, definition, term_count}]}`. The schemes are `place_category`, `role`, `label`, `relation_predicate`, `relation_qualifier`, `source_kind` and `suggestion_type`. `term_count` is the number of terms the key sees.

Output with a scheme: `{scheme: {code, label, definition}, terms: [{code, label, definition, labels, alternatives, broader}]}`. `label` is the English preferred label, the code when the store has no other. The four terms of the scheme `source_kind` have an English preferred label since migration 0035. `from_person` is "told by the person", `web` is "from the web", `other_person` is "told by another person" and `import` is "from an import". `labels` maps a language to its preferred label, and `alternatives` maps a language to the list of its alternative labels. `broader` is the code of the broader term, or `null`. The term holds no `id`, no `sort_order` and no `is_active` (v0.21.0): the answer is for the tools, and the web page reads the table directly.

- The call needs no field group and works for a read-only key.
- A key sees a term of the `label` scheme only if it holds the label that the term names (see [scopes.md](scopes.md#the-label-scheme)). The list and the count hold no other term.
- A scheme code that is not in the store gives `not_found`, the same as for an unknown ID.

## GDPR step 3 tool schemas (v0.27.0)

### `record_notice`

Input: `person_id` and `given_on` (`YYYY-MM-DD`, the day the person got the notice). `channel` is how the person got the notice, for example `mail` or `phone`; the store keeps the lower case. Optional: `text` (up to 2000 characters), the notice in a short text.

Output: `{person: EntityRef, closed}`. `closed` is the number of notices the call closed.

- The key needs write access. A hidden or unknown `person_id` gives `not_found`, the same as an unknown ID. A forgotten person gives `invalid_input`, the same as any other write to a forgotten person. A `given_on` after today and an empty `channel` give `invalid_input`.
- The call closes the open notices of the sources of the person the key can see: a source of the kind `web` or `other_person` with no notice yet gets `notice_given_on` (the GDPR plan, part 3). A source the key cannot see keeps its open notice, with the leak rule of step 2: a source shows only where its value shows. `closed` counts only the closed notices.
- The deadline of a notice, `notice_due`, is set on a write of the source: `obtained_on` plus the `notice_days` of the policy of a label of the person. A person with two labels with a policy gets the shorter period. A source written before the policy has no deadline, and a policy that comes later gives no deadline to an existing source (decision 5 of the plan).
- The day, the channel and the text go to the audit row of the call (the tool name `record_notice`), where the plan gives no place of their own. A call that closes nothing writes the row too, with the count `notices: 0`. The store keeps no text of the policy itself; the policy of a label is set by the operator with the CLI `policy set` or on the admin page of the label. Both replace the full row: a value not given is cleared.

### `review_due`

Input: an optional `kind`, one of `notice_due`, `notice_overdue`, `review_no_contact`, `review_web`, `proposed`, `erasure_request`, `follow_up_due` or `follow_up_overdue`; without a kind, the list has all the kinds. Optional: `limit` (a number above zero, default 20).

Output: `{items, count}`. Each item has `name`, `kind`, `date` (`YYYY-MM-DD`), `label` (the label that the key holds, or nothing) and `note` (the follow-up item only: the note with the ID for `closes`). `count` holds the number of the items. The list gives the oldest date first, for all kinds; a tie sorts by the name, then by the kind. The limit keeps the first items of the order.

- A read tool. The bot calls it when the user asks what is due (the GDPR plan, part 5). The page of the web app and the tool give the same items: both call the same function of the store.
- The kinds fire by the rule of the plan: `notice_due` is an open notice with a deadline in the coming 7 days; `notice_overdue` is an open notice after its deadline; `review_no_contact` is the last contact older than `review_no_contact_days` and no review after that day; `review_web` is a web value older than `review_web_days` and no review after that day; `proposed` is a value with the status `proposed`; `erasure_request` is an open suggestion of the type `erasure_request`; `follow_up_due` is an open follow-up with the due date today or in the coming 7 days (v0.40.0, the follow-up plan); `follow_up_overdue` is an open follow-up after its due date. A key without the field group `notes` gets no follow-up item and no count of it, as the notes of `get_person`.
- The day of a review is `reviewed_on` on the person; the review periods count from that day. A person with no last contact counts `review_no_contact` from the day the record was made.
- The policy of a person is the effective policy: the shorter period of each rule of its labels. An item names only a label the key holds, as the purpose error of step 3: a label the key does not hold is not named.
- The tool never returns an item about a hidden person, and it gives no count of hidden items. The item holds no ID, as the bot shows the name and finds the person by the name. A follow-up item names the first linked person, or the first linked project, with the description of a person without a name. A follow-up the key cannot read, or that links a hidden entity, gives no item and no count, as the note rule of [scopes.md](scopes.md#notes) hides the note.

## Review tool schemas (the key-kind plan, part 4)

### `review_action`

Input:

| Field | Meaning |
|---|---|
| `person_id` | The person to review. |
| `action` | `keep` or `confirm`. |
| `field` | For `confirm`: the field of the value, as `get_person` gives it in `sources`. |
| `item` | For `confirm`: the item of the value, as `get_person` gives it in `sources`. |
| `requester` | Set by the gateway. Do not set it. |
| `requester_proof` | Set by the gateway. Do not set it. |

Output: `{action, person, reviewed_on}` for `keep`, and `{action, source, status}` for `confirm`.

- `keep` sets `reviewed_on` to today, as the Keep button of the review page. `confirm` sets the status of the source to `confirmed`, as the Confirm button. Both use the same service functions as the buttons, so the rows are the same.
- The store allows the call only when all of these are true: the key has the kind `agent` and the access `write`; the store verified the requester (the key has a public key, and the proof is valid); the requester is a Telegram ID that matches a person; that person is the person of an active key of the kind `person` with the role `admin`; that person key and the bot key both see the target person. A `bot:` requester maps to the person of a store key, and a key of another bot can hold the admin as its person, so a review asked over a bot would count as the review of that admin; `bot:` and `schedule:` requesters give `forbidden`, as a `telegram:` ID that no person has.
- A call without a verified requester gives `invalid_input` with a text that tells the bot and the operator what to do. If one of the other rules is false, the tool gives `forbidden` with a text that names no person and no key. The bot tells the user the text and does not retry.
- While an erasure request is open, the store refuses the call, as each other write about the person.
- The audit row has the tool name `review_action`, the action, `on_behalf_of` and `requester_verified`.

Each write tool has the two inputs `requester` and `requester_proof` (the key-kind plan, part 3). The gateway sets them through the plugin `people-requester`; the model never sets them. The store verifies the proof of the gateway (see the plan, "The proof"). A Telegram ID that more than one person has matches no one, so the store never guesses which of them asked. The audit row gets `on_behalf_of`, `requester_verified` and `requester_key`. The audit page and the CLI show "key for person, set by the gateway", "said by the client" or "not given"; the name of the person shows only to a key that sees the person.

## Rules for all tools

- A new entity gets the default label of the key (see [scopes.md](scopes.md#new-entities)).
- A write about an entity outside the scope becomes a pending proposal (see [scopes.md](scopes.md#writes-outside-the-scope)). The tool returns the same answer whether or not the hidden entity exists.
- Every write goes to the audit table: who, when, which key and which note.
- Every search with a text query and no result goes to the miss log (see [Phase 1 tool schemas](#phase-1-tool-schemas)). The operator reads it with `kenweave misses list`.
- A tool returns IDs with each entity, so that the next call can use the ID instead of a name.
- The server keeps no state between calls. LiteLLM opens a new MCP session to the server for each tool call, so a session holds nothing that the next call needs.
