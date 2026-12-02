CREATE TABLE IF NOT EXISTS ir_commands (
    id text PRIMARY KEY,
    controller_id text NOT NULL,
    action_id text NOT NULL DEFAULT '',
    action_name text NOT NULL DEFAULT '',
    params jsonb NOT NULL,
    status text NOT NULL DEFAULT 'PENDING'
        CHECK (status IN ('PENDING', 'IN_PROGRESS', 'DONE')),
    attempts integer NOT NULL DEFAULT 0,
    lease_expires_at timestamptz,
    started_at timestamptz,
    error text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ir_commands_claim_idx
    ON ir_commands (controller_id, status, created_at);
