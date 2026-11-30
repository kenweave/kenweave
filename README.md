# Kenweave

**The scoped people graph for AI agents. Private by default, one fact once, different rights per bot.**

Kenweave is a headless, highly secure relationship graph and data vault designed specifically for AI agents. By communicating over the Model Context Protocol (MCP), Kenweave provides your agents with a unified, deduplicated memory of people, places, and households—all strictly fenced by per-agent API scopes.

General agent memory systems treat people as generic text chunks, forcing duplicate data and hallucinated relationships. Kenweave solves this by dynamically calculating derived kinship and time-bound overlaps, ensuring your bots only know exactly what they are authorized to know.

## 🛡️ Core Capabilities

* **Strict Per-Agent Scopes:** Permissions are mapped to the bot via API keys, not the human user. Safely run a travel bot, a family bot, and a work bot from the exact same database, each with entirely different field-level read/write access.
* **The "Leak Rule":** Absolute privacy by default. Derived relationship paths, contextual hints, or database queries will never expose a hidden person or entity to an unauthorized bot key.
* **One Fact Once:** Data is never duplicated. The graph inherently understands reverse relationships (if A is a parent to B, B is a child to A) and calculates derived family ties recursively to maintain absolute truth across all connected agents.
* **Audiences for Items:** Specific notes or access codes can be tagged with targeted audiences (e.g., `pickup`), ensuring only authorized agents at the exact right time can retrieve them.
* **Local-First Architecture:** Operates completely stateless over MCP, capable of running air-gapped on private servers with zero cloud dependency.

## 🏗️ Architecture & Tech Stack

Kenweave is built for maximum reliability and agent compatibility, avoiding heavy abstractions that confuse AI coding assistants.

* **API & Backend:** Python / Flask
* **Database:** PostgreSQL (with robust recursive CTEs for relationship mapping)
* **Data Validation:** Pydantic & Raw SQL (No heavy ORMs)
* **Admin Interface:** Server-side rendered HTML tailored with Tailwind CSS
* **Integration:** Model Context Protocol (MCP) native

## 🚀 Getting Started

*(Placeholder for installation instructions once the scaffolding is complete)*

```bash
# Clone the repository
git clone [https://github.com/kenweave/kenweave.git](https://github.com/kenweave/kenweave.git)
cd kenweave

# Setup the virtual environment
python -m venv venv
source venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Start the MCP server and Flask admin panel
python app.py
