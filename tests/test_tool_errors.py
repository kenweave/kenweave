"""The answers of the tool errors: over the real HTTP server and the MCP client.

Each case of section 12 of the plan (docs/plans/done/tool-errors-plan.md). The client sends the
arguments without a schema check, so the store's answer is what the model reads.
"""

import datetime as dt
import re
from typing import Annotated, Literal

from pydantic import BaseModel, Field, ValidationError

from kenweave.seed import DEV_KEYS
from kenweave.tool_errors import (
    NOT_FOUND_HINTS,
    invalid_value_text,
    unknown_argument_text,
    unknown_tool_text,
)

from .test_http import base_url, client_for, world  # noqa: F401  (module fixtures)


def _ve(model, data) -> ValidationError:
    """The real ValidationError the SDK would raise for `data` against `model`."""
    try:
        model(**data)
    except ValidationError as exc:
        return exc
    raise AssertionError("expected a validation error")


class _Uuid(BaseModel):
    id: Annotated[
        str,
        Field(
            pattern=r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
        ),
    ]


class _Enum(BaseModel):
    relation: Literal["parent", "child", "spouse"]


class _Req(BaseModel):
    id: str


class _Date(BaseModel):
    date: dt.date | None = None


class _Int(BaseModel):
    limit: Annotated[int, Field(ge=1, le=50)] = 10


class _Text(BaseModel):
    text: Annotated[str, Field(min_length=1, max_length=10)] = ""


class _Bool(BaseModel):
    b: bool


def error_message(result) -> str:
    data = result.structured_content
    return data["error"]["message"]


def check_message(message: str) -> None:
    """The form of section 7: at most 20 words per sentence, no semicolon."""
    assert ";" not in message
    for sentence in re.split(r"(?<=[.!?])\s+", message):
        words = len(sentence.split())
        assert words <= 20, f"{words} words: {sentence}"


async def test_unknown_argument_name(base_url):
    """Case 1: find_person with {"name": "Noa"}."""
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        result = await client.call_tool("find_person", {"name": "Noa"})
    assert result.is_error
    message = error_message(result)
    assert result.structured_content["error"]["code"] == "invalid_input"
    assert "'name'" in message
    assert '"query": "Dana"' in message
    check_message(message)


async def test_a_missing_nested_field_names_the_field_and_the_list(base_url, world):  # noqa: F811
    """A field inside a list: the text says "The 'x' of 'y'", with one "The"."""
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        result = await client.call_tool(
            "set_place",
            {"place_id": world.ids["dana"], "end_members": [{"end_date": "2026-10-01"}]},
        )
    message = error_message(result)
    assert message.startswith("The 'person_id' of 'end_members' is missing."), message
    assert "the the" not in message.lower()
    check_message(message)


async def test_no_usable_argument(base_url):
    """Case 2: find_person with no arguments."""
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        result = await client.call_tool("find_person", {})
    assert result.is_error
    message = error_message(result)
    assert "query" in message and "at" in message and "needs_lookup" in message
    assert "label" in message
    assert '"query": "Dana"' in message
    check_message(message)


async def test_unknown_tools(base_url):
    """Case 3: the four invented tool names of the log."""
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        answers = {
            name: await client.call_tool(name, {})
            for name in ("add_place", "create_place", "update_person", "delete_note")
        }
    for name, result in answers.items():
        assert result.is_error
        message = error_message(result)
        assert f"'{name}'" in message
        check_message(message)
    assert "set_place" in error_message(answers["add_place"])
    assert "set_place" in error_message(answers["create_place"])
    assert "set_person" in error_message(answers["update_person"])
    assert "data_correction" in error_message(answers["delete_note"])


async def test_unknown_argument_on_every_tool(base_url):
    """Case 4: an unknown argument on every tool names it and the real parameters."""
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert len(tools) == 22
    for name, tool in tools.items():
        parameters = list(tool.input_schema["properties"])
        async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
            result = await client.call_tool(name, {"bogus_arg": 1})
        assert result.is_error
        message = error_message(result)
        assert "'bogus_arg'" in message
        for parameter in parameters:
            assert parameter in message
        check_message(message)


async def test_bad_values(base_url, world):
    """Case 5: the malformed ID, a bad date and a bad limit."""
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        bad_id = await client.call_tool("get_person", {"person_id": "Noa"})
        bad_date = await client.call_tool("add_event", {"name": "X", "date": "2026-13-99"})
        bad_limit = await client.call_tool("find_person", {"query": "x", "limit": "ten"})
    for result in (bad_id, bad_date, bad_limit):
        assert result.is_error
        message = error_message(result)
        assert "Error executing tool" not in message
        assert "validation error" not in message
        check_message(message)
    # The UUID pattern is out of the schema (v0.21.0, X9): the bad ID gets the
    # not_found answer, the same as an unknown ID.
    assert bad_id.structured_content["error"]["code"] == "not_found"
    assert NOT_FOUND_HINTS["get_person"] in error_message(bad_id)
    assert "YYYY-MM-DD" in error_message(bad_date)
    assert "number" in error_message(bad_limit)


async def test_wrong_enum_without_schema_check(base_url, world):
    """Case 6: a relation the schema refuses, sent by a client without a check."""
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        result = await client.call_tool(
            "related", {"person_id": world.ids["dana"], "relation": "nanny"}
        )
    assert result.is_error
    message = error_message(result)
    assert "'relation'" in message
    assert "parent" in message and "sibling_in_law" in message
    check_message(message)


async def test_not_found_is_the_same_for_both_reasons(base_url, world):
    """Case 7: the same base text and hint for an unknown ID and an ID outside the scope."""
    unknown = "00000000-0000-4000-8000-000000000000"
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        first = await client.call_tool("get_person", {"person_id": unknown})
    async with client_for(base_url, DEV_KEYS["leak"]) as client:
        second = await client.call_tool("get_person", {"person_id": world.ids["dana"]})
    for result in (first, second):
        assert result.is_error
        assert result.structured_content["error"]["code"] == "not_found"
    assert error_message(first) == error_message(second)
    assert error_message(first).startswith("No entity with this ID is visible to this key.")
    assert NOT_FOUND_HINTS["get_person"] in error_message(first)


async def test_right_call_stays_unchanged(base_url, world):
    """Case 9: a right call gets the match, no error."""
    async with client_for(base_url, DEV_KEYS["family-bot"]) as client:
        result = await client.call_tool("find_person", {"query": "Dana"})
    assert not result.is_error
    assert result.structured_content["items"]
    assert world.ids["dana"] in [m["person"]["id"] for m in result.structured_content["items"]]


def test_builder_messages_follow_the_form():
    """Case 8: every message the builders can send follows the form of section 7."""
    tools = list(NOT_FOUND_HINTS)
    for tool in tools:
        check_message(unknown_tool_text("add_place", [tool]))
        check_message(unknown_tool_text("delete_note", [tool]))
        check_message(unknown_tool_text("frobnicate", tools))
        check_message(unknown_argument_text(tool, ["a", "b"], {"x": 1}))
        check_message(f"No entity with this ID is visible to this key. {NOT_FOUND_HINTS[tool]}")
    check_message(invalid_value_text("get_person", {}, _ve(_Uuid, {"id": "Noa"})))
    check_message(invalid_value_text("related", {}, _ve(_Enum, {"relation": "nanny"})))
    for model, data in (
        (_Req, {}),
        (_Date, {"date": "bad"}),
        (_Int, {"limit": "ten"}),
        (_Int, {"limit": 99}),
        (_Text, {"text": ""}),
        (_Text, {"text": "x" * 11}),
        (_Bool, {"b": "banana"}),
    ):
        check_message(invalid_value_text("find_person", {}, _ve(model, data)))
