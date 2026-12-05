-- クラウド認識の既定 camera_id（cloud-camera）を登録する（#298）。
-- 既存のカメラを変えず、再適用しても増えない。
INSERT INTO cameras (id, name, location) VALUES
    ('cloud-camera', 'クラウド認識', 'クラウド')
ON CONFLICT (id) DO NOTHING;
