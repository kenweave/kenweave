-- Step 1 of the GDPR plan (docs/plans/gdpr-support-plan.md, part 7): delete and forget
-- a person.
--
-- The flag of a forgotten person: the person keeps the ID and a placeholder name.
-- The flag is a column, not a property, because the forget empties the properties.
-- No key can write to a person with the flag, as the service layer enforces.
ALTER TABLE entities ADD COLUMN forgotten boolean NOT NULL DEFAULT false;
ALTER TABLE entities ADD CONSTRAINT entities_forgotten_check
    CHECK (type = 'person' OR forgotten = false);

-- The audit log only grows (migration 0006): no row is ever deleted. The redact is the
-- one exception to that rule: a forget or a delete blanks the old_values and new_values
-- of the old rows of the person, in the same transaction. The rows stay, so the log
-- still shows that a write happened. The action writes its own audit row with the count
-- of the changed rows and no values. The rule also holds in docs/scopes.md, "The audit log".
ALTER TABLE audit_log DROP CONSTRAINT audit_log_action_check;
ALTER TABLE audit_log ADD CONSTRAINT audit_log_action_check
    CHECK (action IN ('create', 'update', 'merge', 'delete', 'forget', 'redact'));
