package service

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/config"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/domain"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/events"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/executor"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/store"
)

type noopActionExecutor struct{}

func (noopActionExecutor) Validate(domain.Action) error                 { return nil }
func (noopActionExecutor) Execute(context.Context, domain.Action) error { return nil }

func unavailableIRService(t *testing.T) (*Service, *store.Memory, domain.Action) {
	return irService(t, "http://127.0.0.1:1")
}

func irService(t *testing.T, irBaseURL string, options ...Option) (*Service, *store.Memory, domain.Action) {
	t.Helper()
	ctx := context.Background()
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	appliance, err := repository.CreateAppliance(ctx, domain.CreateApplianceInput{
		Name:            "テスト用エアコン",
		Category:        "エアコン",
		ControlProvider: domain.ProviderESP32IR,
		ControllerID:    "main-ir",
	})
	if err != nil {
		t.Fatalf("CreateAppliance() error = %v", err)
	}
	params, err := json.Marshal(map[string]any{
		"controllerId": "main-ir",
		"signal": map[string]any{
			"protocol":  "NEC",
			"bits":      32,
			"code":      "0x20DF10EF",
			"carrierHz": 38000,
		},
		"repeat": 1,
	})
	if err != nil {
		t.Fatalf("Marshal() error = %v", err)
	}
	action, err := repository.CreateAction(ctx, domain.CreateActionInput{
		ApplianceID:  appliance.ID,
		Name:         "冷房 ON",
		ProviderType: domain.ProviderESP32IR,
		Params:       params,
	})
	if err != nil {
		t.Fatalf("CreateAction() error = %v", err)
	}
	ir := executor.NewIR(config.IRConfig{
		ControllerID:    "main-ir",
		BaseURL:         irBaseURL,
		APIKey:          "test-key",
		RequestTimeout:  200 * time.Millisecond,
		LearningTimeout: time.Second,
	}, slog.New(slog.NewTextHandler(io.Discard, nil)))
	registry := executor.NewRegistry(noopActionExecutor{}, ir)
	logHub := events.NewLogHub()
	return New(repository, registry, 0, logHub, options...), repository, action
}

func irRelayService(t *testing.T) (*Service, *store.Memory, domain.Action) {
	t.Helper()
	return irService(t, "", WithIRRelayMode(true))
}

func TestExecuteActionFailsWithoutRelayOrController(t *testing.T) {
	ctx := context.Background()
	appService, repository, action := irService(t, "")

	result, err := appService.ExecuteAction(ctx, action.ID)
	if err != nil {
		t.Fatalf("ExecuteAction() error = %v", err)
	}
	if result.Success || result.Queued {
		t.Fatalf("ExecuteAction() = %+v, want failure without relay or URL", result)
	}
	if !strings.Contains(result.Message, "not configured") {
		t.Fatalf("message = %q, want not configured", result.Message)
	}

	claimed, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, time.Now().UTC())
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(claimed) != 0 {
		t.Fatalf("claimed = %+v, want nothing queued", claimed)
	}

	if _, err := appService.IRHealth(ctx, action.ApplianceID); !errors.Is(err, executor.ErrIRNotConfigured) {
		t.Fatalf("IRHealth() error = %v, want ErrIRNotConfigured", err)
	}
}

func TestExecuteActionQueuesIRCommandInRelayMode(t *testing.T) {
	ctx := context.Background()
	appService, repository, action := irRelayService(t)

	result, err := appService.ExecuteAction(ctx, action.ID)
	if err != nil {
		t.Fatalf("ExecuteAction() error = %v", err)
	}
	if !result.Success {
		t.Fatalf("ExecuteAction() = %+v, want success in relay mode", result)
	}
	if !strings.Contains(result.Message, "中継役") {
		t.Fatalf("message = %q, want relay notice", result.Message)
	}

	claimed, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, time.Now().UTC())
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(claimed) != 1 || claimed[0].ActionID != action.ID {
		t.Fatalf("claimed = %+v, want the action queued", claimed)
	}
}

func TestDetectionQueuesIRCommandInRelayMode(t *testing.T) {
	ctx := context.Background()
	appService, repository, action := irRelayService(t)
	if _, err := repository.CreateBinding(ctx, domain.CreateBindingInput{
		MotionID: "motion-pose-right-hand-up",
		ActionID: action.ID,
	}); err != nil {
		t.Fatalf("CreateBinding() error = %v", err)
	}

	result, err := appService.ProcessDetection(ctx, domain.DetectionEvent{
		EventID:    "event-ir-relay",
		CameraID:   "demo-camera-1",
		MotionCode: "POSE_RIGHT_HAND_UP",
		Confidence: 0.9,
		DetectedAt: time.Now().UTC(),
	})
	if err != nil {
		t.Fatalf("ProcessDetection() error = %v", err)
	}
	if result.Status != "executed" {
		t.Fatalf("status = %q, want executed (accepted for relay)", result.Status)
	}
	if result.Log == nil || result.Log.Status != domain.LogSuccess {
		t.Fatalf("log = %+v, want success", result.Log)
	}

	claimed, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, time.Now().UTC())
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(claimed) != 1 || claimed[0].ActionID != action.ID {
		t.Fatalf("claimed = %+v, want the detected action queued", claimed)
	}
}

func TestIRHealthReportsRelayMode(t *testing.T) {
	ctx := context.Background()
	appService, _, action := irRelayService(t)

	health, err := appService.IRHealth(ctx, action.ApplianceID)
	if err != nil {
		t.Fatalf("IRHealth() error = %v", err)
	}
	if !health.RelayMode || health.State != "relay" || !health.OK {
		t.Fatalf("health = %+v, want relay health", health)
	}
}

func claimIRCommand(t *testing.T, repository *store.Memory, commandType domain.IRCommandType, result json.RawMessage) domain.IRCommand {
	t.Helper()
	ctx := context.Background()
	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		items, err := repository.ClaimIRCommands(ctx, "main-ir", 10, time.Minute, time.Now().UTC())
		if err != nil {
			t.Fatalf("ClaimIRCommands() error = %v", err)
		}
		for _, item := range items {
			if item.Type != commandType {
				continue
			}
			if err := repository.StartIRCommand(ctx, item.ID, item.Attempts, time.Now().UTC()); err != nil {
				t.Fatalf("StartIRCommand() error = %v", err)
			}
			if err := repository.CompleteIRCommand(ctx, item.ID, item.Attempts, true, "", result, time.Now().UTC()); err != nil {
				t.Fatalf("CompleteIRCommand() error = %v", err)
			}
			return item
		}
		time.Sleep(20 * time.Millisecond)
	}
	t.Fatalf("no %s command was queued", commandType)
	return domain.IRCommand{}
}

func startRelayLearning(t *testing.T, appService *Service, repository *store.Memory, applianceID string, timeout time.Duration) (IRLearningSession, domain.IRCommand) {
	t.Helper()
	type result struct {
		session IRLearningSession
		err     error
	}
	ch := make(chan result, 1)
	go func() {
		session, err := appService.StartIRLearning(context.Background(), applianceID, timeout)
		ch <- result{session: session, err: err}
	}()
	command := claimIRCommand(t, repository, domain.IRCommandLearnStart, json.RawMessage(`{"ok":true,"state":"learning"}`))
	started := <-ch
	if started.err != nil {
		t.Fatalf("StartIRLearning() error = %v", started.err)
	}
	return started.session, command
}

func TestRelayLearningCaptureConfirmAndStop(t *testing.T) {
	ctx := context.Background()
	appService, repository, action := irRelayService(t)

	session, startCommand := startRelayLearning(t, appService, repository, action.ApplianceID, 5*time.Second)
	if session.State != "learning" {
		t.Fatalf("session = %+v, want learning", session)
	}
	if startCommand.ID != session.SessionID {
		t.Fatalf("start command id = %s, session id = %s", startCommand.ID, session.SessionID)
	}

	type statusResult struct {
		session IRLearningSession
		err     error
	}
	statusCh := make(chan statusResult, 1)
	go func() {
		status, err := appService.IRLearningStatus(ctx, action.ApplianceID)
		statusCh <- statusResult{session: status, err: err}
	}()
	capture := json.RawMessage(`{"ok":true,"state":"captured","capture":{"captureId":"cap-1","isRepeat":false,"signal":{"protocol":"NEC","bits":32,"code":"0x20DF10EF","carrierHz":38000}}}`)
	statusCommand := claimIRCommand(t, repository, domain.IRCommandLearnStatus, capture)
	if statusCommand.ID == "" || statusCommand.ActionID != session.SessionID {
		t.Fatalf("status command = %+v, want unique id for session %s", statusCommand, session.SessionID)
	}
	result := <-statusCh
	if result.err != nil {
		t.Fatalf("IRLearningStatus() error = %v", result.err)
	}
	if result.session.State != "captured" || result.session.Capture == nil || result.session.Capture.CaptureID != "cap-1" {
		t.Fatalf("status session = %+v, want captured", result.session)
	}

	confirmed, err := appService.ConfirmIRLearning(ctx, action.ApplianceID, ConfirmIRLearningInput{
		SessionID: session.SessionID,
		CaptureID: "cap-1",
		Name:      "冷房 ON 2",
		Repeat:    1,
	})
	if err != nil {
		t.Fatalf("ConfirmIRLearning() error = %v", err)
	}
	if confirmed.Name != "冷房 ON 2" || confirmed.ProviderType != domain.ProviderESP32IR {
		t.Fatalf("confirmed = %+v", confirmed)
	}

	stopCommand := claimIRCommand(t, repository, domain.IRCommandLearnStop, nil)
	if stopCommand.ID == "" || stopCommand.ActionID != session.SessionID {
		t.Fatalf("stop command = %+v, want unique id for session %s", stopCommand, session.SessionID)
	}
}

func TestRelayLearningStartFailureDoesNotCreateSession(t *testing.T) {
	ctx := context.Background()
	appService, repository, action := irRelayService(t)

	type result struct {
		session IRLearningSession
		err     error
	}
	ch := make(chan result, 1)
	go func() {
		session, err := appService.StartIRLearning(ctx, action.ApplianceID, 5*time.Second)
		ch <- result{session: session, err: err}
	}()
	claimIRCommand(t, repository, domain.IRCommandLearnStart, json.RawMessage(`{"ok":false,"state":"error","message":"busy"}`))
	started := <-ch
	if started.err == nil {
		t.Fatalf("StartIRLearning() = %+v, want error", started.session)
	}
	if _, err := appService.IRLearningStatus(ctx, action.ApplianceID); !errors.Is(err, ErrIRLearningNotFound) {
		t.Fatalf("IRLearningStatus() error = %v, want ErrIRLearningNotFound", err)
	}
}

func TestRelayLearningStartAfterRequestDeadlineIsStopped(t *testing.T) {
	ctx := context.Background()
	appService, repository, action := irRelayService(t)

	type result struct {
		session IRLearningSession
		err     error
	}
	ch := make(chan result, 1)
	go func() {
		session, err := appService.StartIRLearning(ctx, action.ApplianceID, 5*time.Second)
		ch <- result{session: session, err: err}
	}()
	time.Sleep(5200 * time.Millisecond)
	startCommand := claimIRCommand(t, repository, domain.IRCommandLearnStart, json.RawMessage(`{"ok":true,"state":"learning"}`))
	started := <-ch
	if started.err == nil {
		t.Fatalf("StartIRLearning() = %+v, want expired error", started.session)
	}
	stopCommand := claimIRCommand(t, repository, domain.IRCommandLearnStop, nil)
	if stopCommand.ActionID != startCommand.ID {
		t.Fatalf("stop command action = %s, want start command %s", stopCommand.ActionID, startCommand.ID)
	}
}

func TestRelayLearningStatusDeduplicatesStatusCommands(t *testing.T) {
	ctx := context.Background()
	appService, repository, action := irRelayService(t)

	session, _ := startRelayLearning(t, appService, repository, action.ApplianceID, 5*time.Second)

	first := make(chan error, 1)
	second := make(chan error, 1)
	go func() {
		_, err := appService.IRLearningStatus(ctx, action.ApplianceID)
		first <- err
	}()
	go func() {
		_, err := appService.IRLearningStatus(ctx, action.ApplianceID)
		second <- err
	}()
	capture := json.RawMessage(`{"ok":true,"state":"captured","capture":{"captureId":"cap-2","isRepeat":false,"signal":{"protocol":"NEC","bits":32,"code":"0x20DF10EF","carrierHz":38000}}}`)
	claimIRCommand(t, repository, domain.IRCommandLearnStatus, capture)
	if err := <-first; err != nil {
		t.Fatalf("first IRLearningStatus() error = %v", err)
	}
	if err := <-second; err != nil {
		t.Fatalf("second IRLearningStatus() error = %v", err)
	}

	items, err := repository.ClaimIRCommands(ctx, "main-ir", 10, time.Minute, time.Now().UTC())
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	for _, item := range items {
		if item.Type == domain.IRCommandLearnStatus {
			t.Fatalf("unexpected extra learn_status command: %+v", item)
		}
	}
	_ = session
}

func TestRelayLearningTimeoutEnqueuesStop(t *testing.T) {
	ctx := context.Background()
	appService, repository, action := irRelayService(t)

	session, _ := startRelayLearning(t, appService, repository, action.ApplianceID, 5*time.Second)
	appService.irMu.Lock()
	appService.irSessions[session.SessionID].ExpiresAt = time.Now().Add(-time.Second)
	appService.irMu.Unlock()

	_, err := appService.IRLearningStatus(ctx, action.ApplianceID)
	if !errors.Is(err, ErrIRLearningTimeout) {
		t.Fatalf("IRLearningStatus() error = %v, want ErrIRLearningTimeout", err)
	}
	stopCommand := claimIRCommand(t, repository, domain.IRCommandLearnStop, nil)
	if stopCommand.ActionID != session.SessionID {
		t.Fatalf("stop command action = %s, session id = %s", stopCommand.ActionID, session.SessionID)
	}
}

func TestExecuteActionQueuesIRCommandWhenControllerUnavailable(t *testing.T) {
	ctx := context.Background()
	appService, repository, action := unavailableIRService(t)

	result, err := appService.ExecuteAction(ctx, action.ID)
	if err != nil {
		t.Fatalf("ExecuteAction() error = %v", err)
	}
	if result.Success {
		t.Fatalf("ExecuteAction() = %+v, want success=false when queued", result)
	}
	if !strings.Contains(result.Message, "中継役のキュー") {
		t.Fatalf("message = %q, want queue notice", result.Message)
	}

	claimed, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, time.Now().UTC())
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(claimed) != 1 || claimed[0].ActionID != action.ID || claimed[0].ControllerID != "main-ir" {
		t.Fatalf("claimed = %+v, want the queued action for main-ir", claimed)
	}
}

func TestDetectionQueuesIRCommandWhenControllerUnavailable(t *testing.T) {
	ctx := context.Background()
	appService, repository, action := unavailableIRService(t)
	if _, err := repository.CreateBinding(ctx, domain.CreateBindingInput{
		MotionID: "motion-pose-right-hand-up",
		ActionID: action.ID,
	}); err != nil {
		t.Fatalf("CreateBinding() error = %v", err)
	}

	result, err := appService.ProcessDetection(ctx, domain.DetectionEvent{
		EventID:    "event-ir-queue",
		CameraID:   "demo-camera-1",
		MotionCode: "POSE_RIGHT_HAND_UP",
		Confidence: 0.9,
		DetectedAt: time.Now().UTC(),
	})
	if err != nil {
		t.Fatalf("ProcessDetection() error = %v", err)
	}
	if result.Status != "failed" {
		t.Fatalf("status = %q, want failed", result.Status)
	}
	if result.Log == nil || !strings.Contains(result.Log.ErrorMessage, "queued for home relay") {
		t.Fatalf("log = %+v, want queued message", result.Log)
	}

	claimed, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, time.Now().UTC())
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(claimed) != 1 || claimed[0].ActionID != action.ID {
		t.Fatalf("claimed = %+v, want the detected action queued", claimed)
	}
}

func TestExecuteActionDoesNotQueueWhenSendResultIsUnknown(t *testing.T) {
	ctx := context.Background()
	// The controller accepts the request but returns an unreadable body, so the
	// signal may have been sent. Re-sending would double-execute it.
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte("not-json"))
	}))
	defer server.Close()

	appService, repository, action := irService(t, server.URL)
	result, err := appService.ExecuteAction(ctx, action.ID)
	if err != nil {
		t.Fatalf("ExecuteAction() error = %v", err)
	}
	if result.Success {
		t.Fatalf("ExecuteAction() = %+v, want failure for unknown result", result)
	}

	claimed, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, time.Now().UTC())
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(claimed) != 0 {
		t.Fatalf("claimed = %+v, want no queued command for an unknown send result", claimed)
	}
}
