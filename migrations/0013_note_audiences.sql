-- Audiences for notes (docs/plans/done/note-audiences-plan.md, option 2b).
--
-- From now on a key reads a note only if it holds a label of the note and it sees each
-- linked entity. Before the change a key read a note when it saw each linked entity, and
-- the labels of the note did not matter.
--
-- This data-only change keeps the notes that today's active keys read today. For each
-- active key K that has the field group notes, that sees each linked entity of a note N,
-- and that holds none of the labels of N, the migration adds to N each label that is
-- both a label of K and a label of a linked entity of N. Nothing else changes. A key
-- made later reads an old note only when it holds a label of the note.
--
-- A key without the field group notes reads no note, so it adds nothing. A note without
-- links has no linked labels, so it adds nothing.

WITH reads AS (
    -- Pairs of a key and a note that the key reads today but holds no label of.
    SELECT k.id AS key_id, n.entity_id AS note_id
    FROM keys k
    CROSS JOIN notes n
    WHERE k.active
      AND 'notes' = ANY(k.fields)
      AND NOT EXISTS (
          SELECT 1 FROM note_links nl
          WHERE nl.note_id = n.entity_id
            AND NOT EXISTS (SELECT 1 FROM key_labels kl
                             WHERE kl.key_id = k.id
                               AND EXISTS (SELECT 1 FROM entity_labels le
                                           WHERE le.entity_id = nl.entity_id
                                             AND le.label_id = kl.label_id)))
      AND NOT EXISTS (
          SELECT 1 FROM entity_labels ne
          WHERE ne.entity_id = n.entity_id
            AND EXISTS (SELECT 1 FROM key_labels kl
                        WHERE kl.key_id = k.id
                          AND kl.label_id = ne.label_id))
)
INSERT INTO entity_labels (entity_id, label_id)
SELECT DISTINCT r.note_id, ll.label_id
FROM reads r
JOIN key_labels kl ON kl.key_id = r.key_id
JOIN note_links nl ON nl.note_id = r.note_id
JOIN entity_labels ll ON ll.entity_id = nl.entity_id AND ll.label_id = kl.label_id
ON CONFLICT DO NOTHING;
