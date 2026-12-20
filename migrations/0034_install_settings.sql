-- Migration 0034: the install settings of the page "General" (step 1 of the help
-- plan, docs/plans/user-help-plan.md).
--
-- Each setting is one row: the name from the fixed list of the code
-- (src/kenweave/install_settings.py) and the value "on" or "off". The CHECK on the
-- name mirrors that list, as the migrations 0016 and 0022 do for the audit
-- columns; a later setting widens the list and the CHECK in one change. The
-- value has no CHECK: the domain of a value belongs to each setting, and the
-- code checks it.
--
-- No row holds a default: the code holds the defaults, and a row exists only
-- after someone changed the setting. That keeps "no value in install_settings"
-- true for an install that never touched the page, so the old environment
-- switch KENWEAVE_HIDE_PAID_HINTS keeps its fallback for one release (the
-- answer 4 of the build prompt of step 1). The id of the row is the target of
-- the audit row of a change (the build prompt, point 1).
CREATE TABLE install_settings (
    id         uuid PRIMARY KEY DEFAULT uuidv7(),
    name       text NOT NULL UNIQUE
               CHECK (name IN ('page_card', 'paid_features')),
    value      text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- The audit row of a settings change: the target type joins the list, as the
-- migrations 0016 and 0022 do for the new targets. The target_id is the row id
-- of install_settings; the name of the setting goes into the values, as the
-- other rows hold the name of their target.
ALTER TABLE audit_log DROP CONSTRAINT audit_log_target_type_check;
ALTER TABLE audit_log ADD CONSTRAINT audit_log_target_type_check
    CHECK (target_type IN ('entity', 'relation', 'category', 'proposal',
                           'vocab_scheme', 'vocab_term', 'key', 'install_setting'));