-- 24時間より古い重複判定の記録を削除するため、received_at に索引を張る。
CREATE INDEX IF NOT EXISTS processed_events_received_at_idx ON processed_events (received_at);
