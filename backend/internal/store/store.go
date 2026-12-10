package store

import (
	"context"
	"encoding/json"
	"errors"
	"time"

	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/domain"
)

var (
	ErrNotFound = errors.New("not found")
	ErrConflict = errors.New("conflict")
)

// processedEventRetention は重複判定のために event_id を保持する期間。
// これより古い記録は再送の判定に不要なので削除する。
const processedEventRetention = 24 * time.Hour

type Store interface {
	Health(context.Context) error
	Close()

	ListCameras(context.Context) ([]domain.Camera, error)
	ListMotions(context.Context) ([]domain.Motion, error)
	// UpdateMotionEnabled sets isEnabled and returns the updated motion.
	// It returns ErrNotFound when the motion does not exist.
	UpdateMotionEnabled(context.Context, string, bool) (domain.Motion, error)
	ListAppliances(context.Context) ([]domain.Appliance, error)
	ListActions(context.Context, string) ([]domain.Action, error)
	ListBindings(context.Context) ([]domain.MotionBinding, error)
	ListLogs(context.Context, int) ([]domain.ActionLog, error)
	// ListLogsBefore returns logs older than the entry with the given ID,
	// newest first. It returns ErrNotFound when the ID does not exist.
	ListLogsBefore(context.Context, int, string) ([]domain.ActionLog, error)

	CreateAppliance(context.Context, domain.CreateApplianceInput) (domain.Appliance, error)
	CreateAction(context.Context, domain.CreateActionInput) (domain.Action, error)
	CreateBinding(context.Context, domain.CreateBindingInput) (domain.MotionBinding, error)
	// UpdateBinding sets isEnabled and returns the updated binding.
	// It returns ErrNotFound when the binding does not exist.
	UpdateBinding(context.Context, string, bool) (domain.MotionBinding, error)
	DeleteAction(context.Context, string) error
	DeleteBinding(context.Context, string) error
	ActionByID(context.Context, string) (domain.Action, error)
	ApplianceByID(context.Context, string) (domain.Appliance, error)

	ClaimDetection(context.Context, domain.DetectionEvent, time.Duration, time.Time) (domain.DetectionClaim, error)
	AppendLog(context.Context, domain.ActionLog) (domain.ActionLog, error)
	// DeleteLogsBefore deletes up to limit action logs older than cutoff
	// (oldest first) and returns the number of deleted rows. It never deletes
	// logs at or after cutoff. limit <= 0 deletes nothing.
	DeleteLogsBefore(context.Context, time.Time, int) (int64, error)

	// IR command queue for the home relay. Claims are leased so one relay
	// executes a command at a time; expired leases become claimable again.
	EnqueueIRCommand(context.Context, domain.IRCommand) (domain.IRCommand, error)
	ClaimIRCommands(context.Context, string, int, time.Duration, time.Time) ([]domain.IRCommand, error)
	// StartIRCommand marks that the relay is about to send the command.
	StartIRCommand(context.Context, string, int, time.Time) error
	CompleteIRCommand(context.Context, string, int, bool, string, json.RawMessage, time.Time) error
	IRCommandByID(context.Context, string) (domain.IRCommand, error)
}
