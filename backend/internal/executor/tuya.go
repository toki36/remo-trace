package executor

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"regexp"
	"strings"

	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/config"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/domain"
	"github.com/tuya/tuya-connector-go/connector"
	"github.com/tuya/tuya-connector-go/connector/env"
	"github.com/tuya/tuya-connector-go/connector/httplib"
)

var (
	deviceIDPattern   = regexp.MustCompile(`^[A-Za-z0-9_-]+$`)
	switchCodePattern = regexp.MustCompile(`^[A-Za-z0-9_]+$`)

	// ErrDryRun は dry-run モードで実機状態を取得しようとしたときに返される。
	// 呼び出し側は state を返さずに「不明」として扱う。
	ErrDryRun = errors.New("tuya state is unavailable in dry-run mode")
)

type Tuya struct {
	dryRun    bool
	deviceIDs map[string]string
	logger    *slog.Logger
	// fetchState は /devices/{id}/status を取得する。テストでレスポンスを差し替える。
	fetchState func(context.Context, string) (DeviceStateResponse, error)
}

type TuyaParams struct {
	DeviceID    string `json:"deviceId"`
	DeviceIDEnv string `json:"deviceIdEnv"`
	SwitchCode  string `json:"switchCode"`
	Value       *bool  `json:"value"`
}

type tuyaResponse struct {
	Code    int    `json:"code"`
	Message string `json:"msg"`
	Success bool   `json:"success"`
	Result  bool   `json:"result"`
}

// DeviceStateResult は Tuya OpenAPI の /devices/{id}/status レスポンス result 部。
// `code` ごとに最新値 `value` が返る。value は bool/string/number など型がさまざまで
// くるので interface{} で受け取り、呼び出し側で解釈する。
type DeviceStateResult struct {
	Code  string `json:"code"`
	Value any    `json:"value"`
}

type DeviceStateResponse struct {
	Code    int                 `json:"code"`
	Message string              `json:"msg"`
	Success bool                `json:"success"`
	Result  []DeviceStateResult `json:"result"`
}

// DeviceState は executor 間でやり取りする正規化された現在状態。
// value が確定できないときは nil (unknown) として返す。
type DeviceState struct {
	Online     bool
	SwitchCode string
	Value      *bool
}

func NewTuya(cfg config.TuyaConfig, logger *slog.Logger) (*Tuya, error) {
	apiHost, messageHost, err := tuyaHosts(cfg.Region)
	if err != nil {
		return nil, err
	}
	if !cfg.DryRun {
		connector.InitWithOptions(
			env.WithApiHost(apiHost),
			env.WithMsgHost(messageHost),
			env.WithAccessID(cfg.AccessID),
			env.WithAccessKey(cfg.SecretKey),
			env.WithDebugMode(cfg.Debug),
		)
	}
	return &Tuya{dryRun: cfg.DryRun, deviceIDs: cfg.DeviceIDs, logger: logger, fetchState: fetchTuyaDeviceState}, nil
}

// fetchTuyaDeviceState は Tuya Cloud からデバイスの状態を取得する。
func fetchTuyaDeviceState(ctx context.Context, deviceID string) (DeviceStateResponse, error) {
	var resp DeviceStateResponse
	if err := connector.MakeGetRequest(
		ctx,
		connector.WithAPIUri(fmt.Sprintf("/v1.0/iot-03/devices/%s/status", deviceID)),
		connector.WithResp(&resp),
	); err != nil {
		return DeviceStateResponse{}, err
	}
	return resp, nil
}

func (t *Tuya) Validate(action domain.Action) error {
	_, _, _, err := t.command(action)
	return err
}

// GetState は指定 device の現在状態を Tuya Cloud から取得する。
// switchCode が空文字の場合は "switch" をデフォルトとする。
// dry-run モードではオンライン状態を取得できないため ErrDryRun を返す。
func (t *Tuya) GetState(ctx context.Context, deviceID, switchCode string) (DeviceState, error) {
	if !deviceIDPattern.MatchString(strings.TrimPrefix(deviceID, "dry-run:")) {
		return DeviceState{}, fmt.Errorf("Tuya device ID contains invalid characters")
	}
	if t.dryRun {
		return DeviceState{}, ErrDryRun
	}
	code := strings.TrimSpace(switchCode)
	if code == "" {
		code = "switch"
	}
	if !switchCodePattern.MatchString(code) {
		return DeviceState{}, fmt.Errorf("Tuya switchCode contains invalid characters")
	}
	resp, err := t.fetchState(ctx, deviceID)
	if err != nil {
		return DeviceState{}, fmt.Errorf("fetch Tuya device state: %w", err)
	}
	if !resp.Success {
		// 20404 はデバイスがオフライン。状態は取得できないが、操作自体は失敗ではない。
		if resp.Code == 20404 {
			return DeviceState{Online: false, SwitchCode: code}, nil
		}
		// 権限・レート制限・未知のコードは、状態が分からないのでエラーにする。
		// 20404 以外をオフラインとして扱うと、画面が消灯と誤表示する。
		return DeviceState{}, fmt.Errorf("Tuya device state request failed: code=%d msg=%s", resp.Code, strings.TrimSpace(resp.Message))
	}
	state := DeviceState{Online: true, SwitchCode: code}
	for _, item := range resp.Result {
		if item.Code != code {
			continue
		}
		switch v := item.Value.(type) {
		case bool:
			b := v
			state.Value = &b
		case string:
			switch v {
			case "true", "on", "1":
				b := true
				state.Value = &b
			case "false", "off", "0":
				b := false
				state.Value = &b
			}
		}
		break
	}
	return state, nil
}

func (t *Tuya) Execute(ctx context.Context, action domain.Action) error {
	deviceID, switchCode, value, err := t.command(action)
	if err != nil {
		return err
	}
	if t.dryRun {
		t.logger.Info("Tuya dry-run command", "action_id", action.ID, "device_id", deviceID, "switch_code", switchCode, "value", value)
		return nil
	}

	payload, err := json.Marshal(map[string]any{
		"commands": []map[string]any{{"code": switchCode, "value": value}},
	})
	if err != nil {
		return fmt.Errorf("encode Tuya command: %w", err)
	}
	response := tuyaResponse{}
	err = connector.MakePostRequest(
		ctx,
		connector.WithAPIUri(fmt.Sprintf("/v1.0/iot-03/devices/%s/commands", deviceID)),
		connector.WithPayload(payload),
		connector.WithResp(&response),
	)
	if err != nil {
		return fmt.Errorf("send Tuya command: %w", err)
	}
	if !response.Success || !response.Result {
		return fmt.Errorf("Tuya rejected command: code=%d message=%s", response.Code, response.Message)
	}
	t.logger.Info("Tuya command succeeded", "action_id", action.ID, "device_id", deviceID, "value", value)
	return nil
}

// ResolveDevice は action の params を解釈して device ID / switch code を返す。
// 状態取得など、command 実行を伴わない場面でも params を一貫して解釈するために使う。
func (t *Tuya) ResolveDevice(action domain.Action) (deviceID, switchCode string, err error) {
	deviceID, switchCode, _, err = t.command(action)
	return deviceID, switchCode, err
}

func (t *Tuya) command(action domain.Action) (string, string, bool, error) {
	var params TuyaParams
	decoder := json.NewDecoder(bytes.NewReader(action.Params))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&params); err != nil {
		return "", "", false, fmt.Errorf("decode Tuya params: %w", err)
	}
	if err := decoder.Decode(&struct{}{}); err != io.EOF {
		return "", "", false, fmt.Errorf("Tuya params must contain one JSON object")
	}
	if params.DeviceID != "" && params.DeviceIDEnv != "" {
		return "", "", false, fmt.Errorf("use either deviceId or deviceIdEnv, not both")
	}
	deviceID := strings.TrimSpace(params.DeviceID)
	if deviceID == "" && params.DeviceIDEnv != "" {
		var ok bool
		deviceID, ok = t.deviceIDs[params.DeviceIDEnv]
		if !ok {
			return "", "", false, fmt.Errorf("deviceIdEnv is not allowed: %s", params.DeviceIDEnv)
		}
		if deviceID == "" && t.dryRun {
			deviceID = "dry-run:" + params.DeviceIDEnv
		}
	}
	if deviceID == "" {
		return "", "", false, fmt.Errorf("Tuya device ID is not configured")
	}
	if !deviceIDPattern.MatchString(strings.TrimPrefix(deviceID, "dry-run:")) {
		return "", "", false, fmt.Errorf("Tuya device ID contains invalid characters")
	}
	switchCode := strings.TrimSpace(params.SwitchCode)
	if switchCode == "" {
		switchCode = "switch"
	}
	if !switchCodePattern.MatchString(switchCode) {
		return "", "", false, fmt.Errorf("Tuya switchCode contains invalid characters")
	}
	if params.Value == nil {
		return "", "", false, fmt.Errorf("Tuya params.value is required")
	}
	return deviceID, switchCode, *params.Value, nil
}

func tuyaHosts(region string) (string, string, error) {
	switch region {
	case "cn":
		return httplib.URL_CN, httplib.MSG_CN, nil
	case "us":
		return httplib.URL_US, httplib.MSG_US, nil
	case "eu":
		return httplib.URL_EU, httplib.MSG_EU, nil
	case "in":
		return httplib.URL_IN, httplib.MSG_IN, nil
	case "jp":
		return "https://openapi.tuyajp.com", "pulsar+ssl://mqe.tuyajp.com:7285/", nil
	default:
		return "", "", fmt.Errorf("unsupported Tuya region: %s", region)
	}
}
