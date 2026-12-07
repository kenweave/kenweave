-- The vCard import makes a company from ORG with the category `company`
-- (docs/vcard.md). A new database has no `company` term, so the import could not
-- create the place. The word gets its labels in the languages that the scheme
-- has, as migration 0009 gave them to the other terms.
--
-- A store can already have the term: the web app adds terms to a scheme. Then the
-- term and its definition stay, and only the missing labels go in. Without
-- ON CONFLICT, the UNIQUE rule of the term stops the migration and the deploy.
INSERT INTO vocabulary_terms (scheme_id, code, definition)
SELECT s.id, 'company', 'A company or an organization where a person works.'
FROM vocabulary_schemes s WHERE s.code = 'place_category'
ON CONFLICT (scheme_id, code) DO NOTHING;

-- A term holds one preferred label per language. A label that is there stays.
INSERT INTO vocabulary_term_labels (term_id, language, label, kind)
SELECT t.id, 'nl', 'bedrijf', 'preferred'
FROM vocabulary_terms t JOIN vocabulary_schemes s ON s.id = t.scheme_id
WHERE s.code = 'place_category' AND t.code = 'company'
ON CONFLICT DO NOTHING;

INSERT INTO vocabulary_term_labels (term_id, language, label, kind)
SELECT t.id, 'he', 'חברה', 'preferred'
FROM vocabulary_terms t JOIN vocabulary_schemes s ON s.id = t.scheme_id
WHERE s.code = 'place_category' AND t.code = 'company'
ON CONFLICT DO NOTHING;
