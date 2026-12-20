"""The controlled vocabulary: schemes, terms, labels, and the word-to-code resolution.

Every read takes an open connection and a Scope and returns plain dicts. The `label`
scheme follows the leak rule (docs/plans/done/vocabulary-plan.md, section 7): a key sees a
label term only if it holds the label that the term names. The writes check the clash
rule (section 4) and write an audit row. The caller owns the transaction.
"""

import json
import re
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from . import members
from .errors import invalid, not_found
from .scope import Scope

Row = dict[str, Any]

_CODE_RE = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")


def _audit(
    conn: psycopg.Connection,
    scope: Scope,
    tool: str,
    action: str,
    target_type: str,
    target_id: str | None,
    old: Any = None,
    new: Any = None,
) -> None:
    def dumps(obj: Any) -> str:
        return json.dumps(obj, default=str)

    conn.execute(
        "INSERT INTO audit_log (key_id, user_id, tool, action, target_type, target_id,"
        " old_values, new_values) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (
            scope.key_id,
            # The user of the key (migration 0030). The scope reads it from the user,
            # and the audit summary shows it (decision 3 of the build of step 1).
            scope.user_id,
            tool,
            action,
            target_type,
            target_id,
            Jsonb(old, dumps=dumps) if old is not None else None,
            Jsonb(new, dumps=dumps) if new is not None else None,
        ),
    )


def _norm(conn: psycopg.Connection, text: str | None) -> str | None:
    """The normal form of a word, from public.people_norm. None stays None."""
    if text is None:
        return None
    return conn.execute("SELECT public.people_norm(%s) AS norm", (text,)).fetchone()["norm"]


def _scheme_id(conn: psycopg.Connection, code: str) -> Any | None:
    row = conn.execute("SELECT id FROM vocabulary_schemes WHERE code = %s", (code,)).fetchone()
    return row["id"] if row else None


def _active_terms(conn: psycopg.Connection, sid: Any) -> list[Row]:
    """The active terms of the scheme: id, code and the normal form of the code."""
    return conn.execute(
        "SELECT id, code, public.people_norm(code) AS norm FROM vocabulary_terms"
        " WHERE scheme_id = %s AND is_active",
        (sid,),
    ).fetchall()


def _active_labels(conn: psycopg.Connection, sid: Any) -> list[Row]:
    """The labels of the active terms of the scheme: term id, code and the norm of label."""
    return conn.execute(
        "SELECT t.id AS term_id, t.code, public.people_norm(l.label) AS norm"
        " FROM vocabulary_term_labels l JOIN vocabulary_terms t ON t.id = l.term_id"
        " WHERE t.scheme_id = %s AND t.is_active",
        (sid,),
    ).fetchall()


def resolve(conn: psycopg.Connection, scheme: str, word: str) -> str | None:
    """The code of the term that `word` covers. None if it covers none, or more than one.

    A word covers a term when the normal form of the word equals the normal form of the
    code of the term or of one of its labels, in any language (the plan, section 4).
    """
    sid = _scheme_id(conn, scheme)
    if sid is None:
        return None
    n = _norm(conn, word)
    if n is None:
        return None
    covered: set[str] = set()
    for row in _active_terms(conn, sid):
        if row["norm"] == n:
            covered.add(row["code"])
    for row in _active_labels(conn, sid):
        if row["norm"] == n:
            covered.add(row["code"])
    if len(covered) == 1:
        return next(iter(covered))
    return None


def match_forms(conn: psycopg.Connection, scheme: str, word: str) -> list[str]:
    """The normal forms that a query of `word` must match (the plan, section 5).

    If the word covers one term of the scheme, the set is the normal form of the code of
    the term and the normal form of each of its labels. If the word covers no term, or
    more than one, the set is the normal form of the word alone.
    """
    n = _norm(conn, word)
    if n is None:
        return []
    code = resolve(conn, scheme, word)
    if code is None:
        return [n]
    sid = _scheme_id(conn, scheme)
    term = conn.execute(
        "SELECT id, public.people_norm(code) AS norm FROM vocabulary_terms"
        " WHERE scheme_id = %s AND code = %s AND is_active",
        (sid, code),
    ).fetchone()
    if term is None:
        return [n]
    tid = term["id"]
    forms: set[str] = {term["norm"]}
    rows = conn.execute(
        "SELECT public.people_norm(label) AS norm FROM vocabulary_term_labels WHERE term_id = %s",
        (tid,),
    ).fetchall()
    forms.update(r["norm"] for r in rows)
    return sorted(forms)


def _visible_label_codes(conn: psycopg.Connection, scope: Scope) -> set[str]:
    """The codes of the label terms the key sees (the leak rule, section 7).

    A term is visible only if its ID link (vocabulary_label_terms, migration 0032)
    points to a label the key holds. A term without a link is hidden for every key:
    with two labels of one name only one label can own the term, so the name of a
    term gives no visibility (the review of PR 169, bug 1).
    """
    rows = conn.execute(
        "SELECT t.code FROM vocabulary_terms t"
        " JOIN vocabulary_schemes s ON s.id = t.scheme_id AND s.code = 'label'"
        " JOIN vocabulary_label_terms vlt ON vlt.term_id = t.id"
        " JOIN entities e ON e.id = vlt.label_id AND e.type = 'label'"
        " WHERE t.is_active AND vlt.label_id = ANY(%s::uuid[])",
        (list(scope.label_ids),),
    ).fetchall()
    return {r["code"] for r in rows}


def list_schemes(conn: psycopg.Connection, scope: Scope) -> list[dict]:
    """Every scheme: code, label, definition and the term count.

    The count of the `label` scheme is the number of its terms that the key sees.
    """
    visible_labels: set[str] | None = None
    rows = conn.execute(
        "SELECT s.code, s.label, s.definition,"
        " (SELECT count(*) FROM vocabulary_terms t"
        "   WHERE t.scheme_id = s.id AND t.is_active) AS n"
        " FROM vocabulary_schemes s ORDER BY s.code"
    ).fetchall()
    out = []
    for r in rows:
        if r["code"] == "label":
            if visible_labels is None:
                visible_labels = _visible_label_codes(conn, scope)
            count = len(visible_labels)
        else:
            count = r["n"]
        out.append(
            {
                "code": r["code"],
                "label": r["label"],
                "definition": r["definition"],
                "term_count": count,
            }
        )
    return out


def get_scheme(
    conn: psycopg.Connection,
    scope: Scope,
    code: str,
    active_only: bool = True,
    language: str | None = None,
) -> dict:
    """One scheme and its terms, with the labels per language.

    The `label` scheme returns only the terms the key sees (the leak rule). With
    `active_only` (the tool) the terms are the active ones, and the term carries no
    `id`, `sort_order` or `is_active` (the tool surface pass of 2026-11-24, X10).
    Without it (the web page) every term comes, with its active flag, so the admin can
    switch it. `language` keeps the labels and the alternatives of that language only.
    """
    sid = _scheme_id(conn, code)
    if sid is None:
        raise not_found()
    lang = None
    if language:
        row = conn.execute("SELECT public.language_code(%s) AS code", (language,)).fetchone()
        lang = row["code"]
        if lang is None:
            raise invalid(
                f"The 'language' '{language}' is not a language the store knows. "
                'Use a language code, for example {"language": "nl"}.'
            )
    srow = conn.execute(
        "SELECT code, label, definition FROM vocabulary_schemes WHERE id = %s", (sid,)
    ).fetchone()
    visible = _visible_label_codes(conn, scope) if code == "label" else None
    if active_only:
        sql = (
            "SELECT id, code, definition, broader, sort_order, is_active FROM vocabulary_terms"
            " WHERE scheme_id = %s AND is_active ORDER BY sort_order, code"
        )
    else:
        sql = (
            "SELECT id, code, definition, broader, sort_order, is_active FROM vocabulary_terms"
            " WHERE scheme_id = %s ORDER BY sort_order, code"
        )
    terms = conn.execute(sql, (sid,)).fetchall()
    out_terms = []
    for t in terms:
        if code == "label" and t["code"] not in visible:
            continue
        labels = conn.execute(
            "SELECT language, label, kind FROM vocabulary_term_labels"
            " WHERE term_id = %s ORDER BY language, kind, label",
            (t["id"],),
        ).fetchall()
        preferred: dict[str, str] = {}
        alternatives: dict[str, list[str]] = {}
        for lab in labels:
            if lang and lab["language"] != lang:
                continue
            if lab["kind"] == "preferred":
                preferred[lab["language"]] = lab["label"]
            else:
                alternatives.setdefault(lab["language"], []).append(lab["label"])
        term: dict[str, Any] = {
            "code": t["code"],
            "label": preferred.get("en") or t["code"],
            "definition": t["definition"],
            "labels": preferred,
            "alternatives": {k: v for k, v in alternatives.items() if v},
            "broader": t["broader"],
        }
        if not active_only:
            # The web page shows the flag and the order. The tool answer does not.
            term["id"] = str(t["id"])
            term["sort_order"] = t["sort_order"]
            term["is_active"] = t["is_active"]
        out_terms.append(term)
    return {
        "scheme": {
            "code": srow["code"],
            "label": srow["label"],
            "definition": srow["definition"],
        },
        "terms": out_terms,
    }


def _clash(
    conn: psycopg.Connection, scheme_id: Any, words: list[str], term_id: Any = None
) -> str | None:
    """The normal form that a word of the term takes and that another active term of the
    scheme already uses, as a code or a label in any language. None if there is no clash.
    """
    mine = {}
    for w in words:
        n = _norm(conn, w)
        if n:
            mine[n] = w
    if not mine:
        return None
    for row in _active_terms(conn, scheme_id):
        if row["id"] != term_id and row["norm"] in mine:
            return row["norm"]
    for row in _active_labels(conn, scheme_id):
        if row["term_id"] != term_id and row["norm"] in mine:
            return row["norm"]
    return None


def add_scheme(
    conn: psycopg.Connection,
    scope: Scope,
    code: str,
    label: str,
    definition: str | None = None,
    audit: bool = True,
) -> dict:
    """Add a scheme. The web Vocabulary page calls it (write key)."""
    scope.require_write()
    code = (code or "").strip().lower()
    if not _CODE_RE.match(code):
        raise invalid(
            "A scheme code is lower case, of letters and numbers, with one underscore "
            "between the parts."
        )
    if _scheme_id(conn, code) is not None:
        raise invalid(f"The scheme '{code}' exists.")
    if not (label or "").strip():
        raise invalid("A scheme needs a label.")
    conn.execute(
        "INSERT INTO vocabulary_schemes (code, label, definition) VALUES (%s, %s, %s)",
        (code, label.strip(), (definition or "").strip() or None),
    )
    sid = _scheme_id(conn, code)
    if audit:
        _audit(conn, scope, "add_scheme", "create", "vocab_scheme", str(sid), new={"code": code})
    return {"code": code}


def _usable_label_id(conn: psycopg.Connection, name: str, user_id: str) -> str | None:
    """The label ID of a name among the labels the user can use, in a lower-case
    compare. The code of a term is lower case by the code rule, and the name rule
    makes a name unique among the labels of one user (the build plan, step 3)."""
    row = conn.execute(
        "SELECT id FROM entities WHERE type = 'label'"
        " AND lower(display_name) = lower(%s)"
        " AND id = ANY(%s::uuid[])",
        (name, members.usable_label_ids(conn, user_id)),
    ).fetchone()
    return str(row["id"]) if row else None


def add_term(
    conn: psycopg.Connection,
    scope: Scope,
    scheme: str,
    code: str,
    preferred: dict[str, str] | None = None,
    alternatives: dict[str, list[str]] | None = None,
    definition: str | None = None,
    broader: str | None = None,
    sort_order: int = 0,
    audit: bool = True,
) -> dict:
    """Add a term with its labels. The clash rule is checked before the write."""
    scope.require_write()
    sid = _scheme_id(conn, scheme)
    if sid is None:
        raise not_found()
    code = (code or "").strip().lower()
    if not _CODE_RE.match(code):
        raise invalid(
            "A term code is lower case, of letters and numbers, with one underscore "
            "between the parts."
        )
    label_id = None
    if scheme == "label":
        # The code of a term of the label scheme is the name of a label, and it
        # resolves inside the labels of the user of the page or the key (answer 3 of
        # the build plan): the name rule makes the name unique for the user, so an
        # ambiguous name never reaches this path. The term links to that label by ID
        # (vocabulary_label_terms, migration 0032).
        if scope.user_id is None:
            raise invalid("A term of the label scheme needs the user of the page or of the key.")
        label_id = _usable_label_id(conn, code, scope.user_id)
        if label_id is None:
            raise invalid(
                f"The label '{code}' is not a label of this user. "
                "Make the label first, then add the term."
            )
        taken = conn.execute(
            "SELECT 1 FROM vocabulary_label_terms WHERE label_id = %s", (label_id,)
        ).fetchone()
        if taken is not None:
            raise invalid(f"The label '{code}' already has a term of the label scheme.")
    preferred = preferred or {}
    alternatives = alternatives or {}
    words = [code]
    words.extend(v for v in preferred.values() if v and v.strip())
    words.extend(a for alts in alternatives.values() for a in alts if a and a.strip())
    clash = _clash(conn, sid, words)
    if clash is not None:
        raise invalid(f"The word with the normal form '{clash}' is in another term of the scheme.")
    row = conn.execute(
        "INSERT INTO vocabulary_terms (scheme_id, code, definition, broader, sort_order)"
        " VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (sid, code, (definition or "").strip() or None, broader, sort_order),
    ).fetchone()
    tid = row["id"]
    if label_id is not None:
        conn.execute(
            "INSERT INTO vocabulary_label_terms (term_id, label_id) VALUES (%s, %s)",
            (tid, label_id),
        )
    for lang, lab in preferred.items():
        if lab and lab.strip():
            conn.execute(
                "INSERT INTO vocabulary_term_labels (term_id, language, label, kind)"
                " VALUES (%s, %s, %s, 'preferred')",
                (tid, lang, lab.strip()),
            )
    for lang, alts in alternatives.items():
        for a in alts:
            if a and a.strip():
                conn.execute(
                    "INSERT INTO vocabulary_term_labels (term_id, language, label, kind)"
                    " VALUES (%s, %s, %s, 'alternative')",
                    (tid, lang, a.strip()),
                )
    if audit:
        _audit(
            conn,
            scope,
            "add_term",
            "create",
            "vocab_term",
            str(tid),
            new={"code": code, "scheme": scheme},
        )
    return {"code": code, "id": tid}


def edit_term(
    conn: psycopg.Connection,
    scope: Scope,
    scheme: str,
    term_id: str,
    preferred: dict[str, str] | None = None,
    alternatives: dict[str, list[str]] | None = None,
    definition: str | None = None,
    broader: str | None = None,
    sort_order: int | None = None,
    is_active: bool | None = None,
    audit: bool = True,
) -> dict:
    """Change the labels, the definition, the broader term, the sort order or the active
    flag of one term. The clash rule is checked before the write.
    """
    scope.require_write()
    sid = _scheme_id(conn, scheme)
    if sid is None:
        raise not_found()
    row = conn.execute(
        "SELECT id, code FROM vocabulary_terms WHERE id = %s AND scheme_id = %s",
        (term_id, sid),
    ).fetchone()
    if row is None:
        raise not_found()
    tid, code = row["id"], row["code"]
    preferred = preferred or {}
    alternatives = alternatives or {}
    words = [code]
    words.extend(v for v in preferred.values() if v and v.strip())
    words.extend(a for alts in alternatives.values() for a in alts if a and a.strip())
    clash = _clash(conn, sid, words, term_id=tid)
    if clash is not None:
        raise invalid(f"The word with the normal form '{clash}' is in another term of the scheme.")
    conn.execute("DELETE FROM vocabulary_term_labels WHERE term_id = %s", (tid,))
    for lang, lab in preferred.items():
        if lab and lab.strip():
            conn.execute(
                "INSERT INTO vocabulary_term_labels (term_id, language, label, kind)"
                " VALUES (%s, %s, %s, 'preferred')",
                (tid, lang, lab.strip()),
            )
    for lang, alts in alternatives.items():
        for a in alts:
            if a and a.strip():
                conn.execute(
                    "INSERT INTO vocabulary_term_labels (term_id, language, label, kind)"
                    " VALUES (%s, %s, %s, 'alternative')",
                    (tid, lang, a.strip()),
                )
    old = conn.execute(
        "SELECT definition, broader, sort_order, is_active FROM vocabulary_terms WHERE id = %s",
        (tid,),
    ).fetchone()
    new_definition = (
        old["definition"] if definition is None else ((definition or "").strip() or None)
    )
    new_broader = old["broader"] if broader is None else broader
    new_sort = old["sort_order"] if sort_order is None else sort_order
    new_active = old["is_active"] if is_active is None else is_active
    conn.execute(
        "UPDATE vocabulary_terms SET definition = %s, broader = %s, sort_order = %s,"
        " is_active = %s WHERE id = %s",
        (new_definition, new_broader, new_sort, new_active, tid),
    )
    if audit:
        _audit(
            conn,
            scope,
            "edit_term",
            "update",
            "vocab_term",
            str(tid),
            old={"definition": old["definition"], "broader": old["broader"]},
            new={"definition": new_definition, "broader": new_broader},
        )
    return {"code": code}
