"""The web app: server-rendered pages over the service layer.

One store key (KENWEAVE_UI_KEY) gives the scope for every page. Each page calls the same
service functions as the MCP tools, so the scope rules and the audit rows apply to every write.
"""

import datetime as dt
import json
import re
import secrets
import time
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote

import anyio.to_thread
import jinja2
from psycopg_pool import ConnectionPool
from starlette.applications import Starlette
from starlette.datastructures import FormData
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .. import (
    compliance,
    ee_hook,
    ee_loader,
    events,
    importer,
    kinship,
    licensing,
    merge,
    periods,
    requester,
    search,
    service,
    vcard,
    vocabulary,
)
from ..derived import DERIVED_RELATIONS
from ..errors import StoreError, invalid, not_found
from ..keys import (
    add_key,
    add_label,
    audit_write,
    clear_default_label,
    disable_key,
    enable_key,
    grant_labels,
    list_keys,
    revoke_labels,
    set_default_label,
    set_key_kind,
    set_key_person,
    set_key_requester_key,
    set_key_role,
)
from ..scope import VISIBLE_CTE, Scope, authenticate
from ..settings import setting
from . import security

HERE = Path(__file__).parent
PAGE_SIZE = 50
# The cap of the multi export (docs/plans/done/vcard-export-plan.md): the file is never cut at
# the cap. A bigger number is refused with a message.
VEXPORT_CAP = 500
IMPORT_TTL = 30 * 60
MAX_CARDS = 2000
MAX_FILE = 5 * 1024 * 1024
EXPIRED = StoreError("not_found", "This import has expired. Upload the file again.")
BLANK_ALIASES = 3
BLANK_CHANNELS = 4
BLANK_PROFILES = 1
# The page of each entity type, for the links of the label pages (docs/plans/admin-pages-plan.md).
_LINKS_BY_TYPE = {
    "person": "/people",
    "place": "/households",
    "household": "/households",
    "event": "/events",
    "project": "/projects",
}

MESSAGES = {
    "created": "Saved. The new record is below.",
    "saved": "Saved.",
    "ended": "The relation ended.",
    "added": "Added.",
    "merged": "The two records are merged.",
    "deleted": "The note is deleted.",
    "audience": "The audience of the note is saved.",
    "note_added": "The note is added.",
    "deleted_relation": "The relation is deleted.",
    "deleted_place": "The place is deleted.",
    "resolved": "The suggestion is decided.",
    "applied": "The word is in the list. The waiting places have it.",
    "key_granted": "The label is added to the key.",
    "key_revoked": "The label is removed from the key.",
    "key_disabled": "The key is disabled.",
    "key_enabled": "The key is active.",
    "key_role_set": "The role of the key is set.",
    "key_kind_set": "The kind of the key is set.",
    "key_person_set": "The person of the key is set.",
    "key_person_cleared": "The person of the key is cleared.",
    "key_person_kept": "The person of the key is kept.",
    "key_requester_key_set": "The public key of the key is set.",
    "label_saved": "The label is saved.",
    "policy_saved": "The policy of the label is saved.",
    "policy_cleared": "The policy of the label is cleared.",
    "deleted_person": "The person is deleted.",
    "forgotten_person": "The person is forgotten.",
    "kept": "The review is done. The periods of the person count from today.",
    "confirmed": "The value is confirmed.",
    "notice_recorded": "The notice is recorded. The open notices of the person are closed.",
    "value_deleted": "The value is deleted.",
    "request_closed": "The erasure request is closed.",
}
PREDICATES = [
    ("parent", "the parent of"),
    ("child", "the child of"),
    ("spouse", "the spouse of"),
    ("partner", "the partner of"),
    ("sibling", "the sibling of"),
    ("friend", "a friend of"),
    ("knows", "an acquaintance of"),
]
QUALIFIERS = ["biological", "adoptive", "step", "foster"]
DERIVED_TITLES = {
    "grandparent": "Grandparents",
    "grandchild": "Grandchildren",
    "parents_sibling": "Parent's siblings",
    "siblings_child": "Sibling's children",
    "cousin": "Cousins",
    "half_sibling": "Half-siblings",
    "step_parent": "Step-parents",
    "step_child": "Step-children",
    "step_sibling": "Step-siblings",
    "step_grandparent": "Step-grandparents",
    "step_grandchild": "Step-grandchildren",
    "parent_in_law": "Parents-in-law",
    "grandparent_in_law": "Grandparents-in-law",
    "child_in_law": "Children-in-law",
    "grandchild_in_law": "Grandchildren-in-law",
    "sibling_in_law": "Siblings-in-law",
}


def _date(value: Any) -> dt.date | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        raise StoreError("invalid_input", f"'{text}' is not a date (use YYYY-MM-DD).") from None


def _neighbours(people: list[dict], pid: str | None) -> tuple[dict | None, dict | None]:
    """The people before and after `pid` in the order of the main list.

    The arrows let a user walk through all people, for example to set the gender of each.
    """
    ids = [p["id"] for p in people]
    if pid not in ids:
        return None, None
    i = ids.index(pid)
    return (people[i - 1] if i > 0 else None), (people[i + 1] if i + 1 < len(people) else None)


def _safe_next(value: Any, default: str) -> str:
    """Only a path on this site. This blocks a redirect to another site."""
    text = str(value or "")
    if text.startswith("/") and not text.startswith("//") and "\\" not in text:
        return text
    return default


def _role_words(conn, scope) -> list[str]:
    """The active words of the `role` scheme, in the order of the scheme.

    The forms read the list from the scheme (the plan, section 8) instead of a fixed list
    in this file, so a new role term shows there without a code change.
    """
    return [t["code"] for t in vocabulary.get_scheme(conn, scope, "role")["terms"]]


_REVERSE = {
    "parent": "child", "child": "parent", "attends": "attended by",
    "member_of": "has member", "met_at": "met here",
}  # fmt: skip


def _rel_label(relation: dict) -> str:
    """The words for a relation, seen from the person of the page."""
    name = relation["predicate"]
    if relation["direction"] == "incoming":
        name = _REVERSE.get(name, name)
    if name == "knows":
        return "acquaintance"
    return name.replace("_", " ")


# The relation words that take the genitive on the person page: "parent of", "child of".
# The other words ("member of", "lives at", "met at") take no "of".
WORDS_OF = {"parent", "child", "spouse", "partner", "sibling", "friend", "acquaintance"}


def _relation_kinds(conn, scope: Scope, data: dict) -> dict[str, str]:
    """The pill word for each other end of the relations of the person page.

    A place holds the English label of its category term, or the code if the term has
    no label. A project holds "project", an event holds "event". A person holds no pill.
    A place that the key cannot see is absent (the leak rule).
    """
    kinds: dict[str, str] = {}
    place_ids: list[str] = []
    for r in data.get("relations") or []:
        other = r["other"]
        if other["type"] == "place":
            place_ids.append(other["id"])
        elif other["type"] == "project":
            kinds[other["id"]] = "project"
        elif other["type"] == "event":
            kinds[other["id"]] = "event"
    if place_ids:
        categories = service.place_categories(conn, scope, place_ids)
        terms = vocabulary.get_scheme(conn, scope, "place_category")["terms"]
        by_code = {t["code"]: t["label"] for t in terms}
        for place_id, category in categories.items():
            if category:
                kinds[place_id] = by_code.get(category, category)
    return kinds


# The languages the term forms show (the plan, section 9): English, Dutch and Hebrew.
LANGS = ("en", "nl", "he")
LANG_LABELS = {"en": "English", "nl": "Dutch", "he": "Hebrew"}
# The languages that the list of an alias shows first (the languages plan, section 7).
COMMON_LANGUAGES = ("he", "nl", "en")


def _language_choices(conn) -> list[dict]:
    """All languages for the list of an alias: the common ones first, then by English name."""
    everything = service.list_languages(conn)
    by_code = {x["code"]: x for x in everything}
    first = [by_code[c] for c in COMMON_LANGUAGES if c in by_code]
    return first + [x for x in everything if x["code"] not in COMMON_LANGUAGES]


def _labels_from_form(form: FormData) -> tuple[dict[str, str], dict[str, list[str]]]:
    """The preferred and the alternative labels of a term form, per language.

    The alternative labels go in one field per language, comma separated.
    """
    preferred: dict[str, str] = {}
    alternatives: dict[str, list[str]] = {}
    for lang in LANGS:
        value = str(form.get(f"label_{lang}") or "").strip()
        if value:
            preferred[lang] = value
        alt = str(form.get(f"alt_{lang}") or "").strip()
        if alt:
            alternatives[lang] = [x.strip() for x in alt.split(",") if x.strip()]
    return preferred, alternatives


class WebApp:
    def __init__(
        self,
        pool: ConnectionPool,
        key: str | None,
        csrf: security.Csrf,
        admin_writes: bool = False,
        extra_template_dirs: Sequence[str] = (),
    ):
        self.pool = pool
        self.key = key
        self.csrf = csrf
        self.admin_writes = admin_writes
        # The templates of the core and the extra folders of the paid features (ee/),
        # registered through the hook, share one environment.
        self.env = jinja2.Environment(
            loader=jinja2.FileSystemLoader([HERE / "templates", *extra_template_dirs]),
            autoescape=True,
        )
        self.env.globals["rel_label"] = _rel_label
        self.env.globals["words_of"] = WORDS_OF
        # The audit detail shows the stored values as JSON, as the CLI does, not as Python text.
        self.env.filters["as_json"] = lambda v: json.dumps(
            v, ensure_ascii=False, indent=2, sort_keys=True, default=str
        )
        self.imports: dict[str, dict] = {}

    # --- helpers -------------------------------------------------------------------------

    def render(self, request: Request, template: str, status: int = 200, **ctx: Any) -> Response:
        fresh = security.COOKIE not in request.cookies
        cookie = request.cookies.get(security.COOKIE) or secrets.token_urlsafe(32)
        ctx.setdefault("scope", None)
        ctx["csrf_token"] = self.csrf.token_for(cookie)
        ctx["admin_writes"] = self.admin_writes
        ctx["messages"] = MESSAGES
        ctx["done"] = request.query_params.get("done")
        ctx["path"] = request.url.path
        html = self.env.get_template(template).render(**ctx)
        response = HTMLResponse(html, status_code=status)
        if fresh:
            response.set_cookie(security.COOKIE, cookie, httponly=True, samesite="strict", path="/")
        return response

    async def run(
        self, request: Request, work: Callable[[Any, Scope], Response | dict]
    ) -> Response:
        """Run `work(conn, scope)` in a thread and in one transaction.

        `work` returns a Response, or a dict with a "template" key and the page context.
        A StoreError rolls the transaction back and shows an error page.
        """

        def job() -> tuple[Scope | None, Any, StoreError | None]:
            with self.pool.connection() as conn:
                scope = authenticate(conn, self.key)
                if scope is None:
                    return None, None, None
                try:
                    return scope, work(conn, scope), None
                except StoreError as exc:
                    conn.rollback()
                    return scope, None, exc

        scope, result, error = await anyio.to_thread.run_sync(job)
        if scope is None:
            return self.render(request, "nokey.html", status=503)
        if error is not None:
            status = {"not_found": 404, "forbidden": 403}.get(error.code, 400)
            return self.render(request, "error.html", status=status, scope=scope, error=error)
        if isinstance(result, Response):
            return result
        template = result.pop("template")
        return self.render(request, template, scope=scope, **result)

    def form_error(
        self, request: Request, template: str, scope: Scope, error: StoreError, **ctx: Any
    ) -> Response:
        return self.render(request, template, status=400, scope=scope, error=error, **ctx)

    # --- people --------------------------------------------------------------------------

    async def index(self, request: Request) -> Response:
        q = request.query_params.get("q", "").strip()
        label = request.query_params.get("label") or None
        page = (
            max(int(request.query_params.get("page", "1") or 1), 1)
            if (request.query_params.get("page", "1") or "1").isdigit()
            else 1
        )

        def work(conn, scope):
            found = service.list_people(
                conn, scope, query=q or None, label_id=label,
                offset=(page - 1) * PAGE_SIZE, limit=PAGE_SIZE,
            )  # fmt: skip
            return {
                "template": "index.html",
                "people": found["people"],
                "total": found["total"],
                "labels": service.list_labels(conn, scope),
                "q": q,
                "label": label,
                "page": page,
                "pages": max((found["total"] + PAGE_SIZE - 1) // PAGE_SIZE, 1),
            }

        return await self.run(request, work)

    async def person(self, request: Request) -> Response:
        pid = request.path_params["pid"]
        near_q = request.query_params.get("near", "").strip() or None

        def work(conn, scope):
            data = service.get_person(
                conn, scope, pid, ["relations", "household", "channels", "notes"]
            )
            derived = []
            page_events = None
            if scope.can_see("relations"):
                for name in DERIVED_RELATIONS:
                    found = service.related(conn, scope, pid, name)["items"]
                    if found:
                        derived.append({"title": DERIVED_TITLES[name], "results": found})
                # The store derives a sibling from two people who share a parent. The
                # `sibling` of related gives them, but a stored sibling sits under
                # "Relations" and a half-sibling under its own row. This row lists the
                # siblings that would show nowhere else on the page.
                siblings = service.related(conn, scope, pid, "sibling")["items"]
                half = {
                    i["person"]["id"]
                    for i in service.related(conn, scope, pid, "half_sibling")["items"]
                }
                stored = {
                    r["other"]["id"] for r in data["relations"] if r["predicate"] == "sibling"
                }
                siblings = [
                    i
                    for i in siblings
                    if i["person"]["id"] not in half and i["person"]["id"] not in stored
                ]
                if siblings:
                    pos = next(
                        (idx for idx, d in enumerate(derived) if d["title"] == "Half-siblings"),
                        len(derived),
                    )
                    derived.insert(pos + 1, {"title": "Siblings", "results": siblings})
                page_events = events.find_event(conn, scope, person_id=pid, limit=50)
            people = service.list_people(conn, scope, limit=1000)["people"]
            if near_q:
                # The search result replaces the near people. The key sees only visible people.
                near = [f["person"] for f in service.find_person(conn, scope, query=near_q)]
            else:
                near = service.near_people(conn, scope, pid, "person")
            prev, nxt = _neighbours(people, pid)
            labels_list = service.entity_labels(conn, scope, pid)
            # The source next to a value (the GDPR plan, part 1): a mark by (field, item)
            # and by field. The template shows the kind, and 'proposed' for a web value.
            source_marks: dict[str, dict] = {}
            source_by_field: dict[str, list[dict]] = {}
            for src in data.get("sources") or []:
                mark = {"kind": src["kind"], "proposed": src["proposed"]}
                source_marks[f"{src['field']}|{src['item'] or ''}"] = mark
                source_by_field.setdefault(src["field"], []).append(mark)
            # The source mark of each note, keyed by the note id. A note source has no item
            # (one source per note), so it is matched by the id of the note. The mark shows
            # only for a note the key sees, as data['notes'] holds only those: a mark shows
            # only where its value shows.
            note_marks: dict[str, dict] = {}
            if scope.can_see("notes"):
                visible_notes = [n["id"] for n in data.get("notes") or []]
                if visible_notes:
                    rows = conn.execute(
                        "SELECT target_id, kind, status FROM fact_sources"
                        " WHERE target_type = 'entity' AND field = 'note'"
                        " AND target_id = ANY(%s::uuid[])",
                        (visible_notes,),
                    ).fetchall()
                    for r in rows:
                        note_marks[str(r["target_id"])] = {
                            "kind": r["kind"],
                            "proposed": r["status"] == "proposed",
                        }
            ctx = {
                "template": "person.html",
                "data": data,
                # The pill word for each other end of the relations (the kind of the link).
                "kinds": _relation_kinds(conn, scope, data),
                "labels": labels_list,
                # Decision 2 of the GDPR plan: forget is the default for a person in a
                # family graph, delete for the rest, for example a work contact.
                "default_rights": "forget"
                if any(lab["name"] == "family" for lab in labels_list)
                else "delete",
                # The audience selects list the labels the key holds. Each select starts at
                # the audience of its note, so a click on "Set" without a choice changes nothing.
                "all_labels": service.list_labels(conn, scope),
                "audiences": service.note_audiences(
                    conn, scope, [n["id"] for n in data.get("notes") or []]
                ),
                "derived": derived,
                # The household form lists households only. The event form lists all places.
                "households": service.list_places(conn, scope, category="household"),
                "places": service.list_places(conn, scope),
                "people": people,
                "near": near,
                "near_q": near_q,
                "prev": prev,
                "next": nxt,
                "predicates": PREDICATES,
                "qualifiers": QUALIFIERS,
                "language_names": {x["code"]: x["name"] for x in service.list_languages(conn)},
                "source_marks": source_marks,
                "source_by_field": source_by_field,
                "note_marks": note_marks,
            }
            if page_events is not None:
                ctx["events"] = page_events
            return ctx

        return await self.run(request, work)

    def _person_context(self, conn, scope, values: dict) -> dict:
        people = service.list_people(conn, scope, limit=1000)["people"]
        prev, nxt = _neighbours(people, values.get("id"))
        return {
            "template": "person_form.html",
            "v": values,
            "all_labels": service.list_labels(conn, scope),
            "people": people,
            "prev": prev,
            "next": nxt,
            "blank_aliases": BLANK_ALIASES,
            "blank_channels": BLANK_CHANNELS,
            "blank_profiles": BLANK_PROFILES,
            "languages": _language_choices(conn),
            "error": None,
        }

    @staticmethod
    def _blank_person(scope: Scope) -> dict:
        return {
            "id": None, "name": "", "given_name": "", "middle_name": "", "family_name": "",
            "description": "", "gender": "", "birthday": "",
            "birthday_no_year": "", "died": "", "aliases": [], "channels": [], "profiles": [],
            "interests": "", "likes": "", "dislikes": "", "enrichment": None,
            "labels": [scope.default_label_id] if scope.default_label_id else [],
        }  # fmt: skip

    async def person_new(self, request: Request) -> Response:
        def work(conn, scope):
            return self._person_context(conn, scope, self._blank_person(scope))

        return await self.run(request, work)

    async def person_edit(self, request: Request) -> Response:
        pid = request.path_params["pid"]

        def work(conn, scope):
            data = service.get_person(conn, scope, pid, ["channels"])
            p = data["person"]
            props = p.get("properties") or {}
            birthday = p.get("birthday") or ""
            values = {
                "id": pid,
                "name": p["name"] or "",
                "given_name": p.get("given_name") or "",
                "middle_name": p.get("middle_name") or "",
                "family_name": p.get("family_name") or "",
                "description": p["description"] or "",
                "gender": p.get("gender") or "",
                # get_person shows a birthday without a year as `--MM-DD`. The form has a
                # separate field for it.
                "birthday": "" if birthday.startswith("--") else birthday,
                "birthday_no_year": props.get("birthday_no_year") or "",
                "died": p.get("died") or "",
                "aliases": [
                    {**a, "used_by": [u["id"] for u in a["used_by"]]} for a in p["aliases"]
                ],
                "channels": data.get("channels", []),
                "profiles": props.get("profiles") or [],
                "interests": ", ".join(props.get("interests") or []),
                "likes": ", ".join(props.get("likes") or []),
                "dislikes": ", ".join(props.get("dislikes") or []),
                "enrichment": props.get("enrichment"),
                "labels": [x["id"] for x in service.entity_labels(conn, scope, pid)],
            }
            return self._person_context(conn, scope, values)

        return await self.run(request, work)

    @staticmethod
    def _read_person_form(form: FormData) -> dict:
        def text(name: str) -> str:
            return str(form.get(name) or "").strip()

        aliases, channels = [], []
        for i in range(50):
            if f"alias_name_{i}" not in form:
                break
            aliases.append(
                {
                    "name": text(f"alias_name_{i}"),
                    "language": text(f"alias_lang_{i}"),
                    "kind": text(f"alias_kind_{i}") or "alias",
                    "used_by": [str(u) for u in form.getlist(f"alias_users_{i}")],
                }
            )
        preferred = text("chan_pref")
        for i in range(50):
            if f"chan_kind_{i}" not in form:
                break
            channels.append(
                {
                    "kind": text(f"chan_kind_{i}"),
                    "value": text(f"chan_value_{i}"),
                    "preferred": preferred == str(i),
                }
            )
        profiles = []
        for i in range(50):
            if f"profile_site_{i}" not in form:
                break
            profiles.append({"site": text(f"profile_site_{i}"), "url": text(f"profile_url_{i}")})

        # A list is comma separated. The enrichment is a status, a day and one URL per line.
        def items(name: str) -> list[str]:
            return [x for x in (s.strip() for s in text(name).split(",")) if x]

        enrichment = None
        if text("enrich_status"):
            sources = str(form.get("enrich_sources") or "")
            enrichment = {
                "status": text("enrich_status"),
                "checked_at": text("enrich_checked_at"),
                "sources": [s.strip() for s in sources.splitlines() if s.strip()],
            }
        return {
            "name": text("name"), "given_name": text("given_name"),
            "middle_name": text("middle_name"), "family_name": text("family_name"),
            "description": text("description"), "gender": text("gender"),
            "birthday": text("birthday"), "birthday_no_year": text("birthday_no_year"),
            "died": text("died"), "aliases": aliases, "channels": channels, "profiles": profiles,
            "interests": items("interests"), "likes": items("likes"),
            "dislikes": items("dislikes"), "enrichment": enrichment,
            "labels": [str(x) for x in form.getlist("labels") if x],
        }  # fmt: skip

    def _save_person(self, conn, scope: Scope, pid: str | None, v: dict) -> str:
        birthday = _date(v["birthday"])
        # An empty form row is not a profile.
        profiles = [p for p in v["profiles"] if p["site"] or p["url"]]
        # The form shows the current value, so an empty list or an empty status is a clear.
        interests = v["interests"] or None
        likes = v["likes"] or None
        dislikes = v["dislikes"] or None
        enrichment = v["enrichment"]
        # The same three forms and the same errors as the tool `set_person`. An empty field
        # on an existing person clears the death.
        death = service.died_changes(v["died"]) if v["died"] else {"death_date": None, "died": None}
        if pid is None:
            pid = service.create_person(
                conn, scope, name=v["name"], given_name=v["given_name"],
                middle_name=v["middle_name"], family_name=v["family_name"],
                description=v["description"],
                gender=v["gender"] or None, birthday=birthday,
                birthday_no_year=v["birthday_no_year"] or None, labels=v["labels"],
                death_date=death["death_date"], died=death["died"],
                profiles=profiles or None,
                interests=interests, likes=likes, dislikes=dislikes, enrichment=enrichment,
            )["person"]["id"]  # fmt: skip
        else:
            changes: dict[str, Any] = {
                "name": v["name"], "given_name": v["given_name"] or None,
                "middle_name": v["middle_name"] or None, "family_name": v["family_name"] or None,
                "description": v["description"],
                "birthday": birthday, "birthday_no_year": v["birthday_no_year"] or None,
            }  # fmt: skip
            if scope.can_see("gender"):
                changes["gender"] = v["gender"] or None
            changes.update(death)
            if not scope.can_see("birthday"):
                for key in ("birthday", "birthday_no_year", "death_date", "died"):
                    changes.pop(key)
            if scope.can_see("properties"):
                changes["profiles"] = profiles or None
                changes["interests"] = interests
                changes["likes"] = likes
                changes["dislikes"] = dislikes
                changes["enrichment"] = enrichment
            service.update_person(conn, scope, pid, changes)
            service.set_labels(conn, scope, pid, v["labels"])
        service.set_aliases(conn, scope, pid, v["aliases"])
        if scope.can_see("channels"):
            service.set_channels(conn, scope, pid, v["channels"])
        return pid

    def _post_person(self, pid_from_path: bool) -> Callable:
        async def handler(request: Request) -> Response:
            pid = request.path_params["pid"] if pid_from_path else None
            values = self._read_person_form(request.state.form)

            def work(conn, scope):
                # The savepoint keeps the page usable after an error: the form shows again.
                try:
                    with conn.transaction():
                        new_id = self._save_person(conn, scope, pid, values)
                except StoreError as exc:
                    ctx = self._person_context(conn, scope, {**values, "id": pid})
                    ctx["error"] = exc
                    return self.render(request, ctx.pop("template"), status=400, scope=scope, **ctx)
                done = "saved" if pid else "created"
                if pid and request.state.form.get("then") == "next":
                    # Look up the next person after the save, because a new name can move
                    # the person in the list.
                    people = service.list_people(conn, scope, limit=1000)["people"]
                    _, nxt = _neighbours(people, new_id)
                    if nxt:
                        return RedirectResponse(
                            f"/people/{nxt['id']}/edit?done={done}", status_code=303
                        )
                return RedirectResponse(f"/people/{new_id}?done={done}", status_code=303)

            return await self.run(request, work)

        return handler

    # --- households ----------------------------------------------------------------------

    async def households(self, request: Request) -> Response:
        label = request.query_params.get("label") or None

        def work(conn, scope):
            return {
                "template": "households.html",
                "places": service.list_places(conn, scope, label_id=label),
                "labels": service.list_labels(conn, scope),
                "label": label,
            }

        return await self.run(request, work)

    async def household(self, request: Request) -> Response:
        place_id = request.path_params["hid"]
        near_q = request.query_params.get("near", "").strip() or None

        def work(conn, scope):
            data = service.get_place(conn, scope, place_id, include_ended=True)
            # Only a household has people who live there. The members who have left do not
            # count. The flag comes from the store (one definition of current, periods.py).
            current = [m["person"] for m in data["members"] if m["current"]]
            ties = (
                kinship.household_relations(conn, scope, current)
                if data["place"].get("category") == "household"
                else None
            )
            if near_q:
                # The search result replaces the near people. The key sees only visible people.
                near = [f["person"] for f in service.find_person(conn, scope, query=near_q)]
            else:
                near = service.near_people(conn, scope, place_id, "place")
            notes = service.notes_about(conn, scope, place_id)
            return {
                "template": "household.html",
                **data,
                "labels": service.entity_labels(conn, scope, place_id),
                "ties": ties,
                "notes": notes,
                # The audience selects list the labels the key holds. Each select starts at
                # the audience of its note, so a click on "Set" without a choice changes nothing.
                "all_labels": service.list_labels(conn, scope),
                "audiences": service.note_audiences(conn, scope, [n["id"] for n in notes]),
                "near": near,
                "near_q": near_q,
                "roles": _role_words(conn, scope),
            }

        return await self.run(request, work)

    async def household_form(self, request: Request) -> Response:
        place_id = request.path_params.get("hid")

        def work(conn, scope):
            place = {"name": "", "address": {}}
            if place_id:
                place = service.get_place(conn, scope, place_id)["place"]
                # The form shows the current labels, as the person form does.
                current = [x["id"] for x in service.entity_labels(conn, scope, place_id)]
            else:
                # A new place gets the default label when nothing is checked.
                current = [scope.default_label_id] if scope.default_label_id else []
            address = dict(place.get("address") or {})
            # The form shows the name of the country. The save turns it back into the code.
            if address.get("country_name"):
                address["country"] = address["country_name"]
            category = place.get("category")
            return {
                "template": "household_form.html",
                "place": place,
                "place_id": place_id,
                "is_household": category == "household",
                "v": {
                    "name": place["name"] or "",
                    "category": category or "",
                    "labels": current,
                    **address,
                },
                "all_labels": service.list_labels(conn, scope),
                "categories": service.list_categories(conn),
                "countries": service.list_countries(conn),
                "error": None,
            }

        return await self.run(request, work)

    async def household_save(self, request: Request) -> Response:
        place_id = request.path_params.get("hid")
        form = request.state.form
        name = str(form.get("name") or "")
        category = str(form.get("category") or "")
        address = {
            k: str(form.get(k) or "") for k in ("street", "unit", "postal_code", "city", "country")
        }
        labels = [str(x) for x in form.getlist("labels") if x]

        def work(conn, scope):
            error = None
            new_id = place_id
            place_ctx = {"name": name}
            try:
                # The savepoint keeps the write atomic: a refused label cancels the
                # change of the name or the address in the same transaction.
                with conn.transaction():
                    if place_id:
                        # The edit page opens for households and other places. The save goes
                        # to the function that fits the category. The labels always go
                        # through set_labels, so an edit needs at least one label.
                        data = service.get_place(conn, scope, place_id)
                        place_ctx = data["place"]
                        if data["place"].get("category") == "household":
                            service.update_household(conn, scope, place_id, name, address)
                        else:
                            service.set_place(
                                conn,
                                scope,
                                place_id=place_id,
                                name=name or None,
                                category=category,
                                address=address or None,
                            )
                        service.set_labels(conn, scope, place_id, labels)
                    else:
                        new_id = service.create_household(conn, scope, name, address)["place"]["id"]
                        # A form without a checked box keeps the default label.
                        if labels:
                            service.set_labels(conn, scope, new_id, labels)
            except StoreError as exc:
                error = exc
            if error:
                return self.render(
                    request, "household_form.html", status=400, scope=scope, error=error,
                    place_id=place_id, place=place_ctx,
                    is_household=place_ctx.get("category") == "household" or place_id is None,
                    v={"name": name, "category": category, "labels": labels, **address},
                    all_labels=service.list_labels(conn, scope),
                    categories=service.list_categories(conn),
                    countries=service.list_countries(conn),
                )  # fmt: skip
            return RedirectResponse(
                f"/households/{new_id}?done={'saved' if place_id else 'created'}", status_code=303
            )

        return await self.run(request, work)

    async def member_add(self, request: Request) -> Response:
        form = request.state.form
        place_id = str(form.get("place_id") or "")
        predicate = str(form.get("predicate") or "lives_at")
        role = str(form.get("role") or "") or None
        back = _safe_next(form.get("next"), f"/households/{place_id}")

        def work(conn, scope):
            with conn.transaction():
                service.add_relation(
                    conn, scope, str(form.get("person_id") or ""), predicate, place_id,
                    role=role,
                    start_date=_date(form.get("start_date")), end_date=_date(form.get("end_date")),
                )  # fmt: skip
            return RedirectResponse(f"{back}?done=added", status_code=303)

        return await self.run(request, work)

    # --- projects ------------------------------------------------------------------------

    async def projects(self, request: Request) -> Response:
        label = request.query_params.get("label") or None

        def work(conn, scope):
            return {
                "template": "projects.html",
                "projects": service.list_projects(conn, scope, label_id=label),
                "labels": service.list_labels(conn, scope),
                "label": label,
            }

        return await self.run(request, work)

    @staticmethod
    def _blank_project(scope: Scope) -> dict:
        return {
            "id": None,
            "name": "",
            "description": "",
            "status": "active",
            "links": [],
            # A new project gets the default label when nothing is checked.
            "labels": [scope.default_label_id] if scope.default_label_id else [],
        }

    def _project_context(self, conn, scope, values: dict) -> dict:
        return {
            "template": "project_form.html",
            "v": values,
            "blank_links": BLANK_PROFILES,
            "statuses": ["active", "paused", "ended"],
            "all_labels": service.list_labels(conn, scope),
            "error": None,
        }

    async def project_new(self, request: Request) -> Response:
        def work(conn, scope):
            return self._project_context(conn, scope, self._blank_project(scope))

        return await self.run(request, work)

    async def project_edit(self, request: Request) -> Response:
        pid = request.path_params["pid"]

        def work(conn, scope):
            data = service.get_project(conn, scope, pid)
            p = data["project"]
            values = {
                "id": pid,
                "name": p.get("name") or "",
                "description": p.get("description") or "",
                "status": p.get("status") or "active",
                "links": p.get("links") or [],
                # The form shows the current labels, as the person form does.
                "labels": [x["id"] for x in service.entity_labels(conn, scope, pid)],
            }
            return self._project_context(conn, scope, values)

        return await self.run(request, work)

    async def project(self, request: Request) -> Response:
        pid = request.path_params["pid"]

        def work(conn, scope):
            data = service.get_project(conn, scope, pid, include_ended=True)
            people = service.list_people(conn, scope, limit=1000)["people"]
            return {
                "template": "project.html",
                **data,
                "labels": service.entity_labels(conn, scope, pid),
                "people": people,
                "roles": _role_words(conn, scope),
            }

        return await self.run(request, work)

    @staticmethod
    def _read_project_form(form: FormData) -> dict:
        def text(name: str) -> str:
            return str(form.get(name) or "").strip()

        links = []
        for i in range(50):
            if f"link_site_{i}" not in form:
                break
            links.append({"site": text(f"link_site_{i}"), "url": text(f"link_url_{i}")})
        return {
            "name": text("name"),
            "description": text("description"),
            "status": text("status") or "active",
            "links": [lk for lk in links if lk["site"] or lk["url"]],
            "labels": [str(x) for x in form.getlist("labels") if x],
        }

    def _post_project(self, pid_from_path: bool) -> Callable:
        async def handler(request: Request) -> Response:
            pid = request.path_params["pid"] if pid_from_path else None
            v = self._read_project_form(request.state.form)

            def work(conn, scope):
                # The form shows the current values, so an empty text or an empty list is
                # a clear. A key without the field group properties gives no links, so
                # the stored links stay.
                links = v["links"] if scope.can_see("properties") else None
                try:
                    with conn.transaction():
                        out = service.set_project(
                            conn,
                            scope,
                            project_id=pid,
                            name=v["name"] or None,
                            description=v["description"],
                            status=v["status"],
                            links=links,
                        )
                        new_id = out["project"]["id"]
                        # An edit always sets the labels, so it needs at least one. A new
                        # project without a checked box keeps the default label.
                        if pid or v["labels"]:
                            service.set_labels(conn, scope, new_id, v["labels"])
                except StoreError as exc:
                    ctx = self._project_context(conn, scope, {**v, "id": pid})
                    ctx["error"] = exc
                    return self.render(request, ctx.pop("template"), status=400, scope=scope, **ctx)
                done = "saved" if pid else "created"
                return RedirectResponse(
                    f"/projects/{out['project']['id']}?done={done}", status_code=303
                )

            return await self.run(request, work)

        return handler

    # --- relations -----------------------------------------------------------------------

    async def relation_add(self, request: Request) -> Response:
        form = request.state.form
        person_id = str(form.get("person_id") or "")
        back = _safe_next(form.get("next"), f"/people/{person_id}")

        def work(conn, scope):
            with conn.transaction():
                service.add_relation(
                    conn, scope, person_id, str(form.get("predicate") or ""),
                    str(form.get("other_id") or ""),
                    qualifier=str(form.get("qualifier") or "") or None,
                    start_date=_date(form.get("start_date")), end_date=_date(form.get("end_date")),
                )  # fmt: skip
            return RedirectResponse(f"{back}?done=added", status_code=303)

        return await self.run(request, work)

    async def relation_end(self, request: Request) -> Response:
        rel_id = request.path_params["rid"]
        form = request.state.form
        back = _safe_next(form.get("next"), "/")

        def work(conn, scope):
            with conn.transaction():
                service.end_relation(conn, scope, rel_id, _date(form.get("end_date")))
            return RedirectResponse(f"{back}?done=ended", status_code=303)

        return await self.run(request, work)

    # --- notes ---------------------------------------------------------------------------

    async def note_delete(self, request: Request) -> Response:
        note_id = request.path_params["nid"]
        form = request.state.form
        back = _safe_next(form.get("next"), "/")

        def work(conn, scope):
            with conn.transaction():
                service.delete_note(conn, scope, note_id)
            return RedirectResponse(f"{back}?done=deleted", status_code=303)

        return await self.run(request, work)

    async def note_audience(self, request: Request) -> Response:
        note_id = request.path_params["nid"]
        form = request.state.form
        back = _safe_next(form.get("next"), "/")

        def work(conn, scope):
            with conn.transaction():
                service.set_note_audience(conn, scope, note_id, str(form.get("label_id") or ""))
            return RedirectResponse(f"{back}?done=audience", status_code=303)

        return await self.run(request, work)

    async def note_done(self, request: Request) -> Response:
        """The Done button of a follow-up (the follow-up plan, section 10): a new note
        with the text `Done.` closes the follow-up. The closing note gets the label of
        the follow-up, as the service gives it when the call gives no audience."""
        note_id = request.path_params["nid"]
        form = request.state.form
        back = _safe_next(form.get("next"), "/")

        def work(conn, scope):
            with conn.transaction():
                service.add_note(conn, scope, "Done.", closes=note_id)
            return RedirectResponse(f"{back}?done=follow_up_done", status_code=303)

        return await self.run(request, work)

    async def person_note_add(self, request: Request) -> Response:
        pid = request.path_params["pid"]
        form = request.state.form

        def work(conn, scope):
            with conn.transaction():
                service.add_note(
                    conn,
                    scope,
                    str(form.get("text") or ""),
                    date=_date(form.get("date")),
                    linked_ids=[pid],
                    audience=str(form.get("audience") or "").strip() or None,
                    # An empty field makes a normal note; a date makes a follow-up
                    # (the follow-up plan, section 10).
                    due=_date(form.get("due")),
                )
            return RedirectResponse(f"/people/{pid}?done=note_added", status_code=303)

        return await self.run(request, work)

    async def place_note_add(self, request: Request) -> Response:
        hid = request.path_params["hid"]
        form = request.state.form

        def work(conn, scope):
            with conn.transaction():
                service.add_note(
                    conn,
                    scope,
                    str(form.get("text") or ""),
                    date=_date(form.get("date")),
                    linked_ids=[hid],
                    audience=str(form.get("audience") or "").strip() or None,
                )
            return RedirectResponse(f"/households/{hid}?done=note_added", status_code=303)

        return await self.run(request, work)

    async def relation_delete(self, request: Request) -> Response:
        rel_id = request.path_params["rid"]
        form = request.state.form
        back = _safe_next(form.get("next"), "/")

        def work(conn, scope):
            with conn.transaction():
                service.delete_relation(conn, scope, rel_id)
            return RedirectResponse(f"{back}?done=deleted_relation", status_code=303)

        return await self.run(request, work)

    async def place_delete(self, request: Request) -> Response:
        place_id = request.path_params["hid"]
        form = request.state.form
        back = _safe_next(form.get("next"), "/households")

        def work(conn, scope):
            with conn.transaction():
                service.delete_place(conn, scope, place_id)
            return RedirectResponse(f"{back}?done=deleted_place", status_code=303)

        return await self.run(request, work)

    # --- the rights of a person: delete, forget and export (the GDPR plan, part 7) ------

    def _rights_context(self, conn, scope: Scope, pid: str, action: str) -> dict:
        """The page of the confirmation: it names what goes, with the notes first."""
        data = service.get_person(conn, scope, pid, ["relations", "household", "channels", "notes"])
        pid_ = str(data["person"]["id"])
        # The notes that link the person and other people go too, because their text can
        # name the person. The confirmation page lists them first.
        notes = []
        for n in data.get("notes") or []:
            others = [e for e in n["linked"] if e["id"] != pid_]
            notes.append({"note": n, "others": others})
        notes.sort(key=lambda x: (not x["others"], x["note"]["date"]))
        labels = service.entity_labels(conn, scope, pid)
        # Decision 2 of the GDPR plan: forget is the default for a person in a family
        # graph, delete for the rest, for example a work contact.
        default_rights = "forget" if any(lab["name"] == "family" for lab in labels) else "delete"
        return {
            "template": "rights.html",
            "action": action,
            "data": data,
            "notes": notes,
            "relations_count": len(data.get("relations") or []),
            "default_rights": default_rights,
            "placeholder": "",
            "error": None,
        }

    async def person_delete_page(self, request: Request) -> Response:
        pid = request.path_params["pid"]

        def work(conn, scope):
            self._admin_gate(scope)
            return self._rights_context(conn, scope, pid, "delete")

        return await self.run(request, work)

    async def person_forget_page(self, request: Request) -> Response:
        pid = request.path_params["pid"]

        def work(conn, scope):
            self._admin_gate(scope)
            return self._rights_context(conn, scope, pid, "forget")

        return await self.run(request, work)

    async def person_delete(self, request: Request) -> Response:
        pid = request.path_params["pid"]
        form = request.state.form
        back = _safe_next(form.get("next"), "/people")

        def work(conn, scope):
            self._write_gate(scope)
            with conn.transaction():
                service.delete_person(conn, scope, pid)
            return RedirectResponse(f"{back}?done=deleted_person", status_code=303)

        return await self.run(request, work)

    async def person_forget(self, request: Request) -> Response:
        pid = request.path_params["pid"]
        form = request.state.form
        back = _safe_next(form.get("next"), "/people")

        def work(conn, scope):
            self._write_gate(scope)
            with conn.transaction():
                service.forget_person(conn, scope, pid, str(form.get("placeholder") or ""))
            return RedirectResponse(f"{back}?done=forgotten_person", status_code=303)

        return await self.run(request, work)

    async def person_export(self, request: Request) -> Response:
        pid = request.path_params["pid"]

        def work(conn, scope):
            self._admin_gate(scope)
            data = service.export_person(conn, scope, pid)
            name = re.sub(r"[^A-Za-z0-9_-]+", "_", data["person"].get("name") or "person")
            payload = json.dumps(data, ensure_ascii=False, indent=2, default=str)
            return Response(
                payload,
                media_type="application/json",
                headers={"Content-Disposition": f'attachment; filename="{name}.json"'},
            )

        return await self.run(request, work)

    async def person_vcard(self, request: Request) -> Response:
        """The vCard export of one person (docs/vcard.md, "Export on request").

        The export is a read: a key without write rights can export a person it sees.
        The card holds only the field groups the key sees, as `get_person` gives them.
        """
        pid = request.path_params["pid"]

        def work(conn, scope):
            data = service.get_person(conn, scope, pid, ["relations", "household", "channels"])
            if data["person"].get("forgotten"):
                # The GDPR placeholder has no data to export.
                raise not_found()
            text = vcard.render_card(data)
            name = data["person"].get("name") or "person"
            # The safe name is the plain filename. The real name goes in filename*
            # (RFC 6266), so a name without Latin letters keeps its name in the dialog.
            safe = re.sub(r"[^A-Za-z0-9_-]+", "_", name)
            if not re.search(r"[A-Za-z0-9]", safe):
                # A name without Latin letters gives no letter or digit, so no usable name.
                safe = "person"
            return Response(
                text.encode("utf-8"),
                media_type="text/vcard",
                headers={
                    "Content-Disposition": (
                        f'attachment; filename="{safe}.vcf"; '
                        f"filename*=UTF-8''{quote(name + '.vcf', safe='')}"
                    )
                },
            )

        return await self.run(request, work)

    async def vcard_page(self, request: Request) -> Response:
        """The page that exports more than one person into one .vcf file."""
        q = request.query_params.get("q", "").strip()
        label = request.query_params.get("label") or None
        page = (
            max(int(request.query_params.get("page", "1") or 1), 1)
            if (request.query_params.get("page", "1") or "1").isdigit()
            else 1
        )

        def work(conn, scope):
            found = service.list_people(
                conn, scope, query=q or None, label_id=label,
                offset=(page - 1) * PAGE_SIZE, limit=PAGE_SIZE,
            )  # fmt: skip
            return {
                "template": "vcard_export.html",
                "cap": VEXPORT_CAP,
                "people": found["people"],
                "total": found["total"],
                "labels": service.list_labels(conn, scope),
                "q": q,
                "label": label,
                "page": page,
                "pages": max((found["total"] + PAGE_SIZE - 1) // PAGE_SIZE, 1),
            }

        return await self.run(request, work)

    async def vcard_export(self, request: Request) -> Response:
        """The multi export, the POST form of /vcard (docs/vcard.md, "Export on request").

        The export is a read: a key without write rights can export the people it sees.
        Each card holds only the field groups the key sees. A person the key cannot see,
        and a forgotten person, are skipped, and the file holds no sign of them.
        """
        form = request.state.form
        q = str(form.get("q") or "").strip()
        label = str(form.get("label") or "") or None
        export_all = form.get("all") == "1"

        def work(conn, scope):
            def again(error: StoreError) -> dict:
                # The page again, with the message and the current search. No file.
                found = service.list_people(
                    conn, scope, query=q or None, label_id=label,
                    limit=PAGE_SIZE,
                )  # fmt: skip
                return {
                    "template": "vcard_export.html",
                    "cap": VEXPORT_CAP,
                    "error": error,
                    "people": found["people"],
                    "total": found["total"],
                    "labels": service.list_labels(conn, scope),
                    "q": q,
                    "label": label,
                    "page": 1,
                    "pages": max((found["total"] + PAGE_SIZE - 1) // PAGE_SIZE, 1),
                }  # fmt: skip

            if export_all:
                found = service.list_people(
                    conn, scope, query=q or None, label_id=label,
                    limit=VEXPORT_CAP,
                )  # fmt: skip
                if found["total"] > VEXPORT_CAP:
                    # The file is never cut at the cap. The export refuses with a message.
                    message = (
                        "Narrow the search or the label: "
                        f"{found['total']} matches, the limit is {VEXPORT_CAP}"
                    )
                    return again(invalid(message))
                ids = [p["id"] for p in found["people"]]
            else:
                ids = list(dict.fromkeys(x for x in form.getlist("people") if x))
                if not ids:
                    # No empty file: the page shows again with a message.
                    return again(
                        invalid("No rows checked. Mark the people, or export all matches.")
                    )
                if len(ids) > VEXPORT_CAP:
                    # The page shows one page of rows, but a form can send more IDs.
                    # The same cap as "Export all matches" holds.
                    return again(invalid(f"Too many rows: {len(ids)}, the limit is {VEXPORT_CAP}."))
            cards: list[str] = []
            for pid in ids:
                try:
                    data = service.get_person(
                        conn, scope, pid, ["relations", "household", "channels"]
                    )
                except StoreError:
                    # A person the key cannot see is skipped. The file holds no sign of it.
                    continue
                if data["person"].get("forgotten"):
                    # The GDPR placeholder has no data to export.
                    continue
                cards.append(vcard.render_card(data))
            if not cards:
                return again(invalid("No people to export among the chosen rows."))
            # The file name holds the day of the store (docs/plans/done/vcard-export-plan.md).
            name = f"kenweave-export-{periods.today():%Y%m%d}.vcf"
            return Response(
                vcard.render_cards(cards).encode("utf-8"),
                media_type="text/vcard",
                headers={"Content-Disposition": f'attachment; filename="{name}"'},
            )

        return await self.run(request, work)

    # --- merge ---------------------------------------------------------------------------

    def _merge_context(self, conn, scope, keep: str | None, gone: str | None) -> dict:
        people = service.list_people(conn, scope, limit=1000)["people"]
        both = False
        conflicts: list[dict] = []
        if keep and gone and keep != gone:
            both = True
            conflicts = merge.merge_preview(conn, scope, keep, gone)
        return {
            "template": "merge.html",
            "people": people,
            "keep": keep,
            "merge": gone,
            "both": both,
            "conflicts": conflicts,
            "error": None,
        }

    async def merge_page(self, request: Request) -> Response:
        keep = request.query_params.get("keep") or None
        gone = request.query_params.get("merge") or None

        def work(conn, scope):
            return self._merge_context(conn, scope, keep, gone)

        return await self.run(request, work)

    async def merge_post(self, request: Request) -> Response:
        form = request.state.form
        keep = str(form.get("keep_id") or "")
        gone = str(form.get("merge_id") or "")
        resolve = {
            field: str(form.get(f"resolve_{field}"))
            for field in (
                "name",
                "given_name",
                "middle_name",
                "family_name",
                "gender",
                "birthday",
                "description",
                "relations",
            )
            if form.get(f"resolve_{field}")
        }
        back = _safe_next(form.get("next"), f"/people/{keep}")

        def work(conn, scope):
            result = merge.merge_person(conn, scope, keep, gone, resolve or None)
            if result.get("status") == "conflict":
                # The store changed nothing. The page shows the conflicts again.
                ctx = self._merge_context(conn, scope, keep, gone)
                ctx["conflicts"] = result["conflicts"]
                ctx["error"] = StoreError(
                    "invalid_input", "Choose a value for each field that disagrees."
                )
                return self.render(request, ctx.pop("template"), status=400, scope=scope, **ctx)
            return RedirectResponse(f"{back}?done=merged", status_code=303)

        return await self.run(request, work)

    # --- events --------------------------------------------------------------------------

    async def event_page(self, request: Request) -> Response:
        event_id = request.path_params["eid"]

        def work(conn, scope):
            return {"template": "event.html", "event": events.get_event(conn, scope, event_id)}

        return await self.run(request, work)

    async def event_add(self, request: Request) -> Response:
        form = request.state.form
        back = _safe_next(form.get("next"), "/")

        def work(conn, scope):
            with conn.transaction():
                events.add_event(
                    conn,
                    scope,
                    str(form.get("name") or ""),
                    date=_date(form.get("date")),
                    place_id=str(form.get("place") or "") or None,
                    people_ids=[str(x) for x in form.getlist("people") if x],
                )
            return RedirectResponse(f"{back}?done=created", status_code=303)

        return await self.run(request, work)

    # --- places -----------------------------------------------------------------------------

    async def place_new(self, request: Request) -> Response:
        def work(conn, scope):
            return {
                "template": "place_form.html",
                "v": {
                    "category": "",
                    "name": "",
                    "street": "",
                    "postal_code": "",
                    "city": "",
                    "country": "",
                    # A new place gets the default label when nothing is checked.
                    "labels": [scope.default_label_id] if scope.default_label_id else [],
                },
                "all_labels": service.list_labels(conn, scope),
                "categories": service.list_categories(conn),
                "countries": service.list_countries(conn),
                "error": None,
            }

        return await self.run(request, work)

    async def place_save(self, request: Request) -> Response:
        form = request.state.form
        category = str(form.get("category") or "")
        name = str(form.get("name") or "")
        address = {
            k: str(form.get(k) or "") for k in ("street", "unit", "postal_code", "city", "country")
        }
        labels = [str(x) for x in form.getlist("labels") if x]

        def work(conn, scope):
            try:
                with conn.transaction():
                    new_id = service.set_place(
                        conn,
                        scope,
                        name=name or None,
                        category=category,
                        address=address or None,
                    )["place"]["id"]
                    # A form without a checked box keeps the default label.
                    if labels:
                        service.set_labels(conn, scope, new_id, labels)
            except StoreError as exc:
                return self.render(
                    request,
                    "place_form.html",
                    status=400,
                    scope=scope,
                    error=exc,
                    v={"category": category, "name": name, "labels": labels, **address},
                    all_labels=service.list_labels(conn, scope),
                    categories=service.list_categories(conn),
                    countries=service.list_countries(conn),
                )
            return RedirectResponse(f"/households/{new_id}?done=created", status_code=303)

        return await self.run(request, work)

    # --- categories ---------------------------------------------------------------

    async def categories_page(self, request: Request) -> Response:
        # The Categories page is the scheme page of place_category (the plan, section 9).
        return RedirectResponse("/vocabulary/place_category", status_code=302)

    async def category_add(self, request: Request) -> Response:
        form = request.state.form
        word = str(form.get("category") or "")

        def work(conn, scope):
            try:
                with conn.transaction():
                    service.add_category(conn, scope, word)
            except StoreError as exc:
                return self.render(
                    request, "categories.html", status=400, scope=scope, error=exc,
                    categories=service.list_categories(conn),
                    suggested=service.list_category_suggestions(conn, scope),
                    word=word,
                )  # fmt: skip
            return RedirectResponse("/vocabulary/place_category?done=saved", status_code=303)

        return await self.run(request, work)

    async def category_apply_word(self, request: Request) -> Response:
        """The one click of a suggested word (docs/plans/done/feedback-plan.md)."""
        form = request.state.form
        word = str(form.get("word") or "")

        def work(conn, scope):
            try:
                with conn.transaction():
                    service.apply_category_word(conn, scope, word)
            except StoreError as exc:
                return self.render(
                    request, "categories.html", status=400, scope=scope, error=exc,
                    categories=service.list_categories(conn),
                    suggested=service.list_category_suggestions(conn, scope),
                    word=word,
                )  # fmt: skip
            return RedirectResponse("/categories?done=applied", status_code=303)

        return await self.run(request, work)

    # --- vocabulary (the controlled word lists, docs/plans/done/vocabulary-plan.md) ------

    def _scheme_ctx(self, conn, scope: Scope, code: str) -> dict:
        """The page context of one scheme page, for the success and the error render."""
        data = vocabulary.get_scheme(conn, scope, code, active_only=False)
        suggested = (
            service.list_category_suggestions(conn, scope) if code == "place_category" else []
        )
        return {
            "scheme": data["scheme"],
            "terms": data["terms"],
            "term_codes": [t["code"] for t in data["terms"]],
            "suggested": suggested,
            "langs": LANGS,
            "lang_labels": LANG_LABELS,
        }

    # --- admin: keys and labels (docs/plans/admin-pages-plan.md) ---------------------------

    def _admin_writes_on(self) -> None:
        if not self.admin_writes:
            raise StoreError(
                "forbidden",
                "Writes on the admin pages are off. Set the setting KENWEAVE_UI_ADMIN_WRITES=1"
                " in the install to turn them on.",
            )

    def _admin_gate(self, scope: Scope) -> None:
        if scope.role != "admin":
            raise StoreError(
                "forbidden",
                "The admin pages need a key with the role admin. This key is a member.",
            )

    def _write_gate(self, scope: Scope) -> None:
        self._admin_gate(scope)
        if not scope.can_write:
            raise StoreError(
                "forbidden",
                "The writes of the admin pages need a key with write access. This key is read.",
            )
        self._admin_writes_on()

    def _visible_people(self, conn, scope: Scope) -> dict[str, str]:
        """The people the key of the page sees: the ID to the name, by name."""
        rows = conn.execute(
            f"WITH {VISIBLE_CTE}"  # noqa: S608 (only constants)
            " SELECT e.id, e.display_name FROM entities e"
            " WHERE e.type = 'person' AND e.id IN (SELECT id FROM vis)"
            " ORDER BY lower(e.display_name) NULLS LAST, e.id",
            {"labels": list(scope.label_ids)},
        ).fetchall()
        return {str(r["id"]): (r["display_name"] or "without a name") for r in rows}

    def _keys_ctx(self, conn, scope: Scope) -> dict:
        # The page shows only the labels that the key of the page can see.
        held = {lab["name"] for lab in service.list_labels(conn, scope)}
        # The person of a key: the name shows only if the key of the page sees the person.
        visible_people = self._visible_people(conn, scope)
        keys_rows = []
        for k in list_keys(conn):
            visible = [lab for lab in k["labels"] if lab in held]
            person_id = str(k["person_id"]) if k["person_id"] else None
            keys_rows.append(
                {
                    "id": k["id"],
                    "name": k["name"],
                    "access": k["access"],
                    "role": k["role"],
                    "kind": k["kind"],
                    "active": k["active"],
                    "public_key": k["public_key"],
                    "person_id": person_id,
                    "person": visible_people.get(person_id) if person_id else None,
                    "person_hidden": person_id is not None and person_id not in visible_people,
                    "labels": visible,
                    "hidden_labels": len(k["labels"]) > len(visible),
                    "default_label": k["default_label"] if k["default_label"] in held else None,
                    "hidden_default": k["default_label"] is not None
                    and k["default_label"] not in held,
                    "fields": k["fields"],
                }
            )
        return {
            "keys": keys_rows,
            "labels": [lab["name"] for lab in service.list_labels(conn, scope)],
            "people": [{"id": i, "name": n} for i, n in visible_people.items()],
            "new_key": None,
            "name": "",
            "access": "read",
            "labels_text": "",
            "fields_text": "",
            "default_label": "",
            "role": "member",
            "kind": "agent",
            "error": None,
        }

    def _key_ctx(self, conn, scope: Scope, key: dict) -> dict:
        """The context of one key. The page shows only the labels and the person that
        the key of the page can see, as the list does."""
        page_labels = [lab["name"] for lab in service.list_labels(conn, scope)]
        held = set(page_labels)
        visible_people = self._visible_people(conn, scope)
        person_id = str(key["person_id"]) if key["person_id"] else None
        visible = [lab for lab in key["labels"] if lab in held]
        return {
            "key": {
                "name": key["name"],
                "access": key["access"],
                "role": key["role"],
                "kind": key["kind"],
                "active": key["active"],
                "public_key": key["public_key"],
                "fingerprint": requester.fingerprint(key["public_key"]),
                "person_id": person_id,
                "person": visible_people.get(person_id) if person_id else None,
                "person_hidden": person_id is not None and person_id not in visible_people,
                "labels": visible,
                "hidden_labels": len(key["labels"]) > len(visible),
                "default_label": key["default_label"] if key["default_label"] in held else None,
                "hidden_default": key["default_label"] is not None
                and key["default_label"] not in held,
                "fields": key["fields"],
            },
            # The grant select lists the labels of the page key that this key does not
            # hold: the page key cannot grant a label it does not hold, and a label the
            # key already holds would change nothing.
            "grantable": [lab for lab in page_labels if lab not in set(visible)],
            "people": [{"id": i, "name": n} for i, n in visible_people.items()],
            "error": None,
        }

    def _key_form_error(self, request, conn, scope: Scope, name: str, exc: StoreError) -> Response:
        """The error of a key write: the page of the key, when the key exists. A key
        that does not exist gives the plain error page, as the page itself does."""
        key = next((k for k in list_keys(conn) if k["name"] == name), None)
        if key is None:
            raise exc
        ctx = self._key_ctx(conn, scope, key)
        ctx["error"] = exc
        return self.render(request, "key.html", status=400, scope=scope, **ctx)

    async def admin_index(self, request: Request) -> Response:
        def work(conn, scope):
            self._admin_gate(scope)
            return {
                "template": "admin.html",
                "show_audit": licensing.audit_feature_enabled(),
            }

        return await self.run(request, work)

    async def keys_page(self, request: Request) -> Response:
        def work(conn, scope):
            self._admin_gate(scope)
            return {"template": "keys.html", **self._keys_ctx(conn, scope)}

        return await self.run(request, work)

    async def key_page(self, request: Request) -> Response:
        name = request.path_params["name"]

        def work(conn, scope):
            self._admin_gate(scope)
            key = next((k for k in list_keys(conn) if k["name"] == name), None)
            if key is None:
                raise not_found(f"No key named '{name}'.")
            ctx = self._key_ctx(conn, scope, key)
            ctx["template"] = "key.html"
            return ctx

        return await self.run(request, work)

    async def key_save(self, request: Request) -> Response:
        form = request.state.form
        name = str(form.get("name") or "").strip()
        access = str(form.get("access") or "read")
        labels = [x.strip() for x in str(form.get("labels") or "").split(",") if x.strip()]
        fields = [x.strip() for x in str(form.get("fields") or "").split(",") if x.strip()]
        default_label = str(form.get("default_label") or "").strip() or None
        role = str(form.get("role") or "member")
        kind = str(form.get("kind") or "agent")

        def work(conn, scope):
            self._write_gate(scope)
            held = [lab["name"] for lab in service.list_labels(conn, scope)]
            # "all" means the labels that the key of this page holds, not every label of the store.
            chosen = sorted(held) if labels == ["all"] else list(labels)
            try:
                for label_name in chosen:
                    if label_name not in set(held):
                        # Same error as an unknown label. The page does not say which labels exist.
                        raise not_found(f"The label '{label_name}' does not exist.")
                if default_label is not None and default_label not in set(held):
                    raise not_found(f"The label '{default_label}' does not exist.")
                with conn.transaction():
                    value = add_key(conn, name, access, chosen, fields, default_label, role, kind)
                    row = next(k for k in list_keys(conn) if k["name"] == name)
                    audit_write(
                        conn,
                        scope.key_id,
                        "add_key",
                        "create",
                        "key",
                        row["id"],
                        new={
                            "name": name,
                            "access": access,
                            "labels": row["labels"],
                            "fields": row["fields"],
                            "default_label": row["default_label"],
                            "role": row["role"],
                            "kind": row["kind"],
                        },
                    )
            except StoreError as exc:
                ctx = self._keys_ctx(conn, scope)
                ctx.update(
                    {
                        "error": exc,
                        "name": name,
                        "access": access,
                        "labels_text": ",".join(chosen),
                        "fields_text": ",".join(fields),
                        "default_label": default_label or "",
                        "role": role,
                        "kind": kind,
                    }
                )
                return self.render(request, "keys.html", status=400, scope=scope, **ctx)
            ctx = self._keys_ctx(conn, scope)
            ctx["new_key"] = {"name": name, "value": value}
            response = self.render(request, "keys.html", status=200, scope=scope, **ctx)
            # The value shows one time only. The header keeps the browser from caching the page.
            response.headers["Cache-Control"] = "no-store"
            return response

        return await self.run(request, work)

    async def key_role(self, request: Request) -> Response:
        name = request.path_params["name"]
        form = request.state.form
        role = str(form.get("role") or "").strip()

        def work(conn, scope):
            self._write_gate(scope)
            try:
                # The key of the page cannot change its own role, so it cannot lock itself out.
                if name == scope.name:
                    raise invalid("Change the role of this key with the CLI.")
                with conn.transaction():
                    row = conn.execute(
                        "SELECT id, role FROM keys WHERE name = %s", (name,)
                    ).fetchone()
                    if row is None:
                        raise invalid(f"No key named '{name}'.")
                    set_key_role(conn, name, role)
                    audit_write(
                        conn,
                        scope.key_id,
                        "set_key_role",
                        "update",
                        "key",
                        row["id"],
                        old={"name": name, "role": row["role"]},
                        new={"role": role},
                    )
            except StoreError as exc:
                return self._key_form_error(request, conn, scope, name, exc)
            return RedirectResponse(f"/keys/{name}?done=key_role_set", status_code=303)

        return await self.run(request, work)

    async def key_kind(self, request: Request) -> Response:
        name = request.path_params["name"]
        form = request.state.form
        kind = str(form.get("kind") or "").strip()

        def work(conn, scope):
            self._write_gate(scope)
            try:
                with conn.transaction():
                    row = conn.execute(
                        "SELECT id, kind FROM keys WHERE name = %s", (name,)
                    ).fetchone()
                    if row is None:
                        raise invalid(f"No key named '{name}'.")
                    set_key_kind(conn, name, kind)
                    audit_write(
                        conn,
                        scope.key_id,
                        "set_key_kind",
                        "update",
                        "key",
                        row["id"],
                        old={"name": name, "kind": row["kind"]},
                        new={"kind": kind},
                    )
            except StoreError as exc:
                return self._key_form_error(request, conn, scope, name, exc)
            return RedirectResponse(f"/keys/{name}?done=key_kind_set", status_code=303)

        return await self.run(request, work)

    async def key_requester_key(self, request: Request) -> Response:
        """Set or clear the public key of a key (the key-kind plan, part 3). The field
        of the keys page: an empty value clears the key, as the CLI command does."""
        name = request.path_params["name"]
        form = request.state.form
        value = str(form.get("public_key") or "").strip() or None

        def work(conn, scope):
            self._write_gate(scope)
            try:
                with conn.transaction():
                    key_id, old, new = set_key_requester_key(conn, name, value)
                    audit_write(
                        conn,
                        scope.key_id,
                        "set_key_requester_key",
                        "update",
                        "key",
                        key_id,
                        old={"name": name, "public_key": old},
                        new={"public_key": new},
                    )
            except StoreError as exc:
                return self._key_form_error(request, conn, scope, name, exc)
            return RedirectResponse(f"/keys/{name}?done=key_requester_key_set", status_code=303)

        return await self.run(request, work)

    async def key_person(self, request: Request) -> Response:
        name = request.path_params["name"]
        form = request.state.form
        value = str(form.get("person_id") or "").strip()
        if value == "keep":
            # The page key cannot see the person of the key: the keep changes nothing,
            # and it writes no audit row.
            return RedirectResponse(f"/keys/{name}?done=key_person_kept", status_code=303)
        person_id = value or None

        def work(conn, scope):
            self._write_gate(scope)
            try:
                with conn.transaction():
                    key_id, old, new = set_key_person(conn, name, person_id)
                    audit_write(
                        conn,
                        scope.key_id,
                        "set_key_person",
                        "update",
                        "key",
                        key_id,
                        old={"name": name, "person": old},
                        new={"person": new},
                    )
                done = "key_person_cleared" if new is None else "key_person_set"
            except StoreError as exc:
                return self._key_form_error(request, conn, scope, name, exc)
            return RedirectResponse(f"/keys/{name}?done={done}", status_code=303)

        return await self.run(request, work)

    async def key_grant(self, request: Request) -> Response:
        name = request.path_params["name"]
        form = request.state.form
        label = str(form.get("label") or "").strip()

        def work(conn, scope):
            self._write_gate(scope)
            try:
                held = {lab["name"] for lab in service.list_labels(conn, scope)}
                if label not in held:
                    # Same error as an unknown label. The page does not say which labels exist.
                    raise not_found(f"The label '{label}' does not exist.")
                with conn.transaction():
                    grant_labels(conn, name, [label])
                    row = next(k for k in list_keys(conn) if k["name"] == name)
                    audit_write(
                        conn,
                        scope.key_id,
                        "grant_labels",
                        "update",
                        "key",
                        row["id"],
                        new={"name": name, "labels": row["labels"]},
                    )
            except StoreError as exc:
                return self._key_form_error(request, conn, scope, name, exc)
            return RedirectResponse(f"/keys/{name}?done=key_granted", status_code=303)

        return await self.run(request, work)

    async def key_revoke(self, request: Request) -> Response:
        name = request.path_params["name"]
        form = request.state.form
        label = str(form.get("label") or "").strip()

        def work(conn, scope):
            self._write_gate(scope)
            try:
                held = {lab["name"] for lab in service.list_labels(conn, scope)}
                if label not in held:
                    # Same error as an unknown label. The page does not say which labels exist.
                    raise not_found(f"The label '{label}' does not exist.")
                with conn.transaction():
                    before = next(k for k in list_keys(conn) if k["name"] == name)
                    revoke_labels(conn, name, [label])
                    row = next(k for k in list_keys(conn) if k["name"] == name)
                    audit_write(
                        conn,
                        scope.key_id,
                        "revoke_labels",
                        "update",
                        "key",
                        row["id"],
                        old={"name": name, "labels": before["labels"]},
                        new={"labels": row["labels"]},
                    )
            except StoreError as exc:
                return self._key_form_error(request, conn, scope, name, exc)
            return RedirectResponse(f"/keys/{name}?done=key_revoked", status_code=303)

        return await self.run(request, work)

    async def key_default_label(self, request: Request) -> Response:
        name = request.path_params["name"]
        form = request.state.form
        label = str(form.get("label") or "").strip()

        def work(conn, scope):
            self._write_gate(scope)
            try:
                with conn.transaction():
                    if label:
                        set_default_label(conn, name, label)
                        new_value = label
                    else:
                        clear_default_label(conn, name)
                        new_value = None
                    row = next(k for k in list_keys(conn) if k["name"] == name)
                    audit_write(
                        conn,
                        scope.key_id,
                        "set_key_default_label",
                        "update",
                        "key",
                        row["id"],
                        new={"name": name, "default_label": new_value},
                    )
            except StoreError as exc:
                return self._key_form_error(request, conn, scope, name, exc)
            done = "default_label_set" if label else "default_label_cleared"
            return RedirectResponse(f"/keys/{name}?done={done}", status_code=303)

        return await self.run(request, work)

    async def _key_set_active(self, request: Request, active: bool) -> Response:
        name = request.path_params["name"]

        def work(conn, scope):
            self._write_gate(scope)
            try:
                with conn.transaction():
                    if active:
                        enable_key(conn, name)
                    else:
                        disable_key(conn, name)
                    row = next(k for k in list_keys(conn) if k["name"] == name)
                    audit_write(
                        conn,
                        scope.key_id,
                        "enable_key" if active else "disable_key",
                        "update",
                        "key",
                        row["id"],
                        new={"name": name, "active": active},
                    )
            except StoreError as exc:
                return self._key_form_error(request, conn, scope, name, exc)
            done = "key_enabled" if active else "key_disabled"
            return RedirectResponse(f"/keys/{name}?done={done}", status_code=303)

        return await self.run(request, work)

    async def key_enable(self, request: Request) -> Response:
        return await self._key_set_active(request, True)

    async def key_disable(self, request: Request) -> Response:
        return await self._key_set_active(request, False)

    def _label_rows(self, conn, scope: Scope) -> list[dict]:
        """The labels the key holds, with the count of the visible entities."""
        rows = conn.execute(
            f"WITH {VISIBLE_CTE}"  # noqa: S608 (only constants)
            " SELECT e.id, e.display_name AS name,"
            " (SELECT count(*) FROM entity_labels el"
            "    JOIN entities x ON x.id = el.entity_id"
            "    WHERE el.label_id = e.id"
            "      AND x.type IN ('person', 'place', 'event', 'project')"
            "      AND x.id IN (SELECT id FROM vis)) AS n"
            " FROM entities e WHERE e.type = 'label' AND e.id = ANY(%(labels)s::uuid[])"
            " ORDER BY e.display_name",
            {"labels": list(scope.label_ids)},
        ).fetchall()
        return [dict(r) for r in rows]

    async def labels_index(self, request: Request) -> Response:
        def work(conn, scope):
            self._admin_gate(scope)
            return {
                "template": "labels.html",
                "labels": self._label_rows(conn, scope),
                "name": "",
                "error": None,
            }

        return await self.run(request, work)

    async def label_save(self, request: Request) -> Response:
        form = request.state.form
        name = str(form.get("name") or "").strip()

        def work(conn, scope):
            self._write_gate(scope)
            try:
                with conn.transaction():
                    label_id = add_label(conn, name)
                    audit_write(
                        conn,
                        scope.key_id,
                        "add_label",
                        "create",
                        "entity",
                        label_id,
                        new={"name": name},
                    )
                    # The new label goes to the key of the page: the same transaction grants it,
                    # so the label shows in the index and in the grant selects at once.
                    grant_labels(conn, scope.name, [name])
                    key_row = next(k for k in list_keys(conn) if k["name"] == scope.name)
                    audit_write(
                        conn,
                        scope.key_id,
                        "grant_labels",
                        "update",
                        "key",
                        key_row["id"],
                        new={"name": scope.name, "labels": key_row["labels"]},
                    )
            except StoreError as exc:
                return self.render(
                    request,
                    "labels.html",
                    status=400,
                    scope=scope,
                    error=exc,
                    labels=self._label_rows(conn, scope),
                    name=name,
                )
            return RedirectResponse("/labels?done=label_saved", status_code=303)

        return await self.run(request, work)

    async def label_page(self, request: Request) -> Response:
        label_id = request.path_params["label_id"]
        try:
            uid = str(uuid.UUID(label_id))
        except ValueError, TypeError:
            uid = None

        def work(conn, scope):
            self._admin_gate(scope)
            # A label the key does not hold is the same as no label.
            if uid not in scope.label_ids:
                raise not_found("No label with this ID.")
            label = conn.execute(
                "SELECT id, display_name FROM entities WHERE id = %s AND type = 'label'", (uid,)
            ).fetchone()
            rows = conn.execute(
                f"WITH {VISIBLE_CTE}"  # noqa: S608 (only constants)
                " SELECT case when e.type = 'place' AND e.properties->>'category' = 'household'"
                "        then 'household' else e.type end AS type, e.id, e.display_name AS name,"
                " (SELECT array_agg(el2.label_id::text)"
                "    FROM entity_labels el2 WHERE el2.entity_id = e.id) AS label_ids,"
                " coalesce((SELECT array_agg(l.display_name ORDER BY l.display_name)"
                "    FROM entity_labels el2 JOIN entities l ON l.id = el2.label_id"
                "    WHERE el2.entity_id = e.id), '{}') AS labels"
                " FROM entity_labels el JOIN entities e ON e.id = el.entity_id"
                " WHERE el.label_id = %(label)s"
                "   AND e.type IN ('person', 'place', 'event', 'project')"
                "   AND e.id IN (SELECT id FROM vis)"
                " ORDER BY e.type, lower(e.display_name), e.id",
                {"labels": list(scope.label_ids), "label": uid},
            ).fetchall()
            held_names = {lab["name"] for lab in service.list_labels(conn, scope)}
            out = []
            for r in rows:
                r = dict(r)
                link_base = _LINKS_BY_TYPE[r["type"]]
                r["link"] = f"{link_base}/{r['id']}"
                # The other labels stay in the scope: a label the key does not hold does not show.
                r["other"] = [
                    x for x in r["labels"] if x != label["display_name"] and x in held_names
                ]
                out.append(r)
            return {
                "template": "label.html",
                "label": {"id": label["id"], "name": label["display_name"]},
                "rows": out,
            }

        return await self.run(request, work)

    # The policy of a label (the GDPR plan, part 2). The page and the two forms sit under
    # the admin gate and the write gate, like the other admin pages.

    async def label_policy_page(self, request: Request) -> Response:
        raw = request.path_params["label_id"]

        def work(conn, scope):
            self._admin_gate(scope)
            uid = self._policy_label_id(raw)
            policy = service.get_label_policy(conn, scope, uid)
            name = conn.execute(
                "SELECT display_name FROM entities WHERE id = %s AND type = 'label'", (uid,)
            ).fetchone()
            return {
                "template": "label_policy.html",
                "label": {"id": uid, "name": name["display_name"]},
                "policy": policy,
            }

        return await self.run(request, work)

    def _policy_label_id(self, raw: str) -> str:
        try:
            uid = str(uuid.UUID(raw))
        except ValueError, TypeError:
            raise not_found("No label with this ID.") from None
        return uid

    async def label_policy_save(self, request: Request) -> Response:
        form = request.state.form
        raw = request.path_params["label_id"]

        def work(conn, scope):
            self._write_gate(scope)
            uid = self._policy_label_id(raw)
            if uid not in scope.label_ids:
                raise not_found("No label with this ID.")

            def days(key: str) -> int | None:
                text = str(form.get(key) or "").strip()
                if not text:
                    return None
                try:
                    n = int(text)
                except ValueError:
                    raise invalid(f"The value of '{key}' must be a number of days.") from None
                if n <= 0:
                    raise invalid(f"The value of '{key}' must be a whole number above zero.")
                return n

            service.set_label_policy(
                conn,
                scope,
                uid,
                review_no_contact_days=days("review_no_contact_days"),
                review_web_days=days("review_web_days"),
                notice_days=days("notice_days"),
                lookup_needs_purpose=form.get("lookup_needs_purpose") == "on",
                policy_url=str(form.get("policy_url") or "").strip() or None,
            )
            return RedirectResponse(f"/labels/{uid}/policy?done=policy_saved", status_code=303)

        return await self.run(request, work)

    async def label_policy_clear(self, request: Request) -> Response:
        raw = request.path_params["label_id"]

        def work(conn, scope):
            self._write_gate(scope)
            uid = self._policy_label_id(raw)
            if uid not in scope.label_ids:
                raise not_found("No label with this ID.")
            service.clear_label_policy(conn, scope, uid)
            return RedirectResponse(f"/labels/{uid}/policy?done=policy_cleared", status_code=303)

        return await self.run(request, work)

    async def vocabulary_index(self, request: Request) -> Response:
        def work(conn, scope):
            return {
                "template": "vocabulary.html",
                "schemes": vocabulary.list_schemes(conn, scope),
                "code": "",
                "error": None,
            }

        return await self.run(request, work)

    async def vocabulary_scheme(self, request: Request) -> Response:
        code = request.path_params["code"]

        def work(conn, scope):
            ctx = self._scheme_ctx(conn, scope, code)
            ctx["template"] = "vocabulary_scheme.html"
            ctx["word"] = ""
            ctx["error"] = None
            return ctx

        return await self.run(request, work)

    async def scheme_add(self, request: Request) -> Response:
        form = request.state.form
        code = str(form.get("code") or "")
        label = str(form.get("label") or "")
        definition = str(form.get("definition") or "")

        def work(conn, scope):
            try:
                with conn.transaction():
                    vocabulary.add_scheme(conn, scope, code, label, definition)
            except StoreError as exc:
                return self.render(
                    request, "vocabulary.html", status=400, scope=scope, error=exc,
                    schemes=vocabulary.list_schemes(conn, scope), code=code,
                )  # fmt: skip
            return RedirectResponse("/vocabulary?done=saved", status_code=303)

        return await self.run(request, work)

    async def term_add(self, request: Request) -> Response:
        code = request.path_params["code"]
        form = request.state.form
        word = str(form.get("code") or "")
        preferred, alternatives = _labels_from_form(form)
        definition = str(form.get("definition") or "")
        broader = str(form.get("broader") or "").strip()
        sort_text = str(form.get("sort_order") or "").strip()
        sort_order = int(sort_text) if sort_text else 0

        def work(conn, scope):
            try:
                with conn.transaction():
                    vocabulary.add_term(
                        conn,
                        scope,
                        code,
                        word,
                        preferred=preferred,
                        alternatives=alternatives,
                        definition=definition,
                        broader=broader or None,
                        sort_order=sort_order,
                    )
            except StoreError as exc:
                return self.render(
                    request, "vocabulary_scheme.html", status=400, scope=scope, error=exc,
                    word=word, **self._scheme_ctx(conn, scope, code),
                )  # fmt: skip
            return RedirectResponse(f"/vocabulary/{code}?done=saved", status_code=303)

        return await self.run(request, work)

    async def term_edit(self, request: Request) -> Response:
        code = request.path_params["code"]
        term_id = request.path_params["term_id"]
        form = request.state.form
        preferred, alternatives = _labels_from_form(form)
        definition = str(form.get("definition") or "")
        broader = str(form.get("broader") or "").strip()
        sort_text = str(form.get("sort_order") or "").strip()
        sort_order = int(sort_text) if sort_text else None
        is_active = form.get("is_active") is not None

        def work(conn, scope):
            try:
                with conn.transaction():
                    vocabulary.edit_term(
                        conn,
                        scope,
                        code,
                        term_id,
                        preferred=preferred,
                        alternatives=alternatives,
                        definition=definition,
                        broader=broader or None,
                        sort_order=sort_order,
                        is_active=is_active,
                    )
            except StoreError as exc:
                return self.render(
                    request, "vocabulary_scheme.html", status=400, scope=scope, error=exc,
                    **self._scheme_ctx(conn, scope, code),
                )  # fmt: skip
            return RedirectResponse(f"/vocabulary/{code}?done=saved", status_code=303)

        return await self.run(request, work)

    # --- suggestions (the feedback flow, docs/plans/done/feedback-plan.md) --------------

    async def suggestions_page(self, request: Request) -> Response:
        def work(conn, scope):
            return {
                "template": "suggestions.html",
                "suggestions": service.list_proposals(conn, scope, kind="suggestion"),
                "misses": search.list_misses(conn, None, 50),
                "error": None,
            }

        return await self.run(request, work)

    async def suggestion_resolve(self, request: Request) -> Response:
        form = request.state.form
        proposal_id = str(form.get("id") or "")
        decision = str(form.get("decision") or "")

        def work(conn, scope):
            try:
                with conn.transaction():
                    service.resolve_proposal(conn, scope, proposal_id, decision)
            except StoreError as exc:
                return self.render(
                    request, "suggestions.html", status=400, scope=scope, error=exc,
                    suggestions=service.list_proposals(conn, scope, kind="suggestion"),
                    misses=search.list_misses(conn, None, 50),
                )  # fmt: skip
            return RedirectResponse("/suggestions?done=resolved", status_code=303)

        return await self.run(request, work)

    # --- review (the GDPR plan, part 6) ----------------------------------------------------
    # The due list and the actions of the review. The reads need the role admin; the
    # writes need it too, as the other admin writes. The same due items as the tool:
    # the page and the tool call the same function of the compliance module.

    async def review_page(self, request: Request) -> Response:
        def work(conn, scope):
            self._admin_gate(scope)
            items = compliance.due_items(conn, scope, include_id=True)
            groups = []
            for kind in compliance.KINDS:
                group = [i for i in items if i["kind"] == kind]
                if group:
                    groups.append((kind, group))
            return {"template": "review.html", "groups": groups, "count": len(items)}

        return await self.run(request, work)

    async def review_person_page(self, request: Request) -> Response:
        raw = request.path_params["pid"]

        def work(conn, scope):
            self._admin_gate(scope)
            data = service.get_person(conn, scope, raw, [])
            pid = str(data["person"]["id"])
            # The values with the source, with the url and the purpose (part 6). The
            # tool hides them; the page of the user shows them.
            values = [dict(r) for r in service._source_rows_for(conn, scope, pid)]
            labels = service.entity_labels(conn, scope, pid)
            erasure = service._open_erasure_request(conn, [pid])
            return {
                "template": "review_person.html",
                "person": data["person"],
                "values": values,
                "labels": labels,
                "erasure": erasure,
            }

        return await self.run(request, work)

    def _review_pid(self, request: Request) -> str:
        return request.path_params["pid"]

    async def review_keep(self, request: Request) -> Response:
        pid = self._review_pid(request)

        def work(conn, scope):
            self._write_gate(scope)
            with conn.transaction():
                service.review_keep(conn, scope, pid)
            return RedirectResponse(f"/review/{pid}?done=kept", status_code=303)

        return await self.run(request, work)

    async def review_confirm(self, request: Request) -> Response:
        pid = self._review_pid(request)
        form = request.state.form
        source_id = str(form.get("source_id") or "")

        def work(conn, scope):
            self._write_gate(scope)
            with conn.transaction():
                service.review_confirm(conn, scope, source_id)
            return RedirectResponse(f"/review/{pid}?done=confirmed", status_code=303)

        return await self.run(request, work)

    async def review_notice(self, request: Request) -> Response:
        pid = self._review_pid(request)
        form = request.state.form
        given_on_text = str(form.get("given_on") or "").strip()
        channel = str(form.get("channel") or "")
        text = str(form.get("text") or "").strip() or None

        def work(conn, scope):
            self._write_gate(scope)
            try:
                given_on = dt.date.fromisoformat(given_on_text)
            except ValueError:
                raise invalid("The day of the notice is not a date.") from None
            with conn.transaction():
                service.record_notice(conn, scope, pid, given_on, channel, text)
            return RedirectResponse(f"/review/{pid}?done=notice_recorded", status_code=303)

        return await self.run(request, work)

    async def review_value_delete_page(self, request: Request) -> Response:
        pid = self._review_pid(request)
        source_id = request.path_params["source_id"]

        def work(conn, scope):
            self._admin_gate(scope)
            row = service._value_for_delete_page(conn, scope, pid, source_id)
            return {
                "template": "review_value_delete.html",
                "person_id": pid,
                "value": row,
            }

        return await self.run(request, work)

    async def review_value_delete(self, request: Request) -> Response:
        pid = self._review_pid(request)
        form = request.state.form
        source_id = str(form.get("source_id") or "")

        def work(conn, scope):
            self._write_gate(scope)
            with conn.transaction():
                service.delete_value(conn, scope, source_id)
            return RedirectResponse(f"/review/{pid}?done=value_deleted", status_code=303)

        return await self.run(request, work)

    async def review_close(self, request: Request) -> Response:
        pid = self._review_pid(request)
        form = request.state.form
        reason = str(form.get("reason") or "")

        def work(conn, scope):
            self._write_gate(scope)
            with conn.transaction():
                service.close_erasure(conn, scope, pid, reason)
            return RedirectResponse(f"/review/{pid}?done=request_closed", status_code=303)

        return await self.run(request, work)

    # --- relation edit -------------------------------------------------------------------

    async def relation_edit(self, request: Request) -> Response:
        rel_id = request.path_params["rid"]
        next_path = _safe_next(request.query_params.get("next"), "/")

        def work(conn, scope):
            return {
                "template": "relation_edit.html",
                "rel": service.get_relation(conn, scope, rel_id),
                "next": next_path,
                "qualifiers": QUALIFIERS,
                "roles": _role_words(conn, scope),
                "error": None,
            }

        return await self.run(request, work)

    async def relation_edit_save(self, request: Request) -> Response:
        rel_id = request.path_params["rid"]
        form = request.state.form
        back = _safe_next(form.get("next"), "/")

        def work(conn, scope):
            with conn.transaction():
                service.update_relation(
                    conn,
                    scope,
                    rel_id,
                    start_date=_date(form.get("start_date")),
                    end_date=_date(form.get("end_date")),
                    qualifier=str(form.get("qualifier") or "") or None,
                    role=str(form.get("role") or ""),
                    predicate=str(form.get("predicate") or "") or None,
                )
            return RedirectResponse(f"{back}?done=saved", status_code=303)

        return await self.run(request, work)

    # --- vCard import --------------------------------------------------------------------

    def _expire_imports(self) -> None:
        now = time.monotonic()
        for token in [t for t, v in self.imports.items() if now - v["at"] > IMPORT_TTL]:
            del self.imports[token]

    async def import_form(self, request: Request) -> Response:
        def work(conn, scope):
            return {"template": "import.html", "error": None}

        return await self.run(request, work)

    async def import_upload(self, request: Request) -> Response:
        upload = request.state.form.get("file")
        data = await upload.read() if hasattr(upload, "read") else b""

        def work(conn, scope):
            error = None
            if not data:
                error = StoreError("invalid_input", "Choose a .vcf file.")
            elif len(data) > MAX_FILE:
                error = StoreError("invalid_input", "The file is larger than 5 MB.")
            cards = [] if error else vcard.parse_bytes(data)
            if not error and not cards:
                error = StoreError("invalid_input", "The file has no vCard cards.")
            if not error and len(cards) > MAX_CARDS:
                error = StoreError("invalid_input", f"The file has more than {MAX_CARDS} cards.")
            if error:
                return self.render(request, "import.html", status=400, scope=scope, error=error)
            self._expire_imports()
            token = secrets.token_urlsafe(24)
            self.imports[token] = {"cards": cards, "at": time.monotonic()}
            return RedirectResponse(f"/import/{token}", status_code=303)

        return await self.run(request, work)

    async def import_preview(self, request: Request) -> Response:
        token = request.path_params["token"]
        self._expire_imports()

        def work(conn, scope):
            stored = self.imports.get(token)
            if stored is None:
                return self.render(
                    request, "import.html", status=404, scope=scope,
                    error=EXPIRED,
                )  # fmt: skip
            return {
                "template": "import_preview.html",
                "token": token,
                "rows": importer.preview(conn, scope, stored["cards"]),
                "all_labels": service.list_labels(conn, scope),
            }

        return await self.run(request, work)

    async def import_confirm(self, request: Request) -> Response:
        token = request.path_params["token"]
        form = request.state.form
        self._expire_imports()

        def work(conn, scope):
            stored = self.imports.get(token)
            if stored is None:
                return self.render(
                    request, "import.html", status=404, scope=scope,
                    error=EXPIRED,
                )  # fmt: skip
            decisions = {}
            for i in range(len(stored["cards"])):
                choice = str(form.get(f"action_{i}") or "skip")
                use_address = form.get(f"address_{i}") == "1"
                use_company = form.get(f"company_{i}") == "1"
                if choice == "create":
                    decisions[i] = importer.Decision(
                        importer.CREATE, None, use_address, use_company
                    )
                elif choice.startswith("add:"):
                    decisions[i] = importer.Decision(
                        importer.ADD, choice[4:], use_address, use_company
                    )
            labels = [str(x) for x in form.getlist("labels") if x]
            report = importer.apply(conn, scope, stored["cards"], decisions, labels)
            del self.imports[token]
            return {"template": "import_done.html", "report": report}

        return await self.run(request, work)


def build_ui_app(
    pool: ConnectionPool,
    key: str | None,
    hosts: tuple[str, ...] | None = None,
    secret: bytes | None = None,
) -> Starlette:
    # The paid features register their pages through the hook. The gate reads the
    # license of the moment, so the build resets the hook and registers again.
    ee_hook.reset()
    ee_loader.register()
    csrf = security.Csrf(secret)
    web = WebApp(
        pool,
        key,
        csrf,
        admin_writes=setting("KENWEAVE_UI_ADMIN_WRITES", "PEOPLE_UI_ADMIN_WRITES") == "1",
        extra_template_dirs=ee_hook.template_dirs(),
    )
    post = security.csrf_protected(csrf)
    routes = [
        Route("/", web.index),
        Route("/admin", web.admin_index),
        # The paid pages register themselves through the hook; without the feature the
        # hook holds no routes, and a GET of a paid path gives the normal 404.
        *ee_hook.web_routes(),
        Route("/keys", web.keys_page),
        Route("/keys/{name}", web.key_page),
        Route("/admin/keys", post(web.key_save), methods=["POST"]),
        Route("/admin/keys/{name}/grant", post(web.key_grant), methods=["POST"]),
        Route("/admin/keys/{name}/revoke", post(web.key_revoke), methods=["POST"]),
        Route("/admin/keys/{name}/default", post(web.key_default_label), methods=["POST"]),
        Route("/admin/keys/{name}/enable", post(web.key_enable), methods=["POST"]),
        Route("/admin/keys/{name}/disable", post(web.key_disable), methods=["POST"]),
        Route("/admin/keys/{name}/role", post(web.key_role), methods=["POST"]),
        Route("/admin/keys/{name}/kind", post(web.key_kind), methods=["POST"]),
        Route("/admin/keys/{name}/requester-key", post(web.key_requester_key), methods=["POST"]),
        Route("/admin/keys/{name}/person", post(web.key_person), methods=["POST"]),
        Route("/labels", web.labels_index),
        Route("/admin/labels", post(web.label_save), methods=["POST"]),
        Route("/labels/{label_id}", web.label_page),
        Route("/labels/{label_id}/policy", web.label_policy_page),
        Route("/labels/{label_id}/policy", post(web.label_policy_save), methods=["POST"]),
        Route("/labels/{label_id}/policy/clear", post(web.label_policy_clear), methods=["POST"]),
        Route("/people/new", web.person_new),
        Route("/people/new", post(web._post_person(False)), methods=["POST"]),
        Route("/people/{pid}", web.person),
        Route("/people/{pid}/delete", web.person_delete_page),
        Route("/people/{pid}/forget", web.person_forget_page),
        Route("/people/{pid}/export", web.person_export),
        Route("/people/{pid}/vcard", web.person_vcard),
        Route("/vcard", web.vcard_page),
        Route("/vcard", post(web.vcard_export), methods=["POST"]),
        Route("/people/{pid}/edit", web.person_edit),
        Route("/people/{pid}/edit", post(web._post_person(True)), methods=["POST"]),
        Route("/households", web.households),
        Route("/households/new", web.household_form),
        Route("/households/new", post(web.household_save), methods=["POST"]),
        Route("/households/{hid}", web.household),
        Route("/households/{hid}/edit", web.household_form),
        Route("/households/{hid}/edit", post(web.household_save), methods=["POST"]),
        Route("/members", post(web.member_add), methods=["POST"]),
        Route("/projects", web.projects),
        Route("/projects/new", web.project_new),
        Route("/projects/new", post(web._post_project(False)), methods=["POST"]),
        Route("/projects/{pid}", web.project),
        Route("/projects/{pid}/edit", web.project_edit),
        Route("/projects/{pid}/edit", post(web._post_project(True)), methods=["POST"]),
        Route("/relations", post(web.relation_add), methods=["POST"]),
        Route("/relations/{rid}/end", post(web.relation_end), methods=["POST"]),
        Route("/relations/{rid}/edit", web.relation_edit),
        Route("/relations/{rid}/edit", post(web.relation_edit_save), methods=["POST"]),
        Route("/notes/{nid}/delete", post(web.note_delete), methods=["POST"]),
        Route("/notes/{nid}/audience", post(web.note_audience), methods=["POST"]),
        Route("/notes/{nid}/done", post(web.note_done), methods=["POST"]),
        Route("/people/{pid}/notes", post(web.person_note_add), methods=["POST"]),
        Route("/households/{hid}/notes", post(web.place_note_add), methods=["POST"]),
        Route("/relations/{rid}/delete", post(web.relation_delete), methods=["POST"]),
        Route("/people/{pid}/delete", post(web.person_delete), methods=["POST"]),
        Route("/people/{pid}/forget", post(web.person_forget), methods=["POST"]),
        Route("/households/{hid}/delete", post(web.place_delete), methods=["POST"]),
        Route("/merge", web.merge_page),
        Route("/merge", post(web.merge_post), methods=["POST"]),
        Route("/events", post(web.event_add), methods=["POST"]),
        Route("/events/{eid}", web.event_page),
        Route("/places/new", web.place_new),
        Route("/places/new", post(web.place_save), methods=["POST"]),
        Route("/categories", web.categories_page),
        Route("/categories", post(web.category_add), methods=["POST"]),
        Route("/categories/apply-word", post(web.category_apply_word), methods=["POST"]),
        Route("/vocabulary", web.vocabulary_index),
        Route("/vocabulary/schemes", post(web.scheme_add), methods=["POST"]),
        Route("/vocabulary/{code}", web.vocabulary_scheme),
        Route("/vocabulary/{code}/terms", post(web.term_add), methods=["POST"]),
        Route("/vocabulary/{code}/terms/{term_id}/edit", post(web.term_edit), methods=["POST"]),
        Route("/suggestions", web.suggestions_page),
        Route("/suggestions/resolve", post(web.suggestion_resolve), methods=["POST"]),
        Route("/review", web.review_page),
        Route("/review/{pid}", web.review_person_page),
        Route("/review/{pid}/keep", post(web.review_keep), methods=["POST"]),
        Route("/review/{pid}/confirm", post(web.review_confirm), methods=["POST"]),
        Route("/review/{pid}/notice", post(web.review_notice), methods=["POST"]),
        Route("/review/{pid}/value-delete/{source_id}", web.review_value_delete_page),
        Route("/review/{pid}/value-delete", post(web.review_value_delete), methods=["POST"]),
        Route("/review/{pid}/close", post(web.review_close), methods=["POST"]),
        Route("/import", web.import_form),
        Route("/import", post(web.import_upload), methods=["POST"]),
        Route("/import/{token}", web.import_preview),
        Route("/import/{token}/confirm", post(web.import_confirm), methods=["POST"]),
        Mount("/static", StaticFiles(directory=HERE / "static"), name="static"),
    ]
    app = Starlette(
        routes=routes,
        middleware=[
            Middleware(security.SecurityMiddleware, hosts=hosts or security.allowed_hosts())
        ],
    )
    app.state.web = web
    return app
