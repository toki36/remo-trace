package store

import (
	"encoding/json"
	"time"

	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/domain"
)

type SeedData struct {
	Cameras    []domain.Camera
	Motions    []domain.Motion
	Appliances []domain.Appliance
	Actions    []domain.Action
	Bindings   []domain.MotionBinding
}

func DefaultSeed(now time.Time) SeedData {
	now = now.UTC()
	params := func(deviceEnv string, on bool) json.RawMessage {
		value, _ := json.Marshal(map[string]any{
			"deviceIdEnv": deviceEnv,
			"switchCode":  "switch",
			"value":       on,
		})
		return value
	}

	return SeedData{
		Cameras: []domain.Camera{
			{ID: "demo-camera-1", Name: "カメラ1", Location: "デモエリア1", IsEnabled: true, CreatedAt: now},
			{ID: "demo-camera-2", Name: "カメラ2", Location: "デモエリア2", IsEnabled: true, CreatedAt: now},
			// クラウド認識の既定 camera_id（#298）。migrations/010 と同じ。
			{ID: "cloud-camera", Name: "クラウド認識", Location: "クラウド", IsEnabled: true, CreatedAt: now},
		},
		Motions: []domain.Motion{
			// 先頭7件は現在の本番既定（NORMAL_STARTUP_MOTION_CODES）で有効。
			{ID: "motion-pose-right-hand-up", Code: "POSE_RIGHT_HAND_UP", Name: "右手上げ", Description: "右手首を右肩より上で0.45秒保持", IsEnabled: true},
			{ID: "motion-pose-left-hand-up", Code: "POSE_LEFT_HAND_UP", Name: "左手上げ", Description: "左手首を左肩より上で0.45秒保持", IsEnabled: true},
			{ID: "motion-swipe-right", Code: "MOTION_SWIPE_RIGHT", Name: "右スワイプ", Description: "右手を右方向へスワイプ", IsEnabled: true},
			{ID: "motion-swipe-left", Code: "MOTION_SWIPE_LEFT", Name: "左スワイプ", Description: "左手を左方向へスワイプ", IsEnabled: true},
			{ID: "motion-finger-snap", Code: "MOTION_FINGER_SNAP", Name: "指パッチン", Description: "右手を曲げた準備姿勢から人差し指を伸ばす", IsEnabled: true},
			{ID: "motion-thumbs-up-move-up", Code: "MOTION_THUMBS_UP_MOVE_UP", Name: "Goodから上", Description: "右手を親指上の状態にして上へ動かす", IsEnabled: true},
			{ID: "motion-thumbs-down-move-down", Code: "MOTION_THUMBS_DOWN_MOVE_DOWN", Name: "Badから下", Description: "右手を親指下の状態にして下へ動かす", IsEnabled: true},
			// 残り4件は本番既定で無効。画面から有効にできる。
			{ID: "motion-clap", Code: "MOTION_CLAP", Name: "拍手", Description: "左右の手を離した状態から近づけて叩く", IsEnabled: false},
			{ID: "motion-open-to-fist-down", Code: "MOTION_OPEN_TO_FIST_DOWN", Name: "パーからグーで下げる", Description: "右手をパーからグーにしながら下へ動かす", IsEnabled: false},
			{ID: "motion-hand-rotate-right", Code: "MOTION_HAND_ROTATE_RIGHT", Name: "右回し", Description: "右手の手のひらを基準から時計回りに30度以上回す", IsEnabled: false},
			{ID: "motion-hand-rotate-left", Code: "MOTION_HAND_ROTATE_LEFT", Name: "左回し", Description: "左手の手のひらを基準から反時計回りに30度以上回す", IsEnabled: false},
		},
		Appliances: []domain.Appliance{
			{ID: "appliance-plug-a", Name: "スマートプラグA", Category: "スマートプラグ", ControlProvider: domain.ProviderTuya, CreatedAt: now},
			{ID: "appliance-plug-b", Name: "スマートプラグB", Category: "スマートプラグ", ControlProvider: domain.ProviderTuya, CreatedAt: now},
			{ID: "appliance-plug-c", Name: "スマートプラグC", Category: "スマートプラグ", ControlProvider: domain.ProviderTuya, CreatedAt: now},
		},
		Actions: []domain.Action{
			{ID: "action-plug-a-on", ApplianceID: "appliance-plug-a", Name: "プラグA オン", ProviderType: domain.ProviderTuya, Params: params("PLUG_A_ID", true)},
			{ID: "action-plug-a-off", ApplianceID: "appliance-plug-a", Name: "プラグA オフ", ProviderType: domain.ProviderTuya, Params: params("PLUG_A_ID", false)},
			{ID: "action-plug-b-on", ApplianceID: "appliance-plug-b", Name: "プラグB オン", ProviderType: domain.ProviderTuya, Params: params("PLUG_B_ID", true)},
			{ID: "action-plug-b-off", ApplianceID: "appliance-plug-b", Name: "プラグB オフ", ProviderType: domain.ProviderTuya, Params: params("PLUG_B_ID", false)},
			{ID: "action-plug-c-on", ApplianceID: "appliance-plug-c", Name: "プラグC オン", ProviderType: domain.ProviderTuya, Params: params("PLUG_C_ID", true)},
			{ID: "action-plug-c-off", ApplianceID: "appliance-plug-c", Name: "プラグC オフ", ProviderType: domain.ProviderTuya, Params: params("PLUG_C_ID", false)},
		},
	}
}
