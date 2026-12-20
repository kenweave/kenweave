"""Keys and scopes. A scope is what one key can see and do (see docs/scopes.md)."""

import hashlib
from dataclasses import dataclass

import psycopg

from .errors import StoreError

# The optional field groups. The ID and the name are always visible.
FIELD_GROUPS = frozenset(
    {"gender", "birthday", "channels", "address", "properties", "relations", "notes"}
)


@dataclass(frozen=True)
class Scope:
    key_id: str
    name: str
    can_write: bool
    default_label_id: str | None
    label_ids: tuple[str, ...]
    fields: frozenset[str]
    # The role of the user of the key: `member` or `admin` (migration 0030). Only
    # `admin` opens the admin pages. A key of the kind `agent` always gets the role
    # `member`, whatever its user is: an agent key never opens an admin page.
    role: str = "member"
    # The kind of the key: `person` or `agent` (migration 0026). A key of the kind
    # person holds its own key; a key of the kind agent is a bot that acts for a
    # person. The requester check of part 3 reads it.
    kind: str = "agent"
    # The user of the key (migration 0030). The scope of the operator has no user.
    user_id: str | None = None

    def can_see(self, group: str) -> bool:
        return group in self.fields

    def require_field(self, group: str) -> None:
        if group not in self.fields:
            raise StoreError("forbidden_field", f"This key cannot read the field group '{group}'.")

    def require_write(self) -> None:
        if not self.can_write:
            raise StoreError("read_only", "This key has read access only.")


def hash_key(key: str) -> str:
    # The keys are long random strings, so a plain SHA-256 is enough.
    return hashlib.sha256(key.encode()).hexdigest()


def authenticate(conn: psycopg.Connection, key: str | None) -> Scope | None:
    """Return the scope of an active key of an active user. Return None for a missing,
    unknown or inactive key, and for a key of a user that the store refuses (0030)."""
    if not key:
        return None
    row = conn.execute(
        "SELECT k.id, k.name, k.access, coalesce(k.kind, 'agent') AS kind,"
        " k.default_label_id, k.fields, k.user_id, u.role AS user_role,"
        "       coalesce(array_agg(kl.label_id) FILTER (WHERE kl.label_id IS NOT NULL), '{}')"
        "         AS labels"
        " FROM keys k JOIN users u ON u.id = k.user_id"
        " LEFT JOIN key_labels kl ON kl.key_id = k.id"
        # The web key never authenticates an MCP call (step 2): a session acts
        # through it, and no client can send it. The rule lives here as the guard.
        " WHERE k.key_hash = %s AND k.active AND u.active AND NOT k.is_web_key"
        " GROUP BY k.id, u.role",
        (hash_key(key),),
    ).fetchone()
    if row is None:
        return None
    kind = row["kind"]
    # A key of the kind agent always gets the role member, whatever its user is
    # (multi-user plan, part 1): an agent key never opens an admin page.
    role = row["user_role"] if kind == "person" else "member"
    return Scope(
        key_id=str(row["id"]),
        name=row["name"],
        can_write=row["access"] == "write",
        default_label_id=str(row["default_label_id"]) if row["default_label_id"] else None,
        label_ids=tuple(str(x) for x in row["labels"]),
        fields=frozenset(row["fields"]),
        role=role,
        kind=kind,
        user_id=str(row["user_id"]),
    )


# SQL for the entities that a scope can see. Each query that reads data starts with this CTE.
# An entity is visible if it has one of the labels of the key. A note is a special case:
# it is visible only if the key holds one of the labels of the note and the key sees each
# linked entity (docs/scopes.md, "Notes").
VISIBLE_CTE = """
vis AS (
    SELECT e.id FROM entities e
    WHERE e.type <> 'note'
      AND EXISTS (SELECT 1 FROM entity_labels l
                  WHERE l.entity_id = e.id AND l.label_id = ANY(%(labels)s::uuid[]))
    UNION ALL
    SELECT n.id FROM entities n
    WHERE n.type = 'note'
      AND EXISTS (SELECT 1 FROM entity_labels l
                  WHERE l.entity_id = n.id AND l.label_id = ANY(%(labels)s::uuid[]))
      AND NOT EXISTS (
          SELECT 1 FROM note_links nl
          WHERE nl.note_id = n.id
            AND NOT EXISTS (SELECT 1 FROM entity_labels l
                            WHERE l.entity_id = nl.entity_id
                              AND l.label_id = ANY(%(labels)s::uuid[])))
)
"""
