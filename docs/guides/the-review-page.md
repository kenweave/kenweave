A label can have a policy for personal data, for example for the GDPR. The policy gives the number of days to tell a person about data from other sources. It also gives the time between two checks of the data of a person. The page Review shows the items that an admin must do: values to confirm, notices and reviews that are due, and erasure requests. Do this when the review page shows an item of a person.

## The review list

1. Go to the page Review. The page shows the items that are due, by kind, the oldest date first.
2. Select a person in the list. The page of the review of the person opens.

The forms "Record notice", "Keep" and "Close the erasure request" show for an admin only. The setting KENWEAVE_UI_ADMIN_WRITES=1 must be on. The button Confirm shows for an admin of the install also without this setting. The links "Forget this person…" and "Delete this person…" on the page of the person show with the same setting.

## Confirm a value

1. Open the page of the review of a person.
2. Go to the section Values. The table shows the values with the source, the day and the status.
3. Select Confirm on a proposed value.

## Record a notice

1. Open the page of the review of a person.
2. Go to the form Record notice.
3. Type the day of the notice and the channel. Add the text of the notice if you want.
4. Select Record notice. The store closes the open notices of the person.

## Keep the person

1. Open the page of the review of a person.
2. Select Keep. The store sets the day of the review to today. The review items go away until the next period.

## Carry out the erasure

1. Open the page of the person.
2. Select "Forget this person…" or "Delete this person…".
3. The store shows the page of confirmation. For forget, type the placeholder name. The keys see this name, not the name of the person.
4. Select "Forget this person" or "Delete this person". The store does the erasure and closes the open erasure request.

Forget keeps the ID of the person, the placeholder name and the relations without their dates. Delete removes the record, its relations and the notes that link the person. The store cannot give the person back. A database dump keeps the person until the dump goes.

## Close the request without an erasure

1. Open the page of the review of a person with an open erasure request. The form "Close the erasure request" shows in the section Actions.
2. Type the reason in the field Reason and select "Close the erasure request". The reason goes to the audit row. The store closes the request, and the record stays.