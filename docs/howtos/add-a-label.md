# Add a label

A label is a group of people. A person can hold more than one label. A key holds labels, and the key can see a person when the person holds one of the labels of the key (see [scopes.md](../scopes.md)). Use this how-to when a group of people appears that the existing labels do not cover.

The commands run inside the store environment. For a Docker install, they run with `docker exec`, as in the examples below.

## 1. Make the label

```
docker exec <store container> kenweave labels add acquaintance
Label 'acquaintance' made.
docker exec <store container> kenweave labels add work
Label 'work' made.
```

A label exists in the store, but no key can see it yet, and no person holds it.

## 2. Grant the label to keys

Each key that must see the people of the group gets the label. One command per key and per label:

```
docker exec <store container> kenweave keys grant --name owner --labels acquaintance
Labels added to key 'owner'.
docker exec <store container> kenweave keys grant --name owner --labels work
Labels added to key 'owner'.
docker exec <store container> kenweave keys grant --name family-bot --labels acquaintance
Labels added to key 'family-bot'.
```

A key that does not get the label cannot see the people of the group. This is how you keep a group private from one bot and open to another.

## 3. Check

```
docker exec <store container> kenweave labels list
docker exec <store container> kenweave keys list
docker exec <store container> kenweave labels entities --name work
```

`keys list` shows the labels, the default label and the field groups of each key. `labels entities` lists the entities of a label with their type, their ID, their name and their other labels. The labels page of the web app shows the same list.

## Rename a label

Give a label a new name when the old name is confusing. The people and the keys keep the label, because they link to its ID, not to its name.

```
docker exec <store container> kenweave labels rename --from household --to family-circle
Label 'household' is now 'family-circle'.
```

The command refuses a name that another label already has. The vocabulary list `label` names each label by its name, so its word and the English label of the word change too. After the rename:

1. Open the Vocabulary page of the web app, and open the list "Labels".
2. Change the definition of the word, because it still names the old label.
3. Change the Dutch and Hebrew labels, if they still name the old label.

A key keeps its default label after a rename, also when the default is the renamed label.

## Fix a wrong label on a record

A record can hold a label that does not fit. A new record of a bot gets the default label of its key, and that label can be the wrong one. Find the record with `labels entities`:

```
docker exec <store container> kenweave labels entities --name family
person	9f1c2a4e-0b3d-4c5e-8f7a-1b2c3d4e5f6a	Sam Van Beek	labels=family
```

Then replace the labels of the record with `labels set`. The command sets the full list of labels of the record, so list the labels you want on the record:

```
docker exec <store container> kenweave labels set --entity 9f1c2a4e-0b3d-4c5e-8f7a-1b2c3d4e5f6a --labels family-circle
Labels set for entity 9f1c2a4e-0b3d-4c5e-8f7a-1b2c3d4e5f6a.
```

The command refuses an empty list and an unknown entity. The entity ID comes from the output of `labels entities` or from a page.

## Take a label away from a key

A key holds a label that it should not hold. Remove the label with `keys revoke`, one command per key and per label:

```
docker exec <store container> kenweave keys revoke --name <key name> --labels <label>
Labels removed from key '<key name>'.
```

The store refuses the default label of a key, because a write key needs it for the new records it makes. Grant one more label and change the default, or disable the key. The store also refuses the last label of a key, because a key without labels sees nothing.

## What changes for the users

- **The web app.** The label picker offers only the labels of the key. The new label appears in the picker after the grant.
- **New people.** An entity that a key creates gets the default label of that key. The new label is not a default, so nothing changes until a person gets the label.
- **The leak rule.** A relation comes back to a key only when both ends are inside the visible set of the key (see [scopes.md](../scopes.md#the-leak-rule-for-derived-relations)). So when a bot must answer "the father of <child>", both the child and the father need a label that the bot holds.

## The case behind this how-to (2026-11-20)

The store had the labels `family`, `friends` and `household`. The owner wanted two more groups: the people of the daily world (the gym, the school, the daycare) and the professional contacts. The decision:

- Two labels, not more: `acquaintance` and `work`. A person who is a coworker and a friend holds both.
- One label for all professional contacts. The role (coworker, customer, supplier) goes into the relations and the notes, not into a label. This keeps the store a people store, not a business CRM.
- The family bot gets `acquaintance`, because the people of the daily world belong to the world of the family, and the leak rule needs the class child and the father inside the scope of the bot.
- The family bot does not get `work`, so the professional contacts stay private. One label, one rule.
- The people bot gets both labels when its key is made. Its key must also choose a default label at creation (`keys add --default-label ...`), because each write key needs one.
