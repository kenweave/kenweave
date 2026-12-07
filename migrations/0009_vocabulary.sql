-- The controlled vocabulary (docs/plans/vocabulary-plan.md, sections 1, 3 and 10).
-- A scheme is one list. A term is one word of the list. A label is a word a person
-- says, in one language. The stored values in the domain tables stay the codes, so
-- the old data and the tool inputs keep their meaning.
--
-- The content of the seed terms is product data, as the countries of migration 0003.
-- A rewording is a data migration. This change has no audit rows for the seed: an
-- audit row needs a key, and a migration has none.

-- Step 1: the normal form gets two changes after the unaccent step. The maqaf
-- (U+05BE) becomes a space, so two joined words stay two words. Then the Hebrew
-- vowel marks (niqqud, U+0591 to U+05C7) are deleted. The E-strings make the
-- code points explicit, so the range cannot come out inverted.
CREATE OR REPLACE FUNCTION public.people_norm(text) RETURNS text
    LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT
    AS $$ SELECT pg_catalog.translate(
        pg_catalog.lower(pg_catalog.regexp_replace(
            pg_catalog.regexp_replace(
                public.unaccent('public.unaccent'::pg_catalog.regdictionary, $1),
                E'\u05BE', ' ', 'g'),
            E'[\u0591-\u05C7]', '', 'g')),
        E'\u05da\u05dd\u05df\u05e3\u05e5', E'\u05db\u05de\u05e0\u05e4\u05e6') $$;

-- Step 2: the function changed, so the indexes rebuild their data. The names stay
-- the names of migration 0002, so the dump-and-restore test sees the same set.
DROP INDEX entities_name_norm_trgm_idx;
DROP INDEX names_name_norm_trgm_idx;
DROP INDEX entities_name_fts_idx;
DROP INDEX names_name_fts_idx;
DROP INDEX notes_text_norm_trgm_idx;
CREATE INDEX entities_name_norm_trgm_idx
    ON entities USING gin (public.people_norm(display_name) public.gin_trgm_ops);
CREATE INDEX names_name_norm_trgm_idx
    ON names USING gin (public.people_norm(name) public.gin_trgm_ops);
CREATE INDEX entities_name_fts_idx
    ON entities USING gin (to_tsvector('simple', public.people_norm(display_name)));
CREATE INDEX names_name_fts_idx
    ON names USING gin (to_tsvector('simple', public.people_norm(name)));
CREATE INDEX notes_text_norm_trgm_idx
    ON notes USING gin (public.people_norm(text) public.gin_trgm_ops);

-- Step 3: the three tables.
CREATE TABLE vocabulary_schemes (
    id          uuid PRIMARY KEY DEFAULT uuidv7(),
    code        text NOT NULL UNIQUE,
    label       text NOT NULL,
    definition  text,
    is_active   boolean NOT NULL DEFAULT true
);

CREATE TABLE vocabulary_terms (
    id          uuid PRIMARY KEY DEFAULT uuidv7(),
    scheme_id   uuid NOT NULL REFERENCES vocabulary_schemes (id),
    code        text NOT NULL,
    definition  text,
    broader     text,
    is_active   boolean NOT NULL DEFAULT true,
    sort_order  integer NOT NULL DEFAULT 0,
    UNIQUE (scheme_id, code)
);
CREATE INDEX vocabulary_terms_scheme_idx ON vocabulary_terms (scheme_id);

-- One row per label, with the language and the kind. A term holds one preferred
-- label per language. The index on the normal form serves the matching of the plan.
CREATE TABLE vocabulary_term_labels (
    term_id   uuid NOT NULL REFERENCES vocabulary_terms (id),
    language  text NOT NULL,
    label     text NOT NULL,
    kind      text NOT NULL CHECK (kind IN ('preferred', 'alternative')),
    PRIMARY KEY (term_id, language, kind, label)
);
CREATE UNIQUE INDEX vocabulary_term_labels_preferred_idx
    ON vocabulary_term_labels (term_id, language) WHERE kind = 'preferred';
CREATE INDEX vocabulary_term_labels_norm_idx
    ON vocabulary_term_labels (public.people_norm(label));

-- Step 4: the six schemes and the seed terms. The definitions come from the places
-- plan (categories and roles), the data model (predicates and qualifiers) and the
-- tools doc (suggestion types).
INSERT INTO vocabulary_schemes (code, label, definition) VALUES
    ('place_category', 'Place categories', 'The type of a place.'),
    ('role', 'Roles', 'The part that a person has at a place.'),
    ('label', 'Labels', 'The groups that a scope uses to give access.'),
    ('relation_predicate', 'Relation names', 'The names of the links between entities.'),
    ('relation_qualifier', 'Qualifiers', 'The kind of a parent link.'),
    ('suggestion_type', 'Suggestion types', 'The kind of a suggestion of the feedback flow.');

INSERT INTO vocabulary_terms (scheme_id, code, definition)
SELECT s.id, v.code, v.definition
FROM (VALUES
    ('place_category', 'daycare', 'Care for young children, before the kindergarten.'),
    ('place_category', 'dentist', 'A place that treats teeth.'),
    ('place_category', 'hospital', 'A place that treats patients.'),
    ('place_category', 'clinic', 'A place that treats patients, without beds.'),
    ('place_category', 'university', 'Higher education.'),
    ('place_category', 'kindergarten', 'Education for children before the school.'),
    ('place_category', 'school', 'Primary school, secondary school or a vocational school.'),
    ('place_category', 'office', 'A workplace with desks.'),
    ('place_category', 'gym', 'A place for sports.'),
    ('place_category', 'music_school', 'Lessons in music.'),
    ('place_category', 'swimming_school', 'Lessons in the water.'),
    ('place_category', 'sports_club', 'A club for sports.'),
    ('place_category', 'workplace', 'A place of work that is not an office.'),
    ('place_category', 'shop', 'A store that sells goods.'),
    ('place_category', 'restaurant', 'A place that serves food or drinks.'),
    ('place_category', 'club', 'A social or hobby club.'),
    ('place_category', 'church', 'A place of worship.'),
    ('place_category', 'park', 'A public green space.'),
    ('place_category', 'medical', 'A doctor or a pharmacy.'),
    ('place_category', 'other', 'A place that is not in the list above.'),
    ('place_category', 'household', 'A place where people live.'),
    ('role', 'pupil', 'A child at a daycare, a kindergarten or a school.'),
    ('role', 'student', 'A person at a school or a university.'),
    ('role', 'teacher', 'A person that teaches.'),
    ('role', 'assistant', 'An assistant teacher or an assistant at a place.'),
    ('role', 'parent', 'A parent in a group at a school or a club.'),
    ('role', 'member', 'A person in a club or a gym.'),
    ('role', 'client', 'A person that pays for a service.'),
    ('role', 'customer', 'A person that buys at a shop.'),
    ('role', 'employee', 'A person that works at a place.'),
    ('role', 'manager', 'A person that manages a place.'),
    ('role', 'owner', 'A person that owns a place.'),
    ('role', 'coach', 'A person that coaches a team.'),
    ('role', 'trainer', 'A person that gives training.'),
    ('role', 'volunteer', 'A person that helps without pay.'),
    ('relation_predicate', 'parent', 'The link between a person and the parent of the person.'),
    ('relation_predicate', 'spouse', 'The link between two people that are married.'),
    ('relation_predicate', 'sibling', 'The link between two people that have the same parent.'),
    ('relation_predicate', 'knows', 'The link between two people that know each other.'),
    ('relation_predicate', 'lives_at', 'The link of a person to the place where the person lives.'),
    ('relation_predicate', 'attends', 'The link of a person to the event that the person attends.'),
    ('relation_predicate', 'member_of', 'The link of a person to a place, with a role.'),
    ('relation_predicate', 'met_at', 'The link of two people to the place or event where they met.'),
    ('relation_predicate', 'held_at', 'The link of an event to the place where the event takes place.'),
    ('relation_qualifier', 'biological', 'The parent link of blood.'),
    ('relation_qualifier', 'adoptive', 'The parent link of an adoption.'),
    ('relation_qualifier', 'step', 'The parent link through a new marriage of a parent.'),
    ('relation_qualifier', 'foster', 'The parent link of a foster family.'),
    ('suggestion_type', 'category', 'A place that needs a word the category list does not have.'),
    ('suggestion_type', 'missing_tool', 'A task that needs a tool the store does not have.'),
    ('suggestion_type', 'data_correction', 'Data in the store that is wrong or missing.'),
    ('suggestion_type', 'unclear_description', 'A tool description that is not clear.'),
    ('label', 'household', 'The label household is for the people around the home and the children. Examples are teachers and kindergarten staff, the parents of co-pupils, babysitters, neighbours, and people such as the plumber.')
) AS v (scheme, code, definition)
JOIN vocabulary_schemes s ON s.code = v.scheme;

-- The labels per language. The English label of a term is the code, so the table
-- holds the Dutch and Hebrew labels and the English alternative labels.
INSERT INTO vocabulary_term_labels (term_id, language, label, kind)
SELECT t.id, v.language, v.label, v.kind
FROM (VALUES
    ('place_category', 'daycare', 'nl', 'kinderdagverblijf', 'preferred'),
    ('place_category', 'daycare', 'he', 'מעון יום', 'preferred'),
    ('place_category', 'daycare', 'he', 'מעון', 'alternative'),
    ('place_category', 'dentist', 'nl', 'tandarts', 'preferred'),
    ('place_category', 'dentist', 'he', 'רופא שינים', 'preferred'),
    ('place_category', 'hospital', 'nl', 'ziekenhuis', 'preferred'),
    ('place_category', 'hospital', 'he', 'בית חולים', 'preferred'),
    ('place_category', 'clinic', 'nl', 'kliniek', 'preferred'),
    ('place_category', 'clinic', 'he', 'מרפאה', 'preferred'),
    ('place_category', 'university', 'nl', 'universiteit', 'preferred'),
    ('place_category', 'university', 'he', 'אוניברסיטה', 'preferred'),
    ('place_category', 'kindergarten', 'nl', 'kleuterschool', 'preferred'),
    ('place_category', 'kindergarten', 'he', 'גן', 'preferred'),
    ('place_category', 'kindergarten', 'he', 'גן ילדים', 'alternative'),
    ('place_category', 'kindergarten', 'he', 'gan', 'alternative'),
    ('place_category', 'school', 'nl', 'school', 'preferred'),
    ('place_category', 'school', 'he', 'בית ספר', 'preferred'),
    ('place_category', 'office', 'nl', 'kantoor', 'preferred'),
    ('place_category', 'office', 'he', 'משרד', 'preferred'),
    ('place_category', 'gym', 'nl', 'sportschool', 'preferred'),
    ('place_category', 'gym', 'he', 'חדר כושר', 'preferred'),
    ('place_category', 'gym', 'en', 'fitness center', 'alternative'),
    ('place_category', 'music_school', 'nl', 'muziekschool', 'preferred'),
    ('place_category', 'music_school', 'he', 'בית ספר למוזיקה', 'preferred'),
    ('place_category', 'swimming_school', 'nl', 'zwemschool', 'preferred'),
    ('place_category', 'swimming_school', 'he', 'שיעורי שחייה', 'preferred'),
    ('place_category', 'sports_club', 'nl', 'sportvereniging', 'preferred'),
    ('place_category', 'sports_club', 'he', 'מועדון ספורט', 'preferred'),
    ('place_category', 'workplace', 'nl', 'werkplek', 'preferred'),
    ('place_category', 'workplace', 'he', 'מקום עבודה', 'preferred'),
    ('place_category', 'shop', 'nl', 'winkel', 'preferred'),
    ('place_category', 'shop', 'he', 'חנות', 'preferred'),
    ('place_category', 'restaurant', 'nl', 'restaurant', 'preferred'),
    ('place_category', 'restaurant', 'he', 'מסעדה', 'preferred'),
    ('place_category', 'club', 'nl', 'club', 'preferred'),
    ('place_category', 'club', 'he', 'מועדון', 'preferred'),
    ('place_category', 'church', 'nl', 'kerk', 'preferred'),
    ('place_category', 'church', 'he', 'כנסייה', 'preferred'),
    ('place_category', 'park', 'nl', 'park', 'preferred'),
    ('place_category', 'park', 'he', 'פארק', 'preferred'),
    ('place_category', 'medical', 'nl', 'zorginstelling', 'preferred'),
    ('place_category', 'medical', 'he', 'מקום רפואי', 'preferred'),
    ('place_category', 'other', 'nl', 'overig', 'preferred'),
    ('place_category', 'other', 'he', 'אחר', 'preferred'),
    ('place_category', 'household', 'nl', 'huishouden', 'preferred'),
    ('place_category', 'household', 'he', 'בית', 'preferred'),
    ('role', 'pupil', 'nl', 'leerling', 'preferred'),
    ('role', 'pupil', 'he', 'תלמיד', 'preferred'),
    ('role', 'pupil', 'he', 'תלמידה', 'alternative'),
    ('role', 'student', 'nl', 'student', 'preferred'),
    ('role', 'student', 'he', 'סטודנת', 'preferred'),
    ('role', 'student', 'he', 'סטודנתי', 'alternative'),
    ('role', 'teacher', 'nl', 'leraar', 'preferred'),
    ('role', 'teacher', 'he', 'מורה', 'preferred'),
    ('role', 'teacher', 'he', 'גננת', 'alternative'),
    ('role', 'assistant', 'nl', 'assistent', 'preferred'),
    ('role', 'assistant', 'he', 'עוזר', 'preferred'),
    ('role', 'assistant', 'he', 'עוזרת', 'alternative'),
    ('role', 'assistant', 'he', 'סייעת', 'alternative'),
    ('role', 'parent', 'nl', 'ouder', 'preferred'),
    ('role', 'parent', 'he', 'הורה', 'preferred'),
    ('role', 'member', 'nl', 'lid', 'preferred'),
    ('role', 'member', 'he', 'חבר', 'preferred'),
    ('role', 'member', 'he', 'חברה', 'alternative'),
    ('role', 'client', 'nl', 'clït', 'preferred'),
    ('role', 'client', 'he', 'לקוח', 'preferred'),
    ('role', 'client', 'he', 'לקוחה', 'alternative'),
    ('role', 'customer', 'nl', 'klant', 'preferred'),
    ('role', 'employee', 'nl', 'medewerker', 'preferred'),
    ('role', 'employee', 'he', 'עובד', 'preferred'),
    ('role', 'employee', 'he', 'עובדת', 'alternative'),
    ('role', 'manager', 'nl', 'manager', 'preferred'),
    ('role', 'manager', 'he', 'מנהל', 'preferred'),
    ('role', 'manager', 'he', 'מנהלת', 'alternative'),
    ('role', 'owner', 'nl', 'eigenaar', 'preferred'),
    ('role', 'owner', 'he', 'בעלים', 'preferred'),
    ('role', 'coach', 'nl', 'coach', 'preferred'),
    ('role', 'trainer', 'nl', 'trainer', 'preferred'),
    ('role', 'trainer', 'he', 'מאמן', 'preferred'),
    ('role', 'trainer', 'he', 'מאמןת', 'alternative'),
    ('role', 'volunteer', 'nl', 'vrijwilliger', 'preferred'),
    ('role', 'volunteer', 'he', 'מתנדב', 'preferred'),
    ('role', 'volunteer', 'he', 'מתנדבת', 'alternative'),
    ('relation_predicate', 'parent', 'en', 'child', 'alternative'),
    ('relation_predicate', 'lives_at', 'en', 'has_resident', 'alternative'),
    ('relation_predicate', 'attends', 'en', 'attended_by', 'alternative'),
    ('relation_predicate', 'member_of', 'en', 'has_member', 'alternative'),
    ('relation_predicate', 'met_at', 'en', 'met_here', 'alternative'),
    ('relation_predicate', 'held_at', 'en', 'hosts', 'alternative')
) AS v (scheme, code, language, label, kind)
JOIN vocabulary_terms t ON t.code = v.code
JOIN vocabulary_schemes s ON s.id = t.scheme_id AND s.code = v.scheme;

-- Step 5: the words of the table categories move to the scheme. A word that is
-- already a term maps to the term. A word that a person added on the Categories
-- page becomes a term with the code and the English label.
INSERT INTO vocabulary_terms (scheme_id, code)
SELECT s.id, c.category
FROM categories c
JOIN vocabulary_schemes s ON s.code = 'place_category'
WHERE NOT EXISTS (
    SELECT 1 FROM vocabulary_terms t
    WHERE t.scheme_id = s.id AND t.code = c.category
);

-- Step 6: the open category suggestions stay open, with their waiting places.
-- The migration changes no row of proposals and no link of proposal_links. The
-- admin accepts the suggestion later, and the accept adds the term (section 8 of
-- the plan) and gives the word to the waiting places.

-- Step 7: the table goes away. The audit rows that named a category keep the
-- target type 'category', so the check widens instead of replacing.
DROP TABLE categories;

-- Step 8: the audit log can name a scheme and a term.
ALTER TABLE audit_log DROP CONSTRAINT audit_log_target_type_check;
ALTER TABLE audit_log ADD CONSTRAINT audit_log_target_type_check
    CHECK (target_type IN ('entity', 'relation', 'category', 'proposal',
                           'vocab_scheme', 'vocab_term'));
