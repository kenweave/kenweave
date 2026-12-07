"""Base and derived relations, calculated at query time with SQL.

The leak rule (docs/scopes.md): each edge that a query walks must have both ends in scope.
The edge CTEs below join the visible set on both ends, so a path never goes through a
hidden person. A link is active on the reference day, with the definition in periods.py.
The reference day is the parameter %(d)s: the day of the call, or the day of the store.
"""

import datetime as dt

import psycopg

from . import periods
from .errors import invalid
from .periods import active
from .scope import VISIBLE_CTE, Scope

# `partner` is a plain relation: two people who are a couple and are not married. No derived
# relation reads it (docs/data-model.md). `spo` below is for married spouses only.
BASE_RELATIONS = ("parent", "child", "spouse", "partner", "sibling", "friend", "knows")
DERIVED_RELATIONS = (
    "grandparent",
    "grandchild",
    "parents_sibling",
    "siblings_child",
    "cousin",
    "half_sibling",
    "step_parent",
    "step_child",
    "step_sibling",
    "step_grandparent",
    "step_grandchild",
    "parent_in_law",
    "grandparent_in_law",
    "child_in_law",
    "grandchild_in_law",
    "sibling_in_law",
)
ALL_RELATIONS = BASE_RELATIONS + DERIVED_RELATIONS

# The name of the parameter that holds the reference day.
REF = "%(d)s"


def edge_ctes(ref: str) -> str:
    """The edge sets. Each has two columns and both ends are visible.

    The links are active on the reference day (ref), with the definition in periods.py.
    #   par(child, parent): a parent relation with any qualifier except step.
    #   stp(child, parent): a parent relation with the qualifier step.
    #   spo(a, b): an active spouse relation, in both directions.
    #   sib(a, b): an explicit sibling relation, or two people who share a parent.
    """
    act = active("r", ref)
    return f"""
par AS (
    SELECT r.object_id AS child, r.subject_id AS parent FROM relations r
    WHERE r.predicate = 'parent' AND r.qualifier IS DISTINCT FROM 'step'
      AND {act}
      AND r.subject_id IN (SELECT id FROM vis) AND r.object_id IN (SELECT id FROM vis)
),
stp AS (
    SELECT r.object_id AS child, r.subject_id AS parent FROM relations r
    WHERE r.predicate = 'parent' AND r.qualifier = 'step'
      AND {act}
      AND r.subject_id IN (SELECT id FROM vis) AND r.object_id IN (SELECT id FROM vis)
),
spo AS (
    SELECT r.subject_id AS a, r.object_id AS b FROM relations r
    WHERE r.predicate = 'spouse' AND {act}
      AND r.subject_id IN (SELECT id FROM vis) AND r.object_id IN (SELECT id FROM vis)
    UNION
    SELECT r.object_id, r.subject_id FROM relations r
    WHERE r.predicate = 'spouse' AND {act}
      AND r.subject_id IN (SELECT id FROM vis) AND r.object_id IN (SELECT id FROM vis)
),
sib AS (
    SELECT r.subject_id AS a, r.object_id AS b FROM relations r
    WHERE r.predicate = 'sibling'
      AND r.subject_id IN (SELECT id FROM vis) AND r.object_id IN (SELECT id FROM vis)
    UNION
    SELECT r.object_id, r.subject_id FROM relations r
    WHERE r.predicate = 'sibling'
      AND r.subject_id IN (SELECT id FROM vis) AND r.object_id IN (SELECT id FROM vis)
    UNION
    SELECT p1.child, p2.child FROM par p1 JOIN par p2
      ON p1.parent = p2.parent AND p1.child <> p2.child
),
"""  # noqa: S608 (only constants go into this string)


EDGES = edge_ctes(REF)


# A parent relation with the qualifier step, or the active spouse of a parent
# who is not a parent of this person.
STEP_PARENTS = """
        SELECT parent AS id FROM stp WHERE child = %(x)s
        UNION
        SELECT s.b FROM par p JOIN spo s ON s.a = p.parent
        WHERE p.child = %(x)s AND s.b <> %(x)s
          AND NOT EXISTS (SELECT 1 FROM par q WHERE q.child = %(x)s AND q.parent = s.b)
"""

# The inverse of STEP_PARENTS. A child of this person with the qualifier step, or a child
# of an active spouse who is not a child of this person.
STEP_CHILDREN = """
        SELECT child AS id FROM stp WHERE parent = %(x)s
        UNION
        SELECT c.child FROM spo s JOIN par c ON c.parent = s.b
        WHERE s.a = %(x)s AND c.child <> %(x)s
          AND NOT EXISTS (SELECT 1 FROM par q WHERE q.parent = %(x)s AND q.child = c.child)
"""


def _symmetric(predicate: str, act: str) -> str:
    """The other end of a symmetric link between two people, for example `friend`."""
    return f"""
        SELECT r.object_id AS id FROM relations r
        WHERE r.predicate = '{predicate}' AND {act} AND r.subject_id = %(x)s
          AND r.object_id IN (SELECT id FROM vis)
        UNION
        SELECT r.subject_id FROM relations r
        WHERE r.predicate = '{predicate}' AND {act} AND r.object_id = %(x)s
          AND r.subject_id IN (SELECT id FROM vis)
    """  # noqa: S608 (only constants of the code go into this string)


def relation_queries(ref: str) -> dict[str, str]:
    """The final SELECT of each relation. %(x)s is the start person. Each returns a column "id"."""
    act = active("r", ref)
    return {
        "parent": "SELECT parent AS id FROM par WHERE child = %(x)s",
        "child": "SELECT child AS id FROM par WHERE parent = %(x)s",
        "spouse": "SELECT b AS id FROM spo WHERE a = %(x)s",
        "sibling": "SELECT b AS id FROM sib WHERE a = %(x)s",
        "partner": _symmetric("partner", act),
        "friend": _symmetric("friend", act),
        "knows": _symmetric("knows", act),
        "grandparent": """
        SELECT p2.parent AS id FROM par p1 JOIN par p2 ON p2.child = p1.parent
        WHERE p1.child = %(x)s
    """,
        "grandchild": """
        SELECT p2.child AS id FROM par p1 JOIN par p2 ON p2.parent = p1.child
        WHERE p1.parent = %(x)s
    """,
        "parents_sibling": """
        SELECT s.b AS id FROM par p JOIN sib s ON s.a = p.parent
        WHERE p.child = %(x)s AND s.b <> %(x)s
    """,
        "siblings_child": """
        SELECT p.child AS id FROM sib s JOIN par p ON p.parent = s.b
        WHERE s.a = %(x)s AND p.child <> %(x)s
    """,
        "cousin": """
        SELECT c.child AS id FROM par p JOIN sib s ON s.a = p.parent
          JOIN par c ON c.parent = s.b
        WHERE p.child = %(x)s AND c.child <> %(x)s
    """,
        # Two people who share at least one parent, where each has a parent that the other
        # does not have. Only parents in scope count. A hidden or unknown parent must not
        # turn full siblings into half-siblings, so both sides need a known own parent.
        "half_sibling": """
        SELECT DISTINCT p2.child AS id FROM par p1 JOIN par p2
          ON p2.parent = p1.parent AND p2.child <> p1.child
        WHERE p1.child = %(x)s
          AND EXISTS (SELECT 1 FROM par a WHERE a.child = p1.child
                      AND NOT EXISTS (SELECT 1 FROM par b
                                      WHERE b.child = p2.child AND b.parent = a.parent))
          AND EXISTS (SELECT 1 FROM par a WHERE a.child = p2.child
                      AND NOT EXISTS (SELECT 1 FROM par b
                                      WHERE b.child = p1.child AND b.parent = a.parent))
    """,
        # A parent relation with the qualifier step, or the active spouse of a parent
        # who is not a parent of this person.
        "step_parent": STEP_PARENTS,
        # A child of this person with the qualifier step, or a child of an active spouse
        # who is not a child of this person.
        "step_child": STEP_CHILDREN,
        # A child of a step-parent who shares no parent with this person.
        "step_sibling": f"""
        SELECT c.child AS id FROM ({STEP_PARENTS.replace("AS id", "AS sp", 1)}) st
          JOIN par c ON c.parent = st.sp
        WHERE c.child <> %(x)s
          AND NOT EXISTS (SELECT 1 FROM par a JOIN par b ON a.parent = b.parent
                          WHERE a.child = %(x)s AND b.child = c.child)
    """,  # noqa: S608 (only constants go into this string)
        # A child of a step-child who is not already a grandchild. The step-child edges
        # carry the active-spouse rule, the step-qualifier rule and the leak rule.
        "step_grandchild": f"""
        SELECT c.child AS id FROM ({STEP_CHILDREN.replace("AS id", "AS sc", 1)}) st
          JOIN par c ON c.parent = st.sc
        WHERE c.child <> %(x)s
          AND NOT EXISTS (SELECT 1 FROM par p1 JOIN par p2 ON p2.parent = p1.child
                          WHERE p1.parent = %(x)s AND p2.child = c.child)
    """,  # noqa: S608 (only constants go into this string)
        # The inverse: a step-parent of a parent of this person, who is not already a
        # grandparent. The same step-parent rule as `step_parent` holds.
        "step_grandparent": """
        SELECT t.id AS id FROM (
          SELECT st.parent AS id
          FROM par p1
          JOIN stp st ON st.child = p1.parent
          WHERE p1.child = %(x)s
          UNION
          SELECT s.b AS id
          FROM par p1
          JOIN par p2 ON p2.child = p1.parent
          JOIN spo s ON s.a = p2.parent
          WHERE p1.child = %(x)s
            AND s.b <> p1.parent
            AND NOT EXISTS (SELECT 1 FROM par q
                            WHERE q.child = p1.parent AND q.parent = s.b)
        ) t
        WHERE NOT EXISTS (
          SELECT 1 FROM par g1 JOIN par g2 ON g2.child = g1.parent
          WHERE g1.child = %(x)s AND g2.parent = t.id
        )
    """,
        "parent_in_law": """
        SELECT p.parent AS id FROM spo s JOIN par p ON p.child = s.b
        WHERE s.a = %(x)s AND p.parent <> %(x)s
    """,
        # The grandparent of the active spouse. The grandparent uses the same parent links as
        # `grandparent`, so a step link gives no grandparent-in-law.
        "grandparent_in_law": """
        SELECT p2.parent AS id FROM spo s JOIN par p1 ON p1.child = s.b
        JOIN par p2 ON p2.child = p1.parent
        WHERE s.a = %(x)s AND p2.parent <> %(x)s
    """,
        "child_in_law": """
        SELECT s.b AS id FROM par p JOIN spo s ON s.a = p.child
        WHERE p.parent = %(x)s AND s.b <> %(x)s
    """,
        # The active spouse of a grandchild. The grandchild uses the same parent links as
        # `grandchild`, so a step link gives no grandchild-in-law.
        "grandchild_in_law": """
        SELECT s.b AS id FROM par p1 JOIN par p2 ON p2.parent = p1.child
        JOIN spo s ON s.a = p2.child
        WHERE p1.parent = %(x)s AND s.b <> %(x)s
    """,
        # The spouse of a sibling, or the sibling of a spouse. The spouse of the sibling of a
        # spouse is not in the set: most people do not call that person an in-law.
        "sibling_in_law": """
        SELECT s.b AS id FROM sib x JOIN spo s ON s.a = x.b
        WHERE x.a = %(x)s AND s.b <> %(x)s
        UNION
        SELECT x.b FROM spo s JOIN sib x ON x.a = s.b
        WHERE s.a = %(x)s AND x.b <> %(x)s
    """,
    }


QUERIES = relation_queries(REF)


def related_ids(
    conn: psycopg.Connection,
    scope: Scope,
    person_id: str,
    relation: str,
    date: dt.date | None = None,
) -> list[str]:
    """Return the IDs of the people that have `relation` to the person, inside the scope.

    Without a date, the answer is current, on the day of the store. The caller must check
    that the start person is visible.
    """
    if relation not in QUERIES:
        raise invalid(f"Unknown relation '{relation}'.")
    # SQL: constants, and a relation name that the code checked against QUERIES.
    sql = f"WITH {VISIBLE_CTE}, {EDGES} res AS ({QUERIES[relation]}) SELECT DISTINCT id FROM res"  # noqa: S608
    rows = conn.execute(
        sql,
        {
            "x": person_id,
            "labels": list(scope.label_ids),
            "d": date if date is not None else periods.today(),
        },
    ).fetchall()
    return [str(r["id"]) for r in rows]
