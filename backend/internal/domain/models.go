package domain

import (
	"crypto/rand"
	"encoding/json"
	"fmt"
	"time"
)

type Camera struct {
	ID        string    `json:"id"`
	Name      string    `json:"name"`
	StreamURL string    `json:"streamUrl"`
	Location  string    `json:"location"`
	IsEnabled bool      `json:"isEnabled"`
	CreatedAt time.Time `json:"createdAt"`
}

type Motion struct {
	ID          string `json:"id"`
	Code        string `json:"code"`
	Name        string `json:"name"`
	Description string `json:"description"`
	IsEnabled   bool   `json:"isEnabled"`
}

type Appliance struct {
	ID              string       `json:"id"`
	Name            string       `json:"name"`
	Category        string       `json:"category"`
	ControlProvider ProviderType `json:"controlProvider"`
	ControllerID    string       `json:"controllerId,omitempty"`
	CreatedAt       time.Time    `json:"createdAt"`
}

type ProviderType string

const (
	ProviderTuya    ProviderType = "TUYA"
	ProviderESP32IR ProviderType = "ESP32_IR"
)

// EffectiveControlProvider keeps appliances created before provider-aware
// device registration compatible with the original Tuya-only behavior.
func (a Appliance) EffectiveControlProvider() ProviderType {
	if a.ControlProvider == "" {
		return ProviderTuya
	}
	return a.ControlProvider
}

type Action struct {
	ID           string          `json:"id"`
	ApplianceID  string          `json:"applianceId"`
	Name         string          `json:"name"`
	ProviderType ProviderType    `json:"providerType"`
	Params       json.RawMessage `json:"params"`
}

type MotionBinding struct {
	ID        string    `json:"id"`
	CameraID  string    `json:"cameraId,omitempty"`
	MotionID  string    `json:"motionId"`
	ActionID  string    `json:"actionId"`
	IsEnabled bool      `json:"isEnabled"`
	CreatedAt time.Time `json:"createdAt"`
}

type ActionLogStatus string

const (
	LogSuccess     ActionLogStatus = "SUCCESS"
	LogFailed      ActionLogStatus = "FAILED"
	LogCoolingDown ActionLogStatus = "COOLING_DOWN"
)

type ActionLog struct {
	ID           string          `json:"id"`
	EventID      string          `json:"eventId"`
	CameraID     string          `json:"cameraId"`
	CameraName   string          `json:"cameraName,omitempty"`
	MotionCode   string          `json:"motionCode"`
	MotionName   string          `json:"motionName,omitempty"`
	ActionID     string          `json:"actionId,omitempty"`
	ActionName   string          `json:"actionName,omitempty"`
	Status       ActionLogStatus `json:"status"`
	ErrorMessage string          `json:"errorMessage,omitempty"`
	DetectedAt   time.Time       `json:"detectedAt"`
}

type DetectionEvent struct {
	EventID    string    `json:"event_id"`
	CameraID   string    `json:"camera_id"`
	MotionCode string    `json:"motion_code"`
	Confidence float64   `json:"confidence"`
	DetectedAt time.Time `json:"detected_at"`
}

type CreateApplianceInput struct {
	Name            string       `json:"name"`
	Category        string       `json:"category"`
	ControlProvider ProviderType `json:"controlProvider"`
	ControllerID    string       `json:"controllerId,omitempty"`
}

type CreateActionInput struct {
	ApplianceID  string          `json:"applianceId"`
	Name         string          `json:"name"`
	ProviderType ProviderType    `json:"providerType"`
	Params       json.RawMessage `json:"params"`
}

// IRCommandStatus は家の中継役が処理する赤外線命令の状態。
type IRCommandStatus string

const (
	IRCommandPending    IRCommandStatus = "PENDING"
	IRCommandInProgress IRCommandStatus = "IN_PROGRESS"
	IRCommandDone       IRCommandStatus = "DONE"
)

type IRCommandType string

const (
	IRCommandSend        IRCommandType = "send"
	IRCommandLearnStart  IRCommandType = "learn_start"
	IRCommandLearnStatus IRCommandType = "learn_status"
	IRCommandLearnStop   IRCommandType = "learn_stop"
)

// IRCommand は home-relay が処理する赤外線命令。
// Params は send なら action の IR パラメータ、学習なら controllerId などを保持する。
type IRCommand struct {
	ID           string          `json:"id"`
	Type         IRCommandType   `json:"type"`
	ControllerID string          `json:"controllerId"`
	ActionID     string          `json:"actionId,omitempty"`
	ActionName   string          `json:"actionName,omitempty"`
	Params       json.RawMessage `json:"params"`
	// DetectedAt は元になったジェスチャ検出の時刻（自動実行のみ）。
	// 遅延の計測用で、送信の可否には使わない。
	DetectedAt *time.Time `json:"detectedAt,omitempty"`
	// Result は学習命令の結果（ok/state/capture/message）。send では未使用。
	Result         json.RawMessage `json:"result,omitempty"`
	Status         IRCommandStatus `json:"status"`
	Attempts       int             `json:"attempts"`
	LeaseExpiresAt *time.Time      `json:"leaseExpiresAt,omitempty"`
	// StartedAt は中継役が送信を開始した時刻。未設定のままリースが切れた
	// 命令は未送信なので再取得できる。
	StartedAt *time.Time `json:"startedAt,omitempty"`
	Error     string     `json:"error,omitempty"`
	CreatedAt time.Time  `json:"createdAt"`
	UpdatedAt time.Time  `json:"updatedAt"`
}

type CreateBindingInput struct {
	CameraID string `json:"cameraId,omitempty"`
	MotionID string `json:"motionId"`
	ActionID string `json:"actionId"`
}

type DetectionClaim struct {
	Duplicate bool
	Log       *ActionLog
	Action    *Action
}

func NewID(prefix string) (string, error) {
	var value [16]byte
	if _, err := rand.Read(value[:]); err != nil {
		return "", fmt.Errorf("generate id: %w", err)
	}
	value[6] = (value[6] & 0x0f) | 0x40
	value[8] = (value[8] & 0x3f) | 0x80
	return fmt.Sprintf("%s-%x-%x-%x-%x-%x", prefix, value[0:4], value[4:6], value[6:8], value[8:10], value[10:16]), nil
}
