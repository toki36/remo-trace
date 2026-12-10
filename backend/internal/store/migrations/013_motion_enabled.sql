-- モーションごとの判定オン/オフ（#310）。
-- 既存環境の挙動を変えないため、現在の本番既定
-- （recognition の NORMAL_STARTUP_MOTION_CODES）に合わせて初期値を入れる。
ALTER TABLE motions ADD COLUMN IF NOT EXISTS is_enabled boolean NOT NULL DEFAULT true;

UPDATE motions SET is_enabled = false
WHERE code IN (
    'MOTION_CLAP',
    'MOTION_OPEN_TO_FIST_DOWN',
    'MOTION_HAND_ROTATE_RIGHT',
    'MOTION_HAND_ROTATE_LEFT'
);
