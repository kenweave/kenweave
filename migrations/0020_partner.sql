-- The relation `partner` between two people (decided on 2026-11-28).
--
-- Two people who are a couple but are not married. It is symmetric like `spouse`, and it
-- has a start date and an end date like `spouse`. It is a plain relation: no derived
-- relation reads it. A partner of a parent is not a step-parent, and a partner gives no
-- in-laws. See docs/data-model.md.
--
-- Data only: a new predicate row and its vocabulary term. No row changes. A store can
-- already have the term, because the web app adds terms to a scheme, so the term is kept
-- if it exists (as in migration 0018).
INSERT INTO reverse_pairs (predicate, reverse, is_symmetric, subject_type, object_types)
VALUES ('partner', 'partner', true, 'person', ARRAY['person']);

INSERT INTO vocabulary_terms (scheme_id, code, definition)
SELECT s.id, 'partner', 'The link between two people that are a couple and are not married.'
FROM vocabulary_schemes s
WHERE s.code = 'relation_predicate'
ON CONFLICT (scheme_id, code) DO NOTHING;
