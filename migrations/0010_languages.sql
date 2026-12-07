-- The language list (docs/data-model.md, "Languages"). A name alias and a vocabulary label store
-- the code of their language, for example `he`. This table turns a name or a code into that code,
-- and a code into a name. It is reference data, like countries: no labels, no audit rows.
-- 0011 fills it from data/languages.csv and data/language-aliases.csv. 0012 adds the foreign keys.

CREATE TABLE languages (
    -- The ISO 639-1 code in lower case. A language with no two-letter code would use its
    -- ISO 639-3 code, as BCP 47 does. No such row exists yet.
    code         text PRIMARY KEY CHECK (code = lower(code) AND code ~ '^[a-z]{2,3}$'),
    iso3         text NOT NULL UNIQUE CHECK (iso3 ~ '^[a-z]{3}$'),
    name         text NOT NULL UNIQUE,
    native       text,
    -- {"nl": "Hebreeuws", "he": "עברית"}
    translations jsonb NOT NULL DEFAULT '{}',
    -- Names that people write but that the list does not have, for example "iw" for Hebrew.
    aliases      text[] NOT NULL DEFAULT '{}',
    -- All names of the language in the normal form of language_norm. 0011 fills it.
    names        text[] NOT NULL DEFAULT '{}'
);
CREATE INDEX languages_names_idx ON languages USING gin (names);

-- The normal form of a language name: lower case, no accents, no Hebrew vowel marks (that is
-- people_norm) and single spaces. All names have a schema, because a restore with pg_dump
-- runs with an empty search_path.
CREATE FUNCTION public.language_norm(text) RETURNS text
    LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT
    AS $$ SELECT pg_catalog.regexp_replace(public.people_norm(pg_catalog.btrim($1)), '\s+', ' ', 'g') $$;

-- The shared part of the resolvers country_code and language_code. `codes` and `ranks` are
-- two lists of the same length. A lower rank is a better kind of match. The answer is the
-- code of the best kind, if exactly one code has it. If the best kind fits more than one
-- code, the answer is NULL: a guess would store a wrong value.
CREATE FUNCTION public.unique_best_match(codes text[], ranks integer[]) RETURNS text
    LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT
    AS $$
    SELECT CASE WHEN pg_catalog.count(*) = 1 THEN pg_catalog.min(t.code) END
      FROM ROWS FROM (pg_catalog.unnest($1), pg_catalog.unnest($2)) AS t(code, rank)
     WHERE t.rank = (SELECT pg_catalog.min(r) FROM pg_catalog.unnest($2) AS r)
    $$;

-- country_code (0003) uses the shared part now. Its answers do not change.
CREATE OR REPLACE FUNCTION public.country_code(text) RETURNS text
    LANGUAGE sql STABLE PARALLEL SAFE STRICT
    AS $$
    WITH v AS (
        SELECT public.country_norm($1) AS n, pg_catalog.upper(pg_catalog.btrim($1)) AS u
    ), hits AS (
        SELECT c.iso2,
               CASE WHEN c.iso2 = v.u OR c.iso3 = v.u THEN 0
                    WHEN public.country_norm(c.name) = v.n THEN 1
                    ELSE 2 END AS rank
          FROM public.countries c, v
         WHERE c.iso2 = v.u OR c.iso3 = v.u OR v.n = ANY (c.names)
    )
    SELECT public.unique_best_match(pg_catalog.array_agg(iso2), pg_catalog.array_agg(rank)) FROM hits
    $$;

-- The code for a name or a code, or NULL. An exact code wins (the two-letter code or the
-- three-letter code), then the English name, then the other names.
CREATE FUNCTION public.language_code(text) RETURNS text
    LANGUAGE sql STABLE PARALLEL SAFE STRICT
    AS $$
    WITH v AS (
        SELECT public.language_norm($1) AS n, pg_catalog.lower(pg_catalog.btrim($1)) AS l
    ), hits AS (
        SELECT g.code,
               CASE WHEN g.code = v.l OR g.iso3 = v.l THEN 0
                    WHEN public.language_norm(g.name) = v.n THEN 1
                    ELSE 2 END AS rank
          FROM public.languages g, v
         WHERE g.code = v.l OR g.iso3 = v.l OR v.n = ANY (g.names)
    )
    SELECT public.unique_best_match(pg_catalog.array_agg(code), pg_catalog.array_agg(rank)) FROM hits
    $$;
