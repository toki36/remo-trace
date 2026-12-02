from __future__ import annotations

import json
import threading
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
        self.starts: list[dict] = []
        self.fail_starts = 0
        self.report_409 = 0


class _IRState:
    def __init__(self, fail: bool = False) -> None:
        self.sends: list[dict] = []
        self.fail = fail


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
                limit = int(body.get("limit", 5))
                commands = state.commands[:limit]
                state.commands = state.commands[limit:]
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
        def do_POST(self) -> None:  # noqa: N802 - http.server API
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
            state.sends.append({"path": self.path, "body": body, "key": self.headers.get("X-API-Key")})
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
