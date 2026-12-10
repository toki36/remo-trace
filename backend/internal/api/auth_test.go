package api

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/config"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/events"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/executor"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/service"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/store"
)

const testDetectionPayload = `{"event_id":"event-auth-1","camera_id":"demo-camera-1","motion_code":"POSE_RIGHT_HAND_UP","confidence":0.93,"detected_at":"2026-08-05T12:00:00Z"}`

func newAuthTestServer(t *testing.T, auth AuthOptions) *httptest.Server {
	t.Helper()
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	logHub := events.NewLogHub()
	t.Cleanup(logHub.Close)
	appService := service.New(repository, executor.NewRegistry(&recordingExecutor{}), 5*time.Second, logHub)
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	return httptest.NewServer(NewWithAuth(repository, appService, logger, []string{"http://localhost:5173"}, logHub, auth))
}

func doRequest(t *testing.T, client *http.Client, method, url, body string, headers map[string]string) *http.Response {
	t.Helper()
	request, err := http.NewRequest(method, url, strings.NewReader(body))
	if err != nil {
		t.Fatalf("NewRequest() error = %v", err)
	}
	if body != "" {
		request.Header.Set("Content-Type", "application/json")
	}
	for key, value := range headers {
		request.Header.Set(key, value)
	}
	response, err := client.Do(request)
	if err != nil {
		t.Fatalf("request error = %v", err)
	}
	t.Cleanup(func() { response.Body.Close() })
	return response
}

func TestAPIRequiresLoginWhenAuthEnabled(t *testing.T) {
	server := newAuthTestServer(t, AuthOptions{
		Password:      "correct horse",
		SessionSecret: "0123456789abcdef",
		SessionTTL:    time.Hour,
	})
	client := server.Client()

	if response := doRequest(t, client, http.MethodGet, server.URL+"/api/cameras", "", nil); response.StatusCode != http.StatusUnauthorized {
		t.Fatalf("unauthenticated /api/cameras status = %d, want 401", response.StatusCode)
	}
	if response := doRequest(t, client, http.MethodGet, server.URL+"/healthz", "", nil); response.StatusCode != http.StatusOK {
		t.Fatalf("/healthz status = %d, want 200", response.StatusCode)
	}
	if response := doRequest(t, client, http.MethodGet, server.URL+"/api/healthz", "", nil); response.StatusCode != http.StatusOK {
		t.Fatalf("/api/healthz status = %d, want 200", response.StatusCode)
	}
	if response := doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"wrong"}`, nil); response.StatusCode != http.StatusUnauthorized {
		t.Fatalf("wrong password status = %d, want 401", response.StatusCode)
	}

	login := doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"correct horse"}`, nil)
	if login.StatusCode != http.StatusOK {
		t.Fatalf("login status = %d, want 200", login.StatusCode)
	}
	cookies := login.Cookies()
	if len(cookies) == 0 {
		t.Fatal("login did not set a cookie")
	}
	// セッション Cookie を付ければ管理 API が通る。
	authorized := http.Client{}
	request, err := http.NewRequest(http.MethodGet, server.URL+"/api/cameras", nil)
	if err != nil {
		t.Fatalf("NewRequest() error = %v", err)
	}
	request.AddCookie(cookies[0])
	response, err := authorized.Do(request)
	if err != nil {
		t.Fatalf("authorized request error = %v", err)
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		t.Fatalf("authorized /api/cameras status = %d, want 200", response.StatusCode)
	}

	// 改ざんした Cookie は拒否する。
	tampered := *cookies[0]
	tampered.Value += "0"
	request, err = http.NewRequest(http.MethodGet, server.URL+"/api/cameras", nil)
	if err != nil {
		t.Fatalf("NewRequest() error = %v", err)
	}
	request.AddCookie(&tampered)
	response, err = authorized.Do(request)
	if err != nil {
		t.Fatalf("tampered request error = %v", err)
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusUnauthorized {
		t.Fatalf("tampered cookie status = %d, want 401", response.StatusCode)
	}
}

func TestMeAndLogout(t *testing.T) {
	server := newAuthTestServer(t, AuthOptions{
		Password:      "secret",
		SessionSecret: "0123456789abcdef",
	})
	client := server.Client()

	anonymous := doRequest(t, client, http.MethodGet, server.URL+"/api/auth/me", "", nil)
	if anonymous.StatusCode != http.StatusOK || !bodyContains(t, anonymous, `"authenticated":false`) {
		t.Fatalf("anonymous /api/auth/me = %d %s", anonymous.StatusCode, readBody(t, anonymous))
	}

	login := doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"secret"}`, nil)
	cookies := login.Cookies()
	if len(cookies) == 0 {
		t.Fatal("login did not set a cookie")
	}
	request, _ := http.NewRequest(http.MethodGet, server.URL+"/api/auth/me", nil)
	request.AddCookie(cookies[0])
	response, err := client.Do(request)
	if err != nil {
		t.Fatalf("me request error = %v", err)
	}
	defer response.Body.Close()
	if !bodyContains(t, response, `"authenticated":true`) {
		t.Fatalf("authenticated /api/auth/me = %s", readBody(t, response))
	}
}

func TestInternalDetectionRequiresAPIKey(t *testing.T) {
	server := newAuthTestServer(t, AuthOptions{InternalAPIKey: "shared-key"})
	client := server.Client()

	if response := doRequest(t, client, http.MethodPost, server.URL+"/internal/detections", testDetectionPayload, nil); response.StatusCode != http.StatusUnauthorized {
		t.Fatalf("missing key status = %d, want 401", response.StatusCode)
	}
	if response := doRequest(t, client, http.MethodPost, server.URL+"/internal/detections", testDetectionPayload, map[string]string{"X-API-Key": "wrong"}); response.StatusCode != http.StatusUnauthorized {
		t.Fatalf("wrong key status = %d, want 401", response.StatusCode)
	}
	response := doRequest(t, client, http.MethodPost, server.URL+"/internal/detections", testDetectionPayload, map[string]string{"X-API-Key": "shared-key"})
	if response.StatusCode != http.StatusOK {
		t.Fatalf("valid key status = %d, body = %s", response.StatusCode, readBody(t, response))
	}
}

func TestAuthDisabledKeepsPreviousBehavior(t *testing.T) {
	server := newAuthTestServer(t, AuthOptions{})
	client := server.Client()

	if response := doRequest(t, client, http.MethodGet, server.URL+"/api/cameras", "", nil); response.StatusCode != http.StatusOK {
		t.Fatalf("/api/cameras status = %d, want 200", response.StatusCode)
	}
	if response := doRequest(t, client, http.MethodPost, server.URL+"/internal/detections", testDetectionPayload, nil); response.StatusCode != http.StatusOK {
		t.Fatalf("/internal/detections status = %d, want 200", response.StatusCode)
	}
}

func TestVerifySessionRejectsExpiredOrForgedValues(t *testing.T) {
	secret := "0123456789abcdef"
	expired := signSessionForTest(secret, time.Now().Add(-time.Minute))
	if verifySession(secret, expired, time.Now()) {
		t.Fatal("expired session was accepted")
	}
	valid := signSessionForTest(secret, time.Now().Add(time.Hour))
	if !verifySession(secret, valid, time.Now()) {
		t.Fatal("valid session was rejected")
	}
	if verifySession(secret, valid+"x", time.Now()) {
		t.Fatal("forged session was accepted")
	}
	if verifySession("another-secret-000", valid, time.Now()) {
		t.Fatal("session signed with another secret was accepted")
	}
}

func signSessionForTest(secret string, expires time.Time) string {
	payload := strconv.FormatInt(expires.Unix(), 10)
	mac := hmac.New(sha256.New, []byte(secret))
	mac.Write([]byte(payload))
	return payload + "." + hex.EncodeToString(mac.Sum(nil))
}

func bodyContains(t *testing.T, response *http.Response, want string) bool {
	t.Helper()
	return strings.Contains(readBody(t, response), want)
}

func readBody(t *testing.T, response *http.Response) string {
	t.Helper()
	body, err := io.ReadAll(response.Body)
	if err != nil {
		t.Fatalf("read body error = %v", err)
	}
	return string(body)
}

func TestLoginRateLimitUsesSignedClientIPThroughFront(t *testing.T) {
	server := newAuthTestServer(t, AuthOptions{
		Password:       "correct horse",
		SessionSecret:  "0123456789abcdef",
		SessionTTL:     time.Hour,
		InternalAPIKey: "proxy-shared-key",
	})
	client := server.Client()
	headersFor := func(ip string) map[string]string {
		// front は実ブラウザ IP を X-Client-IP に入れ、共有鍵を付ける。
		// backend の Cloud Run は XFF の右端に front の IP を足す。
		return map[string]string{
			"X-Proxy-Secret":  "proxy-shared-key",
			"X-Client-IP":     ip,
			"X-Forwarded-For": ip + ", 34.146.10.20",
		}
	}

	// クライアント A を制限まで失敗させる。
	for attempt := 0; attempt < loginFailureLimit; attempt++ {
		response := doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"wrong"}`, headersFor("203.0.113.20"))
		if attempt < loginFailureLimit-1 && response.StatusCode != http.StatusUnauthorized {
			t.Fatalf("client A failure %d status = %d, want 401", attempt+1, response.StatusCode)
		}
	}
	if blocked := doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"wrong"}`, headersFor("203.0.113.20")); blocked.StatusCode != http.StatusTooManyRequests {
		t.Fatalf("client A status = %d, want 429", blocked.StatusCode)
	}

	// 同じ front 経由でもクライアント B は締め出されない。
	if other := doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"wrong"}`, headersFor("203.0.113.21")); other.StatusCode != http.StatusUnauthorized {
		t.Fatalf("client B status = %d, want 401", other.StatusCode)
	}
	if login := doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"correct horse"}`, headersFor("203.0.113.21")); login.StatusCode != http.StatusOK {
		t.Fatalf("client B login status = %d, want 200", login.StatusCode)
	}
}

func TestLoginRateLimitIgnoresSpoofedProxyHeaders(t *testing.T) {
	server := newAuthTestServer(t, AuthOptions{
		Password:       "correct horse",
		SessionSecret:  "0123456789abcdef",
		SessionTTL:     time.Hour,
		InternalAPIKey: "proxy-shared-key",
	})
	client := server.Client()

	// 共有鍵を知らない直叩きが X-Client-IP を毎回変えても、右端の実 IP で数える。
	for attempt := 0; attempt < loginFailureLimit; attempt++ {
		response := doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"wrong"}`, map[string]string{
			"X-Proxy-Secret":  "guess",
			"X-Client-IP":     "203.0.113." + strconv.Itoa(100+attempt),
			"X-Forwarded-For": "34.146.10.20",
		})
		if attempt < loginFailureLimit-1 && response.StatusCode != http.StatusUnauthorized {
			t.Fatalf("failure %d status = %d, want 401", attempt+1, response.StatusCode)
		}
	}
	if blocked := doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"wrong"}`, map[string]string{
		"X-Proxy-Secret":  "guess",
		"X-Client-IP":     "203.0.113.200",
		"X-Forwarded-For": "34.146.10.20",
	}); blocked.StatusCode != http.StatusTooManyRequests {
		t.Fatalf("spoofed headers status = %d, want 429", blocked.StatusCode)
	}
}

func TestLoginRateLimitReadsLastForwardedForLine(t *testing.T) {
	server := newAuthTestServer(t, AuthOptions{
		Password:      "correct horse",
		SessionSecret: "0123456789abcdef",
		SessionTTL:    time.Hour,
	})
	client := server.Client()

	// 1 行目（偽装）を毎回変え、2 行目の実 IP で 5 回失敗させる。
	for attempt := 0; attempt < loginFailureLimit; attempt++ {
		request, err := http.NewRequest(http.MethodPost, server.URL+"/api/auth/login", strings.NewReader(`{"password":"wrong"}`))
		if err != nil {
			t.Fatalf("NewRequest error = %v", err)
		}
		request.Header.Set("Content-Type", "application/json")
		request.Header.Add("X-Forwarded-For", "198.51.100."+strconv.Itoa(attempt+1))
		request.Header.Add("X-Forwarded-For", "203.0.113.10")
		response, err := client.Do(request)
		if err != nil {
			t.Fatalf("request error = %v", err)
		}
		response.Body.Close()
		if attempt == loginFailureLimit-1 && response.StatusCode != http.StatusTooManyRequests {
			t.Fatalf("5th failure status = %d, want 429", response.StatusCode)
		}
	}
}

func TestLoginLimiterBlocksResetsAndExpires(t *testing.T) {
	now := time.Date(2026, 12, 3, 12, 0, 0, 0, time.UTC)
	limiter := newLoginLimiter(5, 5*time.Minute, 100)
	key := "203.0.113.10"

	for attempt := 1; attempt <= 4; attempt++ {
		if wait := limiter.recordFailure(now, key); wait != 0 {
			t.Fatalf("failure %d wait = %v, want 0", attempt, wait)
		}
	}
	if wait := limiter.recordFailure(now, key); wait <= 0 {
		t.Fatalf("5th failure wait = %v, want blocking", wait)
	}
	if wait := limiter.retryAfter(now, key); wait <= 0 {
		t.Fatalf("retryAfter = %v, want blocking", wait)
	}
	// 別のクライアントは影響を受けない。
	if wait := limiter.retryAfter(now, "203.0.113.11"); wait != 0 {
		t.Fatalf("other client retryAfter = %v, want 0", wait)
	}
	// 成功時はそのクライアントだけリセットされる。
	limiter.reset(key)
	if wait := limiter.retryAfter(now, key); wait != 0 {
		t.Fatalf("retryAfter after reset = %v, want 0", wait)
	}
	if wait := limiter.recordFailure(now, key); wait != 0 {
		t.Fatalf("failure after reset wait = %v, want 0", wait)
	}

	// 期限が過ぎると解除され、記録も残らない。
	now = now.Add(5*time.Minute + time.Second)
	if wait := limiter.retryAfter(now, key); wait != 0 {
		t.Fatalf("retryAfter after window = %v, want 0", wait)
	}
	limiter.mu.Lock()
	entries := len(limiter.entries)
	limiter.mu.Unlock()
	if entries != 0 {
		t.Fatalf("limiter kept %d clients after the window, want 0", entries)
	}
}

func TestLoginRateLimitBlocksAfterRepeatedFailures(t *testing.T) {
	server := newAuthTestServer(t, AuthOptions{
		Password:      "correct horse",
		SessionSecret: "0123456789abcdef",
		SessionTTL:    time.Hour,
	})
	client := server.Client()

	// 左側に偽の IP を足しても、右端（Cloud Run が足す実 IP）が同じなら回避できない。
	for attempt := 1; attempt < loginFailureLimit; attempt++ {
		response := doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"wrong"}`, map[string]string{
			"X-Forwarded-For": "198.51.100." + strconv.Itoa(attempt) + ", 203.0.113.10",
		})
		if response.StatusCode != http.StatusUnauthorized {
			t.Fatalf("failure %d status = %d, want 401", attempt, response.StatusCode)
		}
	}

	blocked := doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"wrong"}`, map[string]string{
		"X-Forwarded-For": "192.0.2.1, 203.0.113.10",
	})
	if blocked.StatusCode != http.StatusTooManyRequests {
		t.Fatalf("limited status = %d, want 429", blocked.StatusCode)
	}
	if retryAfter := blocked.Header.Get("Retry-After"); retryAfter == "" {
		t.Fatal("429 response has no Retry-After header")
	}

	// 制限中は正しいパスワードでも 429 を優先する。
	correct := doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"correct horse"}`, map[string]string{
		"X-Forwarded-For": "203.0.113.10",
	})
	if correct.StatusCode != http.StatusTooManyRequests {
		t.Fatalf("correct password while limited = %d, want 429", correct.StatusCode)
	}
}

func TestLoginRateLimitIsPerClient(t *testing.T) {
	server := newAuthTestServer(t, AuthOptions{
		Password:      "correct horse",
		SessionSecret: "0123456789abcdef",
		SessionTTL:    time.Hour,
	})
	client := server.Client()

	// クライアント A を制限まで失敗させる。
	for attempt := 1; attempt <= loginFailureLimit; attempt++ {
		doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"wrong"}`, map[string]string{
			"X-Forwarded-For": "203.0.113.20",
		})
	}
	if blocked := doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"wrong"}`, map[string]string{
		"X-Forwarded-For": "203.0.113.20",
	}); blocked.StatusCode != http.StatusTooManyRequests {
		t.Fatalf("client A status = %d, want 429", blocked.StatusCode)
	}

	// クライアント B は 401 のままで、正しいパスワードならログインできる。
	if other := doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"wrong"}`, map[string]string{
		"X-Forwarded-For": "203.0.113.21",
	}); other.StatusCode != http.StatusUnauthorized {
		t.Fatalf("client B status = %d, want 401", other.StatusCode)
	}
	if login := doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"correct horse"}`, map[string]string{
		"X-Forwarded-For": "203.0.113.21",
	}); login.StatusCode != http.StatusOK {
		t.Fatalf("client B login status = %d, want 200", login.StatusCode)
	}
}

func TestLoginRateLimitHasGlobalCap(t *testing.T) {
	server := newAuthTestServer(t, AuthOptions{
		Password:      "correct horse",
		SessionSecret: "0123456789abcdef",
		SessionTTL:    time.Hour,
	})
	client := server.Client()

	// 1 クライアント 5 回までなので、10 クライアントで全体上限 50 に達する。
	for i := 0; i < 10; i++ {
		ip := "203.0.113." + strconv.Itoa(100+i)
		for attempt := 0; attempt < loginFailureLimit; attempt++ {
			doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"wrong"}`, map[string]string{
				"X-Forwarded-For": ip,
			})
		}
	}

	// まだ失敗していないクライアントでも、全体上限で 429 になる。
	blocked := doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"correct horse"}`, map[string]string{
		"X-Forwarded-For": "203.0.113.250",
	})
	if blocked.StatusCode != http.StatusTooManyRequests {
		t.Fatalf("global limit status = %d, want 429", blocked.StatusCode)
	}
	if retryAfter := blocked.Header.Get("Retry-After"); retryAfter == "" {
		t.Fatal("global 429 response has no Retry-After header")
	}
}

func TestLoginLimiterBoundsEntries(t *testing.T) {
	now := time.Date(2026, 12, 3, 12, 0, 0, 0, time.UTC)
	limiter := newLoginLimiter(5, 5*time.Minute, 3)

	for i := 0; i < 10; i++ {
		limiter.recordFailure(now, "203.0.113."+strconv.Itoa(i))
	}

	limiter.mu.Lock()
	entries := len(limiter.entries)
	limiter.mu.Unlock()
	if entries > 3 {
		t.Fatalf("limiter kept %d clients, want at most 3", entries)
	}
}

func TestLoginSuccessResetsFailureCount(t *testing.T) {
	server := newAuthTestServer(t, AuthOptions{
		Password:      "correct horse",
		SessionSecret: "0123456789abcdef",
		SessionTTL:    time.Hour,
	})
	client := server.Client()

	for attempt := 1; attempt < loginFailureLimit; attempt++ {
		response := doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"wrong"}`, nil)
		if response.StatusCode != http.StatusUnauthorized {
			t.Fatalf("failure %d status = %d, want 401", attempt, response.StatusCode)
		}
	}
	if login := doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"correct horse"}`, nil); login.StatusCode != http.StatusOK {
		t.Fatalf("login status = %d, want 200", login.StatusCode)
	}

	// 成功でリセットされているので、4 回目の失敗までは 401 のまま。
	for attempt := 1; attempt < loginFailureLimit; attempt++ {
		response := doRequest(t, client, http.MethodPost, server.URL+"/api/auth/login", `{"password":"wrong"}`, nil)
		if response.StatusCode != http.StatusUnauthorized {
			t.Fatalf("failure after reset %d status = %d, want 401", attempt, response.StatusCode)
		}
	}
}

func TestInternalAPIKeyWithTrailingNewlineMatchesHeader(t *testing.T) {
	// Secret Manager の値に末尾改行が残っていても、HTTP ヘッダー（改行を含められない）と
	// 一致して検出イベントを受理する。設定の読み込み（trim）から通しで確認する。
	t.Setenv("TUYA_DRY_RUN", "true")
	t.Setenv("INTERNAL_API_KEY", "shared-key\n")
	cfg, err := config.Load()
	if err != nil {
		t.Fatalf("config.Load() error = %v", err)
	}
	server := newAuthTestServer(t, AuthOptions{InternalAPIKey: cfg.Auth.InternalAPIKey})
	client := server.Client()

	response := doRequest(t, client, http.MethodPost, server.URL+"/internal/detections", testDetectionPayload, map[string]string{"X-API-Key": "shared-key"})
	if response.StatusCode != http.StatusOK {
		t.Fatalf("valid key status = %d, want 200", response.StatusCode)
	}
}

func TestInternalMotionsRequiresAPIKey(t *testing.T) {
	server := newAuthTestServer(t, AuthOptions{InternalAPIKey: "shared-key"})
	client := server.Client()

	if response := doRequest(t, client, http.MethodGet, server.URL+"/internal/motions", "", nil); response.StatusCode != http.StatusUnauthorized {
		t.Fatalf("missing key status = %d, want 401", response.StatusCode)
	}
	response := doRequest(t, client, http.MethodGet, server.URL+"/internal/motions", "", map[string]string{"X-API-Key": "shared-key"})
	if response.StatusCode != http.StatusOK {
		t.Fatalf("valid key status = %d, body = %s", response.StatusCode, readBody(t, response))
	}
	body := readBody(t, response)
	if !strings.Contains(body, `"code":"MOTION_CLAP"`) || !strings.Contains(body, `"isEnabled":false`) {
		t.Fatalf("internal motions body = %s, want code and isEnabled", body)
	}
}
