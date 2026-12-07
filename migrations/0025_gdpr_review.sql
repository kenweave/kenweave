-- Step 4 of the GDPR plan (docs/plans/gdpr-support-plan.md, parts 5, 6 and 7): the day of
-- the last review of a person and the erasure request of a bot.
--
-- The day a person was reviewed on the review page. The review periods of the due list
-- count from this day: a review removes the review items until the next period. The
-- action "Keep" of the review page sets it, and the page and the tool read it.
ALTER TABLE entities ADD COLUMN reviewed_on date;
ALTER TABLE entities ADD CONSTRAINT entities_reviewed_on_check
    CHECK (type = 'person' OR reviewed_on IS NULL);

-- The erasure request of a bot (part 7): a new suggestion type in proposals. The bot
-- sends it with suggest and links the person; the store refuses each write about the
-- person while the request is open (the refusal is in the tool path, not in the shared
-- service code). A delete or a forget of the person, or the "close" action of the
-- review page, closes it. The check of the table gets the new type; a new type comes
-- with a migration of the check, not with a new tool.
ALTER TABLE proposals DROP CONSTRAINT proposals_suggestion_type_check;
ALTER TABLE proposals ADD CONSTRAINT proposals_suggestion_type_check
    CHECK (suggestion_type IS NULL
           OR suggestion_type IN ('category', 'missing_tool', 'data_correction',
                                  'unclear_description', 'erasure_request'));

-- The term of the type in the vocabulary, as the four types of migration 0009.
INSERT INTO vocabulary_terms (scheme_id, code, definition)
SELECT s.id, 'erasure_request',
       'A person asks to be deleted or forgotten. A bot sends it with suggest and links the person.'
FROM vocabulary_schemes s WHERE s.code = 'suggestion_type';
