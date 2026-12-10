package api

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/domain"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/events"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/executor"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/service"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/store"
)

type recordingExecutor struct {
	mu      sync.Mutex
	actions []domain.Action
}

func (e *recordingExecutor) Validate(domain.Action) error { return nil }
func (e *recordingExecutor) Execute(_ context.Context, action domain.Action) error {
	e.mu.Lock()
	defer e.mu.Unlock()
	e.actions = append(e.actions, action)
	return nil
}

func TestDetectionEndpointExecutesBoundTuyaActionOnce(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	if _, err := repository.CreateBinding(context.Background(), domain.CreateBindingInput{
		MotionID: "motion-pose-right-hand-up", ActionID: "action-plug-a-on",
	}); err != nil {
		t.Fatalf("CreateBinding() error = %v", err)
	}
	logHub := events.NewLogHub()
	recorder := &recordingExecutor{}
	registry := executor.NewRegistry(recorder)
	appService := service.New(repository, registry, 5*time.Second, logHub)
	server := New(repository, appService, slog.New(slog.NewTextHandler(io.Discard, nil)), []string{"http://localhost:5173"}, logHub)
	payload := `{"event_id":"event-http-1","camera_id":"demo-camera-1","motion_code":"POSE_RIGHT_HAND_UP","confidence":0.93,"detected_at":"2026-08-05T12:00:00Z"}`

	first := performRequest(server, http.MethodPost, "/internal/detections", payload)
	if first.Code != http.StatusOK {
		t.Fatalf("first status = %d, body = %s", first.Code, first.Body.String())
	}
	var firstBody struct {
		Status string `json:"status"`
	}
	if err := json.Unmarshal(first.Body.Bytes(), &firstBody); err != nil {
		t.Fatalf("decode response: %v", err)
	}
	if firstBody.Status != "executed" {
		t.Fatalf("status = %q, want executed", firstBody.Status)
	}

	second := performRequest(server, http.MethodPost, "/internal/detections", payload)
	if second.Code != http.StatusOK || !strings.Contains(second.Body.String(), `"status":"duplicate"`) {
		t.Fatalf("duplicate response = %d %s", second.Code, second.Body.String())
	}
	recorder.mu.Lock()
	defer recorder.mu.Unlock()
	if len(recorder.actions) != 1 || recorder.actions[0].ID != "action-plug-a-on" {
		t.Fatalf("executed actions = %+v", recorder.actions)
	}
}

func TestDetectionEndpointRejectsMotionWithoutBinding(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	recorder := &recordingExecutor{}
	registry := executor.NewRegistry(recorder)
	logHub := events.NewLogHub()
	server := New(repository, service.New(repository, registry, 5*time.Second, logHub), slog.New(slog.NewTextHandler(io.Discard, nil)), []string{"*"}, logHub)
	payload := `{"event_id":"event-http-unbound","camera_id":"demo-camera-1","motion_code":"POSE_RIGHT_HAND_UP","confidence":0.93,"detected_at":"2026-08-05T12:00:00Z"}`

	response := performRequest(server, http.MethodPost, "/internal/detections", payload)
	if response.Code != http.StatusOK || !strings.Contains(response.Body.String(), `"status":"rejected"`) {
		t.Fatalf("response = %d %s", response.Code, response.Body.String())
	}
	recorder.mu.Lock()
	defer recorder.mu.Unlock()
	if len(recorder.actions) != 0 {
		t.Fatalf("executed actions = %+v, want none", recorder.actions)
	}
}

func TestDetectionEndpointRejectsUnknownFields(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	registry := executor.NewRegistry(&recordingExecutor{})
	logHub := events.NewLogHub()
	server := New(repository, service.New(repository, registry, 0, logHub), slog.New(slog.NewTextHandler(io.Discard, nil)), []string{"*"}, logHub)
	payload := `{"event_id":"event-http-2","camera_id":"demo-camera-1","motion_code":"POSE_RIGHT_HAND_UP","confidence":0.93,"detected_at":"2026-08-05T12:00:00Z","unexpected":true}`

	response := performRequest(server, http.MethodPost, "/internal/detections", payload)
	if response.Code != http.StatusBadRequest {
		t.Fatalf("status = %d, body = %s", response.Code, response.Body.String())
	}
}

func TestFrontendListResponsesUseExpectedEnvelope(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	registry := executor.NewRegistry(&recordingExecutor{})
	logHub := events.NewLogHub()
	server := New(repository, service.New(repository, registry, 0, logHub), slog.New(slog.NewTextHandler(io.Discard, nil)), []string{"*"}, logHub)

	for _, pathAndKey := range [][2]string{{"/api/cameras", "cameras"}, {"/api/motions", "motions"}, {"/api/appliances", "appliances"}, {"/api/actions", "actions"}, {"/api/bindings", "bindings"}, {"/api/logs", "logs"}} {
		response := performRequest(server, http.MethodGet, pathAndKey[0], "")
		if response.Code != http.StatusOK || !strings.Contains(response.Body.String(), `"`+pathAndKey[1]+`":`) {
			t.Errorf("GET %s = %d %s", pathAndKey[0], response.Code, response.Body.String())
		}
	}
}

func TestLogStreamSendsPersistedLogs(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	if _, err := repository.CreateBinding(context.Background(), domain.CreateBindingInput{
		MotionID: "motion-pose-right-hand-up", ActionID: "action-plug-a-on",
	}); err != nil {
		t.Fatalf("CreateBinding() error = %v", err)
	}

	logHub := events.NewLogHub()
	server := New(
		repository,
		service.New(repository, executor.NewRegistry(&recordingExecutor{}), 0, logHub),
		slog.New(slog.NewTextHandler(io.Discard, nil)),
		[]string{"*"},
		logHub,
	)
	httpServer := httptest.NewServer(server)
	defer httpServer.Close()

	response, err := http.Get(httpServer.URL + "/api/logs/stream")
	if err != nil {
		t.Fatalf("GET /api/logs/stream error = %v", err)
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		t.Fatalf("stream status = %d, want 200", response.StatusCode)
	}

	reader := bufio.NewReader(response.Body)
	event, _, err := readSSEEvent(reader)
	if err != nil {
		t.Fatalf("read connected event: %v", err)
	}
	if event != "connected" {
		t.Fatalf("first event = %q, want connected", event)
	}

	detection := performRequest(server, http.MethodPost, "/internal/detections", `{"event_id":"event-stream-1","camera_id":"demo-camera-1","motion_code":"POSE_RIGHT_HAND_UP","confidence":0.93,"detected_at":"2026-08-05T12:00:00Z"}`)
	if detection.Code != http.StatusOK {
		t.Fatalf("detection status = %d, body = %s", detection.Code, detection.Body.String())
	}

	event, data, err := readSSEEvent(reader)
	if err != nil {
		t.Fatalf("read log event: %v", err)
	}
	if event != "log" {
		t.Fatalf("log event = %q, want log", event)
	}
	var log domain.ActionLog
	if err := json.Unmarshal([]byte(data), &log); err != nil {
		t.Fatalf("decode log event: %v", err)
	}
	if log.ID == "" || log.Status != domain.LogSuccess {
		t.Fatalf("log event = %+v, want persisted successful log", log)
	}
}

func TestLogStreamClosesWhenLogHubCloses(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	logHub := events.NewLogHub()
	server := New(
		repository,
		service.New(repository, executor.NewRegistry(&recordingExecutor{}), 0, logHub),
		slog.New(slog.NewTextHandler(io.Discard, nil)),
		[]string{"*"},
		logHub,
	)
	httpServer := httptest.NewServer(server)
	defer httpServer.Close()

	response, err := http.Get(httpServer.URL + "/api/logs/stream")
	if err != nil {
		t.Fatalf("GET /api/logs/stream error = %v", err)
	}
	defer response.Body.Close()

	reader := bufio.NewReader(response.Body)
	event, _, err := readSSEEvent(reader)
	if err != nil {
		t.Fatalf("read connected event: %v", err)
	}
	if event != "connected" {
		t.Fatalf("first event = %q, want connected", event)
	}

	logHub.Close()
	readDone := make(chan error, 1)
	go func() {
		_, err := reader.ReadString('\n')
		readDone <- err
	}()

	select {
	case err := <-readDone:
		if err == nil {
			t.Fatal("SSE stream remained open after log hub close")
		}
	case <-time.After(time.Second):
		t.Fatal("SSE stream did not close after log hub close")
	}
}

func readSSEEvent(reader *bufio.Reader) (string, string, error) {
	var event string
	var data string
	for {
		line, err := reader.ReadString('\n')
		if err != nil {
			return "", "", err
		}
		line = strings.TrimRight(line, "\r\n")
		if line == "" {
			if event != "" {
				return event, data, nil
			}
			continue
		}
		if strings.HasPrefix(line, "event: ") {
			event = strings.TrimPrefix(line, "event: ")
		}
		if strings.HasPrefix(line, "data: ") {
			data = strings.TrimPrefix(line, "data: ")
		}
	}
}

func TestDeleteBindingEndpointRemovesBinding(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	binding, err := repository.CreateBinding(context.Background(), domain.CreateBindingInput{
		MotionID: "motion-pose-right-hand-up", ActionID: "action-plug-a-on",
	})
	if err != nil {
		t.Fatalf("CreateBinding() error = %v", err)
	}
	logHub := events.NewLogHub()
	server := New(repository, service.New(repository, executor.NewRegistry(&recordingExecutor{}), 0, logHub), slog.New(slog.NewTextHandler(io.Discard, nil)), []string{"*"}, logHub)

	response := performRequest(server, http.MethodDelete, "/api/bindings/"+binding.ID, "")
	if response.Code != http.StatusNoContent || response.Body.Len() != 0 {
		t.Fatalf("DELETE response = %d %q, want 204 with empty body", response.Code, response.Body.String())
	}

	list := performRequest(server, http.MethodGet, "/api/bindings", "")
	if list.Code != http.StatusOK || strings.Contains(list.Body.String(), binding.ID) {
		t.Fatalf("GET /api/bindings after delete = %d %s", list.Code, list.Body.String())
	}

	missing := performRequest(server, http.MethodDelete, "/api/bindings/"+binding.ID, "")
	if missing.Code != http.StatusNotFound {
		t.Fatalf("DELETE missing binding = %d %s, want 404", missing.Code, missing.Body.String())
	}
}

func performRequest(server http.Handler, method, path, body string) *httptest.ResponseRecorder {
	request := httptest.NewRequest(method, path, strings.NewReader(body))
	if body != "" {
		request.Header.Set("Content-Type", "application/json")
	}
	response := httptest.NewRecorder()
	server.ServeHTTP(response, request)
	return response
}

func TestLogsEndpointPagesOlderLogsWithBefore(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	ctx := context.Background()
	ids := make([]string, 0, 3)
	for i := 0; i < 3; i++ {
		item, err := repository.AppendLog(ctx, domain.ActionLog{
			EventID:    fmt.Sprintf("event-page-%d", i),
			CameraID:   "demo-camera-1",
			MotionCode: "POSE_RIGHT_HAND_UP",
			Status:     domain.LogSuccess,
		})
		if err != nil {
			t.Fatalf("AppendLog() error = %v", err)
		}
		ids = append(ids, item.ID)
	}

	logHub := events.NewLogHub()
	server := New(repository, service.New(repository, executor.NewRegistry(&recordingExecutor{}), 0, logHub), slog.New(slog.NewTextHandler(io.Discard, nil)), []string{"*"}, logHub)
	decodeLogs := func(response *httptest.ResponseRecorder) []domain.ActionLog {
		t.Helper()
		var body struct {
			Logs []domain.ActionLog `json:"logs"`
		}
		if err := json.Unmarshal(response.Body.Bytes(), &body); err != nil {
			t.Fatalf("decode logs: %v", err)
		}
		return body.Logs
	}

	first := performRequest(server, http.MethodGet, "/api/logs?limit=2", "")
	if first.Code != http.StatusOK {
		t.Fatalf("first page status = %d, body = %s", first.Code, first.Body.String())
	}
	firstLogs := decodeLogs(first)
	if len(firstLogs) != 2 || firstLogs[0].ID != ids[2] || firstLogs[1].ID != ids[1] {
		t.Fatalf("first page = %+v, want [%s %s]", firstLogs, ids[2], ids[1])
	}

	second := performRequest(server, http.MethodGet, "/api/logs?limit=2&before="+url.QueryEscape(firstLogs[1].ID), "")
	if second.Code != http.StatusOK {
		t.Fatalf("second page status = %d, body = %s", second.Code, second.Body.String())
	}
	secondLogs := decodeLogs(second)
	if len(secondLogs) != 1 || secondLogs[0].ID != ids[0] {
		t.Fatalf("second page = %+v, want [%s]", secondLogs, ids[0])
	}

	unknown := performRequest(server, http.MethodGet, "/api/logs?before=log-missing", "")
	if unknown.Code != http.StatusBadRequest {
		t.Fatalf("unknown cursor status = %d, want %d", unknown.Code, http.StatusBadRequest)
	}
}

func TestUpdateBindingEndpointTogglesEnabledAndDetectionRejection(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	ctx := context.Background()
	binding, err := repository.CreateBinding(ctx, domain.CreateBindingInput{
		MotionID: "motion-pose-right-hand-up",
		ActionID: "action-plug-a-on",
	})
	if err != nil {
		t.Fatalf("CreateBinding() error = %v", err)
	}
	logHub := events.NewLogHub()
	recorder := &recordingExecutor{}
	server := New(repository, service.New(repository, executor.NewRegistry(recorder), 0, logHub), slog.New(slog.NewTextHandler(io.Discard, nil)), []string{"*"}, logHub)

	disabled := performRequest(server, http.MethodPatch, "/api/bindings/"+binding.ID, `{"isEnabled":false}`)
	if disabled.Code != http.StatusOK {
		t.Fatalf("PATCH disable status = %d, body = %s", disabled.Code, disabled.Body.String())
	}
	var disabledBody domain.MotionBinding
	if err := json.Unmarshal(disabled.Body.Bytes(), &disabledBody); err != nil {
		t.Fatalf("decode disabled binding: %v", err)
	}
	if disabledBody.IsEnabled {
		t.Fatalf("disabled binding = %+v, want isEnabled=false", disabledBody)
	}

	payload := `{"event_id":"event-disabled-binding","camera_id":"demo-camera-1","motion_code":"POSE_RIGHT_HAND_UP","confidence":0.93,"detected_at":"2026-08-05T12:00:00Z"}`
	rejected := performRequest(server, http.MethodPost, "/internal/detections", payload)
	if rejected.Code != http.StatusOK || !strings.Contains(rejected.Body.String(), `"status":"rejected"`) {
		t.Fatalf("detection with disabled binding = %d %s", rejected.Code, rejected.Body.String())
	}
	recorder.mu.Lock()
	executedWhileDisabled := len(recorder.actions)
	recorder.mu.Unlock()
	if executedWhileDisabled != 0 {
		t.Fatalf("executed actions while disabled = %d, want 0", executedWhileDisabled)
	}

	enabled := performRequest(server, http.MethodPatch, "/api/bindings/"+binding.ID, `{"isEnabled":true}`)
	if enabled.Code != http.StatusOK || !strings.Contains(enabled.Body.String(), `"isEnabled":true`) {
		t.Fatalf("PATCH enable = %d %s", enabled.Code, enabled.Body.String())
	}
	executed := performRequest(server, http.MethodPost, "/internal/detections", strings.Replace(payload, "event-disabled-binding", "event-enabled-binding", 1))
	if executed.Code != http.StatusOK || !strings.Contains(executed.Body.String(), `"status":"executed"`) {
		t.Fatalf("detection after enable = %d %s", executed.Code, executed.Body.String())
	}
}

func TestUpdateBindingEndpointRejectsUnknownAndInvalidRequests(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	logHub := events.NewLogHub()
	server := New(repository, service.New(repository, executor.NewRegistry(&recordingExecutor{}), 0, logHub), slog.New(slog.NewTextHandler(io.Discard, nil)), []string{"*"}, logHub)

	unknown := performRequest(server, http.MethodPatch, "/api/bindings/binding-missing", `{"isEnabled":false}`)
	if unknown.Code != http.StatusNotFound {
		t.Fatalf("unknown binding status = %d, body = %s", unknown.Code, unknown.Body.String())
	}

	missingField := performRequest(server, http.MethodPatch, "/api/bindings/binding-missing", `{}`)
	if missingField.Code != http.StatusBadRequest {
		t.Fatalf("missing isEnabled status = %d, body = %s", missingField.Code, missingField.Body.String())
	}

	wrongType := performRequest(server, http.MethodPatch, "/api/bindings/binding-missing", `{"isEnabled":"off"}`)
	if wrongType.Code != http.StatusBadRequest {
		t.Fatalf("wrong isEnabled type status = %d, body = %s", wrongType.Code, wrongType.Body.String())
	}
}

func TestRelayIRCommandEndpoints(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	ctx := context.Background()
	if _, err := repository.EnqueueIRCommand(ctx, domain.IRCommand{
		ID:           "ir-http-1",
		ControllerID: "main-ir",
		ActionID:     "action-1",
		ActionName:   "冷房 ON",
		Params:       []byte(`{"controllerId":"main-ir","signal":{"protocol":"NEC","code":"0x1","carrierHz":38000},"repeat":1}`),
	}); err != nil {
		t.Fatalf("EnqueueIRCommand() error = %v", err)
	}

	logHub := events.NewLogHub()
	server := NewWithAuth(repository, service.New(repository, executor.NewRegistry(&recordingExecutor{}), 0, logHub), slog.New(slog.NewTextHandler(io.Discard, nil)), []string{"*"}, logHub, AuthOptions{RelayToken: "relay-secret"})

	unauthorized := performRequest(server, http.MethodPost, "/api/relay/ir/commands/claim", `{"controllerId":"main-ir"}`)
	if unauthorized.Code != http.StatusUnauthorized {
		t.Fatalf("claim without token status = %d, want 401", unauthorized.Code)
	}

	claimRequest := httptest.NewRequest(http.MethodPost, "/api/relay/ir/commands/claim", strings.NewReader(`{"controllerId":"main-ir"}`))
	claimRequest.Header.Set("Content-Type", "application/json")
	claimRequest.Header.Set("X-Relay-Token", "relay-secret")
	claimResponse := httptest.NewRecorder()
	server.ServeHTTP(claimResponse, claimRequest)
	if claimResponse.Code != http.StatusOK {
		t.Fatalf("claim status = %d, body = %s", claimResponse.Code, claimResponse.Body.String())
	}
	var claimed struct {
		Commands []domain.IRCommand `json:"commands"`
	}
	if err := json.Unmarshal(claimResponse.Body.Bytes(), &claimed); err != nil {
		t.Fatalf("decode claim: %v", err)
	}
	if len(claimed.Commands) != 1 || claimed.Commands[0].Status != domain.IRCommandInProgress {
		t.Fatalf("claimed commands = %+v, want one IN_PROGRESS", claimed.Commands)
	}

	startRequest := func(body string) *httptest.ResponseRecorder {
		request := httptest.NewRequest(http.MethodPost, "/api/relay/ir/commands/ir-http-1/start", strings.NewReader(body))
		request.Header.Set("Content-Type", "application/json")
		request.Header.Set("X-Relay-Token", "relay-secret")
		response := httptest.NewRecorder()
		server.ServeHTTP(response, request)
		return response
	}
	attempt := claimed.Commands[0].Attempts
	if response := startRequest(`{}`); response.Code != http.StatusBadRequest {
		t.Fatalf("start without attempt status = %d, want 400", response.Code)
	}
	if response := startRequest(fmt.Sprintf(`{"attempt":%d}`, attempt+1)); response.Code != http.StatusConflict {
		t.Fatalf("start with stale attempt status = %d, want 409", response.Code)
	}
	if response := startRequest(fmt.Sprintf(`{"attempt":%d}`, attempt)); response.Code != http.StatusOK {
		t.Fatalf("start status = %d, body = %s", response.Code, response.Body.String())
	}
	if response := startRequest(fmt.Sprintf(`{"attempt":%d}`, attempt)); response.Code != http.StatusOK {
		t.Fatalf("repeated start status = %d, want 200", response.Code)
	}

	reportRequest := func(body string) *httptest.ResponseRecorder {
		request := httptest.NewRequest(http.MethodPost, "/api/relay/ir/commands/ir-http-1/result", strings.NewReader(body))
		request.Header.Set("Content-Type", "application/json")
		request.Header.Set("X-Relay-Token", "relay-secret")
		response := httptest.NewRecorder()
		server.ServeHTTP(response, request)
		return response
	}
	if response := reportRequest(`{"success":true}`); response.Code != http.StatusBadRequest {
		t.Fatalf("report without attempt status = %d, want 400", response.Code)
	}
	if response := reportRequest(fmt.Sprintf(`{"attempt":%d}`, attempt)); response.Code != http.StatusBadRequest {
		t.Fatalf("report without success status = %d, want 400", response.Code)
	}
	if response := reportRequest(fmt.Sprintf(`{"attempt":%d,"success":true}`, attempt+1)); response.Code != http.StatusConflict {
		t.Fatalf("stale attempt status = %d, want 409", response.Code)
	}
	if response := reportRequest(fmt.Sprintf(`{"attempt":%d,"success":true,"result":{"ok":true,"state":"learning"}}`, attempt)); response.Code != http.StatusOK {
		t.Fatalf("report status = %d, body = %s", response.Code, response.Body.String())
	}
	stored, err := repository.IRCommandByID(ctx, "ir-http-1")
	if err != nil {
		t.Fatalf("IRCommandByID() error = %v", err)
	}
	if string(stored.Result) != `{"ok":true,"state":"learning"}` {
		t.Fatalf("stored result = %s", stored.Result)
	}
	if response := reportRequest(fmt.Sprintf(`{"attempt":%d,"success":true}`, attempt)); response.Code != http.StatusConflict {
		t.Fatalf("duplicate report status = %d, want 409 (keep first result)", response.Code)
	}

	missingStart := httptest.NewRequest(http.MethodPost, "/api/relay/ir/commands/ir-missing/start", strings.NewReader(`{"attempt":1}`))
	missingStart.Header.Set("Content-Type", "application/json")
	missingStart.Header.Set("X-Relay-Token", "relay-secret")
	missingStartResponse := httptest.NewRecorder()
	server.ServeHTTP(missingStartResponse, missingStart)
	if missingStartResponse.Code != http.StatusNotFound {
		t.Fatalf("start unknown status = %d, want 404", missingStartResponse.Code)
	}

	missing := httptest.NewRequest(http.MethodPost, "/api/relay/ir/commands/ir-missing/result", strings.NewReader(`{"attempt":1,"success":true}`))
	missing.Header.Set("Content-Type", "application/json")
	missing.Header.Set("X-Relay-Token", "relay-secret")
	missingResponse := httptest.NewRecorder()
	server.ServeHTTP(missingResponse, missing)
	if missingResponse.Code != http.StatusNotFound {
		t.Fatalf("report unknown status = %d, want 404", missingResponse.Code)
	}
}

func TestRelayEndpointsAreDisabledWithoutToken(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	logHub := events.NewLogHub()
	server := NewWithAuth(repository, service.New(repository, executor.NewRegistry(&recordingExecutor{}), 0, logHub), slog.New(slog.NewTextHandler(io.Discard, nil)), []string{"*"}, logHub, AuthOptions{})

	response := performRequest(server, http.MethodPost, "/api/relay/ir/commands/claim", `{"controllerId":"main-ir"}`)
	if response.Code != http.StatusServiceUnavailable {
		t.Fatalf("claim without configured token status = %d, want 503", response.Code)
	}
}

func relayClaimServer(t *testing.T, repository store.Store, logger *slog.Logger) http.Handler {
	t.Helper()
	logHub := events.NewLogHub()
	return NewWithAuth(repository, service.New(repository, executor.NewRegistry(&recordingExecutor{}), 0, logHub), logger, []string{"*"}, logHub, AuthOptions{RelayToken: "relay-secret"})
}

func relayClaimRequest(body string) *http.Request {
	request := httptest.NewRequest(http.MethodPost, "/api/relay/ir/commands/claim", strings.NewReader(body))
	request.Header.Set("Content-Type", "application/json")
	request.Header.Set("X-Relay-Token", "relay-secret")
	return request
}

func TestRelayIRClaimLongPollReturnsWhenCommandArrives(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	server := relayClaimServer(t, repository, slog.New(slog.NewTextHandler(io.Discard, nil)))

	type result struct {
		response *httptest.ResponseRecorder
		elapsed  time.Duration
	}
	done := make(chan result, 1)
	go func() {
		start := time.Now()
		response := httptest.NewRecorder()
		server.ServeHTTP(response, relayClaimRequest(`{"controllerId":"main-ir","limit":5,"waitSeconds":5}`))
		done <- result{response: response, elapsed: time.Since(start)}
	}()

	time.Sleep(300 * time.Millisecond)
	if _, err := repository.EnqueueIRCommand(context.Background(), domain.IRCommand{
		ControllerID: "main-ir",
		ActionID:     "action-long-poll",
		Params:       []byte(`{"controllerId":"main-ir"}`),
	}); err != nil {
		t.Fatalf("EnqueueIRCommand() error = %v", err)
	}

	got := <-done
	if got.response.Code != http.StatusOK {
		t.Fatalf("claim status = %d, body = %s", got.response.Code, got.response.Body.String())
	}
	var claimed struct {
		Commands []domain.IRCommand `json:"commands"`
	}
	if err := json.Unmarshal(got.response.Body.Bytes(), &claimed); err != nil {
		t.Fatalf("decode claim: %v", err)
	}
	if len(claimed.Commands) != 1 || claimed.Commands[0].ActionID != "action-long-poll" {
		t.Fatalf("claimed commands = %+v, want the new command", claimed.Commands)
	}
	// 保留中でも、命令が来たら待ち時間の残りを待たずに返す。
	// 200ms 間隔の見直しと通信を足しても、通常時は1秒未満に収まる見込み。
	if got.elapsed > time.Second {
		t.Fatalf("claim took %v, want under 1s", got.elapsed)
	}
}

func TestRelayIRClaimLongPollTimesOutEmpty(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	server := relayClaimServer(t, repository, slog.New(slog.NewTextHandler(io.Discard, nil)))

	start := time.Now()
	response := httptest.NewRecorder()
	server.ServeHTTP(response, relayClaimRequest(`{"controllerId":"main-ir","waitSeconds":1}`))
	elapsed := time.Since(start)
	if response.Code != http.StatusOK {
		t.Fatalf("claim status = %d, body = %s", response.Code, response.Body.String())
	}
	var claimed struct {
		Commands []domain.IRCommand `json:"commands"`
	}
	if err := json.Unmarshal(response.Body.Bytes(), &claimed); err != nil {
		t.Fatalf("decode claim: %v", err)
	}
	if len(claimed.Commands) != 0 {
		t.Fatalf("claimed commands = %+v, want none", claimed.Commands)
	}
	if elapsed < 900*time.Millisecond || elapsed > 3*time.Second {
		t.Fatalf("claim took %v, want about the 1s wait", elapsed)
	}
}

func TestRelayIRClaimRejectsInvalidWaitSeconds(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	server := relayClaimServer(t, repository, slog.New(slog.NewTextHandler(io.Discard, nil)))
	response := httptest.NewRecorder()
	server.ServeHTTP(response, relayClaimRequest(`{"controllerId":"main-ir","waitSeconds":26}`))
	if response.Code != http.StatusBadRequest {
		t.Fatalf("claim status = %d, body = %s", response.Code, response.Body.String())
	}
}

func TestRelayIRClaimLogsLatencySegments(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	var logs bytes.Buffer
	server := relayClaimServer(t, repository, slog.New(slog.NewJSONHandler(&logs, nil)))
	detectedAt := time.Now().UTC().Add(-500 * time.Millisecond)
	if _, err := repository.EnqueueIRCommand(context.Background(), domain.IRCommand{
		ControllerID: "main-ir",
		ActionID:     "action-latency",
		Params:       []byte(`{"controllerId":"main-ir"}`),
		DetectedAt:   &detectedAt,
	}); err != nil {
		t.Fatalf("EnqueueIRCommand() error = %v", err)
	}

	response := httptest.NewRecorder()
	server.ServeHTTP(response, relayClaimRequest(`{"controllerId":"main-ir"}`))
	if response.Code != http.StatusOK {
		t.Fatalf("claim status = %d, body = %s", response.Code, response.Body.String())
	}
	output := logs.String()
	for _, want := range []string{`"msg":"ir command claimed"`, `"commandId":"`, `"queueWaitMs":`, `"detectedAt":"`, `"detectToQueueMs":`} {
		if !strings.Contains(output, want) {
			t.Fatalf("claim log = %s, want %s", output, want)
		}
	}
}

// saveDuringClaimStore は、claim の呼び出しが始まった後に保存が完了する状況を作る。
// 保存側はロック保持中に createdAt を決めるため、claim 開始時の時刻を使うと
// queueWaitMs が負になる。
type saveDuringClaimStore struct {
	store.Store
	delay time.Duration
}

func (s *saveDuringClaimStore) ClaimIRCommands(ctx context.Context, controllerID string, limit int, lease time.Duration, now time.Time) ([]domain.IRCommand, error) {
	select {
	case <-time.After(s.delay):
	case <-ctx.Done():
		return nil, ctx.Err()
	}
	if _, err := s.Store.EnqueueIRCommand(ctx, domain.IRCommand{
		ID:           "ir-during-claim",
		ControllerID: controllerID,
		Params:       []byte(`{"controllerId":"main-ir"}`),
	}); err != nil {
		return nil, err
	}
	return s.Store.ClaimIRCommands(ctx, controllerID, limit, lease, now)
}

func TestRelayIRClaimQueueWaitIsNotNegativeWhenSaveFinishesDuringClaim(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	var logs bytes.Buffer
	server := relayClaimServer(t, &saveDuringClaimStore{Store: repository, delay: 50 * time.Millisecond}, slog.New(slog.NewJSONHandler(&logs, nil)))

	response := httptest.NewRecorder()
	server.ServeHTTP(response, relayClaimRequest(`{"controllerId":"main-ir"}`))
	if response.Code != http.StatusOK {
		t.Fatalf("claim status = %d, body = %s", response.Code, response.Body.String())
	}

	found := false
	for _, line := range strings.Split(strings.TrimSpace(logs.String()), "\n") {
		var entry struct {
			Msg         string `json:"msg"`
			CommandID   string `json:"commandId"`
			QueueWaitMs int64  `json:"queueWaitMs"`
		}
		if err := json.Unmarshal([]byte(line), &entry); err != nil {
			continue
		}
		if entry.Msg != "ir command claimed" {
			continue
		}
		found = true
		if entry.QueueWaitMs < 0 {
			t.Fatalf("queueWaitMs = %d for %s, want >= 0", entry.QueueWaitMs, entry.CommandID)
		}
	}
	if !found {
		t.Fatalf("claim log = %s, want an ir command claimed entry", logs.String())
	}
}

type slowClaimStore struct {
	store.Store
	delay time.Duration
}

func (s *slowClaimStore) ClaimIRCommands(ctx context.Context, controllerID string, limit int, lease time.Duration, now time.Time) ([]domain.IRCommand, error) {
	select {
	case <-time.After(s.delay):
	case <-ctx.Done():
		return nil, ctx.Err()
	}
	return s.Store.ClaimIRCommands(ctx, controllerID, limit, lease, now)
}

func TestRelayIRClaimWaitAppliesToSlowStore(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	server := relayClaimServer(t, &slowClaimStore{Store: repository, delay: 1250 * time.Millisecond}, slog.New(slog.NewTextHandler(io.Discard, nil)))

	start := time.Now()
	response := httptest.NewRecorder()
	server.ServeHTTP(response, relayClaimRequest(`{"controllerId":"main-ir","waitSeconds":1}`))
	elapsed := time.Since(start)
	if response.Code != http.StatusOK {
		t.Fatalf("claim status = %d, body = %s", response.Code, response.Body.String())
	}
	var claimed struct {
		Commands []domain.IRCommand `json:"commands"`
	}
	if err := json.Unmarshal(response.Body.Bytes(), &claimed); err != nil {
		t.Fatalf("decode claim: %v", err)
	}
	if claimed.Commands == nil || len(claimed.Commands) != 0 {
		t.Fatalf("claimed = %+v, want an empty list", claimed.Commands)
	}
	// DB が遅くても、待機の期限を超えて保留しない。
	if elapsed > 1300*time.Millisecond {
		t.Fatalf("claim took %v, want about the 1s wait", elapsed)
	}
}

func TestRelayIRClaimStopsWhenClientDisconnects(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	server := relayClaimServer(t, repository, slog.New(slog.NewTextHandler(io.Discard, nil)))

	ctx, cancel := context.WithCancel(context.Background())
	request := relayClaimRequest(`{"controllerId":"main-ir","waitSeconds":20}`).WithContext(ctx)
	done := make(chan struct{})
	start := time.Now()
	go func() {
		server.ServeHTTP(httptest.NewRecorder(), request)
		close(done)
	}()
	time.Sleep(100 * time.Millisecond)
	cancel()
	select {
	case <-done:
	case <-time.After(3 * time.Second):
		t.Fatalf("claim did not stop after the client disconnected")
	}
	if elapsed := time.Since(start); elapsed > 2*time.Second {
		t.Fatalf("claim took %v after the client disconnected", elapsed)
	}
}

func TestRelayIRCompleteLogsReportDelayNotDeviceTime(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	ctx := context.Background()
	startedAt := time.Now().UTC().Add(-100 * time.Millisecond)
	if _, err := repository.EnqueueIRCommand(ctx, domain.IRCommand{
		ID:           "ir-report",
		ControllerID: "main-ir",
		Params:       []byte(`{"controllerId":"main-ir"}`),
		StartedAt:    &startedAt,
		Status:       domain.IRCommandInProgress,
		Attempts:     1,
	}); err != nil {
		t.Fatalf("EnqueueIRCommand() error = %v", err)
	}

	var logs bytes.Buffer
	server := relayClaimServer(t, repository, slog.New(slog.NewJSONHandler(&logs, nil)))
	request := httptest.NewRequest(http.MethodPost, "/api/relay/ir/commands/ir-report/result", strings.NewReader(`{"attempt":1,"success":true}`))
	request.Header.Set("Content-Type", "application/json")
	request.Header.Set("X-Relay-Token", "relay-secret")
	response := httptest.NewRecorder()
	server.ServeHTTP(response, request)
	if response.Code != http.StatusOK {
		t.Fatalf("result status = %d, body = %s", response.Code, response.Body.String())
	}
	output := logs.String()
	if !strings.Contains(output, `"msg":"ir command result received"`) || !strings.Contains(output, `"reportDelayMs":`) {
		t.Fatalf("result log = %s, want reportDelayMs", output)
	}
	if strings.Contains(output, `"sendMs":`) {
		t.Fatalf("result log = %s, must not report device send time", output)
	}
}

func TestMotionsEndpointExposesAndUpdatesEnabledFlag(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	logHub := events.NewLogHub()
	t.Cleanup(logHub.Close)
	server := New(repository, service.New(repository, executor.NewRegistry(&recordingExecutor{}), 0, logHub), slog.New(slog.NewTextHandler(io.Discard, nil)), []string{"*"}, logHub)

	response := performRequest(server, http.MethodGet, "/api/motions", "")
	if response.Code != http.StatusOK {
		t.Fatalf("GET /api/motions = %d %s", response.Code, response.Body.String())
	}
	var list struct {
		Motions []domain.Motion `json:"motions"`
	}
	if err := json.Unmarshal(response.Body.Bytes(), &list); err != nil {
		t.Fatalf("decode motions: %v", err)
	}
	enabled := map[string]bool{}
	for _, motion := range list.Motions {
		enabled[motion.Code] = motion.IsEnabled
	}
	if !enabled["POSE_RIGHT_HAND_UP"] || enabled["MOTION_CLAP"] {
		t.Fatalf("default isEnabled = %+v, want POSE_RIGHT_HAND_UP true and MOTION_CLAP false", enabled)
	}

	response = performRequest(server, http.MethodPatch, "/api/motions/motion-clap", `{"isEnabled":true}`)
	if response.Code != http.StatusOK {
		t.Fatalf("PATCH = %d %s", response.Code, response.Body.String())
	}
	var updated domain.Motion
	if err := json.Unmarshal(response.Body.Bytes(), &updated); err != nil {
		t.Fatalf("decode patched motion: %v", err)
	}
	if updated.ID != "motion-clap" || !updated.IsEnabled {
		t.Fatalf("patched motion = %+v, want enabled motion-clap", updated)
	}

	response = performRequest(server, http.MethodGet, "/api/motions", "")
	if err := json.Unmarshal(response.Body.Bytes(), &list); err != nil {
		t.Fatalf("decode motions after patch: %v", err)
	}
	for _, motion := range list.Motions {
		if motion.Code == "MOTION_CLAP" && !motion.IsEnabled {
			t.Fatal("MOTION_CLAP is still disabled after PATCH")
		}
	}

	if response := performRequest(server, http.MethodPatch, "/api/motions/missing", `{"isEnabled":true}`); response.Code != http.StatusNotFound {
		t.Fatalf("missing motion PATCH = %d %s, want 404", response.Code, response.Body.String())
	}
	if response := performRequest(server, http.MethodPatch, "/api/motions/motion-clap", `{"isEnabled":"yes"}`); response.Code != http.StatusBadRequest {
		t.Fatalf("invalid isEnabled PATCH = %d %s, want 400", response.Code, response.Body.String())
	}
	if response := performRequest(server, http.MethodPatch, "/api/motions/motion-clap", `{}`); response.Code != http.StatusBadRequest {
		t.Fatalf("missing isEnabled PATCH = %d %s, want 400", response.Code, response.Body.String())
	}
}
