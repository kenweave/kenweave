-- Phase 0 schema. See docs/data-model.md and docs/scopes.md.
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- One row for each person, place, organization, event, note and label.
CREATE TABLE entities (
    id           uuid PRIMARY KEY DEFAULT uuidv7(),
    type         text NOT NULL
                 CHECK (type IN ('person', 'place', 'organization', 'event', 'note', 'label')),
    display_name text,
    -- Empty gender is NULL. The store never guesses a gender.
    gender       text CHECK (gender IN ('male', 'female', 'other')),
    birthday     date,
    properties   jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now(),
    created_by   uuid,
    CHECK (type = 'person' OR (gender IS NULL AND birthday IS NULL))
);
CREATE INDEX entities_type_idx ON entities (type);
CREATE INDEX entities_name_trgm_idx ON entities USING gin (display_name gin_trgm_ops);

-- Nicknames and aliases of an entity. The main name is entities.display_name.
CREATE TABLE names (
    id        uuid PRIMARY KEY DEFAULT uuidv7(),
    entity_id uuid NOT NULL REFERENCES entities (id) ON DELETE CASCADE,
    name      text NOT NULL,
    language  text,
    kind      text NOT NULL CHECK (kind IN ('nickname', 'alias'))
);
CREATE INDEX names_entity_idx ON names (entity_id);
CREATE INDEX names_name_trgm_idx ON names USING gin (name gin_trgm_ops);

-- The people who use an alias. A table, so that foreign keys keep it correct.
CREATE TABLE name_users (
    name_id   uuid NOT NULL REFERENCES names (id) ON DELETE CASCADE,
    entity_id uuid NOT NULL REFERENCES entities (id) ON DELETE CASCADE,
    PRIMARY KEY (name_id, entity_id)
);

CREATE TABLE channels (
    id        uuid PRIMARY KEY DEFAULT uuidv7(),
    entity_id uuid NOT NULL REFERENCES entities (id) ON DELETE CASCADE,
    kind      text NOT NULL CHECK (kind IN ('phone', 'whatsapp', 'telegram', 'mail')),
    value     text NOT NULL,
    preferred boolean NOT NULL DEFAULT false
);
-- One preferred channel for each person.
CREATE UNIQUE INDEX channels_one_preferred_idx ON channels (entity_id) WHERE preferred;

CREATE TABLE entity_labels (
    entity_id uuid NOT NULL REFERENCES entities (id) ON DELETE CASCADE,
    label_id  uuid NOT NULL REFERENCES entities (id) ON DELETE CASCADE,
    PRIMARY KEY (entity_id, label_id)
);
CREATE INDEX entity_labels_label_idx ON entity_labels (label_id);

CREATE TABLE notes (
    entity_id uuid PRIMARY KEY REFERENCES entities (id) ON DELETE CASCADE,
    date      date NOT NULL,
    text      text NOT NULL CHECK (length(btrim(text)) > 0),
    source_id uuid REFERENCES entities (id)
);

CREATE TABLE note_links (
    note_id   uuid NOT NULL REFERENCES notes (entity_id) ON DELETE CASCADE,
    entity_id uuid NOT NULL REFERENCES entities (id) ON DELETE CASCADE,
    PRIMARY KEY (note_id, entity_id)
);
CREATE INDEX note_links_entity_idx ON note_links (entity_id);

-- The store keeps the first predicate of a pair. A caller can use either name.
CREATE TABLE reverse_pairs (
    predicate      text PRIMARY KEY,
    reverse        text NOT NULL UNIQUE,
    is_symmetric   boolean NOT NULL,
    subject_type   text NOT NULL,
    object_types   text[] NOT NULL
);
INSERT INTO reverse_pairs (predicate, reverse, is_symmetric, subject_type, object_types) VALUES
    ('parent',    'child',        false, 'person', ARRAY['person']),
    ('spouse',    'spouse',       true,  'person', ARRAY['person']),
    ('sibling',   'sibling',      true,  'person', ARRAY['person']),
    ('knows',     'knows',        true,  'person', ARRAY['person']),
    ('lives_at',  'has_resident', false, 'person', ARRAY['place']),
    ('attends',   'attended_by',  false, 'person', ARRAY['organization', 'event']),
    ('member_of', 'has_member',   false, 'person', ARRAY['organization']),
    ('met_at',    'met_here',     false, 'person', ARRAY['event', 'place']);

CREATE TABLE relations (
    id         uuid PRIMARY KEY DEFAULT uuidv7(),
    subject_id uuid NOT NULL REFERENCES entities (id) ON DELETE CASCADE,
    predicate  text NOT NULL REFERENCES reverse_pairs (predicate),
    object_id  uuid NOT NULL REFERENCES entities (id) ON DELETE CASCADE,
    -- Empty means "unknown". The list is closed. A new value needs a migration.
    qualifier  text CHECK (qualifier IN ('biological', 'adoptive', 'step', 'foster')),
    role       text,
    start_date date,
    end_date   date,
    source_id  uuid REFERENCES entities (id),
    created_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid,
    CHECK (subject_id <> object_id),
    CHECK (end_date IS NULL OR start_date IS NULL OR end_date >= start_date),
    CHECK (qualifier IS NULL OR predicate = 'parent'),
    CHECK (role IS NULL OR predicate = 'member_of')
);
CREATE UNIQUE INDEX relations_unique_idx
    ON relations (subject_id, predicate, object_id, (coalesce(start_date, '-infinity'::date)));
CREATE INDEX relations_object_idx ON relations (object_id, predicate);
CREATE INDEX relations_subject_idx ON relations (subject_id, predicate);

CREATE TABLE keys (
    id               uuid PRIMARY KEY DEFAULT uuidv7(),
    name             text NOT NULL UNIQUE,
    -- Hex SHA-256 of the key. The store never keeps the key itself.
    key_hash         text NOT NULL UNIQUE,
    access           text NOT NULL CHECK (access IN ('read', 'write')),
    default_label_id uuid REFERENCES entities (id),
    -- The optional field groups that this key can read.
    fields           text[] NOT NULL DEFAULT '{}'
                     CHECK (fields <@ ARRAY['gender', 'birthday', 'channels', 'address',
                                            'properties', 'relations', 'notes']),
    active           boolean NOT NULL DEFAULT true,
    created_at       timestamptz NOT NULL DEFAULT now(),
    -- A key that writes must have a label for the entities that it makes.
    CHECK (access = 'read' OR default_label_id IS NOT NULL)
);

CREATE TABLE key_labels (
    key_id   uuid NOT NULL REFERENCES keys (id) ON DELETE CASCADE,
    label_id uuid NOT NULL REFERENCES entities (id) ON DELETE CASCADE,
    PRIMARY KEY (key_id, label_id)
);

ALTER TABLE entities ADD FOREIGN KEY (created_by) REFERENCES keys (id);
ALTER TABLE relations ADD FOREIGN KEY (created_by) REFERENCES keys (id);

-- Each write adds rows here, in the same transaction as the write.
CREATE TABLE audit_log (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at          timestamptz NOT NULL DEFAULT now(),
    key_id      uuid NOT NULL REFERENCES keys (id),
    tool        text NOT NULL,
    action      text NOT NULL CHECK (action IN ('create', 'update')),
    target_type text NOT NULL CHECK (target_type IN ('entity', 'relation')),
    target_id   uuid NOT NULL,
    -- The note that gave the fact, if any.
    note_id     uuid REFERENCES entities (id),
    old_values  jsonb,
    new_values  jsonb
);
