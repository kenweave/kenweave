-- Migration 0033: the new value of a key (the review of PR 173, step 4 of the
-- multi-user plan).
--
-- The review of 2026-12-16: the value of a leaked key must not work again. An
-- admin disable marks the key; the owner cannot enable a marked key; a new value
-- (keys rotate) clears the mark and sets the time of the value. An admin enable
-- clears the mark too. It does not change an applied migration.

-- The mark of a disable by an admin of the install (the review of PR 173). A
-- disable by the owner sets no mark, and the owner enables the key again as
-- before. A new value clears the mark, and so does an admin enable.
ALTER TABLE keys ADD COLUMN disabled_by_admin boolean NOT NULL DEFAULT false;

-- The time the store set the value of the key last: at the make of the key or at
-- a new value (keys rotate). The value itself never stays in the store; only its
-- hash does.
ALTER TABLE keys ADD COLUMN value_set_at timestamptz NOT NULL DEFAULT now();