-- The optional name parts of a person (docs/plans/labels-and-name-parts-plan.md, part B).
--
-- The columns are nullable, so no row changes. Only a person has name parts, as only a
-- person has a name.
ALTER TABLE entities ADD COLUMN given_name text;
ALTER TABLE entities ADD COLUMN middle_name text;
ALTER TABLE entities ADD COLUMN family_name text;
ALTER TABLE entities ADD CONSTRAINT entities_name_parts_person_only
    CHECK (type = 'person' OR (given_name IS NULL AND middle_name IS NULL AND family_name IS NULL));
