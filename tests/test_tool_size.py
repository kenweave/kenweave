"""The size of the tool list: the goal of section 5 of the tool-surface plan.

The test builds the tool list from the code with the pinned SDK, on the seeded
database, and serializes the answer to the wire format of `tools/list`. The
list depends only on the code and the seeded words of the scheme
`place_category` (section 2 of the plan).
"""

import asyncio
import json

import pytest

from kenweave.db import make_pool
from kenweave.server import build_server

# The goal of section 5 of the plan, in bytes.
# The GDPR step 2 (the source of a fact) raised it from 62 to 66 KB: the optional `source`
# input of set_person, set_place, add_note and add_relation, and the `sources` list of
# get_person, add 3,461 bytes to the list (62,158 to 65,619).
# The GDPR step 3 (the policy, the notices and the last contact) adds the `record_notice`
# tool and the `contacted_on` input of set_person, 1,925 bytes more (65,619 to 67,544).
# The GDPR step 4 (the due list and the review page) adds the `review_due` tool, 1,726
# bytes more (67,544 to 69,270), and raises the goal from 66 to 68 KB, rounded up to the
# next KB.
# The key-kind step (parts 3 and 4) adds the `requester` and `requester_proof` inputs on
# the ten write tools and the new `review_action` tool, 5,078 bytes more (69,270 to
# 74,348), and raises the goal from 68 to 73 KB, rounded up to the next KB.
# The follow-up plan adds the `due` and `closes` inputs of add_note, the note field of
# the items of review_due, the due field of the note and the follow_ups field of
# get_person, get_project and search_notes, 3,445 bytes more (74,348 to 77,793), and
# raises the goal from 73 to 77 KB, rounded up to the next KB.
# The text edit of a note (the open question of 2026-12-18, option C) adds the
# `note_id` input of add_note, the edit rules in its description and the source kinds
# of the vocabulary_list description, 649 bytes more (78,845 to 79,494), and raises the
# goal from 77 to 78 KB, rounded up to the next KB.
WHOLE_LIMIT = 78 * 1024
# Raised from 29 to 32 KB in the GDPR step 2: the same inputs add 2,847 bytes to the
# descriptions and inputs (29,492 to 32,339). The earlier raise (28 to 29 KB, v0.23.0)
# was the skill and location filters of find_person and the skills and location fields of
# set_person.
# Raised from 32 to 33 KB in the GDPR step 3: the description of the `record_notice` tool
# and the `contacted_on` input of set_person add 1,025 bytes (32,339 to 33,364).
# Raised from 33 to 34 KB in the GDPR step 4: the description and the `kind` input of
# `review_due` add 815 bytes to the descriptions and inputs (33,364 to 34,179), rounded
# up to the next KB.
# Raised from 34 to 38 KB in the key-kind step: the same inputs add 3,887 bytes to the
# descriptions and inputs (34,179 to 38,066), rounded up to the next KB.
# Raised from 38 to 39 KB in the follow-up plan: the descriptions of add_note and
# review_due and the new inputs add 939 bytes (38,066 to 39,005), rounded up to the next
# KB.
# Raised from 39 to 40 KB in the text edit of a note: the description of add_note, the
# new `note_id` input and the vocabulary_list description add 649 bytes (39,517 to
# 40,166), rounded up to the next KB.
DESC_AND_INPUT_LIMIT = 40 * 1024
# The 89-byte pattern that every ID field had before v0.21.0 (X9).
UUID_PATTERN = "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"

# The six search and list tools, and the name under which their hit holds the
# entity. `search_notes` holds the note flat, as the note is the entity.
LIST_TOOLS = {
    "find_person": "person",
    "find_place": "place",
    "find_project": "project",
    "related": "person",
    "find_event": "event",
    "search_notes": None,
}


@pytest.fixture(scope="module")
def wire(world):
    pool = make_pool(world.conninfo)
    try:
        tools = asyncio.run(build_server(pool).list_tools())
    finally:
        pool.close()
    return {t.name: t.model_dump(by_alias=True, exclude_none=True) for t in tools}


def _walk(node, key):
    if isinstance(node, dict):
        for k, v in node.items():
            if k == key:
                yield v
            yield from _walk(v, key)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v, key)


def test_the_goal_size_of_the_list(wire):
    tools = list(wire.values())
    assert len(tools) == 22
    whole = len(json.dumps(tools))
    assert whole <= WHOLE_LIMIT, f"{whole} bytes, the goal is {WHOLE_LIMIT}"
    desc_and_input = sum(
        len(t["description"]) + len(json.dumps(t.get("inputSchema", {}))) for t in tools
    )
    assert desc_and_input <= DESC_AND_INPUT_LIMIT, (
        f"{desc_and_input} bytes, the goal is {DESC_AND_INPUT_LIMIT}"
    )


def test_no_title_key_in_any_schema(wire):
    for name, t in wire.items():
        for part in ("inputSchema", "outputSchema"):
            n = sum(1 for _ in _walk(t.get(part) or {}, "title"))
            assert n == 0, f"{name}: {n} title keys in the {part}"


def test_no_uuid_pattern_in_any_input_schema(wire):
    for name, t in wire.items():
        for pattern in _walk(t.get("inputSchema") or {}, "pattern"):
            assert pattern != UUID_PATTERN, f"{name}: the UUID pattern is back"


def test_the_list_tools_answer_with_items(wire):
    for name, type_name in LIST_TOOLS.items():
        props = wire[name]["outputSchema"]["properties"]
        assert "items" in props and "count" in props, name
        # The old list names are out (X1).
        assert not set(props) & {"matches", "results", "events", "notes"}, name
        if type_name is None:
            continue
        item = props["items"]["items"]["$ref"].rsplit("/", 1)[-1]
        defn = wire[name]["outputSchema"]["$defs"][item]
        assert type_name in defn["properties"], f"{name}: no {type_name} in {item}"
        assert type_name in defn.get("required", []), f"{name}: {type_name} not required"


def test_the_get_and_set_answers_keep_members(wire):
    for name in ("get_place", "set_place", "get_project", "set_project"):
        props = wire[name]["outputSchema"]["properties"]
        assert "members" in props, name


def test_vocabulary_list_keeps_schemes_and_terms(wire):
    props = wire["vocabulary_list"]["outputSchema"]["properties"]
    assert "schemes" in props and "terms" in props
