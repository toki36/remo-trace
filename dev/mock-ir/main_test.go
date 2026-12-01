package main

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

type fakeClock struct {
	t time.Time
}

func (c *fakeClock) Now() time.Time          { return c.t }
func (c *fakeClock) Advance(d time.Duration) { c.t = c.t.Add(d) }

func newTestServer(delay time.Duration) (*server, *fakeClock, http.Handler) {
	clock := &fakeClock{t: time.Date(2026, 12, 1, 0, 0, 0, 0, time.UTC)}
	s := &server{
		apiKey:       "test-key",
		captureDelay: delay,
		phase:        phaseNone,
		now:          clock.Now,
	}
	return s, clock, s.routes()
}

func call(t *testing.T, h http.Handler, method, path string, body any) (int, map[string]any) {
	t.Helper()
	var reader io.Reader
	if body != nil {
		raw, err := json.Marshal(body)
		if err != nil {
			t.Fatalf("marshal body: %v", err)
		}
		reader = bytes.NewReader(raw)
	}
	req := httptest.NewRequest(method, path, reader)
	req.Header.Set("X-API-Key", "test-key")
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	payload := map[string]any{}
	if rec.Body.Len() > 0 {
		if err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
			t.Fatalf("%s %s: decode response: %v", method, path, err)
		}
	}
	return rec.Code, payload
}

func startLearning(t *testing.T, h http.Handler, seconds int) {
	t.Helper()
	code, body := call(t, h, http.MethodPost, "/api/learn/start", map[string]any{"mode": "single", "timeoutSeconds": seconds})
	if code != http.StatusOK || body["state"] != stateLearning {
		t.Fatalf("learn/start = %d %v, want 200 learning", code, body)
	}
}

func sendSignal(t *testing.T, h http.Handler) (int, map[string]any) {
	t.Helper()
	return call(t, h, http.MethodPost, "/api/send/signal", map[string]any{
		"signal": map[string]any{"protocol": "NEC", "bits": 32, "code": "0x00FF18E7", "carrierHz": 38000},
		"repeat": 1,
	})
}

func captureID(t *testing.T, body map[string]any) string {
	t.Helper()
	raw, ok := body["capture"].(map[string]any)
	if !ok {
		t.Fatalf("capture is missing: %v", body)
	}
	id, _ := raw["captureId"].(string)
	if id == "" {
		t.Fatalf("captureId is missing: %v", body)
	}
	return id
}

// 状態確認をしないまま期限を過ぎても、送信が 409 にならないこと。
// 既定の受信1秒・期限5秒では、期限時点で受信は成立している。
func TestSendAfterDeadlineWithoutStatus(t *testing.T) {
	_, clock, h := newTestServer(time.Second)
	startLearning(t, h, 5)
	clock.Advance(5300 * time.Millisecond)

	code, body := sendSignal(t, h)
	if code != http.StatusOK || body["sent"] != true {
		t.Fatalf("send after deadline = %d %v, want 200 sent", code, body)
	}
	// 期限前に成立した受信は、後から取得できる。
	code, body = call(t, h, http.MethodGet, "/api/learn/status", nil)
	if code != http.StatusOK || body["state"] != stateCaptured {
		t.Fatalf("status after send = %d %v, want 200 captured", code, body)
	}
	if id := captureID(t, body); id != "capture-1" {
		t.Fatalf("captureId = %q, want capture-1", id)
	}
}

// 状態確認をしないまま期限を過ぎても、health が学習中のままにならないこと。
func TestHealthAfterDeadlineWithoutStatus(t *testing.T) {
	_, clock, h := newTestServer(10 * time.Second) // 受信しない設定
	startLearning(t, h, 5)

	code, body := call(t, h, http.MethodGet, "/api/health", nil)
	if code != http.StatusOK || body["state"] != stateLearning {
		t.Fatalf("health while learning = %d %v, want learning", code, body)
	}

	clock.Advance(5300 * time.Millisecond)
	code, body = call(t, h, http.MethodGet, "/api/health", nil)
	if code != http.StatusOK || body["state"] != stateIdle {
		t.Fatalf("health after deadline = %d %v, want idle", code, body)
	}
}

// 期限を過ぎた後の status は state: timeout を返し、次は idle に戻ること。
func TestTimeoutResponseIncludesState(t *testing.T) {
	_, clock, h := newTestServer(10 * time.Second) // 受信が期限前に成立しない設定
	startLearning(t, h, 5)
	clock.Advance(5300 * time.Millisecond)

	code, body := call(t, h, http.MethodGet, "/api/learn/status", nil)
	if code != http.StatusRequestTimeout || body["state"] != stateTimeout {
		t.Fatalf("status after timeout = %d %v, want 408 timeout", code, body)
	}

	code, body = call(t, h, http.MethodGet, "/api/learn/status", nil)
	if code != http.StatusOK || body["state"] != stateIdle {
		t.Fatalf("second status = %d %v, want 200 idle", code, body)
	}
}

// 受信が成立しないまま期限を過ぎても、status を呼ばずに送信できること。
// 送信が先に起きても、タイムアウトの通知は次の status で1回だけ返す。
func TestSendAfterTimeoutWithoutCapture(t *testing.T) {
	_, clock, h := newTestServer(10 * time.Second)
	startLearning(t, h, 5)
	clock.Advance(5300 * time.Millisecond)

	code, body := sendSignal(t, h)
	if code != http.StatusOK || body["sent"] != true {
		t.Fatalf("send after timeout = %d %v, want 200 sent", code, body)
	}
	code, body = call(t, h, http.MethodGet, "/api/learn/status", nil)
	if code != http.StatusRequestTimeout || body["state"] != stateTimeout {
		t.Fatalf("status after send = %d %v, want 408 timeout", code, body)
	}
	code, body = call(t, h, http.MethodGet, "/api/learn/status", nil)
	if code != http.StatusOK || body["state"] != stateIdle {
		t.Fatalf("second status after send = %d %v, want 200 idle", code, body)
	}
}

// 送信しても受信結果が消えないこと。
func TestCaptureSurvivesSend(t *testing.T) {
	_, clock, h := newTestServer(time.Second)
	startLearning(t, h, 5)
	clock.Advance(1500 * time.Millisecond)

	code, body := call(t, h, http.MethodGet, "/api/learn/status", nil)
	if code != http.StatusOK || body["state"] != stateCaptured {
		t.Fatalf("status = %d %v, want captured", code, body)
	}
	first := captureID(t, body)

	if code, body := sendSignal(t, h); code != http.StatusOK {
		t.Fatalf("send = %d %v, want 200", code, body)
	}

	code, body = call(t, h, http.MethodGet, "/api/learn/status", nil)
	if code != http.StatusOK || body["state"] != stateCaptured {
		t.Fatalf("status after send = %d %v, want captured", code, body)
	}
	if id := captureID(t, body); id != first {
		t.Fatalf("captureId changed after send: %q -> %q", first, id)
	}
}

// 学習中（期限内）の送信は 409 のままであること。
func TestSendDuringLearningConflicts(t *testing.T) {
	_, clock, h := newTestServer(time.Second)
	startLearning(t, h, 5)
	clock.Advance(500 * time.Millisecond)

	if code, body := sendSignal(t, h); code != http.StatusConflict {
		t.Fatalf("send while learning = %d %v, want 409", code, body)
	}
	if code, body := call(t, h, http.MethodPost, "/api/test/ir", map[string]any{}); code != http.StatusConflict {
		t.Fatalf("test/ir while learning = %d %v, want 409", code, body)
	}
}

// 期限を過ぎていれば、status を呼ばなくても次の学習を開始できること。
func TestStartLearningAfterDeadlineWithoutStatus(t *testing.T) {
	_, clock, h := newTestServer(time.Second)
	startLearning(t, h, 5)
	clock.Advance(5300 * time.Millisecond)

	code, body := call(t, h, http.MethodPost, "/api/learn/start", map[string]any{"mode": "single", "timeoutSeconds": 5})
	if code != http.StatusOK || body["state"] != stateLearning {
		t.Fatalf("second learn/start = %d %v, want 200 learning", code, body)
	}
}

// 期限を過ぎていれば、status を呼ばなくても test/ir が通ること。
func TestTestIRAfterDeadlineWithoutStatus(t *testing.T) {
	_, clock, h := newTestServer(10 * time.Second)
	startLearning(t, h, 5)
	clock.Advance(5300 * time.Millisecond)

	if code, body := call(t, h, http.MethodPost, "/api/test/ir", map[string]any{}); code != http.StatusOK {
		t.Fatalf("test/ir after deadline = %d %v, want 200", code, body)
	}
}

func TestStopIsIdempotent(t *testing.T) {
	_, clock, h := newTestServer(time.Second)
	startLearning(t, h, 5)
	clock.Advance(1500 * time.Millisecond)

	for i := 0; i < 2; i++ {
		code, body := call(t, h, http.MethodPost, "/api/learn/stop", map[string]any{})
		if code != http.StatusOK || body["state"] != stateIdle {
			t.Fatalf("stop #%d = %d %v, want 200 idle", i+1, code, body)
		}
	}
}

func TestUnauthorizedWithoutKey(t *testing.T) {
	_, _, h := newTestServer(time.Second)
	req := httptest.NewRequest(http.MethodGet, "/api/health", nil)
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("health without key = %d, want 401", rec.Code)
	}
}
