-- The death date of a person (decided on 2026-11-27, decisions 6 to 8 of the
-- birthday plan).
--
-- A full date goes in this column. A year or the word `unknown` goes in
-- `properties.died`, as `birthday_no_year` does for a birthday. The store keeps one of the
-- two, and the service layer checks that. The column is nullable, so no row changes.
ALTER TABLE entities ADD COLUMN death_date date;

-- Only a person has a death date, as only a person has a birthday.
ALTER TABLE entities ADD CONSTRAINT entities_death_date_person_only
    CHECK (type = 'person' OR death_date IS NULL);
