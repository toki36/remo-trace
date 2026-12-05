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

func TestIRLearningRejectedInRelayMode(t *testing.T) {
	ctx := context.Background()
	appService, _, action := irRelayService(t)

	_, err := appService.StartIRLearning(ctx, action.ApplianceID, 0)
	if !errors.Is(err, ErrIRRelayOnly) {
		t.Fatalf("StartIRLearning() error = %v, want ErrIRRelayOnly", err)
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
