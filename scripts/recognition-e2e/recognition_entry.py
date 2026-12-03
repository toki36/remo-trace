#!/usr/bin/env python3
"""試験用の認識プロセス（検出境界だけ固定ポーズ）。

実際の MediaPipe は生成映像から人体を検出できないため、`detect()` だけを
「右手を上げたポーズ」に固定する。WebSocket 入力・時系列ルール・backend への
送信（GoApiClient）・認証は実物を使う。映像は保存しない。
"""

from __future__ import annotations

import logging
import os
import signal
from threading import Event

from gesture_recognition.delivery.go_api_client import GoApiClient
from gesture_recognition.domain.models import Landmark, LandmarkFrame
from gesture_recognition.gestures.catalog import NORMAL_STARTUP_DISABLED_MOTION_CODES
from gesture_recognition.gestures.registry import default_engine
from gesture_recognition.stream.websocket import WebSocketFrameSource
from gesture_recognition.worker import RecognitionWorker


class FixedPoseDetector:
    """右手を肩より上に保つポーズを毎フレーム返す（試験専用）。"""

    def detect(self, frame: object) -> LandmarkFrame:
        captured_at = getattr(frame, "captured_at")
        visible = 1.0
        pose = {
            "LEFT_SHOULDER": Landmark(0.4, 0.5, 0.0, visible),
            "RIGHT_SHOULDER": Landmark(0.6, 0.5, 0.0, visible),
            "RIGHT_ELBOW": Landmark(0.62, 0.4, 0.0, visible),
            "RIGHT_WRIST": Landmark(0.65, 0.2, 0.0, visible),
        }
        return LandmarkFrame(captured_at=captured_at, pose=pose, hands=())

    def close(self) -> None:
        return


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    stop = Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())

    source = WebSocketFrameSource(
        host=os.environ.get("WS_HOST", "0.0.0.0"),
        port=int(os.environ.get("WS_PORT", "8080")),
        api_key=os.environ.get("WS_API_KEY", ""),
        allow_legacy_key=os.environ.get(
            "RECOGNITION_ALLOW_LEGACY_KEY", ""
        ).strip().lower()
        in {"1", "true", "yes", "on"},
        keys_file=os.environ.get("RECOGNITION_INGEST_KEYS_FILE", ""),
    )
    worker = RecognitionWorker(
        camera_id=os.environ.get("CAMERA_ID", "e2e-cloud-camera"),
        source=source,
        detector=FixedPoseDetector(),  # type: ignore[arg-type]
        engine=default_engine(
            templates_path=os.environ.get(
                "MOTION_SAMPLES_PATH", "models/motion_samples.json"
            ),
            disabled_motions=NORMAL_STARTUP_DISABLED_MOTION_CODES,
            target_fps=15.0,
            window_frames=30,
            inference_stride_frames=3,
            ema_alpha=0.4,
            landmark_visibility=0.5,
            knn_k=3,
            confirmation_count=2,
            cooldown_seconds=1.0,
            reset_after_gap_seconds=1.5,
        ),
        client=GoApiClient(
            os.environ.get(
                "GO_API_URL", "http://backend:8080/internal/detections"
            ),
            api_key=os.environ.get("GO_API_KEY", ""),
        ),
    )
    worker.run(stop)


if __name__ == "__main__":
    main()
