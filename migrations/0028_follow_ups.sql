-- 0028: the follow-up (docs/plans/follow-ups-plan.md).
-- A follow-up is a note with a due date. A note with a `due_on` is a follow-up, and
-- it needs a person or a project (the check of `add_note`).
--
-- `closed_by` is the ID of the note that closed the follow-up. `NULL` means open.
-- A closed follow-up stays a normal note: it keeps its `due_on`, its text, its
-- audience and its links.

ALTER TABLE notes ADD COLUMN due_on date;

ALTER TABLE notes ADD COLUMN closed_by uuid;

-- A note cannot close itself.
ALTER TABLE notes
    ADD CONSTRAINT notes_closed_by_not_self CHECK (closed_by IS NULL OR closed_by <> entity_id);

-- The closing note can go away (the web delete of a note). The function `delete_note`
-- clears `closed_by` on its own, with an audit row, before the delete, and the rule
-- works as a safety net.
ALTER TABLE notes
    ADD CONSTRAINT notes_closed_by_fkey
    FOREIGN KEY (closed_by) REFERENCES notes (entity_id) ON DELETE SET NULL;

-- The due list reads only the open follow-ups.
CREATE INDEX notes_open_follow_up_idx ON notes (due_on) WHERE closed_by IS NULL;
