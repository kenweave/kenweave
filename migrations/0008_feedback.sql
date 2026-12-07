-- The feedback flow: a bot sends a suggestion and the admin decides
-- (docs/plans/feedback-plan.md). The table is named `proposals` and `suggestion`
-- is one of its kinds. The pending proposals of phase 1 (`write`, `change`, `share`)
-- reuse this table, the statuses, the visibility rule and the review page
-- (docs/multi-user-design.md).
CREATE TABLE proposals (
    id              uuid PRIMARY KEY DEFAULT uuidv7(),
    kind            text NOT NULL
                    CHECK (kind IN ('suggestion', 'write', 'change', 'share')),
    -- Set exactly when kind = 'suggestion'. A new type comes with a migration,
    -- not with a new tool.
    suggestion_type text
                    CHECK (suggestion_type IS NULL
                         OR suggestion_type IN ('category', 'missing_tool',
                                                'data_correction',
                                                'unclear_description')),
    -- The short text, at most 1000 characters. For a category suggestion the text
    -- is the word itself. The bot writes it, so a page escapes it and an agent
    -- that reads it treats it as data, not as instructions.
    text            text NOT NULL
                    CHECK (length(btrim(text)) > 0 AND length(text) <= 1000),
    -- The write that a `write`, `change` or `share` proposal applies on accept.
    -- Empty for a suggestion.
    payload         jsonb NOT NULL DEFAULT '{}'::jsonb,
    -- The label of the row. A row with no link is visible only to a key that
    -- holds this label (the note rule). A key with write access has a default
    -- label, so the column is not null.
    label_id        uuid NOT NULL REFERENCES entities (id),
    created_by      uuid NOT NULL REFERENCES keys (id),
    created_at      timestamptz NOT NULL DEFAULT now(),
    status          text NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open', 'accepted', 'declined', 'closed')),
    resolved_by     uuid REFERENCES keys (id),
    resolved_at     timestamptz,
    -- The type is a part of the suggestion, and the kind is a part of the rest.
    CHECK ((kind = 'suggestion') = (suggestion_type IS NOT NULL))
);
CREATE INDEX proposals_status_idx ON proposals (status);
CREATE INDEX proposals_created_at_idx ON proposals (created_at DESC);
CREATE INDEX proposals_kind_idx ON proposals (kind);

-- The entities that a proposal names. The same pattern as note_links: a proposal
-- with a link that the key cannot see is invisible to the key.
CREATE TABLE proposal_links (
    proposal_id uuid NOT NULL REFERENCES proposals (id) ON DELETE CASCADE,
    entity_id   uuid NOT NULL REFERENCES entities (id) ON DELETE CASCADE,
    PRIMARY KEY (proposal_id, entity_id)
);
CREATE INDEX proposal_links_entity_idx ON proposal_links (entity_id);

-- The audit log records a proposal (target type 'proposal'). The target_id of a
-- row is the proposal ID.
ALTER TABLE audit_log DROP CONSTRAINT audit_log_target_type_check;
ALTER TABLE audit_log ADD CONSTRAINT audit_log_target_type_check
    CHECK (target_type IN ('entity', 'relation', 'category', 'proposal'));
