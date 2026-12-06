-- 遅延計測用: 元の検出時刻。手動実行や学習命令では NULL。
ALTER TABLE ir_commands
    ADD COLUMN IF NOT EXISTS detected_at timestamptz;
