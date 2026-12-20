"""The one hook through which the paid folder ``ee/`` registers its pages and commands.

The core never imports from ``ee/`` (part 3 of the open-source release plan). The
folder ``ee/`` imports the core, and it fills this hook with its web routes, its CLI
group, its dispatch handler, its template folders and its page cards (step 3 of the
help plan). The web app and the CLI read the hook while they are built, and the admin
entry checks the hook for the words of the paid commands.

Without ``ee/`` the hook stays empty, and the store works without the paid features.
The public release of kenweave holds no ``ee/`` folder, so its hook is always empty.
"""

from __future__ import annotations

_routes: list = []
_cli_builders: list = []
_cli_handlers: dict = {}
_groups: set = set()
_template_dirs: list = []
_page_cards: dict = {}


def reset() -> None:
    """Clear the hook. The builders call it before they register, so a build reads
    only the state of this build, and the tests may flip the license between builds."""
    _routes.clear()
    _cli_builders.clear()
    _cli_handlers.clear()
    _groups.clear()
    _template_dirs.clear()
    _page_cards.clear()


def register_extra(
    routes: list,
    cli_builders: list,
    cli_handlers: dict,
    groups: list,
    template_dirs: list,
    page_cards: dict | None = None,
) -> None:
    """The hook itself. ``ee/`` passes its web routes, its CLI parser builders, its CLI
    dispatch handlers by group word, its group words, its template folders and its page
    cards (step 3 of the help plan). The map of the page cards holds the template name
    and the Jinja partial in the template folders of ``ee/``: the core render reads the
    map and includes the partial, as it does for the cards of the core."""
    _routes.extend(routes)
    _cli_builders.extend(cli_builders)
    _cli_handlers.update(cli_handlers)
    _groups.update(groups)
    _template_dirs.extend(template_dirs)
    if page_cards:
        _page_cards.update(page_cards)


def web_routes() -> list:
    return list(_routes)


def cli_builders() -> list:
    return list(_cli_builders)


def cli_handler(group_word: str):
    return _cli_handlers.get(group_word)


def registered_groups() -> set:
    return set(_groups)


def template_dirs() -> list:
    return list(_template_dirs)


def page_cards() -> dict:
    return dict(_page_cards)
