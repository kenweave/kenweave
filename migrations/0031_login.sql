-- Migration 0031: the login (docs/plans/multi-user-plan.md, part 3).
--
-- Step 2 of the multi-user plan: the password, the sessions, the locks of the
-- failed logins and the one-time links. The web key of each user gets the mark
-- is_web_key: a session acts through this key, and no client can send it.
--
-- The write-key check of migration 0001 stays as it is (2026-12-15): a
-- web key of a user without a label gets read access, and step 3 gives write
-- access with the first label.

-- The sessions of the web app. The store keeps only the hash of the session ID.
-- A session ends after 12 hours without use and after 30 days in all; ended_at
-- holds the end of the session (a logout, a password change, an expired session
-- or a user that the store refuses).
CREATE TABLE web_sessions (
    id           uuid PRIMARY KEY DEFAULT uuidv7(),
    session_hash text NOT NULL UNIQUE,
    user_id      uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    created_at   timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz NOT NULL DEFAULT now(),
    ended_at     timestamptz
);
CREATE INDEX web_sessions_user ON web_sessions (user_id);

-- The locks without Redis: the failed logins per login name and per IP address.
-- The count is the rows of the window, and a prune deletes the rows older than
-- 15 minutes (login.prune runs at each login). The rows hold no password.
CREATE TABLE login_failures (
    id         uuid PRIMARY KEY DEFAULT uuidv7(),
    kind       text NOT NULL CHECK (kind IN ('login', 'ip')),
    value      text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX login_failures_window ON login_failures (kind, value, created_at);

-- The one-time links of `kenweave users link <login>`: a new user or a lost
-- password. The store keeps only the hash of the link token. A link works one
-- time and ends after 24 hours; used_at marks the use. A new link ends the
-- older open links (ends_at = now on them). Only the POST of the link page uses
-- up the token: a GET shows the form and changes nothing (2026-12-15:
-- chat apps open each link to make a preview).
CREATE TABLE login_links (
    id         uuid PRIMARY KEY DEFAULT uuidv7(),
    token_hash text NOT NULL UNIQUE,
    user_id    uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    ends_at    timestamptz NOT NULL,
    used_at    timestamptz
);
CREATE INDEX login_links_user ON login_links (user_id);

-- The hidden web key of each user. A session acts through this key: the kind
-- person, no value (its hash is random and no client can send it), and the mark
-- is_web_key. authenticate() never returns it for an MCP call. One web key per
-- user, in a partial unique index.
ALTER TABLE keys ADD COLUMN is_web_key boolean NOT NULL DEFAULT false;
CREATE UNIQUE INDEX keys_one_web_per_user ON keys (user_id) WHERE is_web_key;

-- The backfill: one web key for each user of migration 0030.
--
-- A user with a key of the kind person copies four things from the oldest such
-- key: the labels, the field groups, the access and the default label. The users
-- of decision F of step 1 own no label, but their person keys hold labels of the
-- admin user; the copy keeps those labels (the label rules do not change in this
-- step).
--
-- A user without a person key gets all labels that the user owns, all field
-- groups and write access, with the first label in alphabetical order as the
-- default label. A user without a label gets read access and no default label:
-- the write-key check of 0001 stays, and step 3 gives write access with the
-- first label.
--
-- The name of the web key is `web` for each user, because a key name is unique
-- per user only (migration 0030). When the user already holds a key named `web`,
-- the block adds the smallest free number: -2, -3, and so on. The key_hash is a
-- random md5 text: the web key has no value, and no client can send it. An md5
-- hash has 32 hex characters and a key hash of the store has 64, so the random
-- value cannot clash with a stored hash.
DO $$
DECLARE
    u record;
    src record;
    copied boolean;
    new_key uuid;
    key_name text;
    n int;
    web_labels uuid[];
    web_fields text[];
    web_access text;
    web_default uuid;
BEGIN
    FOR u IN SELECT id FROM users ORDER BY created_at, id LOOP
        SELECT k.id, k.access, k.fields, k.default_label_id
          INTO src
          FROM keys k
         WHERE k.user_id = u.id AND k.kind = 'person'
         ORDER BY k.created_at, k.id
         LIMIT 1;
        IF FOUND THEN
            -- The copy from the oldest person key of the user.
            copied := true;
            web_access := src.access;
            web_fields := src.fields;
            web_default := src.default_label_id;
        ELSE
            copied := false;
            SELECT array_agg(la.label_id ORDER BY e.display_name)
              INTO web_labels
              FROM label_access la JOIN entities e ON e.id = la.label_id
             WHERE la.owner_id = u.id;
            web_fields := ARRAY['address', 'birthday', 'channels', 'gender',
                                'notes', 'properties', 'relations'];
            IF web_labels IS NOT NULL THEN
                web_access := 'write';
                web_default := web_labels[1];
            ELSE
                web_access := 'read';
                web_default := NULL;
            END IF;
        END IF;
        key_name := 'web';
        n := 2;
        WHILE EXISTS (SELECT 1 FROM keys WHERE user_id = u.id AND name = key_name) LOOP
            key_name := 'web-' || n;
            n := n + 1;
        END LOOP;
        INSERT INTO keys (name, key_hash, access, kind, default_label_id, fields,
                          user_id, is_web_key)
        VALUES (key_name, md5(random()::text), web_access, 'person', web_default,
                web_fields, u.id, true)
        RETURNING id INTO new_key;
        IF copied THEN
            INSERT INTO key_labels (key_id, label_id)
            SELECT new_key, kl.label_id FROM key_labels kl WHERE kl.key_id = src.id;
        ELSIF web_labels IS NOT NULL THEN
            INSERT INTO key_labels (key_id, label_id)
            SELECT new_key, x.label_id FROM unnest(web_labels) AS x(label_id);
        END IF;
    END LOOP;
END
$$;