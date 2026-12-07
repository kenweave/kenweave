-- The entity type `project` (docs/plans/network-plan.md).
--
-- A project is not a place: it has no address and no category. The name is
-- `display_name`. The goal is `properties.description`, the status is
-- `properties.status`, and the links are `properties.links`.
--
-- No data conversion: the live store has no project row. The checks use no
-- function, so a dump and a restore stay safe (the rule of tests/test_dump_restore.py).

-- 1. The type check: the list gets the value `project`, as migration 0007 did
-- when it dropped the value `organization`.
ALTER TABLE entities DROP CONSTRAINT entities_type_check;
ALTER TABLE entities ADD CONSTRAINT entities_type_check
    CHECK (type IN ('person', 'place', 'project', 'event', 'note', 'label'));

-- 2. The predicate: `member_of` links a person to a place or a project. The link
-- keeps the same shape as the link to a place: a free role and optional dates.
UPDATE reverse_pairs
   SET object_types = ARRAY['place', 'project']
 WHERE predicate = 'member_of';

-- 3. The vocabulary: the definition of the term `member_of` names the project.
UPDATE vocabulary_terms
   SET definition = 'The link of a person to a place or a project, with a role.'
 WHERE code = 'member_of'
   AND scheme_id = (SELECT id FROM vocabulary_schemes WHERE code = 'relation_predicate');

-- 4. The miss log: `find_project` logs its misses too, as migration 0007 did for
-- `find_place`.
ALTER TABLE search_misses DROP CONSTRAINT search_misses_tool_check;
ALTER TABLE search_misses ADD CONSTRAINT search_misses_tool_check
    CHECK (tool IN ('find_person', 'find_event', 'search_notes', 'find_place', 'find_project'));
