-- Step 1: the admin pages write audit rows that name a key by name. The target type 'key'
-- joins the list. As the earlier changes do, the check widens instead of replacing.
ALTER TABLE audit_log DROP CONSTRAINT audit_log_target_type_check;
ALTER TABLE audit_log ADD CONSTRAINT audit_log_target_type_check
    CHECK (target_type IN ('entity', 'relation', 'category', 'proposal',
                           'vocab_scheme', 'vocab_term', 'key'));
