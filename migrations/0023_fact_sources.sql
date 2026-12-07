-- The source of a fact (the GDPR plan, part 1; step 2).
-- One row for each source of a value. The pair (field, item) of a target is unique:
-- a source points at one value, and the delete of a value deletes its source.

CREATE TABLE fact_sources (
    id              uuid PRIMARY KEY DEFAULT uuidv7(),
    -- As in audit_log: the entity or the relation. The ID has no foreign key, for the
    -- same reason: the target can be in either table, and the code deletes the row with
    -- the value.
    target_type     text NOT NULL CHECK (target_type IN ('entity', 'relation')),
    target_id       uuid NOT NULL,
    field           text NOT NULL,
    item            text,
    kind            text NOT NULL,
    url             text,
    purpose         text,
    obtained_on     date NOT NULL,
    status          text NOT NULL CHECK (status IN ('proposed', 'confirmed')),
    confirmed_by    uuid,
    confirmed_at    timestamptz,
    -- The notice of part 3 fills these two; step 2 keeps them empty.
    notice_due      date,
    notice_given_on date,
    created_by      uuid
);
CREATE INDEX fact_sources_target_idx ON fact_sources (target_type, target_id);
-- A NULL item is an empty item: the index coalesces it, so one value keeps one source.
CREATE UNIQUE INDEX fact_sources_unique_idx
    ON fact_sources (target_type, target_id, field, COALESCE(item, ''));
ALTER TABLE fact_sources ADD FOREIGN KEY (confirmed_by) REFERENCES keys (id);
ALTER TABLE fact_sources ADD FOREIGN KEY (created_by) REFERENCES keys (id);

-- The kind of a source is a term of a new vocabulary scheme (part 1 of the plan).
INSERT INTO vocabulary_schemes (code, label, definition) VALUES
    ('source_kind', 'Source kinds', 'Where the value of a record came from.');
INSERT INTO vocabulary_terms (scheme_id, code, definition)
SELECT s.id, v.code, v.definition
FROM (VALUES
    ('from_person', 'The person told it, in a conversation or a note.'),
    ('web', 'A web search or a page.'),
    ('other_person', 'Another person told it, in a conversation or a message.'),
    ('import', 'An import of data into the store.')
) AS v (code, definition)
JOIN vocabulary_schemes s ON s.code = 'source_kind';

-- The old web lookups (decision 5): a source row of the kind web for each person with an
-- enrichment that found a value, with no notice deadline. The review for retention covers
-- the old data. Only a status `found` with at least one source URL: a search that found
-- nothing, or that stayed ambiguous, gives no row, as no value came from the web.
-- The status is proposed: the values came from the web, and no person confirmed them.
-- This change has no audit rows for the old data, as the seed of the vocabulary: an
-- audit row needs a key, and a migration has none.
INSERT INTO fact_sources (target_type, target_id, field, item, kind, url, purpose,
                          obtained_on, status, created_by)
SELECT 'entity', e.id, 'enrichment', NULL, 'web',
       (e.properties->'enrichment'->'sources'->>0),
       NULL,
       (e.properties->'enrichment'->>'checked_at')::date,
       'proposed',
       NULL
FROM entities e
WHERE e.type = 'person'
  AND e.properties->'enrichment'->>'status' = 'found'
  AND jsonb_array_length(e.properties->'enrichment'->'sources') > 0
  AND NOT EXISTS (
      SELECT 1 FROM fact_sources fs
      WHERE fs.target_type = 'entity' AND fs.target_id = e.id AND fs.field = 'enrichment'
  );
