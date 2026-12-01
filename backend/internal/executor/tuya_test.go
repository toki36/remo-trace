package executor

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"strconv"
	"strings"
	"testing"

	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/config"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/domain"
)

func TestTuyaDryRunAllowsConfiguredEnvironmentSlot(t *testing.T) {
	client, err := NewTuya(config.TuyaConfig{
		Region:    "us",
		DryRun:    true,
		DeviceIDs: map[string]string{"PLUG_A_ID": ""},
	}, slog.New(slog.NewTextHandler(io.Discard, nil)))
	if err != nil {
		t.Fatalf("NewTuya() error = %v", err)
	}
	action := domain.Action{ID: "action-1", ProviderType: domain.ProviderTuya, Params: json.RawMessage(`{"deviceIdEnv":"PLUG_A_ID","value":true}`)}
	if err := client.Validate(action); err != nil {
		t.Fatalf("Validate() error = %v", err)
	}
	if err := client.Execute(context.Background(), action); err != nil {
		t.Fatalf("Execute() error = %v", err)
	}
}

func TestTuyaRejectsUnapprovedEnvironmentVariable(t *testing.T) {
	client, err := NewTuya(config.TuyaConfig{Region: "us", DryRun: true, DeviceIDs: map[string]string{}}, slog.Default())
	if err != nil {
		t.Fatalf("NewTuya() error = %v", err)
	}
	action := domain.Action{ProviderType: domain.ProviderTuya, Params: json.RawMessage(`{"deviceIdEnv":"HOME","value":true}`)}
	err = client.Validate(action)
	if err == nil || !strings.Contains(err.Error(), "not allowed") {
		t.Fatalf("Validate() error = %v, want allow-list error", err)
	}
}

func TestTuyaRequiresBooleanValue(t *testing.T) {
	client, err := NewTuya(config.TuyaConfig{Region: "jp", DryRun: true, DeviceIDs: map[string]string{}}, slog.Default())
	if err != nil {
		t.Fatalf("NewTuya() error = %v", err)
	}
	action := domain.Action{ProviderType: domain.ProviderTuya, Params: json.RawMessage(`{"deviceId":"device-1"}`)}
	err = client.Validate(action)
	if err == nil || !strings.Contains(err.Error(), "value is required") {
		t.Fatalf("Validate() error = %v, want value error", err)
	}
}

func TestTuyaRejectsUnknownParams(t *testing.T) {
	client, err := NewTuya(config.TuyaConfig{Region: "us", DryRun: true, DeviceIDs: map[string]string{}}, slog.Default())
	if err != nil {
		t.Fatalf("NewTuya() error = %v", err)
	}
	action := domain.Action{ProviderType: domain.ProviderTuya, Params: json.RawMessage(`{"deviceId":"device-1","value":true,"typo":true}`)}
	err = client.Validate(action)
	if err == nil || !strings.Contains(err.Error(), "unknown field") {
		t.Fatalf("Validate() error = %v, want unknown field error", err)
	}
}

func newStateTuya(resp DeviceStateResponse, err error) *Tuya {
	return &Tuya{fetchState: func(context.Context, string) (DeviceStateResponse, error) {
		return resp, err
	}}
}

func TestTuyaGetStateReturnsOnlineValue(t *testing.T) {
	client := newStateTuya(DeviceStateResponse{
		Success: true,
		Result:  []DeviceStateResult{{Code: "switch", Value: true}},
	}, nil)

	state, err := client.GetState(context.Background(), "device-1", "")
	if err != nil {
		t.Fatalf("GetState() error = %v", err)
	}
	if !state.Online || state.SwitchCode != "switch" {
		t.Fatalf("GetState() state = %+v, want online switch", state)
	}
	if state.Value == nil || !*state.Value {
		t.Fatalf("GetState() value = %v, want true", state.Value)
	}
}

func TestTuyaGetStateTreats20404AsOffline(t *testing.T) {
	client := newStateTuya(DeviceStateResponse{Code: 20404, Message: "device offline", Success: false}, nil)

	state, err := client.GetState(context.Background(), "device-1", "switch_1")
	if err != nil {
		t.Fatalf("GetState() error = %v, want nil for offline device", err)
	}
	if state.Online || state.Value != nil || state.SwitchCode != "switch_1" {
		t.Fatalf("GetState() state = %+v, want offline with switch_1 and unknown value", state)
	}
}

func TestTuyaGetStateReturnsErrorForUnknownFailures(t *testing.T) {
	cases := []struct {
		name string
		code int
		msg  string
	}{
		{name: "permission", code: 28841002, msg: "permission denied"},
		{name: "token", code: 28841003, msg: "token invalid"},
		{name: "rate limit", code: 1106, msg: "rate limit exceeded"},
		{name: "unknown", code: 12345, msg: "unexpected failure"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			client := newStateTuya(DeviceStateResponse{Code: tc.code, Message: tc.msg, Success: false}, nil)

			state, err := client.GetState(context.Background(), "device-1", "switch")
			if err == nil {
				t.Fatalf("GetState() error = nil, want an error for code %d", tc.code)
			}
			if !strings.Contains(err.Error(), strconv.Itoa(tc.code)) || !strings.Contains(err.Error(), tc.msg) {
				t.Fatalf("GetState() error = %v, want code and message", err)
			}
			if state.Online || state.Value != nil {
				t.Fatalf("GetState() state = %+v, want unknown state", state)
			}
		})
	}
}

func TestTuyaGetStateWrapsFetchError(t *testing.T) {
	client := newStateTuya(DeviceStateResponse{}, fmt.Errorf("network down"))

	_, err := client.GetState(context.Background(), "device-1", "switch")
	if err == nil || !strings.Contains(err.Error(), "fetch Tuya device state") || !strings.Contains(err.Error(), "network down") {
		t.Fatalf("GetState() error = %v, want wrapped fetch error", err)
	}
}

func TestNewTuyaSetsStateFetcher(t *testing.T) {
	client, err := NewTuya(config.TuyaConfig{Region: "us", DryRun: true}, slog.Default())
	if err != nil {
		t.Fatalf("NewTuya() error = %v", err)
	}
	if client.fetchState == nil {
		t.Fatal("NewTuya() fetchState = nil, want the default fetcher")
	}
}
