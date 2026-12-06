"""Polling loop that executes claimed IR commands exactly once."""

from __future__ import annotations

import logging
import time
from collections import deque
from threading import Event

from .clients import (
    CloudError,
    IRController,
    IRRequestError,
    IRValidationError,
    RelayCloud,
)
from .config import Settings

logger = logging.getLogger(__name__)

# start の応答だけ失われた場合に、同じリース内で送信前の状態を確認し直す回数。
START_ATTEMPTS = 3
START_RETRY_SECONDS = 0.2

LEARNING_COMMAND_TYPES = ("learn_start", "learn_status", "learn_stop")
LEARNING_SUCCESS_STATES = {
    "learn_start": {"learning"},
    "learn_status": {"learning", "captured"},
    "learn_stop": {"idle"},
}


def _valid_capture(capture: object) -> bool:
    if not isinstance(capture, dict):
        return False
    capture_id = capture.get("captureId")
    if not isinstance(capture_id, str) or not capture_id.strip():
        return False
    return isinstance(capture.get("signal"), dict)


def _learning_failure_message(state: str, invalid_capture: bool) -> str:
    if state == "timeout":
        return "infrared learning timed out"
    if state == "error":
        return "IR controller reported an error"
    if state == "idle":
        return "infrared controller left learning mode without a capture"
    if invalid_capture:
        return "invalid infrared capture"
    return "unexpected learning response"


def _learning_result(
    command_type: str, response: dict
) -> tuple[bool, str, dict]:
    """Validate an ESP32 learning response and normalize it for the backend."""
    state = response.get("state")
    state = state if isinstance(state, str) else ""
    capture = response.get("capture")
    ok = response.get("ok") is True
    capture_ok = state != "captured" or _valid_capture(capture)
    if ok and capture_ok and state in LEARNING_SUCCESS_STATES[command_type]:
        result: dict = {"ok": True, "state": state}
        if state == "captured":
            # captureId / signal / isRepeat を落とさずそのまま返す。
            result["capture"] = capture
        return True, "", result

    # 失敗時は capture を返さない。backend は state だけで分岐するため、
    # ok=false の captured / learning を成功扱いさせない。
    invalid_capture = state == "captured" and not capture_ok
    if state in ("idle", "timeout", "error"):
        failure_state = state
    else:
        failure_state = "error"
    message = _learning_failure_message(state, invalid_capture)
    return False, message, {
        "ok": False,
        "state": failure_state,
        "message": message,
    }


def _ir_error_message(exc: Exception) -> str:
    """Build a safe failure message without external response bodies."""
    if isinstance(exc, IRValidationError):
        return str(exc)
    if isinstance(exc, IRRequestError) and exc.status is not None:
        return f"IR controller returned HTTP {exc.status}"
    return "could not reach IR controller"


class HomeRelay:
    """Claims cloud commands, sends them locally, and reports the result.

    - One command is claimed at a time by the backend lease, so another relay
      cannot run it concurrently.
    - Recently seen command IDs are remembered, so a repeated claim is not
      executed twice.
    - Failed result reports are kept in a bounded queue and retried before the
      next claim; the command itself is not lost while the cloud is down.
    """

    def __init__(self, cloud: RelayCloud, ir: IRController, settings: Settings) -> None:
        self._cloud = cloud
        self._ir = ir
        self._settings = settings
        self._seen: deque[str] = deque()
        self._seen_set: set[str] = set()
        self._pending_results: deque[
            tuple[str, int, bool, str, dict | None]
        ] = deque()
        # learn_start / learn_status が learning を返している間は、クラウドの
        # 取得間隔を短くする（既定 1 秒）。captured/timeout/idle/error で戻す。
        self._learning_active = False

    @property
    def pending_result_count(self) -> int:
        return len(self._pending_results)

    @property
    def learning_active(self) -> bool:
        return self._learning_active

    def next_poll_interval(self) -> float:
        if self._learning_active:
            return self._settings.learning_poll_interval_seconds
        return self._settings.poll_interval_seconds

    def run_once(self) -> int:
        """Flush old results, claim a batch, execute it, and report each result."""
        self._flush_pending_results()
        free_slots = (
            self._settings.max_pending_results - len(self._pending_results)
        )
        if free_slots <= 0:
            # Keep the results we have before taking more work; dropping them
            # would let the same command be claimed and sent again.
            logger.warning("result queue is full; not claiming new commands")
            return 0
        limit = min(self._settings.claim_limit, free_slots)
        commands = self._cloud.claim(
            self._settings.controller_id, limit, self._settings.claim_wait_seconds
        )
        # claimToStart は「応答を受けてから送信開始まで」。保留中（ロング
        # ポーリング）の待ちは backend 側の queueWaitMs に入るため、ここでは
        # 応答受信後の時間だけを測る。
        claimed_at = time.monotonic()
        executed = 0
        for command in commands:
            command_id = str(command.get("id") or "")
            if not command_id:
                logger.warning("claimed command without id; skipping")
                continue
            if command_id in self._seen_set:
                # A lease should prevent this. Sending again would double-execute,
                # so leave the original result untouched.
                logger.warning("command %s was claimed again; skipping", command_id)
                continue

            attempt = int(command.get("attempts") or 0)
            if attempt <= 0:
                logger.error("command %s has no attempt number; skipping", command_id)
                continue

            params = command.get("params")
            if not isinstance(params, dict):
                self._report(command_id, attempt, False, "command params are missing")
                self._remember(command_id)
                continue

            command_type = str(command.get("type") or "send")
            if command_type not in (
                "send",
                "learn_start",
                "learn_status",
                "learn_stop",
            ):
                self._report(
                    command_id,
                    attempt,
                    False,
                    f"unsupported command type: {command_type}",
                )
                self._remember(command_id)
                continue

            # Announce the execution first. The backend makes start idempotent,
            # so a lost response can be retried within the same lease; only then
            # do we call the device. If every attempt fails, do not execute and
            # let the lease expire (the backend re-queues commands that never
            # started).
            if not self._announce_start(command_id, attempt):
                continue

            send_started = time.monotonic()
            result: dict | None = None
            try:
                if command_type == "send":
                    self._ir.send(params)
                    success, error = True, ""
                else:
                    success, error, result = self._execute_learning(
                        command_type, params
                    )
            except Exception as exc:  # noqa: BLE001 - every command failure is reported
                success = False
                error = _ir_error_message(exc)
                if command_type in LEARNING_COMMAND_TYPES:
                    result = {"ok": False, "state": "error", "message": error}
                if command_type == "learn_start":
                    self._learning_active = False
            send_finished = time.monotonic()
            self._remember(command_id)
            if success:
                logger.info("executed command %s (%s)", command_id, command_type)
            else:
                logger.warning(
                    "failed to execute command %s (%s): %s",
                    command_id,
                    command_type,
                    error,
                )
            report_started = time.monotonic()
            self._report(command_id, attempt, success, error, result)
            report_finished = time.monotonic()
            # 端末への送信時間（sendMs）と結果報告の初回試行（reportMs）を分ける。
            # 報告は失敗時に後から再送されるため、再送待ちは reportMs に入れず、
            # backend の reportDelayMs を見る。
            logger.info(
                "command timing %s attempt=%d claimToStartMs=%d sendMs=%d reportMs=%d",
                command_id,
                attempt,
                int((send_started - claimed_at) * 1000),
                int((send_finished - send_started) * 1000),
                int((report_finished - report_started) * 1000),
            )
            executed += 1
        return executed

    def _execute_learning(
        self, command_type: str, params: dict
    ) -> tuple[bool, str, dict]:
        if command_type == "learn_start":
            response = self._ir.learn_start(params)
        elif command_type == "learn_status":
            response = self._ir.learn_status()
        else:
            response = self._ir.learn_stop()
        success, error, result = _learning_result(command_type, response)
        self._learning_active = success and result.get("state") == "learning"
        return success, error, result

    def run_forever(self, stop: Event) -> None:
        """Poll forever, backing off when the cloud is unreachable."""
        backoff = self.next_poll_interval()
        while not stop.is_set():
            try:
                executed = self.run_once()
                if executed:
                    logger.info("executed %d command(s)", executed)
                backoff = self.next_poll_interval()
                stop.wait(backoff)
            except CloudError as exc:
                logger.warning("cloud unavailable: %s; retrying in %.1fs", exc, backoff)
                stop.wait(backoff)
                backoff = min(backoff * 2, self._settings.max_backoff_seconds)

    def _report(
        self,
        command_id: str,
        attempt: int,
        success: bool,
        error: str,
        result: dict | None = None,
    ) -> None:
        try:
            self._cloud.report(command_id, attempt, success, error, result)
        except CloudError as exc:
            if exc.status in (404, 409):
                # Already completed (or no such command): retrying cannot change
                # the result, so stop occupying a result slot.
                logger.info("result for %s is final (HTTP %s); not retrying", command_id, exc.status)
                return
            logger.warning("result for %s not delivered: %s", command_id, exc)
            self._pending_results.append(
                (command_id, attempt, success, error, result)
            )

    def _announce_start(self, command_id: str, attempt: int) -> bool:
        for remaining in range(START_ATTEMPTS):
            try:
                self._cloud.start(command_id, attempt)
                return True
            except CloudError as exc:
                if exc.status in (404, 409):
                    logger.warning(
                        "start for %s was rejected (HTTP %s); not sending",
                        command_id,
                        exc.status,
                    )
                    return False
                logger.warning("could not announce send for %s: %s", command_id, exc)
                if remaining + 1 < START_ATTEMPTS:
                    time.sleep(START_RETRY_SECONDS)
        return False

    def _flush_pending_results(self) -> None:
        while self._pending_results:
            command_id, attempt, success, error, result = self._pending_results[0]
            try:
                self._cloud.report(command_id, attempt, success, error, result)
            except CloudError as exc:
                if exc.status in (404, 409):
                    logger.info(
                        "pending result for %s is final (HTTP %s); dropping",
                        command_id,
                        exc.status,
                    )
                    self._pending_results.popleft()
                    continue
                return
            self._pending_results.popleft()

    def _remember(self, command_id: str) -> None:
        self._seen.append(command_id)
        self._seen_set.add(command_id)
        while len(self._seen) > self._settings.seen_history:
            old = self._seen.popleft()
            self._seen_set.discard(old)
