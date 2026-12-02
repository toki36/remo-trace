package api

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"testing"
	"time"

	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/domain"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/executor"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/service"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/store"
)

// dryRunStateExecutor は Tuya の dry-run と同じく、状態取得で ErrDryRun を返す。
type dryRunStateExecutor struct{}

func (e *dryRunStateExecutor) Validate(domain.Action) error                 { return nil }
func (e *dryRunStateExecutor) Execute(context.Context, domain.Action) error { return nil }

func (e *dryRunStateExecutor) ResolveDevice(action domain.Action) (string, string, error) {
	var params struct {
		DeviceID   string `json:"deviceId"`
		SwitchCode string `json:"switchCode"`
	}
	if err := json.Unmarshal(action.Params, &params); err != nil {
		return "", "", err
	}
	if params.SwitchCode == "" {
		params.SwitchCode = "switch"
	}
	return params.DeviceID, params.SwitchCode, nil
}

func (e *dryRunStateExecutor) GetState(context.Context, string, string) (executor.DeviceState, error) {
	return executor.DeviceState{}, executor.ErrDryRun
}

type applianceStateResponse struct {
	ApplianceID string `json:"applianceId"`
	Online      bool   `json:"online"`
	Value       *bool  `json:"value"`
	SwitchCode  string `json:"switchCode"`
	Source      string `json:"source"`
	Error       string `json:"error"`
	States      []struct {
		SwitchCode string `json:"switchCode"`
		Source     string `json:"source"`
	} `json:"states"`
}

func decodeApplianceState(t *testing.T, body []byte) applianceStateResponse {
	t.Helper()
	var state applianceStateResponse
	if err := json.Unmarshal(body, &state); err != nil {
		t.Fatalf("decode appliance state: %v (body = %s)", err, string(body))
	}
	return state
}

func TestApplianceStateEndpointRejectsBlankID(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	server := New(repository, service.New(repository, executor.NewRegistry(&recordingExecutor{}), 0, nil), slog.New(slog.NewTextHandler(io.Discard, nil)), []string{"*"}, nil)

	response := performRequest(server, http.MethodGet, "/api/appliances/%20/state", "")

	if response.Code != http.StatusBadRequest {
		t.Fatalf("status = %d, body = %s, want 400", response.Code, response.Body.String())
	}
	if body := response.Body.String(); body != "{\"error\":\"id is required\"}\n" {
		t.Fatalf("body = %q, want id is required", body)
	}
}

func TestApplianceStateEndpointReturnsNotFoundForUnknownAppliance(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	server := New(repository, service.New(repository, executor.NewRegistry(&recordingExecutor{}), 0, nil), slog.New(slog.NewTextHandler(io.Discard, nil)), []string{"*"}, nil)

	response := performRequest(server, http.MethodGet, "/api/appliances/appliance-missing/state", "")

	if response.Code != http.StatusNotFound {
		t.Fatalf("status = %d, body = %s, want 404", response.Code, response.Body.String())
	}
}

func TestApplianceStateEndpointReturnsDryRunForTuya(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	server := New(repository, service.New(repository, executor.NewRegistry(&dryRunStateExecutor{}), 0, nil), slog.New(slog.NewTextHandler(io.Discard, nil)), []string{"*"}, nil)

	response := performRequest(server, http.MethodGet, "/api/appliances/appliance-plug-a/state", "")

	if response.Code != http.StatusOK {
		t.Fatalf("status = %d, body = %s, want 200", response.Code, response.Body.String())
	}
	state := decodeApplianceState(t, response.Body.Bytes())
	if state.Source != "dry-run" {
		t.Fatalf("source = %q, want dry-run", state.Source)
	}
	if state.Value != nil {
		t.Fatalf("value = %v, want null", *state.Value)
	}
	if state.SwitchCode != "switch" {
		t.Fatalf("switchCode = %q, want switch", state.SwitchCode)
	}
	if len(state.States) != 1 || state.States[0].Source != "dry-run" {
		t.Fatalf("states = %+v, want one dry-run entry", state.States)
	}
}

func TestApplianceStateEndpointReturnsNoActionWithoutActions(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	appliance, err := repository.CreateAppliance(context.Background(), domain.CreateApplianceInput{
		Name: "新しいプラグ", Category: "スマートプラグ", ControlProvider: domain.ProviderTuya,
	})
	if err != nil {
		t.Fatalf("CreateAppliance() error = %v", err)
	}
	server := New(repository, service.New(repository, executor.NewRegistry(&dryRunStateExecutor{}), 0, nil), slog.New(slog.NewTextHandler(io.Discard, nil)), []string{"*"}, nil)

	response := performRequest(server, http.MethodGet, "/api/appliances/"+appliance.ID+"/state", "")

	if response.Code != http.StatusOK {
		t.Fatalf("status = %d, body = %s, want 200", response.Code, response.Body.String())
	}
	state := decodeApplianceState(t, response.Body.Bytes())
	if state.Source != "no-action" {
		t.Fatalf("source = %q, want no-action", state.Source)
	}
	if len(state.States) != 0 {
		t.Fatalf("states = %+v, want none", state.States)
	}
}

func TestApplianceStateEndpointReportsESP32IRControllerHealth(t *testing.T) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	appliance, err := repository.CreateAppliance(context.Background(), domain.CreateApplianceInput{
		Name: "リビング照明", Category: "照明", ControlProvider: domain.ProviderESP32IR, ControllerID: "main-ir",
	})
	if err != nil {
		t.Fatalf("CreateAppliance() error = %v", err)
	}
	registry := executor.NewRegistry(&recordingExecutor{}, &apiFakeIRProvider{})
	server := New(repository, service.New(repository, registry, 0, nil), slog.New(slog.NewTextHandler(io.Discard, nil)), []string{"*"}, nil)

	response := performRequest(server, http.MethodGet, "/api/appliances/"+appliance.ID+"/state", "")

	if response.Code != http.StatusOK {
		t.Fatalf("status = %d, body = %s, want 200", response.Code, response.Body.String())
	}
	state := decodeApplianceState(t, response.Body.Bytes())
	if state.Source != "esp32-ir" {
		t.Fatalf("source = %q, want esp32-ir", state.Source)
	}
	if !state.Online {
		t.Fatalf("online = false, want controller health to mark it online")
	}
	if state.Value != nil {
		t.Fatalf("value = %v, want null", *state.Value)
	}
	if len(state.States) != 0 {
		t.Fatalf("states = %+v, want none for ESP32_IR", state.States)
	}
}
