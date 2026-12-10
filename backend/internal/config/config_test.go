package config

import (
	"strings"
	"testing"
	"time"
)

func TestLoadDryRunDefaults(t *testing.T) {
	clearEnvironment(t)
	t.Setenv("TUYA_DRY_RUN", "true")

	cfg, err := Load()
	if err != nil {
		t.Fatalf("Load() error = %v", err)
	}
	if cfg.Port != "8080" || cfg.Tuya.Region != "us" {
		t.Fatalf("unexpected defaults: %+v", cfg)
	}
	if cfg.Cooldown != 5*time.Second {
		t.Fatalf("Cooldown = %v, want 5s", cfg.Cooldown)
	}
	if cfg.ActionLogRetentionDays != 0 {
		t.Fatalf("ActionLogRetentionDays = %d, want 0 (disabled)", cfg.ActionLogRetentionDays)
	}
	if cfg.IR.ControllerID != "main-ir" || cfg.IR.RequestTimeout != 3*time.Second || cfg.IR.LearningTimeout != 30*time.Second {
		t.Fatalf("unexpected IR defaults: %+v", cfg.IR)
	}
	if cfg.IR.RelayMode {
		t.Fatal("IR_RELAY_MODE should default to false")
	}
}

func TestLoadRequiresTuyaCredentialsOutsideDryRun(t *testing.T) {
	clearEnvironment(t)

	_, err := Load()
	if err == nil || !strings.Contains(err.Error(), "TUYA_ACCESS_ID") {
		t.Fatalf("Load() error = %v, want missing credentials", err)
	}
}

func TestLoadRejectsUnknownRegion(t *testing.T) {
	clearEnvironment(t)
	t.Setenv("TUYA_DRY_RUN", "true")
	t.Setenv("TUYA_REGION", "moon")

	_, err := Load()
	if err == nil || !strings.Contains(err.Error(), "TUYA_REGION") {
		t.Fatalf("Load() error = %v, want region error", err)
	}
}

func TestLoadIRControllerConfiguration(t *testing.T) {
	clearEnvironment(t)
	t.Setenv("TUYA_DRY_RUN", "true")
	t.Setenv("IR_CONTROLLER_ID", "living-room-ir")
	t.Setenv("IR_CONTROLLER_URL", "http://192.168.1.50/")
	t.Setenv("IR_CONTROLLER_API_KEY", "secret")
	t.Setenv("IR_REQUEST_TIMEOUT_MS", "1500")
	t.Setenv("IR_LEARNING_TIMEOUT_SECONDS", "45")

	cfg, err := Load()
	if err != nil {
		t.Fatalf("Load() error = %v", err)
	}
	if cfg.IR.ControllerID != "living-room-ir" || cfg.IR.BaseURL != "http://192.168.1.50" {
		t.Fatalf("unexpected IR configuration: %+v", cfg.IR)
	}
	if cfg.IR.RequestTimeout != 1500*time.Millisecond || cfg.IR.LearningTimeout != 45*time.Second {
		t.Fatalf("unexpected IR timeouts: %+v", cfg.IR)
	}
}

func TestLoadIRRelayModeAllowsNoController(t *testing.T) {
	clearEnvironment(t)
	t.Setenv("TUYA_DRY_RUN", "true")
	t.Setenv("IR_RELAY_MODE", "true")

	cfg, err := Load()
	if err != nil {
		t.Fatalf("Load() error = %v", err)
	}
	if !cfg.IR.RelayMode || cfg.IR.BaseURL != "" || cfg.IR.APIKey != "" {
		t.Fatalf("unexpected relay configuration: %+v", cfg.IR)
	}
}

func TestLoadRejectsIRRelayModeWithURL(t *testing.T) {
	clearEnvironment(t)
	t.Setenv("TUYA_DRY_RUN", "true")
	t.Setenv("IR_RELAY_MODE", "true")
	t.Setenv("IR_CONTROLLER_URL", "http://192.168.1.50")
	t.Setenv("IR_CONTROLLER_API_KEY", "secret")

	_, err := Load()
	if err == nil || !strings.Contains(err.Error(), "IR_RELAY_MODE") {
		t.Fatalf("Load() error = %v, want relay/url conflict", err)
	}
}

func TestLoadRequiresIRAPIKeyWhenURLIsSet(t *testing.T) {
	clearEnvironment(t)
	t.Setenv("TUYA_DRY_RUN", "true")
	t.Setenv("IR_CONTROLLER_URL", "http://192.168.1.50")

	_, err := Load()
	if err == nil || !strings.Contains(err.Error(), "IR_CONTROLLER_API_KEY") {
		t.Fatalf("Load() error = %v, want missing API key error", err)
	}
}

func clearEnvironment(t *testing.T) {
	t.Helper()
	for _, key := range []string{
		"PORT", "ALLOWED_ORIGINS", "DATABASE_URL", "ACTION_COOLDOWN_SECONDS",
		"TUYA_ACCESS_ID", "TUYA_SECRET_KEY", "TUYA_REGION", "TUYA_DEBUG", "TUYA_DRY_RUN",
		"PLUG_A_ID", "PLUG_B_ID", "PLUG_C_ID",
		"IR_CONTROLLER_ID", "IR_CONTROLLER_URL", "IR_CONTROLLER_API_KEY",
		"IR_RELAY_MODE", "IR_REQUEST_TIMEOUT_MS", "IR_LEARNING_TIMEOUT_SECONDS",
	} {
		t.Setenv(key, "")
	}
}

func TestLoadAcceptsPORT(t *testing.T) {
	cases := []struct {
		name string
		raw  string
		want string
	}{
		{name: "empty uses default", raw: "", want: "8080"},
		{name: "custom value", raw: "9090", want: "9090"},
		{name: "lower bound", raw: "1", want: "1"},
		{name: "upper bound", raw: "65535", want: "65535"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			clearEnvironment(t)
			t.Setenv("TUYA_DRY_RUN", "true")
			t.Setenv("PORT", tc.raw)

			cfg, err := Load()
			if err != nil {
				t.Fatalf("Load() error = %v", err)
			}
			if cfg.Port != tc.want {
				t.Fatalf("Port = %q, want %q", cfg.Port, tc.want)
			}
		})
	}
}

func TestLoadRejectsInvalidPORT(t *testing.T) {
	for _, raw := range []string{"abc", "0", "65536", "8080x"} {
		t.Run(raw, func(t *testing.T) {
			clearEnvironment(t)
			t.Setenv("TUYA_DRY_RUN", "true")
			t.Setenv("PORT", raw)

			_, err := Load()
			if err == nil || !strings.Contains(err.Error(), "PORT") {
				t.Fatalf("Load() error = %v, want PORT error", err)
			}
		})
	}
}

func TestLoadAllowsLocalhostAndLoopbackOriginsByDefault(t *testing.T) {
	clearEnvironment(t)
	t.Setenv("TUYA_DRY_RUN", "true")

	cfg, err := Load()
	if err != nil {
		t.Fatalf("Load() error = %v", err)
	}
	want := []string{"http://localhost:5173", "http://127.0.0.1:5173"}
	if len(cfg.AllowedOrigins) != len(want) {
		t.Fatalf("AllowedOrigins = %v, want %v", cfg.AllowedOrigins, want)
	}
	for i, origin := range want {
		if cfg.AllowedOrigins[i] != origin {
			t.Fatalf("AllowedOrigins[%d] = %q, want %q", i, cfg.AllowedOrigins[i], origin)
		}
	}
}

func TestLoadUsesExplicitAllowedOriginsOnly(t *testing.T) {
	clearEnvironment(t)
	t.Setenv("TUYA_DRY_RUN", "true")
	t.Setenv("ALLOWED_ORIGINS", "https://example.com")

	cfg, err := Load()
	if err != nil {
		t.Fatalf("Load() error = %v", err)
	}
	if len(cfg.AllowedOrigins) != 1 || cfg.AllowedOrigins[0] != "https://example.com" {
		t.Fatalf("AllowedOrigins = %v, want only the explicit origin", cfg.AllowedOrigins)
	}
}

func TestLoadAuthDefaultsAreDisabled(t *testing.T) {
	clearEnvironment(t)
	t.Setenv("TUYA_DRY_RUN", "true")

	cfg, err := Load()
	if err != nil {
		t.Fatalf("Load() error = %v", err)
	}
	if cfg.Auth.Password != "" || cfg.Auth.InternalAPIKey != "" || cfg.Auth.Required {
		t.Fatalf("Auth defaults = %+v, want disabled", cfg.Auth)
	}
	if cfg.Auth.SessionTTL != 12*time.Hour {
		t.Fatalf("SessionTTL = %v, want 12h", cfg.Auth.SessionTTL)
	}
}

func TestLoadRequiresPasswordAndAPIKeyWhenAuthRequired(t *testing.T) {
	clearEnvironment(t)
	t.Setenv("TUYA_DRY_RUN", "true")
	t.Setenv("AUTH_REQUIRED", "true")

	_, err := Load()
	if err == nil || !strings.Contains(err.Error(), "ADMIN_PASSWORD") {
		t.Fatalf("Load() error = %v, want ADMIN_PASSWORD error", err)
	}

	t.Setenv("ADMIN_PASSWORD", "secret")
	t.Setenv("SESSION_SECRET", "0123456789abcdef")
	_, err = Load()
	if err == nil || !strings.Contains(err.Error(), "INTERNAL_API_KEY") {
		t.Fatalf("Load() error = %v, want INTERNAL_API_KEY error", err)
	}
}

func TestLoadRequiresLongSessionSecretWhenPasswordIsSet(t *testing.T) {
	clearEnvironment(t)
	t.Setenv("TUYA_DRY_RUN", "true")
	t.Setenv("ADMIN_PASSWORD", "secret")
	t.Setenv("SESSION_SECRET", "short")

	_, err := Load()
	if err == nil || !strings.Contains(err.Error(), "SESSION_SECRET") {
		t.Fatalf("Load() error = %v, want SESSION_SECRET error", err)
	}
}

func TestLoadRejectsInvalidSessionTTL(t *testing.T) {
	clearEnvironment(t)
	t.Setenv("TUYA_DRY_RUN", "true")
	t.Setenv("ADMIN_PASSWORD", "secret")
	t.Setenv("SESSION_SECRET", "0123456789abcdef")
	t.Setenv("SESSION_TTL_HOURS", "0")

	_, err := Load()
	if err == nil || !strings.Contains(err.Error(), "SESSION_TTL_HOURS") {
		t.Fatalf("Load() error = %v, want SESSION_TTL_HOURS error", err)
	}
}

func TestLoadTrimsSecretNewlinesButKeepsPassword(t *testing.T) {
	clearEnvironment(t)
	t.Setenv("TUYA_DRY_RUN", "true")
	t.Setenv("ADMIN_PASSWORD", " pass with spaces ")
	t.Setenv("SESSION_SECRET", "0123456789abcdef\n")
	t.Setenv("INTERNAL_API_KEY", "internal-key\n")
	t.Setenv("RELAY_TOKEN", "relay-token\r\n")

	cfg, err := Load()
	if err != nil {
		t.Fatalf("Load() error = %v", err)
	}
	if cfg.Auth.SessionSecret != "0123456789abcdef" {
		t.Fatalf("SessionSecret = %q, want trimmed", cfg.Auth.SessionSecret)
	}
	if cfg.Auth.InternalAPIKey != "internal-key" {
		t.Fatalf("InternalAPIKey = %q, want trimmed", cfg.Auth.InternalAPIKey)
	}
	if cfg.Auth.RelayToken != "relay-token" {
		t.Fatalf("RelayToken = %q, want trimmed", cfg.Auth.RelayToken)
	}
	if cfg.Auth.Password != " pass with spaces " {
		t.Fatalf("Password = %q, want unchanged", cfg.Auth.Password)
	}
}

func TestLoadActionLogRetentionDays(t *testing.T) {
	clearEnvironment(t)
	t.Setenv("TUYA_DRY_RUN", "true")
	t.Setenv("ACTION_LOG_RETENTION_DAYS", "30")

	cfg, err := Load()
	if err != nil {
		t.Fatalf("Load() error = %v", err)
	}
	if cfg.ActionLogRetentionDays != 30 {
		t.Fatalf("ActionLogRetentionDays = %d, want 30", cfg.ActionLogRetentionDays)
	}
}

func TestLoadRejectsNegativeActionLogRetentionDays(t *testing.T) {
	clearEnvironment(t)
	t.Setenv("TUYA_DRY_RUN", "true")
	t.Setenv("ACTION_LOG_RETENTION_DAYS", "-1")

	_, err := Load()
	if err == nil || !strings.Contains(err.Error(), "ACTION_LOG_RETENTION_DAYS") {
		t.Fatalf("Load() error = %v, want negative retention error", err)
	}
}

func TestLoadPreviewWebSocketURL(t *testing.T) {
	clearEnvironment(t)
	t.Setenv("TUYA_DRY_RUN", "true")
	t.Setenv("INTERNAL_API_KEY", "shared-key")
	t.Setenv("ADMIN_PASSWORD", "correct horse")
	t.Setenv("SESSION_SECRET", "0123456789abcdef")
	t.Setenv("PREVIEW_WS_URL", "wss://recognition.example/preview")

	cfg, err := Load()
	if err != nil {
		t.Fatalf("Load() error = %v", err)
	}
	if cfg.Auth.PreviewWSURL != "wss://recognition.example/preview" {
		t.Fatalf("PreviewWSURL = %q", cfg.Auth.PreviewWSURL)
	}
}

func TestLoadRejectsInvalidPreviewWebSocketURL(t *testing.T) {
	for _, value := range []string{"https://recognition.example/preview", "wss://", "not-a-url"} {
		t.Run(value, func(t *testing.T) {
			clearEnvironment(t)
			t.Setenv("TUYA_DRY_RUN", "true")
			t.Setenv("INTERNAL_API_KEY", "shared-key")
			t.Setenv("PREVIEW_WS_URL", value)

			if _, err := Load(); err == nil || !strings.Contains(err.Error(), "PREVIEW_WS_URL") {
				t.Fatalf("Load() error = %v, want PREVIEW_WS_URL error", err)
			}
		})
	}
}

func TestLoadRequiresInternalAPIKeyForPreview(t *testing.T) {
	clearEnvironment(t)
	t.Setenv("TUYA_DRY_RUN", "true")
	t.Setenv("PREVIEW_WS_URL", "wss://recognition.example/preview")

	if _, err := Load(); err == nil || !strings.Contains(err.Error(), "INTERNAL_API_KEY") {
		t.Fatalf("Load() error = %v, want INTERNAL_API_KEY error", err)
	}
}

func TestLoadRequiresLoginForPreview(t *testing.T) {
	clearEnvironment(t)
	t.Setenv("TUYA_DRY_RUN", "true")
	t.Setenv("INTERNAL_API_KEY", "shared-key")
	t.Setenv("PREVIEW_WS_URL", "wss://recognition.example/preview")

	if _, err := Load(); err == nil || !strings.Contains(err.Error(), "ADMIN_PASSWORD") {
		t.Fatalf("Load() error = %v, want ADMIN_PASSWORD error", err)
	}
}
