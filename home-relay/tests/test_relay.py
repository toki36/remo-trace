from __future__ import annotations

import json
import logging
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from home_relay.clients import IRController, RelayCloud
from home_relay.config import ConfigurationError, Settings
from home_relay.relay import HomeRelay

TOKEN = "relay-secret"


class _CloudState:
    def __init__(self, commands: list[dict]) -> None:
        self.commands = commands
        self.reports: list[dict] = []
        self.fail_reports = 0
        self.claims = 0
        self.claim_waits: list[int | None] = []
        self.claim_limits: list[int] = []
        self.claim_times: list[float] = []
        self.report_delay = 0.0
        self.claim_delay = 0.0
        self.starts: list[dict] = []
        self.fail_starts = 0
        self.report_409 = 0


class _IRState:
    def __init__(
        self,
        fail: bool = False,
        learn_start: dict | tuple[int, dict] | None = None,
        learn_status: list[dict | tuple[int, dict]] | None = None,
        learn_stop: dict | tuple[int, dict] | None = None,
    ) -> None:
        self.sends: list[dict] = []
        self.send_delay = 0.0
        self.send_finished: list[float] = []
        self.fail = fail
        self.learn_calls: list[dict] = []
        self.learn_start_response = (
            {"ok": True, "state": "learning"}
            if learn_start is None
            else learn_start
        )
        self.learn_status_responses = list(
            [{"ok": True, "state": "idle"}]
            if learn_status is None
            else learn_status
        )
        self.learn_stop_response = (
            {"ok": True, "state": "idle"} if learn_stop is None else learn_stop
        )


def _response(spec: dict | tuple[int, dict]) -> tuple[int, dict]:
    if isinstance(spec, tuple):
        return spec
    return 200, spec


def _cloud_handler(state: _CloudState):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - http.server API
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
            if self.headers.get("X-Relay-Token") != TOKEN:
                self._json(401, {"error": "invalid relay token"})
                return
            if self.path.endswith("/claim"):
                state.claims += 1
                state.claim_waits.append(body.get("waitSeconds"))
                limit = int(body.get("limit", 5))
                state.claim_limits.append(limit)
                commands = state.commands[:limit]
                state.commands = state.commands[limit:]
                if state.claim_delay > 0:
                    time.sleep(state.claim_delay)
                state.claim_times.append(time.monotonic())
                self._json(200, {"commands": commands})
                return
            if self.path.endswith("/start"):
                if state.fail_starts > 0:
                    state.fail_starts -= 1
                    self._json(500, {"error": "temporary"})
                    return
                command_id = self.path.split("/")[-2]
                state.starts.append({"id": command_id, **body})
                self._json(200, {"ok": True})
                return
            if "/result" in self.path:
                if state.report_409 > 0:
                    state.report_409 -= 1
                    self._json(409, {"error": "stale attempt"})
                    return
                if state.fail_reports > 0:
                    state.fail_reports -= 1
                    self._json(500, {"error": "temporary"})
                    return
                command_id = self.path.split("/")[-2]
                state.reports.append({"id": command_id, **body})
                if state.report_delay > 0:
                    time.sleep(state.report_delay)
                self._json(200, {"ok": True})
                return
            self._json(404, {"error": "not found"})

        def _json(self, status: int, payload: dict) -> None:
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args) -> None:
            return

    return Handler


def _ir_handler(state: _IRState):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server API
            if self.path == "/api/learn/status":
                state.learn_calls.append(
                    {
                        "method": "GET",
                        "path": self.path,
                        "body": None,
                        "key": self.headers.get("X-API-Key"),
                    }
                )
                if len(state.learn_status_responses) > 1:
                    spec = state.learn_status_responses.pop(0)
                else:
                    spec = state.learn_status_responses[0]
                self._json(*_response(spec))
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802 - http.server API
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
            if self.path == "/api/learn/start":
                state.learn_calls.append(
                    {
                        "method": "POST",
                        "path": self.path,
                        "body": body,
                        "key": self.headers.get("X-API-Key"),
                    }
                )
                self._json(*_response(state.learn_start_response))
                return
            if self.path == "/api/learn/stop":
                state.learn_calls.append(
                    {
                        "method": "POST",
                        "path": self.path,
                        "body": body,
                        "key": self.headers.get("X-API-Key"),
                    }
                )
                self._json(*_response(state.learn_stop_response))
                return
            state.sends.append({"path": self.path, "body": body, "key": self.headers.get("X-API-Key")})
            if state.send_delay > 0:
                time.sleep(state.send_delay)
            state.send_finished.append(time.monotonic())
            if state.fail:
                self._json(503, {"ok": False, "message": "controller busy"})
                return
            self._json(200, {"ok": True, "state": "idle", "sent": True})

        def _json(self, status: int, payload: dict) -> None:
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args) -> None:
            return

    return Handler


def _serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def servers():
    servers: list[ThreadingHTTPServer] = []
    yield servers
    for server in servers:
        server.shutdown()


def _settings(
    cloud_port: int, ir_port: int, max_pending_results: int = 100
) -> Settings:
    return Settings(
        cloud_api_url=f"http://127.0.0.1:{cloud_port}",
        relay_token=TOKEN,
        ir_controller_url=f"http://127.0.0.1:{ir_port}",
        ir_api_key="dev-mock-ir-key",
        poll_interval_seconds=0.01,
        request_timeout_seconds=2.0,
        max_backoff_seconds=0.05,
        claim_limit=5,
        max_pending_results=max_pending_results,
    )


def _command(command_id: str = "ir-1") -> dict:
    return {
        "id": command_id,
        "controllerId": "main-ir",
        "attempts": 1,
        "actionName": "冷房 ON",
        "params": {
            "controllerId": "main-ir",
            "signal": {"protocol": "NEC", "bits": 32, "code": "0x20DF10EF", "carrierHz": 38000},
            "repeat": 1,
        },
    }


def _learn_command(command_id: str, command_type: str, params: dict) -> dict:
    return {
        "id": command_id,
        "controllerId": "main-ir",
        "attempts": 1,
        "actionName": "赤外線学習",
        "type": command_type,
        "params": params,
    }


def _relay(
    servers,
    cloud_state: _CloudState,
    ir_state: _IRState,
    max_pending_results: int = 100,
) -> HomeRelay:
    cloud = _serve(_cloud_handler(cloud_state))
    ir = _serve(_ir_handler(ir_state))
    servers.extend([cloud, ir])
    settings = _settings(
        cloud.server_address[1],
        ir.server_address[1],
        max_pending_results=max_pending_results,
    )
    return HomeRelay(
        RelayCloud(settings.cloud_api_url, TOKEN, timeout=2.0),
        IRController(settings.ir_controller_url, settings.ir_api_key, timeout=2.0),
        settings,
    )


def test_run_once_sends_signal_and_reports_success(servers) -> None:
    cloud_state = _CloudState([_command()])
    ir_state = _IRState()
    relay = _relay(servers, cloud_state, ir_state)

    assert relay.run_once() == 1

    assert len(ir_state.sends) == 1
    sent = ir_state.sends[0]
    assert sent["path"] == "/api/send/signal"
    assert sent["key"] == "dev-mock-ir-key"
    assert sent["body"]["signal"]["code"] == "0x20DF10EF"
    assert sent["body"]["repeat"] == 1
    assert "controllerId" not in sent["body"]
    assert cloud_state.reports == [{"id": "ir-1", "attempt": 1, "success": True}]


def test_ir_failure_is_reported(servers) -> None:
    cloud_state = _CloudState([_command()])
    ir_state = _IRState(fail=True)
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()

    assert cloud_state.reports[0]["id"] == "ir-1"
    assert cloud_state.reports[0]["success"] is False
    assert "503" in cloud_state.reports[0]["error"]


def test_learn_start_calls_esp32_and_reports_learning(servers) -> None:
    cloud_state = _CloudState(
        [
            _learn_command(
                "learn-1",
                "learn_start",
                {"controllerId": "main-ir", "timeoutSeconds": 45},
            )
        ]
    )
    ir_state = _IRState()
    relay = _relay(servers, cloud_state, ir_state)

    assert relay.run_once() == 1

    assert cloud_state.starts == [{"id": "learn-1", "attempt": 1}]
    assert len(ir_state.learn_calls) == 1
    call = ir_state.learn_calls[0]
    assert call["method"] == "POST"
    assert call["path"] == "/api/learn/start"
    assert call["body"] == {"mode": "single", "timeoutSeconds": 45}
    assert call["key"] == "dev-mock-ir-key"
    assert cloud_state.reports == [
        {
            "id": "learn-1",
            "attempt": 1,
            "success": True,
            "result": {"ok": True, "state": "learning"},
        }
    ]
    assert relay.learning_active is True
    assert relay.next_poll_interval() == 1.0


def test_learn_status_capture_preserves_fields(servers) -> None:
    capture = {
        "captureId": "capture-42",
        "isRepeat": False,
        "signal": {
            "protocol": "NEC",
            "bits": 32,
            "code": "0x00FF18E7",
            "address": "0x00FF",
            "command": "0x18",
            "raw": [9000, 4500, 560, 560],
            "carrierHz": 38000,
        },
    }
    cloud_state = _CloudState(
        [_learn_command("learn-2", "learn_status", {"controllerId": "main-ir"})]
    )
    ir_state = _IRState(
        learn_status=[{"ok": True, "state": "captured", "capture": capture}]
    )
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()

    report = cloud_state.reports[0]
    assert report["success"] is True
    assert report["result"]["state"] == "captured"
    assert report["result"]["capture"] == capture
    assert ir_state.learn_calls[0]["method"] == "GET"
    assert ir_state.learn_calls[0]["path"] == "/api/learn/status"
    assert relay.learning_active is False
    assert relay.next_poll_interval() == 0.01


def test_learn_status_captured_without_capture_is_failure(servers) -> None:
    cloud_state = _CloudState(
        [_learn_command("learn-no-capture", "learn_status", {"controllerId": "main-ir"})]
    )
    ir_state = _IRState(learn_status=[{"ok": True, "state": "captured"}])
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()

    report = cloud_state.reports[0]
    assert report["success"] is False
    assert report["result"]["state"] == "error"
    assert report["result"]["message"] == "invalid infrared capture"
    assert "capture" not in report["result"]


def test_learn_status_captured_without_signal_is_failure(servers) -> None:
    cloud_state = _CloudState(
        [_learn_command("learn-no-signal", "learn_status", {"controllerId": "main-ir"})]
    )
    ir_state = _IRState(
        learn_status=[
            {
                "ok": True,
                "state": "captured",
                "capture": {"captureId": "capture-1", "isRepeat": False},
            }
        ]
    )
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()

    report = cloud_state.reports[0]
    assert report["success"] is False
    assert report["result"]["state"] == "error"
    assert report["result"]["message"] == "invalid infrared capture"
    assert "capture" not in report["result"]


def test_learn_status_captured_ok_false_is_failure(servers) -> None:
    capture = {
        "captureId": "capture-ok-false",
        "isRepeat": False,
        "signal": {"protocol": "NEC", "bits": 32, "code": "0x00FF18E7"},
    }
    cloud_state = _CloudState(
        [
            _learn_command(
                "learn-captured-ok-false",
                "learn_status",
                {"controllerId": "main-ir"},
            )
        ]
    )
    ir_state = _IRState(
        learn_status=[{"ok": False, "state": "captured", "capture": capture}]
    )
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()

    report = cloud_state.reports[0]
    assert report["success"] is False
    assert report["result"]["state"] == "error"
    assert report["result"]["message"] == "unexpected learning response"
    assert "capture" not in report["result"]


def test_learn_status_learning_ok_false_is_failure(servers) -> None:
    cloud_state = _CloudState(
        [
            _learn_command(
                "learn-learning-ok-false",
                "learn_status",
                {"controllerId": "main-ir"},
            )
        ]
    )
    ir_state = _IRState(learn_status=[{"ok": False, "state": "learning"}])
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()

    report = cloud_state.reports[0]
    assert report["success"] is False
    assert report["result"]["state"] == "error"
    assert report["result"]["message"] == "unexpected learning response"


def test_learn_status_idle_is_failure_and_keeps_state(servers) -> None:
    cloud_state = _CloudState(
        [_learn_command("learn-idle", "learn_status", {"controllerId": "main-ir"})]
    )
    ir_state = _IRState(learn_status=[{"ok": True, "state": "idle"}])
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()

    report = cloud_state.reports[0]
    assert report["success"] is False
    assert report["result"]["state"] == "idle"
    assert report["result"]["message"] == (
        "infrared controller left learning mode without a capture"
    )


def test_learn_status_timeout_is_reported(servers) -> None:
    cloud_state = _CloudState(
        [_learn_command("learn-3", "learn_status", {"controllerId": "main-ir"})]
    )
    ir_state = _IRState(
        learn_status=[
            (
                408,
                {
                    "ok": False,
                    "state": "timeout",
                    "error": "learn_timeout",
                    "message": "No infrared signal was received before timeout",
                },
            )
        ]
    )
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()

    report = cloud_state.reports[0]
    assert report["success"] is False
    assert report["error"] == "infrared learning timed out"
    assert report["result"]["ok"] is False
    assert report["result"]["state"] == "timeout"
    assert report["result"]["message"] == "infrared learning timed out"
    assert relay.learning_active is False


def test_learn_status_empty_408_is_timeout_failure(servers) -> None:
    cloud_state = _CloudState(
        [_learn_command("learn-408", "learn_status", {"controllerId": "main-ir"})]
    )
    ir_state = _IRState(learn_status=[(408, {})])
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()

    report = cloud_state.reports[0]
    assert report["success"] is False
    assert report["error"] == "infrared learning timed out"
    assert report["result"] == {
        "ok": False,
        "state": "timeout",
        "message": "infrared learning timed out",
    }


def test_learn_status_empty_200_is_failure(servers) -> None:
    cloud_state = _CloudState(
        [_learn_command("learn-empty", "learn_status", {"controllerId": "main-ir"})]
    )
    ir_state = _IRState(learn_status=[{}])
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()

    report = cloud_state.reports[0]
    assert report["success"] is False
    assert report["error"] == "unexpected learning response"
    assert report["result"] == {
        "ok": False,
        "state": "error",
        "message": "unexpected learning response",
    }


def test_learn_start_empty_response_is_failure(servers) -> None:
    cloud_state = _CloudState(
        [
            _learn_command(
                "learn-start-empty",
                "learn_start",
                {"controllerId": "main-ir", "timeoutSeconds": 30},
            )
        ]
    )
    ir_state = _IRState(learn_start={})
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()

    report = cloud_state.reports[0]
    assert report["success"] is False
    assert report["result"]["state"] == "error"
    assert relay.learning_active is False


def test_learn_stop_after_start_returns_to_normal_poll(servers) -> None:
    cloud_state = _CloudState(
        [
            _learn_command(
                "learn-4",
                "learn_start",
                {"controllerId": "main-ir", "timeoutSeconds": 30},
            ),
            _learn_command("learn-5", "learn_stop", {"controllerId": "main-ir"}),
        ]
    )
    ir_state = _IRState()
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()

    assert [call["path"] for call in ir_state.learn_calls] == [
        "/api/learn/start",
        "/api/learn/stop",
    ]
    assert ir_state.learn_calls[1]["body"] == {}
    assert cloud_state.reports[1]["result"] == {"ok": True, "state": "idle"}
    assert relay.learning_active is False
    assert relay.next_poll_interval() == 0.01


def test_learn_start_failure_is_reported(servers) -> None:
    cloud_state = _CloudState(
        [
            _learn_command(
                "learn-6",
                "learn_start",
                {"controllerId": "main-ir", "timeoutSeconds": 30},
            )
        ]
    )
    ir_state = _IRState(learn_start=(503, {"ok": False, "message": "controller busy"}))
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()

    report = cloud_state.reports[0]
    assert report["success"] is False
    assert "503" in report["error"]
    assert report["result"] == {
        "ok": False,
        "state": "error",
        "message": "IR controller returned HTTP 503",
    }
    assert relay.learning_active is False


def test_http_error_body_is_not_logged_or_reported(servers, caplog) -> None:
    secret_body = "raw-signal-body-should-not-appear"
    cloud_state = _CloudState(
        [
            _learn_command(
                "learn-body",
                "learn_start",
                {"controllerId": "main-ir", "timeoutSeconds": 30},
            )
        ]
    )
    ir_state = _IRState(
        learn_start=(503, {"ok": False, "message": secret_body, "signal": secret_body})
    )
    relay = _relay(servers, cloud_state, ir_state)

    with caplog.at_level(logging.WARNING):
        relay.run_once()

    report = cloud_state.reports[0]
    assert report["error"] == "IR controller returned HTTP 503"
    assert secret_body not in json.dumps(report)
    assert secret_body not in caplog.text


def test_learning_poll_interval_setting() -> None:
    base = {
        "CLOUD_API_URL": "http://cloud",
        "RELAY_TOKEN": "t",
        "IR_CONTROLLER_URL": "http://ir",
    }
    assert Settings.from_env(base).learning_poll_interval_seconds == 1.0
    custom = Settings.from_env(
        {**base, "LEARNING_POLL_INTERVAL_SECONDS": "0.5"}
    )
    assert custom.learning_poll_interval_seconds == 0.5
    with pytest.raises(
        ConfigurationError, match="LEARNING_POLL_INTERVAL_SECONDS"
    ):
        Settings.from_env({**base, "LEARNING_POLL_INTERVAL_SECONDS": "0"})


def test_duplicate_claim_is_not_executed_twice(servers) -> None:
    cloud_state = _CloudState([_command(), _command()])
    ir_state = _IRState()
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()
    relay.run_once()

    assert len(ir_state.sends) == 1
    assert [report["success"] for report in cloud_state.reports] == [True]


def test_failed_result_report_is_retried_before_next_claim(servers) -> None:
    cloud_state = _CloudState([_command()])
    cloud_state.fail_reports = 1
    ir_state = _IRState()
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()
    assert relay.pending_result_count == 1
    assert cloud_state.reports == []

    relay.run_once()
    assert relay.pending_result_count == 0
    assert cloud_state.reports == [{"id": "ir-1", "attempt": 1, "success": True}]
    assert len(ir_state.sends) == 1


def test_settings_require_cloud_token_and_ir() -> None:
    with pytest.raises(ConfigurationError, match="CLOUD_API_URL"):
        Settings.from_env({})
    with pytest.raises(ConfigurationError, match="RELAY_TOKEN"):
        Settings.from_env({"CLOUD_API_URL": "http://cloud"})
    with pytest.raises(ConfigurationError, match="IR_CONTROLLER_URL"):
        Settings.from_env({"CLOUD_API_URL": "http://cloud", "RELAY_TOKEN": "t"})


def test_full_result_queue_stops_new_claims(servers) -> None:
    cloud_state = _CloudState([_command("ir-1"), _command("ir-2")])
    cloud_state.fail_reports = 10
    ir_state = _IRState()
    relay = _relay(servers, cloud_state, ir_state, max_pending_results=1)

    relay.run_once()
    assert len(ir_state.sends) == 1
    assert relay.pending_result_count == 1
    assert cloud_state.claims == 1

    # No free slot for another result: do not claim the second command.
    relay.run_once()
    assert len(ir_state.sends) == 1
    assert cloud_state.claims == 1
    assert relay.pending_result_count == 1

    # Once the result can be stored, flush it and process the second command.
    cloud_state.fail_reports = 0
    relay.run_once()
    assert relay.pending_result_count == 0
    assert cloud_state.claims == 2
    assert len(ir_state.sends) == 2
    assert [report["id"] for report in cloud_state.reports] == ["ir-1", "ir-2"]


def test_send_is_announced_before_ir(servers) -> None:
    cloud_state = _CloudState([_command()])
    ir_state = _IRState()
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()

    assert cloud_state.starts == [{"id": "ir-1", "attempt": 1}]
    assert len(ir_state.sends) == 1


def test_lost_start_response_is_retried_within_the_lease(servers) -> None:
    cloud_state = _CloudState([_command()])
    cloud_state.fail_starts = 1
    ir_state = _IRState()
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()

    assert len(cloud_state.starts) == 1
    assert len(ir_state.sends) == 1
    assert cloud_state.reports[0]["success"] is True


def test_failed_start_does_not_send(servers) -> None:
    cloud_state = _CloudState([_command()])
    cloud_state.fail_starts = 3
    ir_state = _IRState()
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()

    assert cloud_state.starts == []
    assert ir_state.sends == []
    assert cloud_state.reports == []


def test_pending_result_is_dropped_on_conflict(servers) -> None:
    cloud_state = _CloudState([_command()])
    cloud_state.fail_reports = 1
    ir_state = _IRState()
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()
    assert relay.pending_result_count == 1

    # The first report was actually stored; the retry returns 409 and must be
    # treated as final instead of occupying a result slot forever.
    cloud_state.report_409 = 1
    relay.run_once()
    assert relay.pending_result_count == 0


def test_conflicting_result_is_not_retried(servers) -> None:
    cloud_state = _CloudState([_command()])
    cloud_state.report_409 = 1
    ir_state = _IRState()
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()

    assert relay.pending_result_count == 0
    assert cloud_state.reports == []


def test_claim_wait_setting() -> None:
    base = {
        "CLOUD_API_URL": "http://cloud",
        "RELAY_TOKEN": "t",
        "IR_CONTROLLER_URL": "http://ir",
    }
    assert Settings.from_env(base).claim_wait_seconds == 20
    assert Settings.from_env(base).poll_interval_seconds == 0.2
    custom = Settings.from_env({**base, "CLAIM_WAIT_SECONDS": "0"})
    assert custom.claim_wait_seconds == 0
    with pytest.raises(ConfigurationError, match="CLAIM_WAIT_SECONDS"):
        Settings.from_env({**base, "CLAIM_WAIT_SECONDS": "26"})
    with pytest.raises(ConfigurationError, match="CLAIM_WAIT_SECONDS"):
        Settings.from_env({**base, "CLAIM_WAIT_SECONDS": "-1"})


def test_claim_request_uses_long_poll(servers) -> None:
    cloud_state = _CloudState([])
    ir_state = _IRState()
    relay = _relay(servers, cloud_state, ir_state)

    relay.run_once()

    assert cloud_state.claim_waits == [20]


class _RecordingOpener:
    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.requests: list[tuple[str, dict, float]] = []

    def __call__(self, request, timeout=None):
        body = json.loads(request.data or b"{}")
        self.requests.append((request.full_url, body, timeout))
        payload = self.payload

        class _Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(payload).encode()

        return _Response()


def test_claim_extends_timeout_for_long_poll() -> None:
    opener = _RecordingOpener({"commands": []})
    cloud = RelayCloud(
        "http://cloud", TOKEN, timeout=10.0, opener=opener
    )

    cloud.claim("main-ir", 5, wait_seconds=20)

    url, body, timeout = opener.requests[0]
    assert url.endswith("/api/relay/ir/commands/claim")
    assert body["waitSeconds"] == 20
    assert timeout == 30.0


def test_claim_omits_wait_when_disabled() -> None:
    opener = _RecordingOpener({"commands": []})
    cloud = RelayCloud(
        "http://cloud", TOKEN, timeout=10.0, opener=opener
    )

    cloud.claim("main-ir", 5, wait_seconds=0)

    _, body, timeout = opener.requests[0]
    assert "waitSeconds" not in body
    assert timeout == 10.0


def test_command_timing_separates_send_from_result_report(servers, caplog) -> None:
    cloud_state = _CloudState([_command()])
    cloud_state.report_delay = 0.35
    # claim の応答を350ms保留しても、その待ちは claimToStartMs に入れない。
    cloud_state.claim_delay = 0.35
    ir_state = _IRState()
    ir_state.send_delay = 0.1
    relay = _relay(servers, cloud_state, ir_state)

    with caplog.at_level(logging.INFO):
        relay.run_once()

    match = re.search(
        r"command timing ir-1 attempt=1 claimToStartMs=(\d+) sendMs=(\d+) reportMs=(\d+)",
        caplog.text,
    )
    assert match is not None, caplog.text
    claim_to_start_ms, send_ms, report_ms = (int(value) for value in match.groups())
    # 端末への送信は約100ms。結果報告の350msは sendMs に混ぜない。
    assert 80 <= send_ms < 350
    assert report_ms >= 300
    # claim の保留350msは、応答受信後から測る claimToStartMs に入らない。
    assert claim_to_start_ms < 300
    # 模擬中継の claim 応答から端末の送信完了までは1秒未満。
    claim_to_send_ms = (
        ir_state.send_finished[0] - cloud_state.claim_times[0]
    ) * 1000
    assert claim_to_send_ms < 1000
    assert claim_to_start_ms < 1000


def test_claim_asks_for_batch_and_executes_the_single_send_returned(servers) -> None:
    """backend は send を最新1件だけ返す（最新優先）。

    中継役は設定どおりまとめて要求し（学習命令も同じ応答で受け取る）、
    返ってきた1件だけを送って、追加の claim をしない。
    """
    cloud_state = _CloudState([_command("ir-latest")])
    ir_state = _IRState()
    relay = _relay(servers, cloud_state, ir_state)

    assert relay.run_once() == 1

    assert cloud_state.claims == 1
    assert cloud_state.claim_limits == [5]
    assert len(ir_state.sends) == 1
    assert [report["id"] for report in cloud_state.reports] == ["ir-latest"]
