"""The `how_related` tool: how person A is related to person B.

A small model got in-law relations wrong when it read raw relations (2026-11-18). This tool
does the reasoning in the store. It returns a relation name, a word with the gender, one
sentence and the path with the people in between.

Two parts, both inside the leak rule (docs/scopes.md):

- The name comes from the relation queries in `derived.py`, so each definition stays in one
  place. The first match in `PRIORITY` wins.
- The path comes from a breadth-first search over the edges of `derived.EDGES`. Each edge has
  both ends visible, so a path never goes through a hidden person, and a hidden person never
  makes a path shorter.

A link is active on the reference day, with the definition in `periods.py`. The reference day
is the parameter %(d)s: the day of the call, or the day of the store.
"""

import datetime as dt
from collections import deque

import psycopg

from . import periods
from .derived import EDGES, QUERIES
from .errors import invalid
from .periods import active
from .scope import VISIBLE_CTE, Scope
from .service import Row, _one_visible, _params, _ref, _ref_for, _visible_entities
from .words import label

# The longest path that the tool looks for. Each named relation needs at most three steps.
# A longer path is seldom useful to an agent, and the search gets large.
MAX_STEPS = 4

# The order in which a relation name wins if more than one fits. A closer relation comes
# first. A half-sibling is also a sibling, so the more exact name comes first.
PRIORITY = (
    "spouse",
    "partner",
    "parent",
    "child",
    "half_sibling",
    "sibling",
    "step_parent",
    "step_child",
    "step_sibling",
    "grandparent",
    "grandchild",
    "step_grandparent",
    "step_grandchild",
    "parents_sibling",
    "siblings_child",
    "parent_in_law",
    "grandparent_in_law",
    "child_in_law",
    "grandchild_in_law",
    "sibling_in_law",
    "cousin",
    "friend",
    "knows",
)

# The kinds of path steps, in the order that wins between two paths of the same length.
# An edge (kind, a, b) means "a is the <kind> of b".
STEP_KINDS = (
    "spouse", "partner", "parent", "child", "sibling", "step_parent", "step_child",
    "friend", "knows",
)  # fmt: skip

_UNION = " UNION ALL ".join(
    # SQL: only constants. The names come from the fixed tuple PRIORITY.
    f"SELECT '{name}' AS rel, {rank} AS rank, q.id FROM ({QUERIES[name]}) q"  # noqa: S608
    for rank, name in enumerate(PRIORITY)
)
NAME_SQL = (
    f"WITH {VISIBLE_CTE}, {EDGES} res AS ({_UNION}) "  # noqa: S608 (only constants)
    "SELECT rel FROM res WHERE id = %(a)s ORDER BY rank LIMIT 1"
)


def neighbour_sql(ref: str) -> str:
    """The steps out of a set of people (the frontier).

    Each step has both ends visible, and each kind is the same as the kinds of `STEP_KINDS`.
    The query reads only the relations that touch the frontier, so the cost does not grow
    with the size of the store. A shared parent needs one more hop: the children of the
    parents of the frontier. The links are active on the reference day (ref).
    """
    act = active("r", ref)
    return f"""
WITH {VISIBLE_CTE},
f AS (SELECT unnest(%(f)s::uuid[]) AS id),
cur AS (
    SELECT r.* FROM relations r
    WHERE {act}
      AND r.subject_id IN (SELECT id FROM vis) AND r.object_id IN (SELECT id FROM vis)
      AND (r.subject_id IN (SELECT id FROM f) OR r.object_id IN (SELECT id FROM f))
),
par AS (
    SELECT object_id AS child, subject_id AS parent, qualifier IS NOT DISTINCT FROM 'step' AS stp
    FROM cur WHERE predicate = 'parent'
),
own AS (SELECT child, parent FROM par WHERE NOT stp AND child IN (SELECT id FROM f)),
sib AS (
    SELECT o.child AS a, r.object_id AS b FROM own o
    JOIN relations r ON r.subject_id = o.parent AND r.predicate = 'parent'
      AND r.qualifier IS DISTINCT FROM 'step'
      AND {active("r", ref)}
      AND r.object_id <> o.child AND r.object_id IN (SELECT id FROM vis)
    UNION
    SELECT subject_id, object_id FROM relations
    WHERE predicate = 'sibling' AND subject_id IN (SELECT id FROM f)
      AND object_id IN (SELECT id FROM vis)
    UNION
    SELECT object_id, subject_id FROM relations
    WHERE predicate = 'sibling' AND object_id IN (SELECT id FROM f)
      AND subject_id IN (SELECT id FROM vis)
)
SELECT 'spouse' AS kind, subject_id AS a, object_id AS b FROM cur WHERE predicate = 'spouse'
UNION ALL SELECT 'spouse', object_id, subject_id FROM cur WHERE predicate = 'spouse'
UNION ALL SELECT 'partner', subject_id, object_id FROM cur WHERE predicate = 'partner'
UNION ALL SELECT 'partner', object_id, subject_id FROM cur WHERE predicate = 'partner'
UNION ALL SELECT 'parent', parent, child FROM par WHERE NOT stp
UNION ALL SELECT 'child', child, parent FROM par WHERE NOT stp
UNION ALL SELECT 'step_parent', parent, child FROM par WHERE stp
UNION ALL SELECT 'step_child', child, parent FROM par WHERE stp
UNION ALL SELECT 'sibling', a, b FROM sib
UNION ALL SELECT 'friend', subject_id, object_id FROM cur WHERE predicate = 'friend'
UNION ALL SELECT 'friend', object_id, subject_id FROM cur WHERE predicate = 'friend'
UNION ALL SELECT 'knows', subject_id, object_id FROM cur WHERE predicate = 'knows'
UNION ALL SELECT 'knows', object_id, subject_id FROM cur WHERE predicate = 'knows'
"""  # noqa: S608 (only constants go into this string)


def _relation_name(
    conn: psycopg.Connection, scope: Scope, a: str, b: str, d: dt.date
) -> str | None:
    """Return the relation that A has to B, or None. The queries start at B."""
    row = conn.execute(NAME_SQL, _params(scope, x=b, a=a, d=d)).fetchone()
    return row["rel"] if row else None


def _steps_out_of(
    conn: psycopg.Connection, scope: Scope, frontier: set[str], d: dt.date
) -> list[tuple[str, str, str]]:
    """Return the steps (kind, from, to) that start in the frontier. Both ends are visible."""
    rows = conn.execute(neighbour_sql("%(d)s"), _params(scope, f=list(frontier), d=d)).fetchall()
    # Knows is symmetric and the SQL returns it in both directions, so the filter on `a`
    # is the only filter needed. A row from a person outside the frontier is not an edge.
    return [(r["kind"], str(r["a"]), str(r["b"])) for r in rows if str(r["a"]) in frontier]


def _near(conn: psycopg.Connection, scope: Scope, start: str, radius: int, d: dt.date) -> set[str]:
    """Return the people at most `radius` steps from the start person."""
    seen = {start}
    frontier = {start}
    for _ in range(radius):
        frontier = {to for _, _, to in _steps_out_of(conn, scope, frontier, d)} - seen
        if not frontier:
            break
        seen |= frontier
    return seen


def _shortest_path(
    conn: psycopg.Connection, scope: Scope, a: str, b: str, d: dt.date
) -> list[tuple[str, str, str]] | None:
    """Return the steps (from, kind, to) of a shortest path from A to B, or None.

    The search does not load all edges. Each node on a path of at most MAX_STEPS steps is
    within half of that from A or from B. So the store reads the people near A and near B,
    then the steps among them, and a breadth-first search runs on that small set. Each step
    exists in both directions, so the search from B finds the same people as a search to B.
    """
    radius = (MAX_STEPS + 1) // 2
    near = _near(conn, scope, a, radius, d) | _near(conn, scope, b, radius, d)
    rank = {kind: i for i, kind in enumerate(STEP_KINDS)}
    edges: dict[str, set[tuple[int, str, str]]] = {}
    for kind, src, dst in _steps_out_of(conn, scope, near, d):
        if dst in near:
            edges.setdefault(src, set()).add((rank[kind], dst, kind))
    # The sort makes the answer the same on each call: the kind of step first, then the ID.
    came_from: dict[str, tuple[str, str]] = {}
    depth = {a: 0}
    queue = deque([a])
    while queue:
        node = queue.popleft()
        if node == b:
            break
        if depth[node] == MAX_STEPS:
            continue
        for _, nxt, kind in sorted(edges.get(node, ())):
            if nxt not in depth:
                depth[nxt] = depth[node] + 1
                came_from[nxt] = (node, kind)
                queue.append(nxt)
    if b not in depth:
        return None
    steps = []
    node = b
    while node != a:
        prev, kind = came_from[node]
        steps.append((prev, kind, node))
        node = prev
    return steps[::-1]


# Who has a relation to B, among some candidates. The queries start at B, so one query
# answers for all candidates. The first match in PRIORITY wins for each candidate.
MANY_SQL = (
    f"WITH {VISIBLE_CTE}, {EDGES} res AS ({_UNION}) "  # noqa: S608 (only constants)
    "SELECT DISTINCT ON (id) id, rel FROM res WHERE id = ANY(%(c)s::uuid[]) ORDER BY id, rank"
)


def housemates_sql(ref: str) -> str:
    """The people who live in a household with the person, on the reference day (ref).

    Both ends are visible.
    """
    return f"""
WITH {VISIBLE_CTE}
SELECT m.subject_id AS person, m.object_id AS place FROM relations p
JOIN relations m ON m.object_id = p.object_id AND m.predicate = 'lives_at'
  AND m.subject_id <> p.subject_id
  AND {active("m", ref)}
WHERE p.predicate = 'lives_at' AND p.subject_id = %(x)s
  AND {active("p", ref)}
  AND p.object_id IN (SELECT id FROM vis) AND m.subject_id IN (SELECT id FROM vis)
ORDER BY m.object_id, m.subject_id
"""  # noqa: S608 (only constants go into this string)


def _relations_to(
    conn: psycopg.Connection, scope: Scope, target: str, candidates: list[str], d: dt.date
) -> dict[str, str]:
    """Return the relation name that each candidate has to the target. No match, no entry."""
    if not candidates:
        return {}
    rows = conn.execute(MANY_SQL, _params(scope, x=target, c=candidates, d=d)).fetchall()
    return {str(r["id"]): r["rel"] for r in rows}


def _household_hint(
    conn: psycopg.Connection,
    scope: Scope,
    a: Row,
    b: Row,
    show_gender: bool,
    d: dt.date,
) -> dict | None:
    """Tell if A or B shares a household with a person who is related to the other.

    This is a hint and not a relation. A shared household does not make two people kin.
    The households, the housemates and the people on the way are all visible (housemates_sql
    and the relation queries filter both ends). The links are active on the reference day.
    """
    rank = {name: i for i, name in enumerate(PRIORITY)}
    best: tuple[tuple[int, int], dict] | None = None
    for side, (near, far) in enumerate(((a, b), (b, a))):
        near_id, far_id = str(near["id"]), str(far["id"])
        mates = conn.execute(housemates_sql("%(d)s"), _params(scope, x=near_id, d=d)).fetchall()
        if not mates:
            continue
        place_of = {str(m["person"]): str(m["place"]) for m in mates}
        # The other of the two lives in the household: the hint names that person.
        if far_id in place_of:
            found = _visible_entities(conn, scope, [place_of[far_id]])
            hint_rank = (-1, side)
            if best is None or hint_rank < best[0]:
                place = _ref(found[place_of[far_id]])
                text = f"{_display(_ref(near))} lives in one household with {_display(_ref(far))}."
                best = (
                    hint_rank,
                    {
                        "housemate": _ref(far),
                        "household": place,
                        "relation": None,
                        "label": None,
                        "text": text,
                    },
                )
            continue
        related = _relations_to(conn, scope, far_id, list(place_of), d)
        for mate_id, relation in related.items():
            key = (rank[relation], side)
            if best is not None and key >= best[0]:
                continue
            people = _visible_entities(conn, scope, [mate_id, place_of[mate_id]])
            mate, place = people[mate_id], people[place_of[mate_id]]
            word = label(relation, mate["gender"] if show_gender else None)
            text = (
                f"{_display(_ref(near))} lives in one household with {_display(_ref(mate))}, "
                f"who is the {word} of {_display(_ref(far))}."
            )
            best = (
                key,
                {
                    "housemate": _ref(mate),
                    "household": _ref(place),
                    "relation": relation,
                    "label": word,
                    "text": text,
                },
            )
    return best[1] if best else None


def place_links_sql(ref: str) -> str:
    """The member_of links of a person to a visible place, with the role, on the reference
    day (ref). Both ends are visible, so the hint leaks nothing (docs/scopes.md). The
    newest start date comes first."""
    return f"""
WITH {VISIBLE_CTE}
SELECT r.object_id AS place, r.role, e.display_name
FROM relations r JOIN entities e ON e.id = r.object_id
WHERE r.predicate = 'member_of' AND r.subject_id = %(x)s
  AND {active("r", ref)}
  AND r.object_id IN (SELECT id FROM vis)
ORDER BY r.start_date DESC NULLS LAST, e.display_name
"""  # noqa: S608 (only constants go into this string)


def _place_hint(conn: psycopg.Connection, scope: Scope, a: Row, b: Row, d: dt.date) -> dict | None:
    """Tell if A and B are members of one visible place, with both roles, on the reference day.

    This is a hint and not a relation. A shared place does not make two people kin, so
    `found` stays false. The household hint wins when it fits.
    """
    links = place_links_sql("%(d)s")
    b_places = {
        str(row["place"]): row
        for row in conn.execute(links, _params(scope, x=str(b["id"]), d=d)).fetchall()
    }
    for row in conn.execute(links, _params(scope, x=str(a["id"]), d=d)).fetchall():
        other = b_places.get(str(row["place"]))
        if other is None:
            continue
        place = _visible_entities(conn, scope, [str(row["place"])])[str(row["place"])]
        # A link without a role gets the word 'member', so the sentence keeps one shape.
        a_word = (row["role"] or "").strip() or "member"
        b_word = (other["role"] or "").strip() or "member"
        text = (
            f"{_display(_ref(a))} is {_article(a_word)} {a_word} at {row['display_name']}, "
            f"where {_display(_ref(b))} is {_article(b_word)} {b_word}."
        )
        return {"place": _ref(place), "a_role": row["role"], "b_role": other["role"], "text": text}
    return None


def _article(word: str) -> str:
    """'an' before a vowel sound in the common case ("an assistant teacher"), else 'a'.

    A spelling rule only: a role such as "hour helper" or "union rep" can still get the wrong
    word. The role is free text, so a full rule would need a dictionary.
    """
    return "an" if word[:1].lower() in "aeiou" else "a"


def _display(ref: dict) -> str:
    return ref["name"] or ref.get("description") or "a person with no name"


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _and_list(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def how_related(
    conn: psycopg.Connection,
    scope: Scope,
    a_id: str,
    b_id: str,
    date: dt.date | None = None,
) -> dict:
    """How person A is related to person B, on the day of the call or the day of the store."""
    scope.require_field("relations")
    if a_id == b_id:
        raise invalid("The 'a_id' and the 'b_id' are the same person. Give two different people.")
    a = _one_visible(conn, scope, a_id, "person")
    b = _one_visible(conn, scope, b_id, "person")
    show_gender = scope.can_see("gender")
    d = date if date is not None else periods.today()

    def gender(row: dict) -> str | None:
        return row["gender"] if show_gender else None

    steps = _shortest_path(conn, scope, a_id, b_id, d) or []
    # Each named relation needs at most three steps of the same edges (a test checks it), so
    # with no path there is no name. The name query is the slow part, so it runs only if needed.
    relation = _relation_name(conn, scope, a_id, b_id, d) if steps else None
    people = _visible_entities(conn, scope, [s[0] for s in steps] + [b_id], "person")
    path = [
        {
            "from": _ref_for(scope, people[src]),
            "relation": kind,
            "label": label(kind, gender(people[src])),
            "to": _ref_for(scope, people[dst]),
        }
        for src, kind, dst in steps
    ]
    a_name, b_name = _display(_ref(a)), _display(_ref(b))
    rel_label = label(relation, gender(a)) if relation else None
    if relation:
        sentence = f"{a_name} is the {rel_label} of {b_name}."
    elif len(path) == 1:
        sentence = _capital(
            f"{_display(path[0]['from'])} is the {path[0]['label']} of {_display(path[0]['to'])}."
        )
    elif path:
        between = _and_list([_display(p["to"]) for p in path[:-1]])
        sentence = f"{a_name} is related to {b_name} through {between}."
    else:
        sentence = f"No relation found between {a_name} and {b_name}."
    found = bool(path) or relation is not None
    # The hints are for the case with no relation. They never change `found`. The household
    # hint wins when it fits, and the place hint covers the rest. Both follow the reference day.
    household_hint = None if found else _household_hint(conn, scope, a, b, show_gender, d)
    place_hint = None if (found or household_hint) else _place_hint(conn, scope, a, b, d)
    if household_hint:
        sentence = f"{sentence} {_capital(household_hint['text'])}"
    if place_hint:
        sentence = f"{sentence} {_capital(place_hint['text'])}"
    # A description such as "the father from the daycare" can start a sentence.
    sentence = _capital(sentence)
    return {
        "a": _ref_for(scope, a),
        "b": _ref_for(scope, b),
        "found": found,
        "relation": relation,
        "label": rel_label,
        "date": date.isoformat() if date else None,
        "sentence": sentence,
        "path": path,
        "household_hint": household_hint,
        "place_hint": place_hint,
    }


def qualifier_sql(ref: str) -> str:
    """A parent relation can have a qualifier. The household page shows 'adoptive' and
    'foster' as the role. 'biological' is the normal case, so the page leaves it out.
    The links are active on the reference day (ref). Both ends are visible."""
    return f"""
WITH {VISIBLE_CTE}
SELECT r.subject_id AS parent, r.object_id AS child, r.qualifier FROM relations r
WHERE r.predicate = 'parent'
  AND r.qualifier IN ('adoptive', 'foster')
  AND {active("r", ref)}
  AND r.subject_id = ANY(%(m)s::uuid[]) AND r.object_id = ANY(%(m)s::uuid[])
  AND r.subject_id IN (SELECT id FROM vis) AND r.object_id IN (SELECT id FROM vis)
"""  # noqa: S608 (only constants go into this string)


def household_relations(
    conn: psycopg.Connection,
    scope: Scope,
    members: list[dict],
    date: dt.date | None = None,
) -> dict[str, list]:
    """Show how the members of a household are related to each other.

    `members` are the visible people that live there now, as `_ref` dicts with a "gender" key
    or without. The answer has, for each member, the groups "<word> of <names>", and the list
    of members with no relation to another member. `knows` and `friend` do not count: a
    friend in the house is the case that the list must show. Each relation comes from the queries of
    `derived.py`, so both ends are visible and a hidden person changes nothing.
    """
    if not scope.can_see("relations") or not members:
        return {"relations": [], "without_relation": []}
    d = date if date is not None else periods.today()
    ids = [str(m["id"]) for m in members]
    people = _visible_entities(conn, scope, ids, "person")
    show_gender = scope.can_see("gender")
    # rel[u][v] = the relation that u has to v.
    rel: dict[str, dict[str, str]] = {u: {} for u in ids}
    for v in ids:
        for u, name in _relations_to(conn, scope, v, [x for x in ids if x != v], d).items():
            if name not in ("knows", "friend"):
                rel[u][v] = name
    qualifier = {
        (str(r["parent"]), str(r["child"])): r["qualifier"]
        for r in conn.execute(qualifier_sql("%(d)s"), _params(scope, m=ids, d=d)).fetchall()
    }
    out, missing = [], []
    for u in ids:
        if u not in people:
            continue
        gender = people[u]["gender"] if show_gender else None
        groups: dict[tuple[str, str | None], list[str]] = {}
        for v, name in rel[u].items():
            # "u is the child of v" means that v is the parent of u.
            qual = qualifier.get((v, u)) if name == "child" else None
            qual = qual or (qualifier.get((u, v)) if name == "parent" else None)
            groups.setdefault((name, qual), []).append(v)
        # A closer relation first, then a plain one before a qualified one. The order is fixed.
        items = []
        for (name, qual), targets in sorted(
            groups.items(), key=lambda g: (PRIORITY.index(g[0][0]), g[0][1] or "")
        ):
            word = label(name, gender)
            names = sorted(_display(_ref(people[t])) for t in targets if t in people)
            items.append(
                {
                    "relation": name,
                    "qualifier": qual,
                    "label": f"{qual} {word}" if qual else word,
                    "to": names,
                    "text": f"{qual + ' ' if qual else ''}{word} of {_and_list(names)}",
                }
            )
        entry = {"person": _ref(people[u]), "relations": items}
        out.append(entry)
        if not items:
            missing.append(entry["person"])
    return {"relations": out, "without_relation": missing}
