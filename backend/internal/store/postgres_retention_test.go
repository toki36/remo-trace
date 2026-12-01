package store

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"fmt"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/domain"
	"github.com/jackc/pgx/v5/pgxpool"
)

// newPostgresRetentionTestStore は TEST_DATABASE_URL があるときだけ動き、
// テストごとに一時スキーマを作って分離する（#63 の postgres_test.go と同じ方式）。
func newPostgresRetentionTestStore(t *testing.T) *Postgres {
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
	schema := "retention_test_" + hex.EncodeToString(suffix)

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

func TestPostgresPrunesProcessedEventsOlderThanRetention(t *testing.T) {
	repository := newPostgresRetentionTestStore(t)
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
