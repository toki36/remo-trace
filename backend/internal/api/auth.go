package api

import (
	"crypto/hmac"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/labstack/echo/v4"
)

const (
	// sessionCookieName はログイン後のセッション Cookie。
	sessionCookieName = "remo_session"
	// internalAPIKeyHeader は家の recognition が検出イベントを送る時の鍵。
	internalAPIKeyHeader = "X-API-Key"
	// relayTokenHeader は家の中継役が IR コマンドを取得・報告する時の鍵。
	relayTokenHeader  = "X-Relay-Token"
	defaultSessionTTL = 12 * time.Hour
)

// AuthOptions は認証の設定。Password が空なら認証は無効（ローカル開発）。
// InternalAPIKey が空なら /internal/detections は鍵なしで受け付ける。
type AuthOptions struct {
	Password       string
	SessionSecret  string
	SessionTTL     time.Duration
	InternalAPIKey string
	// RelayToken が空なら中継役向け API は無効（503）。
	RelayToken string
}

// Enabled は画面ログインを要求するかどうか。
func (o AuthOptions) Enabled() bool { return o.Password != "" }

func (o AuthOptions) ttl() time.Duration {
	if o.SessionTTL <= 0 {
		return defaultSessionTTL
	}
	return o.SessionTTL
}

// requireSession は /api/* をログイン済みの利用者だけに許可する。
func (h *Handler) requireSession(next echo.HandlerFunc) echo.HandlerFunc {
	if !h.auth.Enabled() {
		return next
	}
	return func(c echo.Context) error {
		if !h.hasSession(c) {
			return echo.NewHTTPError(http.StatusUnauthorized, "login required")
		}
		return next(c)
	}
}

// requireInternalAPIKey は /internal/detections の共有鍵を確認する。
func (h *Handler) requireInternalAPIKey(next echo.HandlerFunc) echo.HandlerFunc {
	if h.auth.InternalAPIKey == "" {
		return next
	}
	return func(c echo.Context) error {
		provided := c.Request().Header.Get(internalAPIKeyHeader)
		if !constantTimeEqual(provided, h.auth.InternalAPIKey) {
			return echo.NewHTTPError(http.StatusUnauthorized, "invalid API key")
		}
		return next(c)
	}
}

// requireRelayToken は家の中継役だけに IR コマンド API を許可する。
// トークン未設定の環境では、誤って公開しないよう 503 で無効にする。
func (h *Handler) requireRelayToken(next echo.HandlerFunc) echo.HandlerFunc {
	return func(c echo.Context) error {
		if h.auth.RelayToken == "" {
			return echo.NewHTTPError(http.StatusServiceUnavailable, "home relay is not configured")
		}
		provided := c.Request().Header.Get(relayTokenHeader)
		if !constantTimeEqual(provided, h.auth.RelayToken) {
			return echo.NewHTTPError(http.StatusUnauthorized, "invalid relay token")
		}
		return next(c)
	}
}

func (h *Handler) hasSession(c echo.Context) bool {
	if !h.auth.Enabled() {
		return true
	}
	cookie, err := c.Cookie(sessionCookieName)
	if err != nil || cookie.Value == "" {
		return false
	}
	return verifySession(h.auth.SessionSecret, cookie.Value, time.Now())
}

func (h *Handler) login(c echo.Context) error {
	if !h.auth.Enabled() {
		// 認証が無効な環境では、画面はそのまま使える。
		return c.JSON(http.StatusOK, map[string]any{"authenticated": true, "authEnabled": false})
	}
	var input struct {
		Password string `json:"password"`
	}
	if err := bindStrict(c, &input); err != nil {
		return err
	}
	if !constantTimeEqual(input.Password, h.auth.Password) {
		return echo.NewHTTPError(http.StatusUnauthorized, "invalid password")
	}
	expires := time.Now().Add(h.auth.ttl())
	mac := hmac.New(sha256.New, []byte(h.auth.SessionSecret))
	mac.Write([]byte(strconv.FormatInt(expires.Unix(), 10)))
	value := strconv.FormatInt(expires.Unix(), 10) + "." + hex.EncodeToString(mac.Sum(nil))
	http.SetCookie(c.Response(), &http.Cookie{
		Name:     sessionCookieName,
		Value:    value,
		Path:     "/",
		HttpOnly: true,
		Secure:   isHTTPS(c),
		SameSite: http.SameSiteLaxMode,
		MaxAge:   int(h.auth.ttl().Seconds()),
	})
	return c.JSON(http.StatusOK, map[string]any{"authenticated": true, "authEnabled": true})
}

func (h *Handler) logout(c echo.Context) error {
	http.SetCookie(c.Response(), &http.Cookie{
		Name:     sessionCookieName,
		Value:    "",
		Path:     "/",
		HttpOnly: true,
		Secure:   isHTTPS(c),
		SameSite: http.SameSiteLaxMode,
		MaxAge:   -1,
	})
	return c.JSON(http.StatusOK, map[string]any{"authenticated": false})
}

// me はログイン状態を返す。認証が無効な環境では true。
func (h *Handler) me(c echo.Context) error {
	authenticated := h.hasSession(c)
	return c.JSON(http.StatusOK, map[string]any{
		"authenticated": authenticated,
		"authEnabled":   h.auth.Enabled(),
	})
}

// verifySession は署名と有効期限を確認する。値は「期限(Unix 秒).HMAC」。
func verifySession(secret, value string, now time.Time) bool {
	payload, signature, ok := strings.Cut(value, ".")
	if !ok || payload == "" || signature == "" {
		return false
	}
	mac := hmac.New(sha256.New, []byte(secret))
	mac.Write([]byte(payload))
	expected := hex.EncodeToString(mac.Sum(nil))
	if !constantTimeEqual(signature, expected) {
		return false
	}
	expires, err := strconv.ParseInt(payload, 10, 64)
	if err != nil {
		return false
	}
	return now.Unix() < expires
}

func constantTimeEqual(a, b string) bool {
	return subtle.ConstantTimeCompare([]byte(a), []byte(b)) == 1
}

// isHTTPS は Cloud Run などのリバースプロキシ越しでも HTTPS を判定する。
func isHTTPS(c echo.Context) bool {
	return c.Request().TLS != nil || strings.EqualFold(c.Request().Header.Get("X-Forwarded-Proto"), "https")
}
