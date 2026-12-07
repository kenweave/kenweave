-- The role of a key (docs/plans/admin-roles-audit-plan.md): `member` by default, or
-- `admin`. Only the role `admin` opens the admin pages. Every existing key is a member.
ALTER TABLE keys ADD COLUMN role text NOT NULL DEFAULT 'member'
    CHECK (role IN ('member', 'admin'));
