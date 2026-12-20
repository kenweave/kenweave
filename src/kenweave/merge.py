"""`merge_person`: make one record of two records of the same person.

See docs/plans/done/phase-1-plan.md, section 7. The call reads everything first and decides if
there is a conflict. Only if there is none does it write. All writes are in one transaction.
"""

import datetime as dt
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from .errors import invalid, not_found
from .scope import VISIBLE_CTE, Scope
from .service import _audit, _params, _ref, _refuse_forgotten, _visible_entities

REQUIRED_FIELDS = ("gender", "birthday", "channels", "relations", "notes")
RESOLVABLE = (
    "name",
    "given_name",
    "middle_name",
    "family_name",
    "gender",
    "birthday",
    "description",
    "relations",
)
_RELATION_FIELDS = ("qualifier", "role", "end_date", "source_id")


def _text(value: Any) -> str | None:
    return None if value is None else str(value)


def _same_birthday(a: str, b: str) -> bool:
    """A date with a year and a `--MM-DD` value are the same if the month and day agree."""
    return (
        a == b or (a.startswith("--") and a[2:] == b[5:]) or (b.startswith("--") and b[2:] == a[5:])
    )


def _person_values(row: dict) -> dict[str, str | None]:
    props = row["properties"] or {}
    birthday = row["birthday"].isoformat() if row["birthday"] else props.get("birthday_no_year")
    return {
        "name": row["name"],
        "given_name": row["given_name"],
        "middle_name": row["middle_name"],
        "family_name": row["family_name"],
        "gender": row["gender"],
        "birthday": birthday,
        "description": props.get("description"),
    }


def _field_conflicts(
    conn: psycopg.Connection, keep: dict[str, Any], merge: dict[str, Any], resolve: dict[str, str]
) -> tuple[dict[str, str | None], list[dict]]:
    """Return the final value of each field and the conflicts that `resolve` does not settle."""
    final: dict[str, str | None] = {}
    conflicts: list[dict] = []
    for field in (
        "name",
        "given_name",
        "middle_name",
        "family_name",
        "gender",
        "birthday",
        "description",
    ):
        a, b = keep[field], merge[field]
        if a is None or b is None:
            final[field] = a if a is not None else b
            continue
        if field == "name":
            same = conn.execute(
                "SELECT public.people_norm(%s) = public.people_norm(%s) AS same", (a, b)
            ).fetchone()["same"]
        elif field == "birthday":
            same = _same_birthday(a, b)
        else:
            same = a == b
        if same:
            # A date with a year is better than a birthday without a year.
            final[field] = b if field == "birthday" and a.startswith("--") else a
        elif resolve.get(field):
            final[field] = a if resolve[field] == "keep" else b
        else:
            final[field] = a
            conflicts.append({"field": field, "keep": a, "merge": b})
    return final, conflicts


def _read_conflicts(
    conn: psycopg.Connection,
    scope: Scope,
    keep_row: dict[str, Any],
    merge_row: dict[str, Any],
    resolve: dict[str, str],
) -> dict[str, Any]:
    """The read part of a merge, without a write.

    `merge_person` and `merge_preview` both use this read, so the two use the same rules.
    The result has the final value of each field, the conflicts that `resolve` does not
    settle, and for the write: the relations between the two records, the moves and the
    duplicates with the fields they fill.
    """
    final, conflicts = _field_conflicts(
        conn, _person_values(keep_row), _person_values(merge_row), resolve
    )
    keep_id, merge_id = str(keep_row["id"]), str(merge_row["id"])
    pairs = {
        r["predicate"]: r["is_symmetric"]
        for r in conn.execute("SELECT predicate, is_symmetric FROM reverse_pairs")
    }
    rows = conn.execute(
        "SELECT * FROM relations WHERE subject_id IN (%(k)s, %(m)s) OR object_id IN (%(k)s, %(m)s)",
        {"k": keep_id, "m": merge_id},
    ).fetchall()
    ends = {keep_id, merge_id}
    between = [r for r in rows if {str(r["subject_id"]), str(r["object_id"])} == ends]
    keep_rows = {
        (str(r["subject_id"]), r["predicate"], str(r["object_id"]), r["start_date"]): r
        for r in rows
        if r not in between and keep_id in (str(r["subject_id"]), str(r["object_id"]))
    }
    merge_rows = [
        r
        for r in rows
        if r not in between and merge_id in (str(r["subject_id"]), str(r["object_id"]))
    ]
    others = {
        str(r["object_id"] if str(r["subject_id"]) == merge_id else r["subject_id"])
        for r in merge_rows
    }
    visible_others = set(_visible_entities(conn, scope, sorted(others)))

    moves: list[tuple[dict, str, str]] = []  # (row, new subject, new object)
    duplicates: list[tuple[dict, dict, dict]] = []  # (merge row, keep row, fills)
    for r in merge_rows:
        subj = keep_id if str(r["subject_id"]) == merge_id else str(r["subject_id"])
        obj = keep_id if str(r["object_id"]) == merge_id else str(r["object_id"])
        if pairs[r["predicate"]] and subj > obj:
            subj, obj = obj, subj
        twin = keep_rows.get((subj, r["predicate"], obj, r["start_date"]))
        if twin is None:
            moves.append((r, subj, obj))
            continue
        other = obj if subj == keep_id else subj
        fills: dict[str, Any] = {}
        for field in _RELATION_FIELDS:
            a, b = twin[field], r[field]
            if str(b) == merge_id:
                b = keep_id
            if b is None or _text(a) == _text(b):
                continue
            if a is None:
                fills[field] = b
            elif other not in visible_others:
                continue  # The bot cannot choose about a person that it cannot see.
            elif resolve.get("relations") == "merge":
                fills[field] = b
            elif resolve.get("relations") != "keep":
                conflicts.append(
                    {
                        "field": "relations",
                        "predicate": r["predicate"],
                        "other": _ref(_visible_entities(conn, scope, [other])[other]),
                        "relation_field": field,
                        "keep": _text(a),
                        "merge": _text(b),
                    }
                )
        duplicates.append((r, twin, fills))
    return {
        "final": final,
        "conflicts": conflicts,
        "visible_others": visible_others,
        "between": between,
        "moves": moves,
        "duplicates": duplicates,
    }


def _refuse_other_labels(conn: psycopg.Connection, scope: Scope, merge_id: str) -> None:
    """Plan line 117 of the multi-user plan (step 3): the staying record gets only
    the labels of the merged record that the key holds. A merge where the merged
    record has other labels waits for the proposals of a later plan. Until then the
    store refuses it with the same answer as a hidden record, so the answer shows no
    label that the key does not hold. One helper for merge_person and merge_preview.
    """
    row = conn.execute(
        "SELECT 1 FROM entity_labels WHERE entity_id = %s"
        " AND NOT (label_id = ANY(%s::uuid[])) LIMIT 1",
        (merge_id, list(scope.label_ids)),
    ).fetchone()
    if row is not None:
        raise not_found()


def merge_preview(
    conn: psycopg.Connection, scope: Scope, keep_id: str, merge_id: str
) -> list[dict]:
    """The conflicts of a merge, without a write. The web app shows them before the merge.

    The read is open to a read-only key too: both records must be visible, and the values
    are on the person pages of the same key.
    """
    for group in REQUIRED_FIELDS:
        scope.require_field(group)
    if keep_id == merge_id:
        raise invalid(
            "The 'keep_id' and the 'merge_id' are the same record. Give two different records."
        )
    found = _visible_entities(conn, scope, [keep_id, merge_id], "person")
    if keep_id not in found or merge_id not in found:
        raise not_found()
    _refuse_other_labels(conn, scope, merge_id)
    return _read_conflicts(conn, scope, found[keep_id], found[merge_id], {})["conflicts"]


def merge_person(
    conn: psycopg.Connection,
    scope: Scope,
    keep_id: str,
    merge_id: str,
    resolve: dict[str, str] | None = None,
) -> dict:
    scope.require_write()
    for group in REQUIRED_FIELDS:
        scope.require_field(group)
    resolve = resolve or {}
    for field, choice in resolve.items():
        if field not in RESOLVABLE or choice not in ("keep", "merge"):
            raise invalid(f"'resolve' maps a field ({', '.join(RESOLVABLE)}) to 'keep' or 'merge'.")
    if keep_id == merge_id:
        raise invalid(
            "The 'keep_id' and the 'merge_id' are the same record. Give two different records."
        )
    found = _visible_entities(conn, scope, [keep_id, merge_id], "person")
    if keep_id not in found or merge_id not in found:
        raise not_found()
    keep_row, merge_row = found[keep_id], found[merge_id]
    _refuse_forgotten(conn, keep_id, merge_id)
    _refuse_other_labels(conn, scope, merge_id)
    read = _read_conflicts(conn, scope, keep_row, merge_row, resolve)
    if read["conflicts"]:
        return {"status": "conflict", "conflicts": read["conflicts"]}
    final, visible_others = read["final"], read["visible_others"]
    between, moves, duplicates = read["between"], read["moves"], read["duplicates"]

    # --- read: the rest, and the counts that the key may see ---
    names = conn.execute(
        "SELECT id, name, language, kind FROM names WHERE entity_id = %s", (merge_id,)
    ).fetchall()
    channels = conn.execute(
        "SELECT kind, value, preferred FROM channels WHERE entity_id = %s", (merge_id,)
    ).fetchall()
    note_ids = [
        str(r["note_id"])
        for r in conn.execute("SELECT note_id FROM note_links WHERE entity_id = %s", (merge_id,))
    ]
    visible_notes = conn.execute(
        # SQL: only constants of the code go into this string.
        f"WITH {VISIBLE_CTE} SELECT id FROM vis WHERE id = ANY(%(ids)s::uuid[])",  # noqa: S608
        _params(scope, ids=note_ids),
    ).fetchall()
    merge_labels = [
        str(r["label_id"])
        for r in conn.execute(
            "SELECT label_id FROM entity_labels WHERE entity_id = %s", (merge_id,)
        )
    ]
    held = [x for x in merge_labels if x in scope.label_ids]
    snapshot = {
        "person": {k: (v.isoformat() if isinstance(v, dt.date) else v) for k, v in {
            "name": merge_row["name"], "gender": merge_row["gender"],
            "given_name": merge_row["given_name"], "middle_name": merge_row["middle_name"],
            "family_name": merge_row["family_name"],
            "birthday": merge_row["birthday"], "death_date": merge_row["death_date"],
            "contacted_on": merge_row["contact"], "properties": merge_row["properties"],
        }.items()},
        "names": [dict(n, id=str(n["id"])) for n in names],
        "channels": [dict(c) for c in channels],
        "labels": merge_labels,
        "relations": [
            str(r["id"]) for r in [x for x, _, _ in moves] + [x for x, _, _ in duplicates] + between
        ],
        "notes": note_ids,
    }  # fmt: skip

    # --- write ---
    keep_props = dict(keep_row["properties"] or {})
    merge_props = dict(merge_row["properties"] or {})
    old_fields = {k: v for k, v in _person_values(keep_row).items() if v != final[k]}
    # The day of the last contact: the record that stays keeps the latest of the two days
    # (the GDPR plan, part 4).
    contact = keep_row["contact"]
    if merge_row["contact"] and (contact is None or merge_row["contact"] > contact):
        contact = merge_row["contact"]
    contact_moved = contact != keep_row["contact"]
    for key, value in merge_props.items():
        if key not in ("description", "birthday_no_year", "died") and key not in keep_props:
            keep_props[key] = value
    # The death: the staying record keeps its own. It takes the death of the merged record
    # only if it has none. The store keeps a date or a year, never both, so the two fields
    # move together.
    death_date = keep_row["death_date"]
    if not (death_date or keep_props.get("died")):
        death_date = merge_row["death_date"]
        keep_props.pop("died", None)
        if merge_props.get("died") and not death_date:
            keep_props["died"] = merge_props["died"]
    if final["description"]:
        keep_props["description"] = final["description"]
    birthday_date = None
    keep_props.pop("birthday_no_year", None)
    if final["birthday"]:
        if final["birthday"].startswith("--"):
            keep_props["birthday_no_year"] = final["birthday"]
        else:
            birthday_date = dt.date.fromisoformat(final["birthday"])

    # The name that loses a conflict stays as a nickname, so that a search still finds it.
    loser_name = None
    names_in = (keep_row["name"], merge_row["name"])
    if all(names_in) and final["name"] in names_in:
        other_name = names_in[1] if final["name"] == names_in[0] else names_in[0]
        differs = conn.execute(
            "SELECT public.people_norm(%s) <> public.people_norm(%s) AS differs",
            (other_name, final["name"]),
        ).fetchone()["differs"]
        loser_name = other_name if differs else None

    # The merged record and the staying one can each have a vCard UID. The staying one wins.
    conn.execute(
        "UPDATE entities SET display_name = %s, gender = %s, birthday = %s, death_date = %s,"
        " given_name = %s, middle_name = %s, family_name = %s, properties = %s,"
        " updated_at = now() WHERE id = %s",
        (
            final["name"],
            final["gender"],
            birthday_date,
            death_date,
            final["given_name"],
            final["middle_name"],
            final["family_name"],
            Jsonb(keep_props),
            keep_id,
        ),
    )
    if contact_moved:
        conn.execute("UPDATE entities SET contacted_on = %s WHERE id = %s", (contact, keep_id))

    for r, twin, fills in duplicates:
        _audit(
            conn, scope, "merge_person", "delete", "relation", str(r["id"]),
            old={k: v for k, v in r.items() if k != "id"},
        )  # fmt: skip
        conn.execute("DELETE FROM relations WHERE id = %s", (r["id"],))
        if fills:
            # The column names come from the fixed list `_RELATION_FIELDS`.
            sets = ", ".join(f"{k} = %({k})s" for k in fills)
            conn.execute(
                # SQL: the column names come from a fixed list. The values are parameters.
                f"UPDATE relations SET {sets} WHERE id = %(id)s",  # noqa: S608
                {**fills, "id": twin["id"]},
            )
            _audit(
                conn, scope, "merge_person", "update", "relation", str(twin["id"]),
                old={k: twin[k] for k in fills}, new=fills,
            )  # fmt: skip
    for r in between:
        _audit(
            conn, scope, "merge_person", "delete", "relation", str(r["id"]),
            old={k: v for k, v in r.items() if k != "id"},
        )  # fmt: skip
        conn.execute("DELETE FROM relations WHERE id = %s", (r["id"],))
    for r, subj, obj in moves:
        source = keep_id if str(r["source_id"]) == merge_id else r["source_id"]
        conn.execute(
            "UPDATE relations SET subject_id = %s, object_id = %s, source_id = %s WHERE id = %s",
            (subj, obj, source, r["id"]),
        )
        _audit(
            conn, scope, "merge_person", "update", "relation", str(r["id"]),
            old={"subject_id": r["subject_id"], "object_id": r["object_id"]},
            new={"subject_id": subj, "object_id": obj},
        )  # fmt: skip
    # A relation of a third person can name the merged person as its source.
    for r in conn.execute("SELECT id FROM relations WHERE source_id = %s", (merge_id,)).fetchall():
        conn.execute("UPDATE relations SET source_id = %s WHERE id = %s", (keep_id, r["id"]))
        _audit(
            conn, scope, "merge_person", "update", "relation", str(r["id"]),
            old={"source_id": merge_id}, new={"source_id": keep_id},
        )  # fmt: skip
    conn.execute("UPDATE notes SET source_id = %s WHERE source_id = %s", (keep_id, merge_id))

    # The sources of the merged person move to the kept person (the GDPR plan, part 1). A
    # pair (field, item) that the kept person already has keeps its source, so the unique
    # pair does not collide. The sources of the relations that go with the merge go too.
    conn.execute(
        "DELETE FROM fact_sources USING fact_sources AS kept"
        " WHERE kept.target_type = 'entity' AND kept.target_id = %s"
        " AND kept.field = fact_sources.field"
        " AND coalesce(kept.item, '') = coalesce(fact_sources.item, '')"
        " AND fact_sources.target_type = 'entity' AND fact_sources.target_id = %s",
        (keep_id, merge_id),
    )
    conn.execute(
        "UPDATE fact_sources SET target_id = %s WHERE target_type = 'entity' AND target_id = %s",
        (keep_id, merge_id),
    )
    gone_rel_ids = [str(r["id"]) for r, _, _ in duplicates] + [str(r["id"]) for r in between]
    if gone_rel_ids:
        conn.execute(
            "DELETE FROM fact_sources WHERE target_type = 'relation'"
            " AND target_id = ANY(%s::uuid[])",
            (gone_rel_ids,),
        )

    for n in names:
        twin = conn.execute(
            "SELECT id FROM names WHERE entity_id = %s AND kind = %s"
            " AND lower(name) = lower(%s) AND language IS NOT DISTINCT FROM %s",
            (keep_id, n["kind"], n["name"], n["language"]),
        ).fetchone()
        if twin:
            conn.execute(
                "INSERT INTO name_users (name_id, entity_id)"
                " SELECT %s, entity_id FROM name_users WHERE name_id = %s ON CONFLICT DO NOTHING",
                (twin["id"], n["id"]),
            )
            conn.execute("DELETE FROM names WHERE id = %s", (n["id"],))
        else:
            conn.execute("UPDATE names SET entity_id = %s WHERE id = %s", (keep_id, n["id"]))
    if loser_name:
        exists = conn.execute(
            "SELECT 1 FROM names WHERE entity_id = %s AND lower(name) = lower(%s)",
            (keep_id, loser_name),
        ).fetchone()
        if not exists:
            conn.execute(
                "INSERT INTO names (entity_id, name, kind) VALUES (%s, %s, 'nickname')",
                (keep_id, loser_name),
            )
    conn.execute(
        "INSERT INTO name_users (name_id, entity_id) SELECT name_id, %s FROM name_users"
        " WHERE entity_id = %s ON CONFLICT DO NOTHING",
        (keep_id, merge_id),
    )

    has_preferred = conn.execute(
        "SELECT 1 FROM channels WHERE entity_id = %s AND preferred", (keep_id,)
    ).fetchone()
    for c in channels:
        twin = conn.execute(
            "SELECT 1 FROM channels WHERE entity_id = %s AND kind = %s"
            " AND lower(value) = lower(%s)",
            (keep_id, c["kind"], c["value"]),
        ).fetchone()
        if twin:
            continue
        preferred = bool(c["preferred"]) and not has_preferred
        has_preferred = has_preferred or preferred
        conn.execute(
            "INSERT INTO channels (entity_id, kind, value, preferred) VALUES (%s, %s, %s, %s)",
            (keep_id, c["kind"], c["value"], preferred),
        )

    conn.execute(
        "INSERT INTO note_links (note_id, entity_id) SELECT note_id, %s FROM note_links"
        " WHERE entity_id = %s ON CONFLICT DO NOTHING",
        (keep_id, merge_id),
    )
    # A proposal link of the merged record moves to the record that stays, the same as a
    # note link. Without it, the cascade of the delete removes the link, and a suggestion
    # that loses its last link falls back to its label and can become visible to more keys.
    conn.execute(
        "INSERT INTO proposal_links (proposal_id, entity_id) SELECT proposal_id, %s"
        " FROM proposal_links WHERE entity_id = %s ON CONFLICT DO NOTHING",
        (keep_id, merge_id),
    )
    for label_id in held:
        conn.execute(
            "INSERT INTO entity_labels (entity_id, label_id) VALUES (%s, %s)"
            " ON CONFLICT DO NOTHING",
            (keep_id, label_id),
        )

    new_fields = {
        **{k: final[k] for k in old_fields},
        "merged_id": merge_id,
        "nickname_added": loser_name,
        "labels_added": held,
    }
    if contact_moved:
        new_fields["contacted_on"] = contact.isoformat()
    _audit(
        conn, scope, "merge_person", "merge", "entity", keep_id,
        old=old_fields, new=new_fields,
    )  # fmt: skip
    _audit(conn, scope, "merge_person", "delete", "entity", merge_id, old=snapshot)
    conn.execute("DELETE FROM entities WHERE id = %s", (merge_id,))

    return {
        "status": "merged",
        "person": _ref(_visible_entities(conn, scope, [keep_id])[keep_id]),
        "moved": {
            "relations": sum(
                1
                for r, _, _ in moves
                if str(r["object_id"] if str(r["subject_id"]) == merge_id else r["subject_id"])
                in visible_others
            )
            + sum(1 for r, _, _ in duplicates if _other(r, merge_id) in visible_others),
            "names": len(names),
            "channels": len(channels),
            "notes": len(visible_notes),
            "labels": len(held),
        },
    }


def _other(row: dict, merge_id: str) -> str:
    return str(row["object_id"] if str(row["subject_id"]) == merge_id else row["subject_id"])
