"""Name search, note search and the miss log. See docs/plans/done/phase-1-plan.md, sections 3 and 6.

All text goes through `people_norm` (lower case, no accents) before it is compared. The
queries here read every visible person, which is fast for some thousand people. The GIN
indexes of migration 0002 help when the tables grow.
"""

import datetime as dt
import json
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from .scope import VISIBLE_CTE, Scope

# The query, its normal form, its tokens and the pattern for a substring match.
# A "%" or "_" in the query is a plain character, so the pattern escapes them.
QUERY_CTE = r"""
q AS (
    SELECT n.qn,
           coalesce((SELECT array_agg(t) FROM regexp_split_to_table(n.qn, '[^[:alnum:]]+') t
                     WHERE t <> ''), '{}') AS toks,
           '%%' || replace(replace(replace(n.qn, '\', '\\'), '%%', '\%%'), '_', '\_') || '%%'
             AS pat
    FROM (SELECT public.people_norm(%(q)s) AS qn) n
)
"""

# The prefix tier needs a tsquery with a prefix for each token. The tokens hold only letters
# and digits, so the string is safe for to_tsquery.
_PREFIX_QUERY = "(SELECT to_tsquery('simple', string_agg(t || ':*', ' & ')) FROM unnest(q.toks) t)"


def name_score(column: str) -> str:
    """The score of one name (a normal form in `column`) against the query. 0 is no match."""
    return f"""GREATEST(
        CASE WHEN {column} = q.qn THEN 1.0 ELSE 0 END,
        CASE WHEN cardinality(q.toks) > 0
                  AND to_tsvector('simple', {column}) @@ {_PREFIX_QUERY} THEN 0.9 ELSE 0 END,
        (SELECT CASE WHEN count(*) = cardinality(q.toks) AND count(*) > 0
                     THEN 0.85 * avg(best) ELSE 0 END
         FROM (SELECT (SELECT max(similarity(w, t))
                       FROM regexp_split_to_table({column}, '[^[:alnum:]]+') w
                       WHERE w <> '') AS best
               FROM unnest(q.toks) t) x
         WHERE best >= 0.4),
        CASE WHEN similarity({column}, q.qn) >= 0.3 THEN similarity({column}, q.qn) ELSE 0 END,
        CASE WHEN {column} LIKE q.pat THEN 0.6 ELSE 0 END
    )"""  # noqa: S608 (only constants go into this string)


def text_match(document: str) -> str:
    """SQL: the full-text query of `%(q)s` matches the text in `document`.

    English and Dutch both run. A word that is a stop word in one language is dropped there.
    """
    return (
        f"(to_tsvector('english', {document}) @@ plainto_tsquery('english', %(q)s)"
        f" OR to_tsvector('dutch', {document}) @@ plainto_tsquery('dutch', %(q)s))"
    )


# Candidates of a name search: (id, matched_on, score). The caller joins the visible set.
NAME_CANDIDATES = f"""
SELECT r.id, r.matched_on, {name_score("r.nm")} AS score
FROM (
    SELECT e.id, 'name' AS matched_on, public.people_norm(e.display_name) AS nm
    FROM entities e JOIN vis ON vis.id = e.id
    WHERE e.type = 'person' AND e.display_name IS NOT NULL
    UNION ALL
    SELECT n.entity_id, n.kind, public.people_norm(n.name)
    FROM names n JOIN entities e ON e.id = n.entity_id AND e.type = 'person'
    JOIN vis ON vis.id = e.id
) r, q
UNION ALL
SELECT e.id, 'description', 0.5
FROM entities e JOIN vis ON vis.id = e.id
WHERE e.type = 'person' AND e.properties ->> 'description' IS NOT NULL
  AND {text_match("(e.properties ->> 'description')")}
"""  # noqa: S608 (only constants go into this string)


def name_candidates_sql() -> str:
    """The CTE text for `q` and `cand`. Use it after the visible set `vis`."""
    # SQL: only constants of the code go into this string.
    return f"{QUERY_CTE}, cand AS (SELECT * FROM ({NAME_CANDIDATES}) c WHERE c.score > 0)"  # noqa: S608


# --- notes -------------------------------------------------------------------------------


def search_notes(
    conn: psycopg.Connection,
    scope: Scope,
    query: str | None,
    about_id: str | None,
    date_from: dt.date | None,
    date_to: dt.date | None,
    limit: int,
) -> list[dict[str, Any]]:
    """Return rows (note id, date, text, source id, score), newest first.

    The caller checks the field group and turns the rows into note dicts.
    """
    params: dict[str, Any] = {
        "labels": list(scope.label_ids),
        "q": query,
        "about": about_id,
        "dfrom": date_from,
        "dto": date_to,
        "limit": limit,
    }
    base = (
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE}, {QUERY_CTE}"  # noqa: S608
        " SELECT n.entity_id, n.date, n.text, n.source_id, n.due_on, @SCORE@ AS score"
        " FROM notes n JOIN vis ON vis.id = n.entity_id JOIN entities ne ON ne.id = n.entity_id, q"
        " WHERE (%(about)s::uuid IS NULL OR EXISTS (SELECT 1 FROM note_links nl"
        "        WHERE nl.note_id = n.entity_id AND nl.entity_id = %(about)s::uuid))"
        "   AND (%(dfrom)s::date IS NULL OR n.date >= %(dfrom)s::date)"
        "   AND (%(dto)s::date IS NULL OR n.date <= %(dto)s::date)"
        "   @MATCH@"
        " ORDER BY n.date DESC, ne.created_at DESC, n.entity_id LIMIT %(limit)s"
    )
    if not query:
        sql = base.replace("@SCORE@", "NULL::real").replace("@MATCH@", "")
        return conn.execute(sql, params).fetchall()
    # Step 1: full text. Step 2, only if step 1 finds nothing: a trigram match for typos.
    tsq = "(plainto_tsquery('english', %(q)s) || plainto_tsquery('dutch', %(q)s))"
    sql = base.replace("@SCORE@", f"ts_rank(n.tsv, {tsq})").replace(
        "@MATCH@", f"AND n.tsv @@ {tsq}"
    )
    rows = conn.execute(sql, params).fetchall()
    if rows:
        return rows
    fuzzy = (
        "AND cardinality(q.toks) > 0 AND NOT EXISTS (SELECT 1 FROM unnest(q.toks) t"
        "    WHERE word_similarity(t, public.people_norm(n.text)) < 0.55)"
    )
    score = "(SELECT avg(word_similarity(t, public.people_norm(n.text))) FROM unnest(q.toks) t)"
    sql = base.replace("@SCORE@", score).replace("@MATCH@", fuzzy)
    return conn.execute(sql, params).fetchall()


# --- the miss log ------------------------------------------------------------------------


def log_miss(
    conn: psycopg.Connection, scope: Scope, tool: str, query: str, filters: dict | None = None
) -> None:
    """Write one row for a search with a text query and no result."""
    conn.execute(
        "INSERT INTO search_misses (key_id, tool, query, filters) VALUES (%s, %s, %s, %s)",
        (scope.key_id, tool, query, Jsonb(filters or {}, dumps=_dumps)),
    )


def _dumps(obj: Any) -> str:
    return json.dumps(obj, default=str)


def list_misses(conn: psycopg.Connection, days: int | None = None, limit: int = 50) -> list[dict]:
    """Group the misses by tool and normal form of the query. Most frequent first."""
    rows = conn.execute(
        "SELECT tool, public.people_norm(query) AS query, count(*) AS misses,"
        " count(*) FILTER (WHERE filters <> '{}'::jsonb) AS with_filters, max(at) AS last_at"
        " FROM search_misses"
        " WHERE (%(days)s::int IS NULL OR at >= now() - %(days)s * interval '1 day')"
        " GROUP BY tool, public.people_norm(query)"
        " ORDER BY count(*) DESC, max(at) DESC LIMIT %(limit)s",
        {"days": days, "limit": limit},
    ).fetchall()
    return [dict(r) for r in rows]


def prune_misses(conn: psycopg.Connection, days: int) -> int:
    """Delete the misses that are older than `days` days. Return how many."""
    cur = conn.execute(
        "DELETE FROM search_misses WHERE at < now() - %s * interval '1 day'", (days,)
    )
    return cur.rowcount
