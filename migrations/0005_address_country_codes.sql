-- Change the country of each existing address to its ISO code, for example "Netherlands"
-- to "NL". A value with no clear match stays as it is. `python -m people_store countries
-- check` lists those values, and a person fixes them in the web app.
-- This change has no audit rows: an audit row needs a key, and a migration has none. The
-- old values stay in the audit rows of the writes that made them.

UPDATE entities e
   SET properties = jsonb_set(e.properties, '{address,country}',
                              to_jsonb(public.country_code(e.properties #>> '{address,country}'))),
       updated_at = now()
 WHERE e.properties #>> '{address,country}' IS NOT NULL
   AND public.country_code(e.properties #>> '{address,country}') IS NOT NULL
   AND public.country_code(e.properties #>> '{address,country}')
       IS DISTINCT FROM e.properties #>> '{address,country}';
