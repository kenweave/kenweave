"""A small vCard reader for versions 3.0 and 4.0 (RFC 2426 and RFC 6350).

It reads the fields that the store has a place for and lists the rest as ignored. It does no
database access, so a later MCP tool can use it too. See docs/vcard.md.
"""

import datetime as dt
import re
from dataclasses import dataclass, field

from . import periods

SUPPORTED_VERSIONS = ("3.0", "4.0")

# The vCard fields that carry no data for the store and that need no remark.
_SILENT = {"BEGIN", "END", "VERSION", "PRODID", "REV", "FN", "N", "UID", "KIND", "SORT-STRING"}

# Apple uses this year when the contact has no birth year.
_NO_YEAR_PLACEHOLDERS = (1604, 1, 0)


@dataclass
class Card:
    version: str = ""
    uid: str | None = None
    name: str | None = None
    nicknames: list[str] = field(default_factory=list)
    birthday: dt.date | None = None
    birthday_no_year: str | None = None
    # DEATHDATE (RFC 6474): a full date, or only a year as text.
    death_date: dt.date | None = None
    death_year: str | None = None
    channels: list[dict] = field(default_factory=list)
    profiles: list[dict] = field(default_factory=list)
    address: dict | None = None
    company: str | None = None
    title: str | None = None
    work_address: dict | None = None
    # The names of the fields that the import does not read.
    ignored: list[str] = field(default_factory=list)
    # A reason why the card cannot be imported. Empty for a good card.
    error: str = ""


@dataclass
class _Line:
    name: str
    params: dict[str, list[str]]
    value: str


def decode(data: bytes) -> str:
    """Decode a file. Exports are UTF-8. An old Windows export can be in cp1252."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def parse_bytes(data: bytes) -> list[Card]:
    return parse(decode(data))


def parse(text: str) -> list[Card]:
    cards: list[Card] = []
    block: list[str] | None = None
    for raw in _unfold(text):
        upper = raw.strip().upper()
        if upper == "BEGIN:VCARD":
            if block is not None:
                cards.append(Card(error="The card has no END:VCARD line."))
            block = []
        elif upper == "END:VCARD":
            if block is not None:
                cards.append(_read_card(block))
            block = None
        elif block is not None and raw.strip():
            block.append(raw)
    if block is not None:
        cards.append(Card(error="The card has no END:VCARD line."))
    return cards


def _unfold(text: str) -> list[str]:
    """A line that starts with a space or a tab continues the line before it."""
    lines: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line[:1] in (" ", "\t") and lines:
            lines[-1] += line[1:]
        else:
            lines.append(line)
    return lines


def _split_unquoted(text: str, sep: str, limit: int = -1) -> list[str]:
    """Split on `sep` outside double quotes."""
    parts, current, quoted = [], [], False
    for ch in text:
        if ch == '"':
            quoted = not quoted
        if ch == sep and not quoted and (limit < 0 or len(parts) < limit):
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    parts.append("".join(current))
    return parts


def _parse_line(raw: str) -> _Line | None:
    head_value = _split_unquoted(raw, ":", limit=1)
    if len(head_value) != 2:
        return None
    head, value = head_value
    pieces = _split_unquoted(head, ";")
    name = pieces[0].split(".")[-1].strip().upper()  # drop a group such as "item1."
    params: dict[str, list[str]] = {}
    for piece in pieces[1:]:
        key, sep, val = piece.partition("=")
        if not sep:
            # Old style: a bare word such as `TEL;CELL` means TYPE=CELL.
            key, val = "TYPE", key
        values = [v.strip().strip('"').lower() for v in _split_unquoted(val, ",")]
        params.setdefault(key.strip().upper(), []).extend(values)
    return _Line(name, params, value)


_ESCAPES = {"n": "\n", "N": "\n", ",": ",", ";": ";", "\\": "\\"}


def _unescape(text: str) -> str:
    out, i = [], 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text):
            out.append(_ESCAPES.get(text[i + 1], text[i + 1]))
            i += 2
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _split_escaped(text: str, sep: str) -> list[str]:
    """Split on a separator that has no backslash before it. Then unescape each part."""
    parts, current, i = [], [], 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text):
            current.append(text[i : i + 2])
            i += 2
        elif text[i] == sep:
            parts.append("".join(current))
            current = []
            i += 1
        else:
            current.append(text[i])
            i += 1
    parts.append("".join(current))
    return [_unescape(p).strip() for p in parts]


def _read_card(raw_lines: list[str]) -> Card:
    card = Card()
    lines = [ln for ln in (_parse_line(r) for r in raw_lines) if ln is not None]
    versions = [ln.value.strip() for ln in lines if ln.name == "VERSION"]
    card.version = versions[0] if versions else ""
    if card.version not in SUPPORTED_VERSIONS:
        card.error = f"vCard version '{card.version or 'missing'}' is not supported."
        return card

    fn = n_parts = None
    ignored: set[str] = set()
    preferred_seen = False
    addresses: list[tuple[dict, list[str]]] = []
    for ln in lines:
        types = ln.params.get("TYPE", [])
        if ln.name == "KIND" and ln.value.strip().lower() in ("org", "group", "location"):
            card.error = f"The card is not for a person (KIND:{ln.value.strip().lower()})."
        elif ln.name == "X-ABSHOWAS" and ln.value.strip().upper() == "COMPANY":
            card.error = "The card is not for a person (company)."
        elif ln.name == "FN":
            fn = _unescape(ln.value).strip()
        elif ln.name == "N":
            n_parts = _split_escaped(ln.value, ";")
        elif ln.name == "UID":
            card.uid = _unescape(ln.value).strip().removeprefix("urn:uuid:") or None
        elif ln.name == "NICKNAME":
            card.nicknames += [n for n in _split_escaped(ln.value, ",") if n]
        elif ln.name == "BDAY":
            _read_birthday(card, ln)
        elif ln.name == "DEATHDATE":
            if not _read_death(card, ln):
                ignored.add("DEATHDATE (not valid)")
        elif ln.name in ("TEL", "EMAIL"):
            value = _unescape(ln.value).strip().removeprefix("tel:").removeprefix("mailto:")
            if not value:
                continue
            kind = (
                "mail" if ln.name == "EMAIL" else ("whatsapp" if "whatsapp" in types else "phone")
            )
            pref = ("pref" in types or "1" in ln.params.get("PREF", [])) and not preferred_seen
            preferred_seen = preferred_seen or pref
            _add_channel(card, kind, value, pref)
        elif ln.name == "X-SOCIALPROFILE":
            _read_social(card, ln, ignored)
        elif ln.name == "ADR":
            parts = (_split_escaped(ln.value, ";") + [""] * 7)[:7]
            _pobox, ext, street, city, _region, code, country = parts
            address = {
                "street": street,
                "unit": ext,
                "postal_code": code,
                "city": city,
                "country": country,
            }
            address = {k: v for k, v in address.items() if v}
            if address:
                addresses.append((address, types))
        elif ln.name == "ORG":
            # ORG separates the name and the units with a semicolon (RFC 6350).
            # A comma is part of the name, for example "Example, Inc.".
            parts = [p.strip() for p in _split_escaped(ln.value, ";")]
            if parts[0]:
                card.company = parts[0]
            if any(parts):
                # The units, for example a department, are not imported.
                ignored.update(f"ORG: {part}" for part in parts[1:] if part)
            else:
                ignored.add("ORG (empty)")
        elif ln.name == "TITLE":
            title = _unescape(ln.value).strip()
            if title:
                card.title = title
            else:
                ignored.add("TITLE (empty)")
        elif ln.name not in _SILENT:
            ignored.add(ln.name)

    if card.error:
        return card
    _check_death(card, ignored)
    card.name = fn or _name_from_n(n_parts)
    if not card.name:
        card.error = "The card has no name."
    # Take the first home address. Else the first address that is not for work.
    home = [a for a, t in addresses if "home" in t]
    other = [a for a, t in addresses if "work" not in t]
    chosen = (home or other or [None])[0]
    card.address = chosen
    # A work address is the address of the card's company, not of the person.
    work = [a for a, t in addresses if "work" in t]
    card.work_address = work[0] if work else None
    # One home and one work address are both read, so they give no warning.
    consumed = (1 if card.address else 0) + (1 if card.work_address else 0)
    if len(addresses) > consumed:
        ignored.add("ADR (more than one)")
    card.ignored = sorted(ignored)
    return card


def _name_from_n(parts: list[str] | None) -> str | None:
    if not parts:
        return None
    family, given, additional = (parts + ["", "", ""])[:3]
    return " ".join(x for x in (given, additional, family) if x) or None


def _add_channel(card: Card, kind: str, value: str, preferred: bool) -> None:
    for c in card.channels:
        if c["kind"] == kind and c["value"].lower() == value.lower():
            c["preferred"] = c["preferred"] or preferred
            return
    card.channels.append({"kind": kind, "value": value, "preferred": preferred})


def _read_social(card: Card, ln: _Line, ignored: set[str]) -> None:
    """iPhone writes `X-SOCIALPROFILE;type=telegram;x-user=name:https://t.me/name`.

    A `telegram` or `whatsapp` line becomes a channel. Another line becomes a profile
    with the site as the type, or `website` without a type. A value that is not a
    link, for example `x-apple:name`, goes to the not-read list.
    """
    types = ln.params.get("TYPE", [])
    kinds = [t for t in types if t in ("telegram", "whatsapp")]
    if kinds:
        user = (ln.params.get("X-USER") or [""])[0] or ln.value.rstrip("/").rsplit("/", 1)[-1]
        if user:
            _add_channel(card, kinds[0], user.lstrip("@"), False)
        return
    url = ln.value.strip()
    if not url.startswith(("http://", "https://")) or len(url) > 2000:
        ignored.add("X-SOCIALPROFILE")
        return
    site = types[0] if types else "website"
    card.profiles.append({"site": site, "url": url})


_BDAY = re.compile(r"^(?:(\d{4})-?(\d{2})-?(\d{2})|--(\d{2})-?(\d{2}))(?:T.*)?$")


def _read_birthday(card: Card, ln: _Line) -> None:
    match = _BDAY.match(ln.value.strip())
    if not match:
        return
    omit = (ln.params.get("X-APPLE-OMIT-YEAR") or [""])[0]
    try:
        if match.group(4):
            month, day = int(match.group(4)), int(match.group(5))
            year = None
        else:
            year, month, day = (int(match.group(i)) for i in (1, 2, 3))
            if year in _NO_YEAR_PLACEHOLDERS or omit == str(year):
                year = None
        dt.date(year or 2000, month, day)  # checks the month and the day
    except ValueError:
        return
    if year is None:
        card.birthday_no_year = f"--{month:02d}-{day:02d}"
    else:
        card.birthday = dt.date(year, month, day)


_DEATHDATE = re.compile(r"^(\d{4})(?:-?(\d{2})-?(\d{2}))?(?:T.*)?$")


def _read_death(card: Card, ln: _Line) -> bool:
    """Read a DEATHDATE: `YYYYMMDD`, `YYYY-MM-DD` or only `YYYY`. False if it is not valid."""
    match = _DEATHDATE.match(ln.value.strip())
    if not match:
        return False
    try:
        if match.group(2):
            card.death_date = dt.date(*(int(match.group(i)) for i in (1, 2, 3)))
        else:
            if int(match.group(1)) < 1:
                return False
            card.death_year = match.group(1)
    except ValueError:
        return False
    return True


def _check_death(card: Card, ignored: set[str]) -> None:
    """Drop a death in the future or before the birthday, so that one card cannot fail the
    import of a whole file. The store checks the same two rules for `set_person`."""
    today = periods.today()
    year = card.death_date.year if card.death_date else int(card.death_year or 0)
    day = card.death_date
    bad = year > today.year or (day is not None and day > today)
    if card.birthday and (
        (day is not None and day < card.birthday) or (year and year < card.birthday.year)
    ):
        bad = True
    if bad:
        card.death_date = card.death_year = None
        ignored.add("DEATHDATE (not valid)")
