package store

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/domain"
)

func TestMemoryClaimDetectionIsIdempotentAndEnforcesCooldown(t *testing.T) {
	now := time.Date(2026, 8, 5, 12, 0, 0, 0, time.UTC)
	repository := NewMemory(DefaultSeed(now))
	if _, err := repository.CreateBinding(context.Background(), domain.CreateBindingInput{
		MotionID: "motion-pose-right-hand-up", ActionID: "action-plug-a-on",
	}); err != nil {
		t.Fatalf("CreateBinding() error = %v", err)
	}
	event := domain.DetectionEvent{EventID: "event-1", CameraID: "demo-camera-1", MotionCode: "POSE_RIGHT_HAND_UP", Confidence: .9, DetectedAt: now}

	claim, err := repository.ClaimDetection(context.Background(), event, 5*time.Second, now)
	if err != nil {
		t.Fatalf("first ClaimDetection() error = %v", err)
	}
	if claim.Action == nil || claim.Action.ID != "action-plug-a-on" {
		t.Fatalf("first claim = %+v, want plug A on action", claim)
	}

	duplicate, err := repository.ClaimDetection(context.Background(), event, 5*time.Second, now)
	if err != nil || !duplicate.Duplicate {
		t.Fatalf("duplicate claim = %+v, error = %v", duplicate, err)
	}

	event.EventID = "event-2"
	cooling, err := repository.ClaimDetection(context.Background(), event, 5*time.Second, now.Add(time.Second))
	if err != nil {
		t.Fatalf("cooling ClaimDetection() error = %v", err)
	}
	if cooling.Log == nil || cooling.Log.Status != domain.LogCoolingDown || cooling.Action != nil {
		t.Fatalf("cooling claim = %+v", cooling)
	}

	event.EventID = "event-3"
	ready, err := repository.ClaimDetection(context.Background(), event, 5*time.Second, now.Add(5*time.Second))
	if err != nil || ready.Action == nil {
		t.Fatalf("ready claim = %+v, error = %v", ready, err)
	}
}

func TestMemoryClaimDetectionAcceptsCloudCamera(t *testing.T) {
	now := time.Date(2026, 12, 5, 12, 0, 0, 0, time.UTC)
	repository := NewMemory(DefaultSeed(now))
	if _, err := repository.CreateBinding(context.Background(), domain.CreateBindingInput{
		MotionID: "motion-pose-right-hand-up", ActionID: "action-plug-a-on",
	}); err != nil {
		t.Fatalf("CreateBinding() error = %v", err)
	}

	cameras, err := repository.ListCameras(context.Background())
	if err != nil {
		t.Fatalf("ListCameras() error = %v", err)
	}
	found := false
	for _, camera := range cameras {
		if camera.ID == "cloud-camera" && camera.IsEnabled {
			found = true
			break
		}
	}
	if !found {
		t.Fatalf("ListCameras() = %+v, want enabled cloud-camera", cameras)
	}

	event := domain.DetectionEvent{EventID: "event-cloud-camera", CameraID: "cloud-camera", MotionCode: "POSE_RIGHT_HAND_UP", Confidence: .9, DetectedAt: now}
	claim, err := repository.ClaimDetection(context.Background(), event, 5*time.Second, now)
	if err != nil {
		t.Fatalf("ClaimDetection() error = %v", err)
	}
	if claim.Action == nil || claim.Action.ID != "action-plug-a-on" {
		t.Fatalf("claim = %+v, want action for cloud-camera", claim)
	}
	if claim.Log == nil || claim.Log.CameraName != "クラウド認識" || claim.Log.MotionName != "右手上げ" {
		t.Fatalf("claim log = %+v, want camera and motion names", claim.Log)
	}
}

func TestMemoryClaimDetectionRejectsUnregisteredCamera(t *testing.T) {
	now := time.Date(2026, 12, 5, 12, 0, 0, 0, time.UTC)
	repository := NewMemory(DefaultSeed(now))
	if _, err := repository.CreateBinding(context.Background(), domain.CreateBindingInput{
		MotionID: "motion-pose-right-hand-up", ActionID: "action-plug-a-on",
	}); err != nil {
		t.Fatalf("CreateBinding() error = %v", err)
	}

	event := domain.DetectionEvent{EventID: "event-unregistered-camera", CameraID: "unregistered-camera", MotionCode: "POSE_RIGHT_HAND_UP", Confidence: .9, DetectedAt: now}
	claim, err := repository.ClaimDetection(context.Background(), event, 5*time.Second, now)
	if err != nil {
		t.Fatalf("ClaimDetection() error = %v", err)
	}
	if claim.Action != nil {
		t.Fatalf("claim = %+v, want no action for unregistered camera", claim)
	}
	if claim.Log == nil || claim.Log.Status != domain.LogFailed || !strings.Contains(claim.Log.ErrorMessage, "not registered or enabled") {
		t.Fatalf("claim log = %+v, want FAILED for unregistered camera", claim.Log)
	}
}

func TestMemoryClaimDetectionRejectsDisabledCamera(t *testing.T) {
	now := time.Date(2026, 12, 5, 12, 0, 0, 0, time.UTC)
	seed := DefaultSeed(now)
	for i := range seed.Cameras {
		if seed.Cameras[i].ID == "cloud-camera" {
			seed.Cameras[i].IsEnabled = false
		}
	}
	repository := NewMemory(seed)
	if _, err := repository.CreateBinding(context.Background(), domain.CreateBindingInput{
		MotionID: "motion-pose-right-hand-up", ActionID: "action-plug-a-on",
	}); err != nil {
		t.Fatalf("CreateBinding() error = %v", err)
	}

	event := domain.DetectionEvent{EventID: "event-disabled-camera", CameraID: "cloud-camera", MotionCode: "POSE_RIGHT_HAND_UP", Confidence: .9, DetectedAt: now}
	claim, err := repository.ClaimDetection(context.Background(), event, 5*time.Second, now)
	if err != nil {
		t.Fatalf("ClaimDetection() error = %v", err)
	}
	if claim.Action != nil {
		t.Fatalf("claim = %+v, want no action for disabled camera", claim)
	}
	if claim.Log == nil || claim.Log.Status != domain.LogFailed || !strings.Contains(claim.Log.ErrorMessage, "not registered or enabled") {
		t.Fatalf("claim log = %+v, want FAILED for disabled camera", claim.Log)
	}
}

func TestMemoryCreateBindingUpdatesExistingMotion(t *testing.T) {
	now := time.Date(2026, 8, 5, 12, 0, 0, 0, time.UTC)
	repository := NewMemory(DefaultSeed(now))

	created, err := repository.CreateBinding(context.Background(), domain.CreateBindingInput{
		CameraID: "demo-camera-1", MotionID: "motion-pose-right-hand-up", ActionID: "action-plug-a-on",
	})
	if err != nil {
		t.Fatalf("first CreateBinding() error = %v", err)
	}
	binding, err := repository.CreateBinding(context.Background(), domain.CreateBindingInput{
		CameraID: "demo-camera-2", MotionID: "motion-pose-right-hand-up", ActionID: "action-plug-c-on",
	})
	if err != nil {
		t.Fatalf("CreateBinding() error = %v", err)
	}
	if binding.ID != created.ID || binding.CameraID != "demo-camera-2" || binding.ActionID != "action-plug-c-on" {
		t.Fatalf("binding = %+v, want existing binding updated", binding)
	}
}

func TestMemoryDeleteBinding(t *testing.T) {
	repository := NewMemory(DefaultSeed(time.Now()))
	binding, err := repository.CreateBinding(context.Background(), domain.CreateBindingInput{
		MotionID: "motion-pose-right-hand-up", ActionID: "action-plug-a-on",
	})
	if err != nil {
		t.Fatalf("CreateBinding() error = %v", err)
	}

	if err := repository.DeleteBinding(context.Background(), binding.ID); err != nil {
		t.Fatalf("DeleteBinding() error = %v", err)
	}
	items, err := repository.ListBindings(context.Background())
	if err != nil {
		t.Fatalf("ListBindings() error = %v", err)
	}
	if len(items) != 0 {
		t.Fatalf("bindings = %+v, want no bindings", items)
	}
	if err := repository.DeleteBinding(context.Background(), binding.ID); !errors.Is(err, ErrNotFound) {
		t.Fatalf("second DeleteBinding() error = %v, want ErrNotFound", err)
	}
}

func TestMemoryDeleteActionCascadesToBindings(t *testing.T) {
	repository := NewMemory(DefaultSeed(time.Now()))
	binding, err := repository.CreateBinding(context.Background(), domain.CreateBindingInput{
		MotionID: "motion-pose-right-hand-up", ActionID: "action-plug-a-on",
	})
	if err != nil {
		t.Fatalf("CreateBinding() error = %v", err)
	}

	if err := repository.DeleteAction(context.Background(), "action-plug-a-on"); err != nil {
		t.Fatalf("DeleteAction() error = %v", err)
	}
	if _, err := repository.ActionByID(context.Background(), "action-plug-a-on"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("ActionByID() error = %v, want ErrNotFound", err)
	}
	bindings, err := repository.ListBindings(context.Background())
	if err != nil {
		t.Fatalf("ListBindings() error = %v", err)
	}
	if len(bindings) != 0 {
		t.Fatalf("bindings = %+v, want binding %s deleted with its action", bindings, binding.ID)
	}
	if err := repository.DeleteAction(context.Background(), "action-plug-a-on"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("second DeleteAction() error = %v, want ErrNotFound", err)
	}
}

func TestMemoryMotionBindingAppliesAcrossCameras(t *testing.T) {
	now := time.Date(2026, 8, 5, 12, 0, 0, 0, time.UTC)
	repository := NewMemory(DefaultSeed(now))
	if _, err := repository.CreateBinding(context.Background(), domain.CreateBindingInput{
		CameraID: "demo-camera-1", MotionID: "motion-pose-right-hand-up", ActionID: "action-plug-c-on",
	}); err != nil {
		t.Fatalf("CreateBinding() error = %v", err)
	}
	event := domain.DetectionEvent{EventID: "event-camera-2", CameraID: "demo-camera-2", MotionCode: "POSE_RIGHT_HAND_UP", Confidence: .9, DetectedAt: now}

	claim, err := repository.ClaimDetection(context.Background(), event, 5*time.Second, now)
	if err != nil {
		t.Fatalf("ClaimDetection() error = %v", err)
	}
	if claim.Action == nil || claim.Action.ID != "action-plug-c-on" {
		t.Fatalf("claim = %+v, want global motion action", claim)
	}
}

func TestMemoryHasNoImplicitCameraToDeviceBinding(t *testing.T) {
	now := time.Date(2026, 8, 5, 12, 0, 0, 0, time.UTC)
	repository := NewMemory(DefaultSeed(now))
	event := domain.DetectionEvent{EventID: "event-unbound", CameraID: "demo-camera-1", MotionCode: "POSE_RIGHT_HAND_UP", Confidence: .9, DetectedAt: now}

	claim, err := repository.ClaimDetection(context.Background(), event, 5*time.Second, now)
	if err != nil {
		t.Fatalf("ClaimDetection() error = %v", err)
	}
	if claim.Action != nil || claim.Log == nil || claim.Log.Status != domain.LogFailed || claim.Log.ErrorMessage != "motion binding was not found" {
		t.Fatalf("claim = %+v, want unbound detection without an action", claim)
	}
}

func TestMemorySeedContainsEveryRecognitionMotion(t *testing.T) {
	repository := NewMemory(DefaultSeed(time.Now()))
	motions, err := repository.ListMotions(context.Background())
	if err != nil {
		t.Fatalf("ListMotions() error = %v", err)
	}

	want := map[string]bool{
		"POSE_RIGHT_HAND_UP":           false,
		"POSE_LEFT_HAND_UP":            false,
		"MOTION_SWIPE_RIGHT":           false,
		"MOTION_SWIPE_LEFT":            false,
		"MOTION_FINGER_SNAP":           false,
		"MOTION_THUMBS_UP_MOVE_UP":     false,
		"MOTION_THUMBS_DOWN_MOVE_DOWN": false,
		"MOTION_CLAP":                  false,
		"MOTION_OPEN_TO_FIST_DOWN":     false,
		"MOTION_HAND_ROTATE_RIGHT":     false,
		"MOTION_HAND_ROTATE_LEFT":      false,
	}
	for _, motion := range motions {
		if _, ok := want[motion.Code]; ok {
			want[motion.Code] = true
		}
	}
	for code, found := range want {
		if !found {
			t.Errorf("motion %q is missing from the backend seed", code)
		}
	}
}

func TestMemoryRejectsUnknownDetection(t *testing.T) {
	now := time.Date(2026, 8, 5, 12, 0, 0, 0, time.UTC)
	repository := NewMemory(DefaultSeed(now))
	event := domain.DetectionEvent{EventID: "event-unknown", CameraID: "missing", MotionCode: "POSE_RIGHT_HAND_UP", DetectedAt: now}

	claim, err := repository.ClaimDetection(context.Background(), event, 5*time.Second, now)
	if err != nil {
		t.Fatalf("ClaimDetection() error = %v", err)
	}
	if claim.Log == nil || claim.Log.Status != domain.LogFailed {
		t.Fatalf("claim = %+v, want failed log", claim)
	}
}

func TestMemoryListLogsBeforePagesOlderLogs(t *testing.T) {
	repository := NewMemory(SeedData{})
	ctx := context.Background()
	ids := make([]string, 0, 5)
	for i := 0; i < 5; i++ {
		item, err := repository.AppendLog(ctx, domain.ActionLog{
			EventID:    fmt.Sprintf("event-%d", i),
			CameraID:   "demo-camera-1",
			MotionCode: "POSE_RIGHT_HAND_UP",
			Status:     domain.LogSuccess,
		})
		if err != nil {
			t.Fatalf("AppendLog() error = %v", err)
		}
		ids = append(ids, item.ID)
	}

	first, err := repository.ListLogs(ctx, 2)
	if err != nil {
		t.Fatalf("ListLogs() error = %v", err)
	}
	second, err := repository.ListLogsBefore(ctx, 2, first[len(first)-1].ID)
	if err != nil {
		t.Fatalf("ListLogsBefore() error = %v", err)
	}
	third, err := repository.ListLogsBefore(ctx, 2, second[len(second)-1].ID)
	if err != nil {
		t.Fatalf("ListLogsBefore() error = %v", err)
	}
	rest, err := repository.ListLogsBefore(ctx, 2, third[len(third)-1].ID)
	if err != nil {
		t.Fatalf("ListLogsBefore() error = %v", err)
	}

	pages := [][]domain.ActionLog{first, second, third, rest}
	counts := []int{2, 2, 1, 0}
	seen := make(map[string]bool, len(ids))
	position := len(ids) - 1
	for pageIndex, page := range pages {
		if len(page) != counts[pageIndex] {
			t.Fatalf("page %d length = %d, want %d", pageIndex, len(page), counts[pageIndex])
		}
		for _, item := range page {
			if seen[item.ID] {
				t.Fatalf("log %q returned on more than one page", item.ID)
			}
			seen[item.ID] = true
			if item.ID != ids[position] {
				t.Fatalf("page %d item = %q, want %q (newest first)", pageIndex, item.ID, ids[position])
			}
			position--
		}
	}

	if _, err := repository.ListLogsBefore(ctx, 2, "log-missing"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("ListLogsBefore() with unknown cursor error = %v, want ErrNotFound", err)
	}
}

func TestMemoryUpdateBindingTogglesEnabled(t *testing.T) {
	repository := NewMemory(DefaultSeed(time.Now()))
	ctx := context.Background()
	created, err := repository.CreateBinding(ctx, domain.CreateBindingInput{
		MotionID: "motion-pose-right-hand-up",
		ActionID: "action-plug-a-on",
	})
	if err != nil {
		t.Fatalf("CreateBinding() error = %v", err)
	}

	disabled, err := repository.UpdateBinding(ctx, created.ID, false)
	if err != nil {
		t.Fatalf("UpdateBinding(false) error = %v", err)
	}
	if disabled.IsEnabled {
		t.Fatalf("UpdateBinding(false) = %+v, want disabled", disabled)
	}
	items, err := repository.ListBindings(ctx)
	if err != nil {
		t.Fatalf("ListBindings() error = %v", err)
	}
	if len(items) != 1 || items[0].IsEnabled {
		t.Fatalf("ListBindings() = %+v, want one disabled binding", items)
	}

	enabled, err := repository.UpdateBinding(ctx, created.ID, true)
	if err != nil {
		t.Fatalf("UpdateBinding(true) error = %v", err)
	}
	if !enabled.IsEnabled {
		t.Fatalf("UpdateBinding(true) = %+v, want enabled", enabled)
	}

	if _, err := repository.UpdateBinding(ctx, "binding-missing", false); !errors.Is(err, ErrNotFound) {
		t.Fatalf("UpdateBinding() unknown id error = %v, want ErrNotFound", err)
	}
}

func TestMemoryClaimDetectionPrunesProcessedEventsOlderThanRetention(t *testing.T) {
	now := time.Date(2026, 8, 5, 12, 0, 0, 0, time.UTC)
	repository := NewMemory(DefaultSeed(now))
	ctx := context.Background()
	if _, err := repository.CreateBinding(ctx, domain.CreateBindingInput{
		MotionID: "motion-pose-right-hand-up", ActionID: "action-plug-a-on",
	}); err != nil {
		t.Fatalf("CreateBinding() error = %v", err)
	}
	event := domain.DetectionEvent{EventID: "event-retained", CameraID: "demo-camera-1", MotionCode: "POSE_RIGHT_HAND_UP", Confidence: 0.9, DetectedAt: now}
	if _, err := repository.ClaimDetection(ctx, event, 0, now); err != nil {
		t.Fatalf("first ClaimDetection() error = %v", err)
	}

	withinDay, err := repository.ClaimDetection(ctx, event, 0, now.Add(23*time.Hour))
	if err != nil || !withinDay.Duplicate {
		t.Fatalf("claim within 24h = %+v, error = %v, want duplicate", withinDay, err)
	}

	next := event
	next.EventID = "event-next"
	if _, err := repository.ClaimDetection(ctx, next, 0, now.Add(25*time.Hour)); err != nil {
		t.Fatalf("ClaimDetection(25h later) error = %v", err)
	}
	if _, ok := repository.processed["event-retained"]; ok {
		t.Fatalf("processed events still contain the event older than 24h")
	}

	reclaimed, err := repository.ClaimDetection(ctx, event, 0, now.Add(25*time.Hour))
	if err != nil {
		t.Fatalf("re-claim after retention error = %v", err)
	}
	if reclaimed.Duplicate {
		t.Fatalf("re-claim after retention = %+v, want not duplicate", reclaimed)
	}
}

func TestMemoryIRCommandQueueLeasesAndCompletes(t *testing.T) {
	repository := NewMemory(SeedData{})
	ctx := context.Background()
	now := time.Now().UTC()
	// 同じ controller の send は最新1件に置き換わるため、リースの挙動は
	// 学習命令（置き換えの対象外）で確かめる。
	for i := 0; i < 3; i++ {
		if _, err := repository.EnqueueIRCommand(ctx, domain.IRCommand{
			ID:           fmt.Sprintf("ir-%d", i),
			Type:         domain.IRCommandLearnStatus,
			ControllerID: "main-ir",
			Params:       []byte(`{"controllerId":"main-ir"}`),
			CreatedAt:    now.Add(time.Duration(i) * time.Second),
		}); err != nil {
			t.Fatalf("EnqueueIRCommand() error = %v", err)
		}
	}

	claimed, err := repository.ClaimIRCommands(ctx, "main-ir", 2, time.Minute, now.Add(10*time.Second))
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(claimed) != 2 || claimed[0].ID != "ir-0" || claimed[1].ID != "ir-1" {
		t.Fatalf("claimed = %+v, want ir-0 and ir-1 in order", claimed)
	}
	if claimed[0].Status != domain.IRCommandInProgress || claimed[0].Attempts != 1 {
		t.Fatalf("claimed[0] = %+v, want IN_PROGRESS attempts=1", claimed[0])
	}
	if claimed[0].Type != domain.IRCommandLearnStatus {
		t.Fatalf("claimed[0].Type = %q, want learn_status", claimed[0].Type)
	}

	// The first result is kept; a duplicate or stale attempt is rejected.
	if err := repository.CompleteIRCommand(ctx, "ir-0", 1, true, "", nil, now.Add(10*time.Second)); err != nil {
		t.Fatalf("CompleteIRCommand() error = %v", err)
	}
	if err := repository.CompleteIRCommand(ctx, "ir-0", 1, false, "late duplicate", nil, now.Add(11*time.Second)); !errors.Is(err, ErrConflict) {
		t.Fatalf("duplicate CompleteIRCommand() error = %v, want ErrConflict", err)
	}
	if err := repository.CompleteIRCommand(ctx, "ir-1", 2, true, "", nil, now.Add(11*time.Second)); !errors.Is(err, ErrConflict) {
		t.Fatalf("stale attempt CompleteIRCommand() error = %v, want ErrConflict", err)
	}

	// Announce the send for ir-1: once the lease expires it must not be
	// handed out again, while the unstarted ir-2 can be reclaimed.
	if err := repository.StartIRCommand(ctx, "ir-1", 1, now.Add(12*time.Second)); err != nil {
		t.Fatalf("StartIRCommand() error = %v", err)
	}
	if err := repository.StartIRCommand(ctx, "ir-1", 1, now.Add(13*time.Second)); err != nil {
		t.Fatalf("StartIRCommand() repeated error = %v", err)
	}
	if err := repository.StartIRCommand(ctx, "ir-1", 2, now.Add(13*time.Second)); !errors.Is(err, ErrConflict) {
		t.Fatalf("StartIRCommand() stale attempt error = %v, want ErrConflict", err)
	}
	if err := repository.StartIRCommand(ctx, "ir-missing", 1, now); !errors.Is(err, ErrNotFound) {
		t.Fatalf("StartIRCommand() unknown id error = %v, want ErrNotFound", err)
	}

	// Another claim before expiry only sees ir-2.
	second, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, now.Add(20*time.Second))
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(second) != 1 || second[0].ID != "ir-2" {
		t.Fatalf("second claim = %+v, want only ir-2", second)
	}

	// After expiry ir-1 (sent) is closed as unknown, while ir-2 (not sent) is
	// safely handed out again.
	expired, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, now.Add(2*time.Minute))
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(expired) != 1 || expired[0].ID != "ir-2" || expired[0].Attempts != 2 {
		t.Fatalf("expired claim = %+v, want ir-2 with attempts=2", expired)
	}
	if err := repository.CompleteIRCommand(ctx, "ir-1", 1, true, "", nil, now.Add(3*time.Minute)); !errors.Is(err, ErrConflict) {
		t.Fatalf("CompleteIRCommand() on sent-expired error = %v, want ErrConflict", err)
	}
	if err := repository.CompleteIRCommand(ctx, "ir-2", 2, true, "", nil, now.Add(3*time.Minute)); err != nil {
		t.Fatalf("CompleteIRCommand() for reclaimed command error = %v", err)
	}
	if err := repository.CompleteIRCommand(ctx, "ir-missing", 1, true, "", nil, now); !errors.Is(err, ErrNotFound) {
		t.Fatalf("CompleteIRCommand() unknown id error = %v, want ErrNotFound", err)
	}
}

func TestMemoryIRCommandTypeAndResult(t *testing.T) {
	repository := NewMemory(SeedData{})
	ctx := context.Background()
	now := time.Now().UTC()
	created, err := repository.EnqueueIRCommand(ctx, domain.IRCommand{
		ID:           "ir-learn",
		Type:         domain.IRCommandLearnStatus,
		ControllerID: "main-ir",
		ActionID:     "session-1",
		Params:       []byte(`{"controllerId":"main-ir"}`),
	})
	if err != nil {
		t.Fatalf("EnqueueIRCommand() error = %v", err)
	}
	if created.Type != domain.IRCommandLearnStatus || created.ActionID != "session-1" {
		t.Fatalf("created = %+v", created)
	}

	claimed, err := repository.ClaimIRCommands(ctx, "main-ir", 1, time.Minute, now)
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(claimed) != 1 || claimed[0].Type != domain.IRCommandLearnStatus {
		t.Fatalf("claimed = %+v", claimed)
	}
	result := []byte(`{"ok":true,"state":"captured"}`)
	if err := repository.StartIRCommand(ctx, "ir-learn", 1, now); err != nil {
		t.Fatalf("StartIRCommand() error = %v", err)
	}
	if err := repository.CompleteIRCommand(ctx, "ir-learn", 1, true, "", result, now); err != nil {
		t.Fatalf("CompleteIRCommand() error = %v", err)
	}
	stored, err := repository.IRCommandByID(ctx, "ir-learn")
	if err != nil {
		t.Fatalf("IRCommandByID() error = %v", err)
	}
	if stored.Status != domain.IRCommandDone || string(stored.Result) != string(result) {
		t.Fatalf("stored = %+v, want DONE with result", stored)
	}
	if _, err := repository.IRCommandByID(ctx, "missing"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("IRCommandByID() missing error = %v, want ErrNotFound", err)
	}
}

func TestMemoryIRCommandKeepsDetectedAt(t *testing.T) {
	repository := NewMemory(SeedData{})
	ctx := context.Background()
	detectedAt := time.Now().UTC().Add(-500 * time.Millisecond)
	if _, err := repository.EnqueueIRCommand(ctx, domain.IRCommand{
		ID:           "ir-detected",
		ControllerID: "main-ir",
		DetectedAt:   &detectedAt,
		Params:       []byte(`{"controllerId":"main-ir"}`),
	}); err != nil {
		t.Fatalf("EnqueueIRCommand() error = %v", err)
	}
	claimed, err := repository.ClaimIRCommands(ctx, "main-ir", 1, time.Minute, time.Now().UTC())
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(claimed) != 1 || claimed[0].DetectedAt == nil || !claimed[0].DetectedAt.Equal(detectedAt) {
		t.Fatalf("claimed = %+v, want detectedAt %v", claimed, detectedAt)
	}
}

func TestMemoryLearningStopWaitsForLearningStart(t *testing.T) {
	repository := NewMemory(SeedData{})
	ctx := context.Background()
	now := time.Now().UTC()
	start, err := repository.EnqueueIRCommand(ctx, domain.IRCommand{
		ID:           "ir-learn-start",
		Type:         domain.IRCommandLearnStart,
		ControllerID: "main-ir",
		CreatedAt:    now,
	})
	if err != nil {
		t.Fatalf("EnqueueIRCommand(start) error = %v", err)
	}
	stop, err := repository.EnqueueIRCommand(ctx, domain.IRCommand{
		Type:         domain.IRCommandLearnStop,
		ControllerID: "main-ir",
		ActionID:     start.ID,
		CreatedAt:    now.Add(time.Millisecond),
	})
	if err != nil {
		t.Fatalf("EnqueueIRCommand(stop) error = %v", err)
	}

	// 開始より先に停止を配信しない。
	claimed, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, now.Add(time.Second))
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(claimed) != 1 || claimed[0].ID != start.ID {
		t.Fatalf("claimed = %+v, want only the learning start", claimed)
	}

	// 開始が取得中の間も停止だけを配信しない。
	if err := repository.StartIRCommand(ctx, start.ID, 1, now.Add(time.Second)); err != nil {
		t.Fatalf("StartIRCommand() error = %v", err)
	}
	blocked, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, now.Add(2*time.Second))
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(blocked) != 0 {
		t.Fatalf("claimed = %+v, want nothing while the start is in progress", blocked)
	}

	// 開始が完了してから停止を配信する。
	if err := repository.CompleteIRCommand(ctx, start.ID, 1, true, "", nil, now.Add(2*time.Second)); err != nil {
		t.Fatalf("CompleteIRCommand() error = %v", err)
	}
	afterStart, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, now.Add(3*time.Second))
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(afterStart) != 1 || afterStart[0].ID != stop.ID || afterStart[0].Type != domain.IRCommandLearnStop {
		t.Fatalf("claimed = %+v, want the learning stop", afterStart)
	}
}

func TestMemoryDeleteLogsBefore(t *testing.T) {
	now := time.Date(2026, 12, 3, 12, 0, 0, 0, time.UTC)
	repository := NewMemory(DefaultSeed(now))
	ctx := context.Background()
	ids := make([]string, 0, 3)
	for i := 0; i < 3; i++ {
		item, err := repository.AppendLog(ctx, domain.ActionLog{
			EventID:    fmt.Sprintf("event-retention-%d", i),
			CameraID:   "demo-camera-1",
			MotionCode: "POSE_RIGHT_HAND_UP",
			Status:     domain.LogSuccess,
			DetectedAt: now,
		})
		if err != nil {
			t.Fatalf("AppendLog(%d) error = %v", i, err)
		}
		ids = append(ids, item.ID)
	}
	// AppendLog prepends, so ids[0] is the oldest entry.
	repository.logCreatedAt[ids[0]] = now.Add(-10 * 24 * time.Hour)
	repository.logCreatedAt[ids[1]] = now.Add(-8 * 24 * time.Hour)
	repository.logCreatedAt[ids[2]] = now.Add(-1 * 24 * time.Hour)

	deleted, err := repository.DeleteLogsBefore(ctx, now.Add(-7*24*time.Hour), 10)
	if err != nil {
		t.Fatalf("DeleteLogsBefore() error = %v", err)
	}
	if deleted != 2 {
		t.Fatalf("deleted = %d, want 2", deleted)
	}
	logs, err := repository.ListLogs(ctx, 10)
	if err != nil {
		t.Fatalf("ListLogs() error = %v", err)
	}
	if len(logs) != 1 || logs[0].ID != ids[2] {
		t.Fatalf("remaining logs = %+v, want only %q", logs, ids[2])
	}
	if _, ok := repository.logCreatedAt[ids[1]]; ok {
		t.Fatalf("created_at for deleted log %q still exists", ids[1])
	}
}

func TestMemoryDeleteLogsBeforeHonorsLimitOldestFirst(t *testing.T) {
	now := time.Date(2026, 12, 3, 12, 0, 0, 0, time.UTC)
	repository := NewMemory(DefaultSeed(now))
	ctx := context.Background()
	ids := make([]string, 0, 3)
	for i := 0; i < 3; i++ {
		item, err := repository.AppendLog(ctx, domain.ActionLog{
			EventID:    fmt.Sprintf("event-limit-%d", i),
			CameraID:   "demo-camera-1",
			MotionCode: "POSE_RIGHT_HAND_UP",
			Status:     domain.LogSuccess,
			DetectedAt: now,
		})
		if err != nil {
			t.Fatalf("AppendLog(%d) error = %v", i, err)
		}
		ids = append(ids, item.ID)
	}
	repository.logCreatedAt[ids[0]] = now.Add(-10 * 24 * time.Hour)
	repository.logCreatedAt[ids[1]] = now.Add(-9 * 24 * time.Hour)
	repository.logCreatedAt[ids[2]] = now.Add(-1 * 24 * time.Hour)

	deleted, err := repository.DeleteLogsBefore(ctx, now.Add(-7*24*time.Hour), 1)
	if err != nil {
		t.Fatalf("DeleteLogsBefore() error = %v", err)
	}
	if deleted != 1 {
		t.Fatalf("deleted = %d, want 1", deleted)
	}
	logs, err := repository.ListLogs(ctx, 10)
	if err != nil {
		t.Fatalf("ListLogs() error = %v", err)
	}
	if len(logs) != 2 || logs[0].ID != ids[2] || logs[1].ID != ids[1] {
		t.Fatalf("remaining logs = %+v, want %q and %q", logs, ids[2], ids[1])
	}
}

func TestMemoryDeleteLogsBeforeZeroKeepsEverything(t *testing.T) {
	now := time.Date(2026, 12, 3, 12, 0, 0, 0, time.UTC)
	repository := NewMemory(DefaultSeed(now))
	ctx := context.Background()
	if _, err := repository.AppendLog(ctx, domain.ActionLog{
		EventID: "event-keep", CameraID: "demo-camera-1", MotionCode: "POSE_RIGHT_HAND_UP",
		Status: domain.LogSuccess, DetectedAt: now.Add(-365 * 24 * time.Hour),
	}); err != nil {
		t.Fatalf("AppendLog() error = %v", err)
	}

	deleted, err := repository.DeleteLogsBefore(ctx, now, 0)
	if err != nil {
		t.Fatalf("DeleteLogsBefore() error = %v", err)
	}
	if deleted != 0 {
		t.Fatalf("deleted = %d, want 0", deleted)
	}
	logs, err := repository.ListLogs(ctx, 10)
	if err != nil || len(logs) != 1 {
		t.Fatalf("ListLogs() = %+v, error = %v, want one log", logs, err)
	}
}

func TestMemoryEnqueueSupersedesPendingSends(t *testing.T) {
	repository := NewMemory(SeedData{})
	ctx := context.Background()
	now := time.Now().UTC()
	enqueue := func(id, controller string, commandType domain.IRCommandType, at time.Time) {
		t.Helper()
		if _, err := repository.EnqueueIRCommand(ctx, domain.IRCommand{
			ID:           id,
			Type:         commandType,
			ControllerID: controller,
			Params:       []byte(`{}`),
			CreatedAt:    at,
		}); err != nil {
			t.Fatalf("EnqueueIRCommand(%s) error = %v", id, err)
		}
	}

	enqueue("ir-0", "main-ir", domain.IRCommandSend, now)
	enqueue("ir-learn", "main-ir", domain.IRCommandLearnStart, now.Add(time.Millisecond))
	enqueue("ir-other", "other-ir", domain.IRCommandSend, now.Add(time.Millisecond))
	enqueue("ir-1", "main-ir", domain.IRCommandSend, now.Add(time.Second))
	enqueue("ir-2", "main-ir", domain.IRCommandSend, now.Add(2*time.Second))

	// 古い send は送られずに DONE になり、理由が残る。
	for _, id := range []string{"ir-0", "ir-1"} {
		item, err := repository.IRCommandByID(ctx, id)
		if err != nil {
			t.Fatalf("IRCommandByID(%s) error = %v", id, err)
		}
		if item.Status != domain.IRCommandDone || item.Error != "superseded by newer command" {
			t.Fatalf("%s = %+v, want DONE with superseded message", id, item)
		}
	}
	// 最後の send だけが未送信で残る。
	last, err := repository.IRCommandByID(ctx, "ir-2")
	if err != nil {
		t.Fatalf("IRCommandByID(ir-2) error = %v", err)
	}
	if last.Status != domain.IRCommandPending {
		t.Fatalf("ir-2 = %+v, want PENDING", last)
	}
	// 学習命令と別 controller の send は置き換えない。
	for _, id := range []string{"ir-learn", "ir-other"} {
		item, err := repository.IRCommandByID(ctx, id)
		if err != nil {
			t.Fatalf("IRCommandByID(%s) error = %v", id, err)
		}
		if item.Status != domain.IRCommandPending {
			t.Fatalf("%s = %+v, want PENDING", id, item)
		}
	}
}

func TestMemoryClaimReturnsOnlyLatestSend(t *testing.T) {
	repository := NewMemory(SeedData{})
	ctx := context.Background()
	now := time.Now().UTC()
	if _, err := repository.EnqueueIRCommand(ctx, domain.IRCommand{
		ID:           "ir-old",
		ControllerID: "main-ir",
		Params:       []byte(`{}`),
		CreatedAt:    now,
	}); err != nil {
		t.Fatalf("EnqueueIRCommand(ir-old) error = %v", err)
	}
	first, err := repository.ClaimIRCommands(ctx, "main-ir", 5, 100*time.Millisecond, now.Add(time.Second))
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(first) != 1 || first[0].ID != "ir-old" {
		t.Fatalf("first claim = %+v, want ir-old", first)
	}

	// 送信中の1件は新しい send が来ても取り消されない。
	if _, err := repository.EnqueueIRCommand(ctx, domain.IRCommand{
		ID:           "ir-new",
		ControllerID: "main-ir",
		Params:       []byte(`{}`),
		CreatedAt:    now.Add(2 * time.Second),
	}); err != nil {
		t.Fatalf("EnqueueIRCommand(ir-new) error = %v", err)
	}
	sending, err := repository.IRCommandByID(ctx, "ir-old")
	if err != nil {
		t.Fatalf("IRCommandByID(ir-old) error = %v", err)
	}
	if sending.Status != domain.IRCommandInProgress {
		t.Fatalf("ir-old = %+v, want IN_PROGRESS untouched", sending)
	}

	// 送信中だった ir-old のリースが切れても、新しい send に置き換えられた
	// 古い命令は配信しない。理由を残して閉じる。
	second, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, now.Add(5*time.Second))
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(second) != 1 || second[0].ID != "ir-new" {
		t.Fatalf("second claim = %+v, want only ir-new", second)
	}
	if err := repository.CompleteIRCommand(ctx, "ir-new", 1, true, "", nil, now.Add(6*time.Second)); err != nil {
		t.Fatalf("CompleteIRCommand(ir-new) error = %v", err)
	}
	third, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, now.Add(7*time.Second))
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(third) != 0 {
		t.Fatalf("third claim = %+v, want nothing (ir-old was superseded)", third)
	}
	superseded, err := repository.IRCommandByID(ctx, "ir-old")
	if err != nil {
		t.Fatalf("IRCommandByID(ir-old) error = %v", err)
	}
	if superseded.Status != domain.IRCommandDone || superseded.Error != "superseded by newer command" {
		t.Fatalf("ir-old = %+v, want DONE with superseded message", superseded)
	}
}

func TestMemoryClaimRecoversLeaseWithoutNewerSend(t *testing.T) {
	repository := NewMemory(SeedData{})
	ctx := context.Background()
	now := time.Now().UTC()
	if _, err := repository.EnqueueIRCommand(ctx, domain.IRCommand{
		ID:           "ir-only",
		ControllerID: "main-ir",
		Params:       []byte(`{}`),
		CreatedAt:    now,
	}); err != nil {
		t.Fatalf("EnqueueIRCommand() error = %v", err)
	}
	if _, err := repository.ClaimIRCommands(ctx, "main-ir", 5, 100*time.Millisecond, now.Add(time.Second)); err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	// 後続の send が無ければ、リース切れの未送信命令は従来どおり戻す。
	reclaimed, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, now.Add(5*time.Second))
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(reclaimed) != 1 || reclaimed[0].ID != "ir-only" || reclaimed[0].Attempts != 2 {
		t.Fatalf("reclaimed = %+v, want ir-only retried", reclaimed)
	}
}

func TestMemoryUpdateMotionEnabled(t *testing.T) {
	repository := NewMemory(DefaultSeed(time.Now()))
	ctx := context.Background()

	updated, err := repository.UpdateMotionEnabled(ctx, "motion-clap", true)
	if err != nil {
		t.Fatalf("UpdateMotionEnabled() error = %v", err)
	}
	if updated.ID != "motion-clap" || !updated.IsEnabled {
		t.Fatalf("updated = %+v, want enabled motion-clap", updated)
	}

	motions, err := repository.ListMotions(ctx)
	if err != nil {
		t.Fatalf("ListMotions() error = %v", err)
	}
	for _, motion := range motions {
		if motion.ID == "motion-clap" && !motion.IsEnabled {
			t.Fatalf("motion-clap is still disabled: %+v", motion)
		}
	}

	if _, err := repository.UpdateMotionEnabled(ctx, "missing", true); !errors.Is(err, ErrNotFound) {
		t.Fatalf("missing motion error = %v, want ErrNotFound", err)
	}
}

func TestMemorySeedMotionsMatchStartupDefaults(t *testing.T) {
	repository := NewMemory(DefaultSeed(time.Now()))
	motions, err := repository.ListMotions(context.Background())
	if err != nil {
		t.Fatalf("ListMotions() error = %v", err)
	}

	wantEnabled := map[string]bool{
		"POSE_RIGHT_HAND_UP":           true,
		"POSE_LEFT_HAND_UP":            true,
		"MOTION_SWIPE_RIGHT":           true,
		"MOTION_SWIPE_LEFT":            true,
		"MOTION_FINGER_SNAP":           true,
		"MOTION_THUMBS_UP_MOVE_UP":     true,
		"MOTION_THUMBS_DOWN_MOVE_DOWN": true,
		"MOTION_CLAP":                  false,
		"MOTION_OPEN_TO_FIST_DOWN":     false,
		"MOTION_HAND_ROTATE_RIGHT":     false,
		"MOTION_HAND_ROTATE_LEFT":      false,
	}
	if len(motions) != len(wantEnabled) {
		t.Fatalf("motion count = %d, want %d", len(motions), len(wantEnabled))
	}
	for _, motion := range motions {
		want, ok := wantEnabled[motion.Code]
		if !ok {
			t.Fatalf("unexpected motion code %q", motion.Code)
		}
		if motion.IsEnabled != want {
			t.Errorf("%s isEnabled = %v, want %v", motion.Code, motion.IsEnabled, want)
		}
	}
}
