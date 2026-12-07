-- One entity type for places: the type `organization` goes away (docs/plans/places-plan.md).
-- A place has an optional category (a word from the table `categories`) and an optional
-- address. A household is a place with the category `household`.
-- This change has no audit rows: an audit row needs a key, and a migration has none.
-- The old values stay in the audit rows of the writes that made them. A word that a person
-- adds later, on the Categories page, gets an audit row (the check below allows it).

-- The list of categories. Reference data, like `countries` and `reverse_pairs`:
-- no labels, no audit rows, the same for every key.
CREATE TABLE categories (
    category text PRIMARY KEY
);
INSERT INTO categories (category) VALUES
    ('daycare'), ('dentist'), ('hospital'), ('clinic'), ('university'),
    ('kindergarten'), ('school'), ('office'), ('gym'),
    ('music_school'), ('swimming_school'), ('sports_club'), ('workplace'),
    ('shop'), ('restaurant'), ('club'), ('church'),
    ('park'), ('medical'), ('other'), ('household');

-- A word added on the Categories page gets an audit row (tool `add_category`, action
-- 'create', target 'category'). A category is a word and has no entity ID, so the row
-- has no target ID.
ALTER TABLE audit_log DROP CONSTRAINT audit_log_target_type_check;
ALTER TABLE audit_log ADD CONSTRAINT audit_log_target_type_check
    CHECK (target_type IN ('entity', 'relation', 'category'));
ALTER TABLE audit_log ALTER target_id DROP NOT NULL;

-- Every organization becomes a place.
UPDATE entities SET type = 'place', updated_at = now() WHERE type = 'organization';
ALTER TABLE entities DROP CONSTRAINT entities_type_check;
ALTER TABLE entities ADD CONSTRAINT entities_type_check
    CHECK (type IN ('person', 'place', 'event', 'note', 'label'));

-- The link of a person to a place is `member_of`, with a free role. `attends` keeps
-- the events. The object types of `held_at` lose the organization.
UPDATE reverse_pairs SET object_types = ARRAY['event'] WHERE predicate = 'attends';
UPDATE reverse_pairs SET object_types = ARRAY['place'] WHERE predicate = 'member_of';
UPDATE reverse_pairs SET object_types = ARRAY['place'] WHERE predicate = 'held_at';

-- A person's `attends` link to a place becomes `member_of` with the role `pupil`.
-- A link that would break the unique index (the same person, the same place and the same
-- start date already exist as a `member_of` link) stays, and a person fixes it by hand.
UPDATE relations r
   SET predicate = 'member_of', role = 'pupil'
 WHERE r.predicate = 'attends'
   AND EXISTS (SELECT 1 FROM entities e WHERE e.id = r.object_id AND e.type = 'place')
   AND NOT EXISTS (
       SELECT 1 FROM relations m
       WHERE m.predicate = 'member_of' AND m.subject_id = r.subject_id
         AND m.object_id = r.object_id
         AND m.start_date IS NOT DISTINCT FROM r.start_date);

-- A household keeps its name: the kind `household` becomes the category `household`.
-- A place without the kind gets no category. The user gives it one in the web app.
UPDATE entities
   SET properties = jsonb_set(properties, '{category}', '"household"'::jsonb),
       updated_at = now()
 WHERE type = 'place' AND properties ->> 'kind' = 'household';
UPDATE entities SET properties = properties - 'kind', updated_at = now()
 WHERE properties ? 'kind';

-- The find_place tool logs its misses too.
ALTER TABLE search_misses DROP CONSTRAINT search_misses_tool_check;
ALTER TABLE search_misses ADD CONSTRAINT search_misses_tool_check
    CHECK (tool IN ('find_person', 'find_event', 'search_notes', 'find_place'));
