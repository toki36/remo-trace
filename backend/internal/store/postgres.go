package store

import (
	"context"
	"embed"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"time"

	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/domain"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgxpool"
)

//go:embed migrations/*.sql
var migrations embed.FS

type Postgres struct {
	pool *pgxpool.Pool
}

func NewPostgres(ctx context.Context, databaseURL string) (*Postgres, error) {
	pool, err := pgxpool.New(ctx, databaseURL)
	if err != nil {
		return nil, fmt.Errorf("configure postgres: %w", err)
	}
	if err := pool.Ping(ctx); err != nil {
		pool.Close()
		return nil, fmt.Errorf("connect postgres: %w", err)
	}
	p := &Postgres{pool: pool}
	if err := p.migrate(ctx); err != nil {
		pool.Close()
		return nil, err
	}
	// 起動時にも古い重複判定の記録を片付ける。
	if _, err := p.pool.Exec(ctx,
		`DELETE FROM processed_events WHERE received_at < $1`,
		time.Now().Add(-processedEventRetention),
	); err != nil {
		pool.Close()
		return nil, fmt.Errorf("prune processed events: %w", err)
	}
	return p, nil
}

func (p *Postgres) migrate(ctx context.Context) error {
	if _, err := p.pool.Exec(ctx, `
		CREATE TABLE IF NOT EXISTS schema_migrations (
			version text PRIMARY KEY,
			applied_at timestamptz NOT NULL DEFAULT now()
		)`); err != nil {
		return fmt.Errorf("create schema migrations table: %w", err)
	}
	entries, err := fs.ReadDir(migrations, "migrations")
	if err != nil {
		return fmt.Errorf("read migrations: %w", err)
	}
	for _, entry := range entries {
		if entry.IsDir() {
			continue
		}
		tx, err := p.pool.Begin(ctx)
		if err != nil {
			return fmt.Errorf("begin migration %s: %w", entry.Name(), err)
		}
		if _, err := tx.Exec(ctx, `LOCK TABLE schema_migrations IN EXCLUSIVE MODE`); err != nil {
			_ = tx.Rollback(ctx)
			return fmt.Errorf("lock migrations for %s: %w", entry.Name(), err)
		}
		var applied bool
		if err := tx.QueryRow(ctx, `SELECT EXISTS (SELECT 1 FROM schema_migrations WHERE version = $1)`, entry.Name()).Scan(&applied); err != nil {
			_ = tx.Rollback(ctx)
			return fmt.Errorf("check migration %s: %w", entry.Name(), err)
		}
		if applied {
			if err := tx.Commit(ctx); err != nil {
				return fmt.Errorf("finish migration check %s: %w", entry.Name(), err)
			}
			continue
		}
		body, err := migrations.ReadFile("migrations/" + entry.Name())
		if err != nil {
			_ = tx.Rollback(ctx)
			return fmt.Errorf("read migration %s: %w", entry.Name(), err)
		}
		if _, err := tx.Exec(ctx, string(body)); err != nil {
			_ = tx.Rollback(ctx)
			return fmt.Errorf("apply migration %s: %w", entry.Name(), err)
		}
		if _, err := tx.Exec(ctx, `INSERT INTO schema_migrations (version) VALUES ($1)`, entry.Name()); err != nil {
			_ = tx.Rollback(ctx)
			return fmt.Errorf("record migration %s: %w", entry.Name(), err)
		}
		if err := tx.Commit(ctx); err != nil {
			return fmt.Errorf("commit migration %s: %w", entry.Name(), err)
		}
	}
	return nil
}

func (p *Postgres) Health(ctx context.Context) error { return p.pool.Ping(ctx) }
func (p *Postgres) Close()                           { p.pool.Close() }

func (p *Postgres) ListCameras(ctx context.Context) ([]domain.Camera, error) {
	rows, err := p.pool.Query(ctx, `SELECT id, name, stream_url, location, is_enabled, created_at FROM cameras ORDER BY created_at, id`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	items := []domain.Camera{}
	for rows.Next() {
		var item domain.Camera
		if err := rows.Scan(&item.ID, &item.Name, &item.StreamURL, &item.Location, &item.IsEnabled, &item.CreatedAt); err != nil {
			return nil, err
		}
		items = append(items, item)
	}
	return items, rows.Err()
}

func (p *Postgres) ListMotions(ctx context.Context) ([]domain.Motion, error) {
	rows, err := p.pool.Query(ctx, `SELECT id, code, name, description, is_enabled FROM motions ORDER BY id`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	items := []domain.Motion{}
	for rows.Next() {
		var item domain.Motion
		if err := rows.Scan(&item.ID, &item.Code, &item.Name, &item.Description, &item.IsEnabled); err != nil {
			return nil, err
		}
		items = append(items, item)
	}
	return items, rows.Err()
}

func (p *Postgres) UpdateMotionEnabled(ctx context.Context, id string, isEnabled bool) (domain.Motion, error) {
	var item domain.Motion
	err := p.pool.QueryRow(ctx, `
		UPDATE motions SET is_enabled = $2
		WHERE id = $1
		RETURNING id, code, name, description, is_enabled`,
		id, isEnabled).Scan(&item.ID, &item.Code, &item.Name, &item.Description, &item.IsEnabled)
	if errors.Is(err, pgx.ErrNoRows) {
		return domain.Motion{}, ErrNotFound
	}
	if err != nil {
		return domain.Motion{}, mapPostgresError(err)
	}
	return item, nil
}

func (p *Postgres) ListAppliances(ctx context.Context) ([]domain.Appliance, error) {
	rows, err := p.pool.Query(ctx, `SELECT id, name, category, control_provider, controller_id, created_at FROM appliances ORDER BY created_at, id`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	items := []domain.Appliance{}
	for rows.Next() {
		var item domain.Appliance
		if err := rows.Scan(&item.ID, &item.Name, &item.Category, &item.ControlProvider, &item.ControllerID, &item.CreatedAt); err != nil {
			return nil, err
		}
		items = append(items, item)
	}
	return items, rows.Err()
}

func (p *Postgres) ListActions(ctx context.Context, applianceID string) ([]domain.Action, error) {
	query := `SELECT id, appliance_id, name, provider_type, params FROM appliance_actions`
	args := []any{}
	if applianceID != "" {
		query += ` WHERE appliance_id = $1`
		args = append(args, applianceID)
	}
	query += ` ORDER BY id`
	rows, err := p.pool.Query(ctx, query, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	items := []domain.Action{}
	for rows.Next() {
		var item domain.Action
		if err := rows.Scan(&item.ID, &item.ApplianceID, &item.Name, &item.ProviderType, &item.Params); err != nil {
			return nil, err
		}
		items = append(items, item)
	}
	return items, rows.Err()
}

func (p *Postgres) ListBindings(ctx context.Context) ([]domain.MotionBinding, error) {
	rows, err := p.pool.Query(ctx, `SELECT id, COALESCE(camera_id, ''), motion_id, action_id, is_enabled, created_at FROM motion_bindings ORDER BY created_at, id`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	items := []domain.MotionBinding{}
	for rows.Next() {
		var item domain.MotionBinding
		if err := rows.Scan(&item.ID, &item.CameraID, &item.MotionID, &item.ActionID, &item.IsEnabled, &item.CreatedAt); err != nil {
			return nil, err
		}
		items = append(items, item)
	}
	return items, rows.Err()
}

const selectLogs = `
		SELECT id, event_id, camera_id, camera_name, motion_code, motion_name,
		       COALESCE(action_id, ''), action_name, status, error_message, detected_at
		FROM action_logs`

func (p *Postgres) ListLogs(ctx context.Context, limit int) ([]domain.ActionLog, error) {
	return p.queryLogs(ctx, selectLogs+` ORDER BY created_at DESC, id DESC LIMIT $1`, limit)
}

// ListLogsBefore uses the (created_at, id) key of the cursor row so that pages
// stay consistent when new logs are appended while the client is paging.
func (p *Postgres) ListLogsBefore(ctx context.Context, limit int, before string) ([]domain.ActionLog, error) {
	var createdAt time.Time
	err := p.pool.QueryRow(ctx, `SELECT created_at FROM action_logs WHERE id = $1`, before).Scan(&createdAt)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, ErrNotFound
	}
	if err != nil {
		return nil, err
	}
	return p.queryLogs(ctx,
		selectLogs+` WHERE (created_at, id) < ($1, $2) ORDER BY created_at DESC, id DESC LIMIT $3`,
		createdAt, before, limit)
}

func (p *Postgres) queryLogs(ctx context.Context, query string, args ...any) ([]domain.ActionLog, error) {
	rows, err := p.pool.Query(ctx, query, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	items := []domain.ActionLog{}
	for rows.Next() {
		var item domain.ActionLog
		if err := rows.Scan(&item.ID, &item.EventID, &item.CameraID, &item.CameraName, &item.MotionCode, &item.MotionName, &item.ActionID, &item.ActionName, &item.Status, &item.ErrorMessage, &item.DetectedAt); err != nil {
			return nil, err
		}
		items = append(items, item)
	}
	return items, rows.Err()
}

func (p *Postgres) EnqueueIRCommand(ctx context.Context, input domain.IRCommand) (domain.IRCommand, error) {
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
	tx, err := p.pool.Begin(ctx)
	if err != nil {
		return domain.IRCommand{}, err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	// 最新優先: 同じ controller の未送信の send は、この新しい命令で置き換える。
	// 連続操作で古い指示が順に送られるのを防ぐ。送信を始めた IN_PROGRESS は
	// 取り消さない（実際に送信中の1件は完了させる）。学習命令は順序を守るため
	// 対象外にする。
	if input.Type == domain.IRCommandSend && input.Status == domain.IRCommandPending {
		// 同じ controller への保存を直列化する。UPDATE と INSERT の間に別の保存が
		// 割り込むと、両方が PENDING のまま残り、古い命令が配信され得る。
		if _, err := tx.Exec(ctx, `SELECT pg_advisory_xact_lock(hashtext($1)::bigint)`, input.ControllerID); err != nil {
			return domain.IRCommand{}, mapPostgresError(err)
		}
		// 保存時刻はロックを取ってから決める。並行保存でも保存順と時系列が一致し、
		// どれが「最新」かがぶれない。
		now = time.Now().UTC()
	}
	if input.CreatedAt.IsZero() {
		input.CreatedAt = now
	}
	input.UpdatedAt = input.CreatedAt
	if input.Type == domain.IRCommandSend && input.Status == domain.IRCommandPending {
		if _, err := tx.Exec(ctx, `
			UPDATE ir_commands
			SET status = 'DONE', error = $2, updated_at = $3
			WHERE controller_id = $1
			  AND type = 'send'
			  AND status = 'PENDING'`,
			input.ControllerID, irSupersededMessage, now); err != nil {
			return domain.IRCommand{}, mapPostgresError(err)
		}
	}
	if _, err := tx.Exec(ctx, `
		INSERT INTO ir_commands (id, type, controller_id, action_id, action_name, params, detected_at, result, status, attempts, lease_expires_at, error, created_at, updated_at)
		VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)`,
		input.ID, input.Type, input.ControllerID, input.ActionID, input.ActionName, input.Params,
		input.DetectedAt, input.Result, input.Status, input.Attempts, input.LeaseExpiresAt, input.Error, input.CreatedAt, input.UpdatedAt); err != nil {
		return domain.IRCommand{}, mapPostgresError(err)
	}
	if err := tx.Commit(ctx); err != nil {
		return domain.IRCommand{}, err
	}
	return input, nil
}

func (p *Postgres) ClaimIRCommands(ctx context.Context, controllerID string, limit int, lease time.Duration, now time.Time) ([]domain.IRCommand, error) {
	if limit <= 0 {
		limit = 1
	}
	tx, err := p.pool.Begin(ctx)
	if err != nil {
		return nil, err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	// 保存側（EnqueueIRCommand）と同じロックを取る。リース回復・置き換え・取得の
	// 間に新しい命令の保存が割り込むと、期限切れで戻した古い命令と新しい命令が
	// 同じ claim で返り、古い命令も送られてしまう。
	if _, err := tx.Exec(ctx, `SELECT pg_advisory_xact_lock(hashtext($1)::bigint)`, controllerID); err != nil {
		return nil, err
	}
	// Expired before the relay announced the send: not sent, so queue it again.
	if _, err := tx.Exec(ctx, `
		UPDATE ir_commands
		SET status = 'PENDING', lease_expires_at = NULL, updated_at = $2
		WHERE controller_id = $1
		  AND status = 'IN_PROGRESS'
		  AND started_at IS NULL
		  AND (lease_expires_at IS NULL OR lease_expires_at <= $2)`, controllerID, now); err != nil {
		return nil, err
	}
	// Expired after the relay announced the send: it may have reached the
	// controller, so close it as unknown instead of dispatching again.
	if _, err := tx.Exec(ctx, `
		UPDATE ir_commands
		SET status = 'DONE',
		    error = 'relay lease expired after sending; send result unknown',
		    updated_at = $2
		WHERE controller_id = $1
		  AND status = 'IN_PROGRESS'
		  AND started_at IS NOT NULL
		  AND (lease_expires_at IS NULL OR lease_expires_at <= $2)`, controllerID, now); err != nil {
		return nil, err
	}
	// 最新優先: 新しい send がある未送信の send は、もう送らない。リースが切れて
	// 戻ってきた古い命令も、新しい指示に置き換えられたものとして閉じる。
	// 送信開始済みの処理、後続がない場合のリース回復、学習命令は従来どおり。
	if _, err := tx.Exec(ctx, `
		UPDATE ir_commands
		SET status = 'DONE', error = $2, updated_at = $3
		WHERE controller_id = $1
		  AND type = 'send'
		  AND status = 'PENDING'
		  AND EXISTS (
		    SELECT 1 FROM ir_commands newer
		    WHERE newer.controller_id = $1
		      AND newer.type = 'send'
		      AND newer.error IS DISTINCT FROM $4
		      AND (newer.created_at > ir_commands.created_at
		        OR (newer.created_at = ir_commands.created_at AND newer.id > ir_commands.id))
		  )`, controllerID, irSupersededMessage, now, irSupersededMessage); err != nil {
		return nil, err
	}
	rows, err := tx.Query(ctx, `
		UPDATE ir_commands
		SET status = 'IN_PROGRESS',
		    attempts = attempts + 1,
		    lease_expires_at = $2,
		    updated_at = $3
		WHERE id IN (
			SELECT pending.id FROM ir_commands pending
			WHERE pending.controller_id = $1
			  AND pending.status = 'PENDING'
			  -- 学習停止は、同じセッションの学習開始が実行完了するまで配信しない。
			  -- 停止が先に消費されると、後から開始されて端末が学習のまま残り得る。
			  AND NOT (
			    pending.type = 'learn_stop'
			    AND EXISTS (
			      SELECT 1 FROM ir_commands start
			      WHERE start.id = pending.action_id
			        AND start.type = 'learn_start'
			        AND start.status <> 'DONE'
			    )
			  )
			ORDER BY pending.created_at, pending.id
			LIMIT $4
			FOR UPDATE SKIP LOCKED
		)
		RETURNING id, type, controller_id, action_id, action_name, params, detected_at, result, status, attempts, lease_expires_at, started_at, error, created_at, updated_at`,
		controllerID, now.Add(lease), now, limit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	items := []domain.IRCommand{}
	for rows.Next() {
		var item domain.IRCommand
		if err := rows.Scan(&item.ID, &item.Type, &item.ControllerID, &item.ActionID, &item.ActionName,
			&item.Params, &item.DetectedAt, &item.Result, &item.Status, &item.Attempts, &item.LeaseExpiresAt, &item.StartedAt,
			&item.Error, &item.CreatedAt, &item.UpdatedAt); err != nil {
			return nil, err
		}
		items = append(items, item)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	if err := tx.Commit(ctx); err != nil {
		return nil, err
	}
	return items, nil
}

func (p *Postgres) StartIRCommand(ctx context.Context, id string, attempt int, now time.Time) error {
	tag, err := p.pool.Exec(ctx, `
		UPDATE ir_commands SET started_at = COALESCE(started_at, $3), updated_at = $3
		WHERE id = $1 AND status = 'IN_PROGRESS' AND attempts = $2`,
		id, attempt, now)
	if err != nil {
		return mapPostgresError(err)
	}
	if tag.RowsAffected() > 0 {
		return nil
	}
	var status domain.IRCommandStatus
	err = p.pool.QueryRow(ctx, `SELECT status FROM ir_commands WHERE id = $1`, id).Scan(&status)
	if errors.Is(err, pgx.ErrNoRows) {
		return ErrNotFound
	}
	if err != nil {
		return err
	}
	return ErrConflict
}

func (p *Postgres) CompleteIRCommand(ctx context.Context, id string, attempt int, success bool, errorMessage string, result json.RawMessage, now time.Time) error {
	message := ""
	if !success {
		message = errorMessage
	}
	tag, err := p.pool.Exec(ctx, `
		UPDATE ir_commands SET status = 'DONE', error = $3, result = $4, updated_at = $5
		WHERE id = $1 AND status = 'IN_PROGRESS' AND attempts = $2`,
		id, attempt, message, result, now)
	if err != nil {
		return mapPostgresError(err)
	}
	if tag.RowsAffected() > 0 {
		return nil
	}
	var status domain.IRCommandStatus
	err = p.pool.QueryRow(ctx, `SELECT status FROM ir_commands WHERE id = $1`, id).Scan(&status)
	if errors.Is(err, pgx.ErrNoRows) {
		return ErrNotFound
	}
	if err != nil {
		return err
	}
	return ErrConflict
}

func (p *Postgres) IRCommandByID(ctx context.Context, id string) (domain.IRCommand, error) {
	var item domain.IRCommand
	err := p.pool.QueryRow(ctx, `
		SELECT id, type, controller_id, action_id, action_name, params, detected_at, result,
		       status, attempts, lease_expires_at, started_at, error, created_at, updated_at
		FROM ir_commands WHERE id = $1`, id).Scan(
		&item.ID, &item.Type, &item.ControllerID, &item.ActionID, &item.ActionName,
		&item.Params, &item.DetectedAt, &item.Result, &item.Status, &item.Attempts, &item.LeaseExpiresAt,
		&item.StartedAt, &item.Error, &item.CreatedAt, &item.UpdatedAt)
	if errors.Is(err, pgx.ErrNoRows) {
		return domain.IRCommand{}, ErrNotFound
	}
	if err != nil {
		return domain.IRCommand{}, err
	}
	return item, nil
}

func (p *Postgres) CreateAppliance(ctx context.Context, input domain.CreateApplianceInput) (domain.Appliance, error) {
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
	_, err = p.pool.Exec(ctx, `
		INSERT INTO appliances (id, name, category, control_provider, controller_id, created_at)
		VALUES ($1, $2, $3, $4, $5, $6)`,
		item.ID, item.Name, item.Category, item.ControlProvider, item.ControllerID, item.CreatedAt)
	return item, mapPostgresError(err)
}

func (p *Postgres) CreateAction(ctx context.Context, input domain.CreateActionInput) (domain.Action, error) {
	id, err := domain.NewID("action")
	if err != nil {
		return domain.Action{}, err
	}
	item := domain.Action{ID: id, ApplianceID: input.ApplianceID, Name: input.Name, ProviderType: input.ProviderType, Params: input.Params}
	_, err = p.pool.Exec(ctx, `INSERT INTO appliance_actions (id, appliance_id, name, provider_type, params) VALUES ($1, $2, $3, $4, $5)`, item.ID, item.ApplianceID, item.Name, item.ProviderType, item.Params)
	return item, mapPostgresError(err)
}

func (p *Postgres) CreateBinding(ctx context.Context, input domain.CreateBindingInput) (domain.MotionBinding, error) {
	id, err := domain.NewID("binding")
	if err != nil {
		return domain.MotionBinding{}, err
	}
	item := domain.MotionBinding{ID: id, CameraID: input.CameraID, MotionID: input.MotionID, ActionID: input.ActionID, IsEnabled: true, CreatedAt: time.Now().UTC()}
	err = p.pool.QueryRow(ctx, `
		INSERT INTO motion_bindings (id, camera_id, motion_id, action_id, is_enabled, created_at)
		VALUES ($1, NULLIF($2, ''), $3, $4, true, $5)
		ON CONFLICT (motion_id) DO UPDATE
		SET camera_id = EXCLUDED.camera_id, action_id = EXCLUDED.action_id, is_enabled = true, last_executed_at = NULL
		RETURNING id, COALESCE(camera_id, ''), created_at`, item.ID, item.CameraID, item.MotionID, item.ActionID, item.CreatedAt).Scan(&item.ID, &item.CameraID, &item.CreatedAt)
	return item, mapPostgresError(err)
}

func (p *Postgres) UpdateBinding(ctx context.Context, id string, isEnabled bool) (domain.MotionBinding, error) {
	var item domain.MotionBinding
	err := p.pool.QueryRow(ctx, `
		UPDATE motion_bindings SET is_enabled = $2
		WHERE id = $1
		RETURNING id, COALESCE(camera_id, ''), motion_id, action_id, is_enabled, created_at`,
		id, isEnabled).Scan(
		&item.ID, &item.CameraID, &item.MotionID, &item.ActionID, &item.IsEnabled, &item.CreatedAt,
	)
	if errors.Is(err, pgx.ErrNoRows) {
		return domain.MotionBinding{}, ErrNotFound
	}
	if err != nil {
		return domain.MotionBinding{}, mapPostgresError(err)
	}
	return item, nil
}

func (p *Postgres) DeleteAction(ctx context.Context, id string) error {
	tag, err := p.pool.Exec(ctx, `DELETE FROM appliance_actions WHERE id = $1`, id)
	if err != nil {
		return mapPostgresError(err)
	}
	if tag.RowsAffected() == 0 {
		return ErrNotFound
	}
	return nil
}

func (p *Postgres) DeleteBinding(ctx context.Context, id string) error {
	tag, err := p.pool.Exec(ctx, `DELETE FROM motion_bindings WHERE id = $1`, id)
	if err != nil {
		return mapPostgresError(err)
	}
	if tag.RowsAffected() == 0 {
		return ErrNotFound
	}
	return nil
}

func (p *Postgres) ActionByID(ctx context.Context, id string) (domain.Action, error) {
	var item domain.Action
	err := p.pool.QueryRow(ctx, `SELECT id, appliance_id, name, provider_type, params FROM appliance_actions WHERE id = $1`, id).Scan(&item.ID, &item.ApplianceID, &item.Name, &item.ProviderType, &item.Params)
	if errors.Is(err, pgx.ErrNoRows) {
		return domain.Action{}, ErrNotFound
	}
	return item, err
}

func (p *Postgres) ApplianceByID(ctx context.Context, id string) (domain.Appliance, error) {
	var item domain.Appliance
	err := p.pool.QueryRow(ctx, `
		SELECT id, name, category, control_provider, controller_id, created_at
		FROM appliances WHERE id = $1`, id).Scan(
		&item.ID, &item.Name, &item.Category, &item.ControlProvider, &item.ControllerID, &item.CreatedAt,
	)
	if errors.Is(err, pgx.ErrNoRows) {
		return domain.Appliance{}, ErrNotFound
	}
	return item, err
}

func (p *Postgres) ClaimDetection(ctx context.Context, event domain.DetectionEvent, cooldown time.Duration, now time.Time) (domain.DetectionClaim, error) {
	tx, err := p.pool.BeginTx(ctx, pgx.TxOptions{IsoLevel: pgx.ReadCommitted})
	if err != nil {
		return domain.DetectionClaim{}, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	// 24時間より古い記録は再送の判定に不要なので、claim のたびに削除する。
	if _, err := tx.Exec(ctx, `DELETE FROM processed_events WHERE received_at < $1`, now.Add(-processedEventRetention)); err != nil {
		return domain.DetectionClaim{}, err
	}
	tag, err := tx.Exec(ctx, `INSERT INTO processed_events (event_id, received_at) VALUES ($1, $2) ON CONFLICT DO NOTHING`, event.EventID, now)
	if err != nil {
		return domain.DetectionClaim{}, err
	}
	if tag.RowsAffected() == 0 {
		return domain.DetectionClaim{Duplicate: true}, tx.Commit(ctx)
	}

	var cameraName string
	var enabled bool
	if err := tx.QueryRow(ctx, `SELECT name, is_enabled FROM cameras WHERE id = $1`, event.CameraID).Scan(&cameraName, &enabled); err != nil || !enabled {
		if err != nil && !errors.Is(err, pgx.ErrNoRows) {
			return domain.DetectionClaim{}, err
		}
		return p.commitRejected(ctx, tx, event, "camera is not registered or enabled")
	}
	var motionID, motionName string
	if err := tx.QueryRow(ctx, `SELECT id, name FROM motions WHERE code = $1`, event.MotionCode).Scan(&motionID, &motionName); err != nil {
		if !errors.Is(err, pgx.ErrNoRows) {
			return domain.DetectionClaim{}, err
		}
		return p.commitRejected(ctx, tx, event, "motion is not registered")
	}

	var bindingID string
	var lastExecutedAt *time.Time
	var action domain.Action
	err = tx.QueryRow(ctx, `
		SELECT b.id, b.last_executed_at, a.id, a.appliance_id, a.name, a.provider_type, a.params
		FROM motion_bindings b
		JOIN appliance_actions a ON a.id = b.action_id
		WHERE b.motion_id = $1 AND b.is_enabled = true
		FOR UPDATE OF b`, motionID).Scan(
		&bindingID, &lastExecutedAt, &action.ID, &action.ApplianceID, &action.Name, &action.ProviderType, &action.Params,
	)
	if err != nil {
		if !errors.Is(err, pgx.ErrNoRows) {
			return domain.DetectionClaim{}, err
		}
		input := domain.ActionLog{EventID: event.EventID, CameraID: event.CameraID, CameraName: cameraName, MotionCode: event.MotionCode, MotionName: motionName, Status: domain.LogFailed, ErrorMessage: "motion binding was not found", DetectedAt: event.DetectedAt}
		log, err := appendLogTx(ctx, tx, input)
		if err != nil {
			return domain.DetectionClaim{}, err
		}
		return domain.DetectionClaim{Log: &log}, tx.Commit(ctx)
	}

	baseLog := domain.ActionLog{EventID: event.EventID, CameraID: event.CameraID, CameraName: cameraName, MotionCode: event.MotionCode, MotionName: motionName, ActionID: action.ID, ActionName: action.Name, DetectedAt: event.DetectedAt}
	if lastExecutedAt != nil && now.Before(lastExecutedAt.Add(cooldown)) {
		baseLog.Status = domain.LogCoolingDown
		log, err := appendLogTx(ctx, tx, baseLog)
		if err != nil {
			return domain.DetectionClaim{}, err
		}
		return domain.DetectionClaim{Log: &log}, tx.Commit(ctx)
	}
	if _, err := tx.Exec(ctx, `UPDATE motion_bindings SET last_executed_at = $2 WHERE id = $1`, bindingID, now); err != nil {
		return domain.DetectionClaim{}, err
	}
	if err := tx.Commit(ctx); err != nil {
		return domain.DetectionClaim{}, err
	}
	return domain.DetectionClaim{Action: &action, Log: &baseLog}, nil
}

func (p *Postgres) commitRejected(ctx context.Context, tx pgx.Tx, event domain.DetectionEvent, message string) (domain.DetectionClaim, error) {
	input := domain.ActionLog{EventID: event.EventID, CameraID: event.CameraID, MotionCode: event.MotionCode, Status: domain.LogFailed, ErrorMessage: message, DetectedAt: event.DetectedAt}
	log, err := appendLogTx(ctx, tx, input)
	if err != nil {
		return domain.DetectionClaim{}, err
	}
	return domain.DetectionClaim{Log: &log}, tx.Commit(ctx)
}

func (p *Postgres) AppendLog(ctx context.Context, input domain.ActionLog) (domain.ActionLog, error) {
	return appendLogTx(ctx, p.pool, input)
}

// DeleteLogsBefore deletes at most limit rows older than cutoff. The inner
// SELECT uses action_logs_created_at_idx and the batch keeps a single DELETE
// from holding a long lock on a large table.
func (p *Postgres) DeleteLogsBefore(ctx context.Context, cutoff time.Time, limit int) (int64, error) {
	if limit <= 0 {
		return 0, nil
	}
	tag, err := p.pool.Exec(ctx, `
		DELETE FROM action_logs
		WHERE id IN (
			SELECT id FROM action_logs
			WHERE created_at < $1
			ORDER BY created_at
			LIMIT $2
		)`, cutoff, limit)
	if err != nil {
		return 0, err
	}
	return tag.RowsAffected(), nil
}

type queryExecer interface {
	QueryRow(context.Context, string, ...any) pgx.Row
}

func appendLogTx(ctx context.Context, db queryExecer, input domain.ActionLog) (domain.ActionLog, error) {
	id, err := domain.NewID("log")
	if err != nil {
		return domain.ActionLog{}, err
	}
	input.ID = id
	err = db.QueryRow(ctx, `
		INSERT INTO action_logs (id, event_id, camera_id, camera_name, motion_code, motion_name, action_id, action_name, status, error_message, detected_at)
		VALUES ($1, $2, $3, $4, $5, $6, NULLIF($7, ''), $8, $9, $10, $11)
		RETURNING id`, input.ID, input.EventID, input.CameraID, input.CameraName, input.MotionCode, input.MotionName, input.ActionID, input.ActionName, input.Status, input.ErrorMessage, input.DetectedAt).Scan(&input.ID)
	return input, err
}

func mapPostgresError(err error) error {
	if err == nil {
		return nil
	}
	var pgErr *pgconn.PgError
	if errors.As(err, &pgErr) {
		switch pgErr.Code {
		case "23503":
			return fmt.Errorf("referenced resource: %w", ErrNotFound)
		case "23505":
			return ErrConflict
		}
	}
	return err
}
