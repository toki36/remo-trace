package store

import (
	"context"
	"encoding/json"
	"fmt"
	"sort"
	"sync"
	"time"

	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/domain"
)

type Memory struct {
	mu           sync.RWMutex
	cameras      map[string]domain.Camera
	motions      map[string]domain.Motion
	appliances   map[string]domain.Appliance
	actions      map[string]domain.Action
	bindings     map[string]domain.MotionBinding
	logs         []domain.ActionLog
	logCreatedAt map[string]time.Time
	processed    map[string]time.Time
	lastExecuted map[string]time.Time
	irCommands   map[string]domain.IRCommand
}

func NewMemory(seed SeedData) *Memory {
	m := &Memory{
		cameras:      make(map[string]domain.Camera),
		motions:      make(map[string]domain.Motion),
		appliances:   make(map[string]domain.Appliance),
		actions:      make(map[string]domain.Action),
		bindings:     make(map[string]domain.MotionBinding),
		logCreatedAt: make(map[string]time.Time),
		processed:    make(map[string]time.Time),
		lastExecuted: make(map[string]time.Time),
		irCommands:   make(map[string]domain.IRCommand),
	}
	for _, value := range seed.Cameras {
		m.cameras[value.ID] = value
	}
	for _, value := range seed.Motions {
		m.motions[value.ID] = value
	}
	for _, value := range seed.Appliances {
		m.appliances[value.ID] = value
	}
	for _, value := range seed.Actions {
		m.actions[value.ID] = value
	}
	for _, value := range seed.Bindings {
		m.bindings[value.ID] = value
	}
	return m
}

func (m *Memory) Health(context.Context) error { return nil }
func (m *Memory) Close()                       {}

func (m *Memory) ListCameras(context.Context) ([]domain.Camera, error) {
	m.mu.RLock()
	defer m.mu.RUnlock()
	items := make([]domain.Camera, 0, len(m.cameras))
	for _, item := range m.cameras {
		items = append(items, item)
	}
	sort.Slice(items, func(i, j int) bool { return items[i].CreatedAt.Before(items[j].CreatedAt) })
	return items, nil
}

func (m *Memory) ListMotions(context.Context) ([]domain.Motion, error) {
	m.mu.RLock()
	defer m.mu.RUnlock()
	items := make([]domain.Motion, 0, len(m.motions))
	for _, item := range m.motions {
		items = append(items, item)
	}
	sort.Slice(items, func(i, j int) bool { return items[i].ID < items[j].ID })
	return items, nil
}

func (m *Memory) UpdateMotionEnabled(_ context.Context, id string, isEnabled bool) (domain.Motion, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	item, ok := m.motions[id]
	if !ok {
		return domain.Motion{}, ErrNotFound
	}
	item.IsEnabled = isEnabled
	m.motions[id] = item
	return item, nil
}

func (m *Memory) ListAppliances(context.Context) ([]domain.Appliance, error) {
	m.mu.RLock()
	defer m.mu.RUnlock()
	items := make([]domain.Appliance, 0, len(m.appliances))
	for _, item := range m.appliances {
		items = append(items, item)
	}
	sort.Slice(items, func(i, j int) bool { return items[i].CreatedAt.Before(items[j].CreatedAt) })
	return items, nil
}

func (m *Memory) ListActions(_ context.Context, applianceID string) ([]domain.Action, error) {
	m.mu.RLock()
	defer m.mu.RUnlock()
	items := make([]domain.Action, 0, len(m.actions))
	for _, item := range m.actions {
		if applianceID == "" || item.ApplianceID == applianceID {
			items = append(items, item)
		}
	}
	sort.Slice(items, func(i, j int) bool { return items[i].ID < items[j].ID })
	return items, nil
}

func (m *Memory) ListBindings(context.Context) ([]domain.MotionBinding, error) {
	m.mu.RLock()
	defer m.mu.RUnlock()
	items := make([]domain.MotionBinding, 0, len(m.bindings))
	for _, item := range m.bindings {
		items = append(items, item)
	}
	sort.Slice(items, func(i, j int) bool { return items[i].CreatedAt.Before(items[j].CreatedAt) })
	return items, nil
}

func (m *Memory) ListLogs(_ context.Context, limit int) ([]domain.ActionLog, error) {
	m.mu.RLock()
	defer m.mu.RUnlock()
	if limit > len(m.logs) {
		limit = len(m.logs)
	}
	items := make([]domain.ActionLog, limit)
	copy(items, m.logs[:limit])
	return items, nil
}

func (m *Memory) ListLogsBefore(_ context.Context, limit int, before string) ([]domain.ActionLog, error) {
	m.mu.RLock()
	defer m.mu.RUnlock()
	index := -1
	for i := range m.logs {
		if m.logs[i].ID == before {
			index = i
			break
		}
	}
	if index < 0 {
		return nil, ErrNotFound
	}
	rest := m.logs[index+1:]
	if limit > len(rest) {
		limit = len(rest)
	}
	items := make([]domain.ActionLog, limit)
	copy(items, rest[:limit])
	return items, nil
}

func (m *Memory) EnqueueIRCommand(_ context.Context, input domain.IRCommand) (domain.IRCommand, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if input.ID == "" {
		id, err := domain.NewID("ir")
		if err != nil {
			return domain.IRCommand{}, err
		}
		input.ID = id
	}
	if input.Type == "" {
		input.Type = domain.IRCommandSend
	}
	if input.Status == "" {
		input.Status = domain.IRCommandPending
	}
	now := time.Now().UTC()
	if input.CreatedAt.IsZero() {
		input.CreatedAt = now
	}
	input.UpdatedAt = input.CreatedAt
	// 最新優先: 同じ controller の未送信の send はこの新しい命令で置き換える。
	// 送信を始めた IN_PROGRESS は取り消さない。学習命令は順序を守るため対象外。
	if input.Type == domain.IRCommandSend && input.Status == domain.IRCommandPending {
		for id, item := range m.irCommands {
			if item.ControllerID != input.ControllerID || item.Type != domain.IRCommandSend {
				continue
			}
			if item.Status != domain.IRCommandPending {
				continue
			}
			item.Status = domain.IRCommandDone
			item.Error = irSupersededMessage
			item.UpdatedAt = now
			m.irCommands[id] = item
		}
	}
	m.irCommands[input.ID] = input
	return input, nil
}

// ClaimIRCommands leases up to limit pending commands to one controller.
// Commands whose lease expired are claimable again, so a relay that stops
// mid-command does not lose the command.
func (m *Memory) ClaimIRCommands(_ context.Context, controllerID string, limit int, lease time.Duration, now time.Time) ([]domain.IRCommand, error) {
	if limit <= 0 {
		limit = 1
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	// A lease that expired before the relay announced the send is safe to hand
	// out again. A lease that expired after the send may have reached the
	// controller, so it is closed as unknown instead of being resent.
	for id, item := range m.irCommands {
		if item.Status != domain.IRCommandInProgress {
			continue
		}
		if item.LeaseExpiresAt != nil && item.LeaseExpiresAt.After(now) {
			continue
		}
		if item.StartedAt == nil {
			item.Status = domain.IRCommandPending
			item.LeaseExpiresAt = nil
		} else {
			item.Status = domain.IRCommandDone
			item.Error = "relay lease expired after sending; send result unknown"
		}
		item.UpdatedAt = now
		m.irCommands[id] = item
	}
	// 最新優先: 新しい send がある未送信の send は、もう送らない。リースが切れて
	// 戻ってきた古い命令も、新しい指示に置き換えられたものとして閉じる。
	// 送信開始済みの処理、後続がない場合のリース回復、学習命令は従来どおり。
	for id, item := range m.irCommands {
		if item.ControllerID != controllerID || item.Type != domain.IRCommandSend ||
			item.Status != domain.IRCommandPending {
			continue
		}
		if !m.hasNewerSend(item) {
			continue
		}
		item.Status = domain.IRCommandDone
		item.Error = irSupersededMessage
		item.UpdatedAt = now
		m.irCommands[id] = item
	}
	items := make([]domain.IRCommand, 0, len(m.irCommands))
	for _, item := range m.irCommands {
		if item.ControllerID != controllerID || item.Status != domain.IRCommandPending {
			continue
		}
		// 学習停止は、同じセッションの学習開始が実行完了するまで配信しない。
		// 停止が先に消費されると、後から開始されて端末が学習のまま残り得る。
		if item.Type == domain.IRCommandLearnStop {
			if start, ok := m.irCommands[item.ActionID]; ok &&
				start.Type == domain.IRCommandLearnStart && start.Status != domain.IRCommandDone {
				continue
			}
		}
		items = append(items, item)
	}
	sort.Slice(items, func(i, j int) bool {
		if items[i].CreatedAt.Equal(items[j].CreatedAt) {
			return items[i].ID < items[j].ID
		}
		return items[i].CreatedAt.Before(items[j].CreatedAt)
	})
	if len(items) > limit {
		items = items[:limit]
	}
	expires := now.Add(lease)
	for i := range items {
		items[i].Status = domain.IRCommandInProgress
		items[i].Attempts++
		items[i].LeaseExpiresAt = &expires
		items[i].UpdatedAt = now
		m.irCommands[items[i].ID] = items[i]
	}
	return items, nil
}

func (m *Memory) StartIRCommand(_ context.Context, id string, attempt int, now time.Time) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	item, ok := m.irCommands[id]
	if !ok {
		return ErrNotFound
	}
	if item.Status == domain.IRCommandDone || item.Attempts != attempt {
		return ErrConflict
	}
	if item.Status != domain.IRCommandInProgress {
		return ErrConflict
	}
	if item.StartedAt == nil {
		started := now
		item.StartedAt = &started
		item.UpdatedAt = now
		m.irCommands[id] = item
	}
	return nil
}

func (m *Memory) CompleteIRCommand(_ context.Context, id string, attempt int, success bool, errorMessage string, result json.RawMessage, now time.Time) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	item, ok := m.irCommands[id]
	if !ok {
		return ErrNotFound
	}
	// Keep the first completion. A stale or duplicate report must not overwrite it.
	if item.Status == domain.IRCommandDone || item.Attempts != attempt {
		return ErrConflict
	}
	item.Status = domain.IRCommandDone
	item.Error = ""
	item.Result = result
	if !success {
		item.Error = errorMessage
	}
	item.UpdatedAt = now
	m.irCommands[id] = item
	return nil
}

func (m *Memory) IRCommandByID(_ context.Context, id string) (domain.IRCommand, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	item, ok := m.irCommands[id]
	if !ok {
		return domain.IRCommand{}, ErrNotFound
	}
	return item, nil
}

func (m *Memory) CreateAppliance(_ context.Context, input domain.CreateApplianceInput) (domain.Appliance, error) {
	if input.ControlProvider == "" {
		input.ControlProvider = domain.ProviderTuya
	}
	id, err := domain.NewID("appliance")
	if err != nil {
		return domain.Appliance{}, err
	}
	item := domain.Appliance{
		ID:              id,
		Name:            input.Name,
		Category:        input.Category,
		ControlProvider: input.ControlProvider,
		ControllerID:    input.ControllerID,
		CreatedAt:       time.Now().UTC(),
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	m.appliances[item.ID] = item
	return item, nil
}

func (m *Memory) CreateAction(_ context.Context, input domain.CreateActionInput) (domain.Action, error) {
	id, err := domain.NewID("action")
	if err != nil {
		return domain.Action{}, err
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if _, ok := m.appliances[input.ApplianceID]; !ok {
		return domain.Action{}, fmt.Errorf("appliance: %w", ErrNotFound)
	}
	item := domain.Action{ID: id, ApplianceID: input.ApplianceID, Name: input.Name, ProviderType: input.ProviderType, Params: input.Params}
	m.actions[item.ID] = item
	return item, nil
}

func (m *Memory) CreateBinding(_ context.Context, input domain.CreateBindingInput) (domain.MotionBinding, error) {
	id, err := domain.NewID("binding")
	if err != nil {
		return domain.MotionBinding{}, err
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if input.CameraID != "" {
		if _, ok := m.cameras[input.CameraID]; !ok {
			return domain.MotionBinding{}, fmt.Errorf("camera: %w", ErrNotFound)
		}
	}
	if _, ok := m.motions[input.MotionID]; !ok {
		return domain.MotionBinding{}, fmt.Errorf("motion: %w", ErrNotFound)
	}
	if _, ok := m.actions[input.ActionID]; !ok {
		return domain.MotionBinding{}, fmt.Errorf("action: %w", ErrNotFound)
	}
	for _, item := range m.bindings {
		if item.MotionID == input.MotionID {
			item.CameraID = input.CameraID
			item.ActionID = input.ActionID
			item.IsEnabled = true
			m.bindings[item.ID] = item
			delete(m.lastExecuted, item.ID)
			return item, nil
		}
	}
	item := domain.MotionBinding{ID: id, CameraID: input.CameraID, MotionID: input.MotionID, ActionID: input.ActionID, IsEnabled: true, CreatedAt: time.Now().UTC()}
	m.bindings[item.ID] = item
	return item, nil
}

func (m *Memory) UpdateBinding(_ context.Context, id string, isEnabled bool) (domain.MotionBinding, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	item, ok := m.bindings[id]
	if !ok {
		return domain.MotionBinding{}, ErrNotFound
	}
	item.IsEnabled = isEnabled
	m.bindings[id] = item
	return item, nil
}

func (m *Memory) DeleteAction(_ context.Context, id string) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if _, ok := m.actions[id]; !ok {
		return ErrNotFound
	}
	delete(m.actions, id)
	for bindingID, binding := range m.bindings {
		if binding.ActionID != id {
			continue
		}
		delete(m.bindings, bindingID)
		delete(m.lastExecuted, bindingID)
	}
	return nil
}

func (m *Memory) DeleteBinding(_ context.Context, id string) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if _, ok := m.bindings[id]; !ok {
		return ErrNotFound
	}
	delete(m.bindings, id)
	delete(m.lastExecuted, id)
	return nil
}

func (m *Memory) ActionByID(_ context.Context, id string) (domain.Action, error) {
	m.mu.RLock()
	defer m.mu.RUnlock()
	item, ok := m.actions[id]
	if !ok {
		return domain.Action{}, ErrNotFound
	}
	return item, nil
}

func (m *Memory) ApplianceByID(_ context.Context, id string) (domain.Appliance, error) {
	m.mu.RLock()
	defer m.mu.RUnlock()
	item, ok := m.appliances[id]
	if !ok {
		return domain.Appliance{}, ErrNotFound
	}
	return item, nil
}

func (m *Memory) ClaimDetection(_ context.Context, event domain.DetectionEvent, cooldown time.Duration, now time.Time) (domain.DetectionClaim, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	cutoff := now.Add(-processedEventRetention)
	for eventID, receivedAt := range m.processed {
		if receivedAt.Before(cutoff) {
			delete(m.processed, eventID)
		}
	}
	if _, exists := m.processed[event.EventID]; exists {
		return domain.DetectionClaim{Duplicate: true}, nil
	}
	m.processed[event.EventID] = now

	camera, cameraOK := m.cameras[event.CameraID]
	var motion domain.Motion
	motionOK := false
	for _, candidate := range m.motions {
		if candidate.Code == event.MotionCode {
			motion, motionOK = candidate, true
			break
		}
	}
	if !cameraOK || !camera.IsEnabled || !motionOK {
		message := "camera or motion is not registered or enabled"
		log, err := m.appendLogLocked(domain.ActionLog{EventID: event.EventID, CameraID: event.CameraID, MotionCode: event.MotionCode, Status: domain.LogFailed, ErrorMessage: message, DetectedAt: event.DetectedAt})
		return domain.DetectionClaim{Log: &log}, err
	}

	var binding domain.MotionBinding
	bindingOK := false
	for _, candidate := range m.bindings {
		if candidate.MotionID == motion.ID && candidate.IsEnabled {
			binding, bindingOK = candidate, true
			break
		}
	}
	if !bindingOK {
		log, err := m.appendLogLocked(domain.ActionLog{EventID: event.EventID, CameraID: camera.ID, CameraName: camera.Name, MotionCode: motion.Code, MotionName: motion.Name, Status: domain.LogFailed, ErrorMessage: "motion binding was not found", DetectedAt: event.DetectedAt})
		return domain.DetectionClaim{Log: &log}, err
	}
	action := m.actions[binding.ActionID]
	baseLog := domain.ActionLog{EventID: event.EventID, CameraID: camera.ID, CameraName: camera.Name, MotionCode: motion.Code, MotionName: motion.Name, ActionID: action.ID, ActionName: action.Name, DetectedAt: event.DetectedAt}
	if last, exists := m.lastExecuted[binding.ID]; exists && now.Before(last.Add(cooldown)) {
		baseLog.Status = domain.LogCoolingDown
		log, err := m.appendLogLocked(baseLog)
		return domain.DetectionClaim{Log: &log}, err
	}
	m.lastExecuted[binding.ID] = now
	return domain.DetectionClaim{Action: &action, Log: &baseLog}, nil
}

func (m *Memory) AppendLog(_ context.Context, input domain.ActionLog) (domain.ActionLog, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.appendLogLocked(input)
}

func (m *Memory) appendLogLocked(input domain.ActionLog) (domain.ActionLog, error) {
	id, err := domain.NewID("log")
	if err != nil {
		return domain.ActionLog{}, err
	}
	input.ID = id
	m.logs = append([]domain.ActionLog{input}, m.logs...)
	m.logCreatedAt[id] = time.Now()
	return input, nil
}

// DeleteLogsBefore removes the oldest logs older than cutoff, up to limit.
// The memory store keeps insertion time separately so it matches the
// postgres created_at semantics without exposing it in the API model.
func (m *Memory) DeleteLogsBefore(_ context.Context, cutoff time.Time, limit int) (int64, error) {
	if limit <= 0 {
		return 0, nil
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	kept := make([]domain.ActionLog, 0, len(m.logs))
	var deleted int64
	// m.logs is newest first, so walk from the end to delete the oldest first.
	for i := len(m.logs) - 1; i >= 0; i-- {
		item := m.logs[i]
		createdAt, ok := m.logCreatedAt[item.ID]
		if !ok {
			createdAt = item.DetectedAt
		}
		if deleted < int64(limit) && createdAt.Before(cutoff) {
			delete(m.logCreatedAt, item.ID)
			deleted++
			continue
		}
		kept = append(kept, item)
	}
	// kept was built oldest first; restore newest-first order.
	for i, j := 0, len(kept)-1; i < j; i, j = i+1, j-1 {
		kept[i], kept[j] = kept[j], kept[i]
	}
	m.logs = kept
	return deleted, nil
}
