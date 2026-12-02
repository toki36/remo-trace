"""HTTP clients for the cloud relay API and the local IR controller."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable

UrlOpener = Callable[..., object]


class CloudError(RuntimeError):
    """The cloud API could not claim or report a command."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class IRRequestError(RuntimeError):
    """The IR controller did not accept or send the signal."""


def _post(
    opener: UrlOpener,
    url: str,
    body: dict,
    headers: dict[str, str],
    timeout: float,
) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", **headers},
    )
    try:
        with opener(request, timeout=timeout) as response:  # type: ignore[union-attr]
            raw = response.read()
    except urllib.error.HTTPError as error:  # includes 401/409 from the devices
        detail = error.read().decode("utf-8", errors="replace")
        raise CloudError(f"HTTP {error.code}: {detail}", status=error.code) from error
    except OSError as error:
        raise CloudError(str(error)) from error
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError as error:
        raise CloudError("response is not JSON") from error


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

    def claim(self, controller_id: str, limit: int) -> list[dict]:
        payload = _post(
            self._opener,
            f"{self._base_url}/api/relay/ir/commands/claim",
            {"controllerId": controller_id, "limit": limit},
            self._headers,
            self._timeout,
        )
        commands = payload.get("commands")
        if not isinstance(commands, list):
            raise CloudError("claim response has no commands list")
        return commands

    def start(self, command_id: str, attempt: int) -> None:
        """Announce that the relay is about to send this command."""
        _post(
            self._opener,
            f"{self._base_url}/api/relay/ir/commands/{command_id}/start",
            {"attempt": attempt},
            self._headers,
            self._timeout,
        )

    def report(
        self, command_id: str, attempt: int, success: bool, error: str = ""
    ) -> None:
        body: dict = {"attempt": attempt, "success": success}
        if error:
            body["error"] = error
        _post(
            self._opener,
            f"{self._base_url}/api/relay/ir/commands/{command_id}/result",
            body,
            self._headers,
            self._timeout,
        )


class IRController:
    """Sends a stored IR action to the controller as /api/send/signal."""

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

    def send(self, params: dict) -> None:
        signal = params.get("signal")
        if not isinstance(signal, dict):
            raise IRRequestError("command params have no signal")
        repeat = params.get("repeat", 1)
        headers = {"X-API-Key": self._api_key} if self._api_key else {}
        try:
            response = _post(
                self._opener,
                f"{self._base_url}/api/send/signal",
                {"signal": signal, "repeat": repeat},
                headers,
                self._timeout,
            )
        except CloudError as error:  # same transport rules, IR wording
            raise IRRequestError(str(error)) from error
        if response.get("ok") is False or response.get("sent") is False:
            raise IRRequestError(
                str(response.get("message") or response.get("code") or "IR send failed")
            )
