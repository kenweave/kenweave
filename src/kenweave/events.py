"""Events: `add_event` and `find_event`. See docs/plans/done/phase-1-plan.md, section 5.

An event is an entity of type `event`. Its date and end date are text in `properties`. The
place is the relation `event —held_at→ place`. A person who was there has `person —attends→
event`. The name, date and description are always visible. The place and the people come from
relations, so they need the field group `relations`.
"""

import datetime as dt
from typing import Any

import psycopg

from . import search
from .errors import invalid, not_found
from .scope import VISIBLE_CTE, Scope
from .service import (
    _ENTITY_COLS,
    _new_entity,
    _one_visible,
    _params,
    _ref,
    _refuse_forgotten,
    _visible_entities,
    add_relation,
)

_DESCRIPTION = "(e.properties ->> 'description')"


def _event_out(conn: psycopg.Connection, scope: Scope, event_id: str) -> dict[str, Any]:
    row = _one_visible(conn, scope, event_id, "event")
    props = row["properties"] or {}
    out: dict[str, Any] = {
        "id": event_id,
        "name": row["name"],
        "date": props.get("date"),
        "end_date": props.get("end_date"),
        "description": props.get("description"),
    }
    if scope.can_see("relations"):
        place = conn.execute(
            # SQL: only constants of the code go into this string.
            f"WITH {VISIBLE_CTE} SELECT {_ENTITY_COLS} FROM relations r"  # noqa: S608
            " JOIN entities e ON e.id = r.object_id JOIN vis ON vis.id = e.id"
            " WHERE r.predicate = 'held_at' AND r.subject_id = %(ev)s"
            " ORDER BY r.created_at LIMIT 1",
            _params(scope, ev=event_id),
        ).fetchone()
        people = conn.execute(
            # SQL: only constants of the code go into this string.
            f"WITH {VISIBLE_CTE} SELECT {_ENTITY_COLS} FROM relations r"  # noqa: S608
            " JOIN entities e ON e.id = r.subject_id JOIN vis ON vis.id = e.id"
            " WHERE r.predicate = 'attends' AND r.object_id = %(ev)s AND e.type = 'person'"
            " ORDER BY lower(e.display_name) NULLS LAST, e.id",
            _params(scope, ev=event_id),
        ).fetchall()
        out["place"] = _ref(place) if place else None
        out["people"] = [_ref(p) for p in people]
    return out


def get_event(conn: psycopg.Connection, scope: Scope, event_id: str) -> dict[str, Any]:
    """One event by ID. A hidden or unknown event gives `not_found`."""
    _one_visible(conn, scope, event_id, "event")
    return _event_out(conn, scope, event_id)


def add_event(
    conn: psycopg.Connection,
    scope: Scope,
    name: str,
    date: dt.date | None = None,
    end_date: dt.date | None = None,
    description: str | None = None,
    place_id: str | None = None,
    people_ids: list[str] | None = None,
    source_id: str | None = None,
) -> dict:
    scope.require_write()
    scope.require_field("relations")
    name = (name or "").strip()
    description = (description or "").strip() or None
    if not name:
        raise invalid("An event needs a name.")
    if end_date and not date:
        raise invalid("An end date needs a date.")
    if date and end_date and end_date < date:
        raise invalid("The 'end_date' is before the 'date'. Give an 'end_date' after the 'date'.")
    people_ids = list(dict.fromkeys(people_ids or []))

    ids = people_ids + [i for i in (place_id, source_id) if i]
    found = _visible_entities(conn, scope, ids)
    if any(i not in found for i in ids):
        raise not_found()
    if any(found[p]["type"] != "person" for p in people_ids):
        raise invalid("The people of an event must be people.")
    _refuse_forgotten(conn, *people_ids)
    if place_id and found[place_id]["type"] != "place":
        raise invalid("The place of an event must be a place.")

    existing = conn.execute(
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE} SELECT e.id FROM entities e JOIN vis ON vis.id = e.id"  # noqa: S608
        " WHERE e.type = 'event'"
        "   AND public.people_norm(e.display_name) = public.people_norm(%(n)s)"
        "   AND e.properties ->> 'date' IS NOT DISTINCT FROM %(d)s"
        " ORDER BY e.created_at LIMIT 1",
        _params(scope, n=name, d=date.isoformat() if date else None),
    ).fetchone()
    note_id = source_id if source_id and found[source_id]["type"] == "note" else None
    created = existing is None
    if existing:
        event_id = str(existing["id"])
    else:
        props: dict[str, Any] = {}
        if date:
            props["date"] = date.isoformat()
        if end_date:
            props["end_date"] = end_date.isoformat()
        event_id = _new_entity(
            conn, scope, "add_event", "event", name, description, note_id=note_id, properties=props
        )

    # Count only a place that the key can see. If a hidden place blocked the call, the
    # answer would show "place: null", and the key would learn that a hidden place exists.
    has_place = conn.execute(
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE} SELECT 1 FROM relations r JOIN vis ON vis.id = r.object_id"  # noqa: S608
        " WHERE r.predicate = 'held_at' AND r.subject_id = %(ev)s",
        _params(scope, ev=event_id),
    ).fetchone()
    if place_id and not has_place:
        add_relation(conn, scope, event_id, "held_at", place_id, source_id=source_id)
    for person_id in people_ids:
        add_relation(conn, scope, person_id, "attends", event_id, source_id=source_id)
    return {"created": created, "event": _event_out(conn, scope, event_id)}


def find_event(
    conn: psycopg.Connection,
    scope: Scope,
    query: str | None = None,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    place_id: str | None = None,
    person_id: str | None = None,
    limit: int = 10,
    log_miss: bool = False,
) -> list[dict]:
    """Find visible events. With a query, the best match comes first, else the newest."""
    query = query.strip() if query else None
    if date_from and date_to and date_to < date_from:
        raise invalid(
            "The 'date_to' is before the 'date_from'. Give a 'date_to' after the 'date_from'."
        )
    if place_id or person_id:
        scope.require_field("relations")
    if place_id and _one_visible(conn, scope, place_id)["type"] != "place":
        raise invalid("The 'place_id' is a person. Give the ID of a place. Use find_place.")
    if person_id:
        _one_visible(conn, scope, person_id, "person")

    if query:
        text_hit = search.text_match(_DESCRIPTION)
        score = (
            f"GREATEST({search.name_score('public.people_norm(e.display_name)')},"
            f" CASE WHEN {_DESCRIPTION} IS NOT NULL AND {text_hit} THEN 0.5 ELSE 0 END)"
        )
        cte = f", {search.QUERY_CTE}"
        source = "entities e JOIN vis ON vis.id = e.id, q"
        having = f" AND {score} > 0"
        order = f"{score} DESC, "
        score_col = f"{score} AS score"
    else:
        cte, source, having, order = "", "entities e JOIN vis ON vis.id = e.id", "", ""
        score_col = "NULL AS score"
    sql = (
        # SQL: only constants, joined above in this function.
        f"WITH {VISIBLE_CTE}{cte} SELECT e.id, {score_col} FROM {source}"  # noqa: S608
        " WHERE e.type = 'event'"
        "  AND (%(dfrom)s::text IS NULL OR e.properties ->> 'date' >= %(dfrom)s::text)"
        "  AND (%(dto)s::text IS NULL OR e.properties ->> 'date' <= %(dto)s::text)"
        "  AND (%(place)s::uuid IS NULL OR EXISTS (SELECT 1 FROM relations r"
        "       WHERE r.predicate = 'held_at' AND r.subject_id = e.id"
        "         AND r.object_id = %(place)s::uuid))"
        "  AND (%(person)s::uuid IS NULL OR EXISTS (SELECT 1 FROM relations r"
        "       WHERE r.predicate = 'attends' AND r.object_id = e.id"
        "         AND r.subject_id = %(person)s::uuid))"
        f"{having} ORDER BY {order}e.properties ->> 'date' DESC NULLS LAST,"
        " e.created_at DESC, e.id LIMIT %(limit)s"
    )
    rows = conn.execute(
        sql,
        _params(
            scope,
            q=query,
            dfrom=date_from.isoformat() if date_from else None,
            dto=date_to.isoformat() if date_to else None,
            place=place_id,
            person=person_id,
            limit=limit,
        ),
    ).fetchall()
    if not rows and log_miss and query:
        filters = {
            k: v
            for k, v in (
                ("date_from", date_from),
                ("date_to", date_to),
                ("place_id", place_id),
                ("person_id", person_id),
            )
            if v
        }
        search.log_miss(conn, scope, "find_event", query, filters)
    out = []
    for r in rows:
        event = _event_out(conn, scope, str(r["id"]))
        if query:
            out.append({"event": event, "score": round(float(r["score"]), 3)})
        else:
            out.append({"event": event})
    return out
