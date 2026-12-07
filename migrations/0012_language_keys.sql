-- A language column holds the code of a row in languages (docs/data-model.md, "Languages").
-- The columns stay text. A name that has no language holds NULL.

-- The service writes NULL for an empty language. The vCard import passed the empty text
-- through, so an old row can hold an empty text. This is the only change of data. The labels
-- need a language (the column is NOT NULL), so the check below stops on an empty label language.
UPDATE names SET language = NULL WHERE btrim(language) = '';

-- Stop on any other value that is not in the table. The message lists the values, so that
-- a person can fix the rows and run the migration again. The migration does not guess.
DO $$
DECLARE
    bad text;
BEGIN
    SELECT string_agg(format('%s.language = %L', x.source, x.language), ', ' ORDER BY x.source, x.language)
      INTO bad
      FROM (SELECT DISTINCT 'names' AS source, language FROM names
             WHERE language IS NOT NULL
            UNION
            SELECT DISTINCT 'vocabulary_term_labels', language FROM vocabulary_term_labels) x
     WHERE NOT EXISTS (SELECT 1 FROM languages g WHERE g.code = x.language);
    IF bad IS NOT NULL THEN
        RAISE EXCEPTION 'Unknown language codes: %. Change these rows to a code of the table languages.', bad;
    END IF;
END
$$;

ALTER TABLE names
    ADD CONSTRAINT names_language_fkey FOREIGN KEY (language) REFERENCES languages (code);
ALTER TABLE vocabulary_term_labels
    ADD CONSTRAINT vocabulary_term_labels_language_fkey FOREIGN KEY (language) REFERENCES languages (code);
