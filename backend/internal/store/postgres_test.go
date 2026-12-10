package store

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"os"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/domain"
	"github.com/jackc/pgx/v5/pgxpool"
)

// newPostgresTestStore は TEST_DATABASE_URL が設定されているときだけ動き、
// テストごとに一時スキーマを作って分離する。未設定ならテストを skip する。
func newPostgresTestStore(t *testing.T) *Postgres {
	t.Helper()
	databaseURL := strings.TrimSpace(os.Getenv("TEST_DATABASE_URL"))
	if databaseURL == "" {
		t.Skip("TEST_DATABASE_URL is not set")
	}
	ctx := context.Background()
	suffix := make([]byte, 8)
	if _, err := rand.Read(suffix); err != nil {
		t.Fatalf("generate schema suffix: %v", err)
	}
	schema := "store_test_" + hex.EncodeToString(suffix)

	admin, err := pgxpool.New(ctx, databaseURL)
	if err != nil {
		t.Fatalf("connect for schema setup: %v", err)
	}
	if _, err := admin.Exec(ctx, fmt.Sprintf("CREATE SCHEMA %s", schema)); err != nil {
		admin.Close()
		t.Fatalf("create schema %s: %v", schema, err)
	}
	t.Cleanup(func() {
		if _, err := admin.Exec(context.Background(), fmt.Sprintf("DROP SCHEMA IF EXISTS %s CASCADE", schema)); err != nil {
			t.Logf("drop schema %s: %v", schema, err)
		}
		admin.Close()
	})

	separator := "?"
	if strings.Contains(databaseURL, "?") {
		separator = "&"
	}
	store, err := NewPostgres(ctx, databaseURL+separator+"search_path="+schema)
	if err != nil {
		t.Fatalf("NewPostgres() error = %v", err)
	}
	t.Cleanup(store.Close)
	return store
}

func TestPostgresAppliesMigrationsAndSeed(t *testing.T) {
	repository := newPostgresTestStore(t)
	ctx := context.Background()

	entries, err := migrations.ReadDir("migrations")
	if err != nil {
		t.Fatalf("read migrations: %v", err)
	}
	want := 0
	for _, entry := range entries {
		if !entry.IsDir() && strings.HasSuffix(entry.Name(), ".sql") {
			want++
		}
	}
	var applied int
	if err := repository.pool.QueryRow(ctx, `SELECT count(*) FROM schema_migrations`).Scan(&applied); err != nil {
		t.Fatalf("count schema_migrations: %v", err)
	}
	if applied != want {
		t.Fatalf("applied migrations = %d, want %d", applied, want)
	}

	cameras, err := repository.ListCameras(ctx)
	if err != nil {
		t.Fatalf("ListCameras() error = %v", err)
	}
	if len(cameras) < 2 || cameras[0].ID != "demo-camera-1" {
		t.Fatalf("ListCameras() = %+v, want seeded demo cameras", cameras)
	}
	appliances, err := repository.ListAppliances(ctx)
	if err != nil {
		t.Fatalf("ListAppliances() error = %v", err)
	}
	found := false
	for _, appliance := range appliances {
		if appliance.ID == "appliance-plug-a" && appliance.EffectiveControlProvider() == domain.ProviderTuya {
			found = true
		}
	}
	if !found {
		t.Fatalf("ListAppliances() = %+v, want appliance-plug-a with TUYA provider", appliances)
	}
}

func TestPostgresClaimDetectionCameraRegistration(t *testing.T) {
	repository := newPostgresTestStore(t)
	ctx := context.Background()

	cameras, err := repository.ListCameras(ctx)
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

	if _, err := repository.CreateBinding(ctx, domain.CreateBindingInput{
		MotionID: "motion-pose-right-hand-up", ActionID: "action-plug-a-on",
	}); err != nil {
		t.Fatalf("CreateBinding() error = %v", err)
	}
	now := time.Date(2026, 12, 5, 12, 0, 0, 0, time.UTC)
	accepted, err := repository.ClaimDetection(ctx, domain.DetectionEvent{
		EventID: "event-pg-cloud-camera", CameraID: "cloud-camera",
		MotionCode: "POSE_RIGHT_HAND_UP", Confidence: 0.9, DetectedAt: now,
	}, 5*time.Second, now)
	if err != nil {
		t.Fatalf("ClaimDetection(cloud-camera) error = %v", err)
	}
	if accepted.Action == nil || accepted.Action.ID != "action-plug-a-on" {
		t.Fatalf("accepted claim = %+v, want action for cloud-camera", accepted)
	}
	if accepted.Log == nil || accepted.Log.CameraName != "クラウド認識" || accepted.Log.MotionName != "右手上げ" {
		t.Fatalf("accepted log = %+v, want camera and motion names", accepted.Log)
	}

	if _, err := repository.pool.Exec(ctx, `UPDATE cameras SET is_enabled = false WHERE id = 'cloud-camera'`); err != nil {
		t.Fatalf("disable cloud-camera: %v", err)
	}
	disabled, err := repository.ClaimDetection(ctx, domain.DetectionEvent{
		EventID: "event-pg-disabled-camera", CameraID: "cloud-camera",
		MotionCode: "POSE_RIGHT_HAND_UP", Confidence: 0.9, DetectedAt: now,
	}, 5*time.Second, now)
	if err != nil {
		t.Fatalf("ClaimDetection(disabled) error = %v", err)
	}
	if disabled.Action != nil {
		t.Fatalf("disabled claim = %+v, want no action", disabled)
	}
	if disabled.Log == nil || disabled.Log.Status != domain.LogFailed || disabled.Log.ErrorMessage != "camera is not registered or enabled" {
		t.Fatalf("disabled log = %+v, want camera rejection", disabled.Log)
	}

	rejected, err := repository.ClaimDetection(ctx, domain.DetectionEvent{
		EventID: "event-pg-unregistered-camera", CameraID: "unregistered-camera",
		MotionCode: "POSE_RIGHT_HAND_UP", Confidence: 0.9, DetectedAt: now,
	}, 5*time.Second, now)
	if err != nil {
		t.Fatalf("ClaimDetection(unregistered) error = %v", err)
	}
	if rejected.Action != nil {
		t.Fatalf("rejected claim = %+v, want no action", rejected)
	}
	if rejected.Log == nil || rejected.Log.Status != domain.LogFailed || rejected.Log.ErrorMessage != "camera is not registered or enabled" {
		t.Fatalf("rejected log = %+v, want camera rejection", rejected.Log)
	}
}

func TestPostgresClaimDetectionIsIdempotentAndEnforcesCooldown(t *testing.T) {
	repository := newPostgresTestStore(t)
	ctx := context.Background()
	if _, err := repository.CreateBinding(ctx, domain.CreateBindingInput{
		MotionID: "motion-pose-right-hand-up", ActionID: "action-plug-a-on",
	}); err != nil {
		t.Fatalf("CreateBinding() error = %v", err)
	}
	now := time.Date(2026, 12, 1, 12, 0, 0, 0, time.UTC)
	event := domain.DetectionEvent{EventID: "event-pg-1", CameraID: "demo-camera-1", MotionCode: "POSE_RIGHT_HAND_UP", Confidence: 0.9, DetectedAt: now}

	claim, err := repository.ClaimDetection(ctx, event, 5*time.Second, now)
	if err != nil {
		t.Fatalf("first ClaimDetection() error = %v", err)
	}
	if claim.Action == nil || claim.Action.ID != "action-plug-a-on" {
		t.Fatalf("first claim = %+v, want action-plug-a-on", claim)
	}

	duplicate, err := repository.ClaimDetection(ctx, event, 5*time.Second, now)
	if err != nil || !duplicate.Duplicate {
		t.Fatalf("duplicate claim = %+v, error = %v, want duplicate", duplicate, err)
	}

	event.EventID = "event-pg-2"
	cooling, err := repository.ClaimDetection(ctx, event, 5*time.Second, now.Add(time.Second))
	if err != nil {
		t.Fatalf("cooling ClaimDetection() error = %v", err)
	}
	if cooling.Action != nil || cooling.Log == nil || cooling.Log.Status != domain.LogCoolingDown {
		t.Fatalf("cooling claim = %+v, want COOLING_DOWN log only", cooling)
	}

	event.EventID = "event-pg-3"
	ready, err := repository.ClaimDetection(ctx, event, 5*time.Second, now.Add(5*time.Second))
	if err != nil || ready.Action == nil {
		t.Fatalf("ready claim = %+v, error = %v, want action", ready, err)
	}
	if ready.Duplicate {
		t.Fatalf("ready claim = %+v, want not duplicate", ready)
	}
}

func TestPostgresCreateBindingUpsertsByMotion(t *testing.T) {
	repository := newPostgresTestStore(t)
	ctx := context.Background()
	first, err := repository.CreateBinding(ctx, domain.CreateBindingInput{
		MotionID: "motion-pose-right-hand-up", ActionID: "action-plug-a-on",
	})
	if err != nil {
		t.Fatalf("CreateBinding() error = %v", err)
	}

	now := time.Date(2026, 12, 1, 12, 0, 0, 0, time.UTC)
	event := domain.DetectionEvent{EventID: "event-upsert-1", CameraID: "demo-camera-1", MotionCode: "POSE_RIGHT_HAND_UP", Confidence: 0.9, DetectedAt: now}
	if _, err := repository.ClaimDetection(ctx, event, 5*time.Second, now); err != nil {
		t.Fatalf("ClaimDetection() error = %v", err)
	}

	second, err := repository.CreateBinding(ctx, domain.CreateBindingInput{
		MotionID: "motion-pose-right-hand-up", ActionID: "action-plug-a-off",
	})
	if err != nil {
		t.Fatalf("CreateBinding(upsert) error = %v", err)
	}
	if second.ID != first.ID {
		t.Fatalf("upsert id = %q, want same id %q", second.ID, first.ID)
	}
	if !second.IsEnabled || second.ActionID != "action-plug-a-off" {
		t.Fatalf("upsert binding = %+v, want enabled with action-plug-a-off", second)
	}

	bindings, err := repository.ListBindings(ctx)
	if err != nil {
		t.Fatalf("ListBindings() error = %v", err)
	}
	if len(bindings) != 1 || bindings[0].ActionID != "action-plug-a-off" {
		t.Fatalf("ListBindings() = %+v, want one binding with action-plug-a-off", bindings)
	}
	var lastExecutedAt *time.Time
	if err := repository.pool.QueryRow(ctx, `SELECT last_executed_at FROM motion_bindings WHERE id = $1`, first.ID).Scan(&lastExecutedAt); err != nil {
		t.Fatalf("read last_executed_at: %v", err)
	}
	if lastExecutedAt != nil {
		t.Fatalf("last_executed_at = %v, want NULL after upsert", lastExecutedAt)
	}
}

func TestPostgresListLogsBeforePagesWithoutDuplicates(t *testing.T) {
	repository := newPostgresTestStore(t)
	ctx := context.Background()
	for i := 0; i < 5; i++ {
		if _, err := repository.AppendLog(ctx, domain.ActionLog{
			EventID:    fmt.Sprintf("event-log-%d", i),
			CameraID:   "demo-camera-1",
			MotionCode: "POSE_RIGHT_HAND_UP",
			Status:     domain.LogSuccess,
		}); err != nil {
			t.Fatalf("AppendLog(%d) error = %v", i, err)
		}
	}

	all, err := repository.ListLogs(ctx, 10)
	if err != nil {
		t.Fatalf("ListLogs() error = %v", err)
	}
	if len(all) != 5 {
		t.Fatalf("ListLogs() returned %d logs, want 5", len(all))
	}

	paged := []domain.ActionLog{}
	cursor := ""
	for {
		var page []domain.ActionLog
		if cursor == "" {
			page, err = repository.ListLogs(ctx, 2)
		} else {
			page, err = repository.ListLogsBefore(ctx, 2, cursor)
		}
		if err != nil {
			t.Fatalf("page after cursor %q: %v", cursor, err)
		}
		paged = append(paged, page...)
		if len(page) < 2 {
			break
		}
		cursor = page[len(page)-1].ID
	}

	if len(paged) != len(all) {
		t.Fatalf("paged %d logs, want %d", len(paged), len(all))
	}
	seen := make(map[string]struct{}, len(paged))
	for i := range paged {
		if paged[i].ID != all[i].ID {
			t.Fatalf("paged[%d] = %q, want %q (newest first)", i, paged[i].ID, all[i].ID)
		}
		if _, ok := seen[paged[i].ID]; ok {
			t.Fatalf("log %q returned on more than one page", paged[i].ID)
		}
		seen[paged[i].ID] = struct{}{}
	}

	if _, err := repository.ListLogsBefore(ctx, 2, "log-missing"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("ListLogsBefore(unknown) error = %v, want ErrNotFound", err)
	}
}

func TestPostgresPrunesProcessedEventsOlderThanRetention(t *testing.T) {
	repository := newPostgresTestStore(t)
	ctx := context.Background()
	if _, err := repository.CreateBinding(ctx, domain.CreateBindingInput{
		MotionID: "motion-pose-right-hand-up", ActionID: "action-plug-a-on",
	}); err != nil {
		t.Fatalf("CreateBinding() error = %v", err)
	}
	now := time.Date(2026, 12, 1, 12, 0, 0, 0, time.UTC)
	event := domain.DetectionEvent{EventID: "event-pg-retained", CameraID: "demo-camera-1", MotionCode: "POSE_RIGHT_HAND_UP", Confidence: 0.9, DetectedAt: now}
	if _, err := repository.ClaimDetection(ctx, event, 0, now); err != nil {
		t.Fatalf("first ClaimDetection() error = %v", err)
	}

	withinDay, err := repository.ClaimDetection(ctx, event, 0, now.Add(23*time.Hour))
	if err != nil || !withinDay.Duplicate {
		t.Fatalf("claim within 24h = %+v, error = %v, want duplicate", withinDay, err)
	}

	next := event
	next.EventID = "event-pg-next"
	if _, err := repository.ClaimDetection(ctx, next, 0, now.Add(25*time.Hour)); err != nil {
		t.Fatalf("ClaimDetection(25h later) error = %v", err)
	}
	var count int
	if err := repository.pool.QueryRow(ctx, `SELECT count(*) FROM processed_events`).Scan(&count); err != nil {
		t.Fatalf("count processed_events: %v", err)
	}
	if count != 1 {
		t.Fatalf("processed_events count = %d, want 1 (old record pruned)", count)
	}
	var exists bool
	if err := repository.pool.QueryRow(ctx, `SELECT EXISTS (SELECT 1 FROM processed_events WHERE event_id = $1)`, event.EventID).Scan(&exists); err != nil {
		t.Fatalf("check retained event: %v", err)
	}
	if exists {
		t.Fatalf("processed_events still contains %q", event.EventID)
	}

	reclaimed, err := repository.ClaimDetection(ctx, event, 0, now.Add(25*time.Hour))
	if err != nil {
		t.Fatalf("re-claim after retention error = %v", err)
	}
	if reclaimed.Duplicate {
		t.Fatalf("re-claim after retention = %+v, want not duplicate", reclaimed)
	}
}

func TestPostgresDeleteLogsBefore(t *testing.T) {
	repository := newPostgresTestStore(t)
	ctx := context.Background()
	now := time.Now().UTC()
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
	if _, err := repository.pool.Exec(ctx,
		`UPDATE action_logs SET created_at = $1 WHERE id = $2`,
		now.Add(-10*24*time.Hour), ids[0],
	); err != nil {
		t.Fatalf("age log 0: %v", err)
	}
	if _, err := repository.pool.Exec(ctx,
		`UPDATE action_logs SET created_at = $1 WHERE id = $2`,
		now.Add(-8*24*time.Hour), ids[1],
	); err != nil {
		t.Fatalf("age log 1: %v", err)
	}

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
}

func TestPostgresDeleteLogsBeforeHonorsLimit(t *testing.T) {
	repository := newPostgresTestStore(t)
	ctx := context.Background()
	now := time.Now().UTC()
	ids := make([]string, 0, 2)
	for i := 0; i < 2; i++ {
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
		if _, err := repository.pool.Exec(ctx,
			`UPDATE action_logs SET created_at = $1 WHERE id = $2`,
			now.Add(-time.Duration(10+i)*24*time.Hour), item.ID,
		); err != nil {
			t.Fatalf("age log %d: %v", i, err)
		}
	}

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
	// ids[1] is older (10+i days), so it must be the one deleted.
	if len(logs) != 1 || logs[0].ID != ids[0] {
		t.Fatalf("remaining logs = %+v, want only %q", logs, ids[0])
	}
}

func TestPostgresLearningStopWaitsForLearningStart(t *testing.T) {
	repository := newPostgresTestStore(t)
	ctx := context.Background()
	now := time.Now().UTC()
	start, err := repository.EnqueueIRCommand(ctx, domain.IRCommand{
		ID:           "ir-learn-start",
		Type:         domain.IRCommandLearnStart,
		ControllerID: "main-ir",
		Params:       []byte(`{}`),
		CreatedAt:    now,
	})
	if err != nil {
		t.Fatalf("EnqueueIRCommand(start) error = %v", err)
	}
	stop, err := repository.EnqueueIRCommand(ctx, domain.IRCommand{
		ID:           "ir-learn-stop",
		Type:         domain.IRCommandLearnStop,
		ControllerID: "main-ir",
		ActionID:     start.ID,
		Params:       []byte(`{}`),
		CreatedAt:    now.Add(time.Millisecond),
	})
	if err != nil {
		t.Fatalf("EnqueueIRCommand(stop) error = %v", err)
	}

	claimed, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, now.Add(time.Second))
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(claimed) != 1 || claimed[0].ID != start.ID {
		t.Fatalf("claimed = %+v, want only the learning start", claimed)
	}
	// 開始を取得した中継役が実行開始を報告していない間も、停止だけを配信しない。
	blocked, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, now.Add(2*time.Second))
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(blocked) != 0 {
		t.Fatalf("claimed = %+v, want nothing while the start is in progress", blocked)
	}

	// 開始の取得期限が切れた再取得でも、停止を先に返さない。
	reclaimed, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, now.Add(2*time.Minute))
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(reclaimed) != 1 || reclaimed[0].ID != start.ID || reclaimed[0].Attempts != 2 {
		t.Fatalf("reclaimed = %+v, want only the learning start retried", reclaimed)
	}

	if err := repository.StartIRCommand(ctx, start.ID, 2, now.Add(2*time.Minute)); err != nil {
		t.Fatalf("StartIRCommand() error = %v", err)
	}
	if err := repository.CompleteIRCommand(ctx, start.ID, 2, true, "", nil, now.Add(2*time.Minute)); err != nil {
		t.Fatalf("CompleteIRCommand() error = %v", err)
	}
	afterStart, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, now.Add(3*time.Minute))
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(afterStart) != 1 || afterStart[0].ID != stop.ID || afterStart[0].Type != domain.IRCommandLearnStop {
		t.Fatalf("claimed = %+v, want the learning stop", afterStart)
	}
}

func TestPostgresIRCommandKeepsDetectedAt(t *testing.T) {
	repository := newPostgresTestStore(t)
	ctx := context.Background()
	detectedAt := time.Now().UTC().Add(-500 * time.Millisecond)
	if _, err := repository.EnqueueIRCommand(ctx, domain.IRCommand{
		ID:           "ir-detected-pg",
		ControllerID: "main-ir",
		DetectedAt:   &detectedAt,
		Params:       []byte(`{"controllerId":"main-ir"}`),
	}); err != nil {
		t.Fatalf("EnqueueIRCommand() error = %v", err)
	}
	stored, err := repository.IRCommandByID(ctx, "ir-detected-pg")
	if err != nil {
		t.Fatalf("IRCommandByID() error = %v", err)
	}
	if stored.DetectedAt == nil || stored.DetectedAt.Sub(detectedAt).Abs() > time.Millisecond {
		t.Fatalf("DetectedAt = %v, want %v", stored.DetectedAt, detectedAt)
	}
	claimed, err := repository.ClaimIRCommands(ctx, "main-ir", 1, time.Minute, time.Now().UTC())
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(claimed) != 1 || claimed[0].DetectedAt == nil || claimed[0].DetectedAt.Sub(detectedAt).Abs() > time.Millisecond {
		t.Fatalf("claimed = %+v, want detectedAt %v", claimed, detectedAt)
	}
}

func TestPostgresEnqueueSupersedesPendingSends(t *testing.T) {
	repository := newPostgresTestStore(t)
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
	// 学習命令は claim で従来どおり返る。
	claimed, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, now.Add(3*time.Second))
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	var sawLearn, sendCount int
	for _, item := range claimed {
		switch item.Type {
		case domain.IRCommandLearnStart:
			sawLearn++
		case domain.IRCommandSend:
			sendCount++
			if item.ID != "ir-2" {
				t.Fatalf("claimed send = %+v, want only ir-2", item)
			}
		}
	}
	if sawLearn != 1 || sendCount != 1 {
		t.Fatalf("claimed = %+v, want one learn_start and one send", claimed)
	}
}

func TestPostgresClaimReturnsOnlyLatestSend(t *testing.T) {
	repository := newPostgresTestStore(t)
	ctx := context.Background()
	now := time.Now().UTC()
	enqueue := func(id string, at time.Time) {
		t.Helper()
		if _, err := repository.EnqueueIRCommand(ctx, domain.IRCommand{
			ID:           id,
			ControllerID: "main-ir",
			Params:       []byte(`{}`),
			CreatedAt:    at,
		}); err != nil {
			t.Fatalf("EnqueueIRCommand(%s) error = %v", id, err)
		}
	}

	enqueue("ir-old", now)
	first, err := repository.ClaimIRCommands(ctx, "main-ir", 5, 100*time.Millisecond, now.Add(time.Second))
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(first) != 1 || first[0].ID != "ir-old" {
		t.Fatalf("first claim = %+v, want ir-old", first)
	}

	// 送信中の1件は新しい send が来ても取り消されない。
	enqueue("ir-new", now.Add(2*time.Second))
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

func TestPostgresClaimRecoversLeaseWithoutNewerSend(t *testing.T) {
	repository := newPostgresTestStore(t)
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

func TestPostgresConcurrentSendEnqueueKeepsOnlyLatest(t *testing.T) {
	repository := newPostgresTestStore(t)
	ctx := context.Background()
	const workers = 10
	start := make(chan struct{})
	errs := make([]error, workers)
	var wg sync.WaitGroup
	for i := 0; i < workers; i++ {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			<-start
			_, errs[i] = repository.EnqueueIRCommand(ctx, domain.IRCommand{
				ID:           fmt.Sprintf("ir-%02d", i),
				ControllerID: "main-ir",
				Params:       []byte(`{}`),
			})
		}(i)
	}
	close(start)
	wg.Wait()
	for i, err := range errs {
		if err != nil {
			t.Fatalf("EnqueueIRCommand() #%d error = %v", i, err)
		}
	}

	// 並行に保存しても、未送信で残るのは1件だけ。
	var pending int
	if err := repository.pool.QueryRow(ctx, `
		SELECT count(*) FROM ir_commands
		WHERE controller_id = 'main-ir' AND type = 'send' AND status = 'PENDING'`).Scan(&pending); err != nil {
		t.Fatalf("count pending: %v", err)
	}
	if pending != 1 {
		t.Fatalf("pending sends = %d, want 1", pending)
	}
	var superseded int
	if err := repository.pool.QueryRow(ctx, `
		SELECT count(*) FROM ir_commands
		WHERE controller_id = 'main-ir' AND type = 'send' AND error = $1`, irSupersededMessage).Scan(&superseded); err != nil {
		t.Fatalf("count superseded: %v", err)
	}
	if superseded != workers-1 {
		t.Fatalf("superseded sends = %d, want %d", superseded, workers-1)
	}

	// 残った1件は、保存順で最後（保存時刻が最新）の命令。
	var pendingAt, latestAt time.Time
	if err := repository.pool.QueryRow(ctx, `
		SELECT created_at FROM ir_commands
		WHERE controller_id = 'main-ir' AND type = 'send' AND status = 'PENDING'`).Scan(&pendingAt); err != nil {
		t.Fatalf("pending created_at: %v", err)
	}
	if err := repository.pool.QueryRow(ctx, `
		SELECT max(created_at) FROM ir_commands
		WHERE controller_id = 'main-ir' AND type = 'send'`).Scan(&latestAt); err != nil {
		t.Fatalf("max created_at: %v", err)
	}
	if !pendingAt.Equal(latestAt) {
		t.Fatalf("pending createdAt = %v, want the latest %v", pendingAt, latestAt)
	}

	claimed, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, time.Now().UTC())
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(claimed) != 1 || claimed[0].Error != "" {
		t.Fatalf("claimed = %+v, want the single latest send", claimed)
	}
}

func TestPostgresClaimWaitsForControllerLock(t *testing.T) {
	repository := newPostgresTestStore(t)
	ctx := context.Background()
	now := time.Now().UTC()
	if _, err := repository.EnqueueIRCommand(ctx, domain.IRCommand{
		ID:           "ir-a",
		ControllerID: "main-ir",
		Params:       []byte(`{}`),
		CreatedAt:    now,
	}); err != nil {
		t.Fatalf("EnqueueIRCommand() error = %v", err)
	}

	// 保存側と同じロックを別の接続で保持する。
	conn, err := repository.pool.Acquire(ctx)
	if err != nil {
		t.Fatalf("acquire connection: %v", err)
	}
	defer conn.Release()
	if _, err := conn.Exec(ctx, `SELECT pg_advisory_lock(hashtext($1)::bigint)`, "main-ir"); err != nil {
		t.Fatalf("lock controller: %v", err)
	}

	// claim はロックが離れるまで待つ（保存と交錯しない）。
	waitCtx, cancel := context.WithTimeout(ctx, 300*time.Millisecond)
	defer cancel()
	if _, err := repository.ClaimIRCommands(waitCtx, "main-ir", 5, time.Minute, now.Add(time.Second)); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("ClaimIRCommands() error = %v, want context.DeadlineExceeded while the lock is held", err)
	}

	if _, err := conn.Exec(ctx, `SELECT pg_advisory_unlock(hashtext($1)::bigint)`, "main-ir"); err != nil {
		t.Fatalf("unlock controller: %v", err)
	}
	claimed, err := repository.ClaimIRCommands(ctx, "main-ir", 5, time.Minute, now.Add(2*time.Second))
	if err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	if len(claimed) != 1 || claimed[0].ID != "ir-a" {
		t.Fatalf("claimed = %+v, want ir-a", claimed)
	}
}

func TestPostgresConcurrentClaimAndEnqueueReturnAtMostOneSend(t *testing.T) {
	repository := newPostgresTestStore(t)
	ctx := context.Background()
	startedAt := time.Now().UTC()
	// 期限切れで未送信の旧命令を用意する（claim でリース回復の対象になる）。
	if _, err := repository.EnqueueIRCommand(ctx, domain.IRCommand{
		ID:           "ir-old",
		ControllerID: "main-ir",
		Params:       []byte(`{}`),
		CreatedAt:    startedAt,
	}); err != nil {
		t.Fatalf("EnqueueIRCommand(ir-old) error = %v", err)
	}
	if _, err := repository.ClaimIRCommands(ctx, "main-ir", 5, 50*time.Millisecond, startedAt); err != nil {
		t.Fatalf("ClaimIRCommands() error = %v", err)
	}
	// 実時刻でもリースが切れてから並行処理を始める。並行 claim は実時刻を使うため。
	time.Sleep(70 * time.Millisecond)
	var expiresAt *time.Time
	if err := repository.pool.QueryRow(ctx, `SELECT lease_expires_at FROM ir_commands WHERE id = 'ir-old'`).Scan(&expiresAt); err != nil {
		t.Fatalf("query lease: %v", err)
	}
	if expiresAt == nil || expiresAt.After(time.Now().UTC()) {
		t.Fatalf("lease expires at %v, want it already expired", expiresAt)
	}

	const iterations = 20
	type claimResult struct {
		items []domain.IRCommand
		err   error
	}
	results := make(chan claimResult, iterations)
	start := make(chan struct{})
	var wg sync.WaitGroup
	var enqueueErr error
	wg.Add(2)
	go func() {
		defer wg.Done()
		<-start
		for i := 0; i < iterations; i++ {
			items, err := repository.ClaimIRCommands(ctx, "main-ir", 5, 200*time.Millisecond, time.Now().UTC())
			results <- claimResult{items: items, err: err}
			if err != nil {
				return
			}
		}
	}()
	go func() {
		defer wg.Done()
		<-start
		for i := 0; i < iterations; i++ {
			if _, err := repository.EnqueueIRCommand(ctx, domain.IRCommand{
				ID:           fmt.Sprintf("ir-new-%02d", i),
				ControllerID: "main-ir",
				Params:       []byte(`{}`),
			}); err != nil {
				enqueueErr = err
				return
			}
		}
	}()
	close(start)
	wg.Wait()
	close(results)

	if enqueueErr != nil {
		t.Fatalf("EnqueueIRCommand() error = %v", enqueueErr)
	}
	claims := 0
	for result := range results {
		if result.err != nil {
			t.Fatalf("ClaimIRCommands() error = %v", result.err)
		}
		claims++
		// 1回の claim が send を2件以上返してはいけない（古い命令が混ざらない）。
		sends := 0
		for _, item := range result.items {
			if item.Type == domain.IRCommandSend {
				sends++
			}
		}
		if sends > 1 {
			t.Fatalf("claim returned %d sends: %+v", sends, result.items)
		}
	}
	if claims != iterations {
		t.Fatalf("claims = %d, want %d", claims, iterations)
	}
	var pending int
	if err := repository.pool.QueryRow(ctx, `
		SELECT count(*) FROM ir_commands
		WHERE controller_id = 'main-ir' AND type = 'send' AND status = 'PENDING'`).Scan(&pending); err != nil {
		t.Fatalf("count pending: %v", err)
	}
	if pending > 1 {
		t.Fatalf("pending sends = %d after the parallel phase, want at most 1", pending)
	}
}

func TestPostgresMotionEnabledDefaultsAndPersists(t *testing.T) {
	repository := newPostgresTestStore(t)
	ctx := context.Background()

	motions, err := repository.ListMotions(ctx)
	if err != nil {
		t.Fatalf("ListMotions() error = %v", err)
	}
	enabled := map[string]bool{}
	for _, motion := range motions {
		enabled[motion.Code] = motion.IsEnabled
	}
	if !enabled["POSE_RIGHT_HAND_UP"] || enabled["MOTION_CLAP"] {
		t.Fatalf("default isEnabled = %+v, want startup defaults", enabled)
	}

	updated, err := repository.UpdateMotionEnabled(ctx, "motion-clap", true)
	if err != nil {
		t.Fatalf("UpdateMotionEnabled() error = %v", err)
	}
	if !updated.IsEnabled {
		t.Fatalf("updated = %+v, want enabled", updated)
	}

	// 別の取得でも DB に残っている。
	again, err := repository.ListMotions(ctx)
	if err != nil {
		t.Fatalf("ListMotions() after update error = %v", err)
	}
	for _, motion := range again {
		if motion.ID == "motion-clap" && !motion.IsEnabled {
			t.Fatal("motion-clap did not persist across a read")
		}
	}

	if _, err := repository.UpdateMotionEnabled(ctx, "missing", true); !errors.Is(err, ErrNotFound) {
		t.Fatalf("missing motion error = %v, want ErrNotFound", err)
	}
}
