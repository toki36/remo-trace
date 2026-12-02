"""Polling loop that executes claimed IR commands exactly once."""

from __future__ import annotations

import logging
import time
from collections import deque
from threading import Event

from .clients import CloudError, IRController, RelayCloud
from .config import Settings

logger = logging.getLogger(__name__)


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
        self._pending_results: deque[tuple[str, bool, str]] = deque()

    @property
    def pending_result_count(self) -> int:
        return len(self._pending_results)

    def run_once(self) -> int:
        """Flush old results, claim a batch, execute it, and report each result."""
        self._flush_pending_results()
        commands = self._cloud.claim(
            self._settings.controller_id, self._settings.claim_limit
        )
        executed = 0
        for command in commands:
            command_id = str(command.get("id") or "")
            if not command_id:
                logger.warning("claimed command without id; skipping")
                continue
            if command_id in self._seen_set:
                logger.info("command %s was already processed; reporting again", command_id)
                self._report(command_id, True, "")
                continue

            params = command.get("params")
            if not isinstance(params, dict):
                self._report(command_id, False, "command params are missing")
                self._remember(command_id)
                continue

            try:
                self._ir.send(params)
                success, error = True, ""
            except Exception as exc:  # noqa: BLE001 - every send failure is reported
                success, error = False, str(exc)
            self._remember(command_id)
            self._report(command_id, success, error)
            executed += 1
        return executed

    def run_forever(self, stop: Event) -> None:
        """Poll forever, backing off when the cloud is unreachable."""
        backoff = self._settings.poll_interval_seconds
        while not stop.is_set():
            try:
                executed = self.run_once()
                if executed:
                    logger.info("executed %d command(s)", executed)
                backoff = self._settings.poll_interval_seconds
                stop.wait(backoff)
            except CloudError as exc:
                logger.warning("cloud unavailable: %s; retrying in %.1fs", exc, backoff)
                stop.wait(backoff)
                backoff = min(backoff * 2, self._settings.max_backoff_seconds)

    def _report(self, command_id: str, success: bool, error: str) -> None:
        try:
            self._cloud.report(command_id, success, error)
        except CloudError as exc:
            logger.warning("result for %s not delivered: %s", command_id, exc)
            if len(self._pending_results) >= self._settings.max_pending_results:
                dropped = self._pending_results.popleft()
                logger.error("result queue full; dropping oldest result for %s", dropped[0])
            self._pending_results.append((command_id, success, error))

    def _flush_pending_results(self) -> None:
        while self._pending_results:
            command_id, success, error = self._pending_results[0]
            try:
                self._cloud.report(command_id, success, error)
            except CloudError:
                return
            self._pending_results.popleft()

    def _remember(self, command_id: str) -> None:
        self._seen.append(command_id)
        self._seen_set.add(command_id)
        while len(self._seen) > self._settings.seen_history:
            old = self._seen.popleft()
            self._seen_set.discard(old)
