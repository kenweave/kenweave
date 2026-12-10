"""Match vCard cards to the store and write the cards that the user confirms.

The preview writes nothing. The importer never merges on its own. "Add to a person" fills
empty fields and adds missing aliases and channels. It never overwrites or deletes a value.
Every write goes through the service layer, so the scope rules and the audit rows apply.
"""

import contextlib
import datetime as dt
import re
from dataclasses import dataclass

import psycopg

from . import periods, service
from .errors import StoreError, invalid
from .scope import Scope
from .vcard import Card

# A name that is only a little like the card name is not worth a line in the preview.
MIN_NAME_SCORE = 0.45

CREATE, ADD, SKIP = "create", "add", "skip"


def _digits(value: str) -> str:
    return re.sub(r"[^0-9+]", "", value)


def find_matches(conn: psycopg.Connection, scope: Scope, card: Card) -> list[dict]:
    """The people in the store that the card may be. The strongest reason comes first."""
    found: dict[str, dict] = {}

    def add(person_id: str, reason: str, strength: int) -> None:
        entry = found.setdefault(person_id, {"id": person_id, "reasons": [], "strength": 0})
        entry["reasons"].append(reason)
        entry["strength"] = max(entry["strength"], strength)

    if card.uid:
        # The UID is the stored vcard_uid, or the ID of the person. The second form is
        # what the export writes when the person has no vcard_uid
        # (docs/plans/done/vcard-export-plan.md).
        rows = conn.execute(
            "SELECT id FROM entities WHERE type = 'person' AND ("
            " properties ->> 'vcard_uid' = %s OR lower(id::text) = lower(%s))",
            (card.uid, card.uid),
        ).fetchall()
        for r in rows:
            add(str(r["id"]), "same vCard UID", 3)
    # A key that cannot read channels must not learn that a person has a given number.
    if scope.can_see("channels"):
        for c in card.channels:
            rows = conn.execute(
                "SELECT entity_id FROM channels WHERE kind = %s AND ("
                " lower(value) = lower(%s) OR (%s <> '' AND"
                " regexp_replace(value, '[^0-9+]', '', 'g') = %s))",
                (c["kind"], c["value"], _digits(c["value"]) if c["kind"] != "mail" else "",
                 _digits(c["value"])),
            ).fetchall()  # fmt: skip
            for r in rows:
                add(str(r["entity_id"]), f"same {c['kind']}: {c['value']}", 2)
        # A card number in the local form matches the normal form of a person whose
        # household country completes it (plan section 4). The stored number must be in
        # the normal form, which every write keeps.
        day = periods.today()
        for c in card.channels:
            digits = _digits(c["value"])
            if c["kind"] not in ("phone", "whatsapp") or not digits.startswith("0"):
                continue
            if digits.startswith("00"):
                continue
            rows = conn.execute(
                "SELECT e.id FROM entities e WHERE e.type = 'person' AND EXISTS ("
                " SELECT 1 FROM channels c2"
                " JOIN relations r ON r.subject_id = e.id AND r.predicate = 'lives_at'"
                "   AND (r.start_date IS NULL OR r.start_date <= %s)"
                "   AND (r.end_date IS NULL OR r.end_date >= %s)"
                " JOIN entities h ON h.id = r.object_id"
                " JOIN countries co ON co.iso2 = h.properties #>> '{address,country}'"
                " WHERE c2.entity_id = e.id AND c2.kind = %s"
                "   AND c2.value = '+' || co.phonecode || substr(%s, 2))",
                (day, day, c["kind"], digits),
            ).fetchall()
            for r in rows:
                add(str(r["id"]), f"same {c['kind']}: {c['value']}", 2)
    queries = [card.name] if card.name else []
    for query in queries:
        for hit in service.find_person(conn, scope, query=query, limit=8):
            if hit["score"] >= MIN_NAME_SCORE:
                how = (
                    "similar name"
                    if hit["matched_on"] == "name"
                    else f"similar {hit['matched_on']}"
                )
                add(hit["person"]["id"], f"{how} ({hit['score']:.2f})", 1)
    # Keep only the people that the key can see, and add the short form for the page.
    ids = list(found)
    visible = {}
    for pid in ids:
        try:
            visible[pid] = service.get_person(conn, scope, pid)["person"]
        except StoreError:  # a hidden person is not a match
            continue
    out = []
    for pid, entry in found.items():
        if pid in visible:
            person = visible[pid]
            out.append(
                {
                    "person": {"id": pid, "type": "person", "name": person["name"]},
                    "reasons": entry["reasons"],
                    "strength": entry["strength"],
                }
            )
    out.sort(key=lambda m: (-m["strength"], m["person"]["name"] or ""))
    return out


def preview(conn: psycopg.Connection, scope: Scope, cards: list[Card]) -> list[dict]:
    """One entry for each card, with its matches. Nothing is written."""
    out = []
    for index, card in enumerate(cards):
        entry: dict = {
            "index": index, "card": card, "matches": [], "household": None, "country": None
        }  # fmt: skip
        if not card.error:
            entry["matches"] = find_matches(conn, scope, card)
            if card.address and scope.can_see("address"):
                entry["country"] = _country_of(conn, card.address)
                place_id = service.find_household_by_address(conn, scope, card.address)
                if place_id:
                    entry["household"] = service.get_place(conn, scope, place_id)["place"]
            if card.company and scope.can_see("relations"):
                entry["company"] = _company_entry(conn, scope, card.company, card.title)
        out.append(entry)
    return out


def _country_of(conn: psycopg.Connection, address: dict) -> dict | None:
    """The country of a card address as {value, code}. `code` is None for an unknown country."""
    value = (address.get("country") or "").strip()
    if not value:
        return None
    return {"value": value, "code": service.country_code(conn, value)}


def _store_address(conn: psycopg.Connection, address: dict) -> dict:
    """The card address with the country code. An unknown country is left out, so that one
    wrong card does not stop the import. The preview showed a warning for it."""
    country = _country_of(conn, address)
    if country is None:
        return address
    rest = {k: v for k, v in address.items() if k != "country"}
    return {**rest, "country": country["code"]} if country["code"] else rest


def _company_entry(
    conn: psycopg.Connection, scope: Scope, name: str, title: str | None = None
) -> dict:
    """The company of a card for the preview.

    The name matches a place that is no household, as the name guard does, and only
    the places the key sees. A key that sees no place with the name makes a new
    company, as the name guard of set_place allows.
    """
    visible = service.company_matches(conn, scope, name)
    entry: dict = {"name": name, "role": title, "status": "new"}
    if len(visible) == 1:
        entry["status"] = "existing"
        entry["place"] = {"id": visible[0][0], "name": visible[0][1]}
    elif len(visible) > 1:
        entry["status"] = "ambiguous"
        entry["places"] = [{"id": pid, "name": pname} for pid, pname in visible]
    return entry


@dataclass
class Decision:
    action: str = SKIP
    person_id: str | None = None
    use_address: bool = True
    use_company: bool = True


def apply(
    conn: psycopg.Connection,
    scope: Scope,
    cards: list[Card],
    decisions: dict[int, Decision],
    labels: list[str] | None = None,
) -> list[dict]:
    """Write the confirmed cards in file order. An error rolls back all of them."""
    scope.require_write()
    report = []
    with conn.transaction():
        for index, card in enumerate(cards):
            decision = decisions.get(index, Decision())
            if decision.action == SKIP:
                continue
            if card.error:
                raise invalid(f"Card {index + 1} cannot be imported: {card.error}")
            if decision.action == CREATE:
                person_id = _create(conn, scope, card, labels)
            elif decision.action == ADD and decision.person_id:
                person_id = _add_to(conn, scope, card, decision.person_id)
            else:
                raise invalid(f"Card {index + 1} has no valid action.")
            household = None
            if decision.use_address and card.address:
                household = _link_household(conn, scope, card, person_id, labels)
            company = None
            if decision.use_company:
                company = _link_company(conn, scope, card, person_id, labels)
            report.append(
                {
                    "index": index,
                    "name": card.name,
                    "action": decision.action,
                    "person_id": person_id,
                    "household": household,
                    "company": company,
                }
            )
    return report


def _create(conn: psycopg.Connection, scope: Scope, card: Card, labels: list[str] | None) -> str:
    can_birthday = scope.can_see("birthday")
    person = service.create_person(
        conn,
        scope,
        name=card.name,
        given_name=card.given_name,
        middle_name=card.middle_name,
        family_name=card.family_name,
        birthday=card.birthday if can_birthday else None,
        birthday_no_year=card.birthday_no_year if can_birthday else None,
        death_date=card.death_date if can_birthday else None,
        died=card.death_year if can_birthday else None,
        labels=labels,
        vcard_uid=card.uid,
        profiles=(card.profiles or None) if scope.can_see("properties") else None,
    )["person"]
    _merge_names_and_channels(conn, scope, card, person["id"])
    return person["id"]


def _add_to(conn: psycopg.Connection, scope: Scope, card: Card, person_id: str) -> str:
    current = service.get_person(conn, scope, person_id)["person"]
    changes: dict = {}
    props = current.get("properties") or {}
    if card.uid and not props.get("vcard_uid"):
        changes["vcard_uid"] = card.uid
    if (
        scope.can_see("birthday")
        and not current.get("birthday")
        and not props.get("birthday_no_year")
    ):
        if card.birthday:
            changes["birthday"] = card.birthday
        elif card.birthday_no_year:
            changes["birthday_no_year"] = card.birthday_no_year
    if (
        scope.can_see("birthday")
        and (card.death_date or card.death_year)
        and not current.get("died")
    ):
        # Fill the death only when it is empty, as for the birthday. A death before the stored
        # birthday is not added, so that one card does not fail the whole import.
        stored = current.get("birthday") or ""
        born = dt.date.fromisoformat(stored) if len(stored) == 10 else None
        try:
            service._check_death_order(born, card.death_date, card.death_year)
        except StoreError:
            pass
        else:
            changes["death_date"] = card.death_date
            changes["died"] = card.death_year
    if scope.can_see("properties") and card.profiles:
        # The merge keeps the stored profiles and adds the missing ones.
        have = {(p["site"], p["url"]) for p in props.get("profiles") or []}
        new = [p for p in card.profiles if (p["site"], p["url"]) not in have]
        if new:
            changes["profiles"] = list(props.get("profiles") or []) + new
    for part in ("given_name", "middle_name", "family_name"):
        # The name parts go in the same way as the other fields: the empty parts only.
        if getattr(card, part) and not current.get(part):
            changes[part] = getattr(card, part)
    if changes:
        service.update_person(conn, scope, person_id, changes)
    _merge_names_and_channels(conn, scope, card, person_id)
    return person_id


def _merge_names_and_channels(
    conn: psycopg.Connection, scope: Scope, card: Card, person_id: str
) -> None:
    data = service.get_person(conn, scope, person_id, ["channels"])
    known = {a["name"].lower() for a in data["person"]["aliases"]}
    known.add((data["person"]["name"] or "").lower())
    fresh = [n for n in card.nicknames if n.lower() not in known]
    if fresh:
        aliases = [
            {
                "name": a["name"],
                "kind": a["kind"],
                "language": a["language"],
                "used_by": [u["id"] for u in a["used_by"]],
            }
            for a in data["person"]["aliases"]
        ]
        service.set_aliases(
            conn, scope, person_id, aliases + [{"name": n, "kind": "nickname"} for n in fresh]
        )
    if scope.can_see("channels") and card.channels:
        existing = data.get("channels", [])
        have = {(c["kind"], c["value"].lower()) for c in existing}
        has_preferred = any(c["preferred"] for c in existing)
        new = []
        for c in card.channels:
            value = c["value"].strip()
            if c["kind"] in ("phone", "whatsapp"):
                with contextlib.suppress(StoreError):
                    # The store cannot make the normal form for a number it cannot
                    # complete. The import keeps the number as it is, as the plan says.
                    value = service.normalize_phone(conn, person_id, value)
            if (c["kind"], value.lower()) in have:
                continue
            prefer = c["preferred"] and not has_preferred
            has_preferred = has_preferred or prefer
            new.append({**c, "value": value, "preferred": prefer})
        if new:
            # The import keeps a number as it is when the store cannot make the normal
            # form, so it does not normalize again here.
            service.set_channels(conn, scope, person_id, existing + new, normalize=False)


def _link_household(
    conn: psycopg.Connection,
    scope: Scope,
    card: Card,
    person_id: str,
    labels: list[str] | None,
) -> dict | None:
    if not (scope.can_see("address") and scope.can_see("relations") and card.address):
        return None
    # The lookup runs now, so a later card with the same address joins the household
    # that an earlier card made.
    place_id = service.find_household_by_address(conn, scope, card.address)
    created = place_id is None
    if place_id is None:
        address = _store_address(conn, card.address)
        place_id = service.create_household(conn, scope, address=address, labels=labels)["place"][
            "id"
        ]
    service.add_relation(conn, scope, person_id, "lives_at", place_id)
    return {"id": place_id, "created": created}


def _link_company(
    conn: psycopg.Connection,
    scope: Scope,
    card: Card,
    person_id: str,
    labels: list[str] | None,
) -> dict | None:
    """The company of the card (docs/vcard.md).

    The name matches a place that is no household, as the name guard does, and only
    the places the key sees. One match is linked, no match makes a new company with
    the category `company`, and more than one match gives no link. The work address
    fills an empty company address, never more. The link goes only when the person
    has no open member_of link to the place.
    """
    if not (scope.can_see("relations") and card.company):
        return None
    # The lookup runs now, so a later card with the same company joins the company
    # that an earlier card made.
    matches = service.company_matches(conn, scope, card.company)
    if len(matches) > 1:
        return None
    place_id = matches[0][0] if matches else None
    created = False
    if place_id is None:
        # The form sends label IDs, but set_place takes label names for the bot. The
        # check is the same as create_household, so a label the key does not hold
        # fails before the company is written.
        chosen = service._check_labels(scope, labels)
        work = (
            _store_address(conn, card.work_address)
            if card.work_address and scope.can_see("address")
            else None
        )
        place_id = service.set_place(
            conn, scope, name=card.company, category="company", address=work
        )["place"]["id"]
        if chosen:
            service.set_labels(conn, scope, place_id, chosen)
        created = True
    elif card.work_address and scope.can_see("address"):
        place = service.get_place(conn, scope, place_id)["place"]
        if not place.get("address"):
            service.set_place(
                conn,
                scope,
                place_id=place_id,
                address=_store_address(conn, card.work_address),
            )
    row = conn.execute(
        "SELECT 1 FROM relations WHERE subject_id = %s AND predicate = 'member_of'"
        " AND object_id = %s AND end_date IS NULL",
        (person_id, place_id),
    ).fetchone()
    if row:
        return {"id": place_id, "created": created}
    service.add_relation(conn, scope, person_id, "member_of", place_id, role=card.title)
    return {"id": place_id, "created": created}
