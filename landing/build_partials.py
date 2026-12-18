#!/usr/bin/env python3
"""Write the shared partials into every page of the landing site.

The head links, the header and the footer live once, in partials/<name>.html.
Each page marks where a partial goes:

    <!-- partial:header -->
    ...generated, do not edit here...
    <!-- /partial:header -->

Run this script after you edit a partial. It replaces the text between the
markers in each *.html file next to it. The pages stay plain static HTML, so
any web server can serve them, with no server-side includes and no JavaScript
needed to show the header.

The head partial holds the line for the Markdown twin, with the marker
`{{md}}`. The script writes the twin of the page into the marker, and drops
the line from the pages that have no twin.

    python3 build_partials.py          # update the pages
    python3 build_partials.py --check  # exit 1 if a page is out of date

Standard library only.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PARTIALS = ROOT / "partials"

# The pages that have a Markdown twin (the agent-readable landing plan). The head
# partial links to the twin: build_partials.py replaces `{{md}}` with the twin of
# the page it is writing. A page without a twin (styleguide.html) drops the line.
MD_TWIN = {
    "index.html": "index.md",
    "licensing.html": "licensing.md",
    "features.html": "features.md",
    "privacy.html": "privacy.md",
    "contact.html": "contact.md",
}
MD_LINK = '<link rel="alternate" type="text/markdown" href="{{md}}">'

MARKER = re.compile(
    r"(?P<indent>[ \t]*)<!-- partial:(?P<name>[\w-]+) -->\n"
    r".*?"
    r"[ \t]*<!-- /partial:(?P=name) -->",
    re.DOTALL,
)


def render(page: Path) -> str:
    def fill(m: re.Match) -> str:
        name, indent = m["name"], m["indent"]
        source = PARTIALS / f"{name}.html"
        if not source.is_file():
            sys.exit(f"error: no partial {source.relative_to(ROOT)}")
        body = source.read_text(encoding="utf-8").rstrip("\n")
        twin = MD_TWIN.get(page.name)
        if twin:
            body = body.replace(MD_LINK, MD_LINK.replace("{{md}}", twin))
        return f"{indent}<!-- partial:{name} -->\n{body}\n{indent}<!-- /partial:{name} -->"

    out = MARKER.sub(fill, page.read_text(encoding="utf-8"))
    if page.name not in MD_TWIN:
        out = re.sub(r"[ \t]*" + re.escape(MD_LINK) + r"\n", "", out)
    return out


def main() -> int:
    check = "--check" in sys.argv[1:]
    stale = []
    for page in sorted(ROOT.glob("*.html")):
        new = render(page)
        if new != page.read_text(encoding="utf-8"):
            stale.append(page.name)
            if not check:
                page.write_text(new, encoding="utf-8")
    if check and stale:
        print("out of date: " + ", ".join(stale) + ". Run python3 build_partials.py.")
        return 1
    print(("updated: " + ", ".join(stale)) if stale and not check else "all pages up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())
