# vCard import and export

The people store does not sync with phones. It reads vCard files on request. The web app exports a person, or a group of people, as a `.vcf` file. The section below is the design of the export.

## No sync with phones

The bot calls and sends messages, so the phones do not need the contacts. There is no sync in either direction. A CardDAV server of our own is much work for little gain.

## Export on request

1. A person asks the bot for a contact.
2. The bot calls `export_vcard`.
3. The bot sends the `.vcf` file in the chat.

The web app exports on request too. The person page has the link "Export vCard" next to "Merge this person with…". The export is a read, and it answers the file for every key that can see the person. The export writes vCard 3.0, the version that the phones import reliably. The writer lives in `src/kenweave/vcard.py`, next to the reader, with no database access, so the tool above can use it too.

The page `/vcard` exports more than one person into one file. It has a table with a check box on each row, and a button that exports all matches of the search and the label filter. The export takes at most 500 people, and it refuses a bigger number with a message. A person the key cannot see, and a forgotten person, are skipped.

On iPhone and Android, a tap on the file opens "Create new contact". For many contacts, the bot makes one `.vcf` file, for example of a label. Google Contacts and the Mac can import it.

Use vCard, not CSV. The iPhone cannot import CSV, and Google uses its own CSV columns.

The export writes full cards. It writes the address of a household on the card of each member. It contains only the fields that the scope of the person allows. Each profile link goes out as `itemN.URL`, with the site as `itemN.X-ABLABEL`. The iPhone reads both. The export writes the profiles only when the key holds the field group `properties`, as for every field. The export writes `ORG` and `TITLE` from the current `member_of` link to a place with the category `company`: `ORG` is the name of the place and `TITLE` the role of the link.

The export writes the N line from the name parts when the person has one of them: `N:family;given;middle;;`. The name stays in `FN`, as the person writes it. Without the parts, the N line splits the name at the first space, as before.

## Import in the web app

The web app imports a `.vcf` file that the user uploads. This is the first way to fill the store. The user sees a preview before the store writes anything.

1. The user uploads the file (at most 5 MB and 2000 cards).
2. The preview lists each card with the possible matches in the store. A match comes from the same `UID`, the same phone number or mail address, or a similar name or alias (`pg_trgm`).
3. The user picks one action for each card: skip, make a new person, or add the data to a match. A card with a match is on "skip" until the user chooses.
4. The user confirms. The store writes the chosen cards in one transaction. If one card fails, the store writes none.

The import never merges on its own. "Add to a person" fills only empty fields and adds the missing nicknames and channels. It does not change or delete a value. All writes go through the same service functions as the MCP tools, so the scope rules and the audit rows apply. A person that the key cannot see is not a match.

The reader supports vCard 3.0 and 4.0. A card in version 2.1 is shown as "not supported". It has its own code in `src/kenweave/vcard.py` and no library.

| vCard | Store |
|---|---|
| `FN`, `N` | The name. `FN` first. If `FN` is empty, the name is built from `N`. The parts of `N` fill `given_name`, `middle_name` and `family_name`: the family is part 1, the given name is part 2, and the middle name is part 3. "Add to a person" fills a part only when it is empty. |
| `NICKNAME` | A nickname. |
| `BDAY` | The birthday. A birthday without a year (`--05-14`, or the iPhone year `1604`) goes into `properties.birthday_no_year` in the form `--MM-DD`. |
| `DEATHDATE` | The death (RFC 6474). A full date (`20210314` or `2021-03-14`) goes into the column `death_date`, and a year (`2019`) into `properties.died`. "Add to a person" fills it only when the person has no death. A value in another form, a day or a year in the future, and a death before the birthday are not imported. The preview lists the line as not valid, and the card still imports. |
| `TEL` | A `phone` channel. With `TYPE=whatsapp`, a `whatsapp` channel. |
| `EMAIL` | A `mail` channel. |
| `X-SOCIALPROFILE` | A type `telegram` or `whatsapp` becomes a channel. Another type becomes a profile link in `properties.profiles`, with the site as the type. Without a type, the site is `website`. |
| `ADR` | A household with `lives_at`. The import takes the home address, or the first address that is not for work. If a household with the same street, unit, postal code, city and country exists, the person joins it. The country becomes its ISO code. If the store does not know the country, the preview shows a warning, and the address goes in without a country. The extended part of the line becomes the `unit` (the flat or apartment number). An address of the type `work` is the address of the company: the import fills the address of the company when it has none, and never overwrites it. One home and one work address give no warning. |
| `ORG` | The parts are separated by a semicolon, as `ORG:Example Ltd;Sales`. A comma stays in the name. The first part is the name of the company. The import looks for a place with the same name that is no household. The match ignores case and accents, as the name guard does, and it sees only the places the key sees. If one place matches, the person gets a `member_of` link to it. If no place matches, the import makes a new place with the category `company`. If more than one place matches, the import makes no link and the preview shows a warning with the names. A key that sees no place with the name makes a new company, as the name guard of the store allows. The other parts (the units), for example the department, go to the list of fields that the import does not read. |
| `TITLE` | The role of the `member_of` link, with the normal rules for a role. |
| `UID` | `properties.vcard_uid`. A second import of the same file finds the person. |

The preview lists the fields that the import does not read, for example `NOTE`, `URL` and `PHOTO`, and the parts of `ORG` beyond the name of the organization. A card for an organization (`KIND:org`, or the Apple company flag) is not imported. The preview of a card also shows these limits: only one preferred channel, and only one address per kind.

## Import with a bot


This tool comes in phase 1. A person sends the bot a contact card. The bot calls `import_vcard` and adds the data to the store one time. This is an import, not a sync.

If the card matches a person in the store, the import adds the new data to that person. If the match is not certain, the bot asks the user.

## Known limit of the export

A phone does not know that a new card is for a person that it already has. An import on the phone can then make a second card. For an export on request, this is acceptable.

A death date with the value `unknown` does not go out. The reader reads only a date or a year, and vCard 3.0 has no text form for the value, so the card would not round-trip.

The store keeps one name, so the N line of a person without name parts splits it at the first space. The first word is the given name, and the rest is the family name. A person with two given names then sorts on the phone by the second given name. The name that the phone shows is correct. A person with name parts writes the N line from the parts, without the split (v0.41.0, the name parts plan).
