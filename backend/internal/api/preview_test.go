package api

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"strconv"
	"strings"
	"testing"
	"time"
)

const testPreviewURL = "wss://recognition.example/preview"

func TestPreviewTokenIsDisabledWithoutConfiguration(t *testing.T) {
	cases := []struct {
		name string
		auth AuthOptions
	}{
		{name: "no settings", auth: AuthOptions{}},
		{name: "url only", auth: AuthOptions{PreviewURL: testPreviewURL}},
		{name: "key only", auth: AuthOptions{InternalAPIKey: "shared-key"}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			server := newAuthTestServer(t, tc.auth)
			response := doRequest(t, server.Client(), http.MethodPost, server.URL+"/api/preview/token", "", nil)
			if response.StatusCode != http.StatusServiceUnavailable {
				t.Fatalf("status = %d, want 503", response.StatusCode)
			}
			if body := readBody(t, response); !strings.Contains(body, "live preview is not configured") {
				t.Fatalf("body = %s", body)
			}
		})
	}
}

func TestPreviewTokenIsDisabledWhenLoginIsDisabled(t *testing.T) {
	// 認証を無効にしたままプレビューを公開すると、誰でも視聴できる。
	// requireSession は通過するため、ハンドラで 503 にする。
	server := newAuthTestServer(t, AuthOptions{
		InternalAPIKey: "shared-key",
		PreviewURL:     testPreviewURL,
	})
	response := doRequest(t, server.Client(), http.MethodPost, server.URL+"/api/preview/token", "", nil)
	if response.StatusCode != http.StatusServiceUnavailable {
		t.Fatalf("status = %d, want 503", response.StatusCode)
	}
	if body := readBody(t, response); !strings.Contains(body, "live preview requires login") {
		t.Fatalf("body = %s", body)
	}
}

func TestPreviewTokenIsIssuedWhenConfigured(t *testing.T) {
	server := newAuthTestServer(t, AuthOptions{
		Password:       "correct horse",
		SessionSecret:  "0123456789abcdef",
		SessionTTL:     time.Hour,
		InternalAPIKey: "shared-key",
		PreviewURL:     testPreviewURL,
	})
	client := server.Client()
	cookies := loginForPreviewTest(t, client, server.URL)
	response := doRequest(t, client, http.MethodPost, server.URL+"/api/preview/token", "", cookies)
	if response.StatusCode != http.StatusOK {
		t.Fatalf("status = %d, body = %s", response.StatusCode, readBody(t, response))
	}
	var body struct {
		Token      string `json:"token"`
		URL        string `json:"url"`
		ExpiresAt  string `json:"expiresAt"`
		TTLSeconds int    `json:"ttlSeconds"`
	}
	if err := json.NewDecoder(response.Body).Decode(&body); err != nil {
		t.Fatalf("decode error = %v", err)
	}
	if body.URL != testPreviewURL {
		t.Fatalf("url = %q, want %q", body.URL, testPreviewURL)
	}
	if body.TTLSeconds != int(previewTokenTTL.Seconds()) {
		t.Fatalf("ttlSeconds = %d", body.TTLSeconds)
	}
	expires, err := time.Parse(time.RFC3339, body.ExpiresAt)
	if err != nil {
		t.Fatalf("expiresAt = %q: %v", body.ExpiresAt, err)
	}
	if remaining := time.Until(expires); remaining < 30*time.Second || remaining > previewTokenTTL+5*time.Second {
		t.Fatalf("token lifetime = %v, want about %v", remaining, previewTokenTTL)
	}
	parts := strings.Split(body.Token, ".")
	if len(parts) != 3 || parts[0] != "v1" || parts[1] != strconv.FormatInt(expires.Unix(), 10) {
		t.Fatalf("token = %q", body.Token)
	}
	expected := hmac.New(sha256.New, []byte("shared-key"))
	expected.Write([]byte("v1." + parts[1]))
	if parts[2] != hex.EncodeToString(expected.Sum(nil)) {
		t.Fatal("token signature does not use INTERNAL_API_KEY")
	}
}

func TestPreviewTokenRequiresLoginWhenAuthEnabled(t *testing.T) {
	server := newAuthTestServer(t, AuthOptions{
		Password:       "correct horse",
		SessionSecret:  "0123456789abcdef",
		SessionTTL:     time.Hour,
		InternalAPIKey: "shared-key",
		PreviewURL:     testPreviewURL,
	})
	response := doRequest(t, server.Client(), http.MethodPost, server.URL+"/api/preview/token", "", nil)
	if response.StatusCode != http.StatusUnauthorized {
		t.Fatalf("status = %d, want 401", response.StatusCode)
	}
}

func TestMintPreviewTokenRejectsTampering(t *testing.T) {
	now := time.Date(2026, 12, 10, 3, 0, 0, 0, time.UTC)
	token, expires := mintPreviewToken("shared-key", now, previewTokenTTL)
	if !expires.Equal(now.Add(previewTokenTTL)) {
		t.Fatalf("expires = %v", expires)
	}
	parts := strings.Split(token, ".")
	if len(parts) != 3 {
		t.Fatalf("token = %q", token)
	}
	payload := parts[0] + "." + parts[1]
	if previewSignature("shared-key", payload) != parts[2] {
		t.Fatal("signature mismatch")
	}
	if previewSignature("another-key", payload) == parts[2] {
		t.Fatal("another key produced the same signature")
	}
}

// loginForPreviewTest は画面ログインを行い、セッション Cookie をヘッダーで返す。
func loginForPreviewTest(t *testing.T, client *http.Client, baseURL string) map[string]string {
	t.Helper()
	response := doRequest(t, client, http.MethodPost, baseURL+"/api/auth/login", `{"password":"correct horse"}`, nil)
	if response.StatusCode != http.StatusOK {
		t.Fatalf("login status = %d", response.StatusCode)
	}
	for _, cookie := range response.Cookies() {
		if cookie.Name == sessionCookieName {
			return map[string]string{"Cookie": cookie.Name + "=" + cookie.Value}
		}
	}
	t.Fatal("session cookie was not set")
	return nil
}
