package api

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"net/http"
	"strconv"
	"time"

	"github.com/labstack/echo/v4"
)

// previewTokenTTL は視聴トークンの有効期限。画面は接続のたびに取り直す。
const previewTokenTTL = 60 * time.Second

// previewToken は認識サービスの /preview WebSocket 用の短寿命トークンを発行する。
// 鍵は URL に出さず、ブラウザが Sec-WebSocket-Protocol で提示する。
// 認識サービスは同じ INTERNAL_API_KEY で HMAC を検証する。
func (h *Handler) previewToken(c echo.Context) error {
	if h.auth.PreviewURL == "" || h.auth.InternalAPIKey == "" {
		return echo.NewHTTPError(http.StatusServiceUnavailable, "live preview is not configured")
	}
	// 視聴トークンはログイン済みの利用者にだけ発行する。認証が無効な構成
	// （ADMIN_PASSWORD が空）では requireSession が通過するため、ここで止める。
	if !h.auth.Enabled() {
		return echo.NewHTTPError(http.StatusServiceUnavailable, "live preview requires login")
	}
	token, expires := mintPreviewToken(h.auth.InternalAPIKey, time.Now(), previewTokenTTL)
	return c.JSON(http.StatusOK, map[string]any{
		"token":      token,
		"url":        h.auth.PreviewURL,
		"expiresAt":  expires.UTC().Format(time.RFC3339),
		"ttlSeconds": int(previewTokenTTL.Seconds()),
	})
}

// mintPreviewToken は「v1.<exp>.<hex HMAC-SHA256>」を返す。exp は Unix 秒。
func mintPreviewToken(secret string, now time.Time, ttl time.Duration) (string, time.Time) {
	expires := now.Add(ttl)
	payload := "v1." + strconv.FormatInt(expires.Unix(), 10)
	return payload + "." + previewSignature(secret, payload), expires
}

func previewSignature(secret, payload string) string {
	mac := hmac.New(sha256.New, []byte(secret))
	mac.Write([]byte(payload))
	return hex.EncodeToString(mac.Sum(nil))
}
