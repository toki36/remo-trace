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
	"sync"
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

	detectedAt := time.Now().UTC().Add(-2 * time.Second)
	result, err := appService.ProcessDetection(ctx, domain.DetectionEvent{
		EventID:    "event-ir-relay",
		CameraID:   "demo-camera-1",
		MotionCode: "POSE_RIGHT_HAND_UP",
		Confidence: 0.9,
		DetectedAt: detectedAt,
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
	if claimed[0].DetectedAt == nil || !claimed[0].DetectedAt.Equal(detectedAt) {
		t.Fatalf("detectedAt = %v, want %v", claimed[0].DetectedAt, detectedAt)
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

// irEnqueueGuardStore は停止命令の保存失敗や、期限切れ ctx での保存を模擬する。
type irEnqueueGuardStore struct {
	store.Store
	mu            sync.Mutex
	failStop      bool
	rejectDoneCtx bool
	stops         []string
}

func (s *irEnqueueGuardStore) EnqueueIRCommand(ctx context.Context, command domain.IRCommand) (domain.IRCommand, error) {
	s.mu.Lock()
	failStop := s.failStop
	rejectDone := s.rejectDoneCtx
	s.mu.Unlock()
	if rejectDone && ctx.Err() != nil {
		return domain.IRCommand{}, ctx.Err()
	}
	if failStop && command.Type == domain.IRCommandLearnStop {
		return domain.IRCommand{}, errors.New("stop queue unavailable")
	}
	enqueued, err := s.Store.EnqueueIRCommand(ctx, command)
	if err == nil && command.Type == domain.IRCommandLearnStop {
		s.mu.Lock()
		s.stops = append(s.stops, command.ActionID)
		s.mu.Unlock()
	}
	return enqueued, err
}

func (s *irEnqueueGuardStore) setFailStop(fail bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.failStop = fail
}

func (s *irEnqueueGuardStore) stopActions() []string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return append([]string(nil), s.stops...)
}

func TestRelayLearningStopUsesDetachedContextAfterRequestCancelled(t *testing.T) {
	appService, repository, action := irRelayService(t)
	// リクエストの ctx が終わった状態での保存を拒否し、後片付けが独立した
	// context で行われていることを確認する。
	guard := &irEnqueueGuardStore{Store: repository, rejectDoneCtx: true}
	appService.store = guard

	ctx, cancel := context.WithCancel(context.Background())
	type result struct {
		session IRLearningSession
		err     error
	}
	ch := make(chan result, 1)
	go func() {
		session, err := appService.StartIRLearning(ctx, action.ApplianceID, 10*time.Second)
		ch <- result{session: session, err: err}
	}()
	time.Sleep(300 * time.Millisecond)
	cancel()
	started := <-ch
	if started.err == nil {
		t.Fatalf("StartIRLearning() = %+v, want error after request cancellation", started.session)
	}
	if stops := guard.stopActions(); len(stops) != 1 || stops[0] == "" {
		t.Fatalf("stop actions = %+v, want one stop for the cancelled start", stops)
	}
}

func TestRelayLearningStartKeepsSessionWhenStopSaveFails(t *testing.T) {
	ctx := context.Background()
	appService, repository, action := irRelayService(t)
	guard := &irEnqueueGuardStore{Store: repository, failStop: true}
	appService.store = guard

	type result struct {
		session IRLearningSession
		err     error
	}
	ch := make(chan result, 1)
	go func() {
		session, err := appService.StartIRLearning(ctx, action.ApplianceID, 5*time.Second)
		ch <- result{session: session, err: err}
	}()
	startCommand := claimIRCommand(t, repository, domain.IRCommandLearnStart, json.RawMessage(`{"ok":false,"state":"error","message":"busy"}`))
	started := <-ch
	if started.err == nil {
		t.Fatalf("StartIRLearning() = %+v, want error", started.session)
	}
	if !strings.Contains(started.err.Error(), "stop queue unavailable") {
		t.Fatalf("StartIRLearning() error = %v, want the stop save failure", started.err)
	}

	appService.irMu.Lock()
	kept := appService.irSessions[startCommand.ID] != nil && appService.activeIRSessionID == startCommand.ID
	appService.irMu.Unlock()
	if !kept {
		t.Fatalf("session was dropped although stop could not be queued")
	}

	// 保存が回復したら、後続の status が停止を再試行する。
	guard.setFailStop(false)
	if _, err := appService.IRLearningStatus(ctx, action.ApplianceID); !errors.Is(err, ErrIRLearningTimeout) {
		t.Fatalf("IRLearningStatus() error = %v, want ErrIRLearningTimeout", err)
	}
	if stops := guard.stopActions(); len(stops) != 1 || stops[0] != startCommand.ID {
		t.Fatalf("stop actions = %+v, want %s", stops, startCommand.ID)
	}
}

func TestRelayLearningStartKeepsExpiredSessionWhenStopSaveFails(t *testing.T) {
	ctx := context.Background()
	appService, repository, action := irRelayService(t)

	session, _ := startRelayLearning(t, appService, repository, action.ApplianceID, 5*time.Second)
	appService.irMu.Lock()
	appService.irSessions[session.SessionID].ExpiresAt = time.Now().Add(-time.Second)
	appService.irMu.Unlock()

	guard := &irEnqueueGuardStore{Store: repository, failStop: true}
	appService.store = guard

	if _, err := appService.StartIRLearning(ctx, action.ApplianceID, 5*time.Second); err == nil {
		t.Fatalf("StartIRLearning() error = nil, want stop save failure")
	}
	appService.irMu.Lock()
	kept := appService.irSessions[session.SessionID] != nil && appService.activeIRSessionID == session.SessionID
	appService.irMu.Unlock()
	if !kept {
		t.Fatalf("expired session was replaced although stop could not be queued")
	}

	guard.setFailStop(false)
	retried, _ := startRelayLearning(t, appService, repository, action.ApplianceID, 5*time.Second)
	if retried.SessionID == session.SessionID {
		t.Fatalf("retried start reused the expired session %s", session.SessionID)
	}
	if stops := guard.stopActions(); len(stops) != 1 || stops[0] != session.SessionID {
		t.Fatalf("stop actions = %+v, want %s", stops, session.SessionID)
	}
}

func TestRelayLearningConfirmKeepsExpiredSessionWhenStopSaveFails(t *testing.T) {
	ctx := context.Background()
	appService, repository, action := irRelayService(t)

	session, _ := startRelayLearning(t, appService, repository, action.ApplianceID, 5*time.Second)
	appService.irMu.Lock()
	appService.irSessions[session.SessionID].ExpiresAt = time.Now().Add(-time.Second)
	appService.irMu.Unlock()

	guard := &irEnqueueGuardStore{Store: repository, failStop: true}
	appService.store = guard
	input := ConfirmIRLearningInput{SessionID: session.SessionID, CaptureID: "cap-1", Name: "冷房 ON 2"}
	if _, err := appService.ConfirmIRLearning(ctx, action.ApplianceID, input); err == nil {
		t.Fatalf("ConfirmIRLearning() error = nil, want stop save failure")
	}
	appService.irMu.Lock()
	kept := appService.irSessions[session.SessionID] != nil && appService.activeIRSessionID == session.SessionID
	appService.irMu.Unlock()
	if !kept {
		t.Fatalf("expired session was dropped although stop could not be queued")
	}

	guard.setFailStop(false)
	if _, err := appService.ConfirmIRLearning(ctx, action.ApplianceID, input); !errors.Is(err, ErrIRLearningTimeout) {
		t.Fatalf("ConfirmIRLearning() error = %v, want ErrIRLearningTimeout on retry", err)
	}
	if stops := guard.stopActions(); len(stops) != 1 || stops[0] != session.SessionID {
		t.Fatalf("stop actions = %+v, want %s", stops, session.SessionID)
	}
	appService.irMu.Lock()
	stillKept := appService.irSessions[session.SessionID] != nil
	appService.irMu.Unlock()
	if stillKept {
		t.Fatalf("session was kept after the stop was queued")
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

func TestExecuteActionSupersedesPendingSendInRelayMode(t *testing.T) {
	ctx := context.Background()
	appService, repository, action := irRelayService(t)

	// 連続で3回押しても、キューに残る send は最後の1件だけ。
	for i := 0; i < 3; i++ {
		result, err := appService.ExecuteAction(ctx, action.ID)
		if err != nil {
			t.Fatalf("ExecuteAction() #%d error = %v", i, err)
		}
		if !result.Queued {
			t.Fatalf("ExecuteAction() #%d = %+v, want queued", i, result)
		}
	}

	claimed, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, time.Now().UTC())
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(claimed) != 1 || claimed[0].ActionID != action.ID {
		t.Fatalf("claimed = %+v, want only the latest send", claimed)
	}

	// 操作ログ（ActionLog）は実行の記録なので、置き換えても3件残る。
	logs, err := repository.ListLogs(ctx, 10)
	if err != nil {
		t.Fatalf("ListLogs() error = %v", err)
	}
	manual := 0
	for _, log := range logs {
		if log.ActionID == action.ID && log.MotionCode == "MANUAL_TRIGGER" {
			manual++
		}
	}
	if manual != 3 {
		t.Fatalf("manual logs = %d, want 3 (ActionLog must not be rewritten)", manual)
	}
}
