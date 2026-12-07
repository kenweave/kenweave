-- The kind of a key (docs/plans/key-kind-requester-plan.md, part 1): `person` or `agent`.
-- The kind says who uses the key: a person holds their own key, and an agent (a bot)
-- acts for a person. The role and the kind are separate fields.
ALTER TABLE keys ADD COLUMN kind text NOT NULL DEFAULT 'agent'
    CHECK (kind IN ('person', 'agent'));

-- The existing keys: the key of the owner holds the kind person, and each other key
-- the kind agent. The update comes before the check below, so the row of a key with
-- the role admin never fails the check.
UPDATE keys SET kind = 'person' WHERE role = 'admin';

-- The person of a key (the plan, part 2): the person who holds the key, for a key of
-- the kind person. The owner, the person for whom the bot acts by default, for a key
-- of the kind agent. Optional: a key can hold no person.
ALTER TABLE keys ADD COLUMN person_id uuid REFERENCES entities (id);

-- The safety rule of the plan, in the database too: a key of the kind agent can never
-- hold the role admin. The code refuses the change first, with a message that says
-- what to do.
ALTER TABLE keys ADD CONSTRAINT keys_agent_never_admin CHECK (kind = 'person' OR role <> 'admin');
