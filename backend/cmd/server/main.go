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

func main() {
	logger := slog.New(slog.NewJSONHandler(os.Stdout, nil))
	if err := run(logger); err != nil {
		logger.Error("server stopped", "error", err)
		os.Exit(1)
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

	tuyaExecutor, err := executor.NewTuya(cfg.Tuya, logger)
	if err != nil {
		return err
	}
	irExecutor := executor.NewIR(cfg.IR, logger)
	registry := executor.NewRegistry(tuyaExecutor, irExecutor)
	logHub := events.NewLogHub()
	defer logHub.Close()
	appService := service.New(repository, registry, cfg.Cooldown, logHub)
	e := api.New(repository, appService, logger, cfg.AllowedOrigins, logHub)

	errCh := make(chan error, 1)
	go func() {
		logger.Info(
			"HTTP server started",
			"port", cfg.Port,
			"tuya_dry_run", cfg.Tuya.DryRun,
			"ir_controller_id", cfg.IR.ControllerID,
			"ir_configured", irExecutor.Configured(),
		)
		if err := e.Start(":" + cfg.Port); err != nil && !errors.Is(err, http.ErrServerClosed) {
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
		if err := e.Shutdown(shutdownCtx); err != nil {
			return err
		}
		// 学習中に停止した場合も、ESP32 側が学習状態のまま残らないようにする。
		appService.Close(shutdownCtx)
		return nil
	}
}
