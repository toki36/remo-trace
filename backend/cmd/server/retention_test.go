package main

import (
	"bytes"
	"context"
	"errors"
	"log/slog"
	"strings"
	"testing"
	"time"
)

type fakePruner struct {
	results []int64
	err     error
	calls   int
	limits  []int
	cutoffs []time.Time
}

func (f *fakePruner) DeleteLogsBefore(_ context.Context, cutoff time.Time, limit int) (int64, error) {
	f.calls++
	f.limits = append(f.limits, limit)
	f.cutoffs = append(f.cutoffs, cutoff)
	if f.err != nil {
		return 0, f.err
	}
	if len(f.results) == 0 {
		return 0, nil
	}
	deleted := f.results[0]
	f.results = f.results[1:]
	return deleted, nil
}

func testLogger(buffer *bytes.Buffer) *slog.Logger {
	return slog.New(slog.NewTextHandler(buffer, nil))
}

func TestPruneActionLogsDeletesInBatches(t *testing.T) {
	pruner := &fakePruner{results: []int64{actionLogRetentionBatchSize, 400}}
	var logged bytes.Buffer
	now := time.Date(2026, 12, 3, 12, 0, 0, 0, time.UTC)

	total, err := pruneActionLogsAt(context.Background(), pruner, 7, now, testLogger(&logged))
	if err != nil {
		t.Fatalf("pruneActionLogsAt() error = %v", err)
	}
	if total != actionLogRetentionBatchSize+400 {
		t.Fatalf("deleted = %d, want %d", total, actionLogRetentionBatchSize+400)
	}
	if pruner.calls != 2 {
		t.Fatalf("calls = %d, want 2", pruner.calls)
	}
	wantCutoff := now.Add(-7 * 24 * time.Hour)
	for i, cutoff := range pruner.cutoffs {
		if !cutoff.Equal(wantCutoff) {
			t.Fatalf("cutoff[%d] = %v, want %v", i, cutoff, wantCutoff)
		}
	}
	for i, limit := range pruner.limits {
		if limit != actionLogRetentionBatchSize {
			t.Fatalf("limit[%d] = %d, want %d", i, limit, actionLogRetentionBatchSize)
		}
	}
	if !strings.Contains(logged.String(), "deleted=1400") || !strings.Contains(logged.String(), "retention_days=7") {
		t.Fatalf("log = %q, want deleted and retention_days", logged.String())
	}
}

func TestPruneActionLogsDisabledAtZero(t *testing.T) {
	pruner := &fakePruner{results: []int64{10}}
	var logged bytes.Buffer

	total, err := pruneActionLogsAt(context.Background(), pruner, 0, time.Now(), testLogger(&logged))
	if err != nil {
		t.Fatalf("pruneActionLogsAt() error = %v", err)
	}
	if total != 0 || pruner.calls != 0 {
		t.Fatalf("total = %d, calls = %d, want 0, 0", total, pruner.calls)
	}
	if logged.Len() != 0 {
		t.Fatalf("log = %q, want no log", logged.String())
	}
}

func TestPruneActionLogsStopsOnError(t *testing.T) {
	pruner := &fakePruner{results: []int64{actionLogRetentionBatchSize}, err: nil}
	pruner.err = errors.New("database unavailable")
	var logged bytes.Buffer

	total, err := pruneActionLogsAt(context.Background(), pruner, 30, time.Now(), testLogger(&logged))
	if !errors.Is(err, pruner.err) {
		t.Fatalf("error = %v, want %v", err, pruner.err)
	}
	if total != 0 || pruner.calls != 1 {
		t.Fatalf("total = %d, calls = %d, want 0, 1", total, pruner.calls)
	}
}
