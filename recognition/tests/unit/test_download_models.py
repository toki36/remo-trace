"""download_models.py の SHA256 照合を、ネットワークを使わずに確認する。"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import re
import sys
import threading
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "download_models.py"
_SPEC = importlib.util.spec_from_file_location("download_models", SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
download_models = importlib.util.module_from_spec(_SPEC)
# dataclass がアノテーションを解決できるよう、実行前に sys.modules へ登録する。
sys.modules[_SPEC.name] = download_models
_SPEC.loader.exec_module(download_models)


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


@pytest.fixture
def asset() -> tuple[bytes, object]:
    payload = b"model-bytes"
    return payload, download_models.ModelAsset(
        url="https://example.invalid/model.task",
        sha256=_sha256(payload),
    )


def test_downloads_file_and_checks_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asset: tuple[bytes, object]
) -> None:
    payload, model = asset
    requested: list[str] = []

    def fake_urlopen(url: str, timeout: float | None = None) -> io.BytesIO:
        requested.append(url)
        return io.BytesIO(payload)

    monkeypatch.setattr(download_models, "urlopen", fake_urlopen)
    monkeypatch.setattr(download_models, "MODELS", {"model.task": model})

    download_models.download_models(tmp_path)

    assert requested == [model.url]
    assert (tmp_path / "model.task").read_bytes() == payload
    assert not list(tmp_path.glob("*.part"))


def test_hash_mismatch_fails_and_leaves_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = download_models.ModelAsset(
        url="https://example.invalid/model.task",
        sha256="0" * 64,
    )
    monkeypatch.setattr(download_models, "urlopen", lambda url, timeout=None: io.BytesIO(b"bad"))
    monkeypatch.setattr(download_models, "MODELS", {"model.task": model})

    with pytest.raises(download_models.ModelVerificationError):
        download_models.download_models(tmp_path)

    assert not (tmp_path / "model.task").exists()
    assert not list(tmp_path.glob("*.part"))


def test_existing_file_with_wrong_hash_is_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asset: tuple[bytes, object]
) -> None:
    payload, model = asset
    destination = tmp_path / "model.task"
    destination.write_bytes(b"tampered")

    monkeypatch.setattr(download_models, "urlopen", lambda url, timeout=None: io.BytesIO(payload))
    monkeypatch.setattr(download_models, "MODELS", {"model.task": model})

    download_models.download_models(tmp_path)

    assert destination.read_bytes() == payload


def test_existing_file_with_matching_hash_is_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asset: tuple[bytes, object]
) -> None:
    payload, model = asset
    destination = tmp_path / "model.task"
    destination.write_bytes(payload)

    def fail(url: str, timeout: float | None = None) -> io.BytesIO:
        raise AssertionError("一致するファイルは再取得しない")

    monkeypatch.setattr(download_models, "urlopen", fail)
    monkeypatch.setattr(download_models, "MODELS", {"model.task": model})

    download_models.download_models(tmp_path)

    assert destination.read_bytes() == payload


def test_partial_download_is_removed_on_network_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asset: tuple[bytes, object]
) -> None:
    _, model = asset

    class BrokenResponse(io.BytesIO):
        def read(self, size: int = -1) -> bytes:
            raise OSError("connection reset")

    monkeypatch.setattr(download_models, "urlopen", lambda url, timeout=None: BrokenResponse())
    monkeypatch.setattr(download_models, "MODELS", {"model.task": model})

    with pytest.raises(OSError):
        download_models.download_models(tmp_path)

    assert not (tmp_path / "model.task").exists()
    assert not list(tmp_path.glob("*.part"))


def test_failed_redownload_keeps_existing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asset: tuple[bytes, object]
) -> None:
    _, model = asset
    destination = tmp_path / "model.task"
    destination.write_bytes(b"broken")

    def fail(url: str, timeout: float | None = None) -> io.BytesIO:
        raise OSError("connection reset")

    monkeypatch.setattr(download_models, "urlopen", fail)
    monkeypatch.setattr(download_models, "MODELS", {"model.task": model})

    with pytest.raises(OSError):
        download_models.download_models(tmp_path)

    # 他の実行が保存したファイルを消さない（失敗時も元のファイルを残す）。
    assert destination.read_bytes() == b"broken"
    assert not list(tmp_path.glob("*.part"))


def test_concurrent_downloads_do_not_share_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asset: tuple[bytes, object]
) -> None:
    payload, model = asset
    both_opened = threading.Barrier(2)

    class SlowResponse(io.BytesIO):
        waited = False

        def read(self, size: int = -1) -> bytes:
            # 両方が一時ファイルを開いたことを確認してから書き込みを進める。
            if not self.waited:
                self.waited = True
                both_opened.wait(timeout=5)
            return super().read(size)

    monkeypatch.setattr(
        download_models, "urlopen", lambda url, timeout=None: SlowResponse(payload)
    )
    monkeypatch.setattr(download_models, "MODELS", {"model.task": model})

    errors: list[BaseException] = []

    def run() -> None:
        try:
            download_models.download_models(tmp_path)
        except BaseException as error:  # noqa: BLE001 - 失敗をテストで集める
            errors.append(error)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert errors == []
    assert (tmp_path / "model.task").read_bytes() == payload
    assert not list(tmp_path.glob("*.part"))


def test_expected_hashes_are_sha256_hex() -> None:
    assert download_models.MODELS
    for filename, model in download_models.MODELS.items():
        assert filename.endswith(".task"), filename
        assert re.fullmatch(r"[0-9a-f]{64}", model.sha256), filename
