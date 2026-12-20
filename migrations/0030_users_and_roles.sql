-- Users and roles (docs/plans/multi-user-plan.md, part 1). A user is a human who owns
-- keys and holds a role: `admin` or `member`. The role moves from the key to the user.
-- The column keys.role stays until a later migration drops it, and the code stops
-- reading it. The password hash stays empty in this step: the login of step 2 fills it.

CREATE TABLE users (
    id            uuid PRIMARY KEY DEFAULT uuidv7(),
    -- The login name is lower case and unique. The code makes it lower case.
    login_name    text NOT NULL UNIQUE CHECK (login_name = lower(login_name)),
    -- The full name is optional: the user of the backfill takes the person of the key,
    -- or no name at all.
    full_name     text,
    role          text NOT NULL DEFAULT 'member' CHECK (role IN ('admin', 'member')),
    -- The optional person record of the user.
    person_id     uuid REFERENCES entities (id),
    active        boolean NOT NULL DEFAULT true,
    -- Step 2 fills this. No code reads or writes it in this step.
    password_hash text,
    created_at    timestamptz NOT NULL DEFAULT now()
);

-- The kind and the owner of a label (docs/plans/multi-user-plan.md, part 2). A private
-- label has one owner user. The check allows both kinds; this step makes only private
-- labels. The owner stays nullable: a shared label of step 3 has members, not one owner.
CREATE TABLE label_access (
    label_id uuid PRIMARY KEY REFERENCES entities (id) ON DELETE CASCADE,
    kind     text NOT NULL CHECK (kind IN ('private', 'shared')),
    owner_id uuid REFERENCES users (id),
    CHECK (kind <> 'private' OR owner_id IS NOT NULL)
);
CREATE INDEX label_access_owner_idx ON label_access (owner_id);

-- Each key belongs to one user. The column stays nullable for the backfill below, and
-- the store sets NOT NULL after it links every key.
ALTER TABLE keys ADD COLUMN user_id uuid REFERENCES users (id);

-- The backfill makes one user from the key of the kind `person` with the role `admin`.
-- The oldest such key gives the user: the login is the key name in lower case, the
-- person of the key becomes the person of the user, and the user has no password.
INSERT INTO users (login_name, full_name, role, person_id)
SELECT lower(k.name), coalesce(p.display_name, k.name), 'admin', k.person_id
FROM keys k
LEFT JOIN entities p ON p.id = k.person_id
WHERE k.kind = 'person' AND k.role = 'admin'
ORDER BY k.created_at, k.id
LIMIT 1;

-- Keys exist but no key of the kind person holds the role admin: the user `owner`.
-- A store without keys gets no user. The first user made later (users add or init)
-- adopts each label without a label_access row, as a private label (the code).
INSERT INTO users (login_name, role)
SELECT 'owner', 'admin'
WHERE EXISTS (SELECT 1 FROM keys)
  AND NOT EXISTS (SELECT 1 FROM keys WHERE kind = 'person' AND role = 'admin');

-- Each key of the kind person with the role member gets its own user with the
-- role member. The old link of every key to the admin user would escalate such a
-- key: the scope takes the role of the user, so the member key would open the
-- admin pages and pass check 4 of the review. The login is the key name in lower
-- case, and the person of the key becomes the person of the user. The block
-- checks each login against the users of the backfill above and against the
-- earlier keys of this block. When a row holds the login, the block adds the
-- smallest free number: -2, -3, and so on. The block links each of these keys to
-- its own user in the same step.
DO $$
DECLARE
    r record;
    new_user uuid;
    login text;
    n int;
BEGIN
    FOR r IN
        SELECT lower(k.name) AS base,
               coalesce(p.display_name, k.name) AS full_name,
               k.person_id,
               k.id AS key_id
        FROM keys k
        LEFT JOIN entities p ON p.id = k.person_id
        WHERE k.kind = 'person' AND k.role = 'member'
        ORDER BY k.created_at, k.id
    LOOP
        login := r.base;
        n := 2;
        WHILE EXISTS (SELECT 1 FROM users WHERE login_name = login) LOOP
            login := r.base || '-' || n;
            n := n + 1;
        END LOOP;
        INSERT INTO users (login_name, full_name, role, person_id)
        VALUES (login, r.full_name, 'member', r.person_id)
        RETURNING id INTO new_user;
        UPDATE keys SET user_id = new_user WHERE id = r.key_id;
    END LOOP;
END
$$;

-- Every key that has no user yet links to the admin user: the keys of the kind
-- agent and the person admin keys. The scope caps a key of the kind agent at
-- member, whatever the role of the user is.
UPDATE keys k
SET user_id = (SELECT id FROM users WHERE role = 'admin' ORDER BY created_at, id LIMIT 1)
WHERE k.user_id IS NULL;

ALTER TABLE keys ALTER COLUMN user_id SET NOT NULL;

-- The key name is unique for each user, not for the whole install. A global unique
-- name tells user B that user A has a key with that name.
ALTER TABLE keys DROP CONSTRAINT keys_name_key;
CREATE UNIQUE INDEX keys_user_name_idx ON keys (user_id, name);

-- The role lives on the user now. The code stops reading keys.role; a later migration
-- drops the column. The backfill sets every role to member, so the constraint
-- keys_agent_never_admin stays as it is and no legacy key blocks `keys kind`.
UPDATE keys SET role = 'member';

-- The audit row gets the user of its key. The rows of the operator have no key and
-- stay without a user.
ALTER TABLE audit_log ADD COLUMN user_id uuid REFERENCES users (id);
UPDATE audit_log a SET user_id = k.user_id FROM keys k WHERE k.id = a.key_id;

-- Every label becomes a private label of the admin user, when the store has a
-- user. The member users of the block above own no label in this step. A label
-- of a store without a user gets no row here; the first user made later adopts
-- it.
INSERT INTO label_access (label_id, kind, owner_id)
SELECT e.id, 'private', u.id
FROM entities e
CROSS JOIN (SELECT id FROM users WHERE role = 'admin' ORDER BY created_at, id LIMIT 1) u
WHERE e.type = 'label'
  AND NOT EXISTS (SELECT 1 FROM label_access la WHERE la.label_id = e.id);
