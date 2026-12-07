-- The requester of an agent (docs/plans/key-kind-requester-plan.md, part 3): the person
-- for whom the bot acts. The gateway plugin sets it from the session, after the model
-- wrote the call, and signs it. The audit row gets three columns, and the key gets the
-- public key of the bot that signs the requester.
ALTER TABLE audit_log ADD COLUMN on_behalf_of jsonb,
    ADD COLUMN requester_verified boolean,
    ADD COLUMN requester_key text;

-- The public key of an agent key: the public half of the Ed25519 pair the bot uses to
-- sign the requester. The store keeps only the public key, so it cannot sign one itself.
-- The base64 of the raw 32-byte key. A new key replaces the old one, so a key rotation
-- needs only a new value.
ALTER TABLE keys ADD COLUMN public_key text;

-- The nonces used in a proof, kept for ten minutes, so a proof may not run two times.
-- A nonce is new for the key that used it; the rows go out with the ten-minute cleanup.
CREATE TABLE used_nonces (
    key_id uuid NOT NULL REFERENCES keys (id) ON DELETE CASCADE,
    nonce text NOT NULL,
    used_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (key_id, nonce)
);
