"""Start the server: `kenweave --transport http|stdio`."""

import argparse
import logging
import os
import sys

import psycopg
import uvicorn

from . import admin_cli, ee_loader, licensing, seed
from .admin_cli import is_admin_command
from .db import database_conninfo, make_pool
from .errors import StoreError
from .migrate import migrate
from .scope import authenticate
from .server import build_app, build_server, current_scope, mcp_hosts
from .settings import setting
from .web.app import build_ui_app


def main() -> None:
    # The paid features register their pages and commands through the hook, and the
    # license is checked at start (part 3 of the open-source release plan). The check
    # needs no network. The log holds the plan and the end date, never the token.
    # stdout is the protocol channel in stdio mode, so all logs go to stderr.
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    ee_loader.register()
    licensing.startup_check()
    if len(sys.argv) > 1 and is_admin_command(sys.argv[1]):
        sys.exit(admin_cli.run(sys.argv[1:]))
    parser = argparse.ArgumentParser(prog="kenweave")
    parser.add_argument("--transport", choices=["http", "stdio", "ui"], default="http")
    # The web app has a login (step 2 of the multi-user plan). It listens on the
    # loopback address unless the operator says otherwise. The container sets
    # --host 0.0.0.0 and the compose file publishes the port on 127.0.0.1 only.
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()

    # The start refusal of step 6 (the answer 1 of 2026-12-17): a store that a
    # cloud bot reaches needs the Host check. The check runs for the http
    # transport only and before the database connect, so the start fails fast:
    # stdio has no headers, and the ui process is not reachable by a cloud bot.
    if args.transport == "http" and setting("KENWEAVE_MCP_BEARER") == "1" and not mcp_hosts():
        sys.exit(
            "Error: KENWEAVE_MCP_BEARER is on and KENWEAVE_MCP_HOSTS is empty. "
            "A store for a cloud bot must hold the Host check. Set "
            "KENWEAVE_MCP_HOSTS to the host names of the install."
        )

    try:
        with psycopg.connect(database_conninfo()) as conn:
            migrate(conn)
    except StoreError as exc:
        sys.exit(f"Error: {exc.message}")
    if setting("KENWEAVE_SEED", "PEOPLE_SEED") == "1":
        seed.main()

    pool = make_pool()
    if args.transport == "ui":
        # KENWEAVE_UI_KEY goes (step 2): the web app uses the login. A value at
        # start gets one warning that the setting does nothing now.
        if os.environ.get("KENWEAVE_UI_KEY") or os.environ.get("PEOPLE_UI_KEY"):
            logging.getLogger("kenweave").warning(
                "KENWEAVE_UI_KEY does nothing now. The web app uses the login."
                " Remove the line from .env.secrets."
            )
        uvicorn.run(
            build_ui_app(pool),
            host=args.host or "127.0.0.1",
            port=args.port or 8090,
            log_level="info",
        )
        return
    if args.transport == "http":
        uvicorn.run(
            build_app(pool),
            host=args.host or "0.0.0.0",  # noqa: S104 (the container needs it)
            port=args.port or 8000,
            log_level="info",
        )
        return

    # stdio has no headers. The key comes from the environment, once, at start.
    with pool.connection() as conn:
        scope = authenticate(conn, setting("KENWEAVE_KEY", "PEOPLE_KEY"))
    if scope is None:
        sys.exit("KENWEAVE_KEY is missing or not a valid key.")
    current_scope.set(scope)
    build_server(pool).run("stdio")


if __name__ == "__main__":
    main()
