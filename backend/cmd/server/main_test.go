package main

import (
	"net/http"
	"testing"
	"time"
)

func TestNewHTTPServerSetsHeaderAndIdleTimeouts(t *testing.T) {
	server := newHTTPServer(":8080", http.NewServeMux())

	if server.Addr != ":8080" {
		t.Fatalf("Addr = %q, want :8080", server.Addr)
	}
	if server.ReadHeaderTimeout != 10*time.Second {
		t.Fatalf("ReadHeaderTimeout = %v, want 10s", server.ReadHeaderTimeout)
	}
	if server.IdleTimeout != 60*time.Second {
		t.Fatalf("IdleTimeout = %v, want 60s", server.IdleTimeout)
	}
	// WriteTimeout を設定すると SSE（/api/logs/stream）が途中で切れる。
	if server.WriteTimeout != 0 {
		t.Fatalf("WriteTimeout = %v, want 0 for SSE", server.WriteTimeout)
	}
}
