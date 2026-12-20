"""The query layer. Every read and write of the tools goes through this module.

All functions take an open connection and a Scope. They return plain dicts. A function
never returns an entity outside the scope. The caller owns the transaction.
"""

import datetime as dt
import json
import re
import uuid
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from . import keys, members, periods, requester, search, vocabulary
from .derived import ALL_RELATIONS, related_ids
from .errors import StoreError, invalid, not_found  # noqa: F401  (callers import it here)
from .periods import active
from .scope import FIELD_GROUPS, VISIBLE_CTE, Scope
from .words import WORDS, label

Row = dict[str, Any]


def _params(scope: Scope, **extra: Any) -> dict[str, Any]:
    return {"labels": list(scope.label_ids), **extra}


def _ref(row: Row) -> dict[str, Any]:
    """The short form of an entity. An unnamed entity has a description instead."""
    out: dict[str, Any] = {"id": str(row["id"]), "type": row["type"], "name": row["name"]}
    if row.get("description"):
        out["description"] = row["description"]
    return out


def is_deceased(row: Row) -> bool:
    """True if the person has a death date, a death year or `unknown` as the death."""
    return bool(row.get("death_date") or (row.get("properties") or {}).get("died"))


def _ref_for(scope: Scope, row: Row) -> dict[str, Any]:
    """`_ref`, plus `deceased: true` for a person who died, if the key reads the death.

    The death belongs to the field group `birthday`, so a key without the group gets the
    same short form as before (docs/scopes.md).
    """
    out = _ref(row)
    if scope.can_see("birthday") and is_deceased(row):
        out["deceased"] = True
    return out


_ENTITY_COLS = (
    "e.id, e.type, e.display_name AS name, e.properties ->> 'description' AS description,"
    " e.gender, e.birthday, e.death_date, e.given_name, e.middle_name, e.family_name,"
    " e.properties, e.forgotten, e.contacted_on AS contact, e.created_at"
)


def _is_uuid(value: Any) -> bool:
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


def _visible_entities(
    conn: psycopg.Connection, scope: Scope, ids: list[str], type_: str | None = None
) -> dict[str, Row]:
    """Return the visible entities among `ids`, by ID. Hidden and unknown IDs are missing."""
    # A value that is not a UUID is not an entity. Do not pass it to the database.
    ids = [i for i in ids if _is_uuid(i)]
    if not ids:
        return {}
    sql = (
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE} SELECT {_ENTITY_COLS} FROM entities e JOIN vis ON vis.id = e.id "  # noqa: S608
        "WHERE e.id = ANY(%(ids)s::uuid[]) AND (%(type)s::text IS NULL OR e.type = %(type)s)"
    )
    rows = conn.execute(sql, _params(scope, ids=ids, type=type_)).fetchall()
    return {str(r["id"]): r for r in rows}


def _one_visible(
    conn: psycopg.Connection, scope: Scope, entity_id: str, type_: str | None = None
) -> Row:
    found = _visible_entities(conn, scope, [entity_id], type_)
    if entity_id not in found:
        raise not_found()
    return found[entity_id]


def _refuse_forgotten(conn: psycopg.Connection, *entity_ids: str) -> None:
    """No key can write to a forgotten person (the GDPR plan, part 7).

    The check covers every entity ID of the call; only a person with the flag refuses.
    """
    ids = [i for i in entity_ids if i and _is_uuid(i)]
    if not ids:
        return
    rows = conn.execute(
        "SELECT id FROM entities WHERE id = ANY(%s::uuid[]) AND type = 'person' AND forgotten",
        (ids,),
    ).fetchall()
    if rows:
        raise invalid("This person is forgotten. No key can write to a forgotten person.")


def _audit(
    conn: psycopg.Connection,
    scope: Scope,
    tool: str,
    action: str,
    target_type: str,
    target_id: str | None,
    note_id: str | None = None,
    old: Any = None,
    new: Any = None,
) -> None:
    def dumps(obj: Any) -> str:
        return json.dumps(obj, default=str)

    # The requester of the call that runs now (the key-kind plan, part 3). The tool
    # path sets it in the transaction of the call; the web and the CLI set no
    # requester, so their rows hold no columns.
    info = requester.current_requester.get()
    conn.execute(
        "INSERT INTO audit_log (key_id, user_id, tool, action, target_type, target_id,"
        " note_id, old_values, new_values, on_behalf_of, requester_verified,"
        " requester_key) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            scope.key_id,
            # The user of the key (migration 0030). The scope reads it from the user.
            scope.user_id,
            tool,
            action,
            target_type,
            target_id,
            note_id,
            Jsonb(old, dumps=dumps) if old is not None else None,
            Jsonb(new, dumps=dumps) if new is not None else None,
            Jsonb(info["on_behalf_of"], dumps=dumps) if info else None,
            info["requester_verified"] if info else None,
            info["requester_key"] if info else None,
        ),
    )


def _new_entity(
    conn: psycopg.Connection,
    scope: Scope,
    tool: str,
    type_: str,
    name: str | None = None,
    description: str | None = None,
    gender: str | None = None,
    note_id: str | None = None,
    birthday: dt.date | None = None,
    properties: dict | None = None,
    labels: list[str] | None = None,
    death_date: dt.date | None = None,
    given_name: str | None = None,
    middle_name: str | None = None,
    family_name: str | None = None,
) -> str:
    """Make an entity and write the audit row.

    The entity gets the checked `labels` (see `_check_labels`). Without labels it gets the
    default label of the key. A bot gives no labels, so the default label applies to it.
    """
    labels = labels or ([scope.default_label_id] if scope.default_label_id else [])
    if not labels:
        raise invalid("This key has no default label.")
    props = dict(properties or {})
    if description:
        props["description"] = description
    row = conn.execute(
        "INSERT INTO entities"
        " (type, display_name, gender, birthday, death_date, given_name, middle_name,"
        " family_name, properties, created_by)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (type_, name, gender, birthday, death_date, given_name, middle_name, family_name,
         Jsonb(props), scope.key_id),
    ).fetchone()  # fmt: skip
    assert row is not None
    entity_id = str(row["id"])
    _add_labels(conn, entity_id, labels)
    _audit(
        conn,
        scope,
        tool,
        "create",
        "entity",
        entity_id,
        note_id=note_id,
        new={
            "type": type_,
            "name": name,
            "description": description,
            "gender": gender,
            **(
                {}
                if not (given_name or middle_name or family_name)
                else {
                    "given_name": given_name,
                    "middle_name": middle_name,
                    "family_name": family_name,
                }
            ),
            **({"birthday": birthday} if birthday else {}),
            **({"death_date": death_date} if death_date else {}),
            **({"properties": properties} if properties else {}),
        },
    )
    return entity_id


# --- related -----------------------------------------------------------------------------


def _birth_order_key(row: Row) -> tuple[int, str, str, str]:
    """The birth-order key for a person.

    A person with a full birthday comes first, the oldest first. A person without a birthday,
    or with a birthday without a year, comes after them; the name and then the ID sort the rest.
    """
    name = (row["name"] or "￿").lower()
    birthday = row["birthday"]
    if birthday is None:
        return (1, "", name, str(row["id"]))
    return (0, birthday.isoformat(), name, str(row["id"]))


def related(
    conn: psycopg.Connection,
    scope: Scope,
    person_id: str,
    relation: str,
    date: dt.date | None = None,
) -> dict:
    """The people with a relation to the person, on the day of the call or the day of the store.

    For a key that can see the field group `birthday`, the items are in birth order, oldest
    first. For a key without the field group, they are in name order, as before.
    """
    scope.require_field("relations")
    if relation not in ALL_RELATIONS:
        raise invalid(f"Unknown relation '{relation}'.")
    person = _one_visible(conn, scope, person_id, "person")
    ids = related_ids(conn, scope, person_id, relation, date)
    people = _visible_entities(conn, scope, ids, "person")
    show_gender = scope.can_see("gender")
    # A bot that calls `related` with `sibling` must get the right word without a second call.
    # The half-sibling query uses only the parents that the key can see, so this label gives
    # nothing that `related` with `half_sibling` does not already give.
    half = (
        set(related_ids(conn, scope, person_id, "half_sibling", date))
        if relation == "sibling"
        else set()
    )
    if scope.can_see("birthday"):
        rows = sorted(people.values(), key=_birth_order_key)
    else:
        rows = sorted(
            people.values(),
            key=lambda r: ((r["name"] or "￿").lower(), str(r["id"])),
        )
    entries = [
        {
            "person": _ref_for(scope, r),
            "label": label(
                "half_sibling" if str(r["id"]) in half else relation,
                r["gender"] if show_gender else None,
            ),
        }
        for r in rows
    ]
    return {
        "person": _ref_for(scope, person),
        "relation": relation,
        "date": date.isoformat() if date else None,
        "items": entries,
        "count": len(entries),
    }


# --- find_person -------------------------------------------------------------------------


def _birthday_list(
    conn: psycopg.Connection,
    scope: Scope,
    label_ids: list[str] | None,
    within: int,
    limit: int,
) -> list[dict]:
    """The people with a birthday from today until today plus `within` days, in date order.

    Each item has the name and the ID, the date of the next birthday (`next_birthday`),
    the days until it (`days_until`, 0 is today) and the new age (`turns`). A birthday
    without a year has no `turns`.
    """
    if not scope.can_see("birthday"):
        raise StoreError(
            "forbidden_field",
            "This key cannot read the field group 'birthday'. The key needs the field "
            "group for this call. The operator adds it to the key, for example the fields "
            "['birthday', 'relations'].",
        )
    d = periods.today()
    rows = conn.execute(
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE} SELECT e.id, e.type, e.display_name AS name, e.birthday,"  # noqa: S608
        " e.properties ->> 'birthday_no_year' AS no_year"
        " FROM entities e JOIN vis ON vis.id = e.id"
        " WHERE e.type = 'person'"
        "   AND (e.birthday IS NOT NULL OR e.properties ->> 'birthday_no_year' IS NOT NULL)"
        # Decision 6: no reminder for a person who died, in any of the three forms.
        "   AND e.death_date IS NULL AND NOT (e.properties ? 'died')"
        "   AND (%(label_ids)s::uuid[] IS NULL"
        "        OR EXISTS (SELECT 1 FROM entity_labels el"
        "                   WHERE el.entity_id = e.id"
        "                     AND el.label_id = ANY(%(label_ids)s::uuid[])))",
        _params(scope, label_ids=label_ids),
    ).fetchall()
    items: list[dict] = []
    for r in rows:
        if r["birthday"]:
            month, day, born = r["birthday"].month, r["birthday"].day, r["birthday"]
        else:
            month, day = int(r["no_year"][2:4]), int(r["no_year"][5:7])
            born = None
        nxt = periods.next_birthday(month, day, d)
        days = (nxt - d).days
        if days > within:
            continue
        entry: dict[str, Any] = {
            "person": _ref(r),
            "next_birthday": nxt.isoformat(),
            "days_until": days,
        }
        if born:
            entry["turns"] = nxt.year - born.year
        items.append(entry)
    items.sort(
        key=lambda i: (i["days_until"], (i["person"]["name"] or "").lower(), i["person"]["id"])
    )
    return items[:limit]


def find_person(
    conn: psycopg.Connection,
    scope: Scope,
    query: str | None = None,
    at: dict | None = None,
    limit: int = 10,
    log_miss: bool = False,
    needs_lookup: bool = False,
    label: str | list[str] | None = None,
    birthdays_within: int | None = None,
    skill: str | None = None,
    location: str | None = None,
) -> list[dict]:
    """Find people by name, place or project, or the people with a birthday soon.

    `log_miss` writes the miss log (MCP tools).

    `needs_lookup` keeps only the people that need an automatic search: the people with no
    enrichment, or with a `checked_at` older than six months. They are never people with a
    birthday less than 18 years before the day of the store. `label` keeps the people with
    one of the labels of the key; it takes a string or a list of strings.
    `birthdays_within` keeps the people with a birthday from today until today plus the
    days, and gives no search text.
    """
    query = query.strip() if query else None
    label_ids = _resolve_find_person_labels(conn, scope, label)
    if not (
        query
        or at
        or needs_lookup
        or label_ids
        or skill
        or location
        or birthdays_within is not None
    ):
        raise invalid(
            "The call has no search. Give one of: query, at, needs_lookup, label, skill, "
            "location or birthdays_within. "
            '{"query": "Dana"}'
        )
    if birthdays_within is not None and (query or at or needs_lookup or skill or location):
        raise invalid(
            "The call has 'birthdays_within' and a search by name, place, lookup, skill or "
            "location. Use 'birthdays_within' alone, with the \"label\" if you want. "
            '{"birthdays_within": 7}'
        )
    if needs_lookup and not label_ids:
        raise invalid(
            "The call has 'needs_lookup' without a 'label'. A lookup needs the label of the "
            'people to search, for example {"needs_lookup": true, "label": "work"}.'
        )
    if skill or location:
        scope.require_field("properties")
    if birthdays_within is not None:
        return _birthday_list(conn, scope, label_ids, birthdays_within, limit)
    if needs_lookup:
        scope.require_field("properties")
    allowed: set[str] | None = None
    order_at: dict[str, Any] = {}

    d = periods.today() if at or needs_lookup else None

    if at:
        scope.require_field("relations")
        place = _one_visible(conn, scope, at["entity_id"])
        if place["type"] == "person":
            raise invalid(
                "The 'at' ID is a person. Give the ID of a place, an event or a project. "
                "Use find_place, find_project or find_event."
            )
        # Only the current members, with the definition in periods.py (the plan, section 5).
        role_query = at.get("role")
        role_forms = vocabulary.match_forms(conn, "role", role_query) if role_query else None
        rows = conn.execute(
            # SQL: only constants of the code go into this string.
            f"WITH {VISIBLE_CTE} SELECT r.subject_id AS id, max(r.start_date) AS start,"  # noqa: S608
            " max(r.created_at) AS since"
            " FROM relations r JOIN vis ON vis.id = r.subject_id"
            " WHERE r.object_id = %(entity)s"
            f"   AND {active('r')}"
            "   AND (%(roles)s::text[] IS NULL"
            "        OR public.people_norm(r.role) = ANY(%(roles)s::text[]))"
            " GROUP BY r.subject_id",
            _params(scope, entity=at["entity_id"], roles=role_forms, d=d),
        ).fetchall()
        order_at = {str(r["id"]): (r["start"], r["since"]) for r in rows}
        at_ids = set(order_at)
        allowed = at_ids if allowed is None else allowed & at_ids

    filters = {}
    if at:
        filters["at"] = at
    if skill:
        filters["skill"] = skill
    if location:
        filters["location"] = location

    def miss() -> list[dict]:
        # Only a search with a text query counts as a miss
        # (docs/plans/done/phase-1-plan.md, section 3).
        if log_miss and query:
            search.log_miss(conn, scope, "find_person", query, filters)
        return []

    if allowed is not None and not allowed:
        return miss()

    if query:
        cte = search.name_candidates_sql()
    else:
        cte = (
            "cand AS (SELECT e.id, 'name' AS matched_on, 1.0::real AS score"
            " FROM entities e WHERE e.type = 'person')"
        )
    sql = (
        # SQL: only constants, joined above in this function.
        f"WITH {VISIBLE_CTE}, {cte},"  # noqa: S608
        " best AS (SELECT DISTINCT ON (id) id, matched_on, score FROM cand"
        "          ORDER BY id, score DESC)"
        f" SELECT {_ENTITY_COLS}, b.matched_on, b.score"
        " FROM best b JOIN vis ON vis.id = b.id JOIN entities e ON e.id = b.id"
        " WHERE (%(ids)s::uuid[] IS NULL OR b.id = ANY(%(ids)s::uuid[]))"
        "   AND (%(label_ids)s::uuid[] IS NULL"
        "        OR EXISTS (SELECT 1 FROM entity_labels el"
        "                   WHERE el.entity_id = b.id"
        "                     AND el.label_id = ANY(%(label_ids)s::uuid[])))"
        "   AND (NOT %(needs_lookup)s::boolean"
        "        OR ((e.properties->'enrichment' IS NULL"
        "            OR (e.properties->'enrichment'->>'checked_at')::date"
        "               < %(d)s::date - interval '6 months')"
        "            AND (e.birthday IS NULL"
        "                 OR e.birthday <= %(d)s::date - interval '18 years')))"
        "   AND (NOT %(has_skill)s::boolean"
        "        OR EXISTS (SELECT 1 FROM jsonb_array_elements_text(e.properties->'skills') s"
        "                   WHERE position(public.people_norm(%(skill)s) in"
        "                          public.people_norm(s)) > 0))"
        "   AND (NOT %(has_location)s::boolean"
        "        OR public.people_norm(e.properties->'location'->>'city') = "
        "           public.people_norm(%(location)s)"
        "            OR e.properties->'location'->>'country' = %(location_code)s::text)"
        " ORDER BY b.score DESC, e.display_name NULLS LAST, e.id"
    )
    location_code = country_code(conn, location) if location else None
    rows = conn.execute(
        sql,
        _params(
            scope,
            q=query,
            ids=sorted(allowed) if allowed is not None else None,
            label_ids=label_ids,
            needs_lookup=needs_lookup,
            d=d,
            has_skill=bool(skill),
            skill=skill,
            has_location=bool(location),
            location=location,
            location_code=location_code,
        ),
    ).fetchall()
    if not rows:
        return miss()
    if order_at:
        # A search by place or event: the newest link comes first. The start date leads,
        # then the saved time (the review of 2026-11-22, T1).
        rows.sort(key=lambda r: order_at[str(r["id"])], reverse=True)
    if query:
        return [
            {
                "person": _ref_for(scope, r),
                "score": round(float(r["score"]), 3),
                "matched_on": r["matched_on"],
            }
            for r in rows[:limit]
        ]
    # A hit without a query has no score and no matched_on: they would hold no fact.
    return [{"person": _ref_for(scope, r)} for r in rows[:limit]]


# --- The source of a fact (the GDPR plan, part 1) ---------------------------------------
#
# One fact_sources row points at one value of a person, a relation or a note. The kind is
# a term of the vocabulary scheme `source_kind`. The store fills obtained_on and the key;
# a web source is proposed, the other kinds are confirmed.

# The person fields a source can point at. `enrichment` is in the list only for the
# delete of a value, which removes the source row of the backfill; the tools give the
# enrichment no source, as it is a summary, not a value.
_SOURCE_FIELDS = (
    "profiles",
    "skills",
    "location",
    "interests",
    "likes",
    "dislikes",
    "enrichment",
)


def _check_source(conn: psycopg.Connection, source: dict | None) -> dict | None:
    """Validate the source of a value (part 1 of the GDPR plan).

    The kind must be a term of the scheme `source_kind`. A source of the kind web needs a
    url. A source that is None records nothing new, as a call without a source.
    """
    if source is None:
        return None
    kind = (source.get("kind") or "").strip()
    code = vocabulary.resolve(conn, "source_kind", kind) if kind else None
    if code is None:
        raise invalid(
            "The 'kind' of the source is not known. Use one of: from_person, web,"
            " other_person, import."
        )
    url = (source.get("url") or "").strip() or None
    purpose = (source.get("purpose") or "").strip() or None
    if code == "web" and not url:
        raise invalid("A source of the kind 'web' needs a 'url'.")
    return {"kind": code, "url": url, "purpose": purpose}


def _source_row(
    conn: psycopg.Connection, target_type: str, target_id, field: str, item: str | None
) -> Row | None:
    return conn.execute(
        "SELECT id, kind, url, purpose, obtained_on, status, notice_due, notice_given_on"
        " FROM fact_sources WHERE target_type = %s AND target_id = %s"
        " AND field = %s AND coalesce(item, '') = coalesce(%s, '')",
        (target_type, target_id, field, item),
    ).fetchone()


def _person_source_entries(changes: dict) -> list[tuple[str, str | None]]:
    """The (field, item) pairs of the person values written in one call.

    A field that is cleared holds no value, so it gives no pair. The enrichment is never
    written by a tool, so it gives no pair, as its source comes from the backfill only.
    """
    out: list[tuple[str, str | None]] = []
    profiles = changes.get("profiles")
    if profiles:
        out.extend(("profiles", p["url"]) for p in profiles)
    for key in ("interests", "skills", "likes", "dislikes"):
        if changes.get(key):
            out.extend((key, v) for v in changes[key])
    if changes.get("location"):
        out.append(("location", None))
    return out


def _new_value_pairs(old_props: dict, changes: dict) -> list[tuple[str, str | None]]:
    """The (field, item) pairs that the call writes new (part 1 of the GDPR plan).

    A value that the person already has keeps its own source: a call that sends the list
    again does not replace the source of a value that it did not change.
    """
    out: list[tuple[str, str | None]] = []
    old_profiles = {p["url"] for p in old_props.get("profiles") or []}
    if changes.get("profiles"):
        out.extend(
            ("profiles", p["url"]) for p in changes["profiles"] if p["url"] not in old_profiles
        )
    for key in ("interests", "skills", "likes", "dislikes"):
        new = changes.get(key)
        if new:
            old = set(old_props.get(key) or [])
            out.extend((key, v) for v in new if v not in old)
    if changes.get("location"):
        out.append(("location", None))
    return out


def _dropped_items(key: str, old_value: Any, new_value: Any) -> list[str | None]:
    """The items that a change removes from a field (part 1 of the GDPR plan).

    A list field drops the item the person does not keep, the profile field the URL it
    does not keep. A field with one value, as location, drops its item when the value
    changes or clears. A value the person keeps drops nothing, so it keeps its source.
    """
    if key == "profiles":
        old_urls = {p["url"] for p in old_value or []}
        new_urls = {p["url"] for p in new_value or []}
        return sorted(old_urls - new_urls)
    if key in ("interests", "skills", "likes", "dislikes"):
        return sorted(set(old_value or []) - set(new_value or []))
    # location and enrichment hold one value.
    if old_value and old_value != new_value:
        return [None]
    return []


# The keys of the values of a source row, in the order of `_source_values` (the GDPR
# plan, part 1). No other audit row holds these keys, so the keys name a source row.
# The audit summary in ee/ uses the same constant to find the source rows.
SOURCE_ROW_KEYS = ("field", "item", "kind", "url", "purpose", "obtained_on", "status", "notice_due")


def _source_values(
    field: str,
    item: str | None,
    kind: str,
    url: str | None,
    purpose: str | None,
    obtained_on: str,
    status: str,
    notice_due: str | None,
) -> dict:
    """The values of a source row, from the keys of SOURCE_ROW_KEYS.

    The new values and the old values of the audit row of a source use this one map, so
    the keys stay in one place and the stored rows keep their shape.
    """
    return dict(
        zip(
            SOURCE_ROW_KEYS,
            (field, item, kind, url, purpose, obtained_on, status, notice_due),
            strict=True,
        )
    )


def _source_group(target_type: str, field: str | None) -> str:
    """The field group a source needs to show (the leak rule of the sources, the GDPR
    plan, part 1): a source shows only where its value shows.

    - The source of a member_of link needs the group relations.
    - The source of a note needs the group notes, with the note rule for the row.
    - The source of the field channels needs the group channels.
    - Each other field needs the group properties.

    `_source_rows_for` of the core and the audit summary in ee/ use this one map, so the
    rule of the two cannot drift.
    """
    if target_type == "relation":
        return "relations"
    if field == "note":
        return "notes"
    if field == "channels":
        return "channels"
    return "properties"


def _record_source(
    conn: psycopg.Connection,
    scope: Scope,
    tool: str,
    target_type: str,
    target_id: str,
    field: str,
    item: str | None,
    src: dict,
) -> None:
    """Record the source of a value, with an audit row (part 1 of the GDPR plan).

    The pair (field, item) of a target is unique: a source that already exists is
    replaced, so one value keeps one source. The audit row of the source has the target
    of the value, so the redact of the value covers it.
    """
    day = periods.today()
    status = "proposed" if src["kind"] == "web" else "confirmed"
    # The deadline of the notice (the GDPR plan, part 3): notice_due = obtained_on +
    # notice_days, when a label of the person has a policy. It is set on a write of the
    # source only. Decision 5 of the plan: the sources that existed before the policy get
    # no deadline, also when a policy comes later.
    if src["kind"] in ("web", "other_person"):
        due = _notice_due_for_target(conn, target_type, target_id, day)
    else:
        due = None
    values = _source_values(
        field, item, src["kind"], src["url"], src["purpose"],
        day.isoformat(), status, due.isoformat() if due else None,
    )  # fmt: skip
    old = _source_row(conn, target_type, target_id, field, item)
    if old is None:
        conn.execute(
            "INSERT INTO fact_sources (target_type, target_id, field, item, kind, url,"
            " purpose, obtained_on, status, notice_due, created_by) VALUES"
            " (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                target_type,
                target_id,
                field,
                item,
                src["kind"],
                src["url"],
                src["purpose"],
                day,
                status,
                due,
                scope.key_id,
            ),
        )
        _audit(conn, scope, tool, "create", target_type, target_id, new=values)
        return
    if (
        old["kind"] == src["kind"]
        and old["url"] == src["url"]
        and old["purpose"] == src["purpose"]
        and old["status"] == status
        and old["obtained_on"] == day
        and old["notice_due"] == due
    ):
        return
    old_values = _source_values(
        field, item, old["kind"], old["url"], old["purpose"],
        old["obtained_on"].isoformat(), old["status"],
        old["notice_due"].isoformat() if old["notice_due"] else None,
    )  # fmt: skip
    # A notice already given stays given. A change of the kind away from web or
    # other_person clears the notice state of the source.
    conn.execute(
        "UPDATE fact_sources SET kind = %s, url = %s, purpose = %s, obtained_on = %s,"
        " status = %s, notice_due = %s, created_by = %s,"
        " notice_given_on = CASE WHEN %s IN ('web', 'other_person') THEN notice_given_on"
        "   ELSE NULL END"
        " WHERE id = %s",
        (
            src["kind"],
            src["url"],
            src["purpose"],
            day,
            status,
            due,
            scope.key_id,
            src["kind"],
            old["id"],
        ),
    )
    _audit(conn, scope, tool, "update", target_type, target_id, old=old_values, new=values)


def _remove_sources(
    conn: psycopg.Connection,
    target_type: str,
    target_id: str,
    field: str | None = None,
    item: str | None = None,
) -> None:
    """The delete of a value deletes its source (part 1 of the GDPR plan)."""
    if field is None:
        conn.execute(
            "DELETE FROM fact_sources WHERE target_type = %s AND target_id = %s",
            (target_type, target_id),
        )
    elif item is None:
        conn.execute(
            "DELETE FROM fact_sources WHERE target_type = %s AND target_id = %s AND field = %s",
            (target_type, target_id, field),
        )
    else:
        conn.execute(
            "DELETE FROM fact_sources WHERE target_type = %s AND target_id = %s AND field = %s"
            " AND coalesce(item, '') = coalesce(%s, '')",
            (target_type, target_id, field, item),
        )


def _source_rows_for(conn: psycopg.Connection, scope: Scope | None, person_id: str) -> list[dict]:
    """The sources of the values that the key sees (part 1 of the GDPR plan).

    The leak rule for a source: a source shows only where its value shows.
      - The source of a value of a field group needs that group.
      - The source of a member_of link needs the group relations and both ends visible.
      - The source of a note needs the note rule and the group notes.
    The group of each source comes from `_source_group`, the one map of the rule.
    The url and the purpose are part of the source, so they hide with it: the answer of
    get_person gives them nowhere.
    """
    out: list[dict] = []
    # The values of the person, with the field group of each value.
    rows = conn.execute(
        "SELECT id, field, item, kind, url, purpose, obtained_on, status, notice_due,"
        " notice_given_on FROM fact_sources"
        " WHERE target_type = 'entity' AND target_id = %s",
        (person_id,),
    ).fetchall()
    for r in rows:
        group = _source_group("entity", r["field"])
        if scope is None or scope.can_see(group):
            out.append(dict(r))
    if scope is None or scope.can_see(_source_group("relation", "member_of")):
        rows = conn.execute(
            "SELECT fs.id, fs.field, fs.item, fs.kind, fs.url, fs.purpose, fs.obtained_on,"
            " fs.status, fs.notice_due, fs.notice_given_on, r.subject_id, r.object_id"
            " FROM fact_sources fs"
            " JOIN relations r ON r.id = fs.target_id"
            " WHERE fs.target_type = 'relation' AND fs.field = 'member_of'"
            " AND (r.subject_id = %s OR r.object_id = %s)",
            (person_id, person_id),
        ).fetchall()
        for r in rows:
            # The source of a member_of link needs both ends visible.
            ends = _visible_entities(conn, scope, [str(r["subject_id"]), str(r["object_id"])])
            if len(ends) == 2:
                out.append(
                    {
                        k: r[k]
                        for k in (
                            "id",
                            "field",
                            "item",
                            "kind",
                            "url",
                            "purpose",
                            "obtained_on",
                            "status",
                            "notice_due",
                            "notice_given_on",
                        )
                    }
                )
    if scope is None or scope.can_see(_source_group("entity", "note")):
        note_ids = [
            str(r["id"])
            for r in conn.execute(
                "SELECT nl.note_id AS id FROM note_links nl WHERE nl.entity_id = %s",
                (person_id,),
            ).fetchall()
        ]
        if note_ids:
            rows = conn.execute(
                # SQL: only constants of the code go into this string.
                f"WITH {VISIBLE_CTE} SELECT fs.id, fs.field, fs.item, fs.kind, fs.url, fs.purpose,"  # noqa: S608
                " fs.obtained_on, fs.status, fs.notice_due, fs.notice_given_on"
                " FROM fact_sources fs JOIN vis ON vis.id = fs.target_id"
                " WHERE fs.target_type = 'entity' AND fs.field = 'note'"
                " AND fs.target_id = ANY(%(notes)s::uuid[])",
                _params(scope, notes=note_ids),
            ).fetchall()
            out.extend(dict(r) for r in rows)
    return out


def _source_entries(conn: psycopg.Connection, scope: Scope | None, person_id: str) -> list[dict]:
    """The sources of get_person: the value without the url and the purpose."""
    return [
        {
            "field": r["field"],
            "item": r["item"],
            "kind": r["kind"],
            "obtained_on": r["obtained_on"].isoformat()
            if isinstance(r["obtained_on"], dt.date)
            else r["obtained_on"],
            "proposed": r["status"] == "proposed",
        }
        for r in _source_rows_for(conn, scope, person_id)
    ]


# --- the policy of a label and the notice (the GDPR plan, parts 2 and 3; step 3) --------
#
# The user writes the policy in the label, the bot applies it. The store holds the numbers
# of the policy per label and computes what is due. It keeps no text of the policy.


def _label_policy_row(conn: psycopg.Connection, label_id: str) -> dict | None:
    row = conn.execute(
        "SELECT lp.*, e.display_name AS label FROM label_policies lp"
        " JOIN entities e ON e.id = lp.label_id WHERE lp.label_id = %s",
        (label_id,),
    ).fetchone()
    return dict(row) if row else None


def label_policies(conn: psycopg.Connection) -> list[dict]:
    """The policies of all labels, for the CLI of the operator."""
    rows = conn.execute(
        "SELECT lp.*, e.display_name AS label FROM label_policies lp"
        " JOIN entities e ON e.id = lp.label_id ORDER BY e.display_name"
    ).fetchall()
    return [dict(r) for r in rows]


def get_label_policy(conn: psycopg.Connection, scope: Scope | None, label_id) -> dict | None:
    """The policy of a label, or None. The scope is the key of the web app or None for
    the operator of the CLI; a key must hold the label it reads."""
    label_id = _require_label_id(conn, scope, label_id)
    return _label_policy_row(conn, label_id)


def set_label_policy(
    conn: psycopg.Connection,
    scope: Scope | None,
    label_id,
    review_no_contact_days: int | None = None,
    review_web_days: int | None = None,
    notice_days: int | None = None,
    lookup_needs_purpose: bool = False,
    policy_url: str | None = None,
) -> dict:
    """Set the policy of a label (the GDPR plan, part 2). One row per label; the call
    sets the full row. The scope is the key of the web app or None for the operator of
    the CLI. The call writes an audit row."""
    if scope is not None:
        scope.require_write()
    label_id = _require_label_id(conn, scope, label_id)
    for key, value in (
        ("review_no_contact_days", review_no_contact_days),
        ("review_web_days", review_web_days),
        ("notice_days", notice_days),
    ):
        if value is not None and (not isinstance(value, int) or value <= 0):
            raise invalid(f"The value of {key} must be a whole number of days above zero.")
    if policy_url is not None and not policy_url.strip():
        raise invalid("The 'policy_url' is empty.")
    policy_url = policy_url.strip() if policy_url else None
    old = _label_policy_row(conn, label_id)
    if old is None:
        conn.execute(
            "INSERT INTO label_policies (label_id, review_no_contact_days, review_web_days,"
            " notice_days, lookup_needs_purpose, policy_url)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (
                label_id,
                review_no_contact_days,
                review_web_days,
                notice_days,
                lookup_needs_purpose,
                policy_url,
            ),
        )
        action = "create"
        old_values: dict[str, Any] = {}
    else:
        conn.execute(
            "UPDATE label_policies SET review_no_contact_days = %s, review_web_days = %s,"
            " notice_days = %s, lookup_needs_purpose = %s, policy_url = %s"
            " WHERE label_id = %s",
            (
                review_no_contact_days,
                review_web_days,
                notice_days,
                lookup_needs_purpose,
                policy_url,
                label_id,
            ),
        )
        action = "update"
        old_values = {
            "review_no_contact_days": old["review_no_contact_days"],
            "review_web_days": old["review_web_days"],
            "notice_days": old["notice_days"],
            "lookup_needs_purpose": old["lookup_needs_purpose"],
            "policy_url": old["policy_url"],
        }
    _audit_for(
        conn,
        scope,
        "set_label_policy",
        action,
        "entity",
        label_id,
        old=old_values,
        new={
            "review_no_contact_days": review_no_contact_days,
            "review_web_days": review_web_days,
            "notice_days": notice_days,
            "lookup_needs_purpose": lookup_needs_purpose,
            "policy_url": policy_url,
        },
    )
    return get_label_policy(conn, scope, label_id) or {}


def clear_label_policy(conn: psycopg.Connection, scope: Scope | None, label_id) -> None:
    """Clear the policy of a label (the GDPR plan, part 2). The label without a policy
    has no reviews and no deadlines. The call writes an audit row."""
    if scope is not None:
        scope.require_write()
    label_id = _require_label_id(conn, scope, label_id)
    old = _label_policy_row(conn, label_id)
    conn.execute("DELETE FROM label_policies WHERE label_id = %s", (label_id,))
    _audit_for(
        conn,
        scope,
        "clear_label_policy",
        "delete",
        "entity",
        label_id,
        old={
            "review_no_contact_days": old["review_no_contact_days"] if old else None,
            "review_web_days": old["review_web_days"] if old else None,
            "notice_days": old["notice_days"] if old else None,
            "lookup_needs_purpose": old["lookup_needs_purpose"] if old else None,
            "policy_url": old["policy_url"] if old else None,
        },
    )


def _require_label_id(conn: psycopg.Connection, scope: Scope | None, label_id) -> str:
    """The label ID, checked. A label the scope does not hold is the same as no label."""
    try:
        uid = str(uuid.UUID(label_id))
    except ValueError, TypeError, AttributeError:
        raise not_found("No label with this ID.") from None
    if scope is not None:
        if uid not in scope.label_ids:
            raise not_found("No label with this ID.")
    else:
        row = conn.execute(
            "SELECT id FROM entities WHERE id = %s AND type = 'label'", (uid,)
        ).fetchone()
        if row is None:
            raise not_found("No label with this ID.")
    return uid


def effective_policy(conn: psycopg.Connection, person_id: str) -> dict | None:
    """The policy of the person: the shorter period of each rule of its labels.

    A person with two labels with a policy gets the shorter period of each rule. A person
    with no label with a policy has no policy: no reviews and no deadlines.
    """
    rows = conn.execute(
        "SELECT lp.* FROM label_policies lp"
        " JOIN entity_labels el ON el.label_id = lp.label_id"
        " WHERE el.entity_id = %s",
        (person_id,),
    ).fetchall()
    if not rows:
        return None
    rows = [dict(r) for r in rows]

    def shortest(key: str) -> int | None:
        values = [r[key] for r in rows if r[key] is not None]
        return min(values) if values else None

    urls = [r["policy_url"] for r in rows if r["policy_url"]]
    return {
        "review_no_contact_days": shortest("review_no_contact_days"),
        "review_web_days": shortest("review_web_days"),
        "notice_days": shortest("notice_days"),
        "lookup_needs_purpose": any(r["lookup_needs_purpose"] for r in rows),
        "policy_url": min(urls) if urls else None,
    }


def _policy_purpose_labels(
    conn: psycopg.Connection,
    scope: Scope,
    person_ids: list[str],
    new_label_ids: list[str],
) -> tuple[list[str], list[str]]:
    """The display names of the labels with a lookup policy that need a purpose, for the
    people given and for the labels a new person gets, and of those the key holds. The
    check fires on any of the names; the error names only a label the key holds, so the
    error does not leak a hidden label. The labels a new person gets are labels the key
    holds (the check of _resolve_labels)."""
    names: list[str] = []
    held: list[str] = []
    if person_ids:
        rows = conn.execute(
            "SELECT e.display_name, lp.label_id FROM label_policies lp"
            " JOIN entities e ON e.id = lp.label_id"
            " JOIN entity_labels el ON el.label_id = lp.label_id"
            " WHERE lp.lookup_needs_purpose AND el.entity_id = ANY(%s::uuid[])",
            (person_ids,),
        ).fetchall()
        for r in rows:
            if not r["display_name"]:
                continue
            names.append(r["display_name"])
            if str(r["label_id"]) in scope.label_ids:
                held.append(r["display_name"])
    if new_label_ids:
        rows = conn.execute(
            "SELECT e.display_name FROM label_policies lp"
            " JOIN entities e ON e.id = lp.label_id"
            " WHERE lp.lookup_needs_purpose AND lp.label_id = ANY(%s::uuid[])",
            (new_label_ids,),
        ).fetchall()
        new_names = [r["display_name"] for r in rows if r["display_name"]]
        names.extend(new_names)
        held.extend(new_names)
    return names, held


def _person_ids(conn: psycopg.Connection, entity_ids: list[str]) -> list[str]:
    """The person IDs of the entity IDs, so the check applies only to people."""
    ids = [i for i in entity_ids if i and _is_uuid(i)]
    if not ids:
        return []
    rows = conn.execute(
        "SELECT id FROM entities WHERE id = ANY(%s::uuid[]) AND type = 'person'", (ids,)
    ).fetchall()
    return [str(r["id"]) for r in rows]


def check_source_purpose(
    conn: psycopg.Connection,
    scope: Scope,
    source: dict | None,
    person_ids: list[str] | None = None,
    new_label_ids: list[str] | None = None,
) -> None:
    """With a policy that says lookup_needs_purpose, a web source without a purpose fails.

    The check runs where a person is known: the people of the call, and the labels a new
    person of the call gets. The policy of all the labels of the person applies, but the
    error names only a label the key holds, so it does not leak a hidden label: a key
    without such a label gets the same error without a label name. The error says how to
    fix the call, so the bot can ask the user.
    """
    if source is None or source.get("kind") != "web" or source.get("purpose"):
        return
    names, held = _policy_purpose_labels(conn, scope, person_ids or [], new_label_ids or [])
    if not names:
        return
    if held:
        label = sorted(set(held))[0]
        raise invalid(
            f"A source of the kind 'web' for the label '{label}' needs a 'purpose'. "
            "Ask the user for the purpose and send it in the 'purpose' of the source."
        )
    raise invalid(
        "A source of the kind 'web' needs a 'purpose'. "
        "Ask the user for the purpose and send it in the 'purpose' of the source."
    )


def _notice_persons_of(conn: psycopg.Connection, target_type: str, target_id) -> list[str]:
    """The persons a notice of a source goes to, by the target of the source: the person
    of a value of the person, the person ends of a link, or the people a note is about."""
    if target_type == "relation":
        r = conn.execute(
            "SELECT subject_id, object_id FROM relations WHERE id = %s", (target_id,)
        ).fetchone()
        if r is None:
            return []
        ends = [str(r["subject_id"]), str(r["object_id"])]
    else:
        ends = [str(target_id)]
    persons = []
    for eid in ends:
        t = conn.execute("SELECT type FROM entities WHERE id = %s", (eid,)).fetchone()
        if t is None:
            continue
        if t["type"] == "person":
            persons.append(eid)
        elif t["type"] == "note":
            rows = conn.execute(
                "SELECT nl.entity_id FROM note_links nl"
                " JOIN entities e ON e.id = nl.entity_id"
                " WHERE nl.note_id = %s AND e.type = 'person'",
                (eid,),
            ).fetchall()
            persons.extend(str(r["entity_id"]) for r in rows)
    return persons


def _notice_due_for_target(
    conn: psycopg.Connection, target_type: str, target_id, day: dt.date
) -> dt.date | None:
    """The deadline of the notice of a source: obtained_on + notice_days, when a label of
    the person has a policy (the GDPR plan, part 3). The shorter deadline of the persons
    of the target holds. No label with a policy gives no deadline.

    The deadline is set only on a write of the source. Decision 5 of the plan: the sources
    that existed before the policy get no deadline, also when a policy comes later, so no
    migration and no policy write sets notice_due on an existing row.
    """
    persons = _notice_persons_of(conn, target_type, target_id)
    dues = []
    for pid in dict.fromkeys(persons):
        t = conn.execute("SELECT type FROM entities WHERE id = %s", (pid,)).fetchone()
        if t is None or t["type"] != "person":
            continue
        policy = effective_policy(conn, pid)
        if policy is not None and policy["notice_days"] is not None:
            dues.append(day + dt.timedelta(days=policy["notice_days"]))
    return min(dues) if dues else None


def record_notice(
    conn: psycopg.Connection,
    scope: Scope,
    person_id: str,
    given_on: dt.date,
    channel: str,
    text: str | None = None,
) -> dict:
    """Record the notice given to a person (the GDPR plan, part 3).

    The call closes the open notices of the sources the key can see: a source of the kind
    web or other_person with no notice yet gets the day of the notice. A source the key
    cannot see keeps its open notice (the leak rule of step 2). The call writes an audit
    row with the channel and the text, where the plan does not give a place of their own.
    """
    scope.require_write()
    pid = _require_person_id(conn, scope, person_id)
    _refuse_forgotten(conn, pid)
    if given_on > periods.today():
        raise invalid("The 'given_on' is in the future. Give the day the person got the notice.")
    channel = " ".join(channel.split()).lower()
    if not channel:
        raise invalid("The 'channel' is empty.")
    # The open notices of the sources the key sees (the leak rule).
    rows = _source_rows_for(conn, scope, pid)
    ids = [
        r["id"]
        for r in rows
        if r["kind"] in ("web", "other_person") and r["notice_given_on"] is None
    ]
    if ids:
        conn.execute(
            "UPDATE fact_sources SET notice_given_on = %s WHERE id = ANY(%s::uuid[])",
            (given_on, ids),
        )
    _audit(
        conn,
        scope,
        "record_notice",
        "update",
        "entity",
        pid,
        new={
            "given_on": given_on.isoformat(),
            "channel": channel,
            "text": text,
            "notices": len(ids),
        },
    )
    return {"person": _ref_for(scope, _one_visible(conn, scope, pid)), "closed": len(ids)}


def _last_contact(
    conn: psycopg.Connection, scope: Scope, person_id: str, contacted_on: dt.date | None
) -> str | None:
    """The day of the last contact of get_person (the GDPR plan, part 4).

    The store computes it as the latest of the day the bot set with contacted_on, the date
    of an event the person attends, and the date of a note with the person as source. A
    note with a due date is a follow-up: it says what the user will do, so it is not a
    contact and it does not count (the follow-up plan). Only
    the events and the notes the key can see count: an event or a note the key cannot see
    must not move the day. The store counts only days up to today: a planned event or a
    note with a future date does not move the day, so a future date never blocks the review
    of step 4.
    """
    # Only days up to today count: a planned event or a future note must not move the day.
    today = periods.today().isoformat()
    days: list[str] = []
    if contacted_on is not None:
        days.append(contacted_on.isoformat())
    if scope.can_see("relations"):
        rows = conn.execute(
            # SQL: only constants of the code go into this string.
            f"WITH {VISIBLE_CTE}"  # noqa: S608
            " SELECT e.properties ->> 'date' AS day FROM relations r"
            " JOIN entities e ON e.id = r.object_id"
            " JOIN vis ON vis.id = e.id"
            " WHERE r.subject_id = %(p)s AND r.predicate = 'attends'",
            _params(scope, p=person_id),
        ).fetchall()
        days.extend(r["day"] for r in rows if r["day"] and r["day"] <= today)
    if scope.can_see("notes"):
        rows = conn.execute(
            # SQL: only constants of the code go into this string.
            f"WITH {VISIBLE_CTE}"  # noqa: S608
            " SELECT n.date::text AS day FROM notes n"
            " JOIN vis ON vis.id = n.entity_id"
            " WHERE n.source_id = %(p)s::uuid AND n.due_on IS NULL",
            _params(scope, p=person_id),
        ).fetchall()
        days.extend(r["day"] for r in rows if r["day"] and r["day"] <= today)
    return max(days) if days else None


def _follow_up_of(conn, scope, closes: str) -> tuple[dict, dict]:
    """The visible follow-up of a `closes` call, and its note row (the follow-up plan).

    The checks, in the order of the plan:
      1. The value holds no valid UUID: `not_found`.
      2. The entity does not exist, is hidden or is not a note: `not_found`.
      3. The note has no due date: `invalid_input`.
      4. The follow-up is already closed: `invalid_input`. The text names the day of the
         closing note only if the key reads the closing note (the leak rule).
    """
    if not _is_uuid(closes):
        raise not_found()
    found = _visible_entities(conn, scope, [closes])
    if closes not in found or found[closes]["type"] != "note":
        raise not_found()
    row = conn.execute(
        "SELECT due_on, closed_by FROM notes WHERE entity_id = %s", (closes,)
    ).fetchone()
    assert row is not None
    if row["due_on"] is None:
        raise invalid(
            "The note with this ID has no due date. Use 'closes' only for a note with a due date."
        )
    if row["closed_by"] is not None:
        closing_id = str(row["closed_by"])
        closing = _visible_entities(conn, scope, [closing_id])
        if closing_id in closing:
            date = conn.execute("SELECT date FROM notes WHERE entity_id = %s", (closing_id,))
            day = date.fetchone()["date"]
            raise invalid(
                "This follow-up already has a closing note. Its date is "
                f"{day.isoformat()}. Do not close it again. To open a new follow-up, "
                "give 'due' and 'linked_ids', and no 'closes'."
            )
        raise invalid(
            "This follow-up already has a closing note. Do not close it again. "
            "To open a new follow-up, give 'due' and 'linked_ids', and no 'closes'."
        )
    return found[closes], dict(row)


def _follow_up_has_person_or_project(conn, scope, closes: str | None, linked: list[str]) -> bool:
    """Check 6 of the plan: a follow-up needs a person or a project in its final link
    set. The set is the `linked_ids` of the call, the new people, or the copied links
    of the follow-up."""
    types = {i: _type_of(conn, i) for i in linked if i}
    if any(t in ("person", "project") for t in types.values()):
        return True
    if closes is None:
        return False
    rows = conn.execute(
        "SELECT e.type FROM note_links nl JOIN entities e ON e.id = nl.entity_id"
        " WHERE nl.note_id = %s",
        (closes,),
    ).fetchall()
    return any(r["type"] in ("person", "project") for r in rows)


def _type_of(conn: psycopg.Connection, entity_id: str) -> str:
    row = conn.execute("SELECT type FROM entities WHERE id = %s", (entity_id,)).fetchone()
    return row["type"] if row else ""


def add_note(
    conn: psycopg.Connection,
    scope: Scope,
    text: str,
    date: dt.date | None = None,
    source_id: str | None = None,
    linked_ids: list[str] | None = None,
    new_people: list[dict] | None = None,
    audience: str | None = None,
    source: dict | None = None,
    due: dt.date | None = None,
    closes: str | None = None,
) -> dict:
    scope.require_write()
    src = _check_source(conn, source)
    text = text.strip()
    if not text:
        raise invalid("The note text is empty.")
    linked_ids = list(dict.fromkeys(linked_ids or []))
    new_people = new_people or []
    for p in new_people:
        if not (p.get("name") or p.get("description")):
            raise invalid(
                "The new person has no name or description. Give the 'name' or the 'description' "
                "in 'new_people'."
            )
        if p.get("gender") not in (None, "male", "female", "other"):
            raise invalid("The gender must be male, female or other.")
    ids = linked_ids + ([source_id] if source_id else [])
    found = _visible_entities(conn, scope, ids)
    if any(i not in found for i in ids):
        raise not_found()
    _refuse_forgotten(conn, *ids)

    # The follow-up plan: the checks of `closes` and `due`, in the order of the plan.
    if closes is not None:
        _follow_up_of(conn, scope, closes)
    # The copied links of the follow-up, when the call gives no `linked_ids` (the
    # follow-up plan, section 4). The forgotten check runs on the final link set.
    copied = []
    if closes is not None and not linked_ids:
        copied = [
            str(r["entity_id"])
            for r in conn.execute("SELECT entity_id FROM note_links WHERE note_id = %s", (closes,))
        ]
    _refuse_forgotten(conn, *copied)
    note_date = date or periods.today()
    if due is not None and due < note_date:
        raise invalid(
            "The 'due' is before the date of the note. Give a 'due' on or after the "
            "date of the note."
        )
    if (
        due is not None
        # Check 6 of the follow-up plan: a new person is always a person, so it
        # satisfies the check on its own.
        and not (
            any(found[i]["type"] in ("person", "project") for i in linked_ids if i in found)
            or new_people
        )
    ):
        if closes is None or linked_ids:
            raise invalid("A follow-up needs a person or a project. Add the ID to 'linked_ids'.")
        # No links of the call: the copy of the follow-up is the final set.
        if not _follow_up_has_person_or_project(conn, scope, closes, copied):
            raise invalid("A follow-up needs a person or a project. Add the ID to 'linked_ids'.")

    # The note gets the audience label if the call gives one. With `closes` and no
    # `audience`, it gets the label of the follow-up, so the closing note is visible
    # to the same keys as the follow-up (the follow-up plan).
    if audience:
        note_labels = [_resolve_audience(conn, scope, audience)]
    elif closes is not None:
        label_rows = conn.execute(
            "SELECT label_id FROM entity_labels WHERE entity_id = %s", (closes,)
        ).fetchall()
        note_labels = [str(r["label_id"]) for r in label_rows] or None
    else:
        note_labels = None
    if src is not None:
        # The people the note is about, and the label a new person of the note gets
        # (the GDPR plan, part 2). The people are of the final link set, with the
        # copied links of a `closes` call (the follow-up plan).
        new_labels = note_labels
        if new_labels is None and scope.default_label_id and new_people:
            new_labels = [scope.default_label_id]
        check_source_purpose(
            conn,
            scope,
            source,
            person_ids=_person_ids(conn, linked_ids + copied),
            new_label_ids=new_labels,
        )
    note_id = _new_entity(conn, scope, "add_note", "note", labels=note_labels)
    conn.execute(
        "INSERT INTO notes (entity_id, date, text, source_id, due_on) VALUES (%s, %s, %s, %s, %s)",
        (note_id, note_date, text, source_id, due),
    )
    created = []
    for p in new_people:
        pid = _new_entity(
            conn, scope, "add_note", "person", p.get("name"), p.get("description"),
            p.get("gender"), note_id=note_id,
        )  # fmt: skip
        created.append(pid)
    for entity_id in linked_ids + created + copied:
        conn.execute(
            "INSERT INTO note_links (note_id, entity_id) VALUES (%s, %s)", (note_id, entity_id)
        )
    if closes is not None:
        # The close is a guarded update: no changed row means a second call closed the
        # follow-up first, and the call gives the error of check 4 (the follow-up plan).
        if (
            conn.execute(
                "UPDATE notes SET closed_by = %s WHERE entity_id = %s AND closed_by IS NULL",
                (note_id, closes),
            ).rowcount
            == 0
        ):
            raise invalid(
                "This follow-up already has a closing note. Do not close it again. "
                "To open a new follow-up, give 'due' and 'linked_ids', and no 'closes'."
            )
        _audit(
            conn, scope, "add_note", "update", "entity", closes,
            old={"closed_by": None}, new={"closed_by": str(note_id)},
        )  # fmt: skip
    if src is not None:
        _record_source(conn, scope, "add_note", "entity", note_id, "note", None, src)
    row = conn.execute(
        "SELECT date, text, source_id, due_on FROM notes WHERE entity_id = %s", (note_id,)
    )
    n = row.fetchone()
    assert n is not None
    people = _visible_entities(conn, scope, created)
    return {
        "note": _note_dict(conn, scope, note_id, n["date"], n["text"], n["source_id"], n["due_on"]),
        "created_people": [_ref(people[c]) for c in created],
    }


# --- GDPR step 4: the review actions and the erasure refusal (parts 5, 6 and 7) --------


def _open_erasure_request(conn: psycopg.Connection, person_ids: list[str]) -> str | None:
    """The ID of an open erasure request of one of the persons, or None. A value that
    is not a person ID gives no request, as the checked-list rule of _person_ids."""
    ids = [i for i in person_ids if i and _is_uuid(i)]
    if not ids:
        return None
    row = conn.execute(
        "SELECT p.id FROM proposals p"
        " JOIN proposal_links pl ON pl.proposal_id = p.id"
        " JOIN entities e ON e.id = pl.entity_id"
        " WHERE e.type = 'person' AND p.kind = 'suggestion'"
        " AND p.suggestion_type = 'erasure_request' AND p.status = 'open'"
        " AND pl.entity_id = ANY(%s::uuid[]) LIMIT 1",
        (ids,),
    ).fetchone()
    return str(row["id"]) if row else None


def refuse_open_erasure(conn: psycopg.Connection, scope: Scope, person_ids: list[str]) -> None:
    """The refusal of part 7: while an erasure request is open, the store refuses each
    write about the person through the tools, with an error that names the open request.

    Only the tool path of the server calls this function. The web app does not call it,
    so the user can still write and act on the request. The store has no kind of a key
    yet (roadmap): when it does, the refusal applies to the keys of the kind agent.

    Only the persons the key sees are checked (the leak rule): a person the key cannot
    see gives the normal not_found of the tool, not the refusal. The error names no ID:
    a bot shows the message, and an ID is not something to show.
    """
    ids = [i for i in person_ids if i and _is_uuid(i)]
    visible = list(_visible_entities(conn, scope, ids, "person").keys())
    rid = _open_erasure_request(conn, visible)
    if rid is not None:
        raise StoreError(
            "forbidden",
            "There is an open erasure request for this person. A person must resolve it "
            "on the review page before the store writes about the person again.",
        )


def _close_open_erasures(conn: psycopg.Connection, scope: Scope | None, person_id: str) -> None:
    """Close the open erasure requests of the person, on a forget or a delete (part 7).

    The request is resolved by the action itself, so the review page needs no separate
    close. The row of the forget or delete is the audit row of the resolution."""
    rows = conn.execute(
        "SELECT p.id FROM proposals p JOIN proposal_links pl ON pl.proposal_id = p.id"
        " WHERE p.kind = 'suggestion' AND p.suggestion_type = 'erasure_request'"
        " AND p.status = 'open' AND pl.entity_id = %s",
        (person_id,),
    ).fetchall()
    if rows:
        conn.execute(
            "UPDATE proposals SET status = 'closed', resolved_by = %s, resolved_at = now()"
            " WHERE id = ANY(%s::uuid[])",
            (scope.key_id if scope else None, [str(r["id"]) for r in rows]),
        )


def review_keep(
    conn: psycopg.Connection,
    scope: Scope,
    person_id: str,
    tool_name: str = "review_keep",
    review_action: str | None = None,
) -> dict:
    """The "Keep" of the review page (part 6): set `reviewed_on` to today. The review
    items of the person go away until the next period, as the due list counts the
    periods from that day. The `review_action` of the bot calls it with its own tool
    name and the review action (the key-kind plan, part 4), so the audit row names
    the call and the action.
    """
    scope.require_write()
    pid = _require_person_id(conn, scope, person_id)
    _refuse_forgotten(conn, pid)
    day = periods.today()
    conn.execute("UPDATE entities SET reviewed_on = %s WHERE id = %s", (day, pid))
    new = {"reviewed_on": day.isoformat()}
    if review_action is not None:
        new["action"] = review_action
    _audit(
        conn,
        scope,
        tool_name,
        "update",
        "entity",
        pid,
        new=new,
    )
    return {
        "person": _ref_for(scope, _one_visible(conn, scope, pid)),
        "reviewed_on": day.isoformat(),
    }


def review_confirm(
    conn: psycopg.Connection,
    scope: Scope,
    source_id: str,
    tool_name: str = "review_confirm",
    review_action: str | None = None,
) -> dict:
    """The "Confirm" of the review page (part 6): set a proposed value to confirmed,
    with the key and the time. The leak rule of the source holds: a source the key
    cannot see is not found. The `review_action` of the bot calls it with its own
    tool name and the review action (the key-kind plan, part 4), so the audit row
    names the call and the action.
    """
    scope.require_write()
    if not _is_uuid(source_id):
        raise not_found()
    row = conn.execute(
        "SELECT fs.*, r.subject_id, r.object_id FROM fact_sources fs"
        " LEFT JOIN relations r ON r.id = fs.target_id WHERE fs.id = %s",
        (source_id,),
    ).fetchone()
    if row is None:
        raise not_found()
    # The source shows only where its value shows (the leak rule of the source).
    if row["target_type"] == "relation":
        if not scope.can_see("relations"):
            raise not_found()
        ends = _visible_entities(conn, scope, [str(row["subject_id"]), str(row["object_id"])])
        if len(ends) != 2:
            raise not_found()
    else:
        if row["field"] == "note":
            group = "notes"
        elif row["field"] == "channels":
            group = "channels"
        else:
            group = "properties"
        if not scope.can_see(group):
            raise not_found()
        _one_visible(conn, scope, str(row["target_id"]))
    if row["status"] != "proposed":
        raise invalid("The value is confirmed already.")
    conn.execute(
        "UPDATE fact_sources SET status = 'confirmed', confirmed_by = %s, confirmed_at = now()"
        " WHERE id = %s",
        (scope.key_id, source_id),
    )
    old = {"field": row["field"], "item": row["item"], "status": "proposed"}
    new = {"field": row["field"], "item": row["item"], "status": "confirmed"}
    if review_action is not None:
        old["action"] = review_action
        new["action"] = review_action
    _audit(
        conn,
        scope,
        tool_name,
        "update",
        row["target_type"],
        str(row["target_id"]),
        old=old,
        new=new,
    )
    return {"source": source_id, "status": "confirmed"}


_REVIEW_FORBIDDEN = (
    "This person may not review this record through a bot. Use the review page of the web app."
)


def review_action_checks(
    conn: psycopg.Connection, scope: Scope, person_id: str, info: dict
) -> None:
    """The rules of the review through a bot (the key-kind plan, part 4).

    The store allows the call only when all the rules hold. Rule 2 (the verified
    requester) runs before this, in the check of the requester. The errors name no
    person and no key, so the answer leaks nothing.
      3. The requester is a Telegram ID that matches a person. A `bot:` requester
         maps to the person of a store key, and a key of another bot can hold the
         admin as its person, so a review asked over a bot would count as the
         review of that admin. `schedule:` matches no person. Both are refused.
      4. That person is the person of an active key of the kind person, and the user
         of that key is an active admin (migration 0030: the role lives on the user).
         The bot gives no one more than the web app gives them.
      5. That person key and the bot key both see the target person.
    """
    info = info or {}
    on_behalf_of = info.get("on_behalf_of") or {}
    matched = on_behalf_of.get("person_id")
    requester = on_behalf_of.get("requester")
    if not (isinstance(requester, str) and requester.startswith("telegram:")):
        raise StoreError("forbidden", _REVIEW_FORBIDDEN)
    if matched is None:
        raise StoreError("forbidden", _REVIEW_FORBIDDEN)
    admin_keys = conn.execute(
        "SELECT k.id FROM keys k JOIN users u ON u.id = k.user_id"
        " WHERE k.person_id = %s::uuid AND k.kind = 'person' AND k.active"
        " AND u.active AND u.role = 'admin'",
        (matched,),
    ).fetchall()
    if not any(_key_sees_entity(conn, str(k["id"]), person_id) for k in admin_keys):
        raise StoreError("forbidden", _REVIEW_FORBIDDEN)
    if not _one_visible_quiet(conn, scope, person_id):
        raise StoreError("forbidden", _REVIEW_FORBIDDEN)


def _key_sees_entity(conn: psycopg.Connection, key_id: str, entity_id: str) -> bool:
    """Does the key see the entity: one shared label, the label rule of the vis CTE.

    A person is no note, so the note rule does not apply.
    """
    row = conn.execute(
        "SELECT 1 FROM entity_labels el"
        " WHERE el.entity_id = %s::uuid"
        " AND el.label_id IN (SELECT label_id FROM key_labels WHERE key_id = %s::uuid)"
        " LIMIT 1",
        (entity_id, key_id),
    ).fetchone()
    return row is not None


def _one_visible_quiet(conn: psycopg.Connection, scope: Scope, person_id: str) -> bool:
    """Does the key see the person, as a flag. The lookup of the leak rule, without
    the error, for a check that gives its own answer."""
    return bool(_visible_entities(conn, scope, [person_id]))


def _source_id_for_confirm(
    conn: psycopg.Connection, scope: Scope, person_id: str, field: str, item: str | None
) -> str:
    """The source of a value of a person, by the field and the item the bot gives,
    as get_person gives it in 'sources' (the key-kind plan, part 4).

    The candidates are the sources the key sees: the leak rule of the source holds,
    so a source the key cannot see is not found. The value that the bot confirms is
    the proposed one; a value that is confirmed already gives the error of the
    confirm itself.
    """
    pid = _require_person_id(conn, scope, person_id)
    want_item = item or None
    candidates = [
        row
        for row in _source_rows_for(conn, scope, pid)
        if row["field"] == field and (row["item"] or None) == want_item
    ]
    candidates.sort(key=lambda row: str(row["id"]))
    proposed = [row for row in candidates if row["status"] == "proposed"]
    pick = (proposed or candidates or [None])[0]
    if pick is None:
        raise not_found()
    return str(pick["id"])


def delete_value(conn: psycopg.Connection, scope: Scope, source_id: str) -> dict:
    """The "Delete a value" of the review page (part 6): delete one value and its
    source row, and write an audit row with the old value."""
    scope.require_write()
    if not _is_uuid(source_id):
        raise not_found()
    row = conn.execute(
        "SELECT fs.*, r.subject_id, r.object_id FROM fact_sources fs"
        " LEFT JOIN relations r ON r.id = fs.target_id WHERE fs.id = %s",
        (source_id,),
    ).fetchone()
    if row is None:
        raise not_found()
    if row["target_type"] == "relation":
        if not scope.can_see("relations"):
            raise not_found()
        ends = _visible_entities(conn, scope, [str(row["subject_id"]), str(row["object_id"])])
        if len(ends) != 2:
            raise not_found()
    else:
        if row["field"] == "note":
            group = "notes"
        elif row["field"] == "channels":
            group = "channels"
        else:
            group = "properties"
        if not scope.can_see(group):
            raise not_found()
        _one_visible(conn, scope, str(row["target_id"]))
    # The value of the person in the properties. The source of a note or a link goes
    # with the value on the delete of the note or the link, so the page offers the
    # values of the person only.
    if row["target_type"] != "entity":
        raise invalid(
            "The page deletes the values of the person. A note or a link goes with its own delete."
        )
    field, item = row["field"], row["item"]
    pid = str(row["target_id"])
    props = dict(
        conn.execute("SELECT properties FROM entities WHERE id = %s", (pid,)).fetchone()[
            "properties"
        ]
        or {}
    )
    old_value = None
    if field in ("interests", "skills", "likes", "dislikes", "profiles"):
        old_value = props.get(field)
        values = list(props.get(field) or [])
        if field == "profiles":
            values = [v for v in values if (v.get("url") if isinstance(v, dict) else None) != item]
        else:
            values = [v for v in values if v != item]
        if values:
            props[field] = values
        else:
            props.pop(field, None)
    elif field in ("location", "enrichment"):
        old_value = props.get(field)
        props.pop(field, None)
    elif field == "channels":
        # A channel is in the channels table, not in the properties. A person can hold the
        # same number as more than one kind (phone and whatsapp), and one number keeps one
        # source, shared by the kinds. Delete every channel of the person with that value,
        # and the source goes with them; the audit row holds the old channels, one per kind.
        chans = conn.execute(
            "SELECT kind, value, preferred FROM channels WHERE entity_id = %s AND value = %s"
            " ORDER BY kind",
            (pid, item),
        ).fetchall()
        if not chans:
            raise not_found("The value is not there anymore.")
        old_value = [dict(c) for c in chans]
        conn.execute("DELETE FROM channels WHERE entity_id = %s AND value = %s", (pid, item))
    else:
        raise invalid("The value has no source to delete.")
    if old_value is None:
        raise not_found("The value is not there anymore.")
    if field != "channels":
        conn.execute("UPDATE entities SET properties = %s WHERE id = %s", (Jsonb(props), pid))
    conn.execute("DELETE FROM fact_sources WHERE id = %s", (source_id,))
    _audit(
        conn,
        scope,
        "delete_value",
        "delete",
        "entity",
        pid,
        old={"field": field, "item": item, "value": old_value},
    )
    return {"deleted": source_id, "field": field, "item": item}


def _value_for_delete_page(
    conn: psycopg.Connection, scope: Scope, person_id: str, source_id: str
) -> dict:
    """The value for the confirmation page of "Delete a value" (the GDPR plan, part 6).

    The same rule as `delete_value`: the source must be a value of the person in the URL
    that the key sees. Everything else gives a 404, as the leak rule of the source: a
    value the key cannot see is not found."""
    if not _is_uuid(source_id):
        raise not_found()
    row = conn.execute("SELECT fs.* FROM fact_sources fs WHERE fs.id = %s", (source_id,)).fetchone()
    if row is None or row["target_type"] != "entity" or str(row["target_id"]) != str(person_id):
        raise not_found()
    group = "channels" if row["field"] == "channels" else "properties"
    if not scope.can_see(group):
        raise not_found()
    _one_visible(conn, scope, str(row["target_id"]))
    if row["field"] not in (
        "interests",
        "skills",
        "likes",
        "dislikes",
        "profiles",
        "location",
        "enrichment",
        "channels",
    ):
        raise not_found()
    out = {
        "id": str(row["id"]),
        "field": row["field"],
        "item": row["item"],
        "kind": row["kind"],
        "url": row["url"],
        "purpose": row["purpose"],
        "obtained_on": row["obtained_on"],
        "status": row["status"],
        # The channels that go with the value, for the confirmation page of a channel.
        # The value is the number, shared by the kinds. Empty for the other values.
        "channel_kinds": [],
    }
    if row["field"] == "channels":
        out["channel_kinds"] = [
            r["kind"]
            for r in conn.execute(
                "SELECT kind FROM channels WHERE entity_id = %s AND value = %s ORDER BY kind",
                (str(row["target_id"]), row["item"]),
            ).fetchall()
        ]
    return out


def close_erasure(conn: psycopg.Connection, scope: Scope, person_id: str, reason: str) -> dict:
    """The "close" action of the review page (part 7): close the open erasure request
    of the person, with a short reason in the audit row."""
    scope.require_write()
    pid = _require_person_id(conn, scope, person_id)
    reason = " ".join((reason or "").split())
    if not reason:
        raise invalid("The 'reason' is empty.")
    if len(reason) > 500:
        raise invalid("The 'reason' is longer than 500 characters.")
    rid = _open_erasure_request(conn, [pid])
    if rid is None:
        raise not_found("No open erasure request for this person.")
    conn.execute(
        "UPDATE proposals SET status = 'closed', resolved_by = %s, resolved_at = now()"
        " WHERE id = %s",
        (scope.key_id, rid),
    )
    _audit(
        conn,
        scope,
        "close_erasure",
        "update",
        "entity",
        pid,
        new={"request": rid, "reason": reason},
    )
    return {"closed": rid}


# --- get_person --------------------------------------------------------------------------


def get_person(
    conn: psycopg.Connection, scope: Scope, person_id: str, include: list[str] | None = None
) -> dict:
    include = include or []
    row = _one_visible(conn, scope, person_id, "person")
    person: dict[str, Any] = {
        "id": str(row["id"]),
        "name": row["name"],
        # The name parts follow the name: visible to every key that sees the person
        # (the plan, part B, open question 1).
        "given_name": row["given_name"],
        "middle_name": row["middle_name"],
        "family_name": row["family_name"],
        "description": row["description"],
    }
    if row["forgotten"]:
        # The flag of the GDPR plan, part 7: the person keeps the ID and the placeholder
        # name only. The key of the web app hides the forget link, and the tools give the
        # placeholder name only.
        person["forgotten"] = True
    if scope.can_see("gender"):
        person["gender"] = row["gender"]
    if scope.can_see("birthday"):
        person["birthday"] = _birthday_out(row)
        died = _died_out(row)
        if died:
            person["died"] = died
            person["deceased"] = True
    if scope.can_see("properties"):
        # The death is in `died`, and the field group `birthday` covers it.
        props = {k: v for k, v in row["properties"].items() if k != "died"}
        # The day of the last contact (the GDPR plan, part 4): the latest of the day the
        # bot set, the events the person attends and the notes with the person as source.
        last = _last_contact(conn, scope, person_id, row["contact"])
        if last is not None:
            props["last_contact"] = last
        person["properties"] = props
    person["aliases"] = _aliases(conn, scope, person_id)
    out: dict[str, Any] = {"person": person}

    if "relations" in include and scope.can_see("relations"):
        out["relations"] = _relations_of(conn, scope, person_id)
    if "household" in include and scope.can_see("address"):
        out["households"] = _household_of(conn, scope, person_id)
    if "channels" in include and scope.can_see("channels"):
        rows = conn.execute(
            "SELECT kind, value, preferred FROM channels WHERE entity_id = %s"
            " ORDER BY preferred DESC, kind, value",
            (person_id,),
        ).fetchall()
        out["channels"] = [dict(r) for r in rows]
    if scope.can_see("notes"):
        # The count holds only notes the key may read, as the list. A key without the
        # field group gets no count at all, so a count never leaks a hidden note.
        out["notes_count"] = _notes_count_of(conn, scope, person_id)
        # The open follow-ups of the person, as the list (the follow-up plan). The list
        # has no count, so it gives no sign of a hidden or an extra follow-up.
        out["follow_ups"] = _follow_ups_of(conn, scope, person_id)
    if "notes" in include and scope.can_see("notes"):
        out["notes"] = _notes_of(conn, scope, person_id)
    # The sources of the values the key sees, as a separate list (the GDPR plan, part 1).
    # The fields of the person keep their shape.
    out["sources"] = _source_entries(conn, scope, person_id)
    return out


def _aliases(conn: psycopg.Connection, scope: Scope, person_id: str) -> list[dict]:
    rows = conn.execute(
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE} SELECT n.id, n.name, n.language, n.kind FROM names n"  # noqa: S608
        " WHERE n.entity_id = %(p)s ORDER BY n.kind, n.name",
        _params(scope, p=person_id),
    ).fetchall()
    out = []
    for n in rows:
        users = conn.execute(
            # SQL: only constants of the code go into this string.
            f"WITH {VISIBLE_CTE} SELECT {_ENTITY_COLS} FROM name_users u"  # noqa: S608
            " JOIN entities e ON e.id = u.entity_id JOIN vis ON vis.id = e.id"
            " WHERE u.name_id = %(n)s ORDER BY e.display_name NULLS LAST",
            _params(scope, n=n["id"]),
        ).fetchall()
        out.append(
            {
                "name": n["name"],
                "language": n["language"],
                "kind": n["kind"],
                "used_by": [_ref(u) for u in users],
            }
        )
    return out


def _relations_of(conn: psycopg.Connection, scope: Scope, person_id: str) -> list[dict]:
    # The household link has its own list. Both ends of each edge must be visible.
    d = periods.today()
    show_gender = scope.can_see("gender")
    sql = (
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE} SELECT r.id AS rel_id, r.predicate, r.qualifier, r.role,"  # noqa: S608
        "  r.start_date, r.end_date,"
        f"  ({active('r')}) AS is_current,"
        "  (r.subject_id = %(p)s OR p.is_symmetric) AS outgoing,"
        f"  {_ENTITY_COLS}"
        " FROM relations r JOIN reverse_pairs p ON p.predicate = r.predicate"
        " JOIN entities e ON e.id = CASE WHEN r.subject_id = %(p)s THEN r.object_id"
        "                                ELSE r.subject_id END"
        " JOIN vis ON vis.id = e.id"
        " WHERE (r.subject_id = %(p)s OR r.object_id = %(p)s) AND r.predicate <> 'lives_at'"
    )
    rows = conn.execute(sql, _params(scope, p=person_id, d=d)).fetchall()
    # The list groups by the relation and its direction, so each relation sits together.
    # Inside a group, the order is the birth order of the people, as `related` gives it.
    # For a key without the field group `birthday`, the group sorts by the name.
    if scope.can_see("birthday"):
        rows = sorted(rows, key=lambda r: (r["predicate"], r["outgoing"], _birth_order_key(r)))
    else:
        rows = sorted(
            rows,
            key=lambda r: (
                r["predicate"],
                r["outgoing"],
                (r["name"] or "￿").lower(),
                str(r["id"]),
            ),
        )
    out = []
    for r in rows:
        entry: dict[str, Any] = {
            "link_id": str(r["rel_id"]),
            "predicate": r["predicate"],
            "direction": "outgoing" if r["outgoing"] else "incoming",
            "other": _ref_for(scope, r),
            "qualifier": r["qualifier"],
            "role": r["role"],
            "start_date": r["start_date"].isoformat() if r["start_date"] else None,
            "end_date": r["end_date"].isoformat() if r["end_date"] else None,
            "current": r["is_current"],
            "label": _relation_label(
                r["predicate"],
                bool(r["outgoing"]),
                r["type"],
                r["gender"] if show_gender else None,
                r["role"],
            ),
        }
        # The category of a place, from the properties the query already reads. A person
        # or a project has none, and a place without a category has no category (the plan).
        if r["type"] == "place":
            category = (r["properties"] or {}).get("category")
            if category is not None:
                entry["category"] = category
        out.append(entry)
    return out


def _relation_label(
    predicate: str, outgoing: bool, other_type: str, gender: str | None, role: str | None
) -> str | None:
    """The word of the relation, from the point of view of the person of the answer.

    For a person it is the gendered word of the store ("mother" or "father"), as the
    `related` tool gives it. For a place or a project it is the role. A predicate without
    a word of the store gives None, so an answer never gets a made-up word.
    """
    if other_type == "person":
        name = "child" if (predicate == "parent" and outgoing) else predicate
        return label(name, gender) if name in WORDS else None
    return role


def _household_of(conn: psycopg.Connection, scope: Scope, person_id: str) -> list[dict]:
    d = periods.today()
    sql = (
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE} SELECT r.id AS rel_id, r.start_date, r.end_date,"  # noqa: S608
        f" ({active('r')}) AS is_current, {_ENTITY_COLS}"
        " FROM relations r JOIN entities e ON e.id = r.object_id JOIN vis ON vis.id = e.id"
        " WHERE r.predicate = 'lives_at' AND r.subject_id = %(p)s"
        " ORDER BY r.start_date NULLS LAST, r.id"
    )
    out = []
    for r in conn.execute(sql, _params(scope, p=person_id, d=d)).fetchall():
        out.append(
            {
                "link_id": str(r["rel_id"]),
                "place": _ref(r),
                "address": _address_out(conn, (r["properties"] or {}).get("address")),
                "start_date": r["start_date"].isoformat() if r["start_date"] else None,
                "end_date": r["end_date"].isoformat() if r["end_date"] else None,
                "current": r["is_current"],
            }
        )
    return out


def _notes_of(conn: psycopg.Connection, scope: Scope, person_id: str) -> list[dict]:
    """The visible notes about a person.

    A note is visible only if the key holds a label of the note and sees each linked
    entity (the note rule, docs/scopes.md).
    """
    rows = conn.execute(
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE} SELECT n.entity_id, n.date, n.text, n.source_id, n.due_on"  # noqa: S608
        " FROM notes n JOIN note_links nl ON nl.note_id = n.entity_id"
        " JOIN vis ON vis.id = n.entity_id JOIN entities ne ON ne.id = n.entity_id"
        " WHERE nl.entity_id = %(p)s ORDER BY n.date DESC, ne.created_at DESC, n.entity_id",
        _params(scope, p=person_id),
    ).fetchall()
    out = []
    for n in rows:
        note_id = str(n["entity_id"])
        out.append(
            _note_dict(conn, scope, note_id, n["date"], n["text"], n["source_id"], n["due_on"])
        )
    return out


def _notes_count_of(conn: psycopg.Connection, scope: Scope, person_id: str) -> int:
    """The number of notes about the person that the key may read.

    The count uses the same visibility as the list of `_notes_of`, so a hidden note
    never enters the count.
    """
    row = conn.execute(
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE} SELECT count(*) AS n FROM notes n"  # noqa: S608
        " JOIN note_links nl ON nl.note_id = n.entity_id"
        " JOIN vis ON vis.id = n.entity_id"
        " WHERE nl.entity_id = %(p)s",
        _params(scope, p=person_id),
    ).fetchone()
    return int(row["n"])


def _follow_ups_of(conn: psycopg.Connection, scope: Scope, entity_id: str) -> list[dict]:
    """The open follow-ups that link the person or the project (the follow-up plan).

    The list holds the open notes with a due date, the oldest due date first, at most
    five. A key without the field group `notes` gets no list at all, as the count.
    """
    rows = conn.execute(
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE} SELECT n.entity_id, n.date, n.text, n.source_id, n.due_on"  # noqa: S608
        " FROM notes n JOIN note_links nl ON nl.note_id = n.entity_id"
        " JOIN vis ON vis.id = n.entity_id"
        " WHERE nl.entity_id = %(p)s AND n.due_on IS NOT NULL AND n.closed_by IS NULL"
        " ORDER BY n.due_on, n.date, n.entity_id LIMIT 5",
        _params(scope, p=entity_id),
    ).fetchall()
    out = []
    for n in rows:
        out.append(
            _note_dict(
                conn, scope, str(n["entity_id"]), n["date"], n["text"], n["source_id"], n["due_on"]
            )
        )
    return out


def notes_about(conn: psycopg.Connection, scope: Scope, entity_id: str) -> list[dict]:
    """The visible notes that link a person, a place or an event. The web pages use it."""
    if not scope.can_see("notes"):
        return []
    return _notes_of(conn, scope, entity_id)


def _note_dict(
    conn: psycopg.Connection,
    scope: Scope,
    note_id: str,
    date: dt.date,
    text: str,
    source_id: Any,
    due: dt.date | None = None,
) -> dict:
    linked = [
        str(r["entity_id"])
        for r in conn.execute("SELECT entity_id FROM note_links WHERE note_id = %s", (note_id,))
    ]
    entities = _visible_entities(conn, scope, linked)
    source = None
    if source_id is not None:
        found = _visible_entities(conn, scope, [str(source_id)])
        source = _ref(found[str(source_id)]) if str(source_id) in found else None
    out = {"id": note_id, "date": date.isoformat()}
    # The one note shape (the follow-up plan): the field `due` is present only on a
    # follow-up.
    if due is not None:
        out["due"] = due.isoformat()
    out["text"] = text
    out["source"] = source
    out["linked"] = [_ref(e) for e in sorted(entities.values(), key=lambda r: str(r["id"]))]
    return out


# --- add_relation ------------------------------------------------------------------------

_QUALIFIERS = ("biological", "adoptive", "step", "foster")


def add_relation(
    conn: psycopg.Connection,
    scope: Scope,
    subject_id: str,
    predicate: str,
    object_id: str,
    qualifier: str | None = None,
    role: str | None = None,
    start_date: dt.date | None = None,
    end_date: dt.date | None = None,
    source_id: str | None = None,
    source: dict | None = None,
) -> dict:
    scope.require_write()
    # The call can return an existing relation, so it needs the same field group as a read.
    scope.require_field("relations")
    # The source of the link (the GDPR plan, part 1) is for the predicate member_of only.
    src = _check_source(conn, source)
    if src is not None:
        # The person of the link gets the notice by the policy of its labels.
        check_source_purpose(conn, scope, source, person_ids=_person_ids(conn, [subject_id]))
    pair = conn.execute(
        "SELECT * FROM reverse_pairs WHERE predicate = %(p)s OR reverse = %(p)s", {"p": predicate}
    ).fetchone()
    if pair is None:
        raise invalid(f"Unknown predicate '{predicate}'.")
    if subject_id == object_id:
        raise invalid(
            "The 'subject_id' and the 'object_id' are the same entity. Give two different entities."
        )
    if qualifier is not None and qualifier not in _QUALIFIERS:
        raise invalid(f"Unknown qualifier '{qualifier}'.")
    if qualifier is not None and pair["predicate"] != "parent":
        raise invalid(
            "The 'qualifier' is only for the predicate 'parent'. "
            "Remove the 'qualifier' or use 'parent'."
        )
    if role is not None and pair["predicate"] != "member_of":
        raise invalid(
            "The 'role' is only for the predicate 'member_of'. "
            "Remove the 'role' or use 'member_of'."
        )
    if src is not None and pair["predicate"] != "member_of":
        raise invalid(
            "A source on a relation is for member_of only. Remove the 'source' and call again."
        )
    if role:
        # The role is free text. The store keeps one spelling: lower case, single spaces.
        # A word that covers one term of the scheme `role` stores the code of that term.
        role = " ".join(role.split()).lower()
        resolved = vocabulary.resolve(conn, "role", role)
        if resolved is not None:
            role = resolved
    if start_date and end_date and end_date < start_date:
        raise invalid(
            "The 'end_date' is before the 'start_date'. Give an 'end_date' after the 'start_date'."
        )

    ids = [subject_id, object_id] + ([source_id] if source_id else [])
    found = _visible_entities(conn, scope, ids)
    if any(i not in found for i in ids):
        raise not_found()
    _refuse_forgotten(conn, *ids)

    # The store keeps the first name of each pair. A call with the second name swaps the ends.
    reverse_given = predicate == pair["reverse"] and predicate != pair["predicate"]
    subj, obj = (object_id, subject_id) if reverse_given else (subject_id, object_id)
    if pair["is_symmetric"] and str(subj) > str(obj):
        subj, obj = obj, subj
    if (
        found[subj]["type"] != pair["subject_type"]
        or found[obj]["type"] not in pair["object_types"]
    ):
        raise invalid(
            f"'{pair['predicate']}' links a {pair['subject_type']} to a "
            f"{' or '.join(pair['object_types'])}. Change the 'subject_id' or the 'object_id'."
        )

    if start_date is not None:
        existing = conn.execute(
            "SELECT * FROM relations WHERE subject_id = %s AND predicate = %s AND object_id = %s"
            " AND start_date = %s",
            (subj, pair["predicate"], obj, start_date),
        ).fetchone()
    else:
        # No start date: the call is about the open relation, if one exists.
        existing = conn.execute(
            "SELECT * FROM relations WHERE subject_id = %s AND predicate = %s AND object_id = %s"
            " AND end_date IS NULL ORDER BY start_date DESC NULLS LAST LIMIT 1",
            (subj, pair["predicate"], obj),
        ).fetchone()

    if existing is None and start_date is not None:
        # The guard: a call that makes a second current link of the same person,
        # predicate and object is refused. The open link is the one without an end date.
        open_link = conn.execute(
            "SELECT * FROM relations WHERE subject_id = %s AND predicate = %s AND object_id = %s"
            " AND end_date IS NULL",
            (subj, pair["predicate"], obj),
        ).fetchone()
        if open_link is not None:
            if open_link["start_date"] is None:
                if end_date is not None:
                    raise invalid(
                        "The 'start_date' is in the open link "
                        f"'{open_link['id']}' of the same person, predicate and object. "
                        "That link has no start date. End the link first. "
                        "Call update_relation with an 'end_date'. "
                        f'Example: {{"relation_id": "{open_link["id"]}", '
                        '"end_date": "2026-11-22"}}.'
                    )
                # A start date for the open link: update that row, make no second row.
                existing = open_link
            elif not (end_date is not None and end_date < open_link["start_date"]):
                raise invalid(
                    "The 'start_date' is in the open link "
                    f"'{open_link['id']}' of the same person, predicate and object. "
                    f"That link started on '{open_link['start_date']}'. End the link first. "
                    "Call update_relation with an 'end_date'. "
                    f'Example: {{"relation_id": "{open_link["id"]}", '
                    '"end_date": "2026-11-22"}}.'
                )

    given = {
        "qualifier": qualifier,
        "role": role,
        "start_date": start_date,
        "end_date": end_date,
        "source_id": source_id,
    }
    if existing:
        changes = {k: v for k, v in given.items() if v is not None and str(existing[k]) != str(v)}
        if changes:
            old = {k: existing[k] for k in changes}
            sets = ", ".join(f"{k} = %({k})s" for k in changes)
            # SQL: the column names come from the fixed keys of `given`, never from the caller.
            update_sql = f"UPDATE relations SET {sets} WHERE id = %(id)s"  # noqa: S608
            conn.execute(update_sql, {**changes, "id": existing["id"]})
            _audit(
                conn, scope, "add_relation", "update", "relation", str(existing["id"]),
                note_id=source_id if source_id and found[source_id]["type"] == "note" else None,
                old=old, new=changes,
            )  # fmt: skip
        if src is not None and pair["predicate"] == "member_of":
            _record_source(
                conn, scope, "add_relation", "relation", str(existing["id"]), "member_of", None, src
            )
        return _relation_out(conn, scope, str(existing["id"]), created=False)

    try:
        with conn.transaction():
            row = conn.execute(
                "INSERT INTO relations (subject_id, predicate, object_id, qualifier, role,"
                " start_date, end_date, source_id, created_by)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                (subj, pair["predicate"], obj, qualifier, role, start_date, end_date, source_id,
                 scope.key_id),
            ).fetchone()  # fmt: skip
    except psycopg.errors.UniqueViolation:
        raise invalid(
            "A relation with these people exists and it has ended. Give a start date."
        ) from None
    assert row is not None
    rel_id = str(row["id"])
    _audit(
        conn, scope, "add_relation", "create", "relation", rel_id,
        note_id=source_id if source_id and found[source_id]["type"] == "note" else None,
        new={"subject_id": subj, "predicate": pair["predicate"], "object_id": obj, **given},
    )  # fmt: skip
    if src is not None and pair["predicate"] == "member_of":
        _record_source(conn, scope, "add_relation", "relation", rel_id, "member_of", None, src)
    return _relation_out(conn, scope, rel_id, created=True)


def _relation_out(conn: psycopg.Connection, scope: Scope, rel_id: str, created: bool) -> dict:
    r = conn.execute("SELECT * FROM relations WHERE id = %s", (rel_id,)).fetchone()
    assert r is not None
    ends = _visible_entities(conn, scope, [str(r["subject_id"]), str(r["object_id"])])
    return {
        "created": created,
        "relation": {
            "id": rel_id,
            "subject": _ref(ends[str(r["subject_id"])]),
            "predicate": r["predicate"],
            "object": _ref(ends[str(r["object_id"])]),
            "qualifier": r["qualifier"],
            "role": r["role"],
            "start_date": r["start_date"].isoformat() if r["start_date"] else None,
            "end_date": r["end_date"].isoformat() if r["end_date"] else None,
        },
    }


# --- add_note ----------------------------------------------------------------------------


def _label_example_text(conn: psycopg.Connection, scope: Scope) -> str:
    """The sentence that points to a label the key holds, or to no example.

    An example must be a label the key holds, so the model can copy it. A key that holds
    no label gets the sentence without an example.
    """
    row = conn.execute(
        "SELECT display_name FROM entities WHERE type = 'label' AND id = ANY(%s::uuid[])"
        " ORDER BY display_name LIMIT 1",
        (list(scope.label_ids),),
    ).fetchone()
    if row:
        return f'Use a label the key holds, for example "{row["display_name"]}".'
    return "Use a label the key holds."


def _resolve_audience(conn: psycopg.Connection, scope: Scope, audience: str) -> str:
    """The label ID of the audience name.

    The name matches a label the key holds, case-insensitive, and it resolves among
    the labels of the key only (migration 0030: two users can each have a private
    `work` label). A name the key does not hold and a name that is no label give the
    same `not_found` answer (the leak rule).
    """
    rows = conn.execute(
        "SELECT id FROM entities WHERE type = 'label' AND lower(display_name) = lower(%s)"
        " AND id = ANY(%s::uuid[])",
        (audience, list(scope.label_ids)),
    ).fetchall()
    held = [str(r["id"]) for r in rows]
    if len(held) != 1:
        raise not_found(
            f"The 'audience' '{audience}' is not a label of this key. "
            + _label_example_text(conn, scope)
        )
    return held[0]


def _resolve_label_name(
    conn: psycopg.Connection, scope: Scope, name: str, arg: str = "label"
) -> str:
    """The label ID of the `label` input of find_person, as the audience of add_note.

    The name matches a label the key holds, case-insensitive, and it resolves among
    the labels of the key only (migration 0030: two users can each have a private
    `work` label). A name the key does not hold and a name that is no label give the
    same `not_found` answer (the leak rule).
    """
    rows = conn.execute(
        "SELECT id FROM entities WHERE type = 'label' AND lower(display_name) = lower(%s)"
        " AND id = ANY(%s::uuid[])",
        (name, list(scope.label_ids)),
    ).fetchall()
    held = [str(r["id"]) for r in rows]
    if len(held) != 1:
        text = f"The '{arg}' '{name}' is not a label of this key. " + _label_example_text(
            conn, scope
        )
        if arg == "label":
            text += _label_list_example_text(conn, scope)
        raise not_found(text)
    return held[0]


def _label_list_example_text(conn: psycopg.Connection, scope: Scope) -> str:
    """The sentence that shows a list of two labels the key holds, or no sentence.

    A small model may send two labels as one text, as "family, daycare". The sentence
    shows the list form with labels the model can copy. A key with one label gets none.
    """
    rows = conn.execute(
        "SELECT display_name FROM entities WHERE type = 'label' AND id = ANY(%s::uuid[])"
        " ORDER BY display_name LIMIT 2",
        (list(scope.label_ids),),
    ).fetchall()
    if len(rows) < 2:
        return ""
    names = ", ".join(f'"{r["display_name"]}"' for r in rows)
    return f' For more labels, give a list: {{"label": [{names}]}}.'


def _resolve_find_person_labels(
    conn: psycopg.Connection, scope: Scope, label: str | list[str] | None
) -> list[str] | None:
    """The label IDs of the `label` input of find_person, as a list or None.

    A string resolves as one label, as before. A list resolves each name and keeps
    the order without doubles. An empty list gives `invalid_input`.
    """
    if label is None:
        return None
    names = [label] if isinstance(label, str) else list(label)
    if not names:
        raise invalid(
            "The 'label' is an empty list. Give a label the key holds, "
            'for example {"label": "family"}.'
        )
    return list(dict.fromkeys(_resolve_label_name(conn, scope, name) for name in names))


def _resolve_labels(conn: psycopg.Connection, scope: Scope, names: list[str]) -> list[str]:
    """The label IDs of the `labels` input. Each name must be a label the key holds."""
    out = [_resolve_label_name(conn, scope, name, arg="labels") for name in names]
    return list(dict.fromkeys(out))


# --- search_notes ------------------------------------------------------------------------


def search_notes(
    conn: psycopg.Connection,
    scope: Scope,
    query: str | None = None,
    about_id: str | None = None,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    limit: int = 10,
    log_miss: bool = False,
) -> list[dict]:
    """Search the notes that the key can see. The newest note comes first.

    A call needs a `query`, an `about_id` or a date (the tool surface pass of 2026-11-24,
    X4). A call with only dates stays allowed.
    """
    scope.require_field("notes")
    query = query.strip() if query else None
    if not (query or about_id or date_from or date_to):
        raise invalid(
            "The call has no search. Give a 'query', an 'about_id' or a date, "
            'for example {"query": "code"}.'
        )
    if about_id is not None:
        _one_visible(conn, scope, about_id)
    if date_from and date_to and date_to < date_from:
        raise invalid(
            "The 'date_to' is before the 'date_from'. Give a 'date_to' after the 'date_from'."
        )
    rows = search.search_notes(conn, scope, query, about_id, date_from, date_to, limit)
    if not rows:
        if log_miss and query:
            filters = {
                k: v
                for k, v in (("about_id", about_id), ("date_from", date_from), ("date_to", date_to))
                if v
            }
            search.log_miss(conn, scope, "search_notes", query, filters)
        return []
    out = []
    for n in rows:
        note = _note_dict(
            conn, scope, str(n["entity_id"]), n["date"], n["text"], n["source_id"], n["due_on"]
        )
        if query:
            note["score"] = round(float(n["score"]), 3)
        out.append(note)
    return out


def set_note_audience(conn: psycopg.Connection, scope: Scope, note_id: str, label_id: str) -> dict:
    """Set the audience (the label) of a note. The web app uses it.

    The key needs write access and the field group `notes`. The note must be visible to
    the key, and the new label must be a label the key holds, or the call gives
    `not_found`, the same as an unknown ID. The label is replaced, so the note has
    exactly one audience. A repeat call with the same label changes nothing and writes
    no audit row.
    """
    scope.require_write()
    scope.require_field("notes")
    if not _is_uuid(note_id):
        raise not_found()
    row = conn.execute(
        "SELECT * FROM entities WHERE id = %s AND type = 'note'", (note_id,)
    ).fetchone()
    if row is None:
        raise not_found()
    linked = [
        str(r["entity_id"])
        for r in conn.execute("SELECT entity_id FROM note_links WHERE note_id = %s", (note_id,))
    ]
    found = _visible_entities(conn, scope, [note_id] + linked)
    if any(i not in found for i in [note_id] + linked):
        raise not_found()
    if label_id not in scope.label_ids:
        raise not_found("The label is not a label of this key. " + _label_example_text(conn, scope))
    current = [
        str(r["label_id"])
        for r in conn.execute("SELECT label_id FROM entity_labels WHERE entity_id = %s", (note_id,))
    ]
    if current == [label_id]:
        new_name = conn.execute(
            "SELECT display_name FROM entities WHERE id = %s", (label_id,)
        ).fetchone()["display_name"]
        return {"label": new_name}
    old_name = None
    if len(current) == 1:
        old_row = conn.execute(
            "SELECT display_name FROM entities WHERE id = %s", (current[0],)
        ).fetchone()
        old_name = old_row["display_name"] if old_row else None
    conn.execute("DELETE FROM entity_labels WHERE entity_id = %s", (note_id,))
    conn.execute(
        "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)", (note_id, label_id)
    )
    new_name = conn.execute(
        "SELECT display_name FROM entities WHERE id = %s", (label_id,)
    ).fetchone()["display_name"]
    _audit(
        conn, scope, "update_note", "update", "entity", note_id,
        old={"label": old_name} if old_name else None, new={"label": new_name},
    )  # fmt: skip
    return {"label": new_name}


def set_note_text(
    conn: psycopg.Connection,
    scope: Scope,
    note_id: str,
    text: str,
    audit_tool: str = "update_note",
    own_note_only: bool = False,
) -> dict:
    """Set the text of a note. The web app and the tool `add_note` use it.

    The key needs write access and the field group `notes`. The note must be visible
    to the key: a hidden note and an unknown ID give the same `not_found` (the leak
    rule). A change of the text changes only the text: the date, the due date, the
    audience, the source, the links and the author stay.

    With `own_note_only` (the tool path, the answer of 2026-12-18), only the key that
    wrote the note may change the text: the store compares `entities.created_by` with
    the key. A note of another key gives `forbidden`, and the text sends the user to
    the web app. This is no leak: the key already sees the note. The web app keeps
    the wide rule: each key that sees the note may change the text.

    The text follows the checks of `add_note`: it is stripped, and an empty text gives
    `invalid_input`. A repeat call with the same text changes nothing and writes no
    audit row, as `set_note_audience` does. One audit row holds the old and the new
    text for each change, with the tool name of the caller in `audit_tool`: the tool
    path gives `add_note`, the web route gives `update_note`.
    """
    scope.require_write()
    scope.require_field("notes")
    if not _is_uuid(note_id):
        raise not_found()
    row = conn.execute(
        "SELECT * FROM entities WHERE id = %s AND type = 'note'", (note_id,)
    ).fetchone()
    if row is None:
        raise not_found()
    linked = [
        str(r["entity_id"])
        for r in conn.execute("SELECT entity_id FROM note_links WHERE note_id = %s", (note_id,))
    ]
    found = _visible_entities(conn, scope, [note_id] + linked)
    if any(i not in found for i in [note_id] + linked):
        raise not_found()
    # The narrow rule of the tool path: only the key that wrote the note. The check
    # comes after the visibility check, so a hidden note gives not_found, not
    # forbidden (the leak rule).
    if own_note_only:
        writer = row["created_by"]
        if writer is None or str(writer) != scope.key_id:
            raise StoreError(
                "forbidden",
                "This key did not write the note. Only the key that wrote a note can "
                "change its text. Change the text in the web app.",
            )
    text = text.strip()
    if not text:
        raise invalid("The note text is empty.")
    n = conn.execute(
        "SELECT date, text, source_id, due_on FROM notes WHERE entity_id = %s", (note_id,)
    ).fetchone()
    assert n is not None
    if n["text"] == text:
        # A repeat call with the same text changes nothing and writes no audit row.
        return _note_dict(conn, scope, note_id, n["date"], n["text"], n["source_id"], n["due_on"])
    conn.execute("UPDATE notes SET text = %s WHERE entity_id = %s", (text, note_id))
    _audit(
        conn, scope, audit_tool, "update", "entity", note_id,
        old={"text": n["text"]}, new={"text": text},
    )  # fmt: skip
    return _note_dict(conn, scope, note_id, n["date"], text, n["source_id"], n["due_on"])


# --- reads for the web app ---------------------------------------------------------------

_CHANNEL_KINDS = ("phone", "whatsapp", "telegram", "mail")
# The kinds that hold a phone number. The other kinds keep the value as it is.
_PHONE_KINDS = ("phone", "whatsapp")
# The characters of a written number that the normal form deletes (plan section 4, step 1).
_PHONE_SEPARATORS = " -()."
# A number that has no '+' and that the store cannot complete gives this error.
PHONE_NO_COUNTRY_MSG = (
    "The number has no '+', and the person has no household with a country. "
    "Give the number with the country code, for example +972 50 123 4567."
)
# A number with characters that are no digits and no separator gives this error.
PHONE_FORMAT_MSG = "The phone number is a '+', then digits only, for example +972 50 123 4567."


def _strip_phone_separators(value: str) -> str:
    """The number without the written separators, as step 1 of the plan says."""
    return "".join(ch for ch in value if ch not in _PHONE_SEPARATORS)


def _household_phonecode(conn: psycopg.Connection, person_id: str) -> str | None:
    """The phone code of the country of the current household of the person.

    Step 3 of the plan completes a local number that starts with a `0`. `None` when the
    person has no current household, or the household has no country, or the country has
    no phone code in the table.
    """
    d = periods.today()
    row = conn.execute(
        # SQL: only constants of the code go into this string.
        f"SELECT co.phonecode FROM relations r"  # noqa: S608
        " JOIN entities h ON h.id = r.object_id"
        " JOIN countries co ON co.iso2 = h.properties #>> '{address,country}'"
        f" WHERE r.predicate = 'lives_at' AND r.subject_id = %(p)s AND {active('r')}"
        " ORDER BY r.start_date NULLS LAST, r.id LIMIT 1",
        {"p": person_id, "d": d},
    ).fetchone()
    return str(row["phonecode"]) if row and row["phonecode"] else None


def normalize_phone(conn: psycopg.Connection, person_id: str, value: str) -> str:
    """The normal form of a phone number: a `+`, then digits only.

    The store makes the normal form on each write of a channel of kind `phone` or
    `whatsapp` (plan section 4). A `+` or a `00` at the front is already a country code.
    A single `0` at the front is a local number: the phone code of the country of the
    current household of the person completes it. A number the store cannot complete
    gives an error, so the store never keeps a number without a country code.

    A form like `+31 (0)6 1234 5678` loses the `(0)` that follows the country code.
    A `0` that follows the code without brackets is part of the number, for example
    in Italy, and it stays.
    """
    # The `(0)` after the country code goes before the separators, so its `0` is gone.
    text = re.sub(r"^(\+\d{1,3})\s*\(0\)", r"\1", value.strip())
    digits = _strip_phone_separators(text)
    if digits.startswith("00"):
        digits = "+" + digits[2:]
    elif digits.startswith("0"):
        code = _household_phonecode(conn, person_id)
        if not code:
            raise invalid(PHONE_NO_COUNTRY_MSG)
        digits = "+" + code + digits[1:]
    if not digits.startswith("+"):
        raise invalid(PHONE_NO_COUNTRY_MSG)
    rest = digits[1:]
    if not rest or not rest.isdigit():
        raise invalid(PHONE_FORMAT_MSG)
    return digits


def _channel_key(kind: str | None, value: str | None) -> tuple[str | None, str]:
    """The key of a channel for the dedup checks.

    A phone number is first brought to the normal form without a country code (steps 1
    and 2 of the plan), so the same number in two forms is one channel. A number that
    still needs a country code keeps its form here; `normalize_phone` settles it on the
    write.
    """
    text = (value or "").strip()
    if kind in _PHONE_KINDS:
        text = _strip_phone_separators(text)
        if text.startswith("00"):
            text = "+" + text[2:]
    return (kind, text.lower())


_NAME_KINDS = ("nickname", "alias")
_GENDERS = ("male", "female", "other")
_ADDRESS_PARTS = ("street", "unit", "postal_code", "city", "country")


def list_labels(conn: psycopg.Connection, scope: Scope) -> list[dict]:
    """The labels that the key holds."""
    rows = conn.execute(
        "SELECT id, display_name FROM entities WHERE type = 'label' AND id = ANY(%s::uuid[])"
        " ORDER BY display_name",
        (list(scope.label_ids),),
    ).fetchall()
    return [{"id": str(r["id"]), "name": r["display_name"]} for r in rows]


def entity_labels(conn: psycopg.Connection, scope: Scope, entity_id: str) -> list[dict]:
    """The labels of an entity that the key holds. Other labels stay hidden."""
    _one_visible(conn, scope, entity_id)
    rows = conn.execute(
        "SELECT l.id, l.display_name FROM entity_labels el JOIN entities l ON l.id = el.label_id"
        " WHERE el.entity_id = %s AND l.id = ANY(%s::uuid[]) ORDER BY l.display_name",
        (entity_id, list(scope.label_ids)),
    ).fetchall()
    return [{"id": str(r["id"]), "name": r["display_name"]} for r in rows]


def note_audiences(
    conn: psycopg.Connection, scope: Scope, note_ids: list[str]
) -> dict[str, list[str]]:
    """The label IDs of each note that the key holds. The web pages show them as the audience.

    The caller passes only notes the key can read. Labels the key does not hold stay hidden.
    """
    out: dict[str, list[str]] = {i: [] for i in note_ids}
    if not note_ids:
        return out
    rows = conn.execute(
        "SELECT entity_id, label_id FROM entity_labels"
        " WHERE entity_id = ANY(%s::uuid[]) AND label_id = ANY(%s::uuid[])",
        (note_ids, list(scope.label_ids)),
    ).fetchall()
    for r in rows:
        out[str(r["entity_id"])].append(str(r["label_id"]))
    return out


def list_people(
    conn: psycopg.Connection,
    scope: Scope,
    query: str | None = None,
    label_id: str | None = None,
    offset: int = 0,
    limit: int = 50,
    columns: bool = False,
) -> dict:
    """Browse the visible people. With a query, the answer follows the search order.

    With `columns`, each person of the page also gets `labels` (the labels that the key
    holds) and, if the key reads the field group `address`, `households` (the current
    households). Two queries serve the whole page. The default keeps the short form.
    """
    page = _list_people_page(conn, scope, query, label_id, offset, limit)
    if columns:
        _add_list_columns(conn, scope, page["people"])
    return page


def _add_list_columns(conn: psycopg.Connection, scope: Scope, people: list[dict]) -> None:
    """Add the label and household columns of the People list to the people of one page."""
    ids = [p["id"] for p in people]
    labels: dict[str, list[dict]] = {i: [] for i in ids}
    households: dict[str, list[dict]] = {i: [] for i in ids}
    if ids:
        # The leak rule: only the labels in the scope of the key come out.
        for r in conn.execute(
            "SELECT el.entity_id, l.id, l.display_name FROM entity_labels el"
            " JOIN entities l ON l.id = el.label_id"
            " WHERE el.entity_id = ANY(%s::uuid[]) AND l.id = ANY(%s::uuid[])"
            " ORDER BY lower(l.display_name), l.id",
            (ids, list(scope.label_ids)),
        ):
            labels[str(r["entity_id"])].append({"id": str(r["id"]), "name": r["display_name"]})
        if scope.can_see("address"):
            # The same rule as `_household_of`: a `lives_at` link to a visible place. The
            # column shows the current links only.
            sql = (
                # SQL: only constants of the code go into this string.
                f"WITH {VISIBLE_CTE} SELECT r.subject_id, e.id, e.display_name AS name"  # noqa: S608
                " FROM relations r JOIN entities e ON e.id = r.object_id JOIN vis ON vis.id = e.id"
                " WHERE r.predicate = 'lives_at' AND r.subject_id = ANY(%(ids)s::uuid[])"
                f" AND ({active('r')})"
                " ORDER BY r.start_date NULLS LAST, r.id"
            )
            params = _params(scope, ids=ids, d=periods.today())
            for r in conn.execute(sql, params).fetchall():
                households[str(r["subject_id"])].append({"id": str(r["id"]), "name": r["name"]})
    for p in people:
        p["labels"] = labels[p["id"]]
        if scope.can_see("address"):
            p["households"] = households[p["id"]]


def _list_people_page(
    conn: psycopg.Connection,
    scope: Scope,
    query: str | None,
    label_id: str | None,
    offset: int,
    limit: int,
) -> dict:
    if label_id is not None and label_id not in scope.label_ids:
        raise not_found()
    if query and query.strip():
        found = find_person(conn, scope, query=query, limit=500)
        people = [f["person"] for f in found]
        if label_id is not None:
            keep = {
                str(r["entity_id"])
                for r in conn.execute(
                    "SELECT entity_id FROM entity_labels WHERE label_id = %s", (label_id,)
                )
            }
            people = [p for p in people if p["id"] in keep]
        return {"people": people[offset : offset + limit], "total": len(people)}
    sql = (
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE} SELECT {_ENTITY_COLS} FROM entities e JOIN vis ON vis.id = e.id"  # noqa: S608
        " WHERE e.type = 'person'"
        " AND (%(label)s::uuid IS NULL OR EXISTS (SELECT 1 FROM entity_labels l"
        "      WHERE l.entity_id = e.id AND l.label_id = %(label)s::uuid))"
        " ORDER BY lower(e.display_name) NULLS LAST, e.created_at, e.id"
    )
    rows = conn.execute(sql, _params(scope, label=label_id)).fetchall()
    return {"people": [_ref(r) for r in rows[offset : offset + limit]], "total": len(rows)}


def list_places(
    conn: psycopg.Connection,
    scope: Scope,
    query: str | None = None,
    category: str | None = None,
    label_id: str | None = None,
) -> list[dict]:
    """The visible places, with the category and the address if the key may read it.

    With a query, the answer follows the search order of `find_place`, as `list_people`
    follows `find_person`. The label filter works with a query too. The rows keep the
    same fields as without a query, so the template sees no difference.
    """
    if label_id is not None and label_id not in scope.label_ids:
        raise not_found()
    if query and query.strip():
        found = [f["place"] for f in find_place(conn, scope, query=query, limit=500)]
        if label_id is not None:
            rows = conn.execute(
                "SELECT entity_id FROM entity_labels WHERE label_id = %s", (label_id,)
            ).fetchall()
            keep = {str(r["entity_id"]) for r in rows}
            found = [p for p in found if p["id"] in keep]
        # `find_place` gives the short search form. The full row gives the fields of
        # `_ref` (the type and the description), as in the list without a query.
        rows = _visible_entities(conn, scope, [p["id"] for p in found], "place")
        return [
            {
                **_ref(rows[p["id"]]),
                "category": p["category"],
                "address": p["address"],
            }
            for p in found
            if p["id"] in rows
        ]
    rows = conn.execute(
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE} SELECT {_ENTITY_COLS} FROM entities e JOIN vis ON vis.id = e.id"  # noqa: S608
        " WHERE e.type = 'place'"
        " AND (%(cat)s::text IS NULL OR e.properties ->> 'category' = %(cat)s)"
        " AND (%(label)s::uuid IS NULL OR EXISTS (SELECT 1 FROM entity_labels l"
        "      WHERE l.entity_id = e.id AND l.label_id = %(label)s::uuid))"
        " ORDER BY lower(e.display_name), e.id",
        _params(scope, cat=category, label=label_id),
    ).fetchall()
    show = scope.can_see("address")
    return [
        {
            **_ref(r),
            "category": (r["properties"] or {}).get("category"),
            "address": _address_out(conn, (r["properties"] or {}).get("address")) if show else None,
        }
        for r in rows
    ]


def place_categories(
    conn: psycopg.Connection, scope: Scope, place_ids: list[str]
) -> dict[str, str | None]:
    """The category of each place that the key can see. A hidden place is absent (the leak rule)."""
    if not place_ids:
        return {}
    rows = conn.execute(
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE} SELECT e.id, e.properties ->> 'category' AS category"  # noqa: S608
        " FROM entities e JOIN vis ON vis.id = e.id"
        " WHERE e.type = 'place' AND e.id = ANY(%(ids)s::uuid[])",
        _params(scope, ids=place_ids),
    ).fetchall()
    return {str(r["id"]): r["category"] for r in rows}


def get_place(
    conn: psycopg.Connection,
    scope: Scope,
    place_id: str,
    person_id: str | None = None,
    role: str | None = None,
    include_ended: bool = False,
) -> dict:
    """A place with its members. By default, the members are the current ones (section 1).

    With `person_id`, the list holds the members whose stay overlaps the stay of the person
    (plan section 4). A stay at the place is a `lives_at` or a `member_of` link.
    """
    row = _one_visible(conn, scope, place_id, "place")
    out: dict[str, Any] = {"place": _ref(row)}
    out["place"]["category"] = (row["properties"] or {}).get("category")
    out["place"]["address"] = _address_out(conn, (row["properties"] or {}).get("address"))
    if not scope.can_see("address"):
        out["place"]["address"] = None
    if scope.can_see("notes"):
        # The count holds only notes the key may read, as in get_person. A key without
        # the field group gets no count at all, so a count never leaks a hidden note.
        out["notes_count"] = _notes_count_of(conn, scope, place_id)
    if not scope.can_see("relations"):
        out["members"] = []
        return out
    d = periods.today()
    role_forms = vocabulary.match_forms(conn, "role", role) if role else None
    cols = (
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE} SELECT r.id AS rel_id, r.predicate, r.role, r.start_date,"  # noqa: S608
        f" r.end_date, ({active('r')}) AS is_current, {_ENTITY_COLS} FROM relations r"
        " JOIN entities e ON e.id = r.subject_id JOIN vis ON vis.id = e.id"
    )
    if person_id is not None:
        # The overlap (plan section 4). A missing date removes the bound of that side, so a
        # stay without dates overlaps every stay of the person at the place. The list holds
        # the overlapping links, also the ended ones. `include_ended` has no effect here.
        _one_visible(conn, scope, person_id, "person")
        # The stays of the person go into the answer too. A member flag tells only if that
        # member is there now, so without them a small model takes a current teacher for the
        # current teacher of a child who has left.
        stays = conn.execute(
            # SQL: only constants of the code go into this string.
            f"SELECT r.id AS rel_id, r.predicate, r.role, r.start_date, r.end_date, ({active('r')})"  # noqa: S608
            " AS is_current FROM relations r"
            " WHERE r.object_id = %(p)s AND r.subject_id = %(x)s"
            "   AND r.predicate IN ('lives_at', 'member_of')"
            " ORDER BY r.start_date NULLS FIRST, r.id",
            {"p": place_id, "x": person_id, "d": d},
        ).fetchall()
        out["person_stays"] = [
            {
                "link_id": str(r["rel_id"]),
                "predicate": r["predicate"],
                "role": r["role"],
                "start_date": r["start_date"].isoformat() if r["start_date"] else None,
                "end_date": r["end_date"].isoformat() if r["end_date"] else None,
                "current": r["is_current"],
            }
            for r in stays
        ]
        rows = conn.execute(
            # SQL: only constants, joined above in this function.
            f"{cols} WHERE r.object_id = %(p)s AND e.type = 'person'"  # noqa: S608
            "   AND r.predicate IN ('lives_at', 'member_of') AND r.subject_id <> %(x)s"
            "   AND (%(roles)s::text[] IS NULL"
            "        OR public.people_norm(r.role) = ANY(%(roles)s::text[]))"
            "   AND EXISTS (SELECT 1 FROM relations x WHERE x.object_id = %(p)s"
            "      AND x.subject_id = %(x)s AND x.predicate IN ('lives_at', 'member_of')"
            "      AND (r.end_date IS NULL OR x.start_date IS NULL OR r.end_date >= x.start_date)"
            "      AND (x.end_date IS NULL OR r.start_date IS NULL OR x.end_date >= r.start_date))"
            " ORDER BY r.start_date NULLS FIRST, lower(e.display_name), r.id",
            _params(scope, p=place_id, x=person_id, roles=role_forms, d=d),
        ).fetchall()
    else:
        ended = "" if include_ended else f" AND {active('r')}"
        rows = conn.execute(
            # SQL: only constants, joined above in this function.
            f"{cols} WHERE r.object_id = %(p)s AND e.type = 'person'"  # noqa: S608
            f"{ended}"
            "   AND (%(roles)s::text[] IS NULL"
            "        OR public.people_norm(r.role) = ANY(%(roles)s::text[]))"
            " ORDER BY r.end_date NULLS FIRST, lower(e.display_name), r.id",
            _params(scope, p=place_id, roles=role_forms, d=d),
        ).fetchall()
    out["members"] = [
        {
            "link_id": str(r["rel_id"]),
            "person": _ref(r),
            "role": r["role"],
            "start_date": r["start_date"].isoformat() if r["start_date"] else None,
            "end_date": r["end_date"].isoformat() if r["end_date"] else None,
            "current": r["is_current"],
        }
        for r in rows
    ]
    return out


# --- writes for the web app --------------------------------------------------------------


def _check_birthday_no_year(value: str) -> str:
    """Accept `--MM-DD` or `--MMDD`. Return `--MM-DD`."""
    text = value.strip()
    if len(text) == 6 and text.startswith("--"):
        text = f"--{text[2:4]}-{text[4:]}"
    try:
        # Year 2000 is a leap year, so 29 February is valid.
        if len(text) != 7 or not text.startswith("--"):
            raise ValueError
        dt.date(2000, int(text[2:4]), int(text[5:]))
    except ValueError:
        raise invalid("The birthday without a year must look like --MM-DD.") from None
    return text


_DIED_EXAMPLE = '{"died": "2021-03-14"}'


def died_changes(value: str) -> dict:
    """Turn `YYYY-MM-DD`, `YYYY` or `unknown` into the two stored fields.

    One form clears the other, so the store keeps a date or a year, never both. A form
    that does not fit, or a day or a year after today, gives `invalid_input`.
    """
    text = value.strip()
    today = periods.today()
    if text.lower() == "unknown":
        return {"death_date": None, "died": "unknown"}
    try:
        if len(text) == 4 and text.isascii() and text.isdigit():
            year = int(text)
            day = None
        elif len(text) == 10:
            day = dt.date.fromisoformat(text)
            year = day.year
        else:
            raise ValueError
        if year < 1:
            raise ValueError
    except ValueError:
        raise invalid(
            f"The 'died' must look like YYYY-MM-DD, YYYY or unknown. Example: {_DIED_EXAMPLE}."
        ) from None
    if year > today.year or (day is not None and day > today):
        raise invalid(
            f"The 'died' is in the future. Give a day or a year that is not after today. "
            f"Example: {_DIED_EXAMPLE}."
        )
    return {"death_date": day, "died": None if day else text}


def _check_death_order(birthday: dt.date | None, death_date: dt.date | None, died: str | None):
    """The death must not come before the birthday. A year counts as the year of the death.

    A birthday without a year has nothing to compare, so it passes.
    """
    if birthday is None:
        return
    if (death_date is not None and death_date < birthday) or (
        died is not None and died.isdigit() and int(died) < birthday.year
    ):
        raise invalid(
            f"The death is before the birthday {birthday.isoformat()}. Give a day or "
            f"year after the birthday, or change the birthday first. Example: {_DIED_EXAMPLE}."
        )


def _check_profiles(profiles: list[dict]) -> list[dict]:
    """Validate the profile links of a person (docs/plans/done/profiles-plan.md).

    Each entry is {site, url}: the site is free text in lower case, the URL is http or https,
    and an exact duplicate of site and url fails.
    """
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for p in profiles:
        site = str(p.get("site") or "").strip().lower()
        url = str(p.get("url") or "").strip()
        if not site or not url:
            raise invalid(
                "A profile needs a 'site' and a 'url'. "
                'Example: {"site": "linkedin", "url": "https://www.linkedin.com/in/x"}.'
            )
        if not url.startswith(("http://", "https://")) or len(url) > 2000:
            raise invalid(
                "The profile 'url' must start with http:// or https:// and have at most "
                "2000 characters."
            )
        if (site, url) in seen:
            raise invalid(f"The profile '{site}' is in the list two times. Keep one entry.")
        seen.add((site, url))
        out.append({"site": site, "url": url})
    return out


def _check_list_items(items: list, field: str) -> list[str]:
    """Validate a networking list (interests, likes or dislikes).

    Each item is trimmed and the spaces collapse. The case stays, so a like can be a name.
    An item that is empty after the trim fails. A duplicate, compared without case, fails.
    """
    if len(items) > 50:
        raise invalid(f"The {field} list has at most 50 items. Remove items.")
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = " ".join(str(item).split())
        if not text:
            raise invalid(f"The {field} list has an empty item. Remove the item.")
        if len(text) > 100:
            raise invalid(f"An item in {field} has more than 100 characters. Keep the item short.")
        lower = text.lower()
        if lower in seen:
            raise invalid(f"The item '{text}' is in the {field} list two times. Keep one item.")
        seen.add(lower)
        out.append(text)
    return out


def _check_location(conn: psycopg.Connection, location: dict) -> dict:
    """Validate the location of a person: the city and the country.

    The city is free text. The country takes a name or a code, as an address does, and the
    store keeps the code. The location is where the person lives or works. It is not the
    address of a household.
    """
    city = str(location.get("city") or "").strip()
    country = str(location.get("country") or "").strip()
    if not city and not country:
        raise invalid("The 'location' has no city and no country. Give one, or use 'clear'.")
    out: dict[str, Any] = {}
    if city:
        if len(city) > 100:
            raise invalid(
                "The 'city' in 'location' has more than 100 characters. Keep the city short."
            )
        out["city"] = city
    if country:
        code = country_code(conn, country)
        if not code:
            raise invalid(
                f"Unknown country '{country}' in 'location'. Give a country name or a code,"
                " for example IL."
            )
        out["country"] = code
    return out


def _check_enrichment(enrichment: dict) -> dict:
    """Validate the enrichment object (the last automatic search of a person).

    The object holds the status, the day of the search and the sources. A search that finds
    nothing is stored with the status `not_found` and no sources, so the person is not
    searched again until the search is old. Clearing the field removes a wrong result. The
    day is at most one day after the day of the store, because the bot may run in another
    time zone than the store.
    """
    status = enrichment.get("status")
    if status not in ("found", "not_found", "ambiguous"):
        raise invalid(
            f"The 'status' in 'enrichment' is '{status}'. Use one of: found, not_found, ambiguous."
        )
    checked_at = str(enrichment.get("checked_at") or "").strip()
    try:
        day = dt.date.fromisoformat(checked_at)
    except ValueError:
        raise invalid(
            "The 'checked_at' in 'enrichment' must be a date in the form YYYY-MM-DD. "
            'Example: "2026-01-15".'
        ) from None
    if day > periods.today() + dt.timedelta(days=1):
        raise invalid(
            "The 'checked_at' in 'enrichment' is more than one day after the day of the store. "
            "A search is not in the future."
        )
    sources = enrichment.get("sources") or []
    if len(sources) > 20:
        raise invalid("The 'sources' in 'enrichment' has at most 20 items. Remove sources.")
    urls: list[str] = []
    for url in sources:
        text = str(url).strip()
        if not text.startswith(("http://", "https://")) or len(text) > 2000:
            raise invalid(
                "A source in 'enrichment' must start with http:// or https:// "
                "and have at most 2000 characters."
            )
        urls.append(text)
    return {"status": status, "checked_at": day.isoformat(), "sources": urls}


def _check_labels(scope: Scope, labels: list[str] | None) -> list[str]:
    """The chosen labels of a new entity. Each one must be a label of the key.

    The list replaces the default label, so a user can file a friend under "friends" only.
    An empty list means "no choice", and then the entity gets the default label.
    """
    for label_id in labels or []:
        if label_id not in scope.label_ids:
            raise not_found()
    return list(dict.fromkeys(labels or []))


def _labels_on_change() -> StoreError:
    """The `labels` input is for a new record only."""
    return invalid(
        "The 'labels' input is for a new record only. A bot cannot change the labels of "
        "a record. A person changes them in the web app."
    )


def _add_labels(conn: psycopg.Connection, entity_id: str, label_ids: list[str]) -> None:
    for label_id in label_ids:
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)"
            " ON CONFLICT DO NOTHING",
            (entity_id, label_id),
        )


def create_person(
    conn: psycopg.Connection,
    scope: Scope,
    name: str | None = None,
    given_name: str | None = None,
    middle_name: str | None = None,
    family_name: str | None = None,
    description: str | None = None,
    gender: str | None = None,
    birthday: dt.date | None = None,
    birthday_no_year: str | None = None,
    labels: list[str] | None = None,
    vcard_uid: str | None = None,
    death_date: dt.date | None = None,
    died: str | None = None,
    profiles: list[dict] | None = None,
    interests: list[str] | None = None,
    skills: list[str] | None = None,
    likes: list[str] | None = None,
    dislikes: list[str] | None = None,
    enrichment: dict | None = None,
    location: dict | None = None,
) -> dict:
    scope.require_write()
    name = (name or "").strip() or None
    given_name = (given_name or "").strip() or None
    middle_name = (middle_name or "").strip() or None
    family_name = (family_name or "").strip() or None
    description = (description or "").strip() or None
    # A new person without a name gets the name from the parts, in the order given,
    # middle, family, when the given name or the family name is set (the plan, part B).
    # A middle name alone is no name.
    if name is None and description is None and (given_name or family_name):
        name = " ".join(p for p in (given_name, middle_name, family_name) if p)
    if not (name or description):
        raise invalid("A new person needs a name or a description.")
    if gender is not None:
        scope.require_field("gender")
        if gender not in _GENDERS:
            raise invalid("The gender must be male, female or other.")
    if birthday is not None or birthday_no_year:
        scope.require_field("birthday")
    if birthday is not None and birthday_no_year:
        raise invalid("Give a birthday or a birthday without a year, not both.")
    if death_date is not None or died:
        scope.require_field("birthday")
    if death_date is not None and died:
        raise invalid("Give one of a death date and a death year.")
    _check_death_order(birthday, death_date, died)
    props: dict[str, Any] = {}
    if birthday_no_year:
        props["birthday_no_year"] = _check_birthday_no_year(birthday_no_year)
    if died:
        props["died"] = died
    if vcard_uid:
        props["vcard_uid"] = vcard_uid
    if profiles:
        scope.require_field("properties")
        props["profiles"] = _check_profiles(profiles)
    for key, value in (
        ("interests", interests),
        ("skills", skills),
        ("likes", likes),
        ("dislikes", dislikes),
    ):
        if value:
            scope.require_field("properties")
            props[key] = _check_list_items(value, key)
    if location:
        scope.require_field("properties")
        props["location"] = _check_location(conn, location)
    if enrichment is not None:
        scope.require_field("properties")
        props["enrichment"] = _check_enrichment(enrichment)
    chosen = _check_labels(scope, labels)
    person_id = _new_entity(
        conn, scope, "create_person", "person", name, description, gender,
        birthday=birthday, properties=props, labels=chosen, death_date=death_date,
        given_name=given_name, middle_name=middle_name, family_name=family_name,
    )  # fmt: skip
    return {"person": _ref(_one_visible(conn, scope, person_id, "person"))}


_PERSON_FIELDS = {
    "name": None,
    "given_name": None,
    "middle_name": None,
    "family_name": None,
    "description": None,
    "gender": "gender",
    "birthday": "birthday",
    "birthday_no_year": "birthday",
    "death_date": "birthday",
    "died": "birthday",
    "vcard_uid": None,
    "profiles": "properties",
    "interests": "properties",
    "skills": "properties",
    "likes": "properties",
    "dislikes": "properties",
    "enrichment": "properties",
    "location": "properties",
}


def update_person(conn: psycopg.Connection, scope: Scope, person_id: str, changes: dict) -> dict:
    """Change fields of a person. A key in `changes` with `None` clears the field."""
    scope.require_write()
    unknown = set(changes) - set(_PERSON_FIELDS)
    if unknown:
        raise invalid(f"Unknown fields: {', '.join(sorted(unknown))}.")
    for key in changes:
        if _PERSON_FIELDS[key]:
            scope.require_field(_PERSON_FIELDS[key])
    if changes.get("profiles") is not None:
        changes["profiles"] = _check_profiles(changes["profiles"])
    for key in ("interests", "skills", "likes", "dislikes"):
        if changes.get(key) is not None:
            changes[key] = _check_list_items(changes[key], key)
    if changes.get("enrichment") is not None:
        changes["enrichment"] = _check_enrichment(changes["enrichment"])
    if changes.get("location") is not None:
        changes["location"] = _check_location(conn, changes["location"])
    row = _one_visible(conn, scope, person_id, "person")
    _refuse_forgotten(conn, person_id)
    props = dict(row["properties"] or {})
    old: dict[str, Any] = {
        "name": row["name"],
        "given_name": row["given_name"],
        "middle_name": row["middle_name"],
        "family_name": row["family_name"],
        "description": row["description"],
        "gender": row["gender"],
        "birthday": row["birthday"],
        "birthday_no_year": props.get("birthday_no_year"),
        "death_date": row["death_date"],
        "died": props.get("died"),
        "vcard_uid": props.get("vcard_uid"),
        "profiles": props.get("profiles"),
        "interests": props.get("interests"),
        "skills": props.get("skills"),
        "likes": props.get("likes"),
        "dislikes": props.get("dislikes"),
        "enrichment": props.get("enrichment"),
        "location": props.get("location"),
    }
    new = dict(old)
    for key, value in changes.items():
        if isinstance(value, str):
            value = value.strip() or None
        new[key] = value
    if not (new["name"] or new["description"]):
        raise invalid(
            "The new person has no name or description. Give the 'name' or the 'description'."
        )
    if new["gender"] is not None and new["gender"] not in _GENDERS:
        raise invalid("The gender must be male, female or other.")
    if new["birthday_no_year"]:
        new["birthday_no_year"] = _check_birthday_no_year(new["birthday_no_year"])
    if new["birthday"] and new["birthday_no_year"]:
        raise invalid("Give a birthday or a birthday without a year, not both.")
    if new["death_date"] and new["died"]:
        raise invalid("Give one of a death date and a death year.")
    # Check the final state, so a new birthday after a stored death fails too.
    _check_death_order(new["birthday"], new["death_date"], new["died"])
    diff = {k for k in changes if old[k] != new[k]}
    if not diff:
        return {"person": _ref(row), "changed": []}
    for key in ("description", "birthday_no_year", "died", "vcard_uid"):
        if new[key]:
            props[key] = new[key]
        else:
            props.pop(key, None)
    for key in ("profiles", "interests", "skills", "likes", "dislikes", "enrichment", "location"):
        if key in changes:
            if new[key]:
                props[key] = new[key]
            else:
                props.pop(key, None)
    conn.execute(
        "UPDATE entities SET display_name = %s, gender = %s, birthday = %s, death_date = %s,"
        " given_name = %s, middle_name = %s, family_name = %s, properties = %s,"
        " updated_at = now() WHERE id = %s",
        (
            new["name"],
            new["gender"],
            new["birthday"],
            new["death_date"],
            new["given_name"],
            new["middle_name"],
            new["family_name"],
            Jsonb(props),
            person_id,
        ),
    )
    for key in sorted(diff):
        if key in _SOURCE_FIELDS:
            # The delete of a value deletes its source (the GDPR plan, part 1): the items
            # the person does not keep lose their source. The items it keeps do not.
            for item in _dropped_items(key, old[key], new[key]):
                _remove_sources(conn, "entity", person_id, key, item)
    _audit(
        conn, scope, "update_person", "update", "entity", person_id,
        old={k: old[k] for k in sorted(diff)}, new={k: new[k] for k in sorted(diff)},
    )  # fmt: skip
    return {
        "person": _ref(_one_visible(conn, scope, person_id, "person")),
        "changed": sorted(diff),
    }


def set_aliases(
    conn: psycopg.Connection, scope: Scope, person_id: str, aliases: list[dict]
) -> dict:
    """Replace the nicknames and aliases of a person.

    An item that stays keeps its row. A person who uses an alias and whom the key cannot see
    stays linked to an alias that stays. A removed alias loses all its links.
    """
    scope.require_write()
    _one_visible(conn, scope, person_id, "person")
    _refuse_forgotten(conn, person_id)
    wanted: dict[tuple, dict] = {}
    for a in aliases:
        text = (a.get("name") or "").strip()
        if not text:
            continue
        kind = a.get("kind") or "alias"
        if kind not in _NAME_KINDS:
            raise invalid("The kind of a name must be nickname or alias.")
        language = store_language(conn, a.get("language"))
        used_by = list(dict.fromkeys(a.get("used_by") or []))
        if kind == "nickname" and used_by:
            raise invalid("A 'nickname' has no list of users. Use the kind 'alias'.")
        wanted[(kind, text.lower(), language)] = {
            "name": text, "kind": kind, "language": language, "used_by": used_by
        }  # fmt: skip
    users = [u for a in wanted.values() for u in a["used_by"]]
    found = _visible_entities(conn, scope, users, "person")
    if any(u not in found for u in users):
        raise not_found()

    before = _aliases(conn, scope, person_id)
    existing = conn.execute(
        "SELECT id, name, kind, language FROM names WHERE entity_id = %s", (person_id,)
    ).fetchall()
    keep: set = set()
    for row in existing:
        key = (row["kind"], row["name"].lower(), row["language"])
        if key in wanted and key not in keep:
            keep.add(key)
            name_id = row["id"]
            visible = _visible_entities(
                conn,
                scope,
                [
                    str(r["entity_id"])
                    for r in conn.execute(
                        "SELECT entity_id FROM name_users WHERE name_id = %s", (name_id,)
                    )
                ],
            )
            conn.execute(
                "DELETE FROM name_users WHERE name_id = %s AND entity_id = ANY(%s::uuid[])",
                (name_id, list(visible)),
            )
            for user in wanted[key]["used_by"]:
                conn.execute(
                    "INSERT INTO name_users (name_id, entity_id) VALUES (%s, %s)"
                    " ON CONFLICT DO NOTHING",
                    (name_id, user),
                )
            conn.execute("UPDATE names SET name = %s WHERE id = %s", (wanted[key]["name"], name_id))
        else:
            conn.execute("DELETE FROM names WHERE id = %s", (row["id"],))
    for key, a in wanted.items():
        if key in keep:
            continue
        row = conn.execute(
            "INSERT INTO names (entity_id, name, language, kind) VALUES (%s, %s, %s, %s)"
            " RETURNING id",
            (person_id, a["name"], a["language"], a["kind"]),
        ).fetchone()
        assert row is not None
        for user in a["used_by"]:
            conn.execute(
                "INSERT INTO name_users (name_id, entity_id) VALUES (%s, %s)", (row["id"], user)
            )
    after = _aliases(conn, scope, person_id)
    if before != after:
        conn.execute("UPDATE entities SET updated_at = now() WHERE id = %s", (person_id,))
        _audit(
            conn, scope, "set_aliases", "update", "entity", person_id,
            old={"aliases": before}, new={"aliases": after},
        )  # fmt: skip
    return {"aliases": after}


def set_channels(
    conn: psycopg.Connection,
    scope: Scope,
    person_id: str,
    channels: list[dict],
    normalize: bool = True,
) -> dict:
    """Replace the channels of a person. At most one channel is preferred.

    The phone and whatsapp numbers go to the normal form on the way in. An import of a
    number the store cannot complete keeps the number as it is, so it calls with
    `normalize` set to False (plan section 4).
    """
    scope.require_write()
    scope.require_field("channels")
    _one_visible(conn, scope, person_id, "person")
    _refuse_forgotten(conn, person_id)
    wanted: dict[tuple, dict] = {}
    for c in channels:
        kind, value = c.get("kind"), (c.get("value") or "").strip()
        if not value:
            continue
        if kind not in _CHANNEL_KINDS:
            raise invalid(f"The kind of a channel must be one of {', '.join(_CHANNEL_KINDS)}.")
        if kind == "mail" and ("@" not in value or " " in value):
            raise invalid(
                "The 'value' is not a mail address. Give a mail address for the kind 'mail'."
            )
        if kind in _PHONE_KINDS and normalize:
            # The store keeps the number in the normal form, so the answers show it (plan 4).
            value = normalize_phone(conn, person_id, value)
        key = _channel_key(kind, value)
        if key in wanted:
            wanted[key]["preferred"] = wanted[key]["preferred"] or bool(c.get("preferred"))
        else:
            wanted[key] = {"kind": kind, "value": value, "preferred": bool(c.get("preferred"))}
    if sum(1 for c in wanted.values() if c["preferred"]) > 1:
        raise invalid("Only one channel can be preferred. Remove 'preferred' from one channel.")

    def current() -> list[dict]:
        rows = conn.execute(
            "SELECT kind, value, preferred FROM channels WHERE entity_id = %s"
            " ORDER BY preferred DESC, kind, value",
            (person_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    before = current()
    # The source of a number is shared by the kinds (one source row for each number):
    # removing the whatsapp leaves the source, as long as the phone with the same number
    # stays. The source goes only when no channel keeps the number after the change.
    kept = {c["value"] for c in wanted.values()}
    gone = {c["value"] for c in before if c["value"] not in kept}
    for value in sorted(gone):
        _remove_sources(conn, "entity", person_id, "channels", value)
    conn.execute("DELETE FROM channels WHERE entity_id = %s", (person_id,))
    for c in wanted.values():
        conn.execute(
            "INSERT INTO channels (entity_id, kind, value, preferred) VALUES (%s, %s, %s, %s)",
            (person_id, c["kind"], c["value"], c["preferred"]),
        )
    after = current()
    if before != after:
        conn.execute("UPDATE entities SET updated_at = now() WHERE id = %s", (person_id,))
        _audit(
            conn, scope, "set_channels", "update", "entity", person_id,
            old={"channels": before}, new={"channels": after},
        )  # fmt: skip
    return {"channels": after}


# --- set_person (MCP) --------------------------------------------------------------------

_CLEARABLE = (
    "name", "given_name", "middle_name", "family_name", "description", "gender", "birthday",
    "died", "preferred_channel", "interests", "skills", "likes", "dislikes", "enrichment",
    "location",
)  # fmt: skip


def _birthday_out(row: Row) -> str | None:
    """The birthday as `YYYY-MM-DD`, or as `--MM-DD` if the year is not known."""
    if row["birthday"]:
        return row["birthday"].isoformat()
    return (row["properties"] or {}).get("birthday_no_year")


def _died_out(row: Row) -> str | None:
    """The death as `YYYY-MM-DD`, `YYYY` or `unknown`. None if the person did not die."""
    if row["death_date"]:
        return row["death_date"].isoformat()
    return (row["properties"] or {}).get("died")


def _changed_name(key: str) -> str:
    """The name of a changed field in the answer of `set_person`."""
    return {"birthday_no_year": "birthday", "death_date": "died"}.get(key, key)


def _birthday_changes(value: str) -> dict:
    """Turn `YYYY-MM-DD` or `--MM-DD` into the two stored fields. One form clears the other."""
    text = value.strip()
    if text.startswith("--"):
        return {"birthday": None, "birthday_no_year": _check_birthday_no_year(text)}
    try:
        if len(text) != 10:
            raise ValueError
        day = dt.date.fromisoformat(text)
    except ValueError:
        raise invalid("The birthday must look like YYYY-MM-DD or --MM-DD.") from None
    return {"birthday": day, "birthday_no_year": None}


def _channels_of(conn: psycopg.Connection, person_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT kind, value, preferred FROM channels WHERE entity_id = %s"
        " ORDER BY preferred DESC, kind, value",
        (person_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _merged_names(
    conn: psycopg.Connection, current: list[dict], add: list[dict], remove: list[dict]
) -> list[dict]:
    """The full list of names for `set_aliases`, after the adds and removes of one call."""
    # `used_by` holds only visible people. set_aliases keeps the hidden users of a kept alias.
    items = [{**a, "used_by": [u["id"] for u in a["used_by"]]} for a in current]

    def matches(item: dict, rule: dict) -> bool:
        if item["name"].lower() != rule["name"]:
            return False
        if rule["kind"] and item["kind"] != rule["kind"]:
            return False
        return not rule["language"] or item["language"] == rule["language"]

    rules = []
    for r in remove:
        text = (r.get("name") or "").strip().lower()
        if not text:
            raise invalid("A name in 'remove_names' is empty. Give a name for each entry.")
        language = store_language(conn, r.get("language"))
        rules.append({"name": text, "kind": r.get("kind"), "language": language})
    items = [i for i in items if not any(matches(i, rule) for rule in rules)]

    for a in add:
        text = (a.get("name") or "").strip()
        if not text:
            raise invalid("A name in 'add_names' is empty. Give a name for each entry.")
        used_by = list(dict.fromkeys(a.get("used_by") or []))
        kind = a.get("kind") or ("alias" if used_by else "nickname")
        language = store_language(conn, a.get("language"))
        new = {"name": text, "kind": kind, "language": language, "used_by": used_by}
        if any(matches(new, rule) for rule in rules):
            raise invalid(
                f"The name '{text}' is in 'add_names' and in 'remove_names'. Put it in one list."
            )
        wanted = (kind, text.lower(), language)
        same = next(
            (i for i in items if (i["kind"], i["name"].lower(), i["language"]) == wanted), None
        )
        if same is None:
            items.append(new)
        else:
            # An alias that exists gets the new users. Its spelling stays.
            same["used_by"] = list(dict.fromkeys(same["used_by"] + used_by))
    return items


def _merged_channels(
    conn: psycopg.Connection,
    person_id: str,
    current: list[dict],
    add: list[dict],
    remove: list[dict],
    clear_preferred: bool,
) -> list[dict]:
    """The full list of channels for `set_channels`, after the changes of one call.

    A remove in the local form is completed with the country of the household, as a
    write is, so it finds the stored normal form. A number the store cannot complete
    keeps its form, and a remove of that number changes nothing.
    """

    def key(c: dict) -> tuple:
        return _channel_key(c.get("kind"), c.get("value"))

    def completed_key(c: dict) -> tuple:
        kind, value = c.get("kind"), (c.get("value") or "").strip()
        if kind in _PHONE_KINDS:
            text = _strip_phone_separators(value)
            if text.startswith("0") and not text.startswith("00"):
                code = _household_phonecode(conn, person_id)
                if code:
                    return (kind, ("+" + code + text[1:]).lower())
        return _channel_key(kind, value)

    removed = {completed_key(c) for c in remove}
    if any(completed_key(c) in removed for c in add):
        raise invalid(
            "A channel is in 'add_channels' and in 'remove_channels'. Put it in one list."
        )
    if sum(1 for c in add if c.get("preferred")) > 1:
        raise invalid("Only one channel can be preferred. Remove 'preferred' from one channel.")
    if clear_preferred and any(c.get("preferred") for c in add):
        raise invalid(
            "The call clears the preferred channel and sets one. "
            "Remove 'preferred_channel' from 'clear'."
        )
    items = [dict(c) for c in current if key(c) not in removed]
    if clear_preferred or any(c.get("preferred") for c in add):
        for c in items:
            c["preferred"] = False
    for c in add:
        if not (c.get("value") or "").strip():
            raise invalid("A value in 'add_channels' is empty. Give a value for each entry.")
        same = next((i for i in items if key(i) == key(c)), None)
        if same is None:
            same = {"kind": c.get("kind"), "value": c["value"].strip(), "preferred": False}
            items.append(same)
        # An add without `preferred` does not take the flag away from a channel.
        if c.get("preferred"):
            same["preferred"] = True
    return items


def set_person(
    conn: psycopg.Connection,
    scope: Scope,
    person_id: str | None = None,
    name: str | None = None,
    given_name: str | None = None,
    middle_name: str | None = None,
    family_name: str | None = None,
    description: str | None = None,
    gender: str | None = None,
    birthday: str | None = None,
    clear: list[str] | None = None,
    add_names: list[dict] | None = None,
    remove_names: list[dict] | None = None,
    add_channels: list[dict] | None = None,
    remove_channels: list[dict] | None = None,
    force_new: bool = False,
    profiles: list[dict] | None = None,
    interests: list[str] | None = None,
    skills: list[str] | None = None,
    likes: list[str] | None = None,
    dislikes: list[str] | None = None,
    enrichment: dict | None = None,
    location: dict | None = None,
    labels: list[str] | None = None,
    died: str | None = None,
    contacted_on: str | None = None,
    source: dict | None = None,
) -> dict:
    """Make a person or change one, for the MCP tool `set_person` (docs/mcp-tools.md).

    It reuses the functions of the web app, so the checks and the audit rows are the same.
    A field that the call leaves out stays. `clear` empties a field. The add and remove lists
    change one name or channel, so the bot does not send the full list. `labels` gives the
    labels of a new person; it works only when the call makes a new record. `source` gives
    the source of the values of the call (the GDPR plan, part 1). `contacted_on` is the day
    of the last contact (the GDPR plan, part 4); the store keeps the latest date only.
    """
    scope.require_write()
    src = _check_source(conn, source)
    # A bot gives labels only for a new record. A name the key does not hold gives
    # not_found, and a change of a record gives invalid_input.
    label_ids = _resolve_labels(conn, scope, labels) if labels else None
    if label_ids is not None and person_id is not None:
        raise _labels_on_change()
    if src is not None:
        # With a policy that needs a purpose, a web source without a purpose fails (the
        # GDPR plan, part 2). The policy of the labels of the person of the call applies:
        # the labels it has, or the labels a new person of the call gets.
        if person_id:
            check_source_purpose(conn, scope, source, person_ids=_person_ids(conn, [person_id]))
        else:
            check_source_purpose(
                conn,
                scope,
                source,
                new_label_ids=label_ids
                or ([scope.default_label_id] if scope.default_label_id else None),
            )
    clear = list(dict.fromkeys(clear or []))
    unknown = set(clear) - set(_CLEARABLE)
    if unknown:
        raise invalid(f"Unknown fields in clear: {', '.join(sorted(unknown))}.")
    given = {
        k: v
        for k, v in (
            ("name", name), ("given_name", given_name), ("middle_name", middle_name),
            ("family_name", family_name), ("description", description), ("gender", gender),
            ("birthday", birthday), ("died", died),
        )
        if v is not None
    }  # fmt: skip
    # A new person without a name gets the name from the parts, in the order given, middle,
    # family, when the given name or the family name is set (the plan, part B). An existing
    # person keeps its name; the parts do not write it on an update.
    if person_id is None and (
        "name" not in given
        and "description" not in given
        and (given.get("given_name") or given.get("family_name"))
    ):
        given["name"] = " ".join(
            p
            for p in (given.get("given_name"), given.get("middle_name"), given.get("family_name"))
            if p
        )
    for k, v in given.items():
        if not v.strip():
            raise invalid(f"The '{k}' is empty. Use the 'clear' list to empty the field.")
    # A list that is empty after the call is a clear, like profiles. A left-out field stays.
    networking: dict[str, Any] = {
        "interests": interests, "skills": skills, "likes": likes, "dislikes": dislikes,
        "enrichment": enrichment, "location": location,
    }  # fmt: skip
    both = set(given) & set(clear)
    for k, v in networking.items():
        if k in clear and v:
            both.add(k)
    if both:
        fields = " and ".join(f"'{k}'" for k in sorted(both))
        raise invalid(
            f"The field {fields} has a value and is in 'clear'. Remove it from 'clear' or empty it."
        )
    if "gender" in given or "gender" in clear:
        scope.require_field("gender")
    # The field group `birthday` covers the death, as decision 8 of the birthday plan says.
    if {"birthday", "died"} & (set(given) | set(clear)):
        scope.require_field("birthday")
    if add_channels or remove_channels or "preferred_channel" in clear:
        scope.require_field("channels")
    for k, v in networking.items():
        if v is not None or k in clear:
            scope.require_field("properties")
    contact_day: dt.date | None = None
    if contacted_on is not None:
        # The day shows in the field group properties of get_person, as last_contact.
        scope.require_field("properties")
        try:
            contact_day = dt.date.fromisoformat(contacted_on.strip())
        except ValueError:
            raise invalid("The 'contacted_on' must look like YYYY-MM-DD.") from None
        if contact_day > periods.today():
            raise invalid("The 'contacted_on' is in the future. Give the day of the contact.")

    changes: dict[str, Any] = {
        k: given.get(k)
        for k in ("name", "given_name", "middle_name", "family_name", "description", "gender")
        if k in given or k in clear
    }
    if "birthday" in given:
        changes.update(_birthday_changes(given["birthday"]))
    elif "birthday" in clear:
        changes.update({"birthday": None, "birthday_no_year": None})
    if "died" in given:
        changes.update(died_changes(given["died"]))
    elif "died" in clear:
        changes.update({"death_date": None, "died": None})
    if profiles is not None:
        # An empty list clears the stored profiles. A left-out field stays.
        changes["profiles"] = profiles or None
    for k in ("interests", "skills", "likes", "dislikes"):
        if k in clear:
            changes[k] = None
        elif networking[k] is not None:
            # An empty list is a clear, like profiles.
            changes[k] = networking[k] or None
    if "enrichment" in clear:
        changes["enrichment"] = None
    elif enrichment is not None:
        # The object is checked as is, so an empty object fails like a wrong status.
        changes["enrichment"] = enrichment
    if "location" in clear:
        changes["location"] = None
    elif location is not None:
        # An empty object is a clear, like an empty list.
        changes["location"] = location or None

    changed: set[str] = set()
    created = person_id is None
    if person_id is None:
        if changes.get("name") and not force_new:
            if label_ids is not None and _same_person_ids(conn, scope, changes["name"]):
                # The name guard finds a record that exists, so it counts as a change.
                raise _labels_on_change()
            _refuse_same_name(conn, scope, changes["name"])
        person_id = create_person(
            conn, scope, name=changes.get("name"),
            given_name=changes.get("given_name"), middle_name=changes.get("middle_name"),
            family_name=changes.get("family_name"), description=changes.get("description"),
            gender=changes.get("gender"), birthday=changes.get("birthday"),
            birthday_no_year=changes.get("birthday_no_year"),
            death_date=changes.get("death_date"), died=changes.get("died"),
            profiles=changes.get("profiles"),
            interests=changes.get("interests"), likes=changes.get("likes"),
            dislikes=changes.get("dislikes"), enrichment=changes.get("enrichment"),
            skills=changes.get("skills"), location=changes.get("location"),
            labels=label_ids,
        )["person"]["id"]  # fmt: skip
        changed |= {_changed_name(k) for k, v in changes.items() if v}
        # A new person has nothing to remove or clear.
        remove_names, remove_channels, clear = [], [], []
        if src is not None:
            for field, item in _person_source_entries(changes):
                _record_source(conn, scope, "set_person", "entity", person_id, field, item, src)
    else:
        # Check the person first, so a hidden ID gives not_found for every kind of call.
        _one_visible(conn, scope, person_id, "person")
        if changes:
            old_props = dict(
                conn.execute(
                    "SELECT properties FROM entities WHERE id = %s", (person_id,)
                ).fetchone()["properties"]
                or {}
            )
            out = update_person(conn, scope, person_id, changes)
            changed |= {_changed_name(k) for k in out["changed"]}
            if src is not None:
                # The new values of the call get the source. A value the person already
                # has keeps its own source (part 1 of the GDPR plan).
                for field, item in _new_value_pairs(
                    old_props, {k: changes[k] for k in out["changed"]}
                ):
                    _record_source(conn, scope, "set_person", "entity", person_id, field, item, src)

    # After the branches, person_id is the ID of an existing person, for the calls below.
    assert person_id is not None

    if contact_day is not None:
        # The day of the last contact (the GDPR plan, part 4). The store keeps the latest
        # date only, so a call with an older date moves the day not.
        old_contact = conn.execute(
            "SELECT contacted_on FROM entities WHERE id = %s", (person_id,)
        ).fetchone()["contacted_on"]
        if contact_day > (old_contact or dt.date.min):
            conn.execute(
                "UPDATE entities SET contacted_on = %s WHERE id = %s", (contact_day, person_id)
            )
            _audit(
                conn,
                scope,
                "set_person",
                "update",
                "entity",
                person_id,
                old={"contacted_on": old_contact.isoformat() if old_contact else None},
                new={"contacted_on": contact_day.isoformat()},
            )
            changed.add("contacted_on")

    if add_names or remove_names:
        before = _aliases(conn, scope, person_id)
        wanted = _merged_names(conn, before, add_names or [], remove_names or [])
        if set_aliases(conn, scope, person_id, wanted)["aliases"] != before:
            changed.add("names")
    if add_channels or remove_channels or "preferred_channel" in clear:
        before = _channels_of(conn, person_id)
        wanted = _merged_channels(
            conn,
            person_id,
            before,
            add_channels or [],
            remove_channels or [],
            "preferred_channel" in clear,
        )
        result = set_channels(conn, scope, person_id, wanted)
        if result["channels"] != before:
            changed.add("channels")
        if src is not None:
            # The new channels get the source. The list is the stored form, so a phone
            # number is the normal form, as the stored value.
            #
            # The source is keyed by the number (the item), not the kind: one source row
            # for each number, shared by the kinds. A second kind with the same number
            # keeps the first source, as _record_source finds it by the pair (field, item).
            before_keys = {_channel_key(c["kind"], c["value"]) for c in before}
            for c in result["channels"]:
                if _channel_key(c["kind"], c["value"]) not in before_keys:
                    _record_source(
                        conn, scope, "set_person", "entity", person_id, "channels", c["value"], src
                    )

    full = get_person(conn, scope, person_id, ["channels"])
    # The properties are in the answer when the key holds the field group, as in get_person.
    person = dict(full["person"])
    if "channels" in full:
        person["channels"] = full["channels"]
    return {"created": created, "person": person, "changed": sorted(changed)}


def _same_person_ids(conn: psycopg.Connection, scope: Scope, name: str) -> list[str]:
    """The IDs of the visible people with the name. Only visible people count, so the
    answer leaks nothing about hidden people."""
    rows = conn.execute(
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE} SELECT e.id FROM entities e JOIN vis ON vis.id = e.id"  # noqa: S608
        " WHERE e.type = 'person'"
        "   AND public.people_norm(e.display_name) = public.people_norm(%(n)s)"
        " ORDER BY e.created_at",
        _params(scope, n=name.strip()),
    ).fetchall()
    return [str(r["id"]) for r in rows]


def _refuse_same_name(conn: psycopg.Connection, scope: Scope, name: str) -> None:
    """Stop a double: a repeated call must not make a second person with the same name."""
    found = _same_person_ids(conn, scope, name)
    if found:
        raise invalid(
            f"The store has a person with this name: {', '.join(found)}. Give that 'person_id' "
            "to change the person. Use 'force_new' to make a second person."
        )


def set_labels(conn: psycopg.Connection, scope: Scope, entity_id: str, labels: list[str]) -> dict:
    """Set the labels of an entity that the key holds. The labels of other keys stay."""
    scope.require_write()
    _one_visible(conn, scope, entity_id)
    _refuse_forgotten(conn, entity_id)
    wanted = list(dict.fromkeys(labels))
    for label_id in wanted:
        if label_id not in scope.label_ids:
            raise not_found()
    if not wanted:
        raise invalid("An entity needs at least one label, or the key cannot see it.")
    before = entity_labels(conn, scope, entity_id)
    conn.execute(
        "DELETE FROM entity_labels WHERE entity_id = %s AND label_id = ANY(%s::uuid[])",
        (entity_id, list(scope.label_ids)),
    )
    _add_labels(conn, entity_id, wanted)
    after = entity_labels(conn, scope, entity_id)
    if before != after:
        _audit(
            conn, scope, "set_labels", "update", "entity", entity_id,
            old={"labels": [x["name"] for x in before]},
            new={"labels": [x["name"] for x in after]},
        )  # fmt: skip
    return {"labels": after}


def _clean_address(address: dict | None) -> dict:
    return {
        k: (address or {}).get(k, "").strip()
        for k in _ADDRESS_PARTS
        if (address or {}).get(k, "").strip()
    }


# The country list changes only with a migration, and the server applies migrations before it
# serves. So one copy for each process is enough.
_COUNTRIES: list[dict] | None = None


def list_countries(conn: psycopg.Connection) -> list[dict]:
    """All countries as {code, name}, sorted by name. See docs/data-model.md, "Countries"."""
    global _COUNTRIES
    if _COUNTRIES is None:
        rows = conn.execute("SELECT iso2, name FROM countries ORDER BY name").fetchall()
        _COUNTRIES = [{"code": r["iso2"], "name": r["name"]} for r in rows]
    return _COUNTRIES


def country_code(conn: psycopg.Connection, value: str) -> str | None:
    """The ISO code for a code or a name in a known language, or None."""
    row = conn.execute("SELECT public.country_code(%s) AS code", (value,)).fetchone()
    return row["code"]


_LANGUAGES: list[dict] | None = None


def list_languages(conn: psycopg.Connection) -> list[dict]:
    """All languages as {code, name, native}, sorted by name. See "Languages" in data-model.md."""
    global _LANGUAGES
    if _LANGUAGES is None:
        rows = conn.execute("SELECT code, name, native FROM languages ORDER BY name").fetchall()
        _LANGUAGES = [{"code": r["code"], "name": r["name"], "native": r["native"]} for r in rows]
    return _LANGUAGES


def language_code(conn: psycopg.Connection, value: str) -> str | None:
    """The code for a language code or a language name, or None."""
    row = conn.execute("SELECT public.language_code(%s) AS code", (value,)).fetchone()
    return row["code"]


def store_language(conn: psycopg.Connection, value: str | None) -> str | None:
    """The code to store for the language of a name. Empty gives None. Refuse an unknown value."""
    text = (value or "").strip()
    if not text:
        return None
    code = language_code(conn, text)
    if code:
        return code
    # The resolver gave no match. Tell the caller which of three cases it is.
    example = '{"language": "he"}'
    matches = [
        r["name"]
        for r in conn.execute(
            "SELECT name FROM languages WHERE public.language_norm(%s) = ANY (names)"
            " OR code = lower(btrim(%s)) OR iso3 = lower(btrim(%s)) ORDER BY name",
            (text, text, text),
        )
    ]
    if matches:
        raise invalid(
            f"The 'language' '{text}' is the name or the code of more than one language: "
            f"{', '.join(matches)}. "
            f"Use one language code. Example: {example}."
        )
    if country_code(conn, text):
        raise invalid(
            f"The 'language' '{text}' is a country, not a language. Use the code of a language."
            f" Example: {example} for Hebrew."
        )
    raise invalid(
        f"The 'language' '{text}' is not a known language."
        f" Use a language code such as 'he', 'nl' or 'en', or the name of the language."
        f" Example: {example}."
    )


def _store_country(conn: psycopg.Connection, addr: dict, keep: str | None = None) -> dict:
    """Replace the country of a clean address with its code. Refuse an unknown country.

    `keep` is the country that the store has now. It stays also when it is not a known
    country, so a change of the name or the street does not fail on an old value.
    """
    value = addr.get("country")
    if not value:
        return addr
    code = country_code(conn, value)
    if code:
        return {**addr, "country": code}
    if value == keep:
        return addr
    raise invalid(f"Unknown country '{value}'. Give a country name or a code such as NL.")


def _address_out(conn: psycopg.Connection, addr: dict | None) -> dict | None:
    """An address as the tools and the web app show it: with the name of the country."""
    if not addr or not addr.get("country"):
        return addr
    names = {c["code"]: c["name"] for c in list_countries(conn)}
    return {**addr, "country_name": names.get(addr["country"])}


def create_household(
    conn: psycopg.Connection,
    scope: Scope,
    name: str | None = None,
    address: dict | None = None,
    labels: list[str] | None = None,
) -> dict:
    scope.require_write()
    scope.require_field("address")
    addr = _store_country(conn, _clean_address(address))
    name = (name or "").strip() or ", ".join(x for x in (addr.get("street"), addr.get("city")) if x)
    if not name:
        raise invalid("A household needs a name or an address.")
    chosen = _check_labels(scope, labels)
    place_id = _new_entity(
        conn, scope, "create_household", "place", name,
        properties={"category": "household", **({"address": addr} if addr else {})},
        labels=chosen,
    )  # fmt: skip
    return get_place(conn, scope, place_id)


def update_household(
    conn: psycopg.Connection,
    scope: Scope,
    place_id: str,
    name: str | None = None,
    address: dict | None = None,
) -> dict:
    scope.require_write()
    scope.require_field("address")
    row = _one_visible(conn, scope, place_id, "place")
    props = dict(row["properties"] or {})
    old = {"name": row["name"], "address": props.get("address")}
    new_name = (name or "").strip() or row["name"]
    addr = _store_country(
        conn, _clean_address(address), (props.get("address") or {}).get("country")
    )
    if addr:
        props["address"] = addr
    else:
        props.pop("address", None)
    new = {"name": new_name, "address": props.get("address")}
    if old != new:
        conn.execute(
            "UPDATE entities SET display_name = %s, properties = %s, updated_at = now()"
            " WHERE id = %s",
            (new_name, Jsonb(props), place_id),
        )
        _audit(
            conn, scope, "update_household", "update", "entity", place_id, old=old, new=new
        )  # fmt: skip
    return get_place(conn, scope, place_id)


def list_categories(conn: psycopg.Connection) -> list[str]:
    """All categories as words, sorted by the sort order of the terms.

    The list is the active terms of the scheme `place_category` (the plan, section 8). The
    list changes without a migration: the admin adds a term on the Vocabulary page. So each
    call reads the scheme, and no process keeps an old copy.
    """
    rows = conn.execute(
        "SELECT t.code FROM vocabulary_terms t"
        " JOIN vocabulary_schemes s ON s.id = t.scheme_id AND s.code = 'place_category'"
        " WHERE t.is_active ORDER BY t.sort_order, t.code"
    ).fetchall()
    return [row["code"] for row in rows]


_CATEGORY_RE = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")


def add_category(conn: psycopg.Connection, scope: Scope, word: str) -> dict:
    """Add one word to the category list, as a term of the scheme `place_category`.

    A bot never adds a word: there is no MCP tool for it. The web page calls it. Each new
    word gets an audit row (target type `vocab_term`, the plan section 8).
    """
    scope.require_write()
    word = (word or "").strip().lower()
    if not _CATEGORY_RE.match(word):
        raise invalid(
            "A category is a word in lower case, of letters and numbers, with one underscore "
            "between the parts, for example 'swimming_school'."
        )
    # A word that already covers a term uses that term and adds no new one (section 8).
    existing = vocabulary.resolve(conn, "place_category", word)
    if existing is not None:
        raise invalid(f"The word '{word}' is in the list.")
    out = vocabulary.add_term(
        conn, scope, "place_category", word, preferred={"en": word}, audit=False
    )
    _audit(conn, scope, "add_category", "create", "vocab_term", str(out["id"]), new={"code": word})
    return {"category": word, "categories": list_categories(conn)}


def _check_category(conn: psycopg.Connection, category: str | None) -> str | None:
    """A category that the store resolves to a term code, or None. An unknown word fails.

    The word can be a code or a label in any language (the plan, section 5). The store
    stores the code. A household is a category, as every other place is (the tool surface
    pass of 2026-11-24, B1).
    """
    if not category:
        return None
    code = vocabulary.resolve(conn, "place_category", category)
    if code is None:
        categories = list_categories(conn)
        mid = (len(categories) + 1) // 2
        first = ", ".join(categories[:mid])
        second = ", ".join(categories[mid:])
        raise invalid(f"The 'category' is not in the list. Use one of: {first}. Or: {second}.")
    return code


def set_place(
    conn: psycopg.Connection,
    scope: Scope,
    place_id: str | None = None,
    name: str | None = None,
    category: str | None = None,
    address: dict | None = None,
    add_members: list[dict] | None = None,
    end_members: list[dict] | None = None,
    labels: list[str] | None = None,
    source: dict | None = None,
) -> dict:
    """Make a place or change one, for the MCP tool `set_place` and the web form.

    A call without `place_id` makes a place. The name defaults to the street and the city.
    On an existing place, a `category` that is left out stays, an empty one clears it and a
    word replaces it. An `address` that is given replaces the stored address, and an empty
    one clears it. `add_members` links people: with `member_of` and a role for a place,
    with `lives_at` for a household. `labels` gives the labels of a new place. `source`
    gives the source of the links of the call (the GDPR plan, part 1).
    """
    scope.require_write()
    src = _check_source(conn, source)
    # A bot gives labels only for a new place. A name that the key does not hold gives
    # not_found, and a change of a place gives invalid_input.
    label_ids = _resolve_labels(conn, scope, labels) if labels else None
    if label_ids is not None and place_id is not None:
        raise _labels_on_change()
    if address is not None:
        scope.require_field("address")
    if add_members or end_members:
        scope.require_field("relations")
    add_members = add_members or []
    end_members = end_members or []
    add_ids = [m["person_id"] for m in add_members]
    end_ids = [m["person_id"] for m in end_members]
    if len(set(add_ids)) != len(add_ids) or len(set(end_ids)) != len(end_ids):
        dup = next(i for i in add_ids + end_ids if (add_ids + end_ids).count(i) > 1)
        raise invalid(f"The person '{dup}' is in the list two times. Put the ID in one list.")
    if set(add_ids) & set(end_ids):
        both = next(iter(set(add_ids) & set(end_ids)))
        raise invalid(f"The person '{both}' is in the two lists. Put the ID in one list.")
    people = _visible_entities(conn, scope, add_ids + end_ids, "person")
    if any(i not in people for i in add_ids + end_ids):
        raise not_found()
    _refuse_forgotten(conn, *(add_ids + end_ids))
    if src is not None:
        # The people of the member_of links get the notice by the policy of their labels.
        check_source_purpose(conn, scope, source, person_ids=add_ids)

    def _as_date(value: Any, field_name: str = "date") -> dt.date | None:
        if value in (None, ""):
            return None
        if isinstance(value, str):
            try:
                return dt.date.fromisoformat(value)
            except ValueError:
                raise invalid(
                    f"The '{field_name}' is not a date. Use the form YYYY-MM-DD, "
                    "for example 2026-11-22."
                ) from None
        return value

    for member in add_members + end_members:
        member["start_date"] = _as_date(member.get("start_date"), "start_date")
        member["end_date"] = _as_date(member.get("end_date"), "end_date")

    created = place_id is None
    if created:
        category = (category or "").strip() or None
        if category:
            category = _check_category(conn, category)
        addr = _store_country(conn, _clean_address(address)) if address is not None else None
        clean_name = (name or "").strip() or (
            ", ".join(x for x in ((addr or {}).get("street"), (addr or {}).get("city")) if x)
            if addr
            else ""
        )
        if not clean_name:
            raise invalid("The new place has no name or address. Give the 'name' or the 'address'.")
        if label_ids is not None:
            if _same_place_ids(conn, scope, clean_name, category):
                # The name guard finds a place that exists, so it counts as a change.
                raise _labels_on_change()
        else:
            _refuse_same_place(conn, scope, clean_name, category)
        props: dict[str, Any] = {}
        if category:
            props["category"] = category
        if addr:
            props["address"] = addr
        place_id = _new_entity(
            conn, scope, "set_place", "place", clean_name, properties=props or None,
            labels=label_ids,
        )  # fmt: skip
    else:
        row = _one_visible(conn, scope, place_id, "place")
        props = dict(row["properties"] or {})
        old = {
            "name": row["name"],
            "category": props.get("category"),
            "address": props.get("address"),
        }
        new_name = (name or "").strip() or row["name"]
        if category is not None:
            category = (category or "").strip() or None
            if category:
                category = _check_category(conn, category)
            if category:
                props["category"] = category
            else:
                props.pop("category", None)
        if address is not None:
            addr = _store_country(
                conn, _clean_address(address), (props.get("address") or {}).get("country")
            )
            if addr:
                props["address"] = addr
            else:
                props.pop("address", None)
        new = {"name": new_name, "category": props.get("category"), "address": props.get("address")}
        if old != new:
            conn.execute(
                "UPDATE entities SET display_name = %s, properties = %s, updated_at = now()"
                " WHERE id = %s",
                (new_name, Jsonb(props), place_id),
            )
            diff = {k for k in old if old[k] != new[k]}
            _audit(
                conn, scope, "set_place", "update", "entity", place_id,
                old={k: old[k] for k in sorted(diff)}, new={k: new[k] for k in sorted(diff)},
            )  # fmt: skip

    added, ended = [], []
    # A household links its people with `lives_at`, every other place with `member_of`
    # (the tool surface pass of 2026-11-24, B1). The category of the answer decides, so
    # a call that changes the category to `household` links its members with `lives_at`.
    pred = "lives_at" if props.get("category") == "household" else "member_of"
    for member in end_members:
        link = conn.execute(
            "SELECT id FROM relations WHERE predicate = %s AND subject_id = %s"
            " AND object_id = %s AND end_date IS NULL",
            (pred, member["person_id"], place_id),
        ).fetchone()
        if link is None:
            raise invalid(
                f"The person '{member['person_id']}' has no open link to this place. "
                "Give 'end_members' only to a current member."
            )
        end_relation(conn, scope, str(link["id"]), member.get("end_date"))
        ended.append(_ref(people[member["person_id"]]))
    for member in add_members:
        link = conn.execute(
            "SELECT * FROM relations WHERE predicate = %s AND subject_id = %s"
            " AND object_id = %s AND end_date IS NULL",
            (pred, member["person_id"], place_id),
        ).fetchone()
        past = member.get("end_date") is not None
        if link is not None and member.get("start_date") is None and not past:
            # The person is already a member. A call without a start date changes nothing.
            continue
        if link is None and member.get("start_date"):
            # add_relation would return an existing link with the same start date, also an
            # ended one. Then the person would stay outside, but the answer would list them.
            same_start = conn.execute(
                "SELECT 1 FROM relations WHERE predicate = %s AND subject_id = %s"
                " AND object_id = %s AND start_date = %s",
                (pred, member["person_id"], place_id, member["start_date"]),
            ).fetchone()
            if same_start:
                raise invalid(
                    f"The person '{member['person_id']}' has an ended link to this place with "
                    "the same 'start_date'. Give a new 'start_date'."
                )
        if past:
            # A past link is a new link with an end date. The open link of the same person
            # stays as it is, so a call that would change or end it is refused. The rest of
            # the refusals, also an overlap with the open link, come from add_relation.
            # A household link has no role.
            if link is not None and (
                member.get("start_date") is None or member["start_date"] == link["start_date"]
            ):
                raise invalid(
                    f"The person '{member['person_id']}' has an open link to this place. "
                    "A past link cannot change it or end it. End the open link first."
                )
            add_relation(
                conn, scope, member["person_id"], pred, place_id,
                role=None if pred == "lives_at" else member.get("role"),
                start_date=member.get("start_date"), end_date=member["end_date"],
                source=src,
            )  # fmt: skip
            added.append(_ref(people[member["person_id"]]))
            continue
        # With an open link, the guard in add_relation decides: it updates the link,
        # or it refuses the call. A household link has no role.
        before = link
        add_relation(
            conn, scope, member["person_id"], pred, place_id,
            role=None if pred == "lives_at" else member.get("role"),
            start_date=member.get("start_date"),
            source=src,
        )  # fmt: skip
        if link is None:
            added.append(_ref(people[member["person_id"]]))
            continue
        after = conn.execute("SELECT * FROM relations WHERE id = %s", (link["id"],)).fetchone()
        # The person goes in the added list when the call changed the link.
        if after != before:
            added.append(_ref(people[member["person_id"]]))

    place = get_place(conn, scope, place_id, include_ended=True)
    return {
        "created": created,
        "place": {
            "id": place_id,
            "name": place["place"]["name"],
            "category": place["place"]["category"],
            "address": place["place"]["address"],
        },
        "members": [
            {k: m[k] for k in ("link_id", "person", "role", "start_date", "end_date", "current")}
            for m in place["members"]
        ],
        "added": added,
        "ended": ended,
    }


def _same_place_ids(
    conn: psycopg.Connection, scope: Scope, name: str, category: str | None
) -> list[str]:
    """The IDs of the visible places with the name and category. Only visible places
    count, so the answer leaks nothing about hidden places."""
    rows = conn.execute(
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE} SELECT e.id FROM entities e JOIN vis ON vis.id = e.id"  # noqa: S608
        " WHERE e.type = 'place'"
        "   AND public.people_norm(e.display_name) = public.people_norm(%(n)s)"
        "   AND (e.properties ->> 'category') IS NOT DISTINCT FROM %(c)s"
        " ORDER BY e.created_at",
        _params(scope, n=name, c=category),
    ).fetchall()
    return [str(r["id"]) for r in rows]


def _refuse_same_place(
    conn: psycopg.Connection, scope: Scope, name: str, category: str | None
) -> None:
    """Stop a double: a repeated call must not make a second place with the same name.

    Two places with the same name are allowed if their category differs.
    """
    found = _same_place_ids(conn, scope, name, category)
    if found:
        raise invalid(
            f"The store has a place with this name and category: {', '.join(found)}. "
            "Give that 'place_id' to change it."
        )


def find_place(
    conn: psycopg.Connection,
    scope: Scope,
    query: str | None = None,
    category: str | None = None,
    limit: int = 10,
    log_miss: bool = False,
) -> list[dict]:
    """Find visible places by name (fuzzy) and category. `log_miss` writes the miss log."""
    query = query.strip() if query else None
    if category is not None:
        category = category.strip() or None
        if category:
            category = _check_category(conn, category)
    if query:
        cte = (
            # SQL: only constants of the code go into this string.
            f", {search.QUERY_CTE}, cand AS ("  # noqa: S608
            " SELECT e.id, "
            f" {search.name_score('public.people_norm(e.display_name)')} AS score"
            " FROM entities e JOIN vis ON vis.id = e.id, q"
            " WHERE e.type = 'place' AND e.display_name IS NOT NULL"
            ")"
        )
        sql = (
            # SQL: only constants, joined above in this function.
            f"WITH {VISIBLE_CTE}{cte} SELECT e.id, e.display_name, e.properties, cand.score"  # noqa: S608
            " FROM cand JOIN entities e ON e.id = cand.id"
            " WHERE cand.score > 0"
            " AND (%(cat)s::text IS NULL OR e.properties ->> 'category' = %(cat)s)"
            " ORDER BY cand.score DESC, lower(e.display_name) NULLS LAST, e.id"
            " LIMIT %(limit)s"
        )
    else:
        sql = (
            # SQL: only constants of the code go into this string.
            f"WITH {VISIBLE_CTE} SELECT e.id, e.display_name, e.properties, NULL::real AS score"  # noqa: S608
            " FROM entities e JOIN vis ON vis.id = e.id"
            " WHERE e.type = 'place'"
            " AND (%(cat)s::text IS NULL OR e.properties ->> 'category' = %(cat)s)"
            " ORDER BY lower(e.display_name) NULLS LAST, e.id"
            " LIMIT %(limit)s"
        )
    rows = conn.execute(sql, _params(scope, q=query, cat=category, limit=limit)).fetchall()
    if not rows and log_miss and query:
        filters = {"category": category} if category else {}
        search.log_miss(conn, scope, "find_place", query, filters)
    show = scope.can_see("address")
    out = []
    for r in rows:
        props = r["properties"] or {}
        item: dict[str, Any] = {
            "place": {
                "id": str(r["id"]),
                "name": r["display_name"],
                "category": props.get("category"),
                "address": _address_out(conn, props.get("address")) if show else None,
            }
        }
        if query:
            item["score"] = round(float(r["score"]), 3)
        out.append(item)
    return out


# --- projects (docs/plans/network-plan.md) ------------------------------------------------


# The status of a project. A closed list in the code, stored in `properties.status`.
# The list is fixed like a qualifier, and a user never adds a word, so the store keeps
# no vocabulary scheme and no table for it.
PROJECT_STATUSES = ("active", "paused", "ended")


def _check_project_status(value: str) -> str:
    if value not in PROJECT_STATUSES:
        raise invalid(f"The 'status' is '{value}'. Use one of: active, paused, ended.")
    return value


def set_project(
    conn: psycopg.Connection,
    scope: Scope,
    project_id: str | None = None,
    name: str | None = None,
    description: str | None = None,
    status: str | None = None,
    links: list[dict] | None = None,
    add_members: list[dict] | None = None,
    end_members: list[dict] | None = None,
    labels: list[str] | None = None,
) -> dict:
    """Make a project or change one, for the MCP tool `set_project` and the web form.

    A call without `project_id` makes a project. A new project needs a name. On an
    existing project, a field that is given replaces the stored value, and an empty
    `description` or `links` clears it. The links are a list of `{site, url}` with the
    rules of the profile links. `add_members` links people with `member_of` and a role.
    `labels` gives the labels of a new project.
    """
    scope.require_write()
    # A bot gives labels only for a new project. A name that the key does not hold gives
    # not_found, and a change of a project gives invalid_input.
    label_ids = _resolve_labels(conn, scope, labels) if labels else None
    if label_ids is not None and project_id is not None:
        raise _labels_on_change()
    if links is not None:
        scope.require_field("properties")
    if add_members or end_members:
        scope.require_field("relations")
    add_members = add_members or []
    end_members = end_members or []
    add_ids = [m["person_id"] for m in add_members]
    end_ids = [m["person_id"] for m in end_members]
    if len(set(add_ids)) != len(add_ids) or len(set(end_ids)) != len(end_ids):
        dup = next(i for i in add_ids + end_ids if (add_ids + end_ids).count(i) > 1)
        raise invalid(f"The person '{dup}' is in the list two times. Put the ID in one list.")
    if set(add_ids) & set(end_ids):
        both = next(iter(set(add_ids) & set(end_ids)))
        raise invalid(f"The person '{both}' is in the two lists. Put the ID in one list.")
    people = _visible_entities(conn, scope, add_ids + end_ids, "person")
    if any(i not in people for i in add_ids + end_ids):
        raise not_found()
    _refuse_forgotten(conn, *(add_ids + end_ids))

    def _as_date(value: Any, field_name: str = "date") -> dt.date | None:
        if value in (None, ""):
            return None
        if isinstance(value, str):
            try:
                return dt.date.fromisoformat(value)
            except ValueError:
                raise invalid(
                    f"The '{field_name}' is not a date. Use the form YYYY-MM-DD, "
                    "for example 2026-11-22."
                ) from None
        return value

    for member in add_members + end_members:
        member["start_date"] = _as_date(member.get("start_date"), "start_date")
        member["end_date"] = _as_date(member.get("end_date"), "end_date")

    created = project_id is None
    if created:
        clean_name = (name or "").strip()
        if not clean_name:
            raise invalid("The new project has no name. Give the 'name'.")
        if label_ids is not None:
            if _same_project_ids(conn, scope, clean_name):
                # The name guard finds a project that exists, so it counts as a change.
                raise _labels_on_change()
        else:
            _refuse_same_project(conn, scope, clean_name)
        props: dict[str, Any] = {}
        if description is not None:
            text = " ".join(str(description).split())
            if text:
                props["description"] = text
        status = (status or "").strip() or "active"
        props["status"] = _check_project_status(status)
        if links is not None:
            checked = _check_profiles(links)
            if checked:
                props["links"] = checked
        project_id = _new_entity(
            conn, scope, "set_project", "project", clean_name, properties=props or None,
            labels=label_ids,
        )  # fmt: skip
    else:
        row = _one_visible(conn, scope, project_id, "project")
        props = dict(row["properties"] or {})
        old = {
            "name": row["name"],
            "description": props.get("description"),
            "status": props.get("status"),
            "links": props.get("links"),
        }
        new_name = (name or "").strip() or row["name"]
        if description is not None:
            text = " ".join(str(description).split())
            if text:
                props["description"] = text
            else:
                props.pop("description", None)
        if status is not None:
            word = status.strip()
            if word:
                props["status"] = _check_project_status(word)
        if links is not None:
            checked = _check_profiles(links)
            if checked:
                props["links"] = checked
            else:
                props.pop("links", None)
        new = {
            "name": new_name,
            "description": props.get("description"),
            "status": props.get("status"),
            "links": props.get("links"),
        }
        if old != new:
            conn.execute(
                "UPDATE entities SET display_name = %s, properties = %s, updated_at = now()"
                " WHERE id = %s",
                (new_name, Jsonb(props), project_id),
            )
            diff = {k for k in old if old[k] != new[k]}
            _audit(
                conn, scope, "set_project", "update", "entity", project_id,
                old={k: old[k] for k in sorted(diff)}, new={k: new[k] for k in sorted(diff)},
            )  # fmt: skip

    added, ended = [], []
    for member in end_members:
        link = conn.execute(
            "SELECT id FROM relations WHERE predicate = 'member_of' AND subject_id = %s"
            " AND object_id = %s AND end_date IS NULL",
            (member["person_id"], project_id),
        ).fetchone()
        if link is None:
            raise invalid(
                f"The person '{member['person_id']}' has no open link to this project. "
                "Give 'end_members' only to a current member."
            )
        end_relation(conn, scope, str(link["id"]), member.get("end_date"))
        ended.append(_ref(people[member["person_id"]]))
    for member in add_members:
        link = conn.execute(
            "SELECT * FROM relations WHERE predicate = 'member_of' AND subject_id = %s"
            " AND object_id = %s AND end_date IS NULL",
            (member["person_id"], project_id),
        ).fetchone()
        past = member.get("end_date") is not None
        if link is not None and member.get("start_date") is None and not past:
            # The person is already a member. A call without a start date changes nothing.
            continue
        if link is None and member.get("start_date"):
            # add_relation would return an existing link with the same start date, also an
            # ended one. Then the person would stay outside, but the answer would list them.
            same_start = conn.execute(
                "SELECT 1 FROM relations WHERE predicate = 'member_of' AND subject_id = %s"
                " AND object_id = %s AND start_date = %s",
                (member["person_id"], project_id, member["start_date"]),
            ).fetchone()
            if same_start:
                raise invalid(
                    f"The person '{member['person_id']}' has an ended link to this project "
                    "with the same 'start_date'. Give a new 'start_date'."
                )
        if past:
            # A past link is a new link with an end date. The open link of the same person
            # stays as it is, so a call that would change or end it is refused. The rest of
            # the refusals, also an overlap with the open link, come from add_relation.
            if link is not None and (
                member.get("start_date") is None or member["start_date"] == link["start_date"]
            ):
                raise invalid(
                    f"The person '{member['person_id']}' has an open link to this project. "
                    "A past link cannot change it or end it. End the open link first."
                )
            add_relation(
                conn, scope, member["person_id"], "member_of", project_id,
                role=member.get("role"),
                start_date=member.get("start_date"), end_date=member["end_date"],
            )  # fmt: skip
            added.append(_ref(people[member["person_id"]]))
            continue
        # With an open link, the guard in add_relation decides: it updates the link,
        # or it refuses the call.
        before = link
        add_relation(
            conn, scope, member["person_id"], "member_of", project_id,
            role=member.get("role"), start_date=member.get("start_date"),
        )  # fmt: skip
        if link is None:
            added.append(_ref(people[member["person_id"]]))
            continue
        after = conn.execute("SELECT * FROM relations WHERE id = %s", (link["id"],)).fetchone()
        # The person goes in the added list when the call changed the link.
        if after != before:
            added.append(_ref(people[member["person_id"]]))

    row = _one_visible(conn, scope, project_id, "project")
    props = row["properties"] or {}
    out_project: dict[str, Any] = {
        "id": project_id,
        "name": row["name"],
        "description": props.get("description"),
        "status": props.get("status"),
    }
    if scope.can_see("properties"):
        out_project["links"] = props.get("links")
    return {
        "created": created,
        "project": out_project,
        "members": [
            {k: m[k] for k in ("link_id", "person", "role", "start_date", "end_date", "current")}
            for m in _project_members(conn, scope, project_id, include_ended=True)
        ],
        "added": added,
        "ended": ended,
    }


def _same_project_ids(conn: psycopg.Connection, scope: Scope, name: str) -> list[str]:
    """The IDs of the visible projects with the name. Only visible projects count, so the
    answer leaks nothing about hidden projects."""
    rows = conn.execute(
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE} SELECT e.id FROM entities e JOIN vis ON vis.id = e.id"  # noqa: S608
        " WHERE e.type = 'project'"
        "   AND public.people_norm(e.display_name) = public.people_norm(%(n)s)"
        " ORDER BY e.created_at",
        _params(scope, n=name),
    ).fetchall()
    return [str(r["id"]) for r in rows]


def _refuse_same_project(conn: psycopg.Connection, scope: Scope, name: str) -> None:
    """Stop a double: a repeated call must not make a second project with the same name."""
    found = _same_project_ids(conn, scope, name)
    if found:
        raise invalid(
            f"The store has a project with this name: {', '.join(found)}. "
            "Give that 'project_id' to change it."
        )


def find_project(
    conn: psycopg.Connection,
    scope: Scope,
    query: str | None = None,
    status: str | None = None,
    limit: int = 10,
    log_miss: bool = False,
) -> list[dict]:
    """Find visible projects by name (fuzzy) and status. `log_miss` writes the miss log."""
    query = query.strip() if query else None
    if status is not None:
        status = status.strip() or None
        if status:
            _check_project_status(status)
    if query:
        cte = (
            # SQL: only constants of the code go into this string.
            f", {search.QUERY_CTE}, cand AS ("  # noqa: S608
            " SELECT e.id, "
            f" {search.name_score('public.people_norm(e.display_name)')} AS score"
            " FROM entities e JOIN vis ON vis.id = e.id, q"
            " WHERE e.type = 'project' AND e.display_name IS NOT NULL"
            ")"
        )
        sql = (
            # SQL: only constants, joined above in this function.
            f"WITH {VISIBLE_CTE}{cte} SELECT e.id, e.display_name, e.properties, cand.score"  # noqa: S608
            " FROM cand JOIN entities e ON e.id = cand.id"
            " WHERE cand.score > 0"
            " AND (%(st)s::text IS NULL OR e.properties ->> 'status' = %(st)s)"
            " ORDER BY cand.score DESC, lower(e.display_name) NULLS LAST, e.id"
            " LIMIT %(limit)s"
        )
    else:
        sql = (
            # SQL: only constants of the code go into this string.
            f"WITH {VISIBLE_CTE} SELECT e.id, e.display_name, e.properties, NULL::real AS score"  # noqa: S608
            " FROM entities e JOIN vis ON vis.id = e.id"
            " WHERE e.type = 'project'"
            " AND (%(st)s::text IS NULL OR e.properties ->> 'status' = %(st)s)"
            " ORDER BY lower(e.display_name) NULLS LAST, e.id"
            " LIMIT %(limit)s"
        )
    rows = conn.execute(sql, _params(scope, q=query, st=status, limit=limit)).fetchall()
    if not rows and log_miss and query:
        filters = {"status": status} if status else {}
        search.log_miss(conn, scope, "find_project", query, filters)
    show = scope.can_see("properties")
    out = []
    for r in rows:
        props = r["properties"] or {}
        project: dict[str, Any] = {
            "id": str(r["id"]),
            "name": r["display_name"],
            "description": props.get("description"),
            "status": props.get("status"),
        }
        if show:
            project["links"] = props.get("links")
        item: dict[str, Any] = {"project": project}
        if query:
            item["score"] = round(float(r["score"]), 3)
        out.append(item)
    return out


def _project_members(
    conn: psycopg.Connection, scope: Scope, project_id: str, include_ended: bool
) -> list[dict]:
    """The member links of a project. The list holds only visible members, with no count."""
    d = periods.today()
    sql = (
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE} SELECT r.id AS rel_id, r.role, r.start_date, r.end_date,"  # noqa: S608
        f" ({active('r')}) AS is_current, {_ENTITY_COLS}"
        " FROM relations r JOIN entities e ON e.id = r.subject_id JOIN vis ON vis.id = e.id"
        " WHERE r.object_id = %(p)s AND r.predicate = 'member_of' AND e.type = 'person'"
        f"{'' if include_ended else ' AND ' + active('r')}"
        " ORDER BY r.end_date NULLS FIRST, lower(e.display_name), r.id"
    )
    rows = conn.execute(sql, _params(scope, p=project_id, d=d)).fetchall()
    return [
        {
            "link_id": str(r["rel_id"]),
            "person": _ref(r),
            "role": r["role"],
            "start_date": r["start_date"].isoformat() if r["start_date"] else None,
            "end_date": r["end_date"].isoformat() if r["end_date"] else None,
            "current": r["is_current"],
        }
        for r in rows
    ]


def get_project(
    conn: psycopg.Connection,
    scope: Scope,
    project_id: str,
    include_ended: bool = False,
) -> dict:
    """A project with its members. By default, the members are the current ones.

    A hidden ID gives `not_found`, the same as an unknown ID. The name, the description
    and the status are visible whenever the project is visible; the links need the field
    group `properties`. The member list holds only visible members, and it has no count
    (docs/scopes.md).
    """
    row = _one_visible(conn, scope, project_id, "project")
    props = row["properties"] or {}
    out: dict[str, Any] = {
        "project": {
            "id": str(row["id"]),
            "name": row["name"],
            "description": props.get("description"),
            "status": props.get("status"),
        }
    }
    if scope.can_see("properties"):
        out["project"]["links"] = props.get("links")
    if scope.can_see("notes"):
        # The count holds only notes the key may read, as in get_person. A key without
        # the field group gets no count at all, so a count never leaks a hidden note.
        out["notes_count"] = _notes_count_of(conn, scope, project_id)
        # The open follow-ups of the project, as the list (the follow-up plan).
        out["follow_ups"] = _follow_ups_of(conn, scope, project_id)
    if not scope.can_see("relations"):
        out["members"] = []
        return out
    out["members"] = _project_members(conn, scope, project_id, include_ended)
    return out


def list_projects(
    conn: psycopg.Connection, scope: Scope, label_id: str | None = None
) -> list[dict]:
    """The visible projects: the name, the status and the count of the visible members.

    The count counts the people the key can see. Without the field group `relations`,
    the count is absent, so the page shows no number.
    """
    if label_id is not None and label_id not in scope.label_ids:
        raise not_found()
    sql = (
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE} SELECT p.id, p.display_name, p.properties ->> 'status' AS status,"  # noqa: S608
        " (SELECT count(DISTINCT r.subject_id) FROM relations r"
        "      JOIN vis m ON m.id = r.subject_id"
        "      WHERE r.object_id = p.id AND r.predicate = 'member_of') AS members"
        " FROM entities p JOIN vis ON vis.id = p.id"
        " WHERE p.type = 'project'"
        " AND (%(label)s::uuid IS NULL OR EXISTS (SELECT 1 FROM entity_labels l"
        "      WHERE l.entity_id = p.id AND l.label_id = %(label)s::uuid))"
        " ORDER BY lower(p.display_name) NULLS LAST, p.id"
    )
    rows = conn.execute(sql, _params(scope, label=label_id)).fetchall()
    show = scope.can_see("relations")
    return [
        {
            "id": str(r["id"]),
            "name": r["display_name"],
            "status": r["status"],
            "members": r["members"] if show else None,
        }
        for r in rows
    ]


def find_household_by_address(conn: psycopg.Connection, scope: Scope, address: dict) -> str | None:
    """Return the ID of a visible household with the same address, ignoring case.

    The street and the unit must be equal: two flats in one building are two households.
    A postal code, a city or a country counts only when both addresses have it, because a
    call often gives only the street and the city of a household that has a postal code.
    Only households count: a kindergarten may share the address of a household.
    """
    addr = _clean_address(address)
    if not addr.get("street"):
        return None

    def norm(raw: dict) -> tuple[str, ...]:
        parts = {k: str(raw.get(k) or "").strip() for k in _ADDRESS_PARTS}
        # The stored address holds the country code. A name like 'Netherlands' must match it.
        if parts["country"]:
            code = country_code(conn, parts["country"])
            if code:
                parts["country"] = code
        return tuple(parts[k].lower() for k in _ADDRESS_PARTS)

    def same(want: tuple[str, ...], have: tuple[str, ...]) -> bool:
        w, h = (
            dict(zip(_ADDRESS_PARTS, want, strict=True)),
            dict(zip(_ADDRESS_PARTS, have, strict=True)),
        )
        if (w["street"], w["unit"]) != (h["street"], h["unit"]):
            return False
        return all(not w[k] or not h[k] or w[k] == h[k] for k in ("postal_code", "city", "country"))

    want = norm(addr)
    for place in list_places(conn, scope, category="household"):
        other = place["address"] or {}
        if same(want, norm(other)):
            return place["id"]
    return None


def company_matches(conn: psycopg.Connection, scope: Scope, name: str) -> list[tuple[str, str]]:
    """The places with the name of a vCard company, for the import (docs/vcard.md).

    A company is a place that is no household. The match ignores case and accents, as
    the name guard does. Only the places the key sees: a key that sees no place with
    the name makes a new company, as the name guard of set_place allows.
    """
    rows = conn.execute(
        # SQL: the CTE and the category are constants of the code.
        f"WITH {VISIBLE_CTE}"  # noqa: S608
        " SELECT e.id, e.display_name FROM entities e JOIN vis ON vis.id = e.id"
        " WHERE e.type = 'place' AND e.display_name IS NOT NULL"
        " AND COALESCE(e.properties->>'category', '') <> 'household'"
        " AND public.people_norm(e.display_name) = public.people_norm(%(n)s)"
        " ORDER BY e.display_name",
        _params(scope, n=name),
    ).fetchall()
    return [(str(r["id"]), r["display_name"]) for r in rows]


def near_people(conn: psycopg.Connection, scope: Scope, anchor_id: str, kind: str) -> list[dict]:
    """The people near a person or a place, for the long forms of the web app.

    kind is 'person' or 'place'. For a person: the housemates, the other end of the
    active relations, and the other members of the places of the person. For a place:
    the housemates and the relations of the current members, without the members. The
    form adds a member, so a current member is no help there. The list holds only visible
    people, without doubles, and at most 50 people. The anchor itself is not in the list.
    """
    act = periods.active("r", "%(d)s")
    d = periods.today()
    ids: set[str] = set()
    if kind == "person":
        places: set[str] = set()
        for r in conn.execute(
            # SQL: `act` is a constant built in periods.py. The values are parameters.
            f"SELECT r.object_id FROM relations AS r"  # noqa: S608
            f" WHERE r.predicate = 'lives_at' AND r.subject_id = %(a)s AND {act}",
            {"a": anchor_id, "d": d},
        ).fetchall():
            places.add(str(r["object_id"]))
        for r in conn.execute(
            # SQL: `act` is a constant built in periods.py. The values are parameters.
            f"SELECT r.object_id FROM relations AS r"  # noqa: S608
            f" JOIN entities AS e ON e.id = r.object_id"
            f" WHERE r.predicate IN ('lives_at', 'member_of') AND e.type = 'place'"
            f" AND r.subject_id = %(a)s AND {act}",
            {"a": anchor_id, "d": d},
        ).fetchall():
            places.add(str(r["object_id"]))
        for r in conn.execute(
            # SQL: `act` is a constant built in periods.py. The values are parameters.
            f"SELECT r.subject_id, r.object_id FROM relations AS r"  # noqa: S608
            f" WHERE (r.subject_id = %(a)s OR r.object_id = %(a)s) AND {act}",
            {"a": anchor_id, "d": d},
        ).fetchall():
            s, o = str(r["subject_id"]), str(r["object_id"])
            ids.add(s if o == anchor_id else o)
        if places:
            for r in conn.execute(
                # SQL: `act` is a constant built in periods.py. The values are parameters.
                f"SELECT r.subject_id FROM relations AS r"  # noqa: S608
                f" WHERE r.predicate IN ('lives_at', 'member_of')"
                f" AND r.object_id = ANY(%(p)s::uuid[]) AND {act}",
                {"p": sorted(places), "d": d},
            ).fetchall():
                ids.add(str(r["subject_id"]))
    else:
        members = {
            str(r["subject_id"])
            for r in conn.execute(
                # SQL: `act` is a constant built in periods.py. The values are parameters.
                f"SELECT r.subject_id FROM relations AS r"  # noqa: S608
                f" WHERE r.predicate IN ('lives_at', 'member_of')"
                f" AND r.object_id = %(a)s AND {act}",
                {"a": anchor_id, "d": d},
            ).fetchall()
        }
        if members:
            # The parents of a pupil and the family of a teacher are the people a user
            # most likely adds next.
            act1, act2 = periods.active("r1", "%(d)s"), periods.active("r2", "%(d)s")
            for r in conn.execute(
                # SQL: `act1` and `act2` are constants built in periods.py.
                f"SELECT r2.subject_id FROM relations AS r1"  # noqa: S608
                f" JOIN relations AS r2 ON r2.object_id = r1.object_id"
                f" AND r2.predicate = 'lives_at'"
                f" WHERE r1.predicate = 'lives_at' AND r1.subject_id = ANY(%(m)s::uuid[])"
                f" AND {act1} AND {act2}",
                {"m": sorted(members), "d": d},
            ).fetchall():
                ids.add(str(r["subject_id"]))
            for r in conn.execute(
                # SQL: `act` is a constant built in periods.py. The values are parameters.
                f"SELECT r.subject_id, r.object_id FROM relations AS r"  # noqa: S608
                f" WHERE (r.subject_id = ANY(%(m)s::uuid[]) OR r.object_id = ANY(%(m)s::uuid[]))"
                f" AND {act}",
                {"m": sorted(members), "d": d},
            ).fetchall():
                ids.add(str(r["subject_id"]))
                ids.add(str(r["object_id"]))
        # The visible-person filter below drops the places from the ends of the links.
        ids -= members
    ids.discard(anchor_id)
    if not ids:
        return []
    visible = _visible_entities(conn, scope, list(ids), "person")
    people = sorted(
        visible.values(),
        key=lambda r: (r["name"] is None, (r["name"] or "").lower(), r["created_at"], str(r["id"])),
    )
    return [_ref(r) for r in people[:50]]


def end_relation(
    conn: psycopg.Connection, scope: Scope, relation_id: str, end_date: dt.date | None = None
) -> dict:
    """Set the end date of a relation. The key must see both ends."""
    scope.require_write()
    scope.require_field("relations")
    if not _is_uuid(relation_id):
        raise not_found()
    r = conn.execute("SELECT * FROM relations WHERE id = %s", (relation_id,)).fetchone()
    if r is None:
        raise not_found()
    ends = _visible_entities(conn, scope, [str(r["subject_id"]), str(r["object_id"])])
    if len(ends) < 2:
        raise not_found()
    _refuse_forgotten(conn, str(r["subject_id"]), str(r["object_id"]))
    end_date = end_date or periods.today()
    if r["start_date"] and end_date < r["start_date"]:
        raise invalid(
            "The 'end_date' is before the 'start_date'. Give an 'end_date' after the 'start_date'."
        )
    if r["end_date"] != end_date:
        conn.execute("UPDATE relations SET end_date = %s WHERE id = %s", (end_date, relation_id))
        _audit(
            conn, scope, "end_relation", "update", "relation", relation_id,
            old={"end_date": r["end_date"]}, new={"end_date": end_date},
        )  # fmt: skip
    return _relation_out(conn, scope, relation_id, created=False)


def delete_relation(conn: psycopg.Connection, scope: Scope, relation_id: str) -> dict:
    """Delete a relation. The key must see both ends, or not_found.

    A hidden end gives not_found, the same as an unknown ID (the leak rule). The
    audit row holds the full copy of the relation, as the delete of a note does.
    """
    scope.require_write()
    scope.require_field("relations")
    if not _is_uuid(relation_id):
        raise not_found()
    r = conn.execute("SELECT * FROM relations WHERE id = %s", (relation_id,)).fetchone()
    if r is None:
        raise not_found()
    ends = _visible_entities(conn, scope, [str(r["subject_id"]), str(r["object_id"])])
    if len(ends) < 2:
        raise not_found()
    _refuse_forgotten(conn, str(r["subject_id"]), str(r["object_id"]))
    note_id = None
    if r["source_id"]:
        source = conn.execute(
            "SELECT type FROM entities WHERE id = %s", (r["source_id"],)
        ).fetchone()
        if source is not None and source["type"] == "note":
            note_id = str(r["source_id"])
    _audit(
        conn, scope, "delete_relation", "delete", "relation", str(r["id"]),
        note_id=note_id,
        old={
            "subject_id": str(r["subject_id"]),
            "predicate": r["predicate"],
            "object_id": str(r["object_id"]),
            "qualifier": r["qualifier"],
            "role": r["role"],
            "start_date": r["start_date"].isoformat() if r["start_date"] else None,
            "end_date": r["end_date"].isoformat() if r["end_date"] else None,
            "source_id": str(r["source_id"]) if r["source_id"] else None,
        },
    )  # fmt: skip
    conn.execute("DELETE FROM relations WHERE id = %s", (relation_id,))
    _remove_sources(conn, "relation", str(r["id"]))
    return {"deleted": relation_id}


def delete_place(conn: psycopg.Connection, scope: Scope, place_id: str) -> dict:
    """Delete an empty place. The key must see the place, or not_found.

    A link from another entity holds the place: a relation with the place as an end,
    a note link, a proposal link, or a reference that uses the place as its source.
    The store refuses the delete and names the visible holders. The place's own rows
    (labels, names, aliases, properties) cascade, and the audit row holds the copy.
    """
    scope.require_write()
    row = _one_visible(conn, scope, place_id, "place")
    # A delete by a user takes the labels the key can use. The place stays for the
    # other users when a label of another user stays on it. Then the place does not
    # go, no link breaks, and the answer is the same.
    drop, remaining = _labels_to_drop(conn, scope, place_id)
    if remaining:
        _remove_entity_labels(conn, scope, place_id, drop, "delete_place")
        return {"deleted": place_id}
    holders: list[tuple[str, str]] = []
    for r in conn.execute(
        "SELECT subject_id, object_id FROM relations WHERE subject_id = %s OR object_id = %s",
        (place_id, place_id),
    ).fetchall():
        other = str(r["subject_id"]) if str(r["object_id"]) == place_id else str(r["object_id"])
        holders.append(("relation", other))
    for r in conn.execute(
        "SELECT note_id FROM note_links WHERE entity_id = %s", (place_id,)
    ).fetchall():
        holders.append(("note_link", str(r["note_id"])))
    for r in conn.execute(
        "SELECT proposal_id FROM proposal_links WHERE entity_id = %s", (place_id,)
    ).fetchall():
        holders.append(("proposal", str(r["proposal_id"])))
    for r in conn.execute(
        "SELECT entity_id FROM notes WHERE source_id = %s", (place_id,)
    ).fetchall():
        holders.append(("note_source", str(r["entity_id"])))
    for r in conn.execute("SELECT id FROM relations WHERE source_id = %s", (place_id,)).fetchall():
        holders.append(("relation_source", str(r["id"])))
    if holders:
        other_ids = sorted({eid for _, eid in holders})
        found = _visible_entities(conn, scope, other_ids)
        if len(found) < len(other_ids):
            # The leak rule: a hidden holder keeps the message generic.
            raise invalid("The place has links. Delete the links first.")
        members: list[str] = []
        events: list[str] = []
        for kind, eid in holders:
            if kind != "relation":
                continue
            other = found[eid]
            name = other["name"] or other["description"] or eid
            if other["type"] == "person":
                members.append(name)
            elif other["type"] == "event":
                events.append(name)
        lines = ["The place has links.", "Delete the links first."]
        if members:
            lines.append("Members: " + ", ".join(sorted(set(members), key=str.lower)) + ".")
        if events:
            lines.append("Events: " + ", ".join(sorted(set(events), key=str.lower)) + ".")
        raise invalid(" ".join(lines))
    props = row["properties"] or {}
    label_rows = conn.execute(
        "SELECT l.display_name FROM entity_labels el JOIN entities l ON l.id = el.label_id"
        " WHERE el.entity_id = %s",
        (place_id,),
    ).fetchall()
    name_rows = conn.execute(
        "SELECT name, language, kind FROM names WHERE entity_id = %s", (place_id,)
    ).fetchall()
    _audit(
        conn, scope, "delete_place", "delete", "entity", place_id,
        old={
            "name": row["name"],
            "category": props.get("category"),
            "address": props.get("address"),
            "labels": [r["display_name"] for r in label_rows],
            "names": [
                {"name": r["name"], "language": r["language"], "kind": r["kind"]} for r in name_rows
            ],
            "properties": props,
        },
    )  # fmt: skip
    conn.execute("DELETE FROM entities WHERE id = %s", (place_id,))
    return {"deleted": place_id}


def get_relation(conn: psycopg.Connection, scope: Scope, relation_id: str) -> dict:
    """A relation with its two ends. The key must see both ends, or `not_found`."""
    if not _is_uuid(relation_id):
        raise not_found()
    r = conn.execute("SELECT * FROM relations WHERE id = %s", (relation_id,)).fetchone()
    if r is None:
        raise not_found()
    ends = _visible_entities(conn, scope, [str(r["subject_id"]), str(r["object_id"])])
    if len(ends) < 2:
        raise not_found()
    return {
        "id": str(r["id"]),
        "predicate": r["predicate"],
        "subject": _ref(ends[str(r["subject_id"])]),
        "object": _ref(ends[str(r["object_id"])]),
        "qualifier": r["qualifier"],
        "role": r["role"],
        "start_date": r["start_date"].isoformat() if r["start_date"] else None,
        "end_date": r["end_date"].isoformat() if r["end_date"] else None,
    }


# The predicates that a relation can switch between in place. Both are symmetric links of
# two people of the same kind, so the dates and the ends stay true. Any other change of the
# type (for example parent to spouse) is a delete and a new relation.
SWITCHABLE_PREDICATES = ("friend", "knows")


def update_relation(
    conn: psycopg.Connection,
    scope: Scope,
    relation_id: str,
    start_date: dt.date | None = None,
    end_date: dt.date | None = None,
    qualifier: str | None = None,
    role: str | None = None,
    predicate: str | None = None,
) -> dict:
    """Change the start date, the end date, the qualifier, the role or the type of a relation.

    An empty value clears the field. The type changes only between `friend` and `knows`.
    The key must see both ends, as in `end_relation`. One audit row holds the old and the
    new values of the changed fields.
    """
    scope.require_write()
    scope.require_field("relations")
    if not _is_uuid(relation_id):
        raise not_found()
    r = conn.execute("SELECT * FROM relations WHERE id = %s", (relation_id,)).fetchone()
    if r is None:
        raise not_found()
    ends = _visible_entities(conn, scope, [str(r["subject_id"]), str(r["object_id"])])
    if len(ends) < 2:
        raise not_found()
    _refuse_forgotten(conn, str(r["subject_id"]), str(r["object_id"]))
    qualifier = qualifier or None
    if qualifier is not None and qualifier not in _QUALIFIERS:
        raise invalid(f"Unknown qualifier '{qualifier}'.")
    if qualifier is not None and r["predicate"] != "parent":
        raise invalid("Only the predicate 'parent' accepts a qualifier.")
    role = " ".join((role or "").split()).lower() or None
    if role is not None and r["predicate"] != "member_of":
        raise invalid("Only the predicate 'member_of' accepts a role.")
    if role is not None:
        resolved = vocabulary.resolve(conn, "role", role)
        if resolved is not None:
            role = resolved
    if start_date and end_date and end_date < start_date:
        raise invalid(
            "The 'end_date' is before the 'start_date'. Give an 'end_date' after the 'start_date'."
        )
    predicate = predicate or r["predicate"]
    if predicate != r["predicate"] and not (
        predicate in SWITCHABLE_PREDICATES and r["predicate"] in SWITCHABLE_PREDICATES
    ):
        raise invalid(
            "The type changes only between 'friend' and 'knows'. "
            "For another type, delete the relation and add a new one."
        )
    old: dict[str, Any] = {}
    new: dict[str, Any] = {}
    if r["predicate"] != predicate:
        old["predicate"] = r["predicate"]
        new["predicate"] = predicate
    if r["start_date"] != start_date:
        old["start_date"] = r["start_date"]
        new["start_date"] = start_date
    if old:
        # The unique index holds the subject, the predicate, the object and the start date.
        clash = conn.execute(
            "SELECT 1 FROM relations WHERE id <> %s AND subject_id = %s AND predicate = %s"
            " AND object_id = %s AND start_date IS NOT DISTINCT FROM %s",
            (relation_id, r["subject_id"], predicate, r["object_id"], start_date),
        ).fetchone()
        if clash:
            raise invalid("The same relation with this start date already exists.")
    if r["end_date"] != end_date:
        old["end_date"] = r["end_date"]
        new["end_date"] = end_date
    if r["qualifier"] != qualifier:
        old["qualifier"] = r["qualifier"]
        new["qualifier"] = qualifier
    if r["role"] != role:
        old["role"] = r["role"]
        new["role"] = role
    if old:
        sets = ", ".join(f"{k} = %({k})s" for k in old)
        conn.execute(
            # SQL: the column names come from a fixed list. The values are parameters.
            f"UPDATE relations SET {sets} WHERE id = %(id)s",  # noqa: S608
            {**new, "id": relation_id},
        )
        _audit(
            conn, scope, "update_relation", "update", "relation", relation_id, old=old, new=new
        )  # fmt: skip
    return get_relation(conn, scope, relation_id)


def delete_note(conn: psycopg.Connection, scope: Scope, note_id: str) -> dict:
    """Delete a note. A note is visible only if every linked entity is visible."""
    scope.require_write()
    scope.require_field("notes")
    if not _is_uuid(note_id):
        raise not_found()
    row = conn.execute(
        "SELECT * FROM entities WHERE id = %s AND type = 'note'", (note_id,)
    ).fetchone()
    if row is None:
        raise not_found()
    linked = [
        str(r["entity_id"])
        for r in conn.execute("SELECT entity_id FROM note_links WHERE note_id = %s", (note_id,))
    ]
    found = _visible_entities(conn, scope, [note_id] + linked)
    if any(i not in found for i in [note_id] + linked):
        raise not_found()
    # A delete by a user takes the labels the key can use. The note stays for the
    # other users when a label of another user stays on it, and the answer is the same.
    drop, remaining = _labels_to_drop(conn, scope, note_id)
    if remaining:
        _remove_entity_labels(conn, scope, note_id, drop, "delete_note")
        return {"deleted": note_id}
    # A relation or a note that names the note keeps no broken source after the delete.
    for r in conn.execute("SELECT id FROM relations WHERE source_id = %s", (note_id,)).fetchall():
        _audit(
            conn, scope, "delete_note", "update", "relation", str(r["id"]),
            old={"source_id": note_id}, new={"source_id": None},
        )  # fmt: skip
        conn.execute("UPDATE relations SET source_id = NULL WHERE id = %s", (r["id"],))
    for r in conn.execute(
        "SELECT entity_id FROM notes WHERE source_id = %s", (note_id,)
    ).fetchall():
        _audit(
            conn, scope, "delete_note", "update", "entity", str(r["entity_id"]),
            old={"source_id": note_id}, new={"source_id": None},
        )  # fmt: skip
        conn.execute("UPDATE notes SET source_id = NULL WHERE entity_id = %s", (r["entity_id"],))
    # The follow-up plan: a note that closes a follow-up re-opens the follow-up, with the
    # audit row, before the delete. The rule on the foreign key works as a safety net.
    for r in conn.execute(
        "SELECT entity_id FROM notes WHERE closed_by = %s", (note_id,)
    ).fetchall():
        _audit(
            conn, scope, "delete_note", "update", "entity", str(r["entity_id"]),
            old={"closed_by": note_id}, new={"closed_by": None},
        )  # fmt: skip
    conn.execute("UPDATE notes SET closed_by = NULL WHERE closed_by = %s", (note_id,))
    n = conn.execute("SELECT date, text, source_id FROM notes WHERE entity_id = %s", (note_id,))
    n = n.fetchone()
    assert n is not None
    label_rows = conn.execute(
        "SELECT l.display_name FROM entity_labels el JOIN entities l ON l.id = el.label_id"
        " WHERE el.entity_id = %s",
        (note_id,),
    ).fetchall()
    _audit(
        conn,
        scope,
        "delete_note",
        "delete",
        "entity",
        note_id,
        old={
            "date": n["date"],
            "text": n["text"],
            "source_id": str(n["source_id"]) if n["source_id"] else None,
            "linked": linked,
            "labels": [r["display_name"] for r in label_rows],
        },
    )
    # The audit log only grows: the old rows keep their note_id (migration 0006).
    conn.execute("DELETE FROM entities WHERE id = %s", (note_id,))
    _remove_sources(conn, "entity", note_id)
    return {"deleted": note_id}


# --- delete, forget and export (the GDPR plan, part 7; step 1) ---------------------------


def _operator_scope(conn: psycopg.Connection) -> Scope:
    """The scope of the operator of the CLI: no key, every label and field group."""
    labels = [str(r["id"]) for r in conn.execute("SELECT id FROM entities WHERE type = 'label'")]
    return Scope(
        key_id="",
        name="operator",
        can_write=True,
        default_label_id=None,
        label_ids=tuple(labels),
        fields=frozenset(FIELD_GROUPS),
        role="admin",
    )


def _audit_for(
    conn: psycopg.Connection,
    scope: Scope | None,
    tool: str,
    action: str,
    target_type: str,
    target_id: str,
    note_id: str | None = None,
    old: Any = None,
    new: Any = None,
) -> None:
    """The audit row of a rights action. The operator has no key, so the key_id is NULL
    (migration 0017), as the `channels fix` of the CLI does."""
    if scope is None:
        keys.audit_write(conn, None, tool, action, target_type, target_id, old=old, new=new)
    else:
        _audit(conn, scope, tool, action, target_type, target_id, note_id=note_id, old=old, new=new)


def _labels_to_drop(
    conn: psycopg.Connection, scope: Scope | None, entity_id: str
) -> tuple[list[str], list[str]]:
    """The labels of an entity that the caller may take, and the labels that stay.

    A delete by a user takes the labels the key can use (the labels of the scope). The
    labels of another user stay, and the record stays for them. The operator of the
    CLI (scope None) can use every label, so nothing stays and the delete path removes
    the record, as the GDPR delete does.
    """
    all_labels = [
        str(r["label_id"])
        for r in conn.execute(
            "SELECT label_id FROM entity_labels WHERE entity_id = %s", (entity_id,)
        ).fetchall()
    ]
    if scope is None:
        return all_labels, []
    if scope.user_id is not None:
        # The labels the user can use (members.usable_label_ids): the private labels
        # the user owns, and the shared labels the user is a member of. A bot key of a
        # single-user install holds a subset, but its user can use every label, so the
        # delete takes them all and the record goes.
        usable = {str(x) for x in members.usable_label_ids(conn, scope.user_id)}
    else:
        # A scope built by hand in a test, with no user of its own: the labels of the
        # scope are the labels the delete takes.
        usable = {str(x) for x in scope.label_ids}
    drop = [lid for lid in all_labels if lid in usable]
    remaining = [lid for lid in all_labels if lid not in usable]
    return drop, remaining


def _remove_entity_labels(
    conn: psycopg.Connection,
    scope: Scope | None,
    entity_id: str,
    label_ids: list[str],
    tool: str,
) -> None:
    """Take labels off an entity that stays, with one audit row.

    The record survives for the other users, so no redact and no cascade: the entity
    keeps its rows, its relations and its sources, and loses only these labels. The
    answer to the caller stays the same as a full delete.
    """
    if not label_ids:
        return
    names = [
        str(r["display_name"])
        for r in conn.execute(
            "SELECT display_name FROM entities WHERE id = ANY(%s::uuid[])", (label_ids,)
        ).fetchall()
    ]
    _audit_for(
        conn, scope, tool, "update", "entity", entity_id, old={"labels": names}
    )  # fmt: skip
    conn.execute(
        "DELETE FROM entity_labels WHERE entity_id = %s AND label_id = ANY(%s::uuid[])",
        (entity_id, label_ids),
    )


def _drop_person_notes(
    conn: psycopg.Connection, scope: Scope | None, person_id: str, drop: list[str]
) -> None:
    """The notes of a person that survives the partial delete (change 4 of the build).

    A note that holds only the labels the user takes goes with the delete: the user
    asked for it, and no other user can see the note. Its sources go first and the
    audit row keeps the copy, as the note delete does. A note with other labels loses
    only the taken labels, as the record does. The relations stay.
    """
    drop_set = set(drop)
    for nid in _note_ids_of(conn, person_id):
        note_labels = [
            str(r["label_id"])
            for r in conn.execute(
                "SELECT label_id FROM entity_labels WHERE entity_id = %s", (nid,)
            ).fetchall()
        ]
        if not [lid for lid in note_labels if lid not in drop_set]:
            _clear_sources_of(conn, scope, "delete_note", [nid])
            _remove_sources(conn, "entity", nid)
            _note_delete_rows(conn, scope, [nid])
            conn.execute("DELETE FROM entities WHERE id = %s", (nid,))
        else:
            note_drop = [lid for lid in note_labels if lid in drop_set]
            _remove_entity_labels(conn, scope, nid, note_drop, "delete_note")


def _require_person_id(conn: psycopg.Connection, scope: Scope | None, person_id: str) -> str:
    """The ID of a visible person, or not_found. A hidden ID gives the same answer as an
    unknown ID, as the other lookups (the leak rule)."""
    try:
        pid = str(uuid.UUID(person_id))
    except ValueError, TypeError, AttributeError:
        raise not_found() from None
    if scope is None:
        row = conn.execute(
            "SELECT 1 FROM entities WHERE id = %s AND type = 'person'", (pid,)
        ).fetchone()
        if row is None:
            raise not_found()
        return pid
    row = _one_visible(conn, scope, pid, "person")
    return str(row["id"])


def _note_delete_rows(conn: psycopg.Connection, scope: Scope | None, note_ids: list[str]) -> None:
    """The audit row of each note that goes, with the copy of the note.

    The rows are written before the redact, so the redact blanks their values: the text
    of a note can name the person, and no row keeps it after the action.

    The rows of the operator hold the label IDs, not the names (migration 0030): an
    operator row has no user, and a label name resolves inside the user of the row.
    The IDs never clash between two users. The redact blanks the row in the same
    transaction; the IDs are correct by construction.
    """
    for nid in note_ids:
        n = conn.execute(
            "SELECT date, text, source_id FROM notes WHERE entity_id = %s", (nid,)
        ).fetchone()
        assert n is not None
        label_rows = conn.execute(
            "SELECT l.id, l.display_name FROM entity_labels el"
            " JOIN entities l ON l.id = el.label_id WHERE el.entity_id = %s",
            (nid,),
        ).fetchall()
        if scope is None:
            labels = [str(r["id"]) for r in label_rows]
        else:
            labels = [r["display_name"] for r in label_rows]
        linked = [
            str(r["entity_id"])
            for r in conn.execute("SELECT entity_id FROM note_links WHERE note_id = %s", (nid,))
        ]
        _audit_for(
            conn, scope, "delete_note", "delete", "entity", nid,
            old={
                "date": n["date"],
                "text": n["text"],
                "source_id": str(n["source_id"]) if n["source_id"] else None,
                "linked": linked,
                "labels": labels,
            },
        )  # fmt: skip


def _note_ids_of(conn: psycopg.Connection, person_id: str) -> list[str]:
    """The IDs of the notes that link the person. Each of them goes with the person,
    because the text can name the person."""
    return [
        str(r["note_id"])
        for r in conn.execute("SELECT note_id FROM note_links WHERE entity_id = %s", (person_id,))
    ]


def _remove_relation_sources_of(conn: psycopg.Connection, person_id: str) -> None:
    """The sources of the relations of a person go with the person (the GDPR plan, part 1).

    The person keeps no source row of a relation after the delete or the forget, and the
    redact covers the audit rows of the sources, with the rows of the person.
    """
    conn.execute(
        "DELETE FROM fact_sources WHERE target_type = 'relation' AND target_id IN"
        " (SELECT id FROM relations WHERE subject_id = %s OR object_id = %s)",
        (person_id, person_id),
    )


def _clear_sources_of(
    conn: psycopg.Connection,
    scope: Scope | None,
    tool: str,
    source_ids: list[str],
) -> None:
    """Set source_id to NULL on each relation and note whose source is one of the IDs.

    The source of a relation or a note can be a note (see delete_relation), and the
    foreign key of the source has no ON DELETE: the delete of a note that is a source
    fails, and the whole action rolls back. The source of a relation that stays can be
    the person or one of the notes that link the person, in the delete and in the forget.
    The audit row of each change is written before the redact, so the redact blanks the
    value of the person, the same as the code does for the person as source.
    """
    for source_id in source_ids:
        for r in conn.execute(
            "SELECT id FROM relations WHERE source_id = %s", (source_id,)
        ).fetchall():
            _audit_for(
                conn, scope, tool, "update", "relation", str(r["id"]),
                old={"source_id": source_id}, new={"source_id": None},
            )  # fmt: skip
            conn.execute("UPDATE relations SET source_id = NULL WHERE id = %s", (r["id"],))
        for n in conn.execute(
            "SELECT entity_id FROM notes WHERE source_id = %s", (source_id,)
        ).fetchall():
            _audit_for(
                conn, scope, tool, "update", "entity", str(n["entity_id"]),
                old={"source_id": source_id}, new={"source_id": None},
            )  # fmt: skip
            conn.execute(
                "UPDATE notes SET source_id = NULL WHERE entity_id = %s", (n["entity_id"],)
            )


def _redact_person_rows(conn: psycopg.Connection, person_id: str) -> int:
    """Blank the values of the old audit rows of the person, in the same transaction.

    The rows are the rows about the person, the relation rows with the person at one end,
    the merge rows with the person in the snapshot and the rows of the notes that link
    the person (the GDPR plan, part 7). The rows stay, so the log still shows that a write
    happened. The one exception to the rule that the audit log only grows (migration 0022,
    docs/scopes.md). The count goes in the audit row of the action, with no values.

    The rows of the source of a fact are covered too (the GDPR plan, part 1): the audit row
    of the source of the person and of the source of a relation of the person. A source row
    is the only audit row that holds `obtained_on`, so the key names it without naming the
    tool.
    """
    rows = conn.execute(
        "UPDATE audit_log SET old_values = NULL, new_values = NULL, on_behalf_of = NULL"
        " WHERE (old_values IS NOT NULL OR new_values IS NOT NULL OR on_behalf_of IS NOT NULL)"
        " AND ("
        "(target_type = 'entity' AND target_id = %s::uuid)"
        " OR (target_type = 'relation' AND target_id IN"
        "     (SELECT id FROM relations WHERE subject_id = %s::uuid OR object_id = %s::uuid)"
        "     AND (old_values::jsonb ? 'obtained_on' OR new_values::jsonb ? 'obtained_on'))"
        " OR old_values::text LIKE '%%' || %s || '%%'"
        " OR new_values::text LIKE '%%' || %s || '%%'"
        " OR on_behalf_of::text LIKE '%%' || %s || '%%')"
        " RETURNING id",
        (person_id, person_id, person_id, person_id, person_id, person_id),
    ).fetchall()
    return len(rows)


def delete_person(conn: psycopg.Connection, scope: Scope | None, person_id: str) -> dict:
    """Delete a person (the GDPR plan, part 7).

    The record, the relations and the notes that link the person go. The audit rows of the
    person lose their values in the same transaction (the redact), and the row of the
    delete holds the counts only: no row keeps a value of the person after the call.
    `scope` is the key of the web app, or None for the operator of the CLI.
    """
    if scope is not None:
        scope.require_write()
    pid = _require_person_id(conn, scope, person_id)
    # A delete by a user takes the labels the key can use. The person stays for the
    # other users when a label of another user stays on it. The notes that hold only
    # the taken labels go with the delete; the relations stay. The answer is the same.
    drop, remaining = _labels_to_drop(conn, scope, pid)
    if remaining:
        _remove_entity_labels(conn, scope, pid, drop, "delete_person")
        _drop_person_notes(conn, scope, pid, drop)
        return {"deleted": pid}
    _close_open_erasures(conn, scope, pid)
    note_ids = _note_ids_of(conn, pid)
    # The sources go before the notes: a relation or a note that names the person or one
    # of its notes as its source keeps no broken source (the source has no ON DELETE).
    _clear_sources_of(conn, scope, "delete_person", [pid, *note_ids])
    # The sources of the person and of its relations go, and the redact covers their
    # audit rows (the GDPR plan, part 1).
    _remove_relation_sources_of(conn, pid)
    _remove_sources(conn, "entity", pid)
    for note_id in note_ids:
        _remove_sources(conn, "entity", note_id)
    _note_delete_rows(conn, scope, note_ids)
    changed = _redact_person_rows(conn, pid)
    _audit_for(conn, scope, "redact", "redact", "entity", pid, new={"rows": changed})
    # The row of the delete: no values, only the counts (the decision of the plan review).
    # The data goes with the person: the log keeps no copy of the person.
    rel_count = conn.execute(
        "SELECT count(*) AS n FROM relations WHERE subject_id = %s OR object_id = %s",
        (pid, pid),
    ).fetchone()["n"]
    _audit_for(
        conn, scope, "delete_person", "delete", "entity", pid,
        new={"rows": changed, "relations": rel_count, "notes": len(note_ids)},
    )  # fmt: skip
    if note_ids:
        conn.execute("DELETE FROM entities WHERE id = ANY(%s::uuid[])", (note_ids,))
    conn.execute("DELETE FROM entities WHERE id = %s", (pid,))
    return {"deleted": pid}


def forget_person(
    conn: psycopg.Connection, scope: Scope | None, person_id: str, placeholder: str
) -> dict:
    """Forget a person (the GDPR plan, part 7).

    The person keeps the ID, the placeholder name and the flag `forgotten`. The relations
    stay, without their dates and sources. The names, the aliases, the channels, the
    properties and the notes that link the person go. The audit rows of the person lose
    their values in the same transaction (the redact). No key can write to the person
    after the call, as the write tools enforce.
    """
    if scope is not None:
        scope.require_write()
    pid = _require_person_id(conn, scope, person_id)
    _close_open_erasures(conn, scope, pid)
    placeholder = (placeholder or "").strip()
    if not placeholder:
        raise invalid("A forgotten person needs a placeholder name.")
    row = conn.execute("SELECT forgotten FROM entities WHERE id = %s", (pid,)).fetchone()
    assert row is not None
    if row["forgotten"]:
        raise invalid("This person is already forgotten.")
    note_ids = _note_ids_of(conn, pid)
    # The sources go before the notes, with the person: a relation or a note that names
    # the person or one of its notes as its source keeps no broken source (the source
    # has no ON DELETE).
    _clear_sources_of(conn, scope, "forget_person", [pid, *note_ids])
    # The sources of the person and of its relations go, and the redact covers their
    # audit rows (the GDPR plan, part 1).
    _remove_relation_sources_of(conn, pid)
    _remove_sources(conn, "entity", pid)
    for note_id in note_ids:
        _remove_sources(conn, "entity", note_id)
    _note_delete_rows(conn, scope, note_ids)
    changed = _redact_person_rows(conn, pid)
    _audit_for(conn, scope, "redact", "redact", "entity", pid, new={"rows": changed})
    # The row of the forget: who, when and which person, with no values.
    _audit_for(conn, scope, "forget_person", "forget", "entity", pid)
    # The values go. The ID, the placeholder name and the flag stay. The name parts go
    # with the name (the plan, part B).
    conn.execute(
        "UPDATE entities SET display_name = %s, gender = NULL, birthday = NULL,"
        " death_date = NULL, contacted_on = NULL, given_name = NULL, middle_name = NULL,"
        " family_name = NULL, properties = '{}'::jsonb, forgotten = true, updated_at = now()"
        " WHERE id = %s",
        (placeholder, pid),
    )
    conn.execute("DELETE FROM names WHERE entity_id = %s", (pid,))
    conn.execute("DELETE FROM channels WHERE entity_id = %s", (pid,))
    if note_ids:
        conn.execute("DELETE FROM entities WHERE id = ANY(%s::uuid[])", (note_ids,))
    # The relations stay, without their dates. The sources of the person and of its notes
    # are already cleared, with the audit rows, before the notes went.
    conn.execute(
        "UPDATE relations SET start_date = NULL, end_date = NULL"
        " WHERE subject_id = %s OR object_id = %s",
        (pid, pid),
    )
    return {"forgotten": pid}


def _export_audit_rows(conn: psycopg.Connection, scope: Scope | None, person_id: str) -> list[dict]:
    """The audit rows about the person, for the file of an access request.

    The rows are the rows about the person, the relation rows with the person at one end,
    the merge rows with the person in the snapshot and the rows of the notes that link the
    person. The file holds no data of other people (GDPR article 15(4)): a row whose
    target is the person keeps its values, filtered by the field groups, as now; a merge
    row of the person also gives no ID and no nickname of the merged person, which is the
    data of another person. Every other row (a relation, a merge, a note) gives the time,
    the key, the tool, the action and the target type only, with no values and no target
    ID. A scoped key sees only the rows the leak rule allows (docs/scopes.md).
    """
    from . import audit_values

    rows = conn.execute(
        "SELECT a.at, a.key_id, a.user_id, k.name AS key_name, a.tool, a.action,"
        " a.target_type, a.target_id, a.old_values, a.new_values"
        " FROM audit_log a LEFT JOIN keys k ON k.id = a.key_id"
        " WHERE (a.target_type = 'entity' AND a.target_id = %s::uuid)"
        " OR (a.old_values::text LIKE '%%' || %s || '%%')"
        " OR (a.new_values::text LIKE '%%' || %s || '%%')"
        " ORDER BY a.at, a.tool, a.action",
        (person_id, person_id, person_id),
    ).fetchall()
    out = []
    for row in rows:
        if scope is not None and not audit_values._row_visible(conn, scope, row):
            continue
        entry = {
            "at": row["at"].isoformat(),
            "key": row["key_name"] or "operator",
            "tool": row["tool"],
            "action": row["action"],
            "target_type": row["target_type"],
        }
        own = row["target_type"] == "entity" and str(row["target_id"]) == person_id
        if own:
            # The row of the person: the values, filtered by the field groups, as now.
            entry["target_id"] = person_id
            for key, col in (("old", row["old_values"]), ("new", row["new_values"])):
                # The label names of the row resolve among the labels of the user of
                # the row (migration 0030). A row without a user keeps the global
                # lookup: the operator rows of an old delete or forget.
                values = audit_values._filter_values(conn, scope, col, row.get("user_id"))
                if row["tool"] == "merge_person" and isinstance(values, dict):
                    # The merge row of the person names the merged person, and the file
                    # holds no data of other people (GDPR article 15(4)).
                    values = {
                        k: v for k, v in values.items() if k not in ("merged_id", "nickname_added")
                    }
                entry[key] = values
        # Every other row holds no values and no target ID: it can name another person
        # (the other end of a relation, the merged person), and the file must not.
        out.append(entry)
    return out


def export_person(conn: psycopg.Connection, scope: Scope | None, person_id: str) -> dict:
    """The file of an access request (the GDPR plan, part 7).

    One dict with each value of the person, the notes about the person, the relations, the
    sources of the values (part 1) and the audit rows about the person. It holds only what
    the key of the web app sees, or everything for the operator of the CLI (`scope` is
    None). The leak rule, the note rule and the field groups hold. The file holds no data
    of other people (GDPR article 15(4)): a relation entry gives only the name of the
    other end, and the audit part holds no value of another person.
    """
    pid = _require_person_id(conn, scope, person_id)
    s = scope if scope is not None else _operator_scope(conn)
    data = get_person(conn, s, pid, ["relations", "household", "channels", "notes"])
    person = dict(data["person"])
    if "channels" in data:
        person["channels"] = data["channels"]
    # The relations stay as get_person gives them, except the other end: the file gives
    # only the name of the other end, no more (GDPR article 15(4)).
    relations = []
    for rel in data.get("relations", []):
        entry = dict(rel)
        other = entry.get("other") or {}
        entry["other"] = {"name": other.get("name")}
        relations.append(entry)
    # Each value with its source (the GDPR plan, part 1): the source row of each value the
    # key sees, with the url and the purpose, which get_person holds back. A source row
    # names no other person, so the file keeps no data of other people. The notice of
    # each source goes with it (part 3).
    sources = [
        {
            "field": r["field"],
            "item": r["item"],
            "kind": r["kind"],
            "url": r["url"],
            "purpose": r["purpose"],
            "obtained_on": r["obtained_on"].isoformat(),
            "status": r["status"],
            "notice_due": r["notice_due"].isoformat() if r["notice_due"] else None,
            "notice_given_on": r["notice_given_on"].isoformat() if r["notice_given_on"] else None,
        }
        for r in _source_rows_for(conn, s, pid)
    ]
    return {
        "person": person,
        "relations": relations,
        "households": data.get("households", []),
        "notes": data.get("notes", []),
        "sources": sources,
        "audit": _export_audit_rows(conn, scope, pid),
    }


# --- suggestions (the feedback flow, docs/plans/done/feedback-plan.md) ---

# A new type comes with a migration of the check in proposals, not with a new tool.
SUGGESTION_TYPES = (
    "category",
    "missing_tool",
    "data_correction",
    "unclear_description",
    "erasure_request",
)

# The words of the review page. The page posts a word, and the store keeps the same word.
_DECISIONS = {"accept": "accepted", "decline": "declined", "close": "closed"}

_PROPOSAL_COLS = (
    "p.id, p.kind, p.suggestion_type, p.text, p.label_id, p.status, p.created_at, "
    "k.name AS key_name"
)


def _suggestion_links(conn: psycopg.Connection, proposal_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT entity_id FROM proposal_links WHERE proposal_id = %s", (proposal_id,)
    ).fetchall()
    return [str(r["entity_id"]) for r in rows]


def _split_proposal_visibility(conn: psycopg.Connection, scope: Scope, rows: list[Row]):
    """Apply the note rule to the rows of a proposal (docs/plans/done/feedback-plan.md).

    A row with a link is visible only if the key sees each linked entity. A row without a
    link is visible only if the key holds the label of the row. A hidden row is absent.
    It is not in a count, a list or a page.

    Return the visible rows, the visible entities by ID and the linked IDs by row ID.
    """
    if not rows:
        return [], {}, {}
    ids = [str(r["id"]) for r in rows]
    link_rows = conn.execute(
        "SELECT proposal_id, entity_id FROM proposal_links WHERE proposal_id = ANY(%s::uuid[])",
        (ids,),
    ).fetchall()
    links_by: dict[str, list[str]] = {pid: [] for pid in ids}
    entity_ids: set[str] = set()
    for link in link_rows:
        links_by[str(link["proposal_id"])].append(str(link["entity_id"]))
        entity_ids.add(str(link["entity_id"]))
    visible = _visible_entities(conn, scope, sorted(entity_ids))
    out = []
    for row in rows:
        links = links_by[str(row["id"])]
        if links and any(eid not in visible for eid in links):
            continue
        if not links and str(row["label_id"]) not in scope.label_ids:
            continue
        out.append(row)
    return out, visible, links_by


def _get_visible_proposal(conn: psycopg.Connection, scope: Scope, proposal_id: str) -> Row:
    """The row of a proposal, or not_found for an ID that the scope does not see."""
    if not _is_uuid(proposal_id):
        raise not_found()
    row = conn.execute(
        # SQL: only constants of the code go into this string.
        f"SELECT {_PROPOSAL_COLS} FROM proposals p JOIN keys k ON k.id = p.created_by"  # noqa: S608
        " WHERE p.id = %s",
        (proposal_id,),
    ).fetchone()
    if row is None:
        raise not_found()
    visible_rows, _, _ = _split_proposal_visibility(conn, scope, [row])
    if not visible_rows:
        raise not_found()
    return row


def suggest(
    conn: psycopg.Connection,
    scope: Scope,
    type_: str,
    text: str,
    linked_ids: list[str] | None = None,
) -> dict:
    """Send a suggestion to the admin (docs/plans/done/feedback-plan.md).

    A repeat call does not make a double. An open suggestion of the same key with the same
    type, text and links returns the existing row with `created` false.

    A bot that has no word for a place stores the place with the category `other` and sends
    a suggestion of the type `category` with the word in `text` and the place in
    `linked_ids`.
    """
    scope.require_write()
    if scope.default_label_id is None:
        raise invalid("This key has no default label for the suggestion.")
    if type_ not in SUGGESTION_TYPES:
        raise invalid("Unknown suggestion type. Use one of: " + ", ".join(SUGGESTION_TYPES) + ".")
    text = (text or "").strip()
    if not text:
        raise invalid("The text is empty.")
    if len(text) > 1000:
        raise invalid("The text is longer than 1000 characters.")
    if type_ == "category":
        word = text.lower()
        if not _CATEGORY_RE.match(word):
            raise invalid(
                "The 'text' of a category suggestion must be one word in the category form. "
                "For example: 'swimming_school'."
            )
        text = word
    linked_ids = [str(i) for i in dict.fromkeys(linked_ids or [])]
    found = _visible_entities(conn, scope, linked_ids)
    if any(i not in found for i in linked_ids):
        raise not_found()
    # People, places and events only. A note that a bot deletes later would remove the
    # link, and a suggestion that loses its last link falls back to its label.
    if any(found[i]["type"] not in ("person", "place", "event") for i in linked_ids):
        raise invalid("The 'linked_ids' hold people, places and events only. Remove the note ID.")
    # The erasure request of part 7 of the GDPR plan names the person: the bot links the
    # person that asks for the delete, and the due list shows the item on that person.
    if type_ == "erasure_request" and not any(found[i]["type"] == "person" for i in linked_ids):
        raise invalid("An erasure request needs the person in 'linked_ids'.")
    row = conn.execute(
        "SELECT id FROM proposals WHERE created_by = %s AND kind = 'suggestion'"
        " AND suggestion_type = %s AND text = %s AND status = 'open'"
        " AND coalesce((SELECT array_agg(entity_id ORDER BY entity_id) FROM proposal_links"
        "               WHERE proposal_id = proposals.id), '{}'::uuid[]) = %s::uuid[]",
        (scope.key_id, type_, text, sorted(linked_ids)),
    ).fetchone()
    if row is not None:
        return _suggest_out(type_, text, str(row["id"]), linked_ids, found, created=False)
    new_id = conn.execute(
        "INSERT INTO proposals (kind, suggestion_type, text, label_id, created_by)"
        " VALUES ('suggestion', %s, %s, %s, %s) RETURNING id",
        (type_, text, scope.default_label_id, scope.key_id),
    ).fetchone()["id"]
    for entity_id in linked_ids:
        conn.execute(
            "INSERT INTO proposal_links (proposal_id, entity_id) VALUES (%s, %s)",
            (new_id, entity_id),
        )
    _audit(
        conn, scope, "suggest", "create", "proposal", str(new_id),
        new={"type": type_, "text": text, "linked": linked_ids},
    )  # fmt: skip
    return _suggest_out(type_, text, str(new_id), linked_ids, found, created=True)


def _suggest_out(
    type_: str,
    text: str,
    proposal_id: str,
    linked_ids: list[str],
    found: dict[str, Row],
    created: bool,
) -> dict:
    return {
        "created": created,
        "suggestion": {
            "id": proposal_id,
            "type": type_,
            "text": text,
            "status": "open",
            "linked": [_ref(found[i]) for i in linked_ids],
        },
    }


def list_proposals(
    conn: psycopg.Connection,
    scope: Scope,
    kind: str | None = None,
    status: str | None = "open",
    limit: int = 50,
) -> list[dict]:
    """The proposals that the key may see, newest first (the note rule applies)."""
    rows = conn.execute(
        # SQL: only constants of the code go into this string.
        f"SELECT {_PROPOSAL_COLS} FROM proposals p JOIN keys k ON k.id = p.created_by"  # noqa: S608
        " WHERE (%(status)s::text IS NULL OR p.status = %(status)s)"
        " AND (%(kind)s::text IS NULL OR p.kind = %(kind)s)"
        " ORDER BY p.created_at DESC, p.id DESC LIMIT %(limit)s",
        _params(scope, status=status, kind=kind, limit=limit),
    ).fetchall()
    visible_rows, visible, links_by = _split_proposal_visibility(conn, scope, rows)
    out = []
    for row in visible_rows:
        links = links_by[str(row["id"])]
        out.append(
            {
                "id": str(row["id"]),
                "kind": row["kind"],
                "type": row["suggestion_type"],
                "text": row["text"],
                "status": row["status"],
                "key": row["key_name"],
                "created_at": row["created_at"].isoformat() if row["created_at"] else None,
                "linked": [_ref(visible[eid]) for eid in links],
            }
        )
    return out


def resolve_proposal(
    conn: psycopg.Connection, scope: Scope, proposal_id: str, decision: str
) -> dict:
    """Decide one open proposal: accept, decline or close.

    The web review page calls it. Later, the MCP tool `resolve_proposal` calls the same
    function (docs/plans/done/feedback-plan.md). On an accept of a category suggestion, the
    word goes to the list and to the waiting places.
    """
    if decision not in _DECISIONS:
        raise invalid("The decision must be accept, decline or close.")
    scope.require_write()
    row = _get_visible_proposal(conn, scope, proposal_id)
    if row["status"] != "open":
        raise invalid("The suggestion is decided. It cannot be decided again.")
    new_status = _DECISIONS[decision]
    if new_status == "accepted" and row["suggestion_type"] == "category":
        _apply_category(conn, scope, row["text"], _proposal_place_ids(conn, scope, str(row["id"])))
    conn.execute(
        "UPDATE proposals SET status = %s, resolved_by = %s, resolved_at = now() WHERE id = %s",
        (new_status, scope.key_id, row["id"]),
    )
    _audit(
        conn, scope, "resolve_proposal", "update", "proposal", str(row["id"]),
        old={"status": "open"},
        new={"status": new_status, "resolved_by": str(scope.key_id)},
    )  # fmt: skip
    return {"id": str(row["id"]), "status": new_status}


def _proposal_place_ids(conn: psycopg.Connection, scope: Scope, proposal_id: str) -> list[str]:
    """The linked places of a proposal that the scope sees."""
    links = _suggestion_links(conn, proposal_id)
    found = _visible_entities(conn, scope, links, "place")
    return [i for i in links if i in found]


def _apply_category(
    conn: psycopg.Connection, scope: Scope, word: str, place_ids: list[str]
) -> None:
    """Give the word to the waiting places (the plan, section 8).

    The word resolves to a term (section 4). If it covers no term, the accept adds a term
    with the code and the English label set to the word. A waiting place has the category
    `other` or no category. A place with another category keeps it.
    """
    if vocabulary.resolve(conn, "place_category", word) is None:
        add_category(conn, scope, word)
    for place_id in place_ids:
        place = _one_visible(conn, scope, place_id, "place")
        if (place["properties"] or {}).get("category") in (None, "other"):
            set_place(conn, scope, place_id, category=word)


def apply_category_word(conn: psycopg.Connection, scope: Scope, word: str) -> dict:
    """The one click of the Categories page.

    Add the word to the list, give it to the waiting places and accept all open category
    suggestions of the word.
    """
    scope.require_write()
    word = (word or "").strip().lower()
    if not _CATEGORY_RE.match(word):
        raise invalid("The word is not in the category form, for example 'swimming_school'.")
    rows = conn.execute(
        # SQL: only constants of the code go into this string.
        f"SELECT {_PROPOSAL_COLS} FROM proposals p JOIN keys k ON k.id = p.created_by"  # noqa: S608
        " WHERE p.kind = 'suggestion' AND p.suggestion_type = 'category'"
        " AND p.status = 'open' AND p.text = %s ORDER BY p.created_at DESC, p.id DESC",
        (word,),
    ).fetchall()
    visible_rows, _, _ = _split_proposal_visibility(conn, scope, rows)
    if not visible_rows:
        raise not_found()
    place_ids: list[str] = []
    for row in visible_rows:
        for place_id in _proposal_place_ids(conn, scope, str(row["id"])):
            if place_id not in place_ids:
                place_ids.append(place_id)
    _apply_category(conn, scope, word, place_ids)
    for row in visible_rows:
        conn.execute(
            "UPDATE proposals SET status = 'accepted', resolved_by = %s, resolved_at = now()"
            " WHERE id = %s",
            (scope.key_id, row["id"]),
        )
        _audit(
            conn, scope, "resolve_proposal", "update", "proposal", str(row["id"]),
            old={"status": "open"},
            new={"status": "accepted", "resolved_by": str(scope.key_id)},
        )  # fmt: skip
    return {"word": word, "accepted": len(visible_rows), "places": len(place_ids)}


def list_category_suggestions(
    conn: psycopg.Connection, scope: Scope, limit: int = 50
) -> list[dict]:
    """The open category suggestions grouped by word, with the waiting places.

    A waiting place has the category `other` or no category. A place that the scope does
    not see is not in the list and not in the count (the leak rule).
    """
    rows = conn.execute(
        # SQL: only constants of the code go into this string.
        f"SELECT {_PROPOSAL_COLS} FROM proposals p JOIN keys k ON k.id = p.created_by"  # noqa: S608
        " WHERE p.kind = 'suggestion' AND p.suggestion_type = 'category'"
        " AND p.status = 'open' ORDER BY p.created_at DESC, p.id DESC LIMIT %(limit)s",
        _params(scope, limit=limit),
    ).fetchall()
    visible_rows, visible, links_by = _split_proposal_visibility(conn, scope, rows)
    groups: dict[str, dict] = {}
    for row in visible_rows:
        group = groups.setdefault(
            row["text"], {"word": row["text"], "count": 0, "waiting": [], "seen": set()}
        )
        group["count"] += 1
        for eid in links_by[str(row["id"])]:
            if eid in group["seen"]:
                continue
            entity = visible.get(eid)
            if entity is None or entity["type"] != "place":
                continue
            if (entity["properties"] or {}).get("category") not in (None, "other"):
                continue
            group["seen"].add(eid)
            group["waiting"].append(_ref(entity))
    out = []
    for group in groups.values():
        group.pop("seen")
        group["waiting"].sort(key=lambda p: (p["name"] or "").lower())
        out.append(group)
    out.sort(key=lambda g: g["word"])
    return out
