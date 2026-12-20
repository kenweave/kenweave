"""The answers for the calls a model gets wrong (docs/plans/done/tool-errors-plan.md, section 3).

The pinned SDK drops an unknown argument in silence and answers the raw pydantic text for
a value that it refuses. `StoreMCPServer` answers both with the store's text and the code
`invalid_input`. It also adds the not_found hint per tool, so the answer stays the same
for an unknown ID and for an ID outside the scope. The override uses only the public API
of the SDK: the subclass, `call_tool` and `list_tools`.
"""

import json
import re
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, TextContent
from pydantic import ValidationError

from .errors import NOT_A_LABEL_OF_THE_KEY
from .requester import raw_arguments

# One invented constant for every example and every UUID text (plan, section 11).
UUID_EXAMPLE = "01a1eae1-6a4e-7375-9737-db0acc63a7ef"


def _error(code: str, message: str) -> CallToolResult:
    data = {"error": {"code": code, "message": message}}
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(data))],
        structured_content=data,
        is_error=True,
    )


# --- The unknown tool name (plan, section 11, cross-cutting) --------------------------

# A tool under a wrong name gets the sentence for the real tool. The map starts with the
# names from the log of 2026-11-22 and grows only when the log gives a case.
WRONG_TOOL_NAMES = {
    "add_place": "To add or change a place, use set_place.",
    "create_place": "To add or change a place, use set_place.",
    "update_place": "To add or change a place, use set_place.",
    "update_person": "To add or change a person, use set_person.",
    "delete_note": "To delete data, use suggest with the type 'data_correction'.",
}


def unknown_tool_text(name: str, tool_names: list[str]) -> str:
    text = f"There is no tool called '{name}'. "
    if name in WRONG_TOOL_NAMES:
        return text + WRONG_TOOL_NAMES[name]
    return text + "The tools are: " + ", ".join(tool_names) + "."


# --- The unknown argument (plan, section 4) -------------------------------------------

# A wrong name gets the sentence for the right name. The map starts with the one case from
# the log of 2026-11-22 (`name` for `query` in `find_person`). It grows only when the log
# gives a case, and only for the same meaning.
KNOWN_WRONG_NAMES = {
    ("find_person", "name"): "Use 'query' for a name.",
}

# An example call for a tool with a required or a one-of argument (plan, section 11).
EXAMPLE_CALLS = {
    "find_person": {"query": "Dana"},
    "get_person": {"person_id": UUID_EXAMPLE},
    "related": {"person_id": UUID_EXAMPLE, "relation": "parent"},
    "how_related": {"a_id": UUID_EXAMPLE, "b_id": UUID_EXAMPLE},
    "add_relation": {
        "subject_id": UUID_EXAMPLE,
        "predicate": "parent",
        "object_id": UUID_EXAMPLE,
    },
    "add_note": {"text": "Dana is at the shop."},
    "get_place": {"place_id": UUID_EXAMPLE},
    "get_project": {"project_id": UUID_EXAMPLE},
    "add_event": {"name": "Party at the gym"},
    "merge_person": {"keep_id": UUID_EXAMPLE, "merge_id": UUID_EXAMPLE},
    "suggest": {"type": "category", "text": "swimming_school"},
}


def _and_list(values: list[str]) -> str:
    if len(values) == 1:
        return f"'{values[0]}'"
    if len(values) == 2:
        return f"'{values[0]}' and '{values[1]}'"
    return ", ".join(f"'{v}'" for v in values[:-1]) + f" and '{values[-1]}'"


def unknown_argument_text(tool_name: str, parameters: list[str], arguments: dict) -> str:
    unknown = [k for k in arguments if k not in parameters]
    if len(unknown) == 1:
        text = f"Unknown argument '{unknown[0]}'. "
    else:
        text = f"Unknown arguments: {_and_list(unknown)}. "
    if len(parameters) <= 17:
        text += f"This tool accepts: {', '.join(parameters)}. "
    else:
        # The list can hold more than the 20 words of one sentence. Split it in two.
        mid = (len(parameters) + 1) // 2
        text += f"This tool accepts: {', '.join(parameters[:mid])}. "
        text += f"It also accepts: {', '.join(parameters[mid:])}. "
    if len(unknown) == 1:
        sentence = KNOWN_WRONG_NAMES.get((tool_name, unknown[0]))
        if sentence:
            text += sentence + " "
    example = EXAMPLE_CALLS.get(tool_name)
    if example:
        text += f"Example: {json.dumps(example)}."
    return text


# --- The value the SDK refuses (plan, section 5) ---------------------------------------

# The last line of the UUID text, per field (plan, section 11, cross-cutting).
UUID_HINTS = {
    ("find_person", "entity_id"): "Get the ID from find_place or find_event.",
    ("get_person", "person_id"): "Get the ID from find_person.",
    ("related", "person_id"): "Get the ID from find_person.",
    ("how_related", "a_id"): "Get the ID from find_person.",
    ("how_related", "b_id"): "Get the ID from find_person.",
    ("get_place", "place_id"): "Get the ID from find_place.",
    ("get_project", "project_id"): "Get the ID from find_project.",
    ("set_place", "place_id"): "Get the ID from find_place.",
    ("add_relation", "subject_id"): "Get the ID from find_person or find_place.",
    ("add_relation", "object_id"): "Get the ID from find_person or find_place.",
    ("add_relation", "source_id"): "Get the ID from search_notes or find_person.",
    ("add_note", "source_id"): "Get the ID from search_notes or find_person.",
    ("add_note", "linked_ids"): "Get the ID from an earlier answer.",
    ("add_event", "person_id"): "Get the ID from find_person.",
    ("add_event", "place_id"): "Get the ID from find_place.",
    ("find_event", "person_id"): "Get the ID from find_person.",
    ("find_event", "place_id"): "Get the ID from find_place.",
    ("search_notes", "about_id"): "Get the ID from an earlier answer.",
    ("suggest", "linked_ids"): "Get the ID from an earlier answer.",
    ("merge_person", "keep_id"): "Get the ID from find_person.",
    ("merge_person", "merge_id"): "Get the ID from find_person.",
}


def _field_of(location: tuple) -> tuple[str, str | None]:
    """The field name of a pydantic location, and the parent model, if there is one.

    A nested field reads `the 'person_id' of 'related_to'` (plan, section 5).
    """
    names = [str(p) for p in location if isinstance(p, str)]
    if not names:
        return "field", None
    if len(names) == 1:
        return names[0], None
    return names[-1], names[0]


def _kind_word(field: str, parent: str | None) -> str:
    if field == "relation":
        return "relation name"
    if field == "predicate":
        return "predicate name"
    if field == "qualifier":
        return "qualifier"
    if field == "gender":
        return "gender"
    if field == "include":
        return "part name"
    if field == "type":
        return "suggestion type"
    if field == "clear":
        return "field"
    if field == "kind":
        if parent in ("add_names", "remove_names"):
            return "name kind"
        if parent in ("add_channels", "remove_channels"):
            return "channel kind"
    return "value"


def _field_text(field: str, parent: str | None) -> str:
    if parent:
        return f"the '{field}' of '{parent}'"
    return f"'{field}'"


def _range_text(field: str, tool_input_schema: dict) -> str:
    bounds = (tool_input_schema.get("properties") or {}).get(field) or {}
    low = bounds.get("minimum")
    high = bounds.get("maximum")
    if low is not None and high is not None:
        return f"The '{field}' is out of range. Use a number from {low} to {high}."
    return f"The '{field}' is out of range. Use a number."


def invalid_value_text(tool_name: str, tool_input_schema: dict, error: ValidationError) -> str:
    """The store's text for the first error the SDK found in the arguments."""
    item = error.errors()[0]
    etype = item["type"]
    context = item.get("ctx") or {}
    field, parent = _field_of(tuple(item.get("loc") or ()))
    field_name = _field_text(field, parent)
    # A nested field name starts with "the", so the sentence must not add a second "The".
    subject = "The " + field_name.removeprefix("the ")

    if etype == "string_pattern_mismatch":
        if field == "birthday":
            return (
                "The 'birthday' is not a date. Use the form YYYY-MM-DD or --MM-DD, "
                "for example 2026-11-22."
            )
        return (
            f"{subject} is not a UUID. A UUID looks like {UUID_EXAMPLE}. "
            f"{UUID_HINTS.get((tool_name, field), 'Get the ID from an earlier answer.')}"
        )
    if etype in ("literal", "literal_error"):
        expected = context.get("expected")
        if isinstance(expected, str):
            # The pinned pydantic gives the list already as text: "'a', 'b' or 'c'".
            items = re.split(r", | or ", expected.replace("'", ""))
        elif expected:
            items = [str(v) for v in expected]
        else:
            items = []
        head = f"{subject} is not a {_kind_word(field, parent)}."
        if not items:
            return f"{head} Use one of: a value the store knows."
        return f"{head} {_one_of(items)}"
    if etype == "missing":
        give = "the " + field_name.removeprefix("the ")
        text = f"{subject} is missing. Give {give}."
        example = EXAMPLE_CALLS.get(tool_name)
        if example:
            text += f" Example: {json.dumps(example)}."
        return text
    if etype in ("datetime_date_parsing", "date_from_datetime_parsing", "date_parsing"):
        return f"{subject} is not a date. Use the form YYYY-MM-DD, for example 2026-11-22."
    if etype == "int_parsing":
        return f"{subject} is not a number. Use a number."
    if etype in ("less_than", "less_than_equal", "greater_than", "greater_than_equal"):
        return _range_text(field, tool_input_schema)
    if etype == "string_too_short":
        return f"{subject} is empty. Give a value."
    if etype == "string_too_long":
        return f"{subject} is too long. Use a shorter value."
    return f"{subject} is not correct. Check the argument."


def _or_list(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " or " + items[-1]


def _one_of(items: list[str]) -> str:
    """'Use one of: a, b or c.' A long list goes into two sentences, so each sentence keeps
    at most 20 words (the same split as the category list of set_place)."""
    if len(items) <= 12:
        return f"Use one of: {_or_list(items)}."
    half = (len(items) + 1) // 2
    return f"Use one of: {', '.join(items[:half])}. Or: {_or_list(items[half:])}."


# --- The not_found hint (plan, section 8) ----------------------------------------------

# The hint depends only on the tool, never on the reason. So it is the same text for an
# unknown ID and for an ID outside the scope, and it cannot leak.
NOT_FOUND_HINTS = {
    "find_person": "Check the ID. Get the ID from find_person, find_place or find_event.",
    "get_person": "Check the ID. Get the ID from find_person.",
    "related": "Check the ID. Get the ID from find_person.",
    "how_related": "Check the ID. Get the ID from find_person.",
    "merge_person": "Check the ID. Get the ID from find_person.",
    "get_place": "Check the ID. Get the ID from find_place.",
    "set_place": "Check the ID. Get the ID from find_place.",
    "get_project": "Check the ID. Get the ID from find_project.",
    "add_relation": "Check the ID. Get the ID from find_person or find_place.",
    "find_event": "Check the ID. Get the ID from find_person or find_place.",
    "add_note": "Check the ID. Get the ID from an earlier answer.",
    "search_notes": "Check the ID. Get the ID from an earlier answer.",
    "suggest": "Check the ID. Get the ID from an earlier answer.",
    "vocabulary_list": "Check the code. Get the codes with vocabulary_list without a scheme.",
}


def _with_not_found_hint(tool_name: str, result: CallToolResult) -> CallToolResult:
    structured = getattr(result, "structured_content", None)
    if not isinstance(structured, dict):
        return result
    error = structured.get("error")
    if not isinstance(error, dict) or error.get("code") != "not_found":
        return result
    hint = NOT_FOUND_HINTS.get(tool_name)
    if not hint:
        return result
    message = str(error.get("message", ""))
    # A label name is no ID, so "Check the ID" would point the model the wrong way.
    if message.endswith(hint) or NOT_A_LABEL_OF_THE_KEY in message:
        return result
    return _error("not_found", message + " " + hint)


# --- The override of the public call_tool ----------------------------------------------


def _strip_titles(node: Any) -> None:
    """Drop the `title` keys that pydantic adds to every field of a schema.

    The title repeats the field name (the tool surface pass of 2026-11-24, B3), so the
    wire format carries it not. The store keeps the models as they are and strips the
    keys from the schemas it answers with.
    """
    if isinstance(node, dict):
        node.pop("title", None)
        for value in node.values():
            _strip_titles(value)
    elif isinstance(node, list):
        for value in node:
            _strip_titles(value)


class StoreMCPServer(MCPServer):
    """The store's server. It answers the wrong calls with text a model can fix."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    async def list_tools(self):
        tools = await super().list_tools()
        for tool in tools:
            for schema in (tool.input_schema, getattr(tool, "output_schema", None)):
                if schema:
                    _strip_titles(schema)
        return tools

    async def call_tool(self, name: str, arguments: dict, context=None) -> CallToolResult:
        tools = {t.name: t for t in await self.list_tools()}
        tool = tools.get(name)
        if tool is None:
            return _error("invalid_input", unknown_tool_text(name, list(tools)))

        parameters = list((tool.input_schema.get("properties") or {}).keys())
        unknown = [k for k in arguments if k not in parameters]
        if unknown:
            return _error("invalid_input", unknown_argument_text(name, parameters, arguments))

        # The raw arguments of the wire (part 3 of the key-kind plan): the tool path
        # reads them for the proof check, so the store signs over the same text the
        # plugin of the bot signs over.
        token = raw_arguments.set(arguments)
        try:
            result = await super().call_tool(name, arguments, context)
        except ToolError as exc:
            cause = exc.__cause__
            if isinstance(cause, ValidationError):
                return _error("invalid_input", invalid_value_text(name, tool.input_schema, cause))
            raise
        finally:
            raw_arguments.reset(token)
        return _with_not_found_hint(name, result)
