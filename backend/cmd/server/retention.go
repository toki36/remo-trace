package main

import (
	"context"
	"log/slog"
	"time"
)

const (
	// Delete in bounded batches so a single cleanup does not hold a long
	// transaction or lock on a large action_logs table.
	actionLogRetentionBatchSize = 1000
	// Retention is measured in days, so a daily sweep is sufficient.
	actionLogRetentionInterval = 24 * time.Hour
)

type actionLogPruner interface {
	DeleteLogsBefore(context.Context, time.Time, int) (int64, error)
}

// pruneActionLogsAt deletes all logs older than the retention window in
// batches. days <= 0 disables deletion (the default) and returns 0.
func pruneActionLogsAt(
	ctx context.Context,
	pruner actionLogPruner,
	days int,
	now time.Time,
	logger *slog.Logger,
) (int64, error) {
	if days <= 0 {
		return 0, nil
	}
	cutoff := now.Add(-time.Duration(days) * 24 * time.Hour)
	var total int64
	for {
		deleted, err := pruner.DeleteLogsBefore(ctx, cutoff, actionLogRetentionBatchSize)
		if err != nil {
			return total, err
		}
		total += deleted
		if deleted < int64(actionLogRetentionBatchSize) {
			break
		}
	}
	logger.Info(
		"action log retention applied",
		"deleted", total,
		"retention_days", days,
		"cutoff", cutoff.UTC().Format(time.RFC3339),
	)
	return total, nil
}

// runActionLogRetention prunes at startup and then once a day until ctx ends.
// Errors are logged and retried on the next sweep; they do not stop the server.
func runActionLogRetention(
	ctx context.Context,
	pruner actionLogPruner,
	days int,
	logger *slog.Logger,
) {
	if days <= 0 {
		return
	}
	if _, err := pruneActionLogsAt(ctx, pruner, days, time.Now(), logger); err != nil {
		logger.Error("action log retention failed", "error", err, "retention_days", days)
	}
	ticker := time.NewTicker(actionLogRetentionInterval)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			if _, err := pruneActionLogsAt(ctx, pruner, days, time.Now(), logger); err != nil {
				logger.Error("action log retention failed", "error", err, "retention_days", days)
			}
		}
	}
}
