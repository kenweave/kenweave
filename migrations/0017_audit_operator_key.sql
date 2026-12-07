-- The `channels fix` command writes an audit row for each person it changes. The
-- operator runs the command with a plain database connection and has no key, so the
-- key_id of an operator row is NULL. The rows of keys and the web app keep their key.
ALTER TABLE audit_log ALTER COLUMN key_id DROP NOT NULL;
