-- Phase 1: search, the miss log, events and merge. See docs/phase-1-plan.md.
CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public;

-- One normal form for names and queries: lower case, no accents.
-- Every name in the body has a schema. A restore from pg_dump runs with an empty
-- search_path, and a function in an index must work then.
CREATE FUNCTION public.people_norm(text) RETURNS text
    LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT
    AS $$ SELECT pg_catalog.lower(public.unaccent('public.unaccent'::pg_catalog.regdictionary, $1)) $$;

-- The name search uses the normal form, so the indexes use it too.
DROP INDEX entities_name_trgm_idx;
DROP INDEX names_name_trgm_idx;
CREATE INDEX entities_name_norm_trgm_idx
    ON entities USING gin (public.people_norm(display_name) public.gin_trgm_ops);
CREATE INDEX names_name_norm_trgm_idx
    ON names USING gin (public.people_norm(name) public.gin_trgm_ops);
CREATE INDEX entities_name_fts_idx
    ON entities USING gin (to_tsvector('simple', public.people_norm(display_name)));
CREATE INDEX names_name_fts_idx
    ON names USING gin (to_tsvector('simple', public.people_norm(name)));

-- Full-text search of notes in English and Dutch, and a trigram index for typos.
ALTER TABLE notes ADD COLUMN tsv tsvector
    GENERATED ALWAYS AS (to_tsvector('english', text) || to_tsvector('dutch', text)) STORED;
CREATE INDEX notes_tsv_idx ON notes USING gin (tsv);
CREATE INDEX notes_text_norm_trgm_idx
    ON notes USING gin (public.people_norm(text) public.gin_trgm_ops);

-- The searches that found nothing. Only the operator reads this table.
CREATE TABLE search_misses (
    id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at      timestamptz NOT NULL DEFAULT now(),
    key_id  uuid NOT NULL REFERENCES keys (id),
    tool    text NOT NULL CHECK (tool IN ('find_person', 'find_event', 'search_notes')),
    query   text NOT NULL,
    filters jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX search_misses_at_idx ON search_misses (at);

-- The place of an event is a relation, so it has foreign keys, scope and audit.
INSERT INTO reverse_pairs (predicate, reverse, is_symmetric, subject_type, object_types)
VALUES ('held_at', 'hosts', false, 'event', ARRAY['place', 'organization']);

-- The dates of an event are text in properties. The check keeps the form right.
ALTER TABLE entities ADD CONSTRAINT entities_event_dates_check CHECK (
    type <> 'event' OR (
        (properties ->> 'date' IS NULL OR properties ->> 'date' ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$')
        AND (properties ->> 'end_date' IS NULL
             OR properties ->> 'end_date' ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$')
    )
);

-- merge_person writes these two actions.
ALTER TABLE audit_log DROP CONSTRAINT audit_log_action_check;
ALTER TABLE audit_log ADD CONSTRAINT audit_log_action_check
    CHECK (action IN ('create', 'update', 'merge', 'delete'));
