-- The labels of the source kinds (X11 of the tool review of 2026-11-22, the web part).
-- The person page and the household page show the preferred label of the kind in
-- place of the code, for example "told by the person". A term without a label shows
-- the code, as today.
-- The four terms come from migration 0023, which gave them a definition and no label
-- (migration 0009 made the code the English label). One English preferred label per
-- term. A term holds one preferred label per language, and a label that is there
-- stays (the pattern of migration 0018).
INSERT INTO vocabulary_term_labels (term_id, language, label, kind)
SELECT t.id, 'en', 'told by the person', 'preferred'
FROM vocabulary_terms t JOIN vocabulary_schemes s ON s.id = t.scheme_id
WHERE s.code = 'source_kind' AND t.code = 'from_person'
ON CONFLICT DO NOTHING;

INSERT INTO vocabulary_term_labels (term_id, language, label, kind)
SELECT t.id, 'en', 'from the web', 'preferred'
FROM vocabulary_terms t JOIN vocabulary_schemes s ON s.id = t.scheme_id
WHERE s.code = 'source_kind' AND t.code = 'web'
ON CONFLICT DO NOTHING;

INSERT INTO vocabulary_term_labels (term_id, language, label, kind)
SELECT t.id, 'en', 'told by another person', 'preferred'
FROM vocabulary_terms t JOIN vocabulary_schemes s ON s.id = t.scheme_id
WHERE s.code = 'source_kind' AND t.code = 'other_person'
ON CONFLICT DO NOTHING;

INSERT INTO vocabulary_term_labels (term_id, language, label, kind)
SELECT t.id, 'en', 'from an import', 'preferred'
FROM vocabulary_terms t JOIN vocabulary_schemes s ON s.id = t.scheme_id
WHERE s.code = 'source_kind' AND t.code = 'import'
ON CONFLICT DO NOTHING;