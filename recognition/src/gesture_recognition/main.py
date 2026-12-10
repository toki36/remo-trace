"""Recognition worker entrypoint."""

from __future__ import annotations

import argparse
import logging
import signal
from collections.abc import Sequence
from threading import Event

from .config import Settings
from .delivery.go_api_client import GoApiClient
from .delivery.null import NullDeliveryClient
from .gestures.catalog import NORMAL_STARTUP_DISABLED_MOTION_CODES
from .gestures.registry import default_engine
from .inference.mediapipe_detector import MediaPipeDetector
from .motion_settings import (
    MotionSettingsClient,
    MotionSettingsError,
    RefreshableMotionEngine,
)
from .observability.logging import configure_logging
from .preview import PreviewHub
from .stream.factory import create_frame_source
from .stream.websocket import WebSocketFrameSource
from .worker import RecognitionWorker


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--no-delivery",
        action="store_true",
        help="recognize motions without sending events to the Go API",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = _parse_args(argv)
    settings = Settings.from_env()
    configure_logging(settings.log_level)
    stop_event = Event()
    signal.signal(signal.SIGINT, lambda *_: stop_event.set())
    signal.signal(signal.SIGTERM, lambda *_: stop_event.set())

    if settings.input_mode == "websocket":
        preview = (
            PreviewHub(
                secret=settings.go_api_key,
                max_fps=settings.preview_max_fps,
                max_width=settings.preview_max_width,
                jpeg_quality=settings.preview_jpeg_quality,
                max_viewers=settings.preview_max_viewers,
                stale_after_seconds=settings.camera_stale_after_seconds,
            )
            if settings.preview_enabled
            else None
        )
        source = WebSocketFrameSource(
            host=settings.websocket_host,
            port=settings.websocket_port,
            api_key=settings.websocket_api_key,
            keys_file=settings.websocket_keys_file,
            allow_legacy_key=settings.websocket_allow_legacy_key,
            max_frame_bytes=settings.websocket_max_frame_bytes,
            stale_after_seconds=settings.camera_stale_after_seconds,
            preview=preview,
        )
        if preview is not None:
            preview.attach_source(source)
    else:
        preview = None
        source = create_frame_source(
            camera_source=settings.camera_source,
            camera_api_key=settings.camera_api_key,
            webcam_index=settings.webcam_index,
            webcam_profile=settings.webcam_profile,
            webcam_fps=settings.webcam_fps,
            webcam_jpeg_quality=settings.webcam_jpeg_quality,
            reconnect_initial_seconds=settings.reconnect_initial_seconds,
            reconnect_max_seconds=settings.reconnect_max_seconds,
            stale_after_seconds=settings.camera_stale_after_seconds,
        )
    engine_factory = _engine_factory(settings)
    refresher: RefreshableMotionEngine | None = None
    if settings.motion_settings_refresh_seconds > 0 and settings.motions_api_url:
        client = MotionSettingsClient(
            settings.motions_api_url,
            timeout_seconds=settings.motion_settings_timeout_seconds,
            api_key=settings.go_api_key,
        )
        disabled = NORMAL_STARTUP_DISABLED_MOTION_CODES
        try:
            disabled = client.fetch_disabled()
        except MotionSettingsError as exc:
            logging.getLogger(__name__).warning(
                "motion settings unavailable, using the fixed allowlist error=%s",
                exc,
            )
        refresher = RefreshableMotionEngine(
            factory=engine_factory,
            disabled=disabled,
            client=client,
            refresh_seconds=settings.motion_settings_refresh_seconds,
        )
        refresher.start()
        engine = refresher
    else:
        engine = engine_factory(NORMAL_STARTUP_DISABLED_MOTION_CODES)

    worker = RecognitionWorker(
        camera_id=settings.camera_id,
        source=source,
        detector=MediaPipeDetector(
            pose_model_path=settings.pose_model_path,
            hand_model_path=settings.hand_model_path,
        ),
        engine=engine,
        client=(
            NullDeliveryClient()
            if args.no_delivery
            else GoApiClient(
                settings.go_api_url,
                retries=settings.detection_send_retries,
                timeout_seconds=settings.detection_send_timeout_seconds,
                api_key=settings.go_api_key,
            )
        ),
        frame_poll_interval_seconds=settings.frame_poll_interval_seconds,
        detection_min_confidence=settings.detection_min_confidence,
        preview=preview,
    )
    logging.getLogger(__name__).info(
        "recognition worker started camera_id=%s input=%s delivery=%s preview=%s motions_refresh=%s",
        settings.camera_id,
        settings.input_mode,
        "disabled" if args.no_delivery else "go-api",
        "enabled" if preview is not None else "disabled",
        "off" if refresher is None else f"{settings.motion_settings_refresh_seconds:g}s",
    )
    try:
        worker.run(stop_event)
    finally:
        if refresher is not None:
            refresher.stop()


def _engine_factory(settings: Settings):
    def build(disabled: frozenset[str]):
        return default_engine(
            templates_path=settings.motion_samples_path,
            disabled_motions=disabled,
            target_fps=settings.target_fps,
            window_frames=settings.window_frames,
            inference_stride_frames=settings.inference_stride_frames,
            ema_alpha=settings.ema_alpha,
            landmark_visibility=settings.landmark_visibility,
            k=settings.knn_k,
            confirmation_count=settings.confirmation_count,
            cooldown_seconds=settings.recognition_cooldown_seconds,
            reset_after_gap_seconds=settings.recognition_reset_gap_seconds,
        )

    return build


if __name__ == "__main__":
    main()
