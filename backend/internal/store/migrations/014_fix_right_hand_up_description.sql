-- 「右手上げ」の説明の食い違いを直す（#362）。
-- 判定の実際の保持時間は recognition の hold_seconds 既定 0.45 秒
-- （gestures/rules.py）。001_init.sql は 0.6 秒と書いていたため、
-- 新規 DB と既存 DB で /api/motions の説明が食い違っていた。
-- 何度適用しても同じ結果になるよう、UPDATE だけを行う。
UPDATE motions
SET description = '右手首を右肩より上で0.45秒保持'
WHERE id = 'motion-pose-right-hand-up';
