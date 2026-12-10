"""The due list of the GDPR plan (docs/plans/done/gdpr-support-plan.md, part 5).

One function calculates the due items for a key and a day. The review page and the tool
use the same function, so they give the same items. A person the key cannot see gives no
item and no count. An item names only a label the key holds, as the purpose error of
step 3: a label the key does not hold is not named.
"""

import datetime as dt

from . import periods, service
from .errors import invalid
from .scope import VISIBLE_CTE, Scope

# The kinds of an item, in the order of the plan.
KINDS = (
    "notice_due",
    "notice_overdue",
    "review_no_contact",
    "review_web",
    "proposed",
    "erasure_request",
    "follow_up_due",
    "follow_up_overdue",
)

# The window of `notice_due`: the deadline in the coming 7 days, today included.
NOTICE_DUE_WINDOW = dt.timedelta(days=7)

# The window of `follow_up_due`: the due date today or in the coming 7 days (the
# follow-up plan). The constant is new, as the two windows can change apart.
FOLLOW_UP_DUE_WINDOW = dt.timedelta(days=7)


def _policy_labels_of(conn, scope, person_id) -> tuple[dict[str, list[str]], list[str]]:
    """The display names of the policy labels of the person that the key holds, by the
    rule, and of the policy labels in all. The names of the labels the key does not hold
    are absent, so an item never names a hidden label."""
    rows = conn.execute(
        "SELECT lp.label_id, e.display_name, lp.review_no_contact_days,"
        " lp.review_web_days, lp.notice_days FROM label_policies lp"
        " JOIN entities e ON e.id = lp.label_id"
        " JOIN entity_labels el ON el.label_id = lp.label_id"
        " WHERE el.entity_id = %s AND e.display_name IS NOT NULL"
        " ORDER BY e.display_name",
        (person_id,),
    ).fetchall()
    by_rule: dict[str, list[str]] = {
        "review_no_contact_days": [],
        "review_web_days": [],
        "notice_days": [],
    }
    any_label: list[str] = []
    for r in rows:
        if str(r["label_id"]) not in scope.label_ids:
            continue
        name = r["display_name"]
        any_label.append(name)
        for rule in by_rule:
            if r[rule] is not None:
                by_rule[rule].append(name)
    return by_rule, any_label


def _held_label_of(conn, scope, person_id) -> str | None:
    """A label of the person the key holds, by name. A person in the due list is
    visible, so the key holds at least one of its labels."""
    row = conn.execute(
        "SELECT e.display_name FROM entity_labels el"
        " JOIN entities e ON e.id = el.label_id"
        " WHERE el.entity_id = %s AND el.label_id = ANY(%s::uuid[])"
        " ORDER BY e.display_name LIMIT 1",
        (person_id, list(scope.label_ids)),
    ).fetchone()
    return row["display_name"] if row else None


def _first(names: list[str]) -> str | None:
    """The name the item names, or None: an item names only a label the key holds, so
    the labels the key does not hold give no name, as the purpose error of step 3."""
    return names[0] if names else None


def _later(value_ref: dt.date, reviewed_on: dt.date | None) -> dt.date:
    """The later of the day of the value and the day of the last review. A review after
    the day of the value counts from the review, so a Keep ends the review only until
    the next period; a review before the day of the value does not clear the item."""
    if reviewed_on is None:
        return value_ref
    return max(value_ref, reviewed_on)


def due_items(
    conn,
    scope: Scope,
    kind: str | None = None,
    limit: int | None = None,
    day: dt.date | None = None,
    include_id: bool = False,
) -> list[dict]:
    """The due items of the key, one per person and kind, oldest date first.

    The kinds, by the rule of part 5 of the plan:
      - `notice_due`: an open notice with a deadline in the coming 7 days.
      - `notice_overdue`: an open notice after its deadline.
      - `review_no_contact`: the last contact is older than `review_no_contact_days`,
        and no review after the reference day. A person with no last contact counts from
        the day the record was made: the store keeps no other day, and a record that was
        never contacted is the oldest state of the person.
      - `review_web`: a web value is older than `review_web_days`, and no review after
        the reference day.
      - `proposed`: a value with the status proposed. Not tied to a policy: a person
        without a policy gets the item too, as the value still needs a confirm.
      - `erasure_request`: an open suggestion of the type `erasure_request` (part 7).
      - `follow_up_due`: an open follow-up with the due date today or in the coming
        7 days (the follow-up plan). A follow-up is a note with a due date that no
        note closes yet.
      - `follow_up_overdue`: an open follow-up after its due date. The two follow-up
        kinds give an item only to a key with the field group `notes`, as the notes
        of get_person: a key without the group gets no follow-up item and no count of
        it.

    The list sorts the oldest date first, for all kinds. A tie sorts by the name, then
    by the kind. The order changed with the follow-up plan: the old order gave the
    newest date first, and it dropped the most overdue items first under the limit.

    The review reference day of `review_no_contact` and `review_web` is the later of the
    day of the value (the last contact, or the newest old web value) and `reviewed_on`,
    the day of the last review. An item is due when the reference day is older than the
    period: a review after the day of the value ends the item only until the next period,
    a review before it does not clear the item.

    The policy of a person is the effective policy: the shorter period of each rule of
    its labels (the function `effective_policy` of the service). A label without a
    policy gives no review or notice item, but it gives the proposed and the erasure
    items, as those are not tied to a policy.

    The sources of a person are the ones the key sees (the function `_source_rows_for`
    of the service), as the leak rule: a value the key cannot see gives no item, and
    the member_of sources are not missed. The tool and the review page agree with the
    notices the key closes, as they use the same sources.

    The tool calls the function without an ID, as the bot shows the name and finds the
    person by the name. The review page of the web app calls it with `include_id`, as
    the page links the person by the ID.
    """
    if kind is not None and kind not in KINDS:
        raise invalid("Unknown kind. Use one of: " + ", ".join(KINDS) + ".")
    if limit is not None and limit < 1:
        raise invalid("The 'limit' must be a number above zero.")
    day = day or periods.today()

    rows = conn.execute(
        # SQL: only the VISIBLE_CTE constant of the scope module goes into this string.
        f"WITH {VISIBLE_CTE} SELECT e.id, e.created_at::date AS created,"  # noqa: S608
        " coalesce(e.display_name, e.properties ->> 'description') AS name,"
        " e.reviewed_on, e.contacted_on FROM entities e"
        " JOIN vis ON vis.id = e.id WHERE e.type = 'person'",
        service._params(scope),
    ).fetchall()

    items: list[dict] = []
    for row in rows:
        pid = str(row["id"])
        name = row["name"]
        if not name:
            continue
        policy = service.effective_policy(conn, pid)
        # The sources the key sees (the leak rule), as record_notice closes only the
        # visible ones: a value the key cannot see gives no item, and a member_of source
        # is not missed.
        sources = service._source_rows_for(conn, scope, pid)
        by_rule, any_label = _policy_labels_of(conn, scope, pid)
        reviewed_on = row["reviewed_on"]

        # The notices: an open notice is a source of the kind web or other_person
        # without a day given. The date of the item is the deadline.
        if policy is not None:
            open_notices = [
                s
                for s in sources
                if s["kind"] in ("web", "other_person")
                and s["notice_given_on"] is None
                and s["notice_due"] is not None
            ]
            due = [
                s["notice_due"]
                for s in open_notices
                if day <= s["notice_due"] <= day + NOTICE_DUE_WINDOW
            ]
            if due:
                items.append(
                    _item(name, "notice_due", min(due), _first(by_rule["notice_days"]), pid)
                )
            overdue = [s["notice_due"] for s in open_notices if s["notice_due"] < day]
            if overdue:
                items.append(
                    _item(name, "notice_overdue", min(overdue), _first(by_rule["notice_days"]), pid)
                )

        # The reviews count from the day of the last review: a review after the
        # reference day clears the item, a review before it does not.
        if policy is not None and policy["review_no_contact_days"] is not None:
            # The last contact of the key (the same day the get_person of the tool
            # gives). A person with no last contact counts from the day the record was
            # made. The reference day is the later of that day and the last review, so a
            # Keep ends the review only until the next period.
            last = service._last_contact(conn, scope, pid, row["contacted_on"])
            ref = _later(dt.date.fromisoformat(last) if last else row["created"], reviewed_on)
            days = policy["review_no_contact_days"]
            if (day - ref).days > days:
                items.append(
                    _item(
                        name,
                        "review_no_contact",
                        ref,
                        _first(by_rule["review_no_contact_days"]),
                        pid,
                    )
                )
        if policy is not None and policy["review_web_days"] is not None:
            days = policy["review_web_days"]
            old_web = [
                s["obtained_on"]
                for s in sources
                if s["kind"] == "web" and (day - s["obtained_on"]).days > days
            ]
            if old_web:
                ref = _later(max(old_web), reviewed_on)
                if (day - ref).days > days:
                    items.append(
                        _item(name, "review_web", ref, _first(by_rule["review_web_days"]), pid)
                    )
        # The proposed value is not tied to a policy (the plan): a person without a
        # policy gets the item too, as the value still needs a confirm.
        proposed = [s["obtained_on"] for s in sources if s["status"] == "proposed"]
        if proposed:
            items.append(_item(name, "proposed", max(proposed), _first(any_label), pid))

        # The erasure request: an open suggestion of the type erasure_request, linked to
        # the person. The date is the day the request was made. The request does not
        # need a policy, and the label is a label of the person the key holds.
        erasure = conn.execute(
            "SELECT min(p.created_at)::date AS day FROM proposals p"
            " JOIN proposal_links pl ON pl.proposal_id = p.id"
            " WHERE p.kind = 'suggestion' AND p.suggestion_type = 'erasure_request'"
            " AND p.status = 'open' AND pl.entity_id = %s",
            (pid,),
        ).fetchone()
        if erasure and erasure["day"] is not None:
            items.append(
                _item(
                    name, "erasure_request", erasure["day"], _held_label_of(conn, scope, pid), pid
                )
            )

    # The follow-ups (the follow-up plan, part 6): open notes with a due date, in a
    # separate query after the person loop. A follow-up is not part of a label policy:
    # the store lists the open follow-ups of every person, also of a person without a
    # policy. The query reads the follow-ups the key reads, through the visibility
    # CTE: the key holds the label of the note, and the key sees every linked entity.
    # A key without the field group `notes` gets no follow-up item and no count of it,
    # as the notes of get_person (the field group rule of the follow-up plan).
    if scope.can_see("notes"):
        fu_rows = conn.execute(
            # SQL: only the VISIBLE_CTE constant of the scope module goes into this string.
            f"WITH {VISIBLE_CTE},"  # noqa: S608
            " first_name AS ("
            "  SELECT nl.note_id, e.id AS entity_id, e.type,"
            "    coalesce(e.display_name, e.properties ->> 'description') AS display_name,"
            "    row_number() OVER (PARTITION BY nl.note_id"
            "      ORDER BY CASE e.type WHEN 'person' THEN 0 ELSE 1 END,"
            "               e.created_at, e.id) AS rn"
            "  FROM note_links nl JOIN entities e ON e.id = nl.entity_id"
            "  WHERE e.type IN ('person', 'project'))"
            " SELECT n.entity_id, n.date, n.text, n.source_id, n.due_on,"
            "  fn.entity_id AS name_id, fn.display_name AS name, fn.type AS name_type,"
            "  (SELECT e2.display_name FROM entity_labels el"
            "    JOIN entities e2 ON e2.id = el.label_id"
            "    WHERE el.entity_id = n.entity_id AND el.label_id = ANY(%(labels)s::uuid[])"
            "    ORDER BY e2.display_name LIMIT 1) AS label"
            " FROM notes n JOIN vis ON vis.id = n.entity_id"
            " LEFT JOIN first_name fn ON fn.note_id = n.entity_id AND fn.rn = 1"
            " WHERE n.due_on IS NOT NULL AND n.closed_by IS NULL",
            service._params(scope),
        ).fetchall()
    else:
        fu_rows = []
    for r in fu_rows:
        if not r["name"]:
            continue
        due_on = r["due_on"]
        # A follow-up with the due date today is `follow_up_due`, as the boundary of
        # `notice_due`. The local name keeps the parameter `kind` for the filter.
        if due_on < day:
            item_kind = "follow_up_overdue"
        elif due_on <= day + FOLLOW_UP_DUE_WINDOW:
            item_kind = "follow_up_due"
        else:
            continue
        # The item holds the one note shape of the note, as the bot needs the ID for
        # `closes`. The name is the first linked person, or the first linked project,
        # with the description of a person without a name, as the person loop.
        # The label is the label of the note the key holds, as the other items.
        note = service._note_dict(
            conn, scope, str(r["entity_id"]), r["date"], r["text"], r["source_id"], r["due_on"]
        )
        item = {
            "name": r["name"],
            "kind": item_kind,
            "date": due_on.isoformat(),
            "label": r["label"],
            "note": note,
        }
        # The page links to the page of the entity that gives the name, where the Done
        # button sits (the follow-up plan, section 10).
        if include_id and r["name_id"] is not None:
            item["id"] = str(r["name_id"])
            item["type"] = r["name_type"]
        items.append(item)

    if kind is not None:
        items = [i for i in items if i["kind"] == kind]
    # The oldest date first, for all kinds (the follow-up plan, section 14). The limit
    # keeps the first items of this order, so the most overdue item stays in the list.
    items.sort(key=lambda i: (i["date"], i["name"], i["kind"]))
    if limit is not None:
        items = items[:limit]
    if not include_id:
        for i in items:
            i.pop("id", None)
    return items


def _item(name: str, kind: str, day: dt.date, label: str | None, pid: str | None = None) -> dict:
    """One item of the list: the name of the person, the kind, the date and the label.
    The item holds no ID unless the caller asks for it: the bot shows the name, and
    finds the person by the name; the page links the person by the ID."""
    item = {"name": name, "kind": kind, "date": day.isoformat(), "label": label}
    if pid is not None:
        item["id"] = pid
    return item
