-- The audit log only grows. Each row keeps the ID of the note that gave the fact, also after
-- the note is deleted (delete_note, 2026-11-18). A foreign key would force an update of the
-- old rows. target_id has no foreign key for the same reason. The delete row of the note
-- keeps a full copy of it, so an old note_id still leads to the text.
ALTER TABLE audit_log DROP CONSTRAINT audit_log_note_id_fkey;
