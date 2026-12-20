"""The web app: server-rendered pages over the service layer.

A session of a user gives the scope for every page (step 2 of the multi-user
plan): the session acts through the web key of its user, and each page calls the
same service functions as the MCP tools, so the scope rules and the audit rows
apply to every write. The login, the logout, the password change and the
one-time links are the routes of part 3.
"""

import datetime as dt
import functools
import hashlib
import json
import logging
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
    guides,
    importer,
    install_settings,
    kinship,
    licensing,
    login,
    members,
    merge,
    periods,
    search,
    service,
    users,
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
    rotate_key,
    set_default_label,
    set_key_kind,
    set_key_options,
    set_key_person,
    set_key_requester_key,
)
from ..scope import VISIBLE_CTE, Scope
from ..settings import setting
from . import security

HERE = Path(__file__).parent


@functools.cache
def static_url(path: str) -> str:
    """The address of a static file, with a mark of its content: /static/web.css?v=3f2a9c...

    A proxy in front of the app can cache the static files for hours, also when the app
    sends no-store (Nginx Proxy Manager with "Cache Assets" on, 2026-12-17). After a
    deploy, a browser then shows the new pages with the old stylesheet. The mark changes
    with the content, so a new file gets a new address, and no cache gives the old copy.
    The files do not change while the app runs, so the hash is computed one time.
    """
    static = (HERE / "static").resolve()
    file = (static / path).resolve()
    # The templates pass fixed paths only. Refuse a path outside the static folder.
    if not file.is_relative_to(static):
        raise ValueError(f"not a static file: {path}")
    digest = hashlib.sha256(file.read_bytes()).hexdigest()[:12]
    return f"/static/{path}?v={digest}"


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

# The feature pages of the paid hints (the proposal of part 6 of the multi-user
# plan, step 7). The texts are public sales text: they hold the same text for
# each install (the leak rule of the proposal), and the ai-slop-detector skill
# of the home repo checks them. The links on the pages are plain links: the web
# app sends nothing to kenweave.com and loads nothing from it, and the CSP stays
# as it is.
PAID_FEATURES = {
    "users": {
        "title": "Users",
        "lines": [
            "The free core holds one user. A license holds more.",
            "With a license, the admin of the install adds users on the page "
            "All users. Each user gets a role, and the admin makes a "
            "one-time link for the first password.",
            "The data, the login and the keys of one user stay free.",
        ],
    },
    "shared-labels": {
        "title": "Shared labels",
        "lines": [
            "The free core holds one user and private labels.",
            "With a license, the users share labels. The members of a shared "
            "label see the people of the label.",
            "An admin of the install or an admin of the label invites the "
            "members and changes their roles.",
        ],
    },
    "audit": {
        "title": "Audit log",
        "lines": [
            "The store writes an audit row for each change.",
            "With a license that holds the audit feature, the admin reads the "
            "summary: the writes by day and by key.",
            "The audit rows stay in the free core, also without a license.",
        ],
    },
}

MESSAGES = {
    "created": "Saved. The new record is below.",
    "saved": "Saved.",
    "ended": "The relation ended.",
    "added": "Added.",
    "merged": "The two records are merged.",
    "deleted": "The note is deleted.",
    "audience": "The audience of the note is saved.",
    "text_edited": "The text of the note is saved.",
    "note_added": "The note is added.",
    "deleted_relation": "The relation is deleted.",
    "deleted_place": "The place is deleted.",
    "resolved": "The suggestion is decided.",
    "applied": "The word is in the list. The waiting places have it.",
    "key_granted": "The label is added to the key.",
    "key_revoked": "The label is removed from the key.",
    "key_disabled": "The key is disabled.",
    "key_enabled": "The key is active.",
    "key_kind_set": "The kind of the key is set.",
    "key_person_set": "The person of the key is set.",
    "key_person_cleared": "The person of the key is cleared.",
    "key_person_kept": "The person of the key is kept.",
    "key_requester_key_set": "The public key of the key is set.",
    "key_options_set": "The access and the field groups of the key are set.",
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
    "password_changed": "The password is changed. The other sessions ended.",
    "password_set": "The password is set. Log in with it.",
}
# The answer of a failed login: the same text for a wrong password, an unknown
# login name, a disabled user and a locked name (part 3). The password checks
# inside a session raise the same text (the build of step 4, the answer 2).
LOGIN_FAILED = login.LOGIN_FAILED
logger = logging.getLogger("kenweave")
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
    if not text.startswith("/"):
        return default
    # A browser strips a tab or a newline from the value before the read: a value
    # that gives `//` after the read goes to another site, so it gives the
    # default. A backslash or `://` in the value does the same (the build of
    # 2026-12-16).
    if text.startswith("//") or any(bad in text for bad in ("\\", "\t", "\n", "\r", "://")):
        return default
    return text


def _role_words(conn, scope) -> list[str]:
    """The active words of the `role` scheme, in the order of the scheme.

    The forms read the list from the scheme (the plan, section 8) instead of a fixed list
    in this file, so a new role term shows there without a code change.
    """
    return [t["code"] for t in vocabulary.get_scheme(conn, scope, "role")["terms"]]


def _source_kind_labels(conn) -> dict[str, str]:
    """The preferred English label of each term of the scheme `source_kind` (X11 of the
    tool review, the web part).

    The templates show the label in place of the code. A term without a label stays out
    of the map, so the template shows the code, as today.
    """
    return {
        r["code"]: r["label"]
        for r in conn.execute(
            "SELECT t.code, l.label FROM vocabulary_term_labels l"
            " JOIN vocabulary_terms t ON t.id = l.term_id"
            " JOIN vocabulary_schemes s ON s.id = t.scheme_id"
            " WHERE s.code = 'source_kind' AND l.language = 'en' AND l.kind = 'preferred'"
        ).fetchall()
    }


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


# The cards of the pages (steps 1 and 3 of the help plan, part 1): the
# template name maps to the Jinja partial in templates/help/cards/. A page
# outside the map shows no card. The pages of ee/ add their cards through the
# hook (ee_hook.page_cards), as they add their routes; the core never imports
# from ee/. The map holds template names of the code only, as the rules of the
# repo hold for every fixed list.
PAGE_CARDS: dict[str, str] = {
    "index.html": "help/cards/people.html",
    "person.html": "help/cards/person.html",
    "households.html": "help/cards/households.html",
    "household.html": "help/cards/household.html",
    "projects.html": "help/cards/projects.html",
    "project.html": "help/cards/project.html",
    "vocabulary.html": "help/cards/vocabulary.html",
    "suggestions.html": "help/cards/suggestions.html",
    "review.html": "help/cards/review.html",
    "keys.html": "help/cards/keys.html",
    "labels.html": "help/cards/labels.html",
    "import.html": "help/cards/import.html",
    "vcard_export.html": "help/cards/export.html",
    "password.html": "help/cards/password.html",
    "login.html": "help/cards/login.html",
    # The cards of step 3 (the plan, part 1): All keys, Merge and the review
    # of one person. The pages of ee/ hold their own cards in the hook.
    "admin_keys.html": "help/cards/admin_keys.html",
    "merge.html": "help/cards/merge.html",
    "review_person.html": "help/cards/review_person.html",
}


class WebApp:
    def __init__(
        self,
        pool: ConnectionPool,
        csrf: security.Csrf,
        https: bool = False,
        admin_writes: bool = False,
        shared_labels: bool = False,
        users_page: bool = False,
        mcp_url: str = "",
        mcp_bearer: bool = False,
        extra_template_dirs: Sequence[str] = (),
    ):
        self.pool = pool
        self.csrf = csrf
        # KENWEAVE_WEB_HTTPS (step 2): the session cookie gets Secure, and every
        # answer gets the header Strict-Transport-Security (the middleware holds it).
        self.https = https
        self.admin_writes = admin_writes
        # The install has the shared label pages of the ee folder (the build of
        # 2026-12-16): the nav shows the link to them, and the password form of
        # a one-time link goes to them when the user has an open invite.
        self.shared_labels = shared_labels
        # The install has the users page of the ee folder (step 7 of the
        # multi-user plan): the nav shows the item "All users". The flag follows
        # the registered route, so a free install shows no item (the gate of
        # kenweave_ee.register).
        self.users_page = users_page
        # The paid hints moved to a read at each request (step 1 of the help
        # plan): the job of a request reads the setting of the page "General"
        # (licensing.paid_hints_hidden) and puts the flag in the state of the
        # request; the render reads it from there. The app holds no flag, so a
        # change works at the next request, without a rebuild (answer 3).
        # KENWEAVE_MCP_URL (the build of step 4): the address of the MCP server
        # in the example of the client settings after a new key. Without the
        # setting the example shows a placeholder and names it.
        self.mcp_url = mcp_url
        # KENWEAVE_MCP_BEARER (the answer 2 of the build of step 6): with the
        # setting on, the example of the client settings shows a second block
        # with Authorization: Bearer. With the setting off the page stays as
        # today.
        self.mcp_bearer = mcp_bearer
        # The templates of the core and the extra folders of the paid features (ee/),
        # registered through the hook, share one environment.
        self.env = jinja2.Environment(
            loader=jinja2.FileSystemLoader([HERE / "templates", *extra_template_dirs]),
            autoescape=True,
        )
        self.env.globals["rel_label"] = _rel_label
        self.env.globals["words_of"] = WORDS_OF
        self.env.globals["static_url"] = static_url
        # The audit detail shows the stored values as JSON, as the CLI does, not as Python text.
        self.env.filters["as_json"] = lambda v: json.dumps(
            v, ensure_ascii=False, indent=2, sort_keys=True, default=str
        )
        self.imports: dict[str, dict] = {}

    # --- helpers -------------------------------------------------------------------------

    def render(
        self,
        request: Request,
        template: str,
        status: int = 200,
        anonymous: bool = False,
        **ctx: Any,
    ) -> Response:
        # The token of an authenticated form belongs to the session (step 2): its
        # value is the session ID of the cookie. The two anonymous forms (login and
        # one-time link) have no session yet: they use the bootstrap cookie. An
        # anonymous form keeps the bootstrap token also when the request holds a
        # session cookie (the bug of 2026-12-16): the POST checks the bootstrap
        # cookie always, so the token of the session would fail there.
        session_id = request.cookies.get(security.SESSION_COOKIE)
        bootstrap = None
        if session_id and not anonymous:
            ctx["csrf_token"] = self.csrf.token_for(session_id)
        else:
            fresh = security.COOKIE not in request.cookies
            cookie = request.cookies.get(security.COOKIE) or secrets.token_urlsafe(32)
            ctx["csrf_token"] = self.csrf.token_for(cookie)
            if fresh:
                bootstrap = cookie
        ctx.setdefault("scope", None)
        ctx.setdefault("user_login", None)
        ctx.setdefault("shared_labels", self.shared_labels)
        ctx.setdefault("users_page", self.users_page)
        ctx.setdefault("shared_invites", 0)
        # The menu items of the header (the menus build of 2026-12-16): the
        # membership of the user and the count of the users of the install. The
        # Audit item shows only with the license; the check needs no connection,
        # as on the page /admin before.
        ctx.setdefault("shared_member", False)
        ctx.setdefault("user_count", 0)
        ctx.setdefault("show_audit", licensing.audit_feature_enabled())
        # The paid hints (the proposal of part 6 of the multi-user plan, step
        # 7): in a free install the paid items stay in the menus, with the badge
        # "Pro", and they link to the feature pages. Only the install admin sees
        # them. Step 1 of the help plan reads the setting at each request: the
        # job of a request puts the flag in the state of the request, also for a
        # direct render of a page (a form error, the page after a write). A
        # request that never ran the job (the login page) holds no flag, and the
        # hints stay false: that page holds no scope.
        hints = (
            getattr(request.state, "paid_hints", False)
            and ctx["scope"] is not None
            and ctx["scope"].role == "admin"
        )
        ctx.setdefault("paid_multi_user", hints and not licensing.multi_user_allowed())
        ctx.setdefault("paid_audit", hints and not ctx["show_audit"])
        ctx.setdefault("next", request.query_params.get("next"))
        ctx["admin_writes"] = self.admin_writes
        ctx["mcp_url"] = self.mcp_url
        ctx["mcp_bearer"] = self.mcp_bearer
        ctx["messages"] = MESSAGES
        ctx["done"] = request.query_params.get("done")
        ctx["path"] = request.url.path
        # The page card (steps 1 and 3 of the help plan): the setting page_card of
        # the page "General" (the table install_settings, migration 0034) and the
        # card of the template from the fixed map PAGE_CARDS and from the hook of
        # ee/ (the pages of ee/ add their cards through the hook, as they add
        # their routes; the core never imports from ee/). The job of run() reads
        # the setting at each request; the pages outside the job, the login page
        # and the password page, set the flag in _session and in the job of the
        # login POST.
        ctx.setdefault("page_card", getattr(request.state, "page_card", True))
        ctx.setdefault("card", {**PAGE_CARDS, **ee_hook.page_cards()}.get(template))
        html = self.env.get_template(template).render(**ctx)
        response = HTMLResponse(html, status_code=status)
        if bootstrap is not None:
            # Secure with HTTPS on, as the session cookie: without it, a page on
            # plain http of the same host can set a known token before the login.
            response.set_cookie(
                security.COOKIE,
                bootstrap,
                httponly=True,
                samesite="strict",
                path="/",
                secure=self.https,
            )
        return response

    async def run(
        self, request: Request, work: Callable[[Any, Scope], Response | dict]
    ) -> Response:
        """Run `work(conn, scope)` in a thread and in one transaction.

        The scope comes from the session of the request (step 2): the session acts
        through the web key of its user. A request without an open session goes to
        /login (part 3). `work` returns a Response, or a dict with a "template" key
        and the page context. A StoreError rolls the transaction back and shows an
        error page.
        """

        def job():
            with self.pool.connection() as conn:
                # The paid hints (step 1 of the help plan): the setting of the
                # page "General" (the table install_settings), with the
                # environment setting KENWEAVE_PAID_FEATURES as the default
                # (licensing.paid_hints_hidden holds the one read). The read
                # runs at each request, also for a request without a session,
                # so a change works at the next request, without a restart
                # (the answer 3 of the build prompt).
                request.state.paid_hints = not licensing.paid_hints_hidden(conn)
                # The page card (step 1 of the help plan): the same read at
                # each request, so a change works at the next page view,
                # without a restart (the answer 3 of the build prompt).
                request.state.page_card = install_settings.current(conn, "page_card") == "on"
                session = login.resolve_session(
                    conn,
                    request.cookies.get(security.SESSION_COOKIE),
                    login.utc_now(),
                )
                if session is None:
                    return None, None, None, None, None, False, 0
                scope = users.web_key_scope(conn, str(session["user_id"]))
                if scope is None:
                    # A user without a web key: the session ends and goes to /login.
                    login.end_session(conn, session["id"], login.utc_now())
                    return None, None, None, None, None, False, 0
                # The open invites of the user of the session, for the nav of the
                # shared label pages (the build of 2026-12-16). The count never
                # holds the invites of another user.
                invites = (
                    len(members.list_my_invites(conn, str(session["user_id"])))
                    if self.shared_labels
                    else 0
                )
                # The menu items of the header (the menus build of 2026-12-16):
                # the membership of the user for the item "Shared labels", and
                # the count of the users for the item "All keys". The
                # membership runs one EXISTS query (the review of PR 176,
                # point 5): the header needs a true or false only. The count
                # runs for an admin of the install only: a member never sees the
                # Settings menu (the answer 2 of the plan). It counts the
                # disabled users too: an admin must still see their keys.
                shared_member = (
                    members.has_membership(conn, str(session["user_id"]))
                    if self.shared_labels
                    else False
                )
                user_count = (
                    conn.execute("SELECT count(*) AS n FROM users").fetchone()["n"]
                    if scope.role == "admin"
                    else 0
                )
                try:
                    return (
                        scope,
                        work(conn, scope),
                        None,
                        session,
                        invites,
                        shared_member,
                        user_count,
                    )
                except StoreError as exc:
                    conn.rollback()
                    return scope, None, exc, session, invites, shared_member, user_count

        (
            scope,
            result,
            error,
            session,
            invites,
            shared_member,
            user_count,
        ) = await anyio.to_thread.run_sync(job)
        if scope is None:
            # A request without a session goes to /login. A GET carries the path
            # of the request in `next` (the build of 2026-12-16), so the login
            # goes back to the page. A POST goes without `next`: the browser
            # follows the login with a GET to the path, and a POST-only route
            # would give 405 (the review of 2026-12-16).
            path = request.url.path
            if request.method == "GET" and path != "/login":
                return RedirectResponse(f"/login?next={quote(path, safe='/')}", status_code=303)
            return RedirectResponse("/login", status_code=303)
        if error is not None:
            status = {"not_found": 404, "forbidden": 403}.get(error.code, 400)
            return self.render(
                request,
                "error.html",
                status=status,
                scope=scope,
                error=error,
                user_login=session["login_name"],
                shared_invites=invites,
                shared_member=shared_member,
                user_count=user_count,
            )
        if isinstance(result, Response):
            return result
        template = result.pop("template")
        return self.render(
            request,
            template,
            scope=scope,
            user_login=session["login_name"],
            shared_invites=invites,
            shared_member=shared_member,
            user_count=user_count,
            **result,
        )

    def form_error(
        self, request: Request, template: str, scope: Scope, error: StoreError, **ctx: Any
    ) -> Response:
        return self.render(request, template, status=400, scope=scope, error=error, **ctx)

    # --- the login (step 2, part 3) ------------------------------------------------------

    def _session(self, request: Request):
        """The open session of the request cookie, or None.

        The read also sets the flag page_card of the request state (step 1 of
        the help plan): the pages outside the run() job, the login page and
        the password page, render with the setting, like the pages of the job.
        """
        with self.pool.connection() as conn:
            request.state.page_card = install_settings.current(conn, "page_card") == "on"
            return login.resolve_session(
                conn, request.cookies.get(security.SESSION_COOKIE), login.utc_now()
            )

    def _login_page(
        self, request: Request, error: str | None = None, status: int = 200, **ctx: Any
    ):
        # The login form is an anonymous form: the token of the bootstrap cookie,
        # also when the request holds a session cookie (the bug of 2026-12-16).
        return self.render(request, "login.html", status=status, error=error, anonymous=True, **ctx)

    def _after_login_target(self, conn, user_id) -> str:
        """The page after a login without `next` (step 5): the shared label pages
        when the user has an open invite and the install has the pages, else the
        start page. The one-time link flow uses the same helper; the build of
        2026-12-16 held the check inline in the link route."""
        if self.shared_labels and members.list_my_invites(conn, str(user_id)):
            return "/labels/shared"
        return "/"

    async def login_get(self, request: Request) -> Response:
        # A visitor with an open session goes to the page after the login (the
        # build of 2026-12-16), or to the start page.
        session = await anyio.to_thread.run_sync(lambda: self._session(request))
        if session is not None:
            return RedirectResponse(
                _safe_next(request.query_params.get("next"), "/"), status_code=303
            )
        # The card of the login page (step 1 of the help plan): _session set
        # the flag page_card of the request state, and the render reads it.
        return self._login_page(request)

    async def login_post(self, request: Request) -> Response:
        form = request.state.form
        login_name = str(form.get("login_name") or "").strip().lower()
        password = str(form.get("password") or "")
        # The page after the login (the build of 2026-12-16): the form keeps the
        # value, so a failed login keeps it.
        next_raw = str(form.get("next") or "")
        peer = request.client.host if request.client else None
        # The IP address of the client for the lock (part 3): X-Forwarded-For
        # counts only from the trusted proxy, read from the right.
        ip = (
            login.client_ip(
                peer,
                request.headers.get("x-forwarded-for"),
                setting("KENWEAVE_WEB_TRUSTED_PROXY"),
            )
            or ""
        )

        def job() -> tuple[bool, str | None, str | None]:
            """Return (success, session ID, the page after the login). The failure
            path logs the reason and returns False: the answer of the page stays
            the same for all four cases (part 3)."""
            now = login.utc_now()
            with self.pool.connection() as conn:
                # The card of the login page (step 1 of the help plan): the
                # failed login renders the page again; the read sets the flag
                # of the request state for that render.
                request.state.page_card = install_settings.current(conn, "page_card") == "on"
                try:
                    # The lock never skips (part 3): if the lock store does
                    # not answer, the login fails. A setting that does not work
                    # fails the login too, with the same answer.
                    locks = login.make_locks(conn)
                    locked = locks.locked("login", login_name, now) or locks.locked("ip", ip, now)
                except login.LockStoreError:
                    logger.error("The login lock does not answer: the login fails.")
                    return False, None, None
                row = conn.execute(
                    "SELECT id, password_hash, active FROM users WHERE login_name = %s",
                    (login_name,),
                ).fetchone()
                # Each of the four cases runs one argon2 check (the decisions
                # 2026-12-15): an unknown login checks the dummy hash, and a
                # locked name still checks, so the answer takes the same time.
                password_ok = login.check_password(password, row["password_hash"] if row else None)
                if locked:
                    # A lock holds the name or the address: the same answer, and
                    # no new count. The lock lasts 15 minutes from the first
                    # failure.
                    return False, None, None
                if row is None or not password_ok:
                    locks.failure("login", login_name, now)
                    locks.failure("ip", ip, now)
                    logger.warning("Failed login for '%s' from %s.", login_name, ip)
                    return False, None, None
                if not row["active"]:
                    # A disabled user gets the same answer, after the one argon2
                    # check. The count stays: it counts wrong passwords.
                    logger.warning(
                        "Failed login for '%s' from %s: the store disabled the user.",
                        login_name,
                        ip,
                    )
                    return False, None, None
                # Success: a new session ID (part 3). The count of the login name
                # resets. The count of the IP address stays (2026-12-15).
                locks.clear_name(login_name)
                login.prune(conn, now)
                if row["password_hash"] and login.needs_rehash(row["password_hash"]):
                    # The argon2 settings changed: the login writes the new hash
                    # (2026-12-15).
                    conn.execute(
                        "UPDATE users SET password_hash = %s WHERE id = %s",
                        (login.hash_password(password), row["id"]),
                    )
                session_id = login.create_session(conn, row["id"], now)
                # The page after the login (step 5): `next` when the form holds
                # it, else the shared label pages when the user has an open
                # invite, else the start page. One helper for the login and the
                # one-time link.
                target = (
                    _safe_next(next_raw, "/")
                    if next_raw
                    else self._after_login_target(conn, row["id"])
                )
                return True, session_id, target

        ok, session_id, target = await anyio.to_thread.run_sync(job)
        if not ok or session_id is None:
            # A failed login keeps `next` in the form (the build of 2026-12-16).
            # The job set the flag page_card of the request state (step 1 of
            # the help plan), and the render reads it.
            return self._login_page(request, error=LOGIN_FAILED, status=401, next=next_raw)
        response = RedirectResponse(target or "/", status_code=303)
        response.set_cookie(
            security.SESSION_COOKIE,
            session_id,
            httponly=True,
            samesite="strict",
            path="/",
            secure=self.https,
        )
        return response

    async def logout(self, request: Request) -> Response:
        def job():
            with self.pool.connection() as conn:
                session = login.find_session(conn, request.cookies.get(security.SESSION_COOKIE))
                if session is not None:
                    # The logout ends the session at once (part 3).
                    login.end_session(conn, session["id"], login.utc_now())

        await anyio.to_thread.run_sync(job)
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(security.SESSION_COOKIE, path="/")
        return response

    async def password_page(self, request: Request) -> Response:
        session = await anyio.to_thread.run_sync(lambda: self._session(request))
        if session is None:
            return RedirectResponse("/login", status_code=303)
        return self.render(request, "password.html", user_login=session["login_name"])

    async def password_post(self, request: Request) -> Response:
        form = request.state.form
        current = str(form.get("current_password") or "")
        new = str(form.get("new_password") or "")
        confirm = str(form.get("confirm_password") or "")
        peer = request.client.host if request.client else None
        # The IP address of the client for the lock (the build of step 4, the
        # answer 2): the same reading as the login, from the trusted proxy.
        ip = (
            login.client_ip(
                peer,
                request.headers.get("x-forwarded-for"),
                setting("KENWEAVE_WEB_TRUSTED_PROXY"),
            )
            or ""
        )

        def job():
            """Return (session, error, done)."""
            now = login.utc_now()
            with self.pool.connection() as conn:
                session = login.resolve_session(
                    conn, request.cookies.get(security.SESSION_COOKIE), now
                )
                if session is None:
                    return session, None, False
                # One helper for the password checks inside a session (the build
                # of step 4, the answer 2): a wrong answer counts toward the
                # lock of the login name and of the IP address, a locked name is
                # refused before the count, and the answer is the one answer of
                # the login. The job returns the error, and the transaction
                # commits with the page, so the count reaches the lock store.
                try:
                    login.check_session_password(conn, str(session["user_id"]), current, ip, now)
                except StoreError as exc:
                    return session, exc, False
                if new != confirm:
                    return session, invalid("The two new passwords are not the same."), False
                try:
                    login.validate_password(new)
                except StoreError as exc:
                    return session, exc, False
                conn.execute(
                    "UPDATE users SET password_hash = %s WHERE id = %s",
                    (login.hash_password(new), session["user_id"]),
                )
                # A password change ends each other session of the user and keeps
                # the current one (part 3).
                login.end_other_sessions(conn, session["user_id"], session["id"], now)
                return session, None, True

        session, error, done = await anyio.to_thread.run_sync(job)
        if session is None:
            return RedirectResponse("/login", status_code=303)
        if not done:
            return self.render(
                request,
                "password.html",
                status=400,
                user_login=session["login_name"],
                error=error,
            )
        return RedirectResponse("/?done=password_changed", status_code=303)

    async def link_page(self, request: Request) -> Response:
        token = request.path_params["token"]

        def job():
            with self.pool.connection() as conn:
                # The GET shows the form and changes nothing (the decisions
                # 2026-12-15: chat apps open each link to make a preview). Only
                # the POST uses up the token.
                return login.resolve_link(conn, token, login.utc_now())

        link = await anyio.to_thread.run_sync(job)
        if link is None:
            return self.render(
                request,
                "error.html",
                status=404,
                error=not_found("This link is no longer valid."),
            )
        # The page shows the login name of the user of the link (the build of
        # 2026-12-16), so the user knows the name for the login. An ended link
        # gives the error page above, without the name.
        return self.render(
            request, "link_set.html", token=token, login_name=link["login_name"], anonymous=True
        )

    async def link_post(self, request: Request) -> Response:
        token = request.path_params["token"]
        form = request.state.form
        new = str(form.get("new_password") or "")
        confirm = str(form.get("confirm_password") or "")

        def job():
            # Return (error, session ID, the redirect target, the login name of
            # the user of the link, for the re-render on an error).
            now = login.utc_now()
            with self.pool.connection() as conn:
                link = login.resolve_link(conn, token, now)
                if link is None:
                    return not_found("This link is no longer valid."), None, None, None
                if new != confirm:
                    return (
                        invalid("The two passwords are not the same."),
                        None,
                        None,
                        link["login_name"],
                    )
                try:
                    login.validate_password(new)
                except StoreError as exc:
                    return exc, None, None, link["login_name"]
                # The link goes up first: two POSTs at the same time set the
                # password one time only (the decisions of 2026-12-15). The
                # answer for a link that an earlier POST used up is the answer
                # of an ended link.
                if login.use_link(conn, link["id"], now) is None:
                    return not_found("This link is no longer valid."), None, None, None
                conn.execute(
                    "UPDATE users SET password_hash = %s WHERE id = %s",
                    (login.hash_password(new), link["user_id"]),
                )
                # The link sets a new password: every old session of the user ends.
                login.end_all_sessions(conn, str(link["user_id"]), now)
                if not link["active"]:
                    # The login rule (the build of 2026-12-16): a disabled user
                    # gets no session from the link: the redirect goes to /login,
                    # as today.
                    return None, None, "/login?done=password_set", link["login_name"]
                # The password form logs the user in (the build of 2026-12-16):
                # a new session, and the redirect goes to the shared label pages
                # when the user has an open invite and the install has the pages.
                # One helper for the login and the link (step 5).
                session_id = login.create_session(conn, str(link["user_id"]), now)
                target = self._after_login_target(conn, str(link["user_id"]))
                return None, session_id, target, link["login_name"]

        error, session_id, target, login_name = await anyio.to_thread.run_sync(job)
        if error is not None:
            if error.code == "not_found":
                return self.render(request, "error.html", status=404, error=error)
            return self.render(
                request,
                "link_set.html",
                status=400,
                token=token,
                error=error,
                login_name=login_name,
                anonymous=True,
            )
        response = RedirectResponse(target, status_code=303)
        if session_id is not None:
            response.set_cookie(
                security.SESSION_COOKIE,
                session_id,
                httponly=True,
                samesite="strict",
                path="/",
                secure=self.https,
            )
        return response

    # --- the feature pages of the paid hints (step 7) ---------------------------------------

    def feature_page(self, slug: str):
        """The handler of one feature page (the proposal of part 6 of the
        multi-user plan, step 7).

        The page holds the static text of PAID_FEATURES and the plain links to
        the licensing page, the features page and the contact page. It shows no
        data of the store, and it holds the same text for each install (the leak
        rule of the proposal). Only the install admin sees it: a member gets the
        answer of a page that does not exist (the leak rule of step 7). The
        setting of the page "General" hides the pages too (step 1 of the help
        plan): the handler reads it at each request and gives the same plain 404,
        so a change works at the next request, without a restart.
        """
        feature = PAID_FEATURES[slug]

        async def handler(request: Request) -> Response:
            def work(conn, scope):
                if licensing.paid_hints_hidden(conn):
                    raise not_found("No page with this address.")
                if scope.role != "admin":
                    raise not_found("No page with this address.")
                return {
                    "template": "feature_paid.html",
                    "feature": feature,
                    "license_page_url": licensing.LICENSE_PAGE_URL,
                    # The anchor of the section of the features page is the slug
                    # of the feature (step 4 of the help plan, 2026-12-18).
                    "features_page_url": f"{licensing.FEATURES_PAGE_URL}#{slug}",
                    "contact_page_url": licensing.CONTACT_PAGE_URL,
                }

            return await self.run(request, work)

        return handler

    # --- the help pages (step 1 of the help plan) ------------------------------------------

    def _guide_flags(self) -> dict[str, bool]:
        """The flags of the guides of the paid features (the plan, part 3).

        The flags are the flags that the menus use: the shared label pages of
        the ee folder (shared_labels) and the audit feature of the license
        (show_audit, as the render context of the menus holds it). The core
        reads them through the hook of ee/, as the menus do; it never imports
        from ee/. Step 3 holds the two paid guides with these conditions (the
        answer 4 of 2026-12-17); the free guides of step 3 hold no condition.
        """
        return {
            "shared_labels": self.shared_labels,
            "show_audit": licensing.audit_feature_enabled(),
        }

    async def help_index(self, request: Request) -> Response:
        """The page /help: the list of the guides of the install.

        The list needs no data of the store (the leak rule): the registry in
        kenweave/guides.py holds the titles, the short texts and the
        conditions.
        """

        def work(conn, scope):
            return {"template": "help.html", "guides": guides.visible(self._guide_flags())}

        return await self.run(request, work)

    async def help_guide(self, request: Request) -> Response:
        """The page /help/<name>: one guide, as rendered Markdown.

        The name comes from the address; the registry checks it before the
        file read, so a name with / or .. gives the plain 404 and reads no
        file outside docs/guides/ (the test list of the plan). The renderer
        holds raw HTML off, so the page holds no script and no inline style,
        and the CSP stays script-src 'self'.
        """
        name = request.path_params["name"]

        def work(conn, scope):
            guide = guides.find(name, self._guide_flags())
            if guide is None:
                raise not_found("No page with this address.")
            return {
                "template": "help_guide.html",
                "guide": guide,
                "body_html": guides.render(guides.load(guide)),
            }

        return await self.run(request, work)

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
                offset=(page - 1) * PAGE_SIZE, limit=PAGE_SIZE, columns=True,
            )  # fmt: skip
            return {
                "template": "index.html",
                "people": found["people"],
                # The household column shows only for a key that reads the address
                # group, the rule of the households on the page of a person.
                "show_households": scope.can_see("address"),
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
            # and by field. The template shows the label of the kind (X11 of the tool
            # review, the web part), and 'proposed' for a web value.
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
                "source_kind_labels": _source_kind_labels(conn),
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
        q = request.query_params.get("q", "").strip()
        label = request.query_params.get("label") or None

        def work(conn, scope):
            return {
                "template": "households.html",
                "places": service.list_places(conn, scope, query=q or None, label_id=label),
                "labels": service.list_labels(conn, scope),
                "label": label,
                "q": q,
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
            # The source mark of each note (the person page does the same, X11 of the
            # tool review, the web part). A mark shows only for a note the key sees, as
            # notes holds only those.
            note_marks: dict[str, dict] = {}
            if scope.can_see("notes") and notes:
                rows = conn.execute(
                    "SELECT target_id, kind, status FROM fact_sources"
                    " WHERE target_type = 'entity' AND field = 'note'"
                    " AND target_id = ANY(%s::uuid[])",
                    ([n["id"] for n in notes],),
                ).fetchall()
                for r in rows:
                    note_marks[str(r["target_id"])] = {
                        "kind": r["kind"],
                        "proposed": r["status"] == "proposed",
                    }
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
                "note_marks": note_marks,
                "source_kind_labels": _source_kind_labels(conn),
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

    async def note_text(self, request: Request) -> Response:
        note_id = request.path_params["nid"]
        form = request.state.form
        back = _safe_next(form.get("next"), "/")

        def work(conn, scope):
            with conn.transaction():
                # The web app keeps the wide rule (the answer of 2026-12-18): each key
                # that sees the note may change the text. The audit row holds the tool
                # name `update_note`, as the audience change does.
                service.set_note_text(conn, scope, note_id, str(form.get("text") or ""))
            return RedirectResponse(f"{back}?done=text_edited", status_code=303)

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

    # --- the page General (step 1 of the help plan) -----------------------------------------

    async def admin_general_page(self, request: Request) -> Response:
        """The page "General": the two toggles of the install settings.

        The page shows the settings of the whole install and no data of the
        store. The gate is the role only: a member gets the 403 of the other
        core admin pages (the answer 5 of the build prompt).
        KENWEAVE_UI_ADMIN_WRITES guards the writes that change data (the
        answer 3); the two toggles change only the help text, so the POST uses
        the same role gate.
        """

        def work(conn, scope):
            self._admin_gate(scope)
            # The effective values: the rows, else the environment settings and
            # else the defaults of the code. The toggle shows what the store
            # shows at this moment.
            page_card, page_card_source = install_settings.state(conn, "page_card")
            paid_features, paid_features_source = install_settings.state(conn, "paid_features")
            return {
                "template": "admin_general.html",
                "page_card": page_card == "on",
                "paid_features": paid_features == "on",
                # The source of each value: page, .env or default. The page
                # shows it, as the CLI does.
                "page_card_source": page_card_source,
                "paid_features_source": paid_features_source,
                # The clash: a row exists and the environment sets another
                # value. The row wins, and the page says so.
                "page_card_env": install_settings.env_value("page_card"),
                "paid_features_env": install_settings.env_value("paid_features"),
                "page_card_clash": install_settings.env_clash(conn, "page_card"),
                "paid_features_clash": install_settings.env_clash(conn, "paid_features"),
            }

        return await self.run(request, work)

    async def admin_general_post(self, request: Request) -> Response:
        """Save one toggle of the page "General" (one form per toggle).

        The change writes an audit row with the web key of the session, as
        every web write does. The target is the row id of the table
        install_settings (the answer 1 of the build prompt), and the name of
        the setting goes into the values, as the other rows hold the name of
        their target. A value that equals the old value writes nothing: no row
        is made, and no audit row goes in. The CLI writes no audit rows (the
        answer 2); only this page writes them.
        """
        form = request.state.form
        name = str(form.get("setting") or "").strip()
        # The checkbox of a form is present when it is checked: the handler
        # reads the state, not a value a client can send.
        value = "on" if form.get("value") else "off"

        def work(conn, scope):
            self._admin_gate(scope)
            # The write and the audit row run in one transaction, as the other
            # web writes do: the pool rolls back what the transaction does not
            # commit. set_value reads the old value and the source with
            # install_settings.state: a save writes the row only when the
            # value changes, so a save of the value of the environment writes
            # no row and leaves the environment in charge.
            with conn.transaction():
                row_id, old, new, changed, _source = install_settings.set_value(conn, name, value)
                if changed:
                    audit_write(
                        conn,
                        scope.key_id,
                        "settings",
                        "update",
                        "install_setting",
                        row_id,
                        old={"name": name, "value": old},
                        new={"name": name, "value": new},
                    )
            return RedirectResponse("/admin/general?done=saved", status_code=303)

        return await self.run(request, work)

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

    def _usable_labels(self, conn, scope: Scope) -> list[str]:
        """The labels the user of the session can use: the private labels of the user
        and the shared labels where the user is a member (members.usable_label_ids,
        the build of step 4). The forms and the pages of the keys use this list, and
        not the labels of the web key: the pages act on the user, and the web key
        keeps the labels of the user in a normal install."""
        rows = conn.execute(
            "SELECT display_name FROM entities WHERE type = 'label' AND id = ANY(%s::uuid[])"
            " ORDER BY display_name",
            (list(members.usable_label_ids(conn, str(scope.user_id))),),
        ).fetchall()
        return [r["display_name"] for r in rows]

    def _keys_ctx(self, conn, scope: Scope) -> dict:
        """The context of the page My keys (the build of step 4): the own keys in
        full. The web key and the old disabled person keys do not show. The
        list of the keys of the other users moved to the page /admin/keys (the
        menus build of 2026-12-16); that page holds the name, the user, the kind
        and the state only (plan part 4): an admin never sees the labels, the
        default label or the field groups of a key of another user, also not as a
        count or a hint, because a label name can be a private name of that
        user."""
        usable = self._usable_labels(conn, scope)
        held = set(usable)
        keys_rows = []
        for k in list_keys(conn):
            if str(k["user_id"]) == str(scope.user_id):
                # The web key adds nothing here: "My labels" shows the labels. A
                # disabled person key is history (the key before the login). The
                # agent keys show, active and disabled.
                if k["is_web_key"] or (k["kind"] == "person" and not k["active"]):
                    continue
                visible = [lab for lab in k["labels"] if lab in held]
                row = {
                    "id": k["id"],
                    "name": k["name"],
                    "access": k["access"],
                    # The user of the key, not a role of the key (migration 0030):
                    # the role lives on the user. The own list shows no user
                    # column: every row belongs to the user of the page.
                    "kind": k["kind"],
                    "active": k["active"],
                    "labels": visible,
                    "hidden_labels": len(k["labels"]) > len(visible),
                    "default_label": k["default_label"] if k["default_label"] in held else None,
                    "hidden_default": k["default_label"] is not None
                    and k["default_label"] not in held,
                    "fields": k["fields"],
                    "is_web_key": k["is_web_key"],
                    # Plan line 99: the key that lost its default label because a
                    # membership ended shows the marker on the list and on its page.
                    "default_lost": bool(k["default_lost"]),
                }
                keys_rows.append(row)
        return {
            "keys": keys_rows,
            "labels": usable,
            "new_key": None,
            "name": "",
            "access": "read",
            "labels_text": "",
            "fields_text": "",
            "default_label": "",
            "error": None,
        }

    def _key_of(self, conn, scope: Scope, name: str) -> dict | None:
        """The row of one key of the user of the page, by name (the build of step 4).
        A key name is unique for each user only (migration 0030), and the pages and
        the forms of step 4 act on the own keys only: a key of another user gives the
        same answer as a key that does not exist (the answer 6 of the build). The
        admin routes find a key by its ID, in _admin_key_row."""
        found = [
            k
            for k in list_keys(conn)
            if k["name"] == name and str(k["user_id"]) == str(scope.user_id)
        ]
        return found[0] if found else None

    def _key_user(self, conn, scope: Scope, name: str) -> str:
        """The user of the key that the page acts on. It is the user of the page
        (the build of step 4): the pages act on the own keys only. The error for a
        key that does not exist, and for a key of another user, is the one of the
        CLI: invalid, not not_found (the answer 6 of the build)."""
        key = self._key_of(conn, scope, name)
        if key is None:
            raise invalid(f"No key named '{name}'.")
        return str(key["user_id"])

    def _key_row(self, conn, scope: Scope, name: str) -> dict:
        """The row of one key of the user of the page. The key exists: the page found
        it, or the call changed it in this transaction."""
        row = self._key_of(conn, scope, name)
        if row is None:
            raise not_found(f"No key named '{name}'.")
        return row

    def _key_ctx(self, conn, scope: Scope, key: dict) -> dict:
        """The context of one of the own keys (the build of step 4). The page shows
        the labels of the key that the user can use, and the grant list holds the
        labels the user can use and the key does not hold yet. A key of another user
        never reaches this context: _key_of looks at the own keys only."""
        page_labels = self._usable_labels(conn, scope)
        held = set(page_labels)
        visible_people = self._visible_people(conn, scope)
        person_id = str(key["person_id"]) if key["person_id"] else None
        visible = [lab for lab in key["labels"] if lab in held]
        return {
            "key": {
                "name": key["name"],
                "access": key["access"],
                "kind": key["kind"],
                "active": key["active"],
                "person_id": person_id,
                "person": visible_people.get(person_id) if person_id else None,
                "person_hidden": person_id is not None and person_id not in visible_people,
                "labels": visible,
                "hidden_labels": len(key["labels"]) > len(visible),
                "default_label": key["default_label"] if key["default_label"] in held else None,
                "hidden_default": key["default_label"] is not None
                and key["default_label"] not in held,
                "fields": key["fields"],
                # The web key shows as a read-only card (step 2): the store
                # manages it, and the forms do not render on its page.
                "is_web_key": key["is_web_key"],
                # Plan line 99: the key that lost its default label because a
                # membership ended shows the marker on the list and on its page.
                "default_lost": bool(key["default_lost"]),
                # The mark of a disable by an admin of the install (the review of
                # PR 173): the page of the key shows the note, and the owner
                # cannot enable a marked key.
                "disabled_by_admin": bool(key["disabled_by_admin"]),
            },
            # The grant select lists the labels the user can use and the key does
            # not hold: the page cannot grant a label its user cannot use, and a
            # label the key already holds would change nothing.
            "grantable": [lab for lab in page_labels if lab not in set(visible)],
            "people": [{"id": i, "name": n} for i, n in visible_people.items()],
            "error": None,
        }

    def _key_form_error(self, request, conn, scope: Scope, name: str, exc: StoreError) -> Response:
        """The error of a key write: the page of the key, when the key exists. A key
        that does not exist gives the plain error page, as the page itself does."""
        key = self._key_of(conn, scope, name)
        if key is None:
            raise exc
        ctx = self._key_ctx(conn, scope, key)
        ctx["error"] = exc
        return self.render(request, "key.html", status=400, scope=scope, **ctx)

    async def admin_keys_page(self, request: Request) -> Response:
        def work(conn, scope):
            # The page All keys (the item names of 2026-12-17): the list of the
            # keys of the other users moved from the page /keys to here. Every key
            # of the install shows, with the name, the user, the kind and the
            # state only (the leak rule of step 4): the labels, the default label
            # and the field groups of a key of another user stay hidden, because a
            # label name can be a private name.
            self._admin_gate(scope)
            rows = []
            for k in list_keys(conn):
                rows.append(
                    {
                        "id": str(k["id"]),
                        "name": k["name"],
                        "user": k["user"],
                        "kind": k["kind"],
                        "active": k["active"],
                        "is_web_key": k["is_web_key"],
                        # A disabled person key that is no web key is the key of
                        # the time before the login (KENWEAVE_UI_KEY). It stays
                        # in the list because old audit rows point at it.
                        "old_web_key": k["kind"] == "person"
                        and not k["active"]
                        and not k["is_web_key"],
                        "own": str(k["user_id"]) == str(scope.user_id),
                    }
                )
            return {"template": "admin_keys.html", "all_keys": rows}

        return await self.run(request, work)

    async def keys_page(self, request: Request) -> Response:
        def work(conn, scope):
            # The page My keys belongs to every user (the build of step 4): a
            # session sees its own keys, and an admin of the install sees the
            # separate list of the keys of the other users. No admin gate here.
            return {"template": "keys.html", **self._keys_ctx(conn, scope)}

        return await self.run(request, work)

    async def key_page(self, request: Request) -> Response:
        name = request.path_params["name"]

        def work(conn, scope):
            # The page of one own key (the build of step 4). A key of another user
            # gives the same answer as a key that does not exist (the answer 6):
            # _key_of looks at the keys of the user of the session only.
            key = self._key_of(conn, scope, name)
            if key is None:
                raise not_found(f"No key named '{name}'.")
            ctx = self._key_ctx(conn, scope, key)
            ctx["template"] = "key.html"
            return ctx

        return await self.run(request, work)

    async def key_save(self, request: Request) -> Response:
        """Make a key of the kind agent for the user of the page (item 2 of the build
        prompt of step 4 and the answer 3: the page makes agent keys only, and the
        person keys stay with the CLI `keys add --kind person`). The form asks the
        password again (the answer 2): a stolen session could make a key that lives
        after the session ends."""
        form = request.state.form
        name = str(form.get("name") or "").strip()
        access = str(form.get("access") or "read")
        labels = [x.strip() for x in str(form.get("labels") or "").split(",") if x.strip()]
        fields = [x.strip() for x in str(form.get("fields") or "").split(",") if x.strip()]
        default_label = str(form.get("default_label") or "").strip() or None
        current = str(form.get("password") or "")
        peer = request.client.host if request.client else None
        # The IP address of the client for the lock (the answer 2 of the build):
        # the same reading as the login, from the trusted proxy.
        ip = (
            login.client_ip(
                peer,
                request.headers.get("x-forwarded-for"),
                setting("KENWEAVE_WEB_TRUSTED_PROXY"),
            )
            or ""
        )

        def work(conn, scope):
            usable = self._usable_labels(conn, scope)
            # "all" means the labels the user can use, not every label of the store.
            chosen = sorted(usable) if labels == ["all"] else list(labels)
            try:
                for label_name in chosen:
                    if label_name not in set(usable):
                        # Same error as an unknown label. The page does not say which labels exist.
                        raise not_found(f"The label '{label_name}' does not exist.")
                if default_label is not None and default_label not in set(usable):
                    raise not_found(f"The label '{default_label}' does not exist.")
                # The password again (the answer 2 of the build): the helper counts
                # a wrong answer toward the lock of the login name and of the IP
                # address, and it refuses a locked name. The job returns the error,
                # and the transaction commits with the page, so the count reaches
                # the lock store.
                login.check_session_password(conn, str(scope.user_id), current, ip, login.utc_now())
                with conn.transaction():
                    # The key belongs to the user of the page (migration 0030); the
                    # role lives on that user, and the form has no role field. The
                    # kind is agent: the page makes no person key (the answer 3).
                    value = add_key(
                        conn, name, access, chosen, fields, default_label, "agent", scope.user_id
                    )
                    row = self._key_row(conn, scope, name)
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
                            "user": row["user"],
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

    def _admin_key_row(self, conn, scope: Scope, key_id: str) -> dict | None:
        """The row of one key by its ID, for the admin routes of the build of step 4
        (the answer 5): a key name is unique for each user only, and each user has a
        key `web`, so the admin routes find a key by its ID and not by its name. An
        unknown ID, a malformed ID and the ID of a web key give the same answer:
        None (the answers 5 and 6 of the build)."""
        try:
            uid = uuid.UUID(key_id)
        except ValueError:
            return None
        row = conn.execute(
            "SELECT k.id, k.name, k.user_id, k.kind, k.active, k.public_key,"
            " k.disabled_by_admin, u.login_name AS user"
            " FROM keys k JOIN users u ON u.id = k.user_id"
            " WHERE k.id = %s AND NOT k.is_web_key",
            (uid,),
        ).fetchone()
        return dict(row) if row is not None else None

    def _admin_key_ctx(self, conn, scope: Scope, row: dict) -> dict:
        """The context of the restricted admin page of one key of another user: the
        name, the user, the kind and the state only (plan part 4 and the answer of
        2026-12-16). It holds no labels, no default label, no field groups and no
        access: a label name can be a private name of that user."""
        return {
            "key_id": str(row["id"]),
            "name": row["name"],
            "user": row["user"],
            "kind": row["kind"],
            "active": row["active"],
            "public_key_set": row["public_key"] is not None,
            # The mark of an admin disable (the review of PR 173): the page shows
            # the warning next to the enable button.
            "disabled_by_admin": bool(row["disabled_by_admin"]),
            "error": None,
        }

    async def admin_key_page(self, request: Request) -> Response:
        """The restricted page of one key of another user (the answer 6 of the build
        of step 4 and plan part 4): the name, the user, the kind and the state, and
        the forms of the admin. An admin never sees the labels, the default label or
        the field groups of a key of another user."""
        key_id = request.path_params["key_id"]

        def work(conn, scope):
            self._admin_gate(scope)
            row = self._admin_key_row(conn, scope, key_id)
            if row is None:
                raise not_found("No key with this ID.")
            ctx = self._admin_key_ctx(conn, scope, row)
            ctx["template"] = "admin_key.html"
            return ctx

        return await self.run(request, work)

    def _admin_key_form_error(
        self, request, conn, scope: Scope, key_id: str, exc: StoreError
    ) -> Response:
        """The error of an admin write: the restricted page of the key, when the key
        exists and is not a web key. An unknown ID and the ID of a web key give the
        same answer as a key that does not exist: the plain error page."""
        row = self._admin_key_row(conn, scope, key_id)
        if row is None:
            raise exc
        ctx = self._admin_key_ctx(conn, scope, row)
        ctx["error"] = exc
        return self.render(request, "admin_key.html", status=400, scope=scope, **ctx)

    async def admin_key_disable(self, request: Request) -> Response:
        """Disable a key of another user (plan part 4: for example after a leak).

        The disable marks the key (the review of PR 173, 2026-12-16): the owner
        cannot enable a marked key, and the page of the key tells the owner to
        make a new value or to ask an admin. The admin enable clears the mark.
        """
        key_id = request.path_params["key_id"]

        def work(conn, scope):
            self._write_gate(scope)
            try:
                with conn.transaction():
                    row = self._admin_key_row(conn, scope, key_id)
                    if row is None:
                        raise invalid("No key with this ID.")
                    disable_key(conn, row["name"], str(row["user_id"]), by_admin=True)
                    audit_write(
                        conn,
                        scope.key_id,
                        "disable_key",
                        "update",
                        "key",
                        str(row["id"]),
                        new={
                            "name": row["name"],
                            "user": row["user"],
                            "active": False,
                            "disabled_by_admin": True,
                        },
                    )
            except StoreError as exc:
                return self._admin_key_form_error(request, conn, scope, key_id, exc)
            return RedirectResponse(f"/admin/keys/{key_id}?done=key_disabled", status_code=303)

        return await self.run(request, work)

    async def admin_key_enable(self, request: Request) -> Response:
        """Enable a disabled key of another user (the review of PR 173,
        2026-12-16). This changes the answer "no admin enable" of the plan: an
        admin can enable each disabled key, also without a new value, because a
        key can be disabled for other reasons than a leak. The enable clears the
        mark of an admin disable, and it holds the limit of agent keys."""
        key_id = request.path_params["key_id"]

        def work(conn, scope):
            self._write_gate(scope)
            try:
                with conn.transaction():
                    row = self._admin_key_row(conn, scope, key_id)
                    if row is None:
                        raise invalid("No key with this ID.")
                    enable_key(conn, row["name"], str(row["user_id"]), by_admin=True)
                    audit_write(
                        conn,
                        scope.key_id,
                        "enable_key",
                        "update",
                        "key",
                        str(row["id"]),
                        new={
                            "name": row["name"],
                            "user": row["user"],
                            "active": True,
                            "disabled_by_admin": False,
                        },
                    )
            except StoreError as exc:
                return self._admin_key_form_error(request, conn, scope, key_id, exc)
            return RedirectResponse(f"/admin/keys/{key_id}?done=key_enabled", status_code=303)

        return await self.run(request, work)

    async def admin_key_kind(self, request: Request) -> Response:
        """Set the kind of a key of another user (the answer 4 of the build of step 4:
        the kind stays with an admin of the install)."""
        key_id = request.path_params["key_id"]
        form = request.state.form
        kind = str(form.get("kind") or "").strip()

        def work(conn, scope):
            self._write_gate(scope)
            try:
                with conn.transaction():
                    row = self._admin_key_row(conn, scope, key_id)
                    if row is None:
                        raise invalid("No key with this ID.")
                    set_key_kind(conn, row["name"], kind, str(row["user_id"]))
                    audit_write(
                        conn,
                        scope.key_id,
                        "set_key_kind",
                        "update",
                        "key",
                        str(row["id"]),
                        old={"name": row["name"], "kind": row["kind"]},
                        new={"kind": kind},
                    )
            except StoreError as exc:
                return self._admin_key_form_error(request, conn, scope, key_id, exc)
            return RedirectResponse(f"/admin/keys/{key_id}?done=key_kind_set", status_code=303)

        return await self.run(request, work)

    async def admin_key_requester_key(self, request: Request) -> Response:
        """Set or clear the public key of a key of another user (the answer 4 of the
        build of step 4: the requester key stays with an admin of the install). An
        empty value clears the key, as the CLI command does."""
        key_id = request.path_params["key_id"]
        form = request.state.form
        value = str(form.get("public_key") or "").strip() or None

        def work(conn, scope):
            self._write_gate(scope)
            try:
                with conn.transaction():
                    row = self._admin_key_row(conn, scope, key_id)
                    if row is None:
                        raise invalid("No key with this ID.")
                    set_key_requester_key(conn, row["name"], value, str(row["user_id"]))
                    audit_write(
                        conn,
                        scope.key_id,
                        "set_key_requester_key",
                        "update",
                        "key",
                        str(row["id"]),
                        old={"name": row["name"], "public_key": row["public_key"]},
                        new={"public_key": value},
                    )
            except StoreError as exc:
                return self._admin_key_form_error(request, conn, scope, key_id, exc)
            return RedirectResponse(
                f"/admin/keys/{key_id}?done=key_requester_key_set", status_code=303
            )

        return await self.run(request, work)

    async def key_person(self, request: Request) -> Response:
        """Set or clear the person of an own key (the answer 4 of the build of step 4:
        the owner gets the person form, with only the persons the user can see; the
        kind and the requester key stay with an admin of the install)."""
        name = request.path_params["name"]
        form = request.state.form
        value = str(form.get("person_id") or "").strip()
        if value == "keep":
            # The page key cannot see the person of the key: the keep changes nothing,
            # and it writes no audit row.
            return RedirectResponse(f"/keys/{name}?done=key_person_kept", status_code=303)
        person_id = value or None

        def work(conn, scope):
            try:
                # The check of the key comes first (the answer 6 of the build): a
                # key of another user gives the error of an unknown name, also
                # when the person check would give another error.
                user_id = self._key_user(conn, scope, name)
                if person_id is not None:
                    well_formed = True
                    try:
                        uuid.UUID(person_id)
                    except ValueError:
                        well_formed = False  # set_key_person gives the "not an ID" error
                    if well_formed and person_id not in self._visible_people(conn, scope):
                        # The form offers the visible persons only. A forged or
                        # hidden ID gives the one error of set_key_person for a
                        # person that does not exist: the same answer and the
                        # same text, so the page cannot tell a hidden person
                        # from an unknown one (the leak rule of the build).
                        raise invalid(f"No person with the ID '{person_id}'.")
                with conn.transaction():
                    key_id, old, new = set_key_person(conn, name, person_id, user_id)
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
            try:
                # The check of the key comes first (the answer 6 of the build): a
                # key of another user gives the error of an unknown name, also
                # when the label check would give another error.
                user_id = self._key_user(conn, scope, name)
                # The label list holds the labels the user can use (the build of
                # step 4): a label of another user, or a shared label the user
                # lost, gives the same error as an unknown label.
                held = set(self._usable_labels(conn, scope))
                if label not in held:
                    # Same error as an unknown label. The page does not say which labels exist.
                    raise not_found(f"The label '{label}' does not exist.")
                with conn.transaction():
                    grant_labels(conn, name, [label], user_id)
                    row = self._key_row(conn, scope, name)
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
            try:
                # The check of the key comes first (the answer 6 of the build): a
                # key of another user gives the error of an unknown name, also
                # when the label check would give another error.
                user_id = self._key_user(conn, scope, name)
                # The label list holds the labels the user can use (the build of
                # step 4): a label of another user, or a shared label the user
                # lost, gives the same error as an unknown label.
                held = set(self._usable_labels(conn, scope))
                if label not in held:
                    # Same error as an unknown label. The page does not say which labels exist.
                    raise not_found(f"The label '{label}' does not exist.")
                with conn.transaction():
                    before = self._key_row(conn, scope, name)
                    revoke_labels(conn, name, [label], user_id)
                    row = self._key_row(conn, scope, name)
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
            try:
                with conn.transaction():
                    if label:
                        set_default_label(conn, name, label, self._key_user(conn, scope, name))
                        new_value = label
                    else:
                        clear_default_label(conn, name, self._key_user(conn, scope, name))
                        new_value = None
                    row = self._key_row(conn, scope, name)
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

    async def key_options(self, request: Request) -> Response:
        """Change the access and the field groups of an own key (item 4 of the build
        prompt of step 4). An empty fields input keeps the groups of the key, so an
        accidental empty submit does not wipe them; the CLI `keys options --fields`
        can set an empty list."""
        name = request.path_params["name"]
        form = request.state.form
        access = str(form.get("access") or "").strip() or None
        fields_text = str(form.get("fields") or "").strip()
        fields = [x.strip() for x in fields_text.split(",") if x.strip()] or None

        def work(conn, scope):
            try:
                with conn.transaction():
                    key_user = self._key_user(conn, scope, name)
                    before = conn.execute(
                        "SELECT id, access, fields FROM keys WHERE name = %s AND user_id = %s",
                        (name, key_user),
                    ).fetchone()
                    if before is None:
                        raise invalid(f"No key named '{name}'.")
                    set_key_options(conn, name, access, fields, key_user)
                    after = conn.execute(
                        "SELECT access, fields FROM keys WHERE id = %s", (before["id"],)
                    ).fetchone()
                    if after is None:
                        # The row was updated in this transaction: it cannot be gone.
                        raise invalid(f"No key named '{name}'.")
                    audit_write(
                        conn,
                        scope.key_id,
                        "set_key_options",
                        "update",
                        "key",
                        str(before["id"]),
                        old={"name": name, "access": before["access"], "fields": before["fields"]},
                        new={"name": name, "access": after["access"], "fields": after["fields"]},
                    )
            except StoreError as exc:
                return self._key_form_error(request, conn, scope, name, exc)
            return RedirectResponse(f"/keys/{name}?done=key_options_set", status_code=303)

        return await self.run(request, work)

    async def _key_set_active(self, request: Request, active: bool) -> Response:
        name = request.path_params["name"]

        def work(conn, scope):
            # The owner enables and disables the own key. The review of PR 173
            # (2026-12-16) gives the admin an enable too, and the owner cannot
            # enable a key that an admin disabled: the store refuses it (the mark).
            try:
                with conn.transaction():
                    if active:
                        enable_key(conn, name, self._key_user(conn, scope, name))
                    else:
                        disable_key(conn, name, self._key_user(conn, scope, name))
                    row = self._key_row(conn, scope, name)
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

    async def key_rotate(self, request: Request) -> Response:
        """Give an own key a new value (the review of PR 173, 2026-12-16): the
        value of a leaked key must not work again. The store makes a new value and
        replaces the hash; the name, the labels, the default label, the field
        groups, the person and the requester key stay. The form asks the password
        again, as the form that makes a key does (the answer 2 of the build)."""
        name = request.path_params["name"]
        form = request.state.form
        current = str(form.get("password") or "")
        peer = request.client.host if request.client else None
        ip = (
            login.client_ip(
                peer,
                request.headers.get("x-forwarded-for"),
                setting("KENWEAVE_WEB_TRUSTED_PROXY"),
            )
            or ""
        )

        def work(conn, scope):
            try:
                # The check of the key comes first (the answer 6 of the build): a
                # key of another user gives the error of an unknown name.
                user_id = self._key_user(conn, scope, name)
                login.check_session_password(conn, str(scope.user_id), current, ip, login.utc_now())
                with conn.transaction():
                    value = rotate_key(conn, name, user_id)
                    row = self._key_row(conn, scope, name)
                    # The audit row holds no value and no hash (the review of PR 173).
                    audit_write(
                        conn,
                        scope.key_id,
                        "rotate_key",
                        "update",
                        "key",
                        row["id"],
                        new={"name": name},
                    )
            except StoreError as exc:
                return self._key_form_error(request, conn, scope, name, exc)
            ctx = self._keys_ctx(conn, scope)
            ctx["new_key"] = {"name": name, "value": value}
            response = self.render(request, "keys.html", status=200, scope=scope, **ctx)
            # The value shows one time only. The header keeps the browser from caching the page.
            response.headers["Cache-Control"] = "no-store"
            return response

        return await self.run(request, work)

    def _label_rows(self, conn, scope: Scope) -> list[dict]:
        """The labels the key holds, with the kind, the role of the user in a shared
        label, and the count of the visible entities."""
        rows = conn.execute(
            f"WITH {VISIBLE_CTE}"  # noqa: S608 (only constants)
            " SELECT e.id, e.display_name AS name, la.kind, lm.role,"
            " (SELECT count(*) FROM entity_labels el"
            "    JOIN entities x ON x.id = el.entity_id"
            "    WHERE el.label_id = e.id"
            "      AND x.type IN ('person', 'place', 'event', 'project')"
            "      AND x.id IN (SELECT id FROM vis)) AS n"
            " FROM entities e"
            " JOIN label_access la ON la.label_id = e.id"
            " LEFT JOIN label_members lm ON lm.label_id = e.id AND lm.ended_at IS NULL"
            "   AND lm.user_id = %(user_id)s::uuid"
            " WHERE e.type = 'label' AND e.id = ANY(%(labels)s::uuid[])"
            " ORDER BY e.display_name",
            {"labels": list(scope.label_ids), "user_id": scope.user_id},
        ).fetchall()
        return [dict(r) for r in rows]

    async def labels_index(self, request: Request) -> Response:
        def work(conn, scope):
            # The page Labels belongs to every user (the answer 1 of the menus
            # build of 2026-12-16): the rows are bound to the scope, so a member
            # sees the labels of its own web key only. The form "Make a label"
            # stays for an admin of the install with write access (labels.html).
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
                    # The label is a private label of the user of the page
                    # (migration 0030): the page key belongs to that user.
                    label_id = add_label(conn, name, scope.user_id)
                    audit_write(
                        conn,
                        scope.key_id,
                        "add_label",
                        "create",
                        "entity",
                        label_id,
                        new={"name": name},
                    )
                    # The new label goes to the web key of the page in the same
                    # transaction: the hook of keys.add_label grants it (step 2),
                    # so the label shows in the index and in the grant selects at
                    # once. The store writes the audit row of the grant as before.
                    key_row = self._key_row(conn, scope, scope.name)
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
            # The page belongs to every user (the answer 1 of the menus build of
            # 2026-12-16): a label the key does not hold is the same as no label.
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
    hosts: tuple[str, ...] | None = None,
    secret: bytes | None = None,
) -> Starlette:
    # The paid features register their pages through the hook. The gate reads the
    # license of the moment, so the build resets the hook and registers again.
    ee_hook.reset()
    ee_loader.register()
    csrf = security.Csrf(secret)
    # KENWEAVE_WEB_HTTPS (step 2): the session cookie gets Secure, and every
    # answer gets the header Strict-Transport-Security.
    https = setting("KENWEAVE_WEB_HTTPS") == "1"
    # The install has the shared label pages when the ee folder registered the
    # route (the build of 2026-12-16).
    shared_labels = any(r.path == "/labels/shared" for r in ee_hook.web_routes())
    # The install has the users page when the ee folder registered the route
    # (step 7 of the multi-user plan): the gate of kenweave_ee.register holds
    # the route, so a free install shows no item.
    users_page = any(r.path == "/admin/users" for r in ee_hook.web_routes())
    web = WebApp(
        pool,
        csrf,
        https=https,
        admin_writes=setting("KENWEAVE_UI_ADMIN_WRITES", "PEOPLE_UI_ADMIN_WRITES") == "1",
        shared_labels=shared_labels,
        users_page=users_page,
        # The address of the MCP server for the example of the client settings
        # (the build of step 4). Without it the example shows a placeholder.
        mcp_url=setting("KENWEAVE_MCP_URL") or "",
        # The answer 2 of the build of step 6 (2026-12-17): with the setting
        # on, the example shows a second block with Authorization: Bearer.
        mcp_bearer=setting("KENWEAVE_MCP_BEARER") == "1",
        extra_template_dirs=ee_hook.template_dirs(),
    )
    post = security.csrf_protected(csrf)
    # The two anonymous forms (login and one-time link) always check the bootstrap
    # cookie, also when the request holds a session cookie (the bug of 2026-12-16).
    anon = security.csrf_protected(csrf, anonymous=True)

    # A POST of a paid page takes the same CSRF wrapper as a POST of the core: the
    # hook registers its routes before the wrapper exists, so the build wraps them.
    def _with_csrf(route: Route) -> Route:
        if route.methods and "POST" in route.methods:
            return Route(route.path, post(route.endpoint), methods=["POST"])
        return route

    routes = [
        # The login of step 2. The two anonymous forms (login and one-time link)
        # use the bootstrap cookie. Every other form uses the session token.
        Route("/login", web.login_get),
        Route("/login", anon(web.login_post), methods=["POST"]),
        Route("/logout", post(web.logout), methods=["POST"]),
        Route("/password", web.password_page),
        Route("/password", post(web.password_post), methods=["POST"]),
        Route("/link/{token}", web.link_page),
        Route("/link/{token}", anon(web.link_post), methods=["POST"]),
        Route("/", web.index),
        # The paid pages register themselves through the hook; without the feature the
        # hook holds no routes, and a GET of a paid path gives the normal 404.
        *[_with_csrf(r) for r in ee_hook.web_routes()],
        # The feature pages of the paid hints (step 7): the setting
        # paid_features of the page "General" (the table install_settings,
        # migration 0034), with the environment setting KENWEAVE_PAID_FEATURES
        # as the default, hides them, and a GET then gives the plain 404 of an
        # unknown page. The routes register always; the handler reads the
        # setting at each request, so a change works at the next request,
        # without a restart (the answer 3 of the build prompt of step 1).
        Route("/features/users", web.feature_page("users")),
        Route("/features/shared-labels", web.feature_page("shared-labels")),
        Route("/features/audit", web.feature_page("audit")),
        # The help pages (step 1 of the help plan): the list of the guides and
        # one guide. Both are GET routes with no data of the store, and they
        # need a login as the other pages do (the plan, part 3).
        Route("/help", web.help_index),
        Route("/help/{name}", web.help_guide),
        Route("/keys", web.keys_page),
        # The routes of step 4: every user acts on the own keys (the build prompt,
        # the items 1 to 4). The own keys need the session only: no role, no
        # KENWEAVE_UI_ADMIN_WRITES and no write access of the web key (the answer 1).
        Route("/keys", post(web.key_save), methods=["POST"]),
        Route("/keys/{name}", web.key_page),
        Route("/keys/{name}/grant", post(web.key_grant), methods=["POST"]),
        Route("/keys/{name}/revoke", post(web.key_revoke), methods=["POST"]),
        Route("/keys/{name}/default", post(web.key_default_label), methods=["POST"]),
        Route("/keys/{name}/options", post(web.key_options), methods=["POST"]),
        Route("/keys/{name}/person", post(web.key_person), methods=["POST"]),
        Route("/keys/{name}/enable", post(web.key_enable), methods=["POST"]),
        Route("/keys/{name}/disable", post(web.key_disable), methods=["POST"]),
        Route("/keys/{name}/rotate", post(web.key_rotate), methods=["POST"]),
        # The page "General" (step 1 of the help plan): the install settings.
        # The gate is the role admin only; the toggles change the help text and
        # no data (the answers 3 and 5 of the build prompt).
        Route("/admin/general", web.admin_general_page),
        Route("/admin/general", post(web.admin_general_post), methods=["POST"]),
        # The admin routes find a key by its ID (the answer 5 of the build of step 4):
        # a key name is unique for each user only, and each user has a key `web`. An
        # admin of the install disables a key of another user, sets its kind and sets
        # its requester key; the admin never sees its labels (plan part 4).
        Route("/admin/keys", web.admin_keys_page),
        Route("/admin/keys/{key_id}", web.admin_key_page),
        Route("/admin/keys/{key_id}/disable", post(web.admin_key_disable), methods=["POST"]),
        Route("/admin/keys/{key_id}/enable", post(web.admin_key_enable), methods=["POST"]),
        Route("/admin/keys/{key_id}/kind", post(web.admin_key_kind), methods=["POST"]),
        Route(
            "/admin/keys/{key_id}/requester-key",
            post(web.admin_key_requester_key),
            methods=["POST"],
        ),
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
        Route("/notes/{nid}/text", post(web.note_text), methods=["POST"]),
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
            Middleware(
                security.SecurityMiddleware,
                hosts=hosts or security.allowed_hosts(),
                https=https,
            )
        ],
    )
    app.state.web = web
    return app
