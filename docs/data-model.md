# Data model

This document describes how the people store keeps people, places, relations, events and notes. The main rule is: the store keeps each fact one time.

## Why not contact cards

Google Contacts and CardDAV keep one card (vCard) per person. Each shared fact must go on each card:

- A relation goes on two cards. "A is the parent of B" goes on card A, and "B is the child of A" goes on card B.
- A home address goes on the card of each person in the house. A family of four needs the same address four times.

The cards can then disagree. A bot that reads one card can also get the direction of a relation wrong.

## The model: a graph

The store is a graph. Each node is an entity: a person, a place, a project, an event, a note or a label. The type `organization` went away on 2026-11-19 (see [Places and households](#places-and-households)). Each edge is a relation between two entities.

### People

A person has:

- A name, and nicknames in each language.
- The parts of the name (v0.41.0, the name parts plan, migration 0029): `given_name`, `middle_name` and `family_name`, three optional text columns on the person. The parts follow the name: they are visible to every key that sees the person, without a field group. The vCard export writes the N line from the parts, and the import fills them from the N line (see [vcard.md](vcard.md)). A forget, a delete and a redact clear the parts with the name.
- A birthday. If only the day and month are known, the store keeps them in `properties.birthday_no_year` in the form `--MM-DD`. The `birthday` column is a `date`, so it needs a year. The tools show and take both forms in one field `birthday`: `YYYY-MM-DD` or `--MM-DD`.
- A death. A full date goes into the column `death_date` (`date`). If only the year is known, `properties.died` holds the year `YYYY`. If the death is known but not the date, `properties.died` holds the word `unknown`. The store keeps one of the two, never both: a new value in one form clears the other. The tools show and take the three forms in one field `died`. A person with a value in `died` is deceased, and the answers say `deceased: true`. A death does not end a relation. The kinship words stay, so a man who died is still the father. The death must not be in the future, and must not be before the birthday (a year counts as the year of the death). A birthday without a year has nothing to compare. The field group `birthday` covers `died` and `deceased`.
- Channels: the ways to reach the person (see [Channels](#channels)).
- Aliases: the names that other people use for this person (see [Aliases](#aliases)).
- The day of the review, `reviewed_on` (v0.28.0, the GDPR plan, part 5): the day the user kept the person on the review page. The review periods of the policy count from that day: a review after the reference day clears the item, a review before it does not. The store keeps no other day of the review.

A person can have no name. The bot can keep a person with only a description, for example "the father of <child> from the daycare". When the user learns the name, the bot adds it to the same record. If two records are the same person, the bot merges them with `merge_person`.

### Places and households

A place is one entity type, `place`. A place has a name, an optional category and an optional address. The category is a term of the vocabulary scheme `place_category`, for example `daycare`, `school`, `gym` or `other` (see [Vocabulary](#vocabulary)). Decided on 2026-11-19 in [places-plan.md](plans/done/places-plan.md). Updated on 2026-11-22: before that day, this section described a separate type `organization`.

A household is a place with the category `household`. It has one address. Each person of the household has a relation `lives_at` to it. After a move, the user changes one record. The tool `set_household` writes a household, and `set_place` writes the other places.

A person can live at more than one household, for example a child of divorced parents. A `lives_at` relation can have a start date and an end date.

### Roles at a place

A person links to a place that is not a household with `member_of`. The link has a free role, for example "trainer", "teacher" or "pupil". The role is a property of the relation, not of the person. If the role matches a term of the vocabulary scheme `role`, the store keeps the code of that term. A role that matches no term stays as free text, in lower case with single spaces. A search by role also matches the labels of the term in other languages, for example a Dutch or a Hebrew word for "teacher".

### Projects

A project is one entity type, `project`. A project is not a place: it has no address and no category. A project has a name, a description with the goal, a status and links.

| Part | Where it lives | Rule |
|---|---|---|
| `name` | The `display_name` column, as for every entity | A new project needs a name. |
| `description` | `properties.description`, the goal | Free text. |
| `status` | `properties.status` | A closed list in the code: `active`, `paused`, `ended`. A write with another word fails with `invalid_input`, and the error lists the three words. |
| `links` | `properties.links` | A list of `{site, url}` with the same rules as the profile links. |

The `name`, the `description` and the `status` are visible whenever the project is visible, as the category of a place. The `links` need the field group `properties`.

A person links to a project with `member_of` and a free role, as for a place, for example `founder`, `developer` or `advisor`. The tools are `set_project`, `find_project` and `get_project` (see [mcp-tools.md](mcp-tools.md#set_project)). Added on 2026-11-24, decided in [network-plan.md](plans/done/network-plan.md).

### Relations

The store keeps each relation one time, for example `A —parent→ B`. A relation has:

- A subject, a predicate and an object.
- An optional qualifier: `biological`, `adoptive`, `step` or `foster`. An empty qualifier means "unknown". The list is closed. A new qualifier needs a schema migration.
- An optional start date and end date. A divorce ends a `spouse` relation, and a break-up ends a `partner` relation. It does not delete it.
- A source: the note or the person that gave the fact.

The store knows the reverse pairs. `parent` and `child` are a pair. `spouse`, `partner` and `sibling` are symmetric: they go both ways. A query for the children of A finds the relations where A is the parent. The store does not keep a second relation for the reverse.

Phase 0 supports these predicates. The store keeps the first name of each pair and swaps subject and object if a caller gives the second name.

| Predicate | Reverse | Symmetric | Between |
|---|---|---|---|
| `parent` | `child` | no | person, person |
| `spouse` | `spouse` | yes | person, person |
| `partner` | `partner` | yes | person, person |
| `sibling` | `sibling` | yes | person, person |
| `friend` | `friend` | yes | person, person |
| `knows` | `knows` | yes | person, person |
| `lives_at` | `has_resident` | no | person, place |
| `attends` | `attended_by` | no | person, event |
| `member_of` | `has_member` | no | person, place or project |
| `met_at` | `met_here` | no | person, event or place |
| `held_at` | `hosts` | no | event, place |

Updated on 2026-11-28: `partner` is a couple that is not married (migration 0020). It has a start date and an end date like `spouse`, and it is current in the same way: with no end date, or with an end date that is not in the past. The kinship word is "partner" for every gender. It is a plain relation. No derived relation reads it: a partner of a parent is not a step-parent, the children of a partner are not step-children, and a partner gives no in-laws. When two partners marry, end the `partner` relation and add a `spouse` relation. A path of `how_related` can go through a partner, so the sentence can say "A is related to B through C", but the relation name stays empty.

Updated on 2026-11-24: `member_of` takes a place or a project (migration 0015). The `friend` and `knows` row: `friend` marks a real friend, and `knows` stays an acquaintance. Classmates and teammates need no relation, because they share a `member_of` link to the same place (migration 0014).

Updated on 2026-11-22: `attends` is for events only, and `member_of` and `held_at` take a place. The migration of 2026-11-19 changed each `attends` link of a person to a place into `member_of` with the role `pupil`.

Use the names of [schema.org Person](https://schema.org/Person) for the base relations where possible: `parent`, `children`, `spouse`, `sibling`, `knows`, `address`, `memberOf`.

### The definition of current

The store uses one definition of "current" in every query. A link is **active on day D** when both checks hold. The same definition gives the `current` flag of `get_person` and `get_place`, the overlap of `get_place` and the date of `related` and `how_related`:

- The start date is empty, or the start date is on or before D.
- The end date is empty, or the end date is on or after D.

So a link is active on its end date. A link with a start date after D is not active on D. The definition lives in one place in the code: the function `active()` in `src/kenweave/periods.py`. Every query builds its filter from that function, with the day as a parameter.

The store uses one clock. The function `today()` in the same module gives the day of the store, and the SQL uses no `current_date` of Postgres. The writes use the same day: `end_relation` without a date sets today, and `add_note` without a date sets today. The flag, the filters and the writes agree on the day.

The read tools compute the `current` flag with the same function. A client that reads the flag does not compare dates.

### The overlap at a place

The question: who was at the place at the same time as person X? The example: the teacher of a child in the year that the child was at the daycare. The tool `get_place` answers it with the input `person_id` (see [mcp-tools.md](mcp-tools.md#get_place)).

- A stay at the place is a `lives_at` or a `member_of` link from the person to the place. The stay of a person at the place is the union of the period links of the person to the place.
- A member is in the result when two things hold. The stay of the member overlaps the stay of the person, and the member is not the person.
- Two stays overlap when `stay_A.start <= stay_B.end` and `stay_B.start <= stay_A.end`. A missing start date means "from the start", and a missing end date means "still there". A missing date does not limit the stay, so a stay without dates overlaps every stay of the person at the place.
- A person without a link to the place gets an empty list. A hidden person or place gives `not_found`, the same as an unknown ID (see [scopes.md](scopes.md#the-leak-rule-for-derived-relations)).

### Derived relations

The store calculates other relations from the base relations. The store supports this set:

| Derived relation | Definition |
|---|---|
| grandparent | The parent of a parent. |
| grandchild | The child of a child. |
| parent's sibling | The sibling of a parent (uncle or aunt). |
| sibling's child | The child of a sibling (nephew or niece). |
| cousin | The child of a sibling of a parent. |
| half-sibling | A person who shares at least one parent with this person, where each of the two has a parent that the other does not have. |
| step-parent | A parent with the qualifier `step`, or the spouse of a parent who is not a parent of this person. |
| step-child | A child with the qualifier `step`, or a child of a spouse who is not a child of this person. |
| step-sibling | The child of a step-parent who shares no parent with this person. |
| step-grandparent | A step-parent of a parent, who is not already a grandparent of this person. |
| step-grandchild | The child of a step-child, who is not already a grandchild of this person. |
| parent-in-law | The parent of a spouse. |
| grandparent-in-law | The grandparent of a spouse. |
| child-in-law | The spouse of a child. |
| grandchild-in-law | The spouse of a grandchild. |
| sibling-in-law | The spouse of a sibling, or the sibling of a spouse. The spouse of the sibling of a spouse is not a sibling-in-law. |

Step-parent and the in-law relations go through a `spouse` relation, and never through a `partner` relation. They use only spouse relations that are active on the reference day, with the definition in [The definition of current](#the-definition-of-current). After a divorce, the parent of the ex-spouse is no longer a parent-in-law, and the ex-spouse of a child is no longer a child-in-law. A step-parent with the qualifier `step` on a `parent` relation stays a step-parent, because that relation has its own dates.

In derived relations, "parent" means a `parent` relation with any qualifier except `step`, or with no qualifier. A `parent` relation with the qualifier `step` counts only for step-parent, step-child, step-sibling, step-grandparent and step-grandchild. So a step-parent is not a parent-in-law.

In derived relations, "sibling" means an explicit `sibling` relation, or two people who share at least one parent. An explicit `sibling` relation covers the case where nobody knows the parents.

The store does not keep derived relations. It calculates them at query time with a recursive SQL query. The tool `how_related` uses the same queries to name the relation between two people (see [mcp-tools.md](mcp-tools.md#how_related)). The leak rule in [scopes.md](scopes.md) applies to each derived relation.

### Gender

The gender of a person is `male`, `female`, `other` or empty. Empty is the default. The store must not guess a gender from a name.

Words such as "father", "mother", "uncle" and "aunt" add the gender to a relation. The tools use these words only when the gender is `male` or `female`. For `other` and empty, the tools use the neutral word, for example "parent" or "parent's sibling".

### Context links

Context links connect people to places, projects and events:

- `member_of` links a person to a place or a project with a role, for example a child to a daycare with the role `pupil` (see [Roles at a place](#roles-at-a-place) and [Projects](#projects)).
- `attends` links a person to an event.
- `met_at` links a person to the event or the place where the user met the person.

The base relations also link people outside the family. For example, a `parent` relation can link a parent from the daycare to their child.

### Events

An event is a record with a name, a date, a place and the people who were there. It follows [schema.org Event](https://schema.org/Event). Examples: a birthday party, a parents' evening, a conference.

The store keeps the date and the end date in `properties` as `YYYY-MM-DD` text. The place is the relation `event —held_at→ place`. Each person who was there has the relation `person —attends→ event`. A relation has foreign keys, scope rules and audit rows, and a `place_id` in `properties` has none of these.

### Notes

A note is a record with:

- A date.
- The source: who told it.
- The exact text.
- Links to the people, places and events that it is about.
- A due date, when the note is a follow-up.

A user gives a note to the bot on purpose. The bot keeps the exact text and shows the user what it saved, so the user can fix a mistake.

The links say what a note is about. The label of a note is its audience, and it says which key reads it (see [scopes.md](scopes.md#notes)). A key sees a note only if it sees every linked entity and it holds one of the labels of the note. `add_note` takes an optional `audience`, and the web app chooses the audience when a person makes a note and changes it later (see [mcp-tools.md](mcp-tools.md#add_note)). Updated on 2026-11-23.

A note with a due date is a follow-up (v0.40.0, the follow-up plan): the bot wants to do something for a person or a project after the due date. The due date goes in `due_on`, and it is a `date`, as the column of a value with a type. A follow-up is open until another note closes it: the closing note gets the ID of the follow-up in `closed_by`, and the follow-up keeps its due date. When the call gives no audience, the closing note gets the label of the follow-up, so it is visible to the same keys. The visibility rule of a note applies to the follow-up and to the closing note. A follow-up needs a person or a project in its links, and a note with a due date that is only about a place or an event is a note, not a follow-up. The due list (v0.27.0, the GDPR plan, part 4) lists an open follow-up with the kind `follow_up_due` when the due date is today or in the coming 7 days, and with the kind `follow_up_overdue` when the due date is past. The list gives the oldest date first, for all kinds. A note with a due date is not a contact: it does not move `last_contact`, and the closing note counts as a contact like each other note. Updated on 2026-12-09.

The store does not take facts from chats with an LLM. Some memory systems for agents do this. For family data, we want facts that a person entered and checked.

### Suggestions

A suggestion is a row in the table `proposals`, with `kind = 'suggestion'`. It has:

- A type: `category`, `missing_tool`, `data_correction`, `unclear_description` or `erasure_request`. A new type comes with a migration of the check, not with a new tool. For `erasure_request` (the GDPR plan, part 7), the person is in `linked_ids`; while the request is open, the store refuses each write about the person through the tools, with an error that names the open request. The web app can still write, so the user can act.
- A short text of at most 1000 characters. The bot writes it, and it can copy text from a mail or a chat. A page escapes it, and an agent that reads suggestions later treats the text as data, not as instructions.
- Links to the entities that the text names, in the table `proposal_links`.
- A status: `open`, `accepted`, `declined` or `closed`. A row leaves `open` one way.
- The key that sent it, the key that decided it and the times.

The table `proposals` is one table for two things. A pending proposal (a write outside the scope of a key, or a share between users) is a row with the kind `write`, `change` or `share`. Its structured write goes in the column `payload`, and the text description of the hidden entity goes in `text`. The statuses, the visibility rule, the review page and the service functions are the same for both (see [docs/plans/done/feedback-plan.md](plans/done/feedback-plan.md), section 9, and [multi-user-design.md](multi-user-design.md)).

### Aliases

An alias is a name that the family uses for one person. For example, "Opa <name>" is the Dutch grandfather and "Saba <name>" is the grandfather in Israel. The children use these names, and the parents use them with the children.

An alias is not a translation of "grandfather". It belongs to one person, with the language and the people who use it.

### Channels

A channel is a way to reach a person: phone, WhatsApp, Telegram or mail. A person can have one preferred channel.

Later, a bot can call or send a message to a person through a channel. Nobody needs to look in the address book of a phone.

### Countries

An address stores the country as its ISO 3166-1 alpha-2 code, for example `NL` or `IL`. Decided on 2026-11-18, because the first real data had both "NL" and "Netherlands".

- The table `countries` holds 250 countries with their English, native and translated names, a few aliases such as "USA" and "Holland", and the phone code. It is reference data, like `reverse_pairs`: it has no labels and no audit rows.
- Each address write turns the country into the code. It accepts the code or the ISO 3166-1 alpha-3 code. It also accepts a name in English, Dutch, the native language or another listed language. It ignores case, accents and a "the" at the start. An unknown country fails with `invalid_input`. A country that the store has already stays, also when it is not a known code. So a change of the street does not fail on an old value.
- If a name fits more than one country, there is no match. A few translations in the list name two countries.
- An address in an answer also has `country_name`, the English name of the country.
- The list comes from `data/countries.csv`. See `data/README.md` for the source and for how to update it.

### Address

An address has the keys `street`, `unit`, `postal_code`, `city` and `country`. Decided on 2026-11-23 in [web-batch-plan.md](plans/done/web-batch-plan.md), because one street can hold two households in different flats.

- `unit` is the flat or apartment number, for example `402`. It is optional, and an empty key stays out of the JSON, as the other empty keys do.
- The check for a second household compares the street and the unit, and they must be equal. The postal code, the city and the country count only when both addresses have them. A call often gives only the street and the city. The check ignores the case. A country name matches its stored code, as in [Countries](#countries).
- A vCard import fills `unit` from the extended part of the address. That is the second field of the `ADR` line.

### Languages

A name stores its language as an ISO 639-1 code in lower case, for example `he` or `nl`. A label of a vocabulary term does the same. Decided on 2026-11-22, because a free text field kept `Hebrew`, `heb` and `IL` as they came. A later `remove_names` with `language: "he"` did not match them.

- The table `languages` holds 183 languages. Each has the code, the ISO 639-2/T code, the English name and the native name. It also has the names in Dutch and Hebrew, and a few aliases such as `iw` and `Ivrit`. It is reference data, like `countries`. It has no labels and no audit rows.
- The columns `names.language` and `vocabulary_term_labels.language` have a foreign key to `languages.code`. The database refuses a wrong code. The column of a name can be empty. It means "unknown".
- Each name write turns the language into the code. It accepts the code, the three-letter code, or a name in English, Dutch, Hebrew or the native language. It ignores case, accents and the Hebrew vowel marks. An unknown value fails with `invalid_input`. A country, for example `IL` or `Israel`, gets a hint to use the code of a language.
- If a value matches more than one language, there is no match. The message lists the languages. A code wins over a name. A value that is a language code and a country code, for example `se`, is the language.
- `country_code` and `language_code` use one shared function, `unique_best_match`, to pick the best kind of match.
- There are no variants: `pt-BR` and `en-GB` are out of scope. A language with no two-letter code needs a migration that adds a row with its ISO 639-3 code.
- The list comes from the Unicode CLDR. See `data/README.md` for the source, the licence and how to update it.

### Labels

A label is a group, for example "Family Israel". A person can have more than one label. Scopes use labels to give an agent access to a group (see [scopes.md](scopes.md)).

Since step 3 of the multi-user plan (migration 0032) a label has a kind. The table `label_access` holds the kind and the owner: a `private` label has one owner user, and a `shared` label has a member list in `label_members`, with the role `admin` or `member` for the label. A user joins a shared label through an invite in `label_invites`, which the user accepts. The backfill of 0032 turns a private label of the admin user into a shared label when a key of another user holds it, gives the owner the role admin and each holder the role member, and stops on a name clash of the shared names.

### The policy of a label

A label can carry a policy (v0.27.0, the GDPR plan, part 2). The table `label_policies` has one row per label with a policy, with the numbers of the policy: the review after a number of days without contact, the review of a `web` value after a number of days, the deadline of a notice in days, the flag that a `web` source needs a purpose, and the link to the policy of the user. The operator sets the row with the CLI `kenweave policy set` or on the admin page of the label. Both replace the full row: a value not given is cleared. The store makes no row by itself, and it keeps no text of the policy: a label without a row has no reviews and no deadlines. A person with two labels with a policy gets the shorter period of each rule.

A label with a policy gives items that are due (v0.28.0, the GDPR plan, part 5). One function, `due_items` of `compliance.py`, lists them, and the tool `review_due` and the review page `/review` show the same items. The kinds are the notice that falls due in the coming seven days or is overdue, the review after days without contact (from the day the record was made when the person has no last contact), the review of a `web` value after days, a value with the status `proposed`, and an open erasure request. The day of a review is `reviewed_on`, and a review after the reference day clears the item. A person without a policy, or hidden from the key, gives no item and no count.

### Vocabulary

The store keeps the word lists it uses as controlled lists. They are the place categories, the roles, the labels, the relation names, the qualifiers and the suggestion types. Each list is a **scheme**. Each word of a list is a **term**. A term has a code, a definition and labels in one or more languages. A language can have a preferred label and alternative labels. The tools and the web app work with the code. The label and the definition say what the word means (see [mcp-tools.md](mcp-tools.md#vocabulary_list)).

The scheme `place_category` replaces the table `categories` (decided on 2026-11-19). The other lists keep their storage as it is. There are six schemes: `place_category`, `role`, `label`, `relation_predicate`, `relation_qualifier` and `suggestion_type`. The tool `vocabulary_list` reads them. The scheme adds the words that a bot and a person need. Before a write, the store resolves a word to a term. The match ignores case, accents, the Hebrew vowel marks and the Hebrew final letters (a final form matches its normal form, updated on 2026-11-22). A maqaf between two words becomes a space, so the two words stay two words. A word that covers more than one term of a scheme covers none. Two active terms of one scheme do not share a normal form.

## Storage

The store uses Postgres only. There is no SQLite mode. It has three core tables:

| Table | Content |
|---|---|
| `entities` | One row per person, place, project, event, note or label. Typed columns hold the common fields: type, name, gender and birthday. A `properties` JSON column holds the rest. |
| `relations` | One row per relation: subject, predicate, object, qualifier, start date, end date and source. |
| `reverse_pairs` | One row per predicate pair, for example `parent` and `child`, and a flag for symmetric predicates. |

These tables support the core:

| Table | Content |
|---|---|
| `names` and `name_users` | Nicknames and aliases, with the language (a code of the table `languages`) and the people who use each alias. A trigram index covers the names. |
| `channels` | The ways to reach a person. One channel can be the preferred one. |
| `entity_labels` | The labels of each entity. |
| `notes` and `note_links` | The text, date and source of a note, and the entities that it links to. A note with a due date is a follow-up: `due_on` holds the due date, and `closed_by` holds the ID of the note that closes it (v0.40.0, the follow-up plan). |
| `keys` and `key_labels` | The API keys and their scopes (see [scopes.md](scopes.md)). Each key belongs to one user (the multi-user plan, step 1, migration 0030), and the key name is unique for each user. A key has the kind `person` or `agent`, and an optional `person_id`: the person record who holds the key, or the owner the bot acts for by default (the key-kind plan, parts 1 and 2). Each user holds one web key (the login, step 2, migration 0031): the flag `is_web_key`, the kind `person`, a random hash that nobody can send, and the store manages it. A session acts through it, and `authenticate` never returns it. The flag `default_lost` (step 3, migration 0032) marks a key that lost its default label because a membership ended: it is read-only until a new default label is set. |
| `users` | The users of the install (the multi-user plan, step 1): the login name in lower case and unique, the optional full name, the role `admin` or `member`, the optional person record and the active flag. The password hash holds an argon2id hash since step 2, the login; a user without a password logs in only with a one-time link. The role lives on the user, not on the key. |
| `web_sessions`, `login_failures` and `login_links` | The login of step 2 (migration 0031): the open sessions (a random token hash, the user and the web key, the idle and absolute ends), the failed logins per name and per address (the locks read these rows when Redis is not set), and the one-time links (a hash, the 24-hour end, the used flag). |
| `label_access`, `label_members` and `label_invites` | The kinds and the members of the labels (the multi-user plan, steps 1 and 3): the kind `private` or `shared` and the owner of each label (step 1, migration 0030); the members of a shared label with the role, the joined day and the ended day, and the invites with their state (step 3, migration 0032). The function `label_usable_by` answers whether a user can use a label, and the triggers of 0032 keep each key inside the labels of its user. |
| `vocabulary_schemes`, `vocabulary_terms` and `vocabulary_term_labels` | The controlled vocabulary (see [Vocabulary](#vocabulary)). One row per scheme, one per term, one per label in a language. The migration drops the table `categories`. The table `vocabulary_label_terms` (step 3, migration 0032) links a term of the scheme `label` to its label by ID, so a rename of one label never takes the term of another. |
| `audit_log` | The audit table. Each row holds the user of its key (the multi-user plan, step 1). The rows of the operator hold no key and no user. |
| `fact_sources` | The source of each value (v0.26.0, the GDPR plan, part 1): the field and the item of the value, the kind, the url, the purpose and the day. The notice of the value (v0.27.0, part 3): `notice_due`, the deadline of the notice, and `notice_given_on`, the day the person got it. A channel source has the number as its item, so the kinds of one number share one source (PR 98). |

A household is a place with `{"category": "household", "address": {...}}` in `properties`. Another place has its category in the same key. Updated on 2026-11-22: the key was `kind` before migration 0007. A person with no name has a `description` in `properties`. A project has the goal in `properties.description` and the status in `properties.status`.

### Where a value lives

The `entities` table has typed columns for `type`, `display_name`, `gender` and `birthday`, and the `properties` JSON column for the rest. The rule for a new value:

- A value gets a typed column when it has a type or a closed domain, and the rules of the store use it. `birthday` is a `date`, and the derived start of a parent relation is date arithmetic on it. `death_date` is a `date` for the same reason: the check against the birthday and the birthday list use it. `gender` is a closed list, and the kinship naming reads it in every derived query to pick the word. `contacted_on` is a `date` (v0.27.0, the GDPR plan, part 4): the day of the last contact, the store keeps the latest date only, and it computes `last_contact` from it with the events and the notes that the key can see. `due_on` is a `date` (v0.40.0, the follow-up plan): the due date of a follow-up, and the due list compares it to the current day. The name parts are text columns (v0.41.0, the name parts plan): the vCard export writes the N line from them, the import fills them, and the merge compares them as fields.
- A value goes into `properties` when the store stores it and shows it, but does not reason over it with typed logic. Examples: `description` (free text, full-text searched), `address`, `vcard_uid`, `birthday_no_year`, `died`, the profile links `profiles`, and the networking fields `interests`, `likes`, `dislikes` and `enrichment`.
- The schema enforces the columns and not the JSON. A `CHECK` keeps `gender` and `birthday` on persons only, and another `CHECK` does the same for `death_date`, and it holds `gender` to the closed list. Postgres checks a column even in a SQL that the code does not write. A value in `properties` has no such rule.

So a column is where a rule lives, and `properties` is where a fact lives.

A recursive SQL query walks the relations. For some hundred people, a graph database is not necessary. A JSON file or the memory of a bot does not scale: the bot must read all of it to find one note.

Each write also goes to an audit table: who wrote it, when, with which key and from which note. The admin pages of the web app write audit rows too. A change of a key names the key (migration 0016 adds the target type `key`).

## Search

- Postgres full-text search finds text in notes, in English and Dutch, and the description of a person with no name.
- Every text comparison goes through the normal form `public.people_norm`. It uses lower case and drops the accents (`unaccent`). For Hebrew it turns the maqaf between two words into a space and drops the vowel marks (niqqud). It also changes the final letters to their normal forms. The name search uses a prefix match on words (`tsvector`) and the `pg_trgm` fuzzy match. A typo or a word in another order still finds the person. It finds nicknames and aliases too. A spelling variant from another script, for example Hebrew, needs a transliteration that the store does not have.
- The store logs each search with a text query and no result, with the key and the other inputs. The operator reads the log with `kenweave misses list`. If these logs show many misses, add a search by meaning with `pgvector`.

## Example: a note from a chat

1. The user tells the bot about a new trainer at the gym, with her name.
2. The bot calls `add_note` with the exact text.
3. The bot makes the person "Dana" with `set_person`. It links her to the place "the gym" with `set_place`, in `add_members` with the role "trainer". The note links to both.
4. The bot tells the user what it saved.

Later, the user asks for the name of the new trainer at the gym. The bot finds the gym with `find_place`. Then it calls `find_person` with `at` set to the gym and the role "trainer". The link that the store saved last comes first. Updated on 2026-11-22: the example used an organization before. If no relation matches, `search_notes` finds the answer in the text. A search by meaning can also find "coach" for "trainer", but we start without it.
