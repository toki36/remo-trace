import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { LivePage } from "./LivePage";

const TOKEN = `v1.1765422000.${"a".repeat(64)}`;

class FakeWebSocket {
  static instances: FakeWebSocket[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: unknown }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  binaryType = "blob";

  constructor(
    readonly url: string,
    readonly protocols: string[],
  ) {
    FakeWebSocket.instances.push(this);
    queueMicrotask(() => this.onopen?.());
  }

  close() {
    this.onclose?.();
  }
}

const globals = globalThis as unknown as Record<string, unknown>;
const originalWebSocket = globals.WebSocket;
const originalFetch = globals.fetch;

afterEach(() => {
  cleanup();
  FakeWebSocket.instances = [];
  globals.WebSocket = originalWebSocket;
  globals.fetch = originalFetch;
});

function reply(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } },
  });
  queryClient.setQueryData(["motions"], []);
  render(
    <QueryClientProvider client={queryClient}>
      <LivePage />
    </QueryClientProvider>,
  );
}

test("LivePage はトークンを取り、視聴トークンをサブプロトコルで渡す", async () => {
  globals.WebSocket = FakeWebSocket;
  globals.fetch = async (input: unknown) => {
    const url = String(input);
    if (url.endsWith("/api/preview/token")) {
      return reply({
        token: TOKEN,
        url: "wss://recognition.example/preview",
        expiresAt: "2026-12-10T03:01:00Z",
        ttlSeconds: 60,
      });
    }
    return reply({ motions: [] });
  };

  renderPage();

  const status = await screen.findByTestId("live-status", undefined, { timeout: 3000 });
  await waitFor(() => assert.equal(status.textContent, "映像待ち"));
  assert.equal(FakeWebSocket.instances.length, 1);
  assert.equal(FakeWebSocket.instances[0]?.url, "wss://recognition.example/preview");
  assert.deepEqual(FakeWebSocket.instances[0]?.protocols, [
    "remo-preview.v1",
    TOKEN,
  ]);
  assert.match(screen.getByTestId("live-frame").getAttribute("aria-label") ?? "", /カメラ映像/);
});

test("LivePage はプレビュー無効（503）のときエラーを表示して再接続しない", async () => {
  globals.WebSocket = FakeWebSocket;
  globals.fetch = async () =>
    reply({ error: "live preview is not configured" }, 503);

  renderPage();

  await screen.findByText("ライブ表示を開始できません", undefined, { timeout: 3000 });
  assert.match(
    screen.getByTestId("live-status").textContent ?? "",
    /利用できません/,
  );
  assert.equal(FakeWebSocket.instances.length, 0);
});
