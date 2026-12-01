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
//	MOCK_IR_CAPTURE_DELAY_MS 学習開始から見本の受信を返すまでの時間（既定: 1000）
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
	stateIdle     = "idle"
	stateLearning = "learning"
	stateSending  = "sending"
	stateCaptured = "captured"
	stateTimeout  = "timeout"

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

	state          string
	capture        *capture
	captureSeq     int
	learnStartedAt time.Time
	learnUntil     time.Time
	guardUntil     time.Time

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
		state:        stateIdle,
	}

	mux := http.NewServeMux()
	mux.HandleFunc("GET /api/health", s.auth(s.health))
	mux.HandleFunc("POST /api/send/signal", s.auth(s.sendSignal))
	mux.HandleFunc("POST /api/learn/start", s.auth(s.startLearning))
	mux.HandleFunc("GET /api/learn/status", s.auth(s.learningStatus))
	mux.HandleFunc("POST /api/learn/stop", s.auth(s.stopLearning))
	mux.HandleFunc("POST /api/test/ir", s.auth(s.testIR))
	// 契約外。送信の記録を確認するための開発用エンドポイント。
	mux.HandleFunc("GET /api/mock/sends", s.auth(s.listSends))

	log.Printf("mock infrared controller listening on :%s (capture delay %s)", port, s.captureDelay)
	httpServer := &http.Server{
		Addr:              ":" + port,
		Handler:           mux,
		ReadHeaderTimeout: 5 * time.Second,
	}
	if err := httpServer.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Fatalf("serve: %v", err)
	}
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
	state := s.currentStateLocked()
	s.mu.Unlock()
	if state == stateCaptured || state == stateTimeout {
		state = stateIdle
	}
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
	state := s.currentStateLocked()
	if state == stateLearning {
		writeError(w, http.StatusConflict, "receive_in_progress", "Sending is disabled while learning")
		return
	}
	s.state = stateSending
	s.guardUntil = time.Now().Add(sendGuard)
	s.sent = append(s.sent, sentRecord{
		At:       time.Now().UTC(),
		Repeat:   input.Repeat,
		Protocol: input.Signal.Protocol,
		Code:     input.Signal.Code,
		RawCount: len(input.Signal.Raw),
	})
	s.state = stateIdle
	log.Printf("sent signal protocol=%s code=%s raw=%d repeat=%d", input.Signal.Protocol, input.Signal.Code, len(input.Signal.Raw), input.Repeat)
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
	state := s.currentStateLocked()
	if state == stateLearning || state == stateSending {
		writeError(w, http.StatusConflict, "receive_in_progress", "Learning is already in progress")
		return
	}
	s.state = stateLearning
	s.capture = nil
	s.learnStartedAt = time.Now()
	s.learnUntil = s.learnStartedAt.Add(time.Duration(timeout) * time.Second)
	writeJSON(w, http.StatusOK, map[string]any{"ok": true, "state": stateLearning})
}

func (s *server) learningStatus(w http.ResponseWriter, r *http.Request) {
	s.mu.Lock()
	defer s.mu.Unlock()
	switch s.currentStateLocked() {
	case stateLearning:
		writeJSON(w, http.StatusOK, map[string]any{
			"ok":        true,
			"state":     stateLearning,
			"capture":   nil,
			"expiresAt": s.learnUntil.UTC().Format(time.RFC3339),
		})
	case stateCaptured:
		writeJSON(w, http.StatusOK, map[string]any{
			"ok":      true,
			"state":   stateCaptured,
			"capture": s.capture,
		})
	case stateTimeout:
		// 契約 4 章: タイムアウト後は自動的に idle へ戻る。
		s.state = stateIdle
		s.capture = nil
		writeError(w, http.StatusRequestTimeout, "learn_timeout", "No infrared signal was received before timeout")
	default:
		writeJSON(w, http.StatusOK, map[string]any{"ok": true, "state": stateIdle, "capture": nil})
	}
}

func (s *server) stopLearning(w http.ResponseWriter, r *http.Request) {
	// 契約 4 章: すでに受信停止済みでも 200 を返す（冪等）。
	s.mu.Lock()
	s.state = stateIdle
	s.capture = nil
	s.mu.Unlock()
	writeJSON(w, http.StatusOK, map[string]any{"ok": true, "state": stateIdle})
}

func (s *server) testIR(w http.ResponseWriter, r *http.Request) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.currentStateLocked() == stateLearning {
		writeError(w, http.StatusConflict, "receive_in_progress", "Sending is disabled while learning")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"ok": true, "state": stateIdle})
}

func (s *server) listSends(w http.ResponseWriter, r *http.Request) {
	s.mu.Lock()
	records := append([]sentRecord(nil), s.sent...)
	s.mu.Unlock()
	writeJSON(w, http.StatusOK, map[string]any{"ok": true, "sends": records})
}

// currentStateLocked は学習の進行を反映して現在の状態を返す。s.mu を保持したまま呼ぶ。
func (s *server) currentStateLocked() string {
	if s.state != stateLearning {
		return s.state
	}
	now := time.Now()
	if !now.Before(s.learnUntil) {
		s.state = stateTimeout
		s.capture = nil
		return s.state
	}
	// 送信直後のガード時間中は受信しない（自分の信号を拾わない）。
	if now.Before(s.guardUntil) {
		return s.state
	}
	if now.Sub(s.learnStartedAt) >= s.captureDelay {
		s.captureSeq++
		s.capture = &capture{
			CaptureID: fmt.Sprintf("capture-%d", s.captureSeq),
			Signal:    sampleSignal,
		}
		// 契約 4 章: 学習は one-shot。1件受信したら追加受信しない。
		s.state = stateCaptured
	}
	return s.state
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
