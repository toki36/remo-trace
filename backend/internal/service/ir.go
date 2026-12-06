package service

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"strings"
	"time"

	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/domain"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/executor"
)

type IRLearningSession struct {
	SessionID    string                   `json:"sessionId"`
	ApplianceID  string                   `json:"applianceId"`
	ControllerID string                   `json:"controllerId"`
	State        string                   `json:"state"`
	ExpiresAt    time.Time                `json:"expiresAt"`
	Capture      *executor.IRLearnCapture `json:"capture,omitempty"`

	// relay モードの内部状態。API には出さない。
	statusCommandID string
	stopEnqueued    bool
}

// home-relay の既定ポーリング間隔（5秒）を踏まえ、開始結果を複数回の
// ポーリング分待つ。
const irLearningStartWait = 20 * time.Second

// irCleanupTimeout は停止命令の保存に使う期限。クライアントのリクエストが
// 切断・期限切れになっても、後片付けを独立して完了させるために使う。
const irCleanupTimeout = 10 * time.Second

// irCleanupContext は、リクエストの切断や期限切れに左右されない後片付け用の
// context を返す。
func irCleanupContext(ctx context.Context) (context.Context, context.CancelFunc) {
	return context.WithTimeout(context.WithoutCancel(ctx), irCleanupTimeout)
}

// irRelayLearnResult は home-relay が返す学習結果。
type irRelayLearnResult struct {
	OK      bool                     `json:"ok"`
	State   string                   `json:"state"`
	Capture *executor.IRLearnCapture `json:"capture,omitempty"`
	Message string                   `json:"message,omitempty"`
}

type ConfirmIRLearningInput struct {
	SessionID string `json:"sessionId"`
	CaptureID string `json:"captureId"`
	Name      string `json:"name"`
	Repeat    int    `json:"repeat"`
}

func (s *Service) DefaultIRControllerID() string {
	provider, err := s.executor.IRProvider()
	if err != nil {
		return "main-ir"
	}
	return provider.ControllerID()
}

func (s *Service) IRHealth(ctx context.Context, applianceID string) (executor.IRHealth, error) {
	appliance, err := s.store.ApplianceByID(ctx, applianceID)
	if err != nil {
		return executor.IRHealth{}, err
	}
	if s.irRelayMode && appliance.EffectiveControlProvider() == domain.ProviderESP32IR {
		return executor.IRHealth{
			OK:        true,
			State:     "relay",
			RelayMode: true,
			Message:   "クラウドからは直接使えません（home-relay 経由）",
		}, nil
	}
	provider, err := s.irProviderForAppliance(appliance)
	if err != nil {
		return executor.IRHealth{}, err
	}
	return provider.Health(ctx)
}

func (s *Service) StartIRLearning(ctx context.Context, applianceID string, timeout time.Duration) (IRLearningSession, error) {
	appliance, err := s.store.ApplianceByID(ctx, applianceID)
	if err != nil {
		return IRLearningSession{}, err
	}
	relay := s.irRelayMode && appliance.EffectiveControlProvider() == domain.ProviderESP32IR
	var provider executor.IRProvider
	if !relay {
		provider, err = s.irProviderForAppliance(appliance)
		if err != nil {
			return IRLearningSession{}, err
		}
	}
	if timeout == 0 {
		if relay {
			timeout = 30 * time.Second
		} else {
			timeout = provider.LearningTimeout()
		}
	}
	if timeout < 5*time.Second || timeout > 120*time.Second {
		return IRLearningSession{}, fmt.Errorf("%w: timeoutSeconds must be between 5 and 120", ErrInvalidAction)
	}

	s.irMu.Lock()
	defer s.irMu.Unlock()
	if active := s.activeSessionLocked(); active != nil {
		if s.now().Before(active.ExpiresAt) {
			return IRLearningSession{}, ErrIRLearningConflict
		}
		if relay {
			cleanupCtx, cancel := irCleanupContext(ctx)
			err := s.enqueueIRLearnStop(cleanupCtx, active)
			cancel()
			if err != nil {
				// 停止を保存できないときは古いセッションを残し、次の status/start で再試行する。
				return IRLearningSession{}, fmt.Errorf("enqueue infrared stop for expired session: %w", err)
			}
		} else {
			_, _ = provider.StopLearning(ctx)
		}
		delete(s.irSessions, active.SessionID)
		s.activeIRSessionID = ""
	}
	if relay {
		return s.startIRLearningRelayLocked(ctx, appliance, timeout)
	}
	if _, err := provider.StartLearning(ctx, timeout); err != nil {
		return IRLearningSession{}, err
	}
	sessionID, err := domain.NewID("ir-learn")
	if err != nil {
		_, _ = provider.StopLearning(ctx)
		return IRLearningSession{}, err
	}
	session := &IRLearningSession{
		SessionID:    sessionID,
		ApplianceID:  appliance.ID,
		ControllerID: provider.ControllerID(),
		State:        "learning",
		ExpiresAt:    s.now().Add(timeout),
	}
	s.irSessions[sessionID] = session
	s.activeIRSessionID = sessionID
	return *session, nil
}

func (s *Service) startIRLearningRelayLocked(ctx context.Context, appliance domain.Appliance, timeout time.Duration) (IRLearningSession, error) {
	controllerID := s.relayControllerID(appliance)
	params, err := json.Marshal(map[string]any{
		"controllerId":   controllerID,
		"timeoutSeconds": int(timeout / time.Second),
	})
	if err != nil {
		return IRLearningSession{}, err
	}
	id, err := domain.NewID("ir")
	if err != nil {
		return IRLearningSession{}, err
	}
	command, err := s.store.EnqueueIRCommand(ctx, domain.IRCommand{
		ID:           id,
		Type:         domain.IRCommandLearnStart,
		ControllerID: controllerID,
		Params:       params,
	})
	if err != nil {
		return IRLearningSession{}, err
	}
	failed := func(message string) (IRLearningSession, error) {
		cleanup := &IRLearningSession{
			SessionID:    command.ID,
			ApplianceID:  appliance.ID,
			ControllerID: controllerID,
			State:        "stopping",
			ExpiresAt:    s.now(),
		}
		// リクエストが切断・期限切れでも停止を予約できるよう、独立した期限で保存する。
		cleanupCtx, cancel := irCleanupContext(ctx)
		err := s.enqueueIRLearnStop(cleanupCtx, cleanup)
		cancel()
		if err != nil {
			// 停止を保存できないときはセッションを残し、次の status/start で再試行する。
			s.irSessions[cleanup.SessionID] = cleanup
			s.activeIRSessionID = cleanup.SessionID
			return IRLearningSession{}, fmt.Errorf("%s (enqueue infrared stop: %w)", message, err)
		}
		return IRLearningSession{}, fmt.Errorf("%s", message)
	}
	confirmed, err := s.waitIRCommand(ctx, command.ID, irLearningStartWait)
	if err != nil {
		return failed("wait for infrared learning start: " + err.Error())
	}
	if confirmed.Status != domain.IRCommandDone {
		return failed("infrared learning did not start in time")
	}
	if s.now().After(confirmed.CreatedAt.Add(timeout)) {
		// 要求した学習時間を過ぎてから開始された場合は、開始を取り消す。
		return failed("infrared learning request expired before start")
	}
	var result irRelayLearnResult
	if len(confirmed.Result) == 0 {
		return failed("infrared learning start result is missing")
	}
	if err := json.Unmarshal(confirmed.Result, &result); err != nil {
		return failed("decode infrared learning start result: " + err.Error())
	}
	if result.State != "learning" {
		message := result.Message
		if message == "" {
			message = result.State
		}
		return failed("infrared learning did not start: " + message)
	}
	session := &IRLearningSession{
		SessionID:    command.ID,
		ApplianceID:  appliance.ID,
		ControllerID: controllerID,
		State:        "learning",
		ExpiresAt:    s.now().Add(timeout),
	}
	s.irSessions[session.SessionID] = session
	s.activeIRSessionID = session.SessionID
	return *session, nil
}

func (s *Service) relayControllerID(appliance domain.Appliance) string {
	if controllerID := strings.TrimSpace(appliance.ControllerID); controllerID != "" {
		return controllerID
	}
	if provider, err := s.executor.IRProvider(); err == nil {
		return provider.ControllerID()
	}
	return "main-ir"
}

func (s *Service) enqueueIRLearnStop(ctx context.Context, session *IRLearningSession) error {
	if session.stopEnqueued {
		return nil
	}
	params, err := json.Marshal(map[string]string{"controllerId": session.ControllerID})
	if err != nil {
		return err
	}
	id, err := domain.NewID("ir")
	if err != nil {
		return err
	}
	_, err = s.store.EnqueueIRCommand(ctx, domain.IRCommand{
		ID:           id,
		Type:         domain.IRCommandLearnStop,
		ControllerID: session.ControllerID,
		ActionID:     session.SessionID,
		Params:       params,
	})
	if err == nil {
		session.stopEnqueued = true
	}
	return err
}

func (s *Service) enqueueIRLearnStopLocked(ctx context.Context, session *IRLearningSession) {
	_ = s.enqueueIRLearnStop(ctx, session)
}

func (s *Service) enqueueIRLearnStatus(ctx context.Context, session *IRLearningSession) (domain.IRCommand, error) {
	params, err := json.Marshal(map[string]string{"controllerId": session.ControllerID})
	if err != nil {
		return domain.IRCommand{}, err
	}
	id, err := domain.NewID("ir")
	if err != nil {
		return domain.IRCommand{}, err
	}
	return s.store.EnqueueIRCommand(ctx, domain.IRCommand{
		ID:           id,
		Type:         domain.IRCommandLearnStatus,
		ControllerID: session.ControllerID,
		ActionID:     session.SessionID,
		Params:       params,
	})
}

// waitIRCommand は学習結果が来るまで待つ。期限が来たら最後の状態を返す。
func (s *Service) waitIRCommand(ctx context.Context, id string, timeout time.Duration) (domain.IRCommand, error) {
	deadline := time.Now().Add(timeout)
	for {
		command, err := s.store.IRCommandByID(ctx, id)
		if err != nil {
			return domain.IRCommand{}, err
		}
		if command.Status == domain.IRCommandDone || !time.Now().Before(deadline) {
			return command, nil
		}
		select {
		case <-ctx.Done():
			return command, ctx.Err()
		case <-time.After(100 * time.Millisecond):
		}
	}
}

func (s *Service) IRLearningStatus(ctx context.Context, applianceID string) (IRLearningSession, error) {
	appliance, err := s.store.ApplianceByID(ctx, applianceID)
	if err != nil {
		return IRLearningSession{}, err
	}
	if s.irRelayMode && appliance.EffectiveControlProvider() == domain.ProviderESP32IR {
		return s.irLearningStatusRelay(ctx, appliance)
	}
	provider, err := s.irProviderForAppliance(appliance)
	if err != nil {
		return IRLearningSession{}, err
	}

	s.irMu.Lock()
	defer s.irMu.Unlock()
	session := s.activeSessionLocked()
	if session == nil || session.ApplianceID != applianceID {
		return IRLearningSession{}, ErrIRLearningNotFound
	}
	if !s.now().Before(session.ExpiresAt) {
		_, _ = provider.StopLearning(ctx)
		delete(s.irSessions, session.SessionID)
		s.activeIRSessionID = ""
		return IRLearningSession{}, ErrIRLearningTimeout
	}
	if session.State == "captured" && session.Capture != nil {
		return *session, nil
	}

	remote, err := provider.LearningStatus(ctx)
	if err != nil {
		var controllerErr *executor.IRControllerError
		if errors.As(err, &controllerErr) && controllerErr.StatusCode == http.StatusRequestTimeout {
			delete(s.irSessions, session.SessionID)
			s.activeIRSessionID = ""
			return IRLearningSession{}, ErrIRLearningTimeout
		}
		return IRLearningSession{}, err
	}
	if !remote.OK && remote.State != "timeout" {
		return IRLearningSession{}, fmt.Errorf("%w: learning error: %s", executor.ErrIRUnavailable, remote.Message)
	}
	switch remote.State {
	case "timeout":
		delete(s.irSessions, session.SessionID)
		s.activeIRSessionID = ""
		return IRLearningSession{}, ErrIRLearningTimeout
	case "error":
		return IRLearningSession{}, fmt.Errorf("%w: learning error: %s", executor.ErrIRUnavailable, remote.Message)
	case "idle":
		delete(s.irSessions, session.SessionID)
		s.activeIRSessionID = ""
		return IRLearningSession{}, fmt.Errorf("%w: controller left learning mode without a capture", executor.ErrIRUnavailable)
	}
	if remote.Capture == nil || remote.Capture.IsRepeat {
		session.State = "learning"
		return *session, nil
	}
	if strings.TrimSpace(remote.Capture.CaptureID) == "" {
		return IRLearningSession{}, fmt.Errorf("%w: controller returned a capture without captureId", executor.ErrIRUnavailable)
	}
	if err := executor.ValidateIRSignal(remote.Capture.Signal); err != nil {
		return IRLearningSession{}, fmt.Errorf("%w: invalid infrared capture: %v", executor.ErrIRUnavailable, err)
	}
	session.Capture = remote.Capture
	session.State = "captured"
	_, stopErr := provider.StopLearning(ctx)
	if stopErr != nil {
		return IRLearningSession{}, fmt.Errorf("stop infrared learning after capture: %w", stopErr)
	}
	return *session, nil
}

func (s *Service) irLearningStatusRelay(ctx context.Context, appliance domain.Appliance) (IRLearningSession, error) {
	s.irMu.Lock()
	session := s.activeSessionLocked()
	if session == nil || session.ApplianceID != appliance.ID {
		s.irMu.Unlock()
		return IRLearningSession{}, ErrIRLearningNotFound
	}
	if !s.now().Before(session.ExpiresAt) {
		// stop を保存できなければセッションを残し、次の status で再試行する。
		if err := s.enqueueIRLearnStop(ctx, session); err != nil {
			s.irMu.Unlock()
			return IRLearningSession{}, ErrIRLearningTimeout
		}
		delete(s.irSessions, session.SessionID)
		s.activeIRSessionID = ""
		s.irMu.Unlock()
		return IRLearningSession{}, ErrIRLearningTimeout
	}
	if session.State == "captured" {
		// 前回 stop の保存に失敗していれば、ここで再試行する。
		if err := s.enqueueIRLearnStop(ctx, session); err != nil {
			s.irMu.Unlock()
			return IRLearningSession{}, fmt.Errorf("enqueue infrared stop: %w", err)
		}
		out := *session
		s.irMu.Unlock()
		return out, nil
	}
	if session.statusCommandID == "" {
		command, err := s.enqueueIRLearnStatus(ctx, session)
		if err != nil {
			s.irMu.Unlock()
			return IRLearningSession{}, err
		}
		session.statusCommandID = command.ID
	}
	commandID := session.statusCommandID
	out := *session
	s.irMu.Unlock()

	command, err := s.waitIRCommand(ctx, commandID, 3*time.Second)
	if err != nil {
		if errors.Is(err, context.Canceled) || errors.Is(err, context.DeadlineExceeded) {
			return out, nil
		}
		return IRLearningSession{}, err
	}
	if command.Status != domain.IRCommandDone {
		return out, nil
	}

	var result irRelayLearnResult
	if len(command.Result) > 0 {
		if err := json.Unmarshal(command.Result, &result); err != nil {
			return IRLearningSession{}, fmt.Errorf("decode infrared learning result: %w", err)
		}
	} else if command.Error != "" {
		result = irRelayLearnResult{State: "error", Message: command.Error}
	} else {
		return out, nil
	}

	s.irMu.Lock()
	current := s.irSessions[session.SessionID]
	if current == nil {
		s.irMu.Unlock()
		return IRLearningSession{}, ErrIRLearningNotFound
	}
	current.statusCommandID = ""
	switch result.State {
	case "captured":
		if result.Capture != nil && result.Capture.IsRepeat {
			// 繰り返し信号は学習結果として採用しない（次の信号を待つ）。
			current.State = "learning"
			break
		}
		if result.Capture == nil || strings.TrimSpace(result.Capture.CaptureID) == "" {
			if err := s.enqueueIRLearnStop(ctx, current); err != nil {
				s.irMu.Unlock()
				return IRLearningSession{}, fmt.Errorf("enqueue infrared stop: %w", err)
			}
			delete(s.irSessions, current.SessionID)
			s.activeIRSessionID = ""
			s.irMu.Unlock()
			return IRLearningSession{}, fmt.Errorf("infrared learning result has no valid capture")
		}
		if err := executor.ValidateIRSignal(result.Capture.Signal); err != nil {
			if stopErr := s.enqueueIRLearnStop(ctx, current); stopErr != nil {
				s.irMu.Unlock()
				return IRLearningSession{}, fmt.Errorf("enqueue infrared stop: %w", stopErr)
			}
			delete(s.irSessions, current.SessionID)
			s.activeIRSessionID = ""
			s.irMu.Unlock()
			return IRLearningSession{}, fmt.Errorf("invalid infrared capture: %w", err)
		}
		current.Capture = result.Capture
		current.State = "captured"
		if err := s.enqueueIRLearnStop(ctx, current); err != nil {
			// 保存できなければ captured のまま残し、次の status で再試行する。
			s.irMu.Unlock()
			return IRLearningSession{}, fmt.Errorf("enqueue infrared stop: %w", err)
		}
	case "idle":
		if err := s.enqueueIRLearnStop(ctx, current); err != nil {
			s.irMu.Unlock()
			return IRLearningSession{}, fmt.Errorf("enqueue infrared stop: %w", err)
		}
		delete(s.irSessions, current.SessionID)
		s.activeIRSessionID = ""
		s.irMu.Unlock()
		return IRLearningSession{}, fmt.Errorf("%w: infrared controller left learning mode without a capture", executor.ErrIRUnavailable)
	case "timeout":
		if err := s.enqueueIRLearnStop(ctx, current); err != nil {
			s.irMu.Unlock()
			return IRLearningSession{}, fmt.Errorf("enqueue infrared stop: %w", err)
		}
		delete(s.irSessions, current.SessionID)
		s.activeIRSessionID = ""
		s.irMu.Unlock()
		return IRLearningSession{}, ErrIRLearningTimeout
	case "error":
		if err := s.enqueueIRLearnStop(ctx, current); err != nil {
			s.irMu.Unlock()
			return IRLearningSession{}, fmt.Errorf("enqueue infrared stop: %w", err)
		}
		delete(s.irSessions, current.SessionID)
		s.activeIRSessionID = ""
		message := result.Message
		s.irMu.Unlock()
		return IRLearningSession{}, fmt.Errorf("%w: %s", executor.ErrIRUnavailable, message)
	default:
		current.State = "learning"
	}
	out = *current
	s.irMu.Unlock()
	return out, nil
}

func (s *Service) ConfirmIRLearning(ctx context.Context, applianceID string, input ConfirmIRLearningInput) (domain.Action, error) {
	appliance, err := s.store.ApplianceByID(ctx, applianceID)
	if err != nil {
		return domain.Action{}, err
	}
	if s.irRelayMode && appliance.EffectiveControlProvider() == domain.ProviderESP32IR {
		return s.confirmIRLearningRelay(ctx, appliance, input)
	}
	provider, err := s.irProviderForAppliance(appliance)
	if err != nil {
		return domain.Action{}, err
	}
	input.SessionID = strings.TrimSpace(input.SessionID)
	input.CaptureID = strings.TrimSpace(input.CaptureID)
	input.Name = strings.TrimSpace(input.Name)
	if input.SessionID == "" || input.CaptureID == "" || input.Name == "" || len([]rune(input.Name)) > 100 {
		return domain.Action{}, fmt.Errorf("%w: sessionId, captureId, and a name of at most 100 characters are required", ErrInvalidAction)
	}
	if input.Repeat == 0 {
		input.Repeat = 1
	}
	if input.Repeat < 1 || input.Repeat > 5 {
		return domain.Action{}, fmt.Errorf("%w: repeat must be between 1 and 5", ErrInvalidAction)
	}

	s.irMu.Lock()
	defer s.irMu.Unlock()
	session := s.activeSessionLocked()
	if session == nil || session.ApplianceID != applianceID || session.SessionID != input.SessionID {
		return domain.Action{}, ErrIRLearningNotFound
	}
	if !s.now().Before(session.ExpiresAt) {
		_, _ = provider.StopLearning(ctx)
		delete(s.irSessions, session.SessionID)
		s.activeIRSessionID = ""
		return domain.Action{}, ErrIRLearningTimeout
	}
	if session.State != "captured" || session.Capture == nil {
		return domain.Action{}, ErrIRLearningNotCaptured
	}
	if session.Capture.CaptureID != input.CaptureID {
		return domain.Action{}, fmt.Errorf("%w: captureId does not match the current capture", ErrIRLearningNotCaptured)
	}
	actions, err := s.store.ListActions(ctx, applianceID)
	if err != nil {
		return domain.Action{}, err
	}
	for _, action := range actions {
		if strings.EqualFold(strings.TrimSpace(action.Name), input.Name) {
			return domain.Action{}, ErrDuplicateAction
		}
	}
	params, err := json.Marshal(executor.IRParams{
		ControllerID: provider.ControllerID(),
		Signal:       session.Capture.Signal,
		Repeat:       input.Repeat,
	})
	if err != nil {
		return domain.Action{}, fmt.Errorf("encode infrared action: %w", err)
	}
	action, err := s.CreateAction(ctx, domain.CreateActionInput{
		ApplianceID:  applianceID,
		Name:         input.Name,
		ProviderType: domain.ProviderESP32IR,
		Params:       params,
	})
	if err != nil {
		return domain.Action{}, err
	}
	delete(s.irSessions, session.SessionID)
	s.activeIRSessionID = ""
	return action, nil
}

func (s *Service) confirmIRLearningRelay(ctx context.Context, appliance domain.Appliance, input ConfirmIRLearningInput) (domain.Action, error) {
	input.SessionID = strings.TrimSpace(input.SessionID)
	input.CaptureID = strings.TrimSpace(input.CaptureID)
	input.Name = strings.TrimSpace(input.Name)
	if input.SessionID == "" || input.CaptureID == "" || input.Name == "" || len([]rune(input.Name)) > 100 {
		return domain.Action{}, fmt.Errorf("%w: sessionId, captureId, and a name of at most 100 characters are required", ErrInvalidAction)
	}
	if input.Repeat == 0 {
		input.Repeat = 1
	}
	if input.Repeat < 1 || input.Repeat > 5 {
		return domain.Action{}, fmt.Errorf("%w: repeat must be between 1 and 5", ErrInvalidAction)
	}

	s.irMu.Lock()
	defer s.irMu.Unlock()
	session := s.activeSessionLocked()
	if session == nil || session.ApplianceID != appliance.ID || session.SessionID != input.SessionID {
		return domain.Action{}, ErrIRLearningNotFound
	}
	if !s.now().Before(session.ExpiresAt) {
		cleanupCtx, cancel := irCleanupContext(ctx)
		err := s.enqueueIRLearnStop(cleanupCtx, session)
		cancel()
		if err != nil {
			// 停止を保存できないときはセッションを残し、次の status/confirm/start で再試行する。
			return domain.Action{}, fmt.Errorf("enqueue infrared stop for expired session: %w", err)
		}
		delete(s.irSessions, session.SessionID)
		s.activeIRSessionID = ""
		return domain.Action{}, ErrIRLearningTimeout
	}
	if session.State != "captured" || session.Capture == nil {
		return domain.Action{}, ErrIRLearningNotCaptured
	}
	if session.Capture.CaptureID != input.CaptureID {
		return domain.Action{}, fmt.Errorf("%w: captureId does not match the current capture", ErrIRLearningNotCaptured)
	}
	actions, err := s.store.ListActions(ctx, appliance.ID)
	if err != nil {
		return domain.Action{}, err
	}
	for _, action := range actions {
		if strings.EqualFold(strings.TrimSpace(action.Name), input.Name) {
			return domain.Action{}, ErrDuplicateAction
		}
	}
	params, err := json.Marshal(executor.IRParams{
		ControllerID: session.ControllerID,
		Signal:       session.Capture.Signal,
		Repeat:       input.Repeat,
	})
	if err != nil {
		return domain.Action{}, fmt.Errorf("encode infrared action: %w", err)
	}
	// stop を保存できなければ action を作らず、セッションを残して再試行できるようにする。
	if err := s.enqueueIRLearnStop(ctx, session); err != nil {
		return domain.Action{}, fmt.Errorf("enqueue infrared stop: %w", err)
	}
	action, err := s.CreateAction(ctx, domain.CreateActionInput{
		ApplianceID:  appliance.ID,
		Name:         input.Name,
		ProviderType: domain.ProviderESP32IR,
		Params:       params,
	})
	if err != nil {
		return domain.Action{}, err
	}
	delete(s.irSessions, session.SessionID)
	s.activeIRSessionID = ""
	return action, nil
}

func (s *Service) StopIRLearning(ctx context.Context, applianceID, sessionID string) error {
	appliance, err := s.store.ApplianceByID(ctx, applianceID)
	if err != nil {
		return err
	}
	if s.irRelayMode && appliance.EffectiveControlProvider() == domain.ProviderESP32IR {
		return s.stopIRLearningRelay(ctx, appliance, sessionID)
	}
	provider, err := s.irProviderForAppliance(appliance)
	if err != nil {
		return err
	}
	s.irMu.Lock()
	defer s.irMu.Unlock()
	session := s.activeSessionLocked()
	if session == nil || session.ApplianceID != applianceID {
		return ErrIRLearningNotFound
	}
	if strings.TrimSpace(sessionID) != "" && session.SessionID != strings.TrimSpace(sessionID) {
		return ErrIRLearningNotFound
	}
	_, stopErr := provider.StopLearning(ctx)
	delete(s.irSessions, session.SessionID)
	s.activeIRSessionID = ""
	return stopErr
}

func (s *Service) stopIRLearningRelay(ctx context.Context, appliance domain.Appliance, sessionID string) error {
	s.irMu.Lock()
	defer s.irMu.Unlock()
	session := s.activeSessionLocked()
	if session == nil || session.ApplianceID != appliance.ID {
		return ErrIRLearningNotFound
	}
	if strings.TrimSpace(sessionID) != "" && session.SessionID != strings.TrimSpace(sessionID) {
		return ErrIRLearningNotFound
	}
	if err := s.enqueueIRLearnStop(ctx, session); err != nil {
		return err
	}
	delete(s.irSessions, session.SessionID)
	s.activeIRSessionID = ""
	return nil
}

// Close はアクティブな赤外線学習セッションを止める（シャットダウン時のベストエフォート）。
// ESP32 側が学習のまま残らないようにする。停止できなくてもエラーは返さない。
func (s *Service) Close(ctx context.Context) {
	s.irMu.Lock()
	defer s.irMu.Unlock()
	session := s.activeSessionLocked()
	if session == nil {
		return
	}
	if s.irRelayMode {
		s.enqueueIRLearnStopLocked(ctx, session)
	} else if provider, err := s.executor.IRProvider(); err == nil {
		_, _ = provider.StopLearning(ctx)
	}
	delete(s.irSessions, session.SessionID)
	s.activeIRSessionID = ""
}

func (s *Service) TestIR(ctx context.Context, applianceID string) error {
	appliance, err := s.store.ApplianceByID(ctx, applianceID)
	if err != nil {
		return err
	}
	provider, err := s.irProviderForAppliance(appliance)
	if err != nil {
		return err
	}
	return provider.TestSignal(ctx)
}

func (s *Service) irProviderForAppliance(appliance domain.Appliance) (executor.IRProvider, error) {
	if appliance.EffectiveControlProvider() != domain.ProviderESP32IR {
		return nil, fmt.Errorf("%w: appliance %s is not controlled by ESP32_IR", ErrInvalidAppliance, appliance.ID)
	}
	if s.irRelayMode {
		return nil, ErrIRRelayOnly
	}
	provider, err := s.executor.IRProvider()
	if err != nil {
		return nil, err
	}
	controllerID := strings.TrimSpace(appliance.ControllerID)
	if controllerID == "" {
		controllerID = provider.ControllerID()
	}
	if controllerID != provider.ControllerID() {
		return nil, fmt.Errorf("%w: unknown infrared controller %s", ErrInvalidAppliance, controllerID)
	}
	if !provider.Configured() {
		return nil, executor.ErrIRNotConfigured
	}
	return provider, nil
}

func (s *Service) activeSessionLocked() *IRLearningSession {
	if s.activeIRSessionID == "" {
		return nil
	}
	return s.irSessions[s.activeIRSessionID]
}
