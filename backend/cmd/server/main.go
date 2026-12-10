package main

import (
	"context"
	"errors"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/api"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/config"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/events"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/executor"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/service"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/store"
)

const (
	// 遅いヘッダー送信で接続を占有させない。ヘッダーは小さいので 10 秒で十分。
	readHeaderTimeout = 10 * time.Second
	// keep-alive のアイドル接続を解放する。リクエスト処理中（SSE を含む）には適用されない。
	idleTimeout = 60 * time.Second
)

func main() {
	logger := slog.New(slog.NewJSONHandler(os.Stdout, nil))
	if err := run(logger); err != nil {
		logger.Error("server stopped", "error", err)
		os.Exit(1)
	}
}

// newHTTPServer はタイムアウト付きの HTTP サーバーを作る。
// WriteTimeout は設定しない。SSE（/api/logs/stream）の長時間ストリームを打ち切らないため。
func newHTTPServer(address string, handler http.Handler) *http.Server {
	return &http.Server{
		Addr:              address,
		Handler:           handler,
		ReadHeaderTimeout: readHeaderTimeout,
		IdleTimeout:       idleTimeout,
	}
}

func run(logger *slog.Logger) error {
	cfg, err := config.Load()
	if err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()

	var repository store.Store
	if cfg.DatabaseURL == "" {
		repository = store.NewMemory(store.DefaultSeed(time.Now()))
		logger.Warn("DATABASE_URL is empty; using non-persistent in-memory storage")
	} else {
		repository, err = store.NewPostgres(ctx, cfg.DatabaseURL)
		if err != nil {
			return err
		}
		logger.Info("PostgreSQL storage connected")
	}
	defer repository.Close()

	if cfg.ActionLogRetentionDays > 0 {
		logger.Info("action log retention enabled", "retention_days", cfg.ActionLogRetentionDays)
		retentionCtx, stopRetention := context.WithCancel(context.Background())
		retentionDone := make(chan struct{})
		go func() {
			defer close(retentionDone)
			runActionLogRetention(retentionCtx, repository, cfg.ActionLogRetentionDays, logger)
		}()
		// Stop and wait before repository.Close (defers run LIFO).
		defer func() {
			stopRetention()
			<-retentionDone
		}()
	}

	tuyaExecutor, err := executor.NewTuya(cfg.Tuya, logger)
	if err != nil {
		return err
	}
	irExecutor := executor.NewIR(cfg.IR, logger)
	registry := executor.NewRegistry(tuyaExecutor, irExecutor)
	logHub := events.NewLogHub()
	defer logHub.Close()
	appService := service.New(repository, registry, cfg.Cooldown, logHub, service.WithIRRelayMode(cfg.IR.RelayMode))
	e := api.NewWithAuth(repository, appService, logger, cfg.AllowedOrigins, logHub, api.AuthOptions{
		Password:       cfg.Auth.Password,
		SessionSecret:  cfg.Auth.SessionSecret,
		SessionTTL:     cfg.Auth.SessionTTL,
		InternalAPIKey: cfg.Auth.InternalAPIKey,
		RelayToken:     cfg.Auth.RelayToken,
		PreviewURL:     cfg.Auth.PreviewWSURL,
	})

	server := newHTTPServer(":"+cfg.Port, e)
	errCh := make(chan error, 1)
	go func() {
		logger.Info(
			"HTTP server started",
			"port", cfg.Port,
			"tuya_dry_run", cfg.Tuya.DryRun,
			"ir_controller_id", cfg.IR.ControllerID,
			"ir_configured", irExecutor.Configured(),
			"ir_relay_mode", cfg.IR.RelayMode,
			"auth_enabled", cfg.Auth.Password != "",
			"internal_api_key_enabled", cfg.Auth.InternalAPIKey != "",
		)
		if err := server.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
			errCh <- err
		}
	}()

	signals := make(chan os.Signal, 1)
	signal.Notify(signals, syscall.SIGINT, syscall.SIGTERM)
	select {
	case err := <-errCh:
		return err
	case <-signals:
		logHub.Close()
		// Cloud Run の猶予（既定 10 秒）より短くして、終了処理を確実に終える。
		shutdownCtx, shutdownCancel := context.WithTimeout(context.Background(), 8*time.Second)
		defer shutdownCancel()
		if err := server.Shutdown(shutdownCtx); err != nil {
			return err
		}
		// 学習中に停止した場合も、ESP32 側が学習状態のまま残らないようにする。
		appService.Close(shutdownCtx)
		return nil
	}
}
