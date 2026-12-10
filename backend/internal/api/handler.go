package api

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/domain"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/events"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/executor"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/service"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/store"
	"github.com/labstack/echo/v4"
	"github.com/labstack/echo/v4/middleware"
)

type Handler struct {
	store              store.Store
	service            *service.Service
	logger             *slog.Logger
	logHub             *events.LogHub
	auth               AuthOptions
	loginLimiter       *loginLimiter
	globalLoginLimiter *loginLimiter
}

func New(repository store.Store, appService *service.Service, logger *slog.Logger, allowedOrigins []string, logHub *events.LogHub) *echo.Echo {
	return NewWithAuth(repository, appService, logger, allowedOrigins, logHub, AuthOptions{})
}

// NewWithAuth は認証付きでルーターを作る。認証の無い設定は New と同じ。
func NewWithAuth(repository store.Store, appService *service.Service, logger *slog.Logger, allowedOrigins []string, logHub *events.LogHub, auth AuthOptions) *echo.Echo {
	h := &Handler{
		store:              repository,
		service:            appService,
		logger:             logger,
		logHub:             logHub,
		auth:               auth,
		loginLimiter:       newLoginLimiter(loginFailureLimit, loginFailureWindow, loginLimiterMaxClients),
		globalLoginLimiter: newLoginLimiter(loginGlobalFailureLimit, loginFailureWindow, 1),
	}
	e := echo.New()
	e.HideBanner = true
	e.HTTPErrorHandler = h.errorHandler
	e.Use(middleware.RequestID())
	e.Use(middleware.Recover())
	e.Use(middleware.BodyLimit("1M"))
	e.Use(middleware.CORSWithConfig(middleware.CORSConfig{
		AllowOrigins:     allowedOrigins,
		AllowCredentials: true,
		AllowMethods:     []string{http.MethodGet, http.MethodPost, http.MethodPatch, http.MethodDelete, http.MethodOptions},
		AllowHeaders:     []string{echo.HeaderOrigin, echo.HeaderContentType, echo.HeaderAccept, internalAPIKeyHeader},
	}))

	e.GET("/healthz", h.health)
	e.POST("/internal/detections", h.detection, h.requireInternalAPIKey)
	// 認識（PC-A）が有効なモーションを取得する。画面セッションは使わない。
	e.GET("/internal/motions", h.internalMotions, h.requireInternalAPIKey)

	api := e.Group("/api")
	api.GET("/healthz", h.health)
	api.POST("/auth/login", h.login)
	api.POST("/auth/logout", h.logout)
	api.GET("/auth/me", h.me)

	secured := api.Group("", h.requireSession)
	secured.GET("/cameras", h.cameras)
	secured.GET("/motions", h.motions)
	secured.PATCH("/motions/:id", h.updateMotion)
	secured.GET("/appliances", h.appliances)
	secured.POST("/appliances", h.createAppliance)
	secured.GET("/appliances/:id/state", h.applianceState)
	secured.GET("/actions", h.actions)
	secured.POST("/actions", h.createAction)
	secured.DELETE("/actions/:id", h.deleteAction)
	secured.POST("/actions/:id/execute", h.executeAction)
	secured.GET("/appliances/:id/ir/health", h.irHealth)
	secured.POST("/appliances/:id/ir/learn/start", h.startIRLearning)
	secured.GET("/appliances/:id/ir/learn/status", h.irLearningStatus)
	secured.POST("/appliances/:id/ir/learn/confirm", h.confirmIRLearning)
	secured.POST("/appliances/:id/ir/learn/stop", h.stopIRLearning)
	secured.POST("/appliances/:id/ir/test", h.testIR)
	secured.GET("/bindings", h.bindings)
	secured.POST("/bindings", h.createBinding)
	secured.PATCH("/bindings/:id", h.updateBinding)
	secured.DELETE("/bindings/:id", h.deleteBinding)
	secured.GET("/logs", h.logs)
	secured.GET("/logs/stream", h.logStream)
	secured.POST("/preview/token", h.previewToken)

	// 家の中継役（outbound ポーリング）。画面セッションではなく専用トークンで認証する。
	relay := api.Group("/relay", h.requireRelayToken)
	relay.POST("/ir/commands/claim", h.claimIRCommands)
	relay.POST("/ir/commands/:id/start", h.startIRCommand)
	relay.POST("/ir/commands/:id/result", h.completeIRCommand)
	return e
}

func (h *Handler) health(c echo.Context) error {
	ctx, cancel := context.WithTimeout(c.Request().Context(), 2*time.Second)
	defer cancel()
	if err := h.store.Health(ctx); err != nil {
		return echo.NewHTTPError(http.StatusServiceUnavailable, "storage is unavailable").SetInternal(err)
	}
	return c.JSON(http.StatusOK, map[string]string{"status": "ok"})
}

func (h *Handler) detection(c echo.Context) error {
	var input domain.DetectionEvent
	if err := bindStrict(c, &input); err != nil {
		return err
	}
	if err := validateDetection(input); err != nil {
		return echo.NewHTTPError(http.StatusBadRequest, err.Error())
	}
	ctx, cancel := context.WithTimeout(c.Request().Context(), 10*time.Second)
	defer cancel()
	result, err := h.service.ProcessDetection(ctx, input)
	if err != nil {
		return err
	}
	return c.JSON(http.StatusOK, result)
}

func (h *Handler) cameras(c echo.Context) error {
	items, err := h.store.ListCameras(c.Request().Context())
	if err != nil {
		return err
	}
	return c.JSON(http.StatusOK, map[string]any{"cameras": items})
}

func (h *Handler) motions(c echo.Context) error {
	items, err := h.store.ListMotions(c.Request().Context())
	if err != nil {
		return err
	}
	return c.JSON(http.StatusOK, map[string]any{"motions": items})
}

type motionSetting struct {
	Code      string `json:"code"`
	IsEnabled bool   `json:"isEnabled"`
}

// internalMotions returns every motion and whether recognition should judge it.
// The recognition worker polls this with the shared internal API key.
func (h *Handler) internalMotions(c echo.Context) error {
	items, err := h.store.ListMotions(c.Request().Context())
	if err != nil {
		return err
	}
	settings := make([]motionSetting, 0, len(items))
	for _, item := range items {
		settings = append(settings, motionSetting{Code: item.Code, IsEnabled: item.IsEnabled})
	}
	return c.JSON(http.StatusOK, map[string]any{"motions": settings})
}

type updateMotionRequest struct {
	IsEnabled *bool `json:"isEnabled"`
}

func (h *Handler) updateMotion(c echo.Context) error {
	id := strings.TrimSpace(c.Param("id"))
	if id == "" {
		return echo.NewHTTPError(http.StatusBadRequest, "id is required")
	}
	var input updateMotionRequest
	if err := bindStrict(c, &input); err != nil {
		return err
	}
	if input.IsEnabled == nil {
		return echo.NewHTTPError(http.StatusBadRequest, "isEnabled is required")
	}
	item, err := h.store.UpdateMotionEnabled(c.Request().Context(), id, *input.IsEnabled)
	if err != nil {
		return err
	}
	return c.JSON(http.StatusOK, item)
}

func (h *Handler) appliances(c echo.Context) error {
	items, err := h.store.ListAppliances(c.Request().Context())
	if err != nil {
		return err
	}
	return c.JSON(http.StatusOK, map[string]any{"appliances": items})
}

func (h *Handler) applianceState(c echo.Context) error {
	id := strings.TrimSpace(c.Param("id"))
	if id == "" {
		return echo.NewHTTPError(http.StatusBadRequest, "id is required")
	}
	if _, err := h.store.ApplianceByID(c.Request().Context(), id); err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(c.Request().Context(), 6*time.Second)
	defer cancel()
	state, err := h.service.GetApplianceState(ctx, id)
	if err != nil {
		// Tuya 側の障害でも UI を生かしたいため、value=null で返して error フィールドに理由を入れる。
		state.Error = err.Error()
		return c.JSON(http.StatusOK, state)
	}
	return c.JSON(http.StatusOK, state)
}

func (h *Handler) createAppliance(c echo.Context) error {
	var input domain.CreateApplianceInput
	if err := bindStrict(c, &input); err != nil {
		return err
	}
	input.Name = strings.TrimSpace(input.Name)
	input.Category = strings.TrimSpace(input.Category)
	input.ControllerID = strings.TrimSpace(input.ControllerID)
	if input.Name == "" || input.Category == "" {
		return echo.NewHTTPError(http.StatusBadRequest, "name and category are required")
	}
	// アクション名と同じ上限。日本語を1文字として数える。
	if len([]rune(input.Name)) > 100 {
		return echo.NewHTTPError(http.StatusBadRequest, "name must be at most 100 characters")
	}
	if len([]rune(input.Category)) > 100 {
		return echo.NewHTTPError(http.StatusBadRequest, "category must be at most 100 characters")
	}
	if input.ControlProvider == "" {
		input.ControlProvider = domain.ProviderTuya
	}
	switch input.ControlProvider {
	case domain.ProviderTuya:
		if input.ControllerID != "" {
			return echo.NewHTTPError(http.StatusBadRequest, "controllerId is only valid for ESP32_IR appliances")
		}
	case domain.ProviderESP32IR:
		defaultControllerID := h.service.DefaultIRControllerID()
		if input.ControllerID == "" {
			input.ControllerID = defaultControllerID
		} else if input.ControllerID != defaultControllerID {
			return echo.NewHTTPError(http.StatusBadRequest, "controllerId does not match the configured infrared controller")
		}
	default:
		return echo.NewHTTPError(http.StatusBadRequest, "controlProvider must be TUYA or ESP32_IR")
	}
	item, err := h.store.CreateAppliance(c.Request().Context(), input)
	if err != nil {
		return err
	}
	return c.JSON(http.StatusCreated, item)
}

func (h *Handler) actions(c echo.Context) error {
	items, err := h.store.ListActions(c.Request().Context(), strings.TrimSpace(c.QueryParam("applianceId")))
	if err != nil {
		return err
	}
	return c.JSON(http.StatusOK, map[string]any{"actions": items})
}

func (h *Handler) createAction(c echo.Context) error {
	var input domain.CreateActionInput
	if err := bindStrict(c, &input); err != nil {
		return err
	}
	input.ApplianceID = strings.TrimSpace(input.ApplianceID)
	input.Name = strings.TrimSpace(input.Name)
	if input.ApplianceID == "" || input.Name == "" || input.ProviderType == "" || len(input.Params) == 0 {
		return echo.NewHTTPError(http.StatusBadRequest, "applianceId, name, providerType, and params are required")
	}
	item, err := h.service.CreateAction(c.Request().Context(), input)
	if err != nil {
		return err
	}
	return c.JSON(http.StatusCreated, item)
}

func (h *Handler) deleteAction(c echo.Context) error {
	id := strings.TrimSpace(c.Param("id"))
	if id == "" {
		return echo.NewHTTPError(http.StatusBadRequest, "id is required")
	}
	if err := h.store.DeleteAction(c.Request().Context(), id); err != nil {
		return err
	}
	return c.NoContent(http.StatusNoContent)
}

func (h *Handler) executeAction(c echo.Context) error {
	ctx, cancel := context.WithTimeout(c.Request().Context(), 10*time.Second)
	defer cancel()
	result, err := h.service.ExecuteAction(ctx, c.Param("id"))
	if err != nil {
		return err
	}
	return c.JSON(http.StatusOK, result)
}

func (h *Handler) irHealth(c echo.Context) error {
	ctx, cancel := context.WithTimeout(c.Request().Context(), 5*time.Second)
	defer cancel()
	health, err := h.service.IRHealth(ctx, strings.TrimSpace(c.Param("id")))
	if err != nil {
		return err
	}
	return c.JSON(http.StatusOK, health)
}

func (h *Handler) startIRLearning(c echo.Context) error {
	var input struct {
		TimeoutSeconds int `json:"timeoutSeconds"`
	}
	if err := bindStrict(c, &input); err != nil {
		return err
	}
	// home-relay のポーリング（既定5秒）を複数回待てるようにする。
	ctx, cancel := context.WithTimeout(c.Request().Context(), 30*time.Second)
	defer cancel()
	session, err := h.service.StartIRLearning(ctx, strings.TrimSpace(c.Param("id")), time.Duration(input.TimeoutSeconds)*time.Second)
	if err != nil {
		return err
	}
	return c.JSON(http.StatusOK, session)
}

func (h *Handler) irLearningStatus(c echo.Context) error {
	ctx, cancel := context.WithTimeout(c.Request().Context(), 5*time.Second)
	defer cancel()
	session, err := h.service.IRLearningStatus(ctx, strings.TrimSpace(c.Param("id")))
	if err != nil {
		return err
	}
	return c.JSON(http.StatusOK, session)
}

func (h *Handler) confirmIRLearning(c echo.Context) error {
	var input service.ConfirmIRLearningInput
	if err := bindStrict(c, &input); err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(c.Request().Context(), 5*time.Second)
	defer cancel()
	action, err := h.service.ConfirmIRLearning(ctx, strings.TrimSpace(c.Param("id")), input)
	if err != nil {
		return err
	}
	return c.JSON(http.StatusCreated, action)
}

func (h *Handler) stopIRLearning(c echo.Context) error {
	var input struct {
		SessionID string `json:"sessionId"`
	}
	if err := bindStrict(c, &input); err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(c.Request().Context(), 5*time.Second)
	defer cancel()
	if err := h.service.StopIRLearning(ctx, strings.TrimSpace(c.Param("id")), input.SessionID); err != nil {
		return err
	}
	return c.JSON(http.StatusOK, map[string]any{"ok": true, "state": "idle"})
}

func (h *Handler) testIR(c echo.Context) error {
	ctx, cancel := context.WithTimeout(c.Request().Context(), 5*time.Second)
	defer cancel()
	if err := h.service.TestIR(ctx, strings.TrimSpace(c.Param("id"))); err != nil {
		return err
	}
	return c.JSON(http.StatusOK, map[string]bool{"ok": true})
}

func (h *Handler) bindings(c echo.Context) error {
	items, err := h.store.ListBindings(c.Request().Context())
	if err != nil {
		return err
	}
	return c.JSON(http.StatusOK, map[string]any{"bindings": items})
}

func (h *Handler) createBinding(c echo.Context) error {
	var input domain.CreateBindingInput
	if err := bindStrict(c, &input); err != nil {
		return err
	}
	input.CameraID = strings.TrimSpace(input.CameraID)
	input.MotionID = strings.TrimSpace(input.MotionID)
	input.ActionID = strings.TrimSpace(input.ActionID)
	if input.MotionID == "" || input.ActionID == "" {
		return echo.NewHTTPError(http.StatusBadRequest, "motionId and actionId are required")
	}
	item, err := h.store.CreateBinding(c.Request().Context(), input)
	if err != nil {
		return err
	}
	return c.JSON(http.StatusCreated, item)
}

type updateBindingRequest struct {
	IsEnabled *bool `json:"isEnabled"`
}

func (h *Handler) updateBinding(c echo.Context) error {
	id := strings.TrimSpace(c.Param("id"))
	if id == "" {
		return echo.NewHTTPError(http.StatusBadRequest, "id is required")
	}
	var input updateBindingRequest
	if err := bindStrict(c, &input); err != nil {
		return err
	}
	if input.IsEnabled == nil {
		return echo.NewHTTPError(http.StatusBadRequest, "isEnabled is required")
	}
	item, err := h.store.UpdateBinding(c.Request().Context(), id, *input.IsEnabled)
	if err != nil {
		return err
	}
	return c.JSON(http.StatusOK, item)
}

func (h *Handler) deleteBinding(c echo.Context) error {
	id := strings.TrimSpace(c.Param("id"))
	if id == "" {
		return echo.NewHTTPError(http.StatusBadRequest, "id is required")
	}
	if err := h.store.DeleteBinding(c.Request().Context(), id); err != nil {
		return err
	}
	return c.NoContent(http.StatusNoContent)
}

const (
	irCommandLease    = 60 * time.Second
	defaultClaimLimit = 5
	maxClaimLimit     = 20
	// 長いポーリングの上限。Cloud Run のリクエストタイムアウト（既定300秒）と
	// リレーの HTTP タイムアウトより十分短くする。
	maxClaimWaitSeconds = 25
	// 長いポーリング中にキューを見直す間隔。遅延と DB 負荷の兼ね合い。
	irClaimPollInterval = 200 * time.Millisecond
)

type claimIRCommandsRequest struct {
	ControllerID string `json:"controllerId"`
	Limit        int    `json:"limit,omitempty"`
	// WaitSeconds は命令が無いときに保留する秒数。0 なら即返す。
	WaitSeconds int `json:"waitSeconds,omitempty"`
}

// claimIRCommands は未処理の IR コマンドを中継役へ貸し出す。
// waitSeconds があるときは、命令が来るまで（または期限まで）保留してから返す。
func (h *Handler) claimIRCommands(c echo.Context) error {
	var input claimIRCommandsRequest
	if err := bindStrict(c, &input); err != nil {
		return err
	}
	input.ControllerID = strings.TrimSpace(input.ControllerID)
	if input.ControllerID == "" {
		return echo.NewHTTPError(http.StatusBadRequest, "controllerId is required")
	}
	if input.Limit == 0 {
		input.Limit = defaultClaimLimit
	}
	if input.Limit < 1 || input.Limit > maxClaimLimit {
		return echo.NewHTTPError(http.StatusBadRequest, "limit must be between 1 and 20")
	}
	if input.WaitSeconds < 0 || input.WaitSeconds > maxClaimWaitSeconds {
		return echo.NewHTTPError(http.StatusBadRequest, "waitSeconds must be between 0 and 25")
	}

	ctx := c.Request().Context()
	if input.WaitSeconds == 0 {
		items, err := h.store.ClaimIRCommands(ctx, input.ControllerID, input.Limit, irCommandLease, time.Now().UTC())
		if err != nil {
			return err
		}
		// 計測の claimedAt は、保存と claim が同じロックを取り合っても負にならない
		// よう、取得対象が確定した後（呼び出しが戻った後）の時刻を使う。
		h.logClaimedIRCommands(items, time.Now().UTC())
		return c.JSON(http.StatusOK, map[string]any{"commands": items})
	}

	// 待機の期限は、キューを見直す DB 呼び出しにも適用する。DB が遅い場合でも
	// waitSeconds を超えて保留しない。
	deadline := time.Now().Add(time.Duration(input.WaitSeconds) * time.Second)
	waitCtx, cancel := context.WithTimeout(ctx, time.Duration(input.WaitSeconds)*time.Second)
	defer cancel()
	for {
		items, err := h.store.ClaimIRCommands(waitCtx, input.ControllerID, input.Limit, irCommandLease, time.Now().UTC())
		if err != nil {
			if errors.Is(err, context.DeadlineExceeded) && ctx.Err() == nil {
				// 待機の期限切れは空の結果として返す。
				return c.JSON(http.StatusOK, map[string]any{"commands": []domain.IRCommand{}})
			}
			return err
		}
		if len(items) > 0 {
			h.logClaimedIRCommands(items, time.Now().UTC())
			return c.JSON(http.StatusOK, map[string]any{"commands": items})
		}
		remaining := time.Until(deadline)
		if remaining <= 0 || waitCtx.Err() != nil {
			return c.JSON(http.StatusOK, map[string]any{"commands": []domain.IRCommand{}})
		}
		if remaining > irClaimPollInterval {
			remaining = irClaimPollInterval
		}
		timer := time.NewTimer(remaining)
		select {
		case <-ctx.Done():
			timer.Stop()
			return ctx.Err()
		case <-waitCtx.Done():
			timer.Stop()
			return c.JSON(http.StatusOK, map[string]any{"commands": []domain.IRCommand{}})
		case <-timer.C:
		}
	}
}

// logClaimedIRCommands は遅延計測用に、検出〜保存〜claim の時刻を残す。
// claimedAt は、取得対象が確定した時刻（ストアの呼び出しが戻った後）を渡す。
// 保存と claim がコントローラー単位のロックを取り合うと、呼び出し前の時刻では
// queueWaitMs が負になり得るため。
func (h *Handler) logClaimedIRCommands(items []domain.IRCommand, claimedAt time.Time) {
	if h.logger == nil {
		return
	}
	for _, item := range items {
		attrs := []any{
			"commandId", item.ID,
			"commandType", item.Type,
			"actionId", item.ActionID,
			"attempt", item.Attempts,
			"createdAt", item.CreatedAt,
			"claimedAt", claimedAt,
			"queueWaitMs", claimedAt.Sub(item.CreatedAt).Milliseconds(),
		}
		if item.DetectedAt != nil {
			attrs = append(attrs,
				"detectedAt", *item.DetectedAt,
				"detectToQueueMs", item.CreatedAt.Sub(*item.DetectedAt).Milliseconds(),
			)
		}
		h.logger.Info("ir command claimed", attrs...)
	}
}

type completeIRCommandRequest struct {
	Attempt *int            `json:"attempt"`
	Success *bool           `json:"success"`
	Error   string          `json:"error,omitempty"`
	Result  json.RawMessage `json:"result,omitempty"`
}

type startIRCommandRequest struct {
	Attempt *int `json:"attempt"`
}

// startIRCommand は中継役が「これから送る」ことを宣言する。リース切れのとき、
// 送信前なら再配布、送信後なら結果不明として扱うための境目になる。
func (h *Handler) startIRCommand(c echo.Context) error {
	id := strings.TrimSpace(c.Param("id"))
	if id == "" {
		return echo.NewHTTPError(http.StatusBadRequest, "id is required")
	}
	var input startIRCommandRequest
	if err := bindStrict(c, &input); err != nil {
		return err
	}
	if input.Attempt == nil {
		return echo.NewHTTPError(http.StatusBadRequest, "attempt is required")
	}
	now := time.Now().UTC()
	if err := h.store.StartIRCommand(c.Request().Context(), id, *input.Attempt, now); err != nil {
		return err
	}
	if h.logger != nil {
		h.logger.Info("ir command send start",
			"commandId", id,
			"attempt", *input.Attempt,
			"startedAt", now,
		)
	}
	return c.JSON(http.StatusOK, map[string]any{"ok": true})
}

// completeIRCommand は中継役が実行結果（成功/失敗）を返す。
func (h *Handler) completeIRCommand(c echo.Context) error {
	id := strings.TrimSpace(c.Param("id"))
	if id == "" {
		return echo.NewHTTPError(http.StatusBadRequest, "id is required")
	}
	var input completeIRCommandRequest
	if err := bindStrict(c, &input); err != nil {
		return err
	}
	if input.Attempt == nil {
		return echo.NewHTTPError(http.StatusBadRequest, "attempt is required")
	}
	if input.Success == nil {
		return echo.NewHTTPError(http.StatusBadRequest, "success is required")
	}
	if len(input.Result) > 0 && !json.Valid(input.Result) {
		return echo.NewHTTPError(http.StatusBadRequest, "result must be valid JSON")
	}
	now := time.Now().UTC()
	// 計測用に実行前の行を読む。読めなくても完了処理は続ける。
	command, lookupErr := h.store.IRCommandByID(c.Request().Context(), id)
	if err := h.store.CompleteIRCommand(c.Request().Context(), id, *input.Attempt, *input.Success, strings.TrimSpace(input.Error), input.Result, now); err != nil {
		return err
	}
	h.logCompletedIRCommand(id, command, lookupErr, *input.Attempt, *input.Success, now)
	return c.JSON(http.StatusOK, map[string]any{"ok": true})
}

// logCompletedIRCommand は遅延計測用に、送信開始から結果報告を受けるまでの
// 時刻を残す。端末への送信時間そのものは home-relay 側の sendMs を使う
// （結果報告の再送・遅延がここに混ざるため）。
func (h *Handler) logCompletedIRCommand(id string, command domain.IRCommand, lookupErr error, attempt int, success bool, now time.Time) {
	if h.logger == nil {
		return
	}
	attrs := []any{
		"commandId", id,
		"attempt", attempt,
		"success", success,
		"reportedAt", now,
	}
	if lookupErr == nil {
		attrs = append(attrs, "createdAt", command.CreatedAt)
		if command.DetectedAt != nil {
			attrs = append(attrs,
				"detectedAt", *command.DetectedAt,
				"totalMs", now.Sub(*command.DetectedAt).Milliseconds(),
			)
		}
		if command.StartedAt != nil {
			attrs = append(attrs,
				"startedAt", *command.StartedAt,
				"reportDelayMs", now.Sub(*command.StartedAt).Milliseconds(),
				"dispatchMs", command.StartedAt.Sub(command.CreatedAt).Milliseconds(),
			)
		}
	}
	h.logger.Info("ir command result received", attrs...)
}

func (h *Handler) logs(c echo.Context) error {
	limit := 100
	if raw := c.QueryParam("limit"); raw != "" {
		value, err := strconv.Atoi(raw)
		if err != nil || value < 1 || value > 500 {
			return echo.NewHTTPError(http.StatusBadRequest, "limit must be between 1 and 500")
		}
		limit = value
	}
	ctx := c.Request().Context()
	before := strings.TrimSpace(c.QueryParam("before"))
	if before == "" {
		items, err := h.store.ListLogs(ctx, limit)
		if err != nil {
			return err
		}
		return c.JSON(http.StatusOK, map[string]any{"logs": items})
	}
	if len(before) > 128 {
		return echo.NewHTTPError(http.StatusBadRequest, "before must be a log id returned by this endpoint")
	}
	items, err := h.store.ListLogsBefore(ctx, limit, before)
	if errors.Is(err, store.ErrNotFound) {
		return echo.NewHTTPError(http.StatusBadRequest, "before must be a log id returned by this endpoint")
	}
	if err != nil {
		return err
	}
	return c.JSON(http.StatusOK, map[string]any{"logs": items})
}

func (h *Handler) logStream(c echo.Context) error {
	response := c.Response()
	flusher, ok := response.Writer.(http.Flusher)
	if !ok {
		return echo.NewHTTPError(http.StatusInternalServerError, "streaming is not supported")
	}

	subscription := h.logHub.Subscribe()
	defer subscription.Close()

	response.Header().Set(echo.HeaderContentType, "text/event-stream")
	response.Header().Set(echo.HeaderCacheControl, "no-cache, no-transform")
	response.Header().Set("Connection", "keep-alive")
	response.Header().Set("X-Accel-Buffering", "no")
	response.WriteHeader(http.StatusOK)
	if err := writeSSE(response, "connected", map[string]string{}); err != nil {
		return nil
	}
	flusher.Flush()

	heartbeat := time.NewTicker(20 * time.Second)
	defer heartbeat.Stop()
	for {
		select {
		case <-c.Request().Context().Done():
			return nil
		case log, ok := <-subscription.Events:
			if !ok {
				return nil
			}
			if err := writeSSE(response, "log", log); err != nil {
				return nil
			}
			flusher.Flush()
		case <-heartbeat.C:
			if _, err := response.Write([]byte(": keep-alive\n\n")); err != nil {
				return nil
			}
			flusher.Flush()
		}
	}
}

func writeSSE(writer io.Writer, event string, payload any) error {
	data, err := json.Marshal(payload)
	if err != nil {
		return err
	}
	if event == "connected" {
		if _, err := fmt.Fprintln(writer, "retry: 10000"); err != nil {
			return err
		}
	}
	_, err = fmt.Fprintf(writer, "event: %s\ndata: %s\n\n", event, data)
	return err
}

func (h *Handler) errorHandler(err error, c echo.Context) {
	if c.Response().Committed {
		return
	}
	status := http.StatusInternalServerError
	message := "internal server error"
	var httpErr *echo.HTTPError
	if errors.As(err, &httpErr) {
		status = httpErr.Code
		message = fmt.Sprint(httpErr.Message)
	} else if errors.Is(err, store.ErrNotFound) {
		status = http.StatusNotFound
		message = "resource not found"
	} else if errors.Is(err, store.ErrConflict) {
		status = http.StatusConflict
		message = "resource already exists"
	} else if errors.Is(err, service.ErrIRLearningTimeout) {
		status = http.StatusRequestTimeout
		message = err.Error()
	} else if errors.Is(err, service.ErrIRLearningNotFound) {
		status = http.StatusNotFound
		message = err.Error()
	} else if errors.Is(err, service.ErrIRLearningConflict) || errors.Is(err, service.ErrIRLearningNotCaptured) || errors.Is(err, service.ErrDuplicateAction) || errors.Is(err, executor.ErrIRBusy) {
		status = http.StatusConflict
		message = err.Error()
	} else if errors.Is(err, executor.ErrIRNotConfigured) {
		status = http.StatusServiceUnavailable
		message = err.Error()
	} else if errors.Is(err, service.ErrIRRelayOnly) {
		status = http.StatusBadRequest
		message = "赤外線は home-relay 経由で操作します（クラウドから直接は使えません）"
	} else if errors.Is(err, service.ErrInvalidAction) || errors.Is(err, service.ErrInvalidAppliance) {
		status = http.StatusBadRequest
		message = err.Error()
	} else if errors.Is(err, context.DeadlineExceeded) {
		status = http.StatusGatewayTimeout
		message = "upstream request timed out"
	} else if errors.Is(err, executor.ErrIRUnavailable) {
		status = http.StatusBadGateway
		message = err.Error()
	} else {
		var controllerErr *executor.IRControllerError
		if errors.As(err, &controllerErr) {
			switch controllerErr.StatusCode {
			case http.StatusRequestTimeout:
				status = http.StatusRequestTimeout
			case http.StatusConflict:
				status = http.StatusConflict
			default:
				status = http.StatusBadGateway
			}
			message = controllerErr.Error()
		}
	}
	if status >= 500 {
		h.logger.Error("request failed", "request_id", c.Response().Header().Get(echo.HeaderXRequestID), "method", c.Request().Method, "path", c.Path(), "error", err)
	}
	_ = c.JSON(status, map[string]string{"error": message})
}

func bindStrict(c echo.Context, target any) error {
	request := c.Request()
	if !strings.HasPrefix(request.Header.Get(echo.HeaderContentType), echo.MIMEApplicationJSON) {
		return echo.NewHTTPError(http.StatusUnsupportedMediaType, "Content-Type must be application/json")
	}
	decoder := json.NewDecoder(request.Body)
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(target); err != nil {
		return echo.NewHTTPError(http.StatusBadRequest, "invalid JSON body").SetInternal(err)
	}
	if err := decoder.Decode(&struct{}{}); !errors.Is(err, io.EOF) {
		return echo.NewHTTPError(http.StatusBadRequest, "request body must contain one JSON object")
	}
	return nil
}

func validateDetection(input domain.DetectionEvent) error {
	if strings.TrimSpace(input.EventID) == "" || len(input.EventID) > 128 {
		return errors.New("event_id is required and must be at most 128 characters")
	}
	if strings.TrimSpace(input.CameraID) == "" || strings.TrimSpace(input.MotionCode) == "" {
		return errors.New("camera_id and motion_code are required")
	}
	if input.Confidence < 0 || input.Confidence > 1 {
		return errors.New("confidence must be between 0 and 1")
	}
	if input.DetectedAt.IsZero() {
		return errors.New("detected_at is required")
	}
	return nil
}
