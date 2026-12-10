package api

import (
	"crypto/hmac"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"net"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/labstack/echo/v4"
)

const (
	// sessionCookieName はログイン後のセッション Cookie。
	sessionCookieName = "remo_session"
	// internalAPIKeyHeader は家の recognition が検出イベントを送る時の鍵。
	internalAPIKeyHeader = "X-API-Key"
	// relayTokenHeader は家の中継役が IR コマンドを取得・報告する時の鍵。
	relayTokenHeader = "X-Relay-Token"
	// front は中継時に、正規化した実クライアント IP と、それが front 由来である
	// ことを示す共有鍵を付ける。共有鍵は internal-api-key と同じ値を使う。
	proxyClientIPHeader = "X-Client-IP"
	proxySecretHeader   = "X-Proxy-Secret"
	defaultSessionTTL   = 12 * time.Hour

	// ログインの失敗回数制限。同じクライアントで 5 分間に 5 回失敗したら 429。
	// 全体でも 50 回/5 分を上限にし、1 クライアントの失敗で全員が止まらないようにする。
	loginFailureLimit       = 5
	loginFailureWindow      = 5 * time.Minute
	loginGlobalFailureLimit = 50
	// クライアントごとの記録の上限。超えたら古い記録を捨ててメモリを抑える。
	loginLimiterMaxClients = 10000
	// 全体上限の記録キー（クライアント IP と衝突しない固定値）。
	loginGlobalKey = "*"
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
	// PreviewURL が空ならライブプレビューは無効（503）。ws:// か wss:// の URL。
	// 視聴トークンは InternalAPIKey を鍵に署名し、認識サービスが検証する。
	PreviewURL string
}

// loginLimiter はログイン失敗をキー（クライアント IP など）ごとに数える。
// メモリ内だけ・期限切れは O(1) で消し、記録数には上限を設ける。
// 分散環境ではインスタンスごとに別々に数える（外部ストアは使わない）。
type loginLimiter struct {
	mu         sync.Mutex
	max        int
	window     time.Duration
	maxEntries int
	entries    map[string]loginFailureRecord
	lastSweep  time.Time
}

type loginFailureRecord struct {
	count int
	start time.Time
}

func newLoginLimiter(max int, window time.Duration, maxEntries int) *loginLimiter {
	return &loginLimiter{
		max:        max,
		window:     window,
		maxEntries: maxEntries,
		entries:    make(map[string]loginFailureRecord),
	}
}

// expireLocked はキーのウィンドウが過ぎていれば記録を消す（O(1)）。
func (l *loginLimiter) expireLocked(key string, now time.Time) {
	record, ok := l.entries[key]
	if ok && now.Sub(record.start) >= l.window {
		delete(l.entries, key)
	}
}

// sweepLocked は期限切れをまとめて消す。ウィンドウに 1 回だけ全件を見る。
func (l *loginLimiter) sweepLocked(now time.Time) {
	if !l.lastSweep.IsZero() && now.Sub(l.lastSweep) < l.window {
		return
	}
	for key, record := range l.entries {
		if now.Sub(record.start) >= l.window {
			delete(l.entries, key)
		}
	}
	l.lastSweep = now
}

// evictLocked は記録の上限に達したとき 1 件だけ捨てる。期限切れは
// sweepLocked で先に消しているため、ここでは最も古い記録を選ぶ。
func (l *loginLimiter) evictLocked() {
	var oldestKey string
	var oldest time.Time
	for key, record := range l.entries {
		if oldestKey == "" || record.start.Before(oldest) {
			oldestKey, oldest = key, record.start
		}
	}
	if oldestKey != "" {
		delete(l.entries, oldestKey)
	}
}

// retryAfter は制限中なら残り時間、そうでなければ 0 を返す。
func (l *loginLimiter) retryAfter(now time.Time, key string) time.Duration {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.expireLocked(key, now)
	record, ok := l.entries[key]
	if !ok || record.count < l.max {
		return 0
	}
	remaining := record.start.Add(l.window).Sub(now)
	if remaining <= 0 {
		delete(l.entries, key)
		return 0
	}
	return remaining
}

// recordFailure は失敗を 1 回記録し、制限中なら残り時間を返す。
func (l *loginLimiter) recordFailure(now time.Time, key string) time.Duration {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.expireLocked(key, now)
	l.sweepLocked(now)
	record, ok := l.entries[key]
	if !ok {
		if l.maxEntries > 0 && len(l.entries) >= l.maxEntries {
			l.evictLocked()
		}
		record = loginFailureRecord{start: now}
	}
	record.count++
	l.entries[key] = record
	if record.count < l.max {
		return 0
	}
	return record.start.Add(l.window).Sub(now)
}

// reset はログイン成功時にそのキーの失敗回数を消す。
func (l *loginLimiter) reset(key string) {
	l.mu.Lock()
	defer l.mu.Unlock()
	delete(l.entries, key)
}

// loginClientKey はログイン制限のキーにするクライアント IP を返す。
// front は中継時に実ブラウザ IP を X-Client-IP に入れ、共有鍵を X-Proxy-Secret に
// 付ける（Cloud Run は backend の XFF 右端に front の IP を足すため、XFF だけでは
// 全ブラウザが front の IP に集約される）。共有鍵が一致するときだけ X-Client-IP を
// 信頼し、直叩きの偽装ヘッダーは無視する。鍵が無い・一致しない場合は、Cloud Run が
// 右端に足す XFF の実 IP（複数ヘッダー行は末尾から）を使う。
func loginClientKey(r *http.Request, proxySecret string) string {
	if proxySecret != "" && constantTimeEqual(r.Header.Get(proxySecretHeader), proxySecret) {
		if ip := net.ParseIP(strings.TrimSpace(r.Header.Get(proxyClientIPHeader))); ip != nil {
			return ip.String()
		}
	}
	headers := r.Header.Values("X-Forwarded-For")
	for i := len(headers) - 1; i >= 0; i-- {
		entries := strings.Split(headers[i], ",")
		for j := len(entries) - 1; j >= 0; j-- {
			if ip := net.ParseIP(strings.TrimSpace(entries[j])); ip != nil {
				return ip.String()
			}
		}
	}
	if host, _, err := net.SplitHostPort(r.RemoteAddr); err == nil {
		return host
	}
	return strings.TrimSpace(r.RemoteAddr)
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
	now := time.Now()
	key := loginClientKey(c.Request(), h.auth.InternalAPIKey)
	// 制限中は正しいパスワードでも 429 を優先する（総当たりの試行を減らす）。
	// 全体上限は最後の砦で、クライアント単位より先に見て 1 クライアントの
	// 失敗が全員を止めない値（50 回/5 分）にしてある。
	if wait := h.globalLoginLimiter.retryAfter(now, loginGlobalKey); wait > 0 {
		return tooManyLoginAttempts(c, wait)
	}
	if wait := h.loginLimiter.retryAfter(now, key); wait > 0 {
		return tooManyLoginAttempts(c, wait)
	}
	if !constantTimeEqual(input.Password, h.auth.Password) {
		wait := h.loginLimiter.recordFailure(now, key)
		if globalWait := h.globalLoginLimiter.recordFailure(now, loginGlobalKey); globalWait > wait {
			wait = globalWait
		}
		if wait > 0 {
			return tooManyLoginAttempts(c, wait)
		}
		return echo.NewHTTPError(http.StatusUnauthorized, "invalid password")
	}
	h.loginLimiter.reset(key)
	h.globalLoginLimiter.reset(loginGlobalKey)
	expires := now.Add(h.auth.ttl())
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

// tooManyLoginAttempts は 429 と再試行までの秒数を返す。
func tooManyLoginAttempts(c echo.Context, wait time.Duration) error {
	seconds := int(wait.Seconds() + 0.999)
	if seconds < 1 {
		seconds = 1
	}
	c.Response().Header().Set("Retry-After", strconv.Itoa(seconds))
	return echo.NewHTTPError(http.StatusTooManyRequests, "too many login attempts; try again later")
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
