#!/usr/bin/env python3
"""CPU を制限した環境で MediaPipe 認識の1フレーム処理時間を測る。

入力はこのスクリプトが生成する図形だけを使い、外部の画像・映像は読み込ま
ない（著作権・肖像権のある素材を扱わない）。人物図形は MediaPipe の姿勢検出
が安定して成立する大きさ・比率に固定している。

測定対象は本番の RecognitionWorker と同じ処理:
  MediaPipeDetector.detect（JPEG デコード + Pose + Hands）→ GestureEngine.update

結果は JSON（標準出力と --output）で返す。Docker での実行は run.sh を使う。
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cv2
import numpy as np

from gesture_recognition.domain.models import CapturedFrame
from gesture_recognition.gestures.catalog import NORMAL_STARTUP_DISABLED_MOTION_CODES
from gesture_recognition.gestures.registry import default_engine
from gesture_recognition.inference.mediapipe_detector import MediaPipeDetector

WIDTH = 640
HEIGHT = 480
JPEG_QUALITY = 85
FRAME_BUDGET_FPS = 15.0


def background(rng: np.random.Generator) -> np.ndarray:
    y = np.linspace(0.0, 1.0, HEIGHT)[:, None]
    x = np.linspace(0.0, 1.0, WIDTH)[None, :]
    base = 200.0 - 90.0 * y + 20.0 * x
    image = np.dstack([base + 10.0, base, base - 10.0])
    noise = rng.normal(0.0, 4.0, (HEIGHT, WIDTH, 3))
    return np.clip(image + noise, 0, 255).astype(np.uint8)


def person_frame(seed: int = 7) -> np.ndarray:
    """人物に見立てた図形を描く。実在の人物・外部素材は使わない。

    比率と大きさは、この条件で MediaPipe Pose が毎フレーム検出できることを
    確認済み（測定手順書の「測定条件」参照）。
    """
    image = background(np.random.default_rng(seed))
    cx, top, scale = WIDTH // 2, 60, 1.0
    skin, cloth, pants = (150, 180, 215), (70, 90, 160), (45, 55, 80)

    def point(px: float, py: float) -> tuple[int, int]:
        return (int(cx + px * scale), int(top + py * scale))

    # 頭・髪・首
    cv2.circle(image, point(0, 35), 38, skin, -1)
    cv2.ellipse(image, point(0, 20), (38, 28), 0, 180, 360, (40, 45, 55), -1)
    cv2.rectangle(image, point(-9, 68), point(9, 85), skin, -1)
    # 胴（肩幅のあるシャツ）
    cv2.fillPoly(
        image,
        [np.array([point(-45, 85), point(45, 85), point(55, 200), point(-55, 200)], np.int32)],
        cloth,
    )
    # 腕と手
    cv2.line(image, point(-40, 100), point(-105, 190), cloth, 16)
    cv2.circle(image, point(-110, 200), 12, skin, -1)
    cv2.line(image, point(40, 100), point(105, 175), cloth, 16)
    cv2.circle(image, point(110, 185), 12, skin, -1)
    # 腰・脚・靴
    cv2.rectangle(image, point(-50, 200), point(50, 235), pants, -1)
    cv2.line(image, point(-25, 235), point(-40, 355), pants, 20)
    cv2.line(image, point(25, 235), point(42, 355), pants, 20)
    cv2.ellipse(image, point(-45, 365), (20, 8), 0, 0, 360, (25, 25, 25), -1)
    cv2.ellipse(image, point(47, 365), (20, 8), 0, 0, 360, (25, 25, 25), -1)
    return image


def encode_jpeg(image: np.ndarray) -> bytes:
    ok, buffer = cv2.imencode(
        ".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), JPEG_QUALITY]
    )
    if not ok:
        raise RuntimeError("failed to encode the generated frame as JPEG")
    return buffer.tobytes()


def read_cgroup_cpu_max() -> str:
    try:
        return Path("/sys/fs/cgroup/cpu.max").read_text().strip()
    except OSError:
        return "unknown"


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
    return ordered[index]


def summarize(samples: list[float], fps: float) -> dict:
    budget_ms = 1000.0 / fps
    dropped = sum(1 for value in samples if value > budget_ms)
    mean = statistics.fmean(samples) if samples else 0.0
    return {
        "frames": len(samples),
        "mean_ms": round(mean, 3),
        "p50_ms": round(percentile(samples, 0.50), 3),
        "p95_ms": round(percentile(samples, 0.95), 3),
        "max_ms": round(max(samples), 3) if samples else 0.0,
        "frame_budget_ms": round(budget_ms, 3),
        "dropped_frames": dropped,
        "dropped_percent": round(100.0 * dropped / len(samples), 2) if samples else 0.0,
        "effective_fps": round(1000.0 / mean, 2) if mean else 0.0,
    }


def measure(args: argparse.Namespace) -> dict:
    frame_data = encode_jpeg(person_frame())
    frame_bytes_kb = round(len(frame_data) / 1024.0, 1)

    detector = MediaPipeDetector(
        pose_model_path=str(Path(args.model_dir) / "pose_landmarker_full.task"),
        hand_model_path=str(Path(args.model_dir) / "hand_landmarker.task"),
    )
    engine = default_engine(
        templates_path=str(Path(args.model_dir) / "motion_samples.json"),
        disabled_motions=NORMAL_STARTUP_DISABLED_MOTION_CODES,
        target_fps=FRAME_BUDGET_FPS,
        window_frames=30,
        inference_stride_frames=3,
    )

    started = time.perf_counter()
    detector.start()
    start_seconds = time.perf_counter() - started

    def run_frame(index: int, collect: bool) -> tuple[float, float, bool, bool]:
        captured_at = datetime.now(timezone.utc) + timedelta(
            milliseconds=int(1000 * index / FRAME_BUDGET_FPS)
        )
        frame = CapturedFrame(frame_data, captured_at, index)
        t0 = time.perf_counter()
        landmarks = detector.detect(frame)
        t1 = time.perf_counter()
        engine.update(landmarks)
        t2 = time.perf_counter()
        if collect:
            return (t1 - t0) * 1000.0, (t2 - t0) * 1000.0, bool(landmarks.pose), bool(landmarks.hands)
        return 0.0, 0.0, bool(landmarks.pose), bool(landmarks.hands)

    for index in range(args.warmup):
        run_frame(index, collect=False)

    detect_ms: list[float] = []
    total_ms: list[float] = []
    pose_samples: list[float] = []
    pose_frames = 0
    hand_frames = 0
    for index in range(args.frames):
        detect, total, has_pose, has_hands = run_frame(args.warmup + index, collect=True)
        detect_ms.append(detect)
        total_ms.append(total)
        pose_frames += int(has_pose)
        hand_frames += int(has_hands)
        if has_pose:
            pose_samples.append(total)

    peak_rss_mb = None
    try:
        import resource

        peak_rss_mb = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)
    except (ImportError, OSError):
        pass

    detector.close()

    result = {
        "schema": 1,
        "measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "label": args.label,
        "cpus": args.cpus,
        "cgroup_cpu_max": read_cgroup_cpu_max(),
        "host_nproc": os.cpu_count(),
        "memory_limit": args.memory,
        "python": platform.python_version(),
        "mediapipe": _version("mediapipe"),
        "opencv": cv2.__version__,
        "numpy": np.__version__,
        "input": {
            "source": "procedurally generated figure (no external assets)",
            "width": WIDTH,
            "height": HEIGHT,
            "jpeg_quality": JPEG_QUALITY,
            "jpeg_kb": frame_bytes_kb,
            "fps": FRAME_BUDGET_FPS,
        },
        "frames": args.frames,
        "warmup_frames": args.warmup,
        "startup_ms": round(start_seconds * 1000.0, 1),
        "pose_detected_frames": pose_frames,
        "pose_detected_percent": round(100.0 * pose_frames / args.frames, 2),
        "hand_detected_frames": hand_frames,
        "hand_detected_percent": round(100.0 * hand_frames / args.frames, 2),
        "detect_only": summarize(detect_ms, FRAME_BUDGET_FPS),
        "detect_plus_engine": summarize(total_ms, FRAME_BUDGET_FPS),
        "pose_only_detect_plus_engine": (
            summarize(pose_samples, FRAME_BUDGET_FPS) if pose_samples else None
        ),
        "peak_rss_mb": peak_rss_mb,
    }
    return result


def _version(module_name: str) -> str:
    try:
        module = __import__(module_name)
        return getattr(module, "__version__", "unknown")
    except ImportError:
        return "missing"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cpus", default="unlimited", help="記録用の CPU 制限（例: 2）")
    parser.add_argument("--memory", default="", help="記録用のメモリ制限（例: 2g）")
    parser.add_argument("--label", default="", help="結果に付ける任意のラベル")
    parser.add_argument("--frames", type=int, default=300)
    parser.add_argument("--warmup", type=int, default=30)
    parser.add_argument("--model-dir", default="/app/models")
    parser.add_argument("--output", default="", help="JSON の書き出し先")
    args = parser.parse_args()
    if args.frames < 10:
        parser.error("--frames must be at least 10")

    result = measure(args)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
