-- The country list (docs/data-model.md, "Countries"). An address stores the ISO 3166-1 alpha-2
-- code of its country. This table turns a name or a code into that code, and a code into a name.
-- It is reference data, like reverse_pairs: no labels, no audit rows, the same for every key.
-- 0004 fills it from data/countries.csv and data/country-aliases.csv.

CREATE TABLE countries (
    iso2         text PRIMARY KEY CHECK (iso2 ~ '^[A-Z]{2}$'),
    iso3         text NOT NULL UNIQUE CHECK (iso3 ~ '^[A-Z]{3}$'),
    name         text NOT NULL,
    native       text,
    -- {"nl": "Duitsland", "de": "Deutschland", ...}
    translations jsonb NOT NULL DEFAULT '{}',
    -- Names that people write but that the list does not have, for example "USA" or "Holland".
    aliases      text[] NOT NULL DEFAULT '{}',
    phonecode    text,
    -- All names of the country in the normal form of country_norm. 0004 fills it.
    names        text[] NOT NULL DEFAULT '{}'
);

-- The normal form of a country name: lower case, no accents, single spaces and no "the" at
-- the start, so "The Netherlands" and "netherlands" are the same. All names have a schema,
-- because a restore with pg_dump runs with an empty search_path.
CREATE FUNCTION public.country_norm(text) RETURNS text
    LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT
    AS $$ SELECT pg_catalog.regexp_replace(
              pg_catalog.regexp_replace(public.people_norm(pg_catalog.btrim($1)), '\s+', ' ', 'g'),
              '^the ', '') $$;

-- The code for a name or a code, or NULL. An exact ISO code wins, then the English name, then
-- the other names. If the best kind of match fits more than one country, the answer is NULL:
-- a few translations in the list name two countries, and a guess would store a wrong country.
CREATE FUNCTION public.country_code(text) RETURNS text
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
    SELECT CASE WHEN pg_catalog.count(*) = 1 THEN pg_catalog.min(iso2) END
      FROM hits
     WHERE rank = (SELECT pg_catalog.min(rank) FROM hits)
    $$;
