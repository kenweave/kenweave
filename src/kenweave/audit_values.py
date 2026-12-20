"""The visibility and the value filter of the audit rows, shared by the core.

The audit summary (the paid feature in ``ee/``) and the GDPR export of a person (the
core) show the same rows with the same rule: a row about a record the key cannot see
does not show, and the values of a row hold the field groups of the viewer only. This
module holds that rule, so the core keeps it, and ``ee/`` imports it. The core never
imports from ``ee/`` (part 3 of the open-source release plan).
"""

from __future__ import annotations

import uuid

from .scope import VISIBLE_CTE, Scope
from .service import _PERSON_FIELDS

# The field group a value key needs to show in the detail. The map holds every field
# group of the store: address, notes, properties, relations, channels, birthday, gender.
# A value without a group shows to every key that sees the row: the name, the description,
# the structure of a relation row, the counts of a merge.
_GROUPS = {
    **_PERSON_FIELDS,
    # The structure of a relation row and the lists of a merge snapshot.
    "subject_id": "relations",
    "object_id": "relations",
    "predicate": "relations",
    "qualifier": "relations",
    "role": "relations",
    "start_date": "relations",
    "end_date": "relations",
    "relations": "relations",
    # The note and the place.
    "text": "notes",
    "notes": "notes",
    "address": "address",
    "channels": "channels",
    # The day of the last contact and the day of the notice go with the properties, as
    # last_contact shows (the GDPR plan, parts 3 and 4).
    "contacted_on": "properties",
    "given_on": "properties",
    # The words and the counts of a row: no group, they show to every key.
    "type": None,
    "description": None,
    "category": None,
    "labels": None,
    "names": None,
    "linked": None,
    "source_id": None,
    "date": None,
    "status": None,
    "code": None,
    "resolved_by": None,
    "merged_id": None,
    "nickname_added": None,
    "labels_added": None,
    "channel": None,
    "notices": None,
    # The numbers and the flag of the policy of a label (the GDPR plan, part 2): a
    # setting of the label, not a value of a person.
    "review_no_contact_days": None,
    "review_web_days": None,
    "notice_days": None,
    "lookup_needs_purpose": None,
    "policy_url": None,
}


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
        return True
    except ValueError, AttributeError, TypeError:
        return False


def _has_group(scope: Scope | None, group: str) -> bool:
    """True when the viewer may read the group. The operator of the CLI reads all."""
    return scope is None or group in scope.fields


def _entity_visible(conn, scope: Scope | None, entity_id: str) -> bool:
    """The normal rule: the label rule, the note rule, from the vis CTE of the scope."""
    if scope is None:
        # The operator of the CLI sees all that exists.
        return (
            conn.execute("SELECT 1 FROM entities WHERE id = %s", (entity_id,)).fetchone()
            is not None
        )
    row = conn.execute(
        # SQL: only the constant of the vis CTE of the scope goes into this string.
        f"WITH {VISIBLE_CTE} SELECT 1 FROM vis WHERE vis.id = %(id)s",  # noqa: S608
        {"labels": list(scope.label_ids), "id": entity_id},
    ).fetchone()
    return row is not None


def _label_ids(conn, raw: list, user_id: str | None = None) -> list[str]:
    """Resolve the entries of a row to label ids. The rows store names or ids.

    A name resolves among the labels of the user of the row when the row has a user
    (migration 0030: two users can each have a private `work` label). A row without a
    user keeps the global lookup: the old operator rows of a delete or a forget hold
    names and no user.
    """
    ids = [str(x) for x in raw if _is_uuid(str(x))]
    names = [str(x) for x in raw if not _is_uuid(str(x))]
    if names:
        if user_id is not None:
            rows = conn.execute(
                "SELECT e.id FROM entities e JOIN label_access la ON la.label_id = e.id"
                " WHERE e.type = 'label' AND la.owner_id = %s AND e.display_name = ANY(%s)",
                (user_id, names),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id FROM entities WHERE type = 'label' AND display_name = ANY(%s)",
                (names,),
            ).fetchall()
        ids.extend(str(r["id"]) for r in rows)
    return ids


def _resolve_labels(conn, scope: Scope | None, raw: list, user_id: str | None = None) -> list[str]:
    """The labels of a row, resolved to names, with the labels the viewer holds only.

    A name that resolves to no label is left out: the store does not guess.
    """
    ids = _label_ids(conn, raw, user_id)
    if scope is not None:
        held = set(scope.label_ids)
        ids = [i for i in ids if i in held]
    if not ids:
        return []
    rows = conn.execute(
        "SELECT display_name FROM entities WHERE type = 'label' AND id = ANY(%s)", (ids,)
    ).fetchall()
    return [r["display_name"] for r in rows]


def _gone_visible(
    conn, scope: Scope | None, old_values: dict | None, user_id: str | None = None
) -> bool:
    """The leak rule for a record that is gone: the viewer holds one of its labels.

    The labels come from the `old_values` of the row, as the delete of a place, the
    delete of a note and the merge store them. A row that holds no labels shows to no
    key: the store does not guess.
    """
    if scope is None:
        # The operator of the CLI sees the gone rows too.
        return True
    if not old_values:
        return False
    raw = old_values.get("labels")
    if not raw:
        return False
    held = set(scope.label_ids)
    return any(i in held for i in _label_ids(conn, raw, user_id))


def _relation_visible(
    conn, scope: Scope | None, subject_id: str | None, object_id: str | None
) -> bool:
    """The leak rule of the plan: a relation row needs both ends visible.

    One visible end is not enough: the row names the other end too, and a key that does
    not see it sees no row, for a live relation and for a gone one.
    """
    if not subject_id or not object_id:
        return False
    return _entity_visible(conn, scope, subject_id) and _entity_visible(conn, scope, object_id)


def _entity_exists(conn, entity_id: str) -> bool:
    return conn.execute("SELECT 1 FROM entities WHERE id = %s", (entity_id,)).fetchone() is not None


def _row_visible(conn, scope: Scope | None, row) -> bool:
    """The leak rule for a row: a row about a record the key cannot see does not show.

    The label names of the row resolve among the labels of the user of the row
    (migration 0030). The row query selects `user_id`; a row without it, or a row of
    the operator, keeps the global lookup.
    """
    if scope is None:
        # The operator of the CLI sees every row, gone records included.
        return True
    user_id = row.get("user_id") if isinstance(row, dict) else None
    if row["target_type"] == "relation":
        # The row holds the ends. For a row that is gone, the ends live on.
        source = row["new_values"] if row["action"] in ("create", "update") else row["old_values"]
        if not source:
            return False
        return _relation_visible(conn, scope, source.get("subject_id"), source.get("object_id"))
    if _entity_exists(conn, row["target_id"]):
        return _entity_visible(conn, scope, row["target_id"])
    # The record is gone. The row shows with the labels it holds, or not at all.
    return row["action"] == "delete" and _gone_visible(conn, scope, row["old_values"], user_id)


def _filter_values(conn, scope: Scope | None, values, user_id: str | None = None) -> dict | None:
    """The values of a row for the detail, with the field groups of the viewer.

    Every value key maps to a field group, or to no group (the words and the counts).
    The objects `properties` and `person` (the merge snapshot) filter their keys with
    the same map. A value key that is not in the map stays out for a scoped viewer,
    whatever its type: fail closed, so a new field stays hidden until someone maps it.
    The label names resolve among the labels of the user of the row (migration 0030).
    The operator sees everything.
    """
    if scope is None or not isinstance(values, dict):
        return values
    out: dict = {}
    for key, value in values.items():
        if isinstance(value, dict):
            if key in ("properties", "person"):
                out[key] = _filter_values(conn, scope, value, user_id)
            elif key == "address" and _has_group(scope, "address"):
                # The sub-fields of an address all belong to the address group.
                out[key] = value
            # A group the key does not hold, or an object that is not mapped: it stays
            # out, so a new field stays hidden until someone maps it.
        elif key in _GROUPS and (_GROUPS[key] is None or _has_group(scope, _GROUPS[key])):
            out[key] = value
        # A key that is not in the map stays out, whatever its type: fail closed.
    if isinstance(out.get("labels"), list):
        out["labels"] = _resolve_labels(conn, scope, out["labels"], user_id)
    return out


__all__ = [
    "_GROUPS",
    "_is_uuid",
    "_has_group",
    "_entity_visible",
    "_label_ids",
    "_resolve_labels",
    "_gone_visible",
    "_relation_visible",
    "_entity_exists",
    "_row_visible",
    "_filter_values",
]
