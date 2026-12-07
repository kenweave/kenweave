-- The relation `friend` between two people (decided on 2026-11-24).
--
-- Before this change the store had only `knows` between two people outside the family, and
-- the web app showed it as "an acquaintance of". So a friend of a child and a classmate of
-- the child looked the same. `friend` marks a real friend. `knows` stays the acquaintance.
-- Classmates need no relation: they share a `member_of` link to the same place.
--
-- Data only: a new predicate row and its vocabulary term. No row changes.

INSERT INTO reverse_pairs (predicate, reverse, is_symmetric, subject_type, object_types)
VALUES ('friend', 'friend', true, 'person', ARRAY['person']);

INSERT INTO vocabulary_terms (scheme_id, code, definition)
SELECT s.id, 'friend', 'The link between two people that are friends.'
FROM vocabulary_schemes s
WHERE s.code = 'relation_predicate';
