import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import { IRLearnActionModal } from "./IRLearnActionModal";

const originalFetch = globalThis.fetch;
const calls: string[] = [];
let currentQueryClient: QueryClient | null = null;
let currentUnmount: (() => void) | null = null;

afterEach(async () => {
  currentUnmount?.();
  currentQueryClient?.clear();
  currentUnmount = null;
  currentQueryClient = null;
  cleanup();
  // アンマウント時に開始した learn/stop の解決を待つ。
  await new Promise((resolve) => setTimeout(resolve, 0));
  globalThis.fetch = originalFetch;
  calls.length = 0;
});

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const capture = {
  captureId: "capture-1",
  isRepeat: false,
  signal: {
    protocol: "NEC",
    bits: 32,
    code: "0x20DF10EF",
    carrierHz: 38000,
    raw: [],
  },
};

function mockBackend({
  statusResponse,
  startStatus = 200,
  onConfirm,
}: {
  statusResponse: () => Response;
  startStatus?: number;
  onConfirm?: (body: unknown) => void;
}) {
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    calls.push(`${method} ${url}`);
    if (url.endsWith("/ir/health")) {
      return json({
        ok: true,
        state: "relay",
        wifiConnected: true,
        relayMode: true,
        message: "クラウドからは直接使えません（home-relay 経由）",
      });
    }
    if (url.endsWith("/ir/learn/start")) {
      if (startStatus !== 200) {
        return json({ error: "infrared learning did not start in time" }, startStatus);
      }
      return json({
        sessionId: "session-1",
        applianceId: "appliance-1",
        controllerId: "main-ir",
        state: "learning",
        expiresAt: "2026-12-06T00:01:00Z",
      });
    }
    if (url.endsWith("/ir/learn/status")) {
      return statusResponse();
    }
    if (url.endsWith("/ir/learn/confirm")) {
      onConfirm?.(init?.body ? JSON.parse(String(init.body)) : undefined);
      return json({
        id: "action-1",
        applianceId: "appliance-1",
        name: "電源",
        category: "IR",
        controlProvider: "ESP32_IR",
        params: { controllerId: "main-ir", signal: capture.signal, repeat: 1 },
      });
    }
    if (url.endsWith("/ir/learn/stop")) {
      return new Response(null, { status: 204 });
    }
    return json({}, 404);
  }) as typeof fetch;
}

function renderModal(onClose: () => void = () => {}) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  });
  currentQueryClient = queryClient;
  const view = render(
    <QueryClientProvider client={queryClient}>
      <IRLearnActionModal
        applianceId="appliance-1"
        open
        onClose={onClose}
        relayMode
      />
    </QueryClientProvider>,
  );
  currentUnmount = view.unmount;
}

async function startLearning() {
  const timeout = (await screen.findByLabelText(
    "学習タイムアウト（秒）",
  )) as HTMLInputElement;
  await waitFor(() => assert.equal(timeout.value, "60"));
  fireEvent.click(screen.getByRole("button", { name: "学習を開始" }));
}

test("中継モードでは 60 秒既定で学習を開始し、待ち状態を表示する", async () => {
  mockBackend({ statusResponse: () => json({ state: "learning", sessionId: "session-1" }) });
  renderModal();

  const timeout = await screen.findByLabelText("学習タイムアウト（秒）") as HTMLInputElement;
  await waitFor(() => assert.equal(timeout.value, "60"));

  await startLearning();

  await screen.findByText("赤外線信号を待っています...");
  assert.ok(calls.some((call) => call.startsWith("POST") && call.endsWith("/ir/learn/start")));
});

test("capture を受信して名前を付けて保存できる", async () => {
  let confirmed: unknown;
  mockBackend({
    statusResponse: () => json({ state: "captured", sessionId: "session-1", capture }),
    onConfirm: (body) => { confirmed = body; },
  });
  let closed = false;
  renderModal(() => { closed = true; });

  await startLearning();

  await screen.findByText("信号を受信しました");
  fireEvent.change(await screen.findByLabelText("ボタン名"), {
    target: { value: "電源" },
  });
  fireEvent.click(screen.getByRole("button", { name: /保\s*存/ }));

  await waitFor(() => assert.equal(closed, true));
  assert.deepEqual(confirmed, {
    sessionId: "session-1",
    captureId: "capture-1",
    name: "電源",
    repeat: 1,
  });
});

test("学習のタイムアウトは再試行できる", async () => {
  mockBackend({
    statusResponse: () => json({ error: "infrared learning timeout" }, 408),
  });
  renderModal();

  await startLearning();

  await screen.findByText("学習に失敗しました");
  await screen.findByText(/信号を受信できませんでした（タイムアウト）/);
  assert.ok(screen.getByRole("button", { name: /再\s*試\s*行/ }));
  assert.ok(screen.getByText(/home-relay が動いているか/));
});

test("開始に失敗した場合は中継向けのエラーと再試行を表示する", async () => {
  mockBackend({
    startStatus: 500,
    statusResponse: () => json({ state: "learning" }),
  });
  renderModal();

  await startLearning();

  await screen.findByText("学習に失敗しました");
  assert.ok(screen.getByRole("button", { name: /再\s*試\s*行/ }));
  assert.ok(screen.getByText(/home-relay が動いているか/));
});
