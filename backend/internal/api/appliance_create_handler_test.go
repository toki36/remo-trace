package api

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"strings"
	"testing"
	"time"

	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/domain"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/executor"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/service"
	"github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/store"
)

func newApplianceCreateTestServer() (*store.Memory, http.Handler) {
	repository := store.NewMemory(store.DefaultSeed(time.Now()))
	server := New(
		repository,
		service.New(repository, executor.NewRegistry(&recordingExecutor{}), 0, nil),
		slog.New(slog.NewTextHandler(io.Discard, nil)),
		[]string{"*"},
		nil,
	)
	return repository, server
}

func appliancePayload(t *testing.T, name, category string) string {
	t.Helper()
	body, err := json.Marshal(domain.CreateApplianceInput{Name: name, Category: category})
	if err != nil {
		t.Fatalf("marshal payload: %v", err)
	}
	return string(body)
}

func TestCreateApplianceTrimsNameAndCategory(t *testing.T) {
	repository, server := newApplianceCreateTestServer()

	response := performRequest(server, http.MethodPost, "/api/appliances", appliancePayload(t, "  リビング照明  ", "  照明  "))

	if response.Code != http.StatusCreated {
		t.Fatalf("status = %d, body = %s, want 201", response.Code, response.Body.String())
	}
	var created domain.Appliance
	if err := json.Unmarshal(response.Body.Bytes(), &created); err != nil {
		t.Fatalf("decode appliance: %v", err)
	}
	if created.Name != "リビング照明" || created.Category != "照明" {
		t.Fatalf("created appliance = %+v, want trimmed name and category", created)
	}
	items, err := repository.ListAppliances(context.Background())
	if err != nil {
		t.Fatalf("ListAppliances() error = %v", err)
	}
	for _, item := range items {
		if item.ID == created.ID && (item.Name != "リビング照明" || item.Category != "照明") {
			t.Fatalf("stored appliance = %+v, want trimmed values", item)
		}
	}
}

func TestCreateApplianceAccepts100RuneNameAndCategory(t *testing.T) {
	_, server := newApplianceCreateTestServer()
	name := strings.Repeat("あ", 100)
	category := strings.Repeat("い", 100)

	response := performRequest(server, http.MethodPost, "/api/appliances", appliancePayload(t, name, category))

	if response.Code != http.StatusCreated {
		t.Fatalf("status = %d, body = %s, want 201", response.Code, response.Body.String())
	}
	var created domain.Appliance
	if err := json.Unmarshal(response.Body.Bytes(), &created); err != nil {
		t.Fatalf("decode appliance: %v", err)
	}
	if len([]rune(created.Name)) != 100 || len([]rune(created.Category)) != 100 {
		t.Fatalf("created appliance = %+v, want 100 runes each", created)
	}
}

func TestCreateApplianceRejectsNamesAndCategoriesOver100Runes(t *testing.T) {
	cases := []struct {
		name        string
		body        string
		wantMessage string
	}{
		{
			name:        "name",
			body:        appliancePayload(t, strings.Repeat("あ", 101), "照明"),
			wantMessage: "name must be at most 100 characters",
		},
		{
			name:        "category",
			body:        appliancePayload(t, "リビング照明", strings.Repeat("い", 101)),
			wantMessage: "category must be at most 100 characters",
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			_, server := newApplianceCreateTestServer()

			response := performRequest(server, http.MethodPost, "/api/appliances", tc.body)

			if response.Code != http.StatusBadRequest {
				t.Fatalf("status = %d, body = %s, want 400", response.Code, response.Body.String())
			}
			if !strings.Contains(response.Body.String(), tc.wantMessage) {
				t.Fatalf("body = %s, want %q", response.Body.String(), tc.wantMessage)
			}
		})
	}
}

func TestCreateApplianceRejectsBlankNameOrCategory(t *testing.T) {
	cases := []struct {
		name string
		body string
	}{
		{name: "blank name", body: appliancePayload(t, "   ", "照明")},
		{name: "blank category", body: appliancePayload(t, "リビング照明", "   ")},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			_, server := newApplianceCreateTestServer()

			response := performRequest(server, http.MethodPost, "/api/appliances", tc.body)

			if response.Code != http.StatusBadRequest {
				t.Fatalf("status = %d, body = %s, want 400", response.Code, response.Body.String())
			}
		})
	}
}
