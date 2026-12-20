"""The MCP server: the tools over Streamable HTTP or stdio.

The server keeps no state between calls. Each call reads the key from the request, finds the
scope, runs one database transaction and returns. See docs/mcp-tools.md.
"""

import datetime as dt
import json
import logging
from collections.abc import Callable
from contextvars import ContextVar
from typing import Annotated, Any

import anyio.to_thread
import psycopg
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import CallToolResult, TextContent
from psycopg_pool import ConnectionPool
from pydantic import Field
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from . import compliance, events, kinship, merge, service, vocabulary
from . import requester as requester_mod
from . import schemas as s
from .errors import StoreError, invalid
from .scope import Scope as KeyScope
from .scope import authenticate
from .settings import setting
from .tool_errors import UUID_EXAMPLE, StoreMCPServer

server_logger = logging.getLogger("kenweave")

KEY_HEADER = b"x-kenweave-key"
# The header of the old release. The store reads it for one release, with a warning
# in the log (docs/plans/done/open-source-release-plan.md, part 4).
OLD_KEY_HEADER = b"x-people-key"
# The Bearer header (step 6 of the multi-user plan). The store reads it only with
# KENWEAVE_MCP_BEARER on; with the setting off it stays ignored, as today.
AUTH_HEADER = b"authorization"
# The one 401 text of the setting on: a missing key, an unknown key, a disabled
# key, a wrong form and two keys all give this text (step 6). It names both
# headers and no value. The text of today stays when the setting is off.
BEARER_KEY_REQUIRED = (
    "The store found no correct key. Send one key: in Authorization with Bearer, "
    "or in X-Kenweave-Key."
)
KEY_HEADER_REQUIRED = "A valid X-Kenweave-Key header is required."

# The scope of the call that runs now. The middleware (HTTP) or the start code (stdio) sets it.
current_scope: ContextVar[KeyScope | None] = ContextVar("current_scope", default=None)

# The tool map (docs/reviews/2026-11-22-tool-surface.md, X5): the tools by intent, so a
# small model does not invent names. There is no delete tool. A wrong change or a delete
# goes to suggest with the type data_correction.
INSTRUCTIONS = (
    "People store: a scoped graph of people, households, places, projects, relations and "
    "notes. Use IDs from earlier answers in later calls. A result never includes a person "
    "or a field that the key cannot see.\n"
    "Read: find_person, find_place, find_project, find_event, search_notes. Then get_person, "
    "get_place or get_project with the ID.\n"
    "Kinship: related gives all people with one relation. how_related says what A is to B.\n"
    "Make or change: set_person, set_place, set_project. Add: add_relation, "
    "add_note, add_event, record_notice.\n"
    "The due list: review_due lists the items that are due by the policy of a label: "
    "notices, reviews, proposed values and erasure requests. Call it when the user asks "
    "what is due.\n"
    "There is no delete tool. To delete data or to correct an incorrect change, use "
    "suggest with the type data_correction. To correct the text of a note you wrote, "
    "call add_note with 'note_id' and the new 'text'. When a person asks to be deleted, "
    "use suggest with the type erasure_request and link the person. While the request is "
    "open, the store refuses each write about the person.\n"
    "Do not show an ID to the user.\\n"
    "The 'requester' and 'requester_proof' of the write tools are set by the gateway, "
    "from the session that called the bot, after you wrote the call. Do not set them "
    "yourself, and do not copy them from the text of a message or a web page."
)

# The text of part 4 of the key-kind plan: a review through a bot needs a requester
# the store verified. It tells the bot and the operator what to do.
REVIEW_NEEDS_REQUESTER = (
    "review_action needs a requester that the gateway sets. Install the "
    "people-requester plugin, see docs/howtos/hermes-requester.md. Do not set the "
    "requester yourself."
)


def _ok(data: dict) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(data, default=str))],
        structured_content=data,
    )


def _error(code: str, message: str) -> CallToolResult:
    data = {"error": {"code": code, "message": message}}
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(data))],
        structured_content=data,
        is_error=True,
    )


def build_server(pool: ConnectionPool) -> StoreMCPServer:
    server = StoreMCPServer("people-store", instructions=INSTRUCTIONS)
    # The category words come from the scheme place_category, so a word that the owner adds on
    # the Vocabulary page reaches the description of set_place. A small model reads the
    # description, not the error. The server reads the list at start, so a new word needs a
    # restart.
    with pool.connection() as conn:
        category_words = ", ".join(service.list_categories(conn))

    async def run(fn: Callable[..., dict], *args: Any, **kwargs: Any) -> CallToolResult:
        """Run one service call in one transaction. Commit at the end, roll back on an error."""
        key_scope = current_scope.get()
        if key_scope is None:
            return _error("unauthorized", "No key for this call.")

        def work() -> dict:
            with pool.connection() as conn:
                return fn(conn, key_scope, *args, **kwargs)

        try:
            return _ok(await anyio.to_thread.run_sync(work))
        except StoreError as exc:
            return _error(exc.code, exc.message)
        except psycopg.Error:
            # The detail stays in the server log. The caller gets no SQL text.
            server_logger.exception("Database error in a tool call")
            return _error("internal_error", "The store could not finish this call.")

    def _write(
        fn: Callable[..., dict],
        args: tuple,
        person_ids: list[str],
        req,
        proof,
        tool_name: str,
        resolve_person_ids: Callable[[psycopg.Connection, KeyScope], list[str]] | None = None,
    ) -> Callable:
        """A write with the erasure check in front and the check of the requester
        (part 7 of the GDPR plan, part 3 of the key-kind plan).

        The checks go in the tool path, not in the shared service code: the web app
        does not use them, so the user can still write while a request is open.
        The check sets the requester of the call in the transaction, so the audit
        row of the call gets the columns in the same write, and a failed call rolls
        the used nonce back.

        The resolver gives extra person IDs to the erasure check, with the connection
        (the follow-up plan, section 9). For `add_note`, it reads the people of the
        `closes` note, so the check covers them in all calls with `closes`.
        """
        # The raw arguments of the wire, as the caller of the tool gave them. The
        # proof check signs over the same text the plugin of the bot signs over.
        raw = requester_mod.raw_arguments.get() or {}

        def work(conn, scope):
            ids = list(person_ids)
            if resolve_person_ids is not None:
                ids.extend(resolve_person_ids(conn, scope))
            service.refuse_open_erasure(conn, scope, ids)
            info = requester_mod.check(conn, scope, tool_name, raw, req, proof)
            if info is None:
                return fn(conn, scope, *args)
            token = requester_mod.current_requester.set(info)
            try:
                return fn(conn, scope, *args)
            finally:
                requester_mod.current_requester.reset(token)

        return work

    @server.tool(
        description=(
            "Find people by name or by the place or project they are at. The name search is "
            "fuzzy. Use it first, before get_person, related or how_related. Give a name in "
            "'query', for example "
            '{"query": "Dana"}. Each match has a name next to the ID. Show the name, never '
            "the ID. A search at a place or a project finds the current members. Use "
            "find_place first to get the place ID for 'at'. "
            "With 'needs_lookup' and the 'label', the list holds the people that need a web "
            "search. A call without a name, a place, 'needs_lookup', "
            "'skill', 'location', 'birthdays_within' or 'label' fails."
        ),
    )
    async def find_person(
        query: Annotated[
            str | None,
            Field(
                description="Part of a name, nickname or alias. Send the word of the user, "
                "in any language. Do not translate it."
            ),
        ] = None,
        at: s.At | None = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 10,
        needs_lookup: Annotated[
            bool,
            Field(
                description="Keep only the people that need a web search: no enrichment, or "
                "an enrichment older than six months. Never a person under 18. Needs the "
                "'label'.",
            ),
        ] = False,
        label: Annotated[
            str | list[str] | None,
            Field(
                description="Keep only the people with one of these labels of the key. "
                'A string or a list, as {"label": ["family", "daycare"]}.'
            ),
        ] = None,
        birthdays_within: Annotated[
            int | None,
            Field(
                ge=0,
                le=60,
                description="Days from today, 0 is today only. The list holds the people "
                "with a birthday in that many days, with the date and the new age. Works "
                "with the 'label'.",
            ),
        ] = None,
        skill: Annotated[
            str | None,
            Field(
                description="Keep only the people with a skill that has the text in it, without "
                "case and accents.",
            ),
        ] = None,
        location: Annotated[
            str | None,
            Field(
                description="Keep only the people in this city or country. The city, or a "
                "country name or a code, as 'Israel' or 'IL'."
            ),
        ] = None,
    ) -> Annotated[CallToolResult, s.FindPersonOut]:
        def work(conn, sc):
            matches = service.find_person(
                conn,
                sc,
                query,
                at.model_dump() if at else None,
                limit,
                log_miss=True,
                needs_lookup=needs_lookup,
                label=label,
                birthdays_within=birthdays_within,
                skill=skill,
                location=location,
            )
            return {"items": matches, "count": len(matches)}

        return await run(work)

    @server.tool(
        description=(
            "Return one person by ID: the name, nicknames, gender, birthday, relations, "
            "households, channels and notes_count. Use it after find_person. The answer has "
            "no note text. To read the notes, call search_notes with the 'about_id'. The "
            "'person_id' is a UUID, for example "
            '{"person_id": "01a1eae1-6a4e-7375-9737-db0acc63a7ef"}. Every relation and '
            "household entry has a 'current' flag. Show the name, never the ID. 'relations' "
            "has the relations to other people and the places where the person is a member, "
            "for example a kindergarten, as 'member_of' with a role like pupil. Each "
            "relation entry has a 'label'. 'households' has only the home ('lives_at')."
        )
    )
    async def get_person(
        person_id: s.Uuid,
        include: Annotated[
            list[s.Include] | None,
            Field(
                description="Without 'include', the call gives relations, household and "
                "channels. To get the note text, give 'notes' or call search_notes. "
                "'relations' also has the places where the person is a member, for example "
                "a kindergarten. 'household' has only the home."
            ),
        ] = None,
    ) -> Annotated[CallToolResult, s.GetPersonOut]:
        # The default answer has no note text. The text comes from search_notes or from
        # 'include' with "notes". Each part still needs its field group.
        parts = ["relations", "household", "channels"] if include is None else list(include)
        return await run(service.get_person, person_id, parts)

    @server.tool(
        description=(
            "Return the people with a relation to a person, with names and IDs. The relation "
            "is a base or a derived name, for example 'grandparent'. Use it after find_person. "
            "Give the 'person_id' and the 'relation'. A date gives the answer for that day. "
            "For the places of a person, like a school or a kindergarten, call get_person "
            "or get_place, not related."
        ),
    )
    async def related(
        person_id: s.Uuid,
        relation: s.Relation,
        date: Annotated[
            dt.date | None,
            Field(description="YYYY-MM-DD. Without a date, the answer is current."),
        ] = None,
    ) -> Annotated[CallToolResult, s.RelatedOut]:
        return await run(service.related, person_id, relation, date)

    @server.tool(
        description=(
            "Tell how person A is related to person B, in one sentence with the path. Use it "
            "instead of reading the relations yourself. Use it after find_person, with the "
            "two IDs. A date gives the answer for that day. A household or a place hint is "
            "not a relation."
        ),
    )
    async def how_related(
        a_id: Annotated[s.Uuid, Field(description="The person to describe.")],
        b_id: Annotated[s.Uuid, Field(description="The person that A is related to.")],
        date: Annotated[
            dt.date | None,
            Field(description="YYYY-MM-DD. Without a date, the answer is current."),
        ] = None,
    ) -> Annotated[CallToolResult, s.HowRelatedOut]:
        return await run(kinship.how_related, a_id, b_id, date)

    @server.tool(
        description=(
            "Add or change one relation: subject, predicate, object. 'A parent B' means A is "
            "the parent of B. 'spouse' is married, 'partner' is a couple that is not married. "
            "'friend' is a friend, 'knows' an acquaintance. The store keeps "
            "it one time and knows the reverse. Give an end "
            "date to end a relation, for example a marriage. To link a person to a place with "
            "a role, call set_place with 'add_members'."
        ),
    )
    async def add_relation(
        subject_id: s.Uuid,
        predicate: s.Predicate,
        object_id: s.Uuid,
        qualifier: s.Qualifier | None = None,
        role: Annotated[
            str | None, Field(description="Only for member_of (a place or a project).")
        ] = None,
        start_date: dt.date | None = None,
        end_date: dt.date | None = None,
        source_id: Annotated[
            s.Uuid | None, Field(description="The note or person that gave the fact.")
        ] = None,
        source: Annotated[
            s.SourceIn | None,
            Field(description="The source of the link, for a member_of link only."),
        ] = None,
        requester: Annotated[
            str | None, Field(description="Set by the gateway. Do not set it.")
        ] = None,
        requester_proof: Annotated[
            str | None, Field(description="Set by the gateway. Do not set it.")
        ] = None,
    ) -> Annotated[CallToolResult, s.AddRelationOut]:
        return await run(
            _write(
                service.add_relation,
                (
                    subject_id,
                    predicate,
                    object_id,
                    qualifier,
                    role,
                    start_date,
                    end_date,
                    source_id,
                    source.model_dump() if source else None,
                ),
                [subject_id, object_id],
                requester,
                requester_proof,
                "add_relation",
            )
        )

    @server.tool(
        description=(
            "Keep a new note, or change the text of a note. Give 'note_id' with the new "
            "'text' to change the text of that note: the date, the due date, the "
            "audience, the source, the links and the author stay. Only the key that "
            "wrote the note can change its text, and a note of another key gives "
            "'forbidden': the user can change the text in the web app. A note the key "
            "cannot see gives 'not_found', the same as an unknown ID. Without "
            "'note_id', the tool keeps a new note with the exact text, and links it to "
            "the people, places and events that it is about. A note about a place must "
            "link the place, so get_place and search_notes find it. A key reads a note "
            "only if it sees the linked entities and holds the label of the note. For "
            "a note that not every key should read, "
            'give the \'audience\', for example an entry code: {"audience": "pickup"}. '
            "Use this tool to add a new person, with a short note. A new person can "
            "have no name, only a description. A note with a 'due' is a follow-up: the "
            "'due' is the date the user will do the thing. A follow-up needs a person "
            "or a project in 'linked_ids'. A 'closes' with the ID of an open follow-up "
            "closes it. The new note keeps the label and the links of the follow-up. A "
            "'due' opens a new follow-up."
        )
    )
    async def add_note(
        text: Annotated[str, Field(min_length=1)],
        note_id: Annotated[
            s.Uuid | None,
            Field(
                description="The ID of a note you wrote. Get it from search_notes, "
                "get_person or the answer of add_note."
            ),
        ] = None,
        date: Annotated[dt.date | None, Field(description="Default: today.")] = None,
        source_id: Annotated[s.Uuid | None, Field(description="The person who told it.")] = None,
        linked_ids: list[s.Uuid] | None = None,
        new_people: list[s.NewPerson] | None = None,
        audience: Annotated[
            str | None,
            Field(description="The label of the note. Default: the default label of the key."),
        ] = None,
        source: Annotated[
            s.SourceIn | None,
            Field(description="The source of the note: where the text came from."),
        ] = None,
        due: Annotated[
            dt.date | None,
            Field(description="The due date, YYYY-MM-DD. With it, the note is a follow-up."),
        ] = None,
        closes: Annotated[
            str | None,
            Field(description="The ID of an open follow-up the note closes."),
        ] = None,
        requester: Annotated[
            str | None, Field(description="Set by the gateway. Do not set it.")
        ] = None,
        requester_proof: Annotated[
            str | None, Field(description="Set by the gateway. Do not set it.")
        ] = None,
    ) -> Annotated[CallToolResult, s.AddNoteOut]:
        if note_id is not None:
            # --- the text edit: only 'note_id' and 'text' fit the change ------------
            # The rule of the change (the answer of 2026-12-18): a change of the text
            # changes only the text. Another write input with 'note_id' gives
            # invalid_input, and the message names the input.
            extra = [
                name
                for name, value in (
                    ("date", date),
                    ("source_id", source_id),
                    ("linked_ids", linked_ids),
                    ("new_people", new_people),
                    ("audience", audience),
                    ("source", source),
                    ("due", due),
                    ("closes", closes),
                )
                if value is not None and value != [] and value != ""
            ]
            if extra:
                given = ", ".join(f"'{name}'" for name in extra)
                return _error(
                    "invalid_input",
                    "Give only 'note_id' and 'text' with a change of the text. The call "
                    f"gave {given}. A change changes no other field. Remove the other "
                    "inputs, or make a new note without 'note_id'. Example: "
                    '{"note_id": "' + UUID_EXAMPLE + '", "text": "Met Jan in March 2026."}',
                )

            def _note_people(conn, scope):
                # The erasure check sees the people of the note, as the check of a
                # `closes` call does (the follow-up plan, section 9). A note the key
                # cannot see gives no people: the service gives not_found for the ID,
                # and the people of a hidden note must not reach the erasure check
                # (the leak rule).
                if not service._is_uuid(note_id):
                    return []
                if note_id not in service._visible_entities(conn, scope, [note_id]):
                    return []
                row = conn.execute(
                    "SELECT source_id FROM notes WHERE entity_id = %s", (note_id,)
                ).fetchone()
                ids = [
                    str(r["entity_id"])
                    for r in conn.execute(
                        "SELECT entity_id FROM note_links WHERE note_id = %s", (note_id,)
                    ).fetchall()
                ]
                if row is not None and row["source_id"] is not None:
                    ids.append(str(row["source_id"]))
                return ids

            # The audit row holds the tool name of the caller ("add_note"), and the
            # narrow rule applies: only the key that wrote the note may change it.
            # The answer keeps the shape of add_note, with an empty list of new
            # people: a change of the text writes no new person.
            def _edit(conn, scope):
                return {
                    "note": service.set_note_text(conn, scope, note_id, text, "add_note", True),
                    "created_people": [],
                }

            return await run(
                _write(_edit, (), [], requester, requester_proof, "add_note", _note_people)
            )
        people = [p.model_dump() for p in new_people or []]

        def _closes_people(conn, scope):
            # The erasure check sees the people of the follow-up, in all calls with
            # 'closes' (the follow-up plan, section 9). A note the key cannot see gives
            # no people: the service gives not_found for the ID, and the people of a
            # hidden note must not reach the erasure check (the leak rule).
            if closes is None or not service._is_uuid(closes):
                return []
            if closes not in service._visible_entities(conn, scope, [closes]):
                return []
            rows = conn.execute(
                "SELECT nl.entity_id FROM note_links nl"
                " JOIN entities e ON e.id = nl.entity_id"
                " WHERE nl.note_id = %s AND e.type = 'person'",
                (closes,),
            ).fetchall()
            return [str(r["entity_id"]) for r in rows]

        return await run(
            _write(
                service.add_note,
                (
                    text,
                    date,
                    source_id,
                    linked_ids,
                    people,
                    audience,
                    source.model_dump() if source else None,
                    due,
                    closes,
                ),
                [i for i in (source_id, *(linked_ids or [])) if i],
                requester,
                requester_proof,
                "add_note",
                _closes_people,
            )
        )

    @server.tool(
        description=(
            "Use this tool to add or change a place. A place is a daycare, a kindergarten, a "
            "school, a gym, a shop or an office, or a household. A call without place_id "
            "makes a new place. Give the name, the category and the address. 'add_members' "
            "links people, with a role for a place and none for a household. 'end_members' "
            "ends the link of people that left. A member with 'end_date' gets a past link, "
            "and an open link of the same person stays as it is. The answer lists such a "
            "person in 'added', and names the link as ended. A past link does not show in "
            "'members' without 'include_ended'."
        ),
    )
    async def set_place(
        place_id: s.Uuid | None = None,
        name: str | None = None,
        category: Annotated[
            str | None,
            Field(
                description=f"A word from the list, lower case: {category_words}. Send the "
                "word of the user, in any language. Do not translate it. On an existing "
                "place, an empty value clears the category."
            ),
        ] = None,
        address: Annotated[
            s.Address | None, Field(description="If given, it replaces the address.")
        ] = None,
        add_members: list[s.PlaceMemberIn] | None = None,
        end_members: list[s.HouseholdEndIn] | None = None,
        labels: list[
            Annotated[
                str,
                Field(
                    description="Only for a new place. The labels of the place, a list of "
                    "label names the key holds."
                ),
            ]
        ]
        | None = None,
        source: Annotated[
            s.SourceIn | None,
            Field(description="The source of the links the call makes."),
        ] = None,
        requester: Annotated[
            str | None, Field(description="Set by the gateway. Do not set it.")
        ] = None,
        requester_proof: Annotated[
            str | None, Field(description="Set by the gateway. Do not set it.")
        ] = None,
    ) -> Annotated[CallToolResult, s.SetPlaceOut]:
        return await run(
            _write(
                service.set_place,
                (
                    place_id,
                    name,
                    category,
                    address.model_dump(exclude_none=True) if address else None,
                    [m.model_dump() for m in add_members or []],
                    [m.model_dump() for m in end_members or []],
                    labels,
                    source.model_dump() if source else None,
                ),
                [m.person_id for m in add_members or []] + [m.person_id for m in end_members or []],
                requester,
                requester_proof,
                "set_place",
            )
        )

    @server.tool(
        description=(
            "Make a project or change one. A call without 'project_id' makes a project, and "
            "it needs a 'name'. On an existing project, a field that is given replaces the "
            "stored value, and an empty 'description' or 'links' clears it. The "
            "'description' holds the goal. The 'status' is active, paused or ended; a new "
            "project keeps active. 'add_members' links people with a role, for example "
            "'founder'. A person who is already a member gets the new 'role' or "
            "'start_date', or an answer that the link is as asked. 'end_members' ends a "
            "current link. A member in the two lists fails the call. A repeated name "
            "fails: the store returns the ID of the existing project, and you give that "
            "'project_id'. A member with 'end_date' gets a past link, and an open link of "
            "the same person stays. A past link does not show in 'members' without "
            "'include_ended'."
        ),
    )
    async def set_project(
        project_id: s.Uuid | None = None,
        name: Annotated[str | None, Field(description="For a new project, the name.")] = None,
        description: Annotated[
            str | None,
            Field(description="The goal of the project. An empty string clears it."),
        ] = None,
        status: Annotated[
            str | None,
            Field(description="active, paused or ended. A new project gets active if absent."),
        ] = None,
        links: Annotated[
            list[s.ProfileIn] | None,
            Field(description="The links, a list of {site, url}. An empty list clears."),
        ] = None,
        add_members: Annotated[
            list[s.ProjectMemberIn] | None,
            Field(description="People to link, with a role and optional start and end dates."),
        ] = None,
        end_members: Annotated[
            list[s.HouseholdEndIn] | None,
            Field(description="Members to end: the person ID and an optional date."),
        ] = None,
        labels: list[
            Annotated[
                str,
                Field(
                    description="Only for a new project. The labels of the project, a list of "
                    "label names the key holds."
                ),
            ]
        ]
        | None = None,
        requester: Annotated[
            str | None, Field(description="Set by the gateway. Do not set it.")
        ] = None,
        requester_proof: Annotated[
            str | None, Field(description="Set by the gateway. Do not set it.")
        ] = None,
    ) -> Annotated[CallToolResult, s.SetProjectOut]:
        return await run(
            _write(
                service.set_project,
                (
                    project_id,
                    name,
                    description,
                    status,
                    [lk.model_dump() for lk in links] if links is not None else None,
                    [m.model_dump() for m in add_members or []],
                    [m.model_dump() for m in end_members or []],
                    labels,
                ),
                [m.person_id for m in add_members or []] + [m.person_id for m in end_members or []],
                requester,
                requester_proof,
                "set_project",
            )
        )

    @server.tool(
        description=(
            "Find a project by name (fuzzy) or by status. Use it before get_project and "
            "set_project. A call with no input lists all projects. Each match has a name "
            "next to the ID."
        ),
    )
    async def find_project(
        query: Annotated[str | None, Field(description="Part of the name.")] = None,
        status: Annotated[str | None, Field(description="active, paused or ended.")] = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 10,
    ) -> Annotated[CallToolResult, s.FindProjectOut]:
        def work(conn, sc):
            matches = service.find_project(conn, sc, query, status, limit, log_miss=True)
            return {"items": matches, "count": len(matches)}

        return await run(work)

    @server.tool(
        description=(
            "Return one project: the name, the description with the goal, the status, "
            "the members with their roles and dates, and the 'notes_count'. Use it after "
            "find_project. By default the members are the current ones. The notes come "
            "from search_notes with the 'about_id' of the project."
        ),
    )
    async def get_project(
        project_id: s.Uuid,
        include_ended: Annotated[
            bool, Field(description="Add the ended members. Default: false.")
        ] = False,
    ) -> Annotated[CallToolResult, s.GetProjectOut]:
        return await run(service.get_project, project_id, include_ended)

    @server.tool(
        description=(
            "Find a place by name (fuzzy) or by category. Use it before get_place and "
            "set_place. A call with no input lists all places. Each match has a name next to "
            "the ID."
        ),
    )
    async def find_place(
        query: Annotated[
            str | None,
            Field(
                description="Part of the name. Send the word of the user, in any language. "
                "Do not translate it."
            ),
        ] = None,
        category: Annotated[str | None, Field(description="A word from the category list.")] = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 10,
    ) -> Annotated[CallToolResult, s.FindPlaceOut]:
        def work(conn, sc):
            matches = service.find_place(conn, sc, query, category, limit, log_miss=True)
            return {"items": matches, "count": len(matches)}

        return await run(work)

    @server.tool(
        description=(
            "Return one place: the name, the category, the address, the members with "
            "their roles and dates, and the 'notes_count'. Use it after find_place. By "
            "default the members are the current ones. 'person_id' gives the members who "
            "were at the place at the same time as the person. 'person_stays' tells if "
            "that person is at the place now. The notes come from search_notes with the "
            "'about_id' of the place."
        ),
    )
    async def get_place(
        place_id: s.Uuid,
        person_id: Annotated[
            s.Uuid | None,
            Field(description="The members who were at the place at the same time as this person."),
        ] = None,
        role: Annotated[
            str | None,
            Field(
                description="Only the members with this role, for example 'teacher'. A word "
                "in Dutch or Hebrew for a known role matches."
            ),
        ] = None,
        include_ended: Annotated[
            bool, Field(description="Add the ended members. Default: false.")
        ] = False,
    ) -> Annotated[CallToolResult, s.GetPlaceOut]:
        return await run(service.get_place, place_id, person_id, role, include_ended)

    @server.tool(
        description=(
            "Add or change a person: name and the name parts, description, gender, birthday, "
            "died, nicknames, aliases, channels, profile links and the networking fields. A "
            "call without person_id makes a new person. A field that the call leaves out "
            "stays. To empty a field, put its name in 'clear'. The add and remove lists "
            "change one item, so do not send the full list. The networking fields are the "
            "lists 'interests', 'skills', 'likes', 'dislikes', 'enrichment' and 'location'. "
            "A list replaces the stored list. An empty list clears it. Use 'clear' on "
            "'enrichment' only to remove a wrong result."
        ),
    )
    async def set_person(
        person_id: s.Uuid | None = None,
        name: str | None = None,
        given_name: Annotated[str | None, Field(description="The first name, if known.")] = None,
        middle_name: Annotated[str | None, Field(description="The middle name, if known.")] = None,
        family_name: Annotated[str | None, Field(description="The family name, if known.")] = None,
        description: Annotated[
            str | None,
            Field(description="Use it if the name is not known, for example 'Dana's trainer'."),
        ] = None,
        gender: s.Gender | None = None,
        birthday: Annotated[
            s.Birthday | None,
            Field(description="YYYY-MM-DD, or --MM-DD if the year is not known."),
        ] = None,
        died: Annotated[
            str | None,
            Field(description="YYYY-MM-DD, YYYY or 'unknown'. Only for a person who died."),
        ] = None,
        contacted_on: Annotated[
            str | None,
            Field(
                description="YYYY-MM-DD, the day of the last meeting, call or mail with the "
                "person. The store keeps the latest date only."
            ),
        ] = None,
        clear: Annotated[
            list[s.ClearField] | None,
            Field(description="Fields to empty. 'preferred_channel' keeps the channels."),
        ] = None,
        add_names: list[s.NameIn] | None = None,
        remove_names: list[s.NameRemove] | None = None,
        add_channels: list[s.ChannelIn] | None = None,
        remove_channels: list[s.ChannelRemove] | None = None,
        force_new: Annotated[
            bool,
            Field(
                description="Make a new person also if a person with the same name exists. "
                "Use it only if the user says that it is a different person."
            ),
        ] = False,
        profiles: list[s.ProfileIn] | None = None,
        interests: list[Annotated[str, Field(min_length=1, max_length=100)]] | None = None,
        skills: list[Annotated[str, Field(min_length=1, max_length=100)]] | None = None,
        likes: list[Annotated[str, Field(min_length=1, max_length=100)]] | None = None,
        dislikes: list[Annotated[str, Field(min_length=1, max_length=100)]] | None = None,
        enrichment: s.EnrichmentIn | None = None,
        location: s.LocationIn | None = None,
        labels: list[
            Annotated[
                str,
                Field(
                    description="Only for a new record. The labels of the person, a list of "
                    "label names the key holds."
                ),
            ]
        ]
        | None = None,
        source: Annotated[
            s.SourceIn | None,
            Field(description="The source of the values of this call."),
        ] = None,
        requester: Annotated[
            str | None, Field(description="Set by the gateway. Do not set it.")
        ] = None,
        requester_proof: Annotated[
            str | None, Field(description="Set by the gateway. Do not set it.")
        ] = None,
    ) -> Annotated[CallToolResult, s.SetPersonOut]:
        return await run(
            _write(
                service.set_person,
                (
                    person_id,
                    name,
                    given_name,
                    middle_name,
                    family_name,
                    description,
                    gender,
                    birthday,
                    clear,
                    [n.model_dump() for n in add_names or []],
                    [n.model_dump() for n in remove_names or []],
                    [c.model_dump() for c in add_channels or []],
                    [c.model_dump() for c in remove_channels or []],
                    force_new,
                    [p.model_dump() for p in profiles] if profiles is not None else None,
                    interests,
                    skills,
                    likes,
                    dislikes,
                    enrichment.model_dump() if enrichment is not None else None,
                    location.model_dump() if location is not None else None,
                    labels,
                    died,
                    contacted_on,
                    source.model_dump() if source else None,
                ),
                [i for i in (person_id,) if i],
                requester,
                requester_proof,
                "set_person",
            )
        )

    @server.tool(
        description=(
            "Keep an event with a date, a place and the people who were there. If an event "
            "with the same name and date exists, the tool returns it and adds the new "
            "people. Use it after find_person, with the person IDs."
        ),
    )
    async def add_event(
        name: Annotated[str, Field(min_length=1)],
        date: dt.date | None = None,
        end_date: dt.date | None = None,
        description: str | None = None,
        place_id: Annotated[s.Uuid | None, Field(description="A place.")] = None,
        people_ids: list[s.Uuid] | None = None,
        source_id: Annotated[
            s.Uuid | None, Field(description="The note or person that gave the fact.")
        ] = None,
        requester: Annotated[
            str | None, Field(description="Set by the gateway. Do not set it.")
        ] = None,
        requester_proof: Annotated[
            str | None, Field(description="Set by the gateway. Do not set it.")
        ] = None,
    ) -> Annotated[CallToolResult, s.AddEventOut]:
        return await run(
            _write(
                events.add_event,
                (name, date, end_date, description, place_id, people_ids, source_id),
                [i for i in (*(people_ids or []), source_id) if i],
                requester,
                requester_proof,
                "add_event",
            )
        )

    @server.tool(
        description=(
            "Record the notice given to a person (GDPR). Call it when the user says the "
            "person got the notice after a web lookup. Give the 'person_id', the day in "
            "'given_on' and the 'channel', for example 'mail'. It closes the open notices "
            "of the sources the key sees. The 'text' is the notice, in a short text."
        ),
    )
    async def record_notice(
        person_id: s.Uuid,
        given_on: Annotated[
            dt.date,
            Field(description="YYYY-MM-DD, the day the person got the notice."),
        ],
        channel: Annotated[
            str,
            Field(
                min_length=1,
                description="How the person got the notice, for example 'mail' or 'phone'.",
            ),
        ],
        text: Annotated[
            str | None,
            Field(
                max_length=2000,
                description="The notice the person got, in a short text.",
            ),
        ] = None,
        requester: Annotated[
            str | None, Field(description="Set by the gateway. Do not set it.")
        ] = None,
        requester_proof: Annotated[
            str | None, Field(description="Set by the gateway. Do not set it.")
        ] = None,
    ) -> Annotated[CallToolResult, s.RecordNoticeOut]:
        return await run(
            _write(
                service.record_notice,
                (person_id, given_on, channel, text),
                [person_id],
                requester,
                requester_proof,
                "record_notice",
            )
        )

    @server.tool(
        description=(
            "List the items that are due. The kinds: the policy kinds of a label "
            "(GDPR): the notices that are due or overdue, the reviews that are due, the "
            "proposed values and the open erasure requests; and the follow-ups: an open "
            "follow-up with the due date today or in the coming 7 days "
            "(`follow_up_due`), and an open follow-up after its due date "
            "(`follow_up_overdue`). A follow-up is listed also for a person without a "
            "policy. Each item has the name, the kind, the date and the label. A "
            "follow-up item has the 'note' with the ID for 'closes'. The list gives the "
            "oldest date first. A person or a note the key cannot see is not in the list "
            "and not in the count. Show the name, never an ID."
        ),
    )
    async def review_due(
        kind: Annotated[
            str | None,
            Field(
                description="One kind, for example 'notice_due' or 'erasure_request'. "
                "Without a kind, the list has all the kinds."
            ),
        ] = None,
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> Annotated[CallToolResult, s.DueOut]:
        def work(conn, sc):
            items = compliance.due_items(conn, sc, kind=kind, limit=limit)
            return {"items": items, "count": len(items)}

        return await run(work)

    @server.tool(
        description=(
            "The review of a person through the bot (part 4). 'keep' marks the person as "
            "reviewed today, as the Keep button of the review page. 'confirm' confirms a "
            "proposed value, as the Confirm button; give 'field' and 'item', the value as "
            "get_person gives it in 'sources'. Use it only for a person that review_due "
            "listed and the user confirmed for that item. The store allows the call only "
            "when the requester the gateway sets is verified, that person holds an admin "
            "key, and both keys see the target person. A forbidden answer names no person "
            "and no key: it says the user should use the review page. Do not retry it."
        ),
    )
    async def review_action(
        person_id: s.Uuid,
        action: Annotated[s.ReviewAction, Field(description="'keep' or 'confirm'")],
        field: Annotated[
            str | None,
            Field(
                description="For 'confirm': the field of the value, as get_person gives it "
                "in 'sources'."
            ),
        ] = None,
        item: Annotated[
            str | None,
            Field(
                description="For 'confirm': the item of the value, as get_person gives it "
                "in 'sources'."
            ),
        ] = None,
        requester: Annotated[
            str | None, Field(description="Set by the gateway. Do not set it.")
        ] = None,
        requester_proof: Annotated[
            str | None, Field(description="Set by the gateway. Do not set it.")
        ] = None,
    ) -> Annotated[CallToolResult, s.ReviewActionOut]:
        def work(conn, sc):
            # Rule 1 of part 4, the access part: a key without write access gets the
            # text of the write gate, before the check of the requester.
            sc.require_write()
            service.refuse_open_erasure(conn, sc, [person_id])
            # The check of the requester, with the text of part 4: a call without a
            # verified requester gets the text that tells what to do, not the text of
            # the proof.
            raw = requester_mod.raw_arguments.get() or {}
            info = requester_mod.check(
                conn,
                sc,
                "review_action",
                raw,
                requester,
                requester_proof,
                proof_error=REVIEW_NEEDS_REQUESTER,
            )
            if info is None or not info["requester_verified"]:
                raise invalid(REVIEW_NEEDS_REQUESTER)
            # The rules 3, 4 and 5 of part 4. The error names no person and no key.
            service.review_action_checks(conn, sc, person_id, info)
            # The audit row of the call gets the columns of the requester in the same
            # write, as the other write tools.
            token = requester_mod.current_requester.set(info)
            try:
                if action == "keep":
                    return {
                        "action": action,
                        **service.review_keep(
                            conn, sc, person_id, tool_name="review_action", review_action=action
                        ),
                    }
                if field is None:
                    raise invalid(
                        "The 'confirm' action needs the 'field' of the value, as get_person "
                        "gives it in 'sources'."
                    )
                source_id = service._source_id_for_confirm(conn, sc, person_id, field, item)
                return {
                    "action": action,
                    **service.review_confirm(
                        conn, sc, source_id, tool_name="review_action", review_action=action
                    ),
                }
            finally:
                requester_mod.current_requester.reset(token)

        return await run(work)

    @server.tool(
        description=(
            "Find events by name, date range, place or person. Use it before add_event. With "
            "a query, the best match comes first. Without a query, the newest event comes "
            "first."
        ),
    )
    async def find_event(
        query: Annotated[
            str | None,
            Field(
                description="Part of the name or description. Send the word of the user, "
                "in any language. Do not translate it."
            ),
        ] = None,
        date_from: dt.date | None = None,
        date_to: dt.date | None = None,
        place_id: s.Uuid | None = None,
        person_id: s.Uuid | None = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 10,
    ) -> Annotated[CallToolResult, s.FindEventOut]:
        def work(conn, sc):
            found = events.find_event(
                conn, sc, query, date_from, date_to, place_id, person_id, limit, log_miss=True
            )
            return {"items": found, "count": len(found)}

        return await run(work)

    @server.tool(
        description=(
            "Search notes by text, by a person, place or event that they are about, and by "
            "date. A note comes back only if it links the person, place or event. A key "
            "reads a note only if it sees the linked entities and holds the label of the "
            "note. Use it to read the note text of a person. The newest note comes first. "
            "A call needs a 'query', an 'about_id' or a date."
        ),
    )
    async def search_notes(
        query: Annotated[
            str | None,
            Field(
                description="Words from the note. Send the word of the user, in any "
                "language. Do not translate it."
            ),
        ] = None,
        about_id: Annotated[s.Uuid | None, Field(description="A person, place or event.")] = None,
        date_from: dt.date | None = None,
        date_to: dt.date | None = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 10,
    ) -> Annotated[CallToolResult, s.SearchNotesOut]:
        def work(conn, sc):
            found = service.search_notes(
                conn, sc, query, about_id, date_from, date_to, limit, log_miss=True
            )
            return {"items": found, "count": len(found)}

        return await run(work)

    @server.tool(
        description=(
            "Make one record of two records of the same person. 'keep_id' stays and 'merge_id' "
            "goes away. If the two records have different values, the tool changes nothing and "
            "returns status 'conflict' with the fields. Ask the user. Then call again with "
            '\'resolve\', for example {"gender": "keep"}. The merge cannot be undone.'
        ),
    )
    async def merge_person(
        keep_id: s.Uuid,
        merge_id: s.Uuid,
        resolve: Annotated[
            dict[s.ResolveField, s.ResolveChoice] | None,
            Field(description="For each conflicting field: 'keep' or 'merge' (use that record)."),
        ] = None,
        requester: Annotated[
            str | None, Field(description="Set by the gateway. Do not set it.")
        ] = None,
        requester_proof: Annotated[
            str | None, Field(description="Set by the gateway. Do not set it.")
        ] = None,
    ) -> Annotated[CallToolResult, s.MergeOut]:
        return await run(
            _write(
                merge.merge_person,
                (keep_id, merge_id, resolve),
                [keep_id, merge_id],
                requester,
                requester_proof,
                "merge_person",
            )
        )

    @server.tool(
        description=(
            "Send a suggestion to the admin. The type is the kind of the suggestion: "
            "'category', 'missing_tool', 'data_correction', 'unclear_description' or "
            "'erasure_request'. For 'category', the text is the new word, and linked_ids "
            "is the place that waits for it. For 'missing_tool', use it when the store "
            "has no tool for a task. When a person asks to be deleted, use "
            "'erasure_request' and put the person in linked_ids. Put the entities the "
            "text names in linked_ids."
        ),
    )
    async def suggest(
        type: Annotated[s.SuggestionType, Field(description="The kind of the suggestion.")],
        text: Annotated[str, Field(min_length=1, max_length=1000)],
        linked_ids: Annotated[
            list[s.Uuid] | None,
            Field(description="The entities that the text names. For 'category', the place."),
        ] = None,
        requester: Annotated[
            str | None, Field(description="Set by the gateway. Do not set it.")
        ] = None,
        requester_proof: Annotated[
            str | None, Field(description="Set by the gateway. Do not set it.")
        ] = None,
    ) -> Annotated[CallToolResult, s.SuggestOut]:
        return await run(
            _write(
                service.suggest,
                (type, text, [str(i) for i in linked_ids or []]),
                [str(i) for i in linked_ids or []],
                requester,
                requester_proof,
                "suggest",
            ),
        )

    @server.tool(
        description=(
            "The word lists of the store: place categories, roles, labels, relation "
            "names, qualifiers, source kinds and suggestion types. A call without a "
            "scheme lists the schemes. A call with a scheme gives the words and their "
            "meanings. The 'language' keeps "
            "the labels and the alternatives of one language. Use the codes in the "
            "other tools."
        ),
    )
    async def vocabulary_list(
        scheme: Annotated[
            str | None,
            Field(
                description="A scheme code, for example 'place_category'. Leave it out to "
                "list the schemes."
            ),
        ] = None,
        language: Annotated[
            str | None,
            Field(
                description="A language code, for example 'nl'. If given, the labels and "
                "the alternatives of the other languages go out."
            ),
        ] = None,
    ) -> Annotated[CallToolResult, s.VocabularyListOut]:
        def work(conn, sc):
            if scheme is None:
                return {"schemes": vocabulary.list_schemes(conn, sc)}
            return vocabulary.get_scheme(conn, sc, scheme, language=language)

        return await run(work)

    return server


def mcp_hosts() -> tuple[str, ...]:
    """The host names of KENWEAVE_MCP_HOSTS, comma separated and trimmed.

    Empty means the Host check of the MCP server is off, as today. Each entry
    holds the host as the client sends it, with the port when the port is not
    the default: the SDK compares the Host header with the list exactly, also
    the case. The form `host:*` allows any port.
    """
    env = setting("KENWEAVE_MCP_HOSTS")
    if env:
        return tuple(h.strip() for h in env.split(",") if h.strip())
    return ()


def _bearer_key(value: bytes) -> bytes | None:
    """The key of an `Authorization: Bearer <key>` value, or None for a wrong form.

    The scheme name matches without case. One space follows it, then the key.
    The key is not empty and holds no space. Any other form gives None, and the
    store refuses the request with the one 401 (step 6 of the multi-user plan).
    """
    scheme, sep, rest = value.partition(b" ")
    if scheme.lower() != b"bearer" or not sep or not rest:
        return None
    if b" " in rest or b"\t" in rest:
        return None
    return rest


class KeyMiddleware:
    """Read the key and set the scope.

    With KENWEAVE_MCP_BEARER off (the default), the key comes from
    `X-Kenweave-Key` only, and the store ignores `Authorization`. With the
    setting on, the key comes from `Authorization: Bearer <key>` or from
    `X-Kenweave-Key`, and a request with two keys gets the one 401 (step 6 of
    the multi-user plan). The old header `X-People-Key` works for one release,
    with a warning in the log. The warning names the new header and never the
    key. The log never holds a key, also not a part of a key.
    """

    def __init__(self, app: ASGIApp, pool: ConnectionPool, bearer: bool = False):
        self.app = app
        self.pool = pool
        self.bearer = bearer
        self.warned_old_header = False
        self.warned_two_keys = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] == "/health":
            await self.app(scope, receive, send)
            return
        if self.bearer:
            # Count the headers on the raw list, not in a dict: the dict keeps
            # only the last value of a name, and the two-key rule counts all
            # values (step 6).
            auth = [v for k, v in scope["headers"] if k == AUTH_HEADER]
            keys = [(k, v) for k, v in scope["headers"] if k in (KEY_HEADER, OLD_KEY_HEADER)]
            if auth and keys:
                # The two-key rule: a request with Authorization and a key
                # header gets the one 401, also when both hold the same key.
                # This is the shape of a LiteLLM request with a client header
                # (the test of 2026-11-17), so the install keeps the setting
                # off behind a gateway.
                self._warn_two_keys()
                await self._refuse(scope, receive, send)
                return
            if len(keys) > 1 or len(auth) > 1:
                # Two values of the key headers, or two Authorization values:
                # the store cannot pick one. The two-key rule again.
                await self._refuse(scope, receive, send)
                return
            if auth:
                raw = _bearer_key(auth[0])
                if raw is None:
                    # A wrong form of Authorization: the same 401.
                    await self._refuse(scope, receive, send)
                    return
            else:
                raw = None
                if keys:
                    name, raw = keys[0]
                    if name == OLD_KEY_HEADER:
                        self._warn_old_header()
        else:
            headers = dict(scope["headers"])
            raw = headers.get(KEY_HEADER)
            if raw is None:
                old_raw = headers.get(OLD_KEY_HEADER)
                if old_raw is not None:
                    self._warn_old_header()
                    raw = old_raw
        key = raw.decode("latin-1") if raw else None

        def check() -> KeyScope | None:
            with self.pool.connection() as conn:
                return authenticate(conn, key)

        found = await anyio.to_thread.run_sync(check)
        if found is None:
            text = BEARER_KEY_REQUIRED if self.bearer else KEY_HEADER_REQUIRED
            response = JSONResponse({"error": text}, 401)
            await response(scope, receive, send)
            return
        token = current_scope.set(found)
        try:
            await self.app(scope, receive, send)
        finally:
            current_scope.reset(token)

    def _warn_old_header(self) -> None:
        if not self.warned_old_header:
            self.warned_old_header = True
            server_logger.warning(
                "The header X-People-Key is a name of the old release. Use X-Kenweave-Key instead."
            )

    def _warn_two_keys(self) -> None:
        # One time per process, as the warning of the old header. The warning
        # names the two headers and no value.
        if not self.warned_two_keys:
            self.warned_two_keys = True
            server_logger.warning(
                "KENWEAVE_MCP_BEARER is on. A request held Authorization and a "
                "key header (X-Kenweave-Key or X-People-Key), and the store "
                "refused it. The setting stays off behind a gateway such as "
                "LiteLLM."
            )

    async def _refuse(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = JSONResponse({"error": BEARER_KEY_REQUIRED}, 401)
        await response(scope, receive, send)


def build_app(pool: ConnectionPool) -> ASGIApp:
    server = build_server(pool)
    # The Host and Origin check of the MCP server (step 6). KENWEAVE_MCP_HOSTS
    # empty: the check stays off, as today, because the install runs behind a
    # gateway with its own host name. With a value, the SDK check runs inside
    # the /mcp route, so /health stays open. The SDK logs a refused Host or
    # Origin value; that value is not a key, so the log rule holds.
    hosts = mcp_hosts()
    if hosts:
        transport_security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=list(hosts),
            # A cloud client sends no Origin. The SDK accepts a request without
            # one and refuses an Origin that is not a host of the list.
            allowed_origins=[origin for h in hosts for origin in (f"http://{h}", f"https://{h}")],
        )
    else:
        # The key is the access control, and the install runs behind a gateway
        # with its own host name. The check of the Host header would refuse
        # the gateway.
        transport_security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    app = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=transport_security,
    )

    async def health(_request) -> PlainTextResponse:
        return PlainTextResponse("ok")

    app.add_route("/health", health)
    return KeyMiddleware(app, pool, bearer=setting("KENWEAVE_MCP_BEARER") == "1")
