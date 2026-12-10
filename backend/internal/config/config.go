package config

import (
	"errors"
	"fmt"
	"net/url"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"
)

var controllerIDPattern = regexp.MustCompile(`^[A-Za-z0-9_-]+$`)

type Config struct {
	Port           string
	AllowedOrigins []string
	DatabaseURL    string
	Cooldown       time.Duration
	// ActionLogRetentionDays is how long action_logs are kept. 0 disables
	// deletion and preserves all logs (the default).
	ActionLogRetentionDays int
	Tuya                   TuyaConfig
	IR                     IRConfig
	Auth                   AuthConfig
}

// AuthConfig は画面ログインと検出イベントの共有鍵の設定。
// ADMIN_PASSWORD が空なら認証は無効（ローカル開発）。本番では AUTH_REQUIRED=true にする。
type AuthConfig struct {
	Password       string
	SessionSecret  string
	SessionTTL     time.Duration
	InternalAPIKey string
	// RelayToken が空なら中継役向け API は無効。
	RelayToken string
	// PreviewWSURL は認識サービスのライブプレビュー（/preview）URL。
	// 空ならライブプレビューは無効。wss:// の URL を deploy が設定する。
	PreviewWSURL string
	Required     bool
}

type TuyaConfig struct {
	AccessID  string
	SecretKey string
	Region    string
	Debug     bool
	DryRun    bool
	DeviceIDs map[string]string
}

type IRConfig struct {
	ControllerID string
	// RelayMode が true なら、ESP32 IR の命令は常に home-relay のキューへ
	// 保存し、backend からは直接送らない。URL / 鍵は不要。
	RelayMode       bool
	BaseURL         string
	APIKey          string
	RequestTimeout  time.Duration
	LearningTimeout time.Duration
}

func Load() (Config, error) {
	dryRun, err := boolValue("TUYA_DRY_RUN", false)
	if err != nil {
		return Config{}, err
	}
	debug, err := boolValue("TUYA_DEBUG", false)
	if err != nil {
		return Config{}, err
	}
	cooldownSeconds, err := intValue("ACTION_COOLDOWN_SECONDS", 5)
	if err != nil {
		return Config{}, err
	}
	if cooldownSeconds < 0 {
		return Config{}, errors.New("ACTION_COOLDOWN_SECONDS must not be negative")
	}
	actionLogRetentionDays, err := intValue("ACTION_LOG_RETENTION_DAYS", 0)
	if err != nil {
		return Config{}, err
	}
	if actionLogRetentionDays < 0 {
		return Config{}, errors.New("ACTION_LOG_RETENTION_DAYS must not be negative")
	}
	irRequestTimeoutMS, err := intValue("IR_REQUEST_TIMEOUT_MS", 3000)
	if err != nil {
		return Config{}, err
	}
	if irRequestTimeoutMS < 100 || irRequestTimeoutMS > 30000 {
		return Config{}, errors.New("IR_REQUEST_TIMEOUT_MS must be between 100 and 30000")
	}
	irLearningTimeoutSeconds, err := intValue("IR_LEARNING_TIMEOUT_SECONDS", 30)
	if err != nil {
		return Config{}, err
	}
	if irLearningTimeoutSeconds < 5 || irLearningTimeoutSeconds > 120 {
		return Config{}, errors.New("IR_LEARNING_TIMEOUT_SECONDS must be between 5 and 120")
	}
	irRelayMode, err := boolValue("IR_RELAY_MODE", false)
	if err != nil {
		return Config{}, err
	}
	authRequired, err := boolValue("AUTH_REQUIRED", false)
	if err != nil {
		return Config{}, err
	}
	sessionTTLHours, err := intValue("SESSION_TTL_HOURS", 12)
	if err != nil {
		return Config{}, err
	}
	if sessionTTLHours < 1 || sessionTTLHours > 168 {
		return Config{}, errors.New("SESSION_TTL_HOURS must be between 1 and 168")
	}

	region := strings.ToLower(value("TUYA_REGION", "us"))
	if !oneOf(region, "jp", "us", "eu", "cn", "in") {
		return Config{}, fmt.Errorf("TUYA_REGION must be one of jp, us, eu, cn, in: %q", region)
	}

	port, err := intValue("PORT", 8080)
	if err != nil {
		return Config{}, err
	}
	if port < 1 || port > 65535 {
		return Config{}, fmt.Errorf("PORT must be between 1 and 65535: %q", strings.TrimSpace(os.Getenv("PORT")))
	}

	cfg := Config{
		Port: strconv.Itoa(port),
		// front は 127.0.0.1 でも開けるため、localhost と 127.0.0.1 の両方を既定で許可する。
		AllowedOrigins:         csvValue("ALLOWED_ORIGINS", []string{"http://localhost:5173", "http://127.0.0.1:5173"}),
		DatabaseURL:            strings.TrimSpace(os.Getenv("DATABASE_URL")),
		Cooldown:               time.Duration(cooldownSeconds) * time.Second,
		ActionLogRetentionDays: actionLogRetentionDays,
		Tuya: TuyaConfig{
			AccessID:  strings.TrimSpace(os.Getenv("TUYA_ACCESS_ID")),
			SecretKey: strings.TrimSpace(os.Getenv("TUYA_SECRET_KEY")),
			Region:    region,
			Debug:     debug,
			DryRun:    dryRun,
			DeviceIDs: map[string]string{
				"PLUG_A_ID": strings.TrimSpace(os.Getenv("PLUG_A_ID")),
				"PLUG_B_ID": strings.TrimSpace(os.Getenv("PLUG_B_ID")),
				"PLUG_C_ID": strings.TrimSpace(os.Getenv("PLUG_C_ID")),
			},
		},
		IR: IRConfig{
			ControllerID:    value("IR_CONTROLLER_ID", "main-ir"),
			RelayMode:       irRelayMode,
			BaseURL:         strings.TrimRight(strings.TrimSpace(os.Getenv("IR_CONTROLLER_URL")), "/"),
			APIKey:          strings.TrimSpace(os.Getenv("IR_CONTROLLER_API_KEY")),
			RequestTimeout:  time.Duration(irRequestTimeoutMS) * time.Millisecond,
			LearningTimeout: time.Duration(irLearningTimeoutSeconds) * time.Second,
		},
		Auth: AuthConfig{
			// パスワードは前後の空白も意味を持つため trim しない。
			Password: os.Getenv("ADMIN_PASSWORD"),
			// Secret Manager の値に付いた末尾の改行・空白を落とす（HTTP ヘッダーや
			// 署名鍵としてそのまま使うと一致しなくなるため）。
			SessionSecret:  strings.TrimSpace(os.Getenv("SESSION_SECRET")),
			SessionTTL:     time.Duration(sessionTTLHours) * time.Hour,
			InternalAPIKey: strings.TrimSpace(os.Getenv("INTERNAL_API_KEY")),
			RelayToken:     strings.TrimSpace(os.Getenv("RELAY_TOKEN")),
			PreviewWSURL:   strings.TrimSpace(os.Getenv("PREVIEW_WS_URL")),
			Required:       authRequired,
		},
	}
	if cfg.Auth.Required && cfg.Auth.Password == "" {
		return Config{}, errors.New("ADMIN_PASSWORD is required when AUTH_REQUIRED=true")
	}
	if cfg.Auth.Required && cfg.Auth.InternalAPIKey == "" {
		return Config{}, errors.New("INTERNAL_API_KEY is required when AUTH_REQUIRED=true")
	}
	if cfg.Auth.Password != "" && len(cfg.Auth.SessionSecret) < 16 {
		return Config{}, errors.New("SESSION_SECRET must be at least 16 characters when ADMIN_PASSWORD is set")
	}
	if cfg.Auth.PreviewWSURL != "" {
		parsed, err := url.Parse(cfg.Auth.PreviewWSURL)
		if err != nil || (parsed.Scheme != "ws" && parsed.Scheme != "wss") || parsed.Host == "" || parsed.User != nil {
			return Config{}, errors.New("PREVIEW_WS_URL must be an absolute ws or wss URL without user information")
		}
		if cfg.Auth.InternalAPIKey == "" {
			return Config{}, errors.New("INTERNAL_API_KEY is required when PREVIEW_WS_URL is set")
		}
		// ライブプレビューはセッション必須。認証を無効にしたまま公開すると、
		// 誰でも視聴トークンを取れてしまうため起動しない。
		if cfg.Auth.Password == "" {
			return Config{}, errors.New("ADMIN_PASSWORD is required when PREVIEW_WS_URL is set")
		}
	}

	if !cfg.Tuya.DryRun && (cfg.Tuya.AccessID == "" || cfg.Tuya.SecretKey == "") {
		return Config{}, errors.New("TUYA_ACCESS_ID and TUYA_SECRET_KEY are required unless TUYA_DRY_RUN=true")
	}
	if !controllerIDPattern.MatchString(cfg.IR.ControllerID) {
		return Config{}, errors.New("IR_CONTROLLER_ID may contain only letters, numbers, underscores, and hyphens")
	}
	if cfg.IR.RelayMode && cfg.IR.BaseURL != "" {
		return Config{}, errors.New("IR_RELAY_MODE=true cannot be combined with IR_CONTROLLER_URL")
	}
	if !cfg.IR.RelayMode && cfg.IR.BaseURL != "" {
		parsed, err := url.Parse(cfg.IR.BaseURL)
		if err != nil || (parsed.Scheme != "http" && parsed.Scheme != "https") || parsed.Host == "" || parsed.User != nil {
			return Config{}, errors.New("IR_CONTROLLER_URL must be an absolute http or https URL without user information")
		}
		if cfg.IR.APIKey == "" {
			return Config{}, errors.New("IR_CONTROLLER_API_KEY is required when IR_CONTROLLER_URL is set")
		}
	}
	return cfg, nil
}

func value(key, fallback string) string {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		return v
	}
	return fallback
}

func boolValue(key string, fallback bool) (bool, error) {
	raw := strings.TrimSpace(os.Getenv(key))
	if raw == "" {
		return fallback, nil
	}
	v, err := strconv.ParseBool(raw)
	if err != nil {
		return false, fmt.Errorf("%s must be a boolean: %w", key, err)
	}
	return v, nil
}

func intValue(key string, fallback int) (int, error) {
	raw := strings.TrimSpace(os.Getenv(key))
	if raw == "" {
		return fallback, nil
	}
	v, err := strconv.Atoi(raw)
	if err != nil {
		return 0, fmt.Errorf("%s must be an integer: %w", key, err)
	}
	return v, nil
}

func csvValue(key string, fallback []string) []string {
	raw := strings.TrimSpace(os.Getenv(key))
	if raw == "" {
		return fallback
	}
	parts := strings.Split(raw, ",")
	result := make([]string, 0, len(parts))
	for _, part := range parts {
		if v := strings.TrimSpace(part); v != "" {
			result = append(result, v)
		}
	}
	return result
}

func oneOf(value string, candidates ...string) bool {
	for _, candidate := range candidates {
		if value == candidate {
			return true
		}
	}
	return false
}
