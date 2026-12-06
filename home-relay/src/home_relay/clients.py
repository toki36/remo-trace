"""HTTP clients for the cloud relay API and the local IR controller."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

UrlOpener = Callable[..., object]


class CloudError(RuntimeError):
    """The cloud API could not claim or report a command."""

    def __init__(
        self,
        message: str,
        status: int | None = None,
        payload: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.payload = payload


class IRRequestError(RuntimeError):
    """The IR controller did not accept or send the signal."""

    def __init__(
        self,
        message: str,
        status: int | None = None,
        payload: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.payload = payload


class IRValidationError(IRRequestError):
    """A local command or configuration problem (not an HTTP/transport error)."""


def _request(
    opener: UrlOpener,
    url: str,
    method: str,
    body: dict | None,
    headers: dict[str, str],
    timeout: float,
) -> dict:
    data = None if body is None else json.dumps(body).encode("utf-8")
    request_headers = dict(headers)
    if data is not None:
        request_headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers=request_headers,
    )
    try:
        with opener(request, timeout=timeout) as response:  # type: ignore[union-attr]
            raw = response.read()
    except urllib.error.HTTPError as error:  # includes 401/408/409 from the devices
        detail = error.read().decode("utf-8", errors="replace")
        payload = _parse_payload(detail)
        # 本文は外部由来の未検証データなので、例外メッセージには載せない。
        raise CloudError(
            f"HTTP {error.code}", status=error.code, payload=payload
        ) from error
    except OSError as error:
        raise CloudError(str(error)) from error
    if not raw:
        return {}
    payload = _parse_payload(raw.decode("utf-8", errors="replace"))
    if payload is None:
        raise CloudError("response is not JSON")
    return payload


def _parse_payload(raw: str) -> dict | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _post(
    opener: UrlOpener,
    url: str,
    body: dict,
    headers: dict[str, str],
    timeout: float,
) -> dict:
    return _request(opener, url, "POST", body, headers, timeout)


class RelayCloud:
    """Talks to the backend relay endpoints with the shared relay token."""

    def __init__(
        self,
        base_url: str,
        relay_token: str,
        *,
        timeout: float = 10.0,
        opener: UrlOpener = urllib.request.urlopen,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._headers = {"X-Relay-Token": relay_token}
        self._timeout = timeout
        self._opener = opener

    def claim(
        self, controller_id: str, limit: int, wait_seconds: int = 0
    ) -> list[dict]:
        body: dict = {"controllerId": controller_id, "limit": limit}
        if wait_seconds > 0:
            body["waitSeconds"] = wait_seconds
        # 長いポーリングでは、保留時間の分だけこのリクエストの期限を延ばす。
        timeout = self._timeout + max(0, wait_seconds)
        payload = _post(
            self._opener,
            f"{self._base_url}/api/relay/ir/commands/claim",
            body,
            self._headers,
            timeout,
        )
        commands = payload.get("commands")
        if not isinstance(commands, list):
            raise CloudError("claim response has no commands list")
        return commands

    def start(self, command_id: str, attempt: int) -> None:
        """Announce that the relay is about to execute this command."""
        _post(
            self._opener,
            f"{self._base_url}/api/relay/ir/commands/{command_id}/start",
            {"attempt": attempt},
            self._headers,
            self._timeout,
        )

    def report(
        self,
        command_id: str,
        attempt: int,
        success: bool,
        error: str = "",
        result: dict | None = None,
    ) -> None:
        body: dict[str, Any] = {"attempt": attempt, "success": success}
        if error:
            body["error"] = error
        if result is not None:
            body["result"] = result
        _post(
            self._opener,
            f"{self._base_url}/api/relay/ir/commands/{command_id}/result",
            body,
            self._headers,
            self._timeout,
        )


class IRController:
    """Calls the local IR controller (send and learning APIs)."""

    def __init__(
        self,
        base_url: str,
        api_key: str = "",
        *,
        timeout: float = 10.0,
        opener: UrlOpener = urllib.request.urlopen,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._timeout = timeout
        self._opener = opener

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        headers = {"X-API-Key": self._api_key} if self._api_key else {}
        try:
            return _request(
                self._opener,
                f"{self._base_url}{path}",
                method,
                body,
                headers,
                self._timeout,
            )
        except CloudError as error:  # same transport rules, IR wording
            raise IRRequestError(
                str(error), status=error.status, payload=error.payload
            ) from error

    def send(self, params: dict) -> None:
        signal = params.get("signal")
        if not isinstance(signal, dict):
            raise IRValidationError("command params have no signal")
        repeat = params.get("repeat", 1)
        response = self._call(
            "POST",
            "/api/send/signal",
            {"signal": signal, "repeat": repeat},
        )
        if response.get("ok") is False or response.get("sent") is False:
            # デバイス本文の message は外部由来なのでそのまま出さない。
            raise IRRequestError("IR send failed")

    def learn_start(self, params: dict) -> dict:
        timeout = params.get("timeoutSeconds", 30)
        if isinstance(timeout, bool):
            raise IRValidationError("timeoutSeconds must be between 5 and 120")
        try:
            timeout = int(timeout)
        except (TypeError, ValueError) as exc:
            raise IRValidationError(
                "timeoutSeconds must be between 5 and 120"
            ) from exc
        if not 5 <= timeout <= 120:
            raise IRValidationError("timeoutSeconds must be between 5 and 120")
        return self._call(
            "POST",
            "/api/learn/start",
            {"mode": "single", "timeoutSeconds": timeout},
        )

    def learn_status(self) -> dict:
        try:
            return self._call("GET", "/api/learn/status")
        except IRRequestError as error:
            # ESP32 はタイムアウトを HTTP 408 で返すことがある（契約 §8）。
            # 本文の内容には依存せず、常に timeout の失敗として返す。
            if error.status == 408:
                return {
                    "ok": False,
                    "state": "timeout",
                    "message": "infrared learning timed out",
                }
            raise

    def learn_stop(self) -> dict:
        return self._call("POST", "/api/learn/stop", {})
