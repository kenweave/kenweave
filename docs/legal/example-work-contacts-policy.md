# Example policy: work contacts and web lookups

This is an example of a privacy policy for the work contacts in an install of the store. The user of an install writes the policy for their own install. The store and the bots support it with the data, the tools and the pages of [plans/done/gdpr-support-plan.md](../plans/done/gdpr-support-plan.md). The store holds no legal words in its code.

This example is not legal advice. The user of an install checks the policy for their own case.

An install can keep its own policy next to this example, in the repo of its infrastructure.

## 1. Scope and controller

- The people with one label, for example `work`, and the data that a bot writes for them.
- The controller is the user of the install. People of the family and friends are for personal use and are out of scope.

## 2. Lawful basis

Article 6(1)(f), legitimate interest: a record of a professional network. Most data comes from the person, in a business context. The use is narrow: no marketing, no bulk mail, no sale. A request to stop or to delete is enough.

## 3. Sources and the duty to inform

- **Data from the person.** Article 13 applies. The person knows who has the data and why.
- **Data from another source** (a web search, another person). Article 14 applies. The user gives the person the Art. 14 information within one month, at the next contact.
- **No automatic lookup.** A bot looks up a person only when the user asks, with a purpose. If no contact is planned within one month, the bot does no lookup.
- **Another system.** A person known for two purposes has two records, one in each system. The store copies no data from the other system.

## 4. Rules for the bots

These rules go into the instructions of each bot that writes work contacts.

- Look up a person only under section 3. Ask the user for the purpose. After the lookup, remind the user of the notice.
- Never look up a person younger than 18.
- Do not log in to a social network and do not scrape it.
- Show the user what was found, and store it only after a yes.
- Store the source and the date of each fact from the web.
- Never store special categories of data (Art. 9).
- Make drafts only. Never send a message.

## 5. Retention

| Data | Retention |
|---|---|
| A contact with recent contact | As long as the professional relationship exists. |
| A contact with no contact for 24 months | The user reviews the record. |
| Data from a web lookup | The user reviews it after 12 months. |
| A database dump | A fixed period, for example 30 days. A deleted person stays in the older dumps until they go. |

The store holds the review periods and the notice deadline as the policy of a label (part 2 of the plan).

## 6. Rights requests

- **Access (Art. 15).** The export of a person, on the web app or with the CLI.
- **Correction (Art. 16).** The web app.
- **Erasure (Art. 17).** The delete or the forget of a person, on the web app or with the CLI. Tell the person how long the dumps stay.
- **Objection (Art. 21).** Stop the processing, and delete the record.

No bot handles a rights request. A bot sends a suggestion of the type `erasure_request`, and the user acts.
