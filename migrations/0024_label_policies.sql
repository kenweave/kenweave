-- Step 3 of the GDPR plan (docs/plans/gdpr-support-plan.md, parts 2 and 4): the policy of
-- a label and the day of the last contact of a person.
--
-- One row per label with a policy. The row holds the numbers and the flag of the policy,
-- no legal words: the store keeps no text of the policy, it links to the policy by the
-- URL. A label without a row has no reviews and no deadlines.
--
-- The migration makes no policy row. The owner sets the values of the label work on
-- the live store after the deploy, with the CLI or the admin page.

CREATE TABLE label_policies (
    label_id uuid PRIMARY KEY REFERENCES entities (id) ON DELETE CASCADE,
    review_no_contact_days int,
    review_web_days int,
    notice_days int,
    lookup_needs_purpose boolean NOT NULL DEFAULT false,
    policy_url text
);

-- The day the user last had a meeting, a call or a mail with the person. The bot sets it
-- on set_person with the input contacted_on. The store keeps the latest date only. The
-- column is a date, not a property, because the store computes the value: get_person gives
-- last_contact as the latest of this day, the events the person attends and the notes with
-- the person as source.
ALTER TABLE entities ADD COLUMN contacted_on date;
ALTER TABLE entities ADD CONSTRAINT entities_contacted_on_check
    CHECK (type = 'person' OR contacted_on IS NULL);
