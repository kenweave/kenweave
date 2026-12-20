-- Migration 0032: private and shared labels (docs/plans/multi-user-plan.md, part 2).
--
-- Step 3 of the multi-user plan. This migration adds the member lists of a shared
-- label, the invites, the link of a vocabulary term to its label by ID, and the
-- guards that keep every key inside the labels of its user. It does not change an
-- applied migration, and the write-key check of 0001 stays as it is.

-- The members of a shared label. One row per membership. The owner of a shared label
-- is a member with the role admin. ended_at marks the end of a membership; NULL means
-- the membership is active. The plan holds this table without a state: an invite is
-- its own row below, not a state of a membership.
CREATE TABLE label_members (
    label_id  uuid NOT NULL REFERENCES entities (id) ON DELETE CASCADE,
    user_id   uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    role      text NOT NULL CHECK (role IN ('admin', 'member')),
    joined_at timestamptz NOT NULL DEFAULT now(),
    ended_at  timestamptz,
    CHECK (ended_at IS NULL OR ended_at >= joined_at)
);
-- One active membership per label and user.
CREATE UNIQUE INDEX label_members_active_idx
    ON label_members (label_id, user_id) WHERE ended_at IS NULL;
CREATE INDEX label_members_user_idx ON label_members (user_id);

-- The invites to a shared label. An invite is its own row, not a row of label_members:
-- an invite gives no access, and a refused or revoked invite must not look like a
-- membership. The state moves invited -> accepted, invited -> refused or invited ->
-- revoked. An accept inserts the label_members row in the same transaction. The
-- invited_by is the user who sent the invite, and it stays NULL for an invite of the
-- operator of the CLI, who is no user. It has no cascade, so the record of who invited
-- whom stays. A user is never deleted (only disabled), so the link stays safe.
CREATE TABLE label_invites (
    id           uuid PRIMARY KEY DEFAULT uuidv7(),
    label_id     uuid NOT NULL REFERENCES entities (id) ON DELETE CASCADE,
    user_id      uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    invited_by   uuid REFERENCES users (id),
    role         text NOT NULL DEFAULT 'member' CHECK (role IN ('admin', 'member')),
    state        text NOT NULL DEFAULT 'invited'
                 CHECK (state IN ('invited', 'accepted', 'refused', 'revoked')),
    invited_at   timestamptz NOT NULL DEFAULT now(),
    responded_at timestamptz
);
-- One open invite per label and user.
CREATE UNIQUE INDEX label_invites_open_idx
    ON label_invites (label_id, user_id) WHERE state = 'invited';
CREATE INDEX label_invites_user_idx ON label_invites (user_id);

-- The link of a term of the label scheme to its label entity, by ID. The code of a
-- term stays the label name, but the link and the visibility follow the ID, so a
-- private label of one user never shows the term of another user. One term links to
-- one label, and one label holds one term (the code of a term is unique per scheme).
CREATE TABLE vocabulary_label_terms (
    term_id  uuid NOT NULL REFERENCES vocabulary_terms (id) ON DELETE CASCADE,
    label_id uuid NOT NULL REFERENCES entities (id) ON DELETE CASCADE,
    UNIQUE (term_id),
    UNIQUE (label_id)
);

-- The marker of the build plan, proposal 3: a key lost its default label because a
-- membership ended or a label changed. The keys page shows the state from this column,
-- and a new default label clears it and gives the write access back. The write-key
-- check of 0001 stays: a key with access read needs no default label.
ALTER TABLE keys ADD COLUMN default_lost boolean NOT NULL DEFAULT false;

-- Can one user use one label? A private label: the owner. A shared label: an active
-- member. A label without a label_access row: no user, the guards fail closed. The
-- COALESCE keeps a missing row as false, because a scalar SELECT with no row gives NULL.
CREATE FUNCTION public.label_usable_by (p_label uuid, p_user uuid) RETURNS boolean
AS $$
    SELECT COALESCE(
        (SELECT CASE la.kind
            WHEN 'private' THEN la.owner_id = p_user
            WHEN 'shared'  THEN EXISTS (
                SELECT 1 FROM label_members lm
                WHERE lm.label_id = p_label AND lm.user_id = p_user AND lm.ended_at IS NULL)
            ELSE false
        END
        FROM label_access la WHERE la.label_id = p_label),
        false);
$$ LANGUAGE sql STABLE;

-- The guard on key_labels: a key holds only the labels of its user. It covers every
-- key, the web key too, and it fires on each insert and update of the table. A direct
-- SQL INSERT of a label the user cannot use fails here, as the CLI and the web form do.
CREATE FUNCTION public.key_labels_guard () RETURNS trigger
AS $$
DECLARE
    v_user uuid;
BEGIN
    SELECT user_id INTO v_user FROM keys WHERE id = NEW.key_id;
    IF v_user IS NULL OR NOT public.label_usable_by (NEW.label_id, v_user) THEN
        RAISE EXCEPTION 'the key % cannot use the label %', NEW.key_id, NEW.label_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER key_labels_guard BEFORE INSERT OR UPDATE ON key_labels
    FOR EACH ROW EXECUTE FUNCTION public.key_labels_guard ();

-- The deferred guard of change 2 of the build plan. It fires at the end of the
-- transaction and refuses a change of label_members that would leave a key of the
-- user holding the label after the membership ended. The code removes the key_labels
-- rows first in the same transaction, so the normal path passes; a change in SQL
-- alone fails at the commit.
CREATE FUNCTION public.label_members_guard () RETURNS trigger
AS $$
DECLARE
    v_label uuid;
    v_user  uuid;
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_label := OLD.label_id;
        v_user := OLD.user_id;
    ELSE
        v_label := NEW.label_id;
        v_user := NEW.user_id;
    END IF;
    IF NOT public.label_usable_by (v_label, v_user) AND EXISTS (
        SELECT 1 FROM key_labels kl JOIN keys k ON k.id = kl.key_id
        WHERE kl.label_id = v_label AND k.user_id = v_user) THEN
        RAISE EXCEPTION 'the end of the membership of user % for label % leaves a key holding it',
            v_user, v_label USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

CREATE CONSTRAINT TRIGGER label_members_guard
    AFTER UPDATE OR DELETE ON label_members
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    EXECUTE FUNCTION public.label_members_guard ();

-- The deferred guard of change 2 for label_access: a change of the kind or the owner
-- must not leave a key of any user holding a label that user cannot use. It fires at
-- the end of the transaction. The backfill below inserts the memberships in the same
-- transaction, so the normal path passes.
CREATE FUNCTION public.label_access_guard () RETURNS trigger
AS $$
DECLARE
    v_label uuid;
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_label := OLD.label_id;
    ELSE
        v_label := NEW.label_id;
    END IF;
    IF EXISTS (
        SELECT 1 FROM key_labels kl JOIN keys k ON k.id = kl.key_id
        WHERE kl.label_id = v_label AND NOT public.label_usable_by (v_label, k.user_id)) THEN
        RAISE EXCEPTION 'the change of the access of label % leaves a key holding a label its user cannot use',
            v_label USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

CREATE CONSTRAINT TRIGGER label_access_guard
    AFTER UPDATE OR DELETE ON label_access
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    EXECUTE FUNCTION public.label_access_guard ();

-- The backfill of the data of today. Migration 0030 made every label a private label
-- of the admin user, and decision F gave each person key of the role member its own
-- member user. Those keys keep their links to the labels of the admin user, and the
-- guard above refuses such a link. This block finds each label that a key of another
-- user holds, makes it a shared label, and gives the owner the role admin and each
-- such user the role member, with an accept. The access of today stays the same: the
-- keys keep their labels, their access and their default label. An install without
-- such keys changes nothing.
UPDATE label_access la
SET kind = 'shared'
WHERE la.kind = 'private' AND la.owner_id IS NOT NULL
  AND EXISTS (
    SELECT 1 FROM key_labels kl JOIN keys k ON k.id = kl.key_id
    WHERE kl.label_id = la.label_id AND k.user_id <> la.owner_id);

-- The owner becomes a member with the role admin of each label that became shared.
INSERT INTO label_members (label_id, user_id, role)
SELECT la.label_id, la.owner_id, 'admin'
FROM label_access la
WHERE la.kind = 'shared' AND la.owner_id IS NOT NULL
  AND EXISTS (
    SELECT 1 FROM key_labels kl JOIN keys k ON k.id = kl.key_id
    WHERE kl.label_id = la.label_id AND k.user_id <> la.owner_id)
ON CONFLICT DO NOTHING;

-- Each user that holds one of these labels with a key becomes a member with the role
-- member. The owner is left out: the block above gave the owner the role admin.
INSERT INTO label_members (label_id, user_id, role)
SELECT DISTINCT kl.label_id, k.user_id, 'member'
FROM key_labels kl
JOIN keys k ON k.id = kl.key_id
JOIN label_access la ON la.label_id = kl.label_id
WHERE la.kind = 'shared' AND la.owner_id IS NOT NULL
  AND k.user_id <> la.owner_id
ON CONFLICT DO NOTHING;

-- The name rule (docs/scopes.md): a label name is unique among the labels a user can
-- see, and a shared name is unique in the install. The change above must not break the
-- rule. The migration stops with a clear error when it does. It does not rename a
-- label.
DO $$
DECLARE
    v_count int;
BEGIN
    -- A member of a shared label holds a private label with the same name. The
    -- compare is in lower case, as the code does (the review of PR 169).
    SELECT count(*) INTO v_count
    FROM label_members lm
    JOIN label_access la ON la.label_id = lm.label_id AND la.kind = 'shared'
    JOIN entities shared_e ON shared_e.id = lm.label_id
    JOIN entities private_e ON private_e.type = 'label'
        AND lower(private_e.display_name) = lower(shared_e.display_name)
    JOIN label_access pla ON pla.label_id = private_e.id
        AND pla.kind = 'private' AND pla.owner_id = lm.user_id;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'the migration stops: a member holds a private label with the name of a shared label, and the name rule forbids it';
    END IF;
    -- Two shared labels share a name, in the same lower-case compare.
    SELECT count(*) INTO v_count
    FROM (
        SELECT lower(e.display_name) AS nm
        FROM label_access la JOIN entities e ON e.id = la.label_id
        WHERE la.kind = 'shared'
        GROUP BY lower(e.display_name)
        HAVING count(*) > 1
    ) dup;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'the migration stops: two shared labels share a name, and the name rule forbids it';
    END IF;
END $$;

-- The link of the terms of the label scheme to their labels, by ID. A term links to
-- the label entity with its exact name, and only when the name matches one label
-- entity. An ambiguous name links to no term, so the term stays hidden until an admin
-- gives it a link through the add path, which resolves the name inside the labels of
-- the user.
INSERT INTO vocabulary_label_terms (term_id, label_id)
SELECT t.id, e.id
FROM vocabulary_terms t
JOIN vocabulary_schemes s ON s.id = t.scheme_id AND s.code = 'label'
JOIN entities e ON e.type = 'label' AND e.display_name = t.code
WHERE (SELECT count(*) FROM entities e2
       WHERE e2.type = 'label' AND e2.display_name = t.code) = 1
ON CONFLICT DO NOTHING;