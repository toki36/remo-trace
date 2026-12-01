"""Download the pinned MediaPipe Tasks model assets for local or demo use."""

from __future__ import annotations

import argparse
import hashlib
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.request import urlopen

CHUNK_SIZE = 1024 * 1024


@dataclass(frozen=True)
class ModelAsset:
    """A model file to fetch and the SHA256 it must have."""

    url: str
    sha256: str


# 期待する SHA256 は配布元の実ファイルから算出した値。取得物が一致しなければ失敗する。
MODELS: dict[str, ModelAsset] = {
    "pose_landmarker_full.task": ModelAsset(
        url=(
            "https://storage.googleapis.com/mediapipe-models/pose_landmarker/"
            "pose_landmarker_full/float16/1/pose_landmarker_full.task"
        ),
        sha256="5134a3aad27a58b93da0088d431f366da362b44e3ccfbe3462b3827a839011b1",
    ),
    "hand_landmarker.task": ModelAsset(
        url=(
            "https://storage.googleapis.com/mediapipe-models/hand_landmarker/"
            "hand_landmarker/float16/1/hand_landmarker.task"
        ),
        sha256="fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1",
    ),
}


class ModelVerificationError(RuntimeError):
    """A model file does not match the expected SHA256."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while chunk := file.read(CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def _matches(path: Path, expected_sha256: str) -> bool:
    return (
        path.is_file()
        and path.stat().st_size > 0
        and sha256_file(path) == expected_sha256
    )


def _download(url: str, destination: Path, expected_sha256: str) -> None:
    # 同じ出力先へ同時に取得されても壊れないよう、一時ファイルは取得ごとに固有にする。
    temporary: Path | None = None
    digest = hashlib.sha256()
    try:
        print(f"download: {url}")
        with urlopen(url, timeout=60) as response:
            with tempfile.NamedTemporaryFile(
                dir=destination.parent,
                prefix=f"{destination.name}.",
                suffix=".part",
                delete=False,
            ) as file:
                temporary = Path(file.name)
                while chunk := response.read(CHUNK_SIZE):
                    file.write(chunk)
                    digest.update(chunk)
        actual = digest.hexdigest()
        if actual != expected_sha256:
            raise ModelVerificationError(
                f"{destination.name}: sha256 mismatch "
                f"(expected {expected_sha256}, got {actual})"
            )
        temporary.replace(destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    print(f"saved: {destination}")


def download_models(output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    for filename, asset in MODELS.items():
        destination = output_dir / filename
        if _matches(destination, asset.sha256):
            print(f"verified: {destination}")
            continue
        if destination.exists():
            # 他の実行が正しいファイルを保存している場合があるので、消さずに置き換える。
            print(f"invalid: {destination} (sha256 mismatch, re-download)")
        _download(asset.url, destination, asset.sha256)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("models"),
    )
    args = parser.parse_args()
    try:
        download_models(args.output_dir)
    except ModelVerificationError as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(1) from error


if __name__ == "__main__":
    main()
