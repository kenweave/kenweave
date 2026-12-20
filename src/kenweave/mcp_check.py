"""The `kenweave mcp check` command: the check of the install, after the keys are made.

It proves that the store answers a tool call with the keys of `keys.txt`, without
printing a key value. The command reads the key file itself, so the agent that runs
the command never reads the file and never sees a value: only the name of the key
goes to the output. It makes one real tool call per key (the tool `vocabulary_list`,
without arguments) against the running store.

The endpoint: the option `--url`, or the setting KENWEAVE_MCP_URL, or the name
`store` of the store service in the network of the install (a container of the
network, for example the run of this command, reaches the store as `store`), or
the loopback address of this machine (a run on the host). The option and the
setting hold the base URL of the store, and the command takes the endpoint
`/mcp` of it.

The header: the option `--bearer` sends the key as `Authorization: Bearer`,
for an install with the setting KENWEAVE_MCP_BEARER on (step 6 of the
multi-user plan). Without the option the check sends `X-Kenweave-Key`, the
default header of the store.
"""

import asyncio
import logging
import os
import socket
import sys
from pathlib import Path

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError

# The tool of the check: it needs no argument, it reads no person, and it answers
# from the vocabulary of the store. An answer proves that the store takes the key
# and runs a tool.
CHECK_TOOL = "vocabulary_list"

# The client library logs its HTTP requests and the start of the session. The check
# prints one line per key, and nothing else.
logging.getLogger("httpx2").setLevel(logging.WARNING)
logging.getLogger("mcp").setLevel(logging.WARNING)


def _read_keys(path: Path) -> list[tuple[str, str]]:
    """The key lines of keys.txt, without the comment lines. One tuple per line:
    the name and the value. The value is the last word of the line: a key value
    holds no space, and a key name can (for example the web app key "web app")."""
    pairs: list[tuple[str, str]] = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, _, value = line.rpartition(" ")
        name = name.strip()
        if name and value:
            pairs.append((name, value))
    return pairs


def _endpoint(explicit: str | None) -> str:
    if explicit:
        return explicit
    env = os.environ.get("KENWEAVE_MCP_URL")
    if env:
        return env
    # A container of the network of the install resolves the name `store` of the
    # store service. On the host the name does not resolve, and the store listens
    # on the loopback address.
    try:
        socket.getaddrinfo("store", 8000, proto=socket.IPPROTO_TCP)
        return "http://store:8000"
    except socket.gaierror:
        return "http://127.0.0.1:8000"


def _flatten(exc: BaseException) -> list[BaseException]:
    """The exceptions under the exception groups of the client, one list."""
    out: list[BaseException] = []
    for sub in getattr(exc, "exceptions", [exc]):
        if isinstance(sub, BaseException) and getattr(sub, "exceptions", None):
            out.extend(_flatten(sub))
        else:
            out.append(sub)
    return out


def _case_of(exc: BaseException) -> str:
    """The case of the failure, in words. It never holds the text of the error,
    so no key value or the content of a header reaches the output."""
    for sub in _flatten(exc):
        if isinstance(sub, MCPError):
            return "the store refused the key"
    for sub in _flatten(exc):
        if isinstance(sub, (OSError, httpx2.HTTPError)):
            return "the store did not answer"
    return "the call to the store failed"


async def _probe(endpoint: str, key_value: str, bearer: bool = False) -> str | None:
    """None when the store answers the tool call with the key, else the case."""
    headers = {"Authorization": f"Bearer {key_value}"} if bearer else {"X-Kenweave-Key": key_value}
    http = httpx2.AsyncClient(headers=headers)
    try:
        async with Client(
            streamable_http_client(endpoint.rstrip("/") + "/mcp", http_client=http)
        ) as client:
            result = await client.call_tool(CHECK_TOOL, {})
        if result.is_error:
            return "the store answered the tool call with an error"
        return None
    except Exception as exc:  # noqa: BLE001 - the case, not the details
        return _case_of(exc)


def execute(args) -> int:
    folder = Path(args.dir) if args.dir else Path.cwd()
    keys_path = folder / "keys.txt"
    if not keys_path.is_file():
        print(
            f"Error: {keys_path} is missing. Phase 2 of the install writes the file.",
            file=sys.stderr,
        )
        return 1
    pairs = _read_keys(keys_path)
    if not pairs:
        print(
            f"Error: {keys_path} holds no key. Phase 2 of the install writes the keys.",
            file=sys.stderr,
        )
        return 1
    endpoint = _endpoint(args.url)
    if args.bearer:
        print("The check sends the key as Authorization: Bearer.")
    all_ok = True
    for name, value in pairs:
        case = asyncio.run(_probe(endpoint, value, bearer=args.bearer))
        if case is None:
            print(f"The store answered the tool call with the key '{name}'.")
        else:
            all_ok = False
            print(f"The key '{name}': {case}.")
    if not all_ok:
        print(
            "The check needs a key that the store accepts. Look at the logs of the "
            "store, and the key of the config of the client.",
            file=sys.stderr,
        )
        return 1
    print("All the keys of keys.txt work with the store.")
    return 0
