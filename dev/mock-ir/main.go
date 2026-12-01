// mock-ir は ESP32 赤外線コントローラーの代わりに動く開発用の偽サーバー。
//
// docs/esp32-ir-http-contract.md の v1 API（health / send / learn / test）を実装する。
// 実機が無くても backend の赤外線機能を確認できるようにするのが目的で、
// 赤外線は一切扱わない。学習を開始すると、一定時間後に見本の NEC 信号を
// 1件受信したことにする（one-shot）。
//
// 環境変数:
//
//	MOCK_IR_API_KEY          X-API-Key / Bearer で要求するキー（既定: dev-mock-ir-key）
//	MOCK_IR_CAPTURE_DELAY_MS 学習開始から見本の受信が成立するまでの時間（既定: 1000）
//	PORT                     待ち受けポート（既定: 8080）
package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"os"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"
)

const (
	// ランタイム状態（契約 4 章）。
	stateIdle     = "idle"
	stateLearning = "learning"
	stateCaptured = "captured"
	stateTimeout  = "timeout"

	// 学習セッションの内部フェーズ。
	phaseNone     = "none"
	phaseLearning = "learning"
	phaseCaptured = "captured"

	// 送信直後の自己受信を避けるためのガード時間（契約 4 章）。
	sendGuard = 500 * time.Millisecond
)

var (
	protocolPattern = regexp.MustCompile(`^[A-Za-z0-9_+-]{1,32}$`)
	hexPattern      = regexp.MustCompile(`^0x[0-9A-Fa-f]+$`)
)

// signal は契約 3 章の信号オブジェクト。
type signal struct {
	Protocol  string   `json:"protocol"`
	Bits      int      `json:"bits,omitempty"`
	Code      string   `json:"code,omitempty"`
	Address   string   `json:"address,omitempty"`
	Command   string   `json:"command,omitempty"`
	Raw       []uint32 `json:"raw,omitempty"`
	CarrierHz uint32   `json:"carrierHz"`
}

type capture struct {
	CaptureID string `json:"captureId"`
	IsRepeat  bool   `json:"isRepeat"`
	Signal    signal `json:"signal"`
}

type sentRecord struct {
	At       time.Time `json:"at"`
	Repeat   int       `json:"repeat"`
	Protocol string    `json:"protocol"`
	Code     string    `json:"code,omitempty"`
	RawCount int       `json:"rawCount,omitempty"`
}

type server struct {
	mu           sync.Mutex
	apiKey       string
	captureDelay time.Duration

	// phase は学習セッションの状態。送信の成否では変えない。
	phase      string
	capture    *capture
	captureSeq int

	learnStartedAt time.Time
	learnUntil     time.Time
	// captureAt は見本の受信が成立する時刻。ゼロ値は「受信しない設定」。
	captureAt  time.Time
	guardUntil time.Time
	// timedOut は、受信が成立しないまま期限を過ぎたことを status で1回だけ伝えるための印。
	timedOut bool

	// now はテストで時刻を進めるために差し替える。
	now func() time.Time

	sent []sentRecord
}

// sampleSignal は学習時に返す見本。一般的な NEC のリモコン信号。
var sampleSignal = signal{
	Protocol:  "NEC",
	Bits:      32,
	Code:      "0x00FF18E7",
	Address:   "0x00FF",
	Command:   "0x18",
	Raw:       []uint32{9000, 4500, 560, 560, 560, 1690, 560, 560},
	CarrierHz: 38000,
}

func main() {
	apiKey := strings.TrimSpace(os.Getenv("MOCK_IR_API_KEY"))
	if apiKey == "" {
		apiKey = "dev-mock-ir-key"
	}
	delay := 1000
	if raw := strings.TrimSpace(os.Getenv("MOCK_IR_CAPTURE_DELAY_MS")); raw != "" {
		parsed, err := strconv.Atoi(raw)
		if err != nil || parsed < 0 {
			log.Fatalf("MOCK_IR_CAPTURE_DELAY_MS must be a non-negative integer: %q", raw)
		}
		delay = parsed
	}
	port := strings.TrimSpace(os.Getenv("PORT"))
	if port == "" {
		port = "8080"
	}

	s := &server{
		apiKey:       apiKey,
		captureDelay: time.Duration(delay) * time.Millisecond,
		phase:        phaseNone,
		now:          time.Now,
	}

	log.Printf("mock infrared controller listening on :%s (capture delay %s)", port, s.captureDelay)
	httpServer := &http.Server{
		Addr:              ":" + port,
		Handler:           s.routes(),
		ReadHeaderTimeout: 5 * time.Second,
	}
	if err := httpServer.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Fatalf("serve: %v", err)
	}
}

// routes は API のルーティング。テストからも同じものを使う。
func (s *server) routes() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /api/health", s.auth(s.health))
	mux.HandleFunc("POST /api/send/signal", s.auth(s.sendSignal))
	mux.HandleFunc("POST /api/learn/start", s.auth(s.startLearning))
	mux.HandleFunc("GET /api/learn/status", s.auth(s.learningStatus))
	mux.HandleFunc("POST /api/learn/stop", s.auth(s.stopLearning))
	mux.HandleFunc("POST /api/test/ir", s.auth(s.testIR))
	// 契約外。送信の記録を確認するための開発用エンドポイント。
	mux.HandleFunc("GET /api/mock/sends", s.auth(s.listSends))
	return mux
}

// auth は契約 2.1 の API キー確認。X-API-Key か Bearer のどちらかを受け付ける。
func (s *server) auth(next http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		key := strings.TrimSpace(r.Header.Get("X-API-Key"))
		if key == "" {
			if auth := strings.TrimSpace(r.Header.Get("Authorization")); strings.HasPrefix(strings.ToLower(auth), "bearer ") {
				key = strings.TrimSpace(auth[len("bearer "):])
			}
		}
		if key != s.apiKey {
			writeError(w, http.StatusUnauthorized, "unauthorized", "API key is missing or invalid")
			return
		}
		next(w, r)
	}
}

func (s *server) health(w http.ResponseWriter, r *http.Request) {
	s.mu.Lock()
	s.advanceLocked(s.now())
	state := stateIdle
	if s.phase == phaseLearning {
		state = stateLearning
	}
	s.mu.Unlock()
	writeJSON(w, http.StatusOK, map[string]any{
		"ok":              true,
		"state":           state,
		"wifiConnected":   true,
		"rssi":            -48,
		"ip":              "127.0.0.1",
		"firmwareVersion": "mock-ir-1.0.0",
	})
}

func (s *server) sendSignal(w http.ResponseWriter, r *http.Request) {
	var input struct {
		Signal signal `json:"signal"`
		Repeat int    `json:"repeat"`
	}
	if err := decodeJSON(r, &input); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_request", err.Error())
		return
	}
	if input.Repeat < 1 || input.Repeat > 5 {
		writeError(w, http.StatusBadRequest, "invalid_repeat", "repeat must be between 1 and 5")
		return
	}
	if err := validateSignal(input.Signal); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_signal", err.Error())
		return
	}

	s.mu.Lock()
	defer s.mu.Unlock()
	now := s.now()
	s.advanceLocked(now)
	if s.phase == phaseLearning {
		writeError(w, http.StatusConflict, "receive_in_progress", "Sending is disabled while learning")
		return
	}
	// 期限切れを status で報告する前でも送信は成功させる。送信した以上、
	// その学習セッションのタイムアウトはもう報告しない。
	s.timedOut = false
	s.guardUntil = now.Add(sendGuard)
	s.sent = append(s.sent, sentRecord{
		At:       now.UTC(),
		Repeat:   input.Repeat,
		Protocol: input.Signal.Protocol,
		Code:     input.Signal.Code,
		RawCount: len(input.Signal.Raw),
	})
	log.Printf("sent signal protocol=%s code=%s raw=%d repeat=%d", input.Signal.Protocol, input.Signal.Code, len(input.Signal.Raw), input.Repeat)
	// 送信は学習結果を消さない。captured のまま保持する。
	writeJSON(w, http.StatusOK, map[string]any{"ok": true, "state": stateIdle, "sent": true})
}

func (s *server) startLearning(w http.ResponseWriter, r *http.Request) {
	var input struct {
		Mode           string `json:"mode"`
		TimeoutSeconds int    `json:"timeoutSeconds"`
	}
	if err := decodeJSON(r, &input); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_request", err.Error())
		return
	}
	if input.Mode != "" && input.Mode != "single" {
		writeError(w, http.StatusBadRequest, "invalid_mode", "mode must be single")
		return
	}
	timeout := input.TimeoutSeconds
	if timeout == 0 {
		timeout = 30
	}
	if timeout < 5 || timeout > 120 {
		writeError(w, http.StatusBadRequest, "invalid_timeout", "timeoutSeconds must be between 5 and 120")
		return
	}

	s.mu.Lock()
	defer s.mu.Unlock()
	now := s.now()
	s.advanceLocked(now)
	if s.phase == phaseLearning {
		writeError(w, http.StatusConflict, "receive_in_progress", "Learning is already in progress")
		return
	}
	// 新しい学習は以前の受信結果を破棄する（契約 7 章）。
	s.phase = phaseLearning
	s.capture = nil
	s.timedOut = false
	s.learnStartedAt = now
	s.learnUntil = s.learnStartedAt.Add(time.Duration(timeout) * time.Second)
	// 受信の成立時刻は学習開始時に決める。状態確認が遅れても、
	// 期限内に成立した受信を取りこぼさない。
	if s.captureDelay < time.Duration(timeout)*time.Second {
		s.captureAt = s.learnStartedAt.Add(s.captureDelay)
	} else {
		s.captureAt = time.Time{}
	}
	writeJSON(w, http.StatusOK, map[string]any{"ok": true, "state": stateLearning})
}

func (s *server) learningStatus(w http.ResponseWriter, r *http.Request) {
	s.mu.Lock()
	defer s.mu.Unlock()
	now := s.now()
	s.advanceLocked(now)
	switch s.phase {
	case phaseLearning:
		writeJSON(w, http.StatusOK, map[string]any{
			"ok":        true,
			"state":     stateLearning,
			"capture":   nil,
			"expiresAt": s.learnUntil.UTC().Format(time.RFC3339),
		})
	case phaseCaptured:
		// 送信後も同じ受信結果を返す。次の learn/start か stop まで保持する。
		writeCaptured(w, s.capture)
	default:
		if s.timedOut {
			// 受信が成立しないまま期限を過ぎたことを1回だけ伝える。
			s.timedOut = false
			writeLearnTimeout(w)
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{"ok": true, "state": stateIdle, "capture": nil})
	}
}

func (s *server) stopLearning(w http.ResponseWriter, r *http.Request) {
	// 契約 4 章: すでに受信停止済みでも 200 を返す（冪等）。
	s.mu.Lock()
	s.phase = phaseNone
	s.capture = nil
	s.timedOut = false
	s.mu.Unlock()
	writeJSON(w, http.StatusOK, map[string]any{"ok": true, "state": stateIdle})
}

func (s *server) testIR(w http.ResponseWriter, r *http.Request) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.advanceLocked(s.now())
	if s.phase == phaseLearning {
		writeError(w, http.StatusConflict, "receive_in_progress", "Sending is disabled while learning")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"ok": true, "state": stateIdle})
}

// advanceLocked は時刻に基づいて学習状態を確定する。s.mu を保持したまま呼ぶ。
// status を呼ばなくても、送信や health など学習状態を見るすべての経路で
// 期限切れ・受信成立を反映するために使う。
func (s *server) advanceLocked(now time.Time) {
	if s.phase != phaseLearning {
		return
	}
	// 受信の成立時刻を過ぎていれば、期限を過ぎた後でも captured にする。
	if !s.captureAt.IsZero() && !now.Before(s.captureAt) {
		s.captureSeq++
		s.capture = &capture{CaptureID: fmt.Sprintf("capture-%d", s.captureSeq), Signal: sampleSignal}
		s.phase = phaseCaptured
		return
	}
	if !now.Before(s.learnUntil) {
		// 契約 4 章: タイムアウト後は自動的に idle へ戻る。
		s.phase = phaseNone
		s.capture = nil
		s.timedOut = true
	}
}

func (s *server) listSends(w http.ResponseWriter, r *http.Request) {
	s.mu.Lock()
	records := append([]sentRecord(nil), s.sent...)
	s.mu.Unlock()
	writeJSON(w, http.StatusOK, map[string]any{"ok": true, "sends": records})
}

func writeCaptured(w http.ResponseWriter, cap *capture) {
	writeJSON(w, http.StatusOK, map[string]any{
		"ok":      true,
		"state":   stateCaptured,
		"capture": cap,
	})
}

func writeLearnTimeout(w http.ResponseWriter) {
	writeJSON(w, http.StatusRequestTimeout, map[string]any{
		"ok":      false,
		"state":   stateTimeout,
		"error":   "learn_timeout",
		"message": "No infrared signal was received before timeout",
	})
}

func validateSignal(sig signal) error {
	if !protocolPattern.MatchString(strings.TrimSpace(sig.Protocol)) {
		return errors.New("protocol is required and must be 1-32 characters of letters, digits, _ + -")
	}
	if sig.CarrierHz < 30000 || sig.CarrierHz > 60000 {
		return errors.New("carrierHz must be between 30000 and 60000")
	}
	if sig.Code == "" && len(sig.Raw) == 0 {
		return errors.New("code or raw is required")
	}
	if sig.Code != "" {
		if len(sig.Code) > 258 || !hexPattern.MatchString(sig.Code) {
			return errors.New("code must be a 0x-prefixed hexadecimal string")
		}
		if sig.Bits < 1 || sig.Bits > 1024 {
			return errors.New("bits must be between 1 and 1024 when code is present")
		}
	}
	for name, value := range map[string]string{"address": sig.Address, "command": sig.Command} {
		if value != "" && (len(value) > 258 || !hexPattern.MatchString(value)) {
			return fmt.Errorf("%s must be a 0x-prefixed hexadecimal string", name)
		}
	}
	if len(sig.Raw) > 4096 {
		return errors.New("raw must contain at most 4096 values")
	}
	for _, timing := range sig.Raw {
		if timing == 0 || timing > 1000000 {
			return errors.New("raw timings must be between 1 and 1000000 microseconds")
		}
	}
	return nil
}

func decodeJSON(r *http.Request, output any) error {
	defer r.Body.Close()
	decoder := json.NewDecoder(io.LimitReader(r.Body, 1<<20))
	if err := decoder.Decode(output); err != nil {
		return fmt.Errorf("invalid JSON body: %w", err)
	}
	if err := decoder.Decode(&struct{}{}); !errors.Is(err, io.EOF) {
		return errors.New("body must contain one JSON object")
	}
	return nil
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}

func writeError(w http.ResponseWriter, status int, code, message string) {
	writeJSON(w, status, map[string]any{"ok": false, "error": code, "message": message})
}
