ALTER TABLE ir_commands
    ADD COLUMN IF NOT EXISTS type text NOT NULL DEFAULT 'send'
        CHECK (type IN ('send', 'learn_start', 'learn_status', 'learn_stop'));

ALTER TABLE ir_commands
    ADD COLUMN IF NOT EXISTS result jsonb;

CREATE INDEX IF NOT EXISTS ir_commands_action_type_idx
    ON ir_commands (action_id, type, created_at);
