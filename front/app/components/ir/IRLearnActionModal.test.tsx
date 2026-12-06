import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import { IRLearnActionModal } from "./IRLearnActionModal";

const originalFetch = globalThis.fetch;
const calls: string[] = [];
const stopBodies: unknown[] = [];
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
  stopBodies.length = 0;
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
  startResponse,
  stopResponse,
  startStatus = 200,
  onConfirm,
}: {
  statusResponse: () => Response | Promise<Response>;
  startResponse?: () => Response | Promise<Response>;
  stopResponse?: () => Response | Promise<Response>;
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
      if (startResponse) {
        return await startResponse();
      }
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
      return await statusResponse();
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
      stopBodies.push(init?.body ? JSON.parse(String(init.body)) : undefined);
      return stopResponse ? await stopResponse() : json({ ok: true, state: "stopped" });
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

function renderModalWithOpenControl() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  });
  currentQueryClient = queryClient;
  const tree = (open: boolean) => (
    <QueryClientProvider client={queryClient}>
      <IRLearnActionModal
        applianceId="appliance-1"
        open={open}
        onClose={() => {}}
        relayMode
      />
    </QueryClientProvider>
  );
  const view = render(tree(true));
  currentUnmount = view.unmount;
  return {
    setOpen: (open: boolean) => view.rerender(tree(open)),
  };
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

test("開始応答の前に閉じた場合は、遅れて届いたセッションを停止する", async () => {
  mockBackend({
    statusResponse: () => json({ state: "learning", sessionId: "session-1" }),
    startResponse: async () => {
      await new Promise((resolve) => setTimeout(resolve, 300));
      return json({
        sessionId: "session-1",
        applianceId: "appliance-1",
        controllerId: "main-ir",
        state: "learning",
        expiresAt: "2026-12-06T00:01:00Z",
      });
    },
  });
  renderModal();

  await startLearning();
  fireEvent.click(screen.getByRole("button", { name: /キャンセル/ }));

  await waitFor(() =>
    assert.deepEqual(stopBodies, [{ sessionId: "session-1" }]),
  );
  assert.equal(screen.queryByText("赤外線信号を待っています..."), null);
  assert.ok(screen.getByRole("button", { name: "学習を開始" }));
});

test("学習中の一時エラーから再試行するときは元のセッションを停止する", async () => {
  let statusCalls = 0;
  mockBackend({
    statusResponse: () => {
      statusCalls += 1;
      if (statusCalls === 1) {
        return json({ error: "sensor temporarily unavailable" }, 500);
      }
      return json({ state: "learning", sessionId: "session-1" });
    },
  });
  renderModal();

  await startLearning();
  await screen.findByText("学習に失敗しました");
  await waitFor(() =>
    assert.deepEqual(stopBodies, [{ sessionId: "session-1" }]),
  );

  fireEvent.click(screen.getByRole("button", { name: /再\s*試\s*行/ }));
  await screen.findByRole("button", { name: "学習を開始" });
  fireEvent.click(screen.getByRole("button", { name: "学習を開始" }));
  await screen.findByText("赤外線信号を待っています...");

  const starts = calls.filter(
    (call) => call.startsWith("POST") && call.endsWith("/ir/learn/start"),
  );
  assert.equal(starts.length, 2);
});

test("status は同時に1件だけ取得する", async () => {
  let statusCalls = 0;
  mockBackend({
    statusResponse: async () => {
      statusCalls += 1;
      await new Promise((resolve) => setTimeout(resolve, 1200));
      return json({ state: "captured", sessionId: "session-1", capture });
    },
  });
  renderModal();

  await startLearning();
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 1000));
  });
  // 1秒間隔の次のポーリングは、前の応答が返るまで投げない。
  assert.equal(statusCalls, 1);

  await screen.findByText("信号を受信しました", undefined, { timeout: 3000 });
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 1200));
  });
  assert.equal(screen.queryByText("学習に失敗しました"), null);
  assert.ok(screen.getByLabelText("ボタン名"));
  assert.equal(statusCalls, 1);
});

test("閉じた後に届いた古い status 応答では保存画面を開かない", async () => {
  mockBackend({
    statusResponse: async () => {
      await new Promise((resolve) => setTimeout(resolve, 600));
      return json({ state: "captured", sessionId: "session-1", capture });
    },
  });
  renderModal();

  await startLearning();
  await screen.findByText("赤外線信号を待っています...");
  fireEvent.click(screen.getByRole("button", { name: /キャンセル/ }));

  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 900));
  });
  assert.equal(screen.queryByText("信号を受信しました"), null);
  assert.ok(screen.getByRole("button", { name: "学習を開始" }));
});

test("停止の完了前は再試行しても開始せず、完了後に開始する", async () => {
  mockBackend({
    statusResponse: () =>
      json({ error: "sensor temporarily unavailable" }, 500),
    stopResponse: async () => {
      await new Promise((resolve) => setTimeout(resolve, 400));
      return json({ ok: true, state: "stopped" });
    },
  });
  renderModal();
  const starts = () =>
    calls.filter(
      (call) => call.startsWith("POST") && call.endsWith("/ir/learn/start"),
    );

  await startLearning();
  await screen.findByText("学習に失敗しました");
  fireEvent.click(screen.getByRole("button", { name: /再\s*試\s*行/ }));
  await screen.findByRole("button", { name: "学習を開始" });
  fireEvent.click(screen.getByRole("button", { name: "学習を開始" }));

  // まだ停止が終わっていないので、start は投げない。
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 150));
  });
  assert.equal(starts().length, 1);

  await waitFor(() => assert.equal(starts().length, 2), { timeout: 2000 });
});

test("試行をまたぐ遅い status 応答で新しい取得の同時実行を解除しない", async () => {
  let statusCalls = 0;
  mockBackend({
    statusResponse: async () => {
      statusCalls += 1;
      if (statusCalls === 1) {
        await new Promise((resolve) => setTimeout(resolve, 600));
        return json({ state: "learning", sessionId: "session-1" });
      }
      await new Promise((resolve) => setTimeout(resolve, 1500));
      return json({ state: "captured", sessionId: "session-1", capture });
    },
  });
  renderModal();

  await startLearning();
  await screen.findByText("赤外線信号を待っています...");
  fireEvent.click(screen.getByRole("button", { name: /キャンセル/ }));
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 50));
  });
  fireEvent.click(screen.getByRole("button", { name: "学習を開始" }));
  await screen.findByText("赤外線信号を待っています...");

  // 旧試行の GET が返っても、新しい試行の取得中フラグは解除されない。
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 1200));
  });
  assert.equal(statusCalls, 2);

  await screen.findByText("信号を受信しました", undefined, { timeout: 3000 });
});

test("status の取得中でも期限を過ぎたらタイムアウトする", async (t) => {
  mockBackend({
    // 応答が返らないケース。
    statusResponse: () => new Promise<Response>(() => {}),
  });
  renderModal();
  const timeout = (await screen.findByLabelText(
    "学習タイムアウト（秒）",
  )) as HTMLInputElement;
  await waitFor(() => assert.equal(timeout.value, "60"));

  t.mock.timers.enable({ apis: ["setTimeout", "setInterval", "Date"] });
  try {
    fireEvent.click(screen.getByRole("button", { name: "学習を開始" }));
    await act(async () => {});
    assert.ok(screen.getByText("赤外線信号を待っています..."));

    // 既定60秒 + 中継の余裕20秒。取得が未完了でも期限で止まる。
    await act(async () => {
      t.mock.timers.tick(80_100);
    });

    assert.ok(screen.getByText("学習に失敗しました"));
    assert.deepEqual(stopBodies, [{ sessionId: "session-1" }]);
  } finally {
    t.mock.timers.reset();
  }
});

test("停止に失敗したら開始せず、再試行で停止を再送してから開始する", async () => {
  let stopCalls = 0;
  mockBackend({
    statusResponse: () =>
      json({ error: "sensor temporarily unavailable" }, 500),
    stopResponse: async () => {
      stopCalls += 1;
      if (stopCalls === 1) {
        return json({ error: "stop failed" }, 500);
      }
      await new Promise((resolve) => setTimeout(resolve, 300));
      return json({ ok: true, state: "stopped" });
    },
  });
  renderModal();
  const starts = () =>
    calls.filter(
      (call) => call.startsWith("POST") && call.endsWith("/ir/learn/start"),
    );

  await startLearning();
  await screen.findByText("学習に失敗しました");
  await waitFor(() => assert.equal(stopCalls, 1));

  fireEvent.click(screen.getByRole("button", { name: /再\s*試\s*行/ }));
  await screen.findByRole("button", { name: "学習を開始" });
  fireEvent.click(screen.getByRole("button", { name: "学習を開始" }));

  // 停止の再送が終わるまで start は投げない。
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 100));
  });
  assert.equal(stopCalls, 2);
  assert.equal(starts().length, 1);

  await waitFor(() => assert.equal(starts().length, 2), { timeout: 2000 });
});

test("期限後に届いた古い status の失敗応答は表示しない", async (t) => {
  mockBackend({
    statusResponse: () =>
      new Promise<Response>((_, reject) => {
        setTimeout(() => reject(new Error("status unavailable")), 90_000);
      }),
  });
  renderModal();
  const timeout = (await screen.findByLabelText(
    "学習タイムアウト（秒）",
  )) as HTMLInputElement;
  await waitFor(() => assert.equal(timeout.value, "60"));

  t.mock.timers.enable({ apis: ["setTimeout", "setInterval", "Date"] });
  try {
    fireEvent.click(screen.getByRole("button", { name: "学習を開始" }));
    await act(async () => {});
    assert.ok(screen.getByText("赤外線信号を待っています..."));

    // 既定60秒 + 中継の余裕20秒。
    await act(async () => {
      t.mock.timers.tick(80_100);
    });
    assert.ok(screen.getByText(/信号を受信できませんでした（タイムアウト）/));

    // 期限後に古い GET が失敗しても、表示はタイムアウトのまま。
    await act(async () => {
      t.mock.timers.tick(20_000);
    });
    await act(async () => {});
    assert.equal(screen.queryByText(/status unavailable/), null);
    assert.ok(screen.getByText(/信号を受信できませんでした（タイムアウト）/));
    assert.equal(stopBodies.length, 1);
  } finally {
    t.mock.timers.reset();
  }
});

test("stop の 404 は HTTP ステータスで終了済みと判定して再開できる", async () => {
  let statusCalls = 0;
  let stopCalls = 0;
  mockBackend({
    statusResponse: () => {
      statusCalls += 1;
      if (statusCalls === 1) {
        return json({ error: "sensor temporarily unavailable" }, 500);
      }
      return json({ state: "learning", sessionId: "session-1" });
    },
    stopResponse: () => {
      stopCalls += 1;
      // 実 API 形式: message が "404" で始まらない。
      return json({ error: "infrared learning session not found" }, 404);
    },
  });
  renderModal();
  const starts = () =>
    calls.filter(
      (call) => call.startsWith("POST") && call.endsWith("/ir/learn/start"),
    );

  await startLearning();
  await screen.findByText("学習に失敗しました");
  await waitFor(() => assert.equal(stopCalls, 1));

  fireEvent.click(screen.getByRole("button", { name: /再\s*試\s*行/ }));
  await screen.findByRole("button", { name: "学習を開始" });
  fireEvent.click(screen.getByRole("button", { name: "学習を開始" }));

  await waitFor(() => assert.equal(starts().length, 2), { timeout: 2000 });
  await screen.findByText("赤外線信号を待っています...");
  // 終了済みなので停止の再送はしない。
  assert.equal(stopCalls, 1);
});

test("開始応答前に閉じた後の停止が失敗しても、次に停止を再送する", async () => {
  let stopCalls = 0;
  mockBackend({
    statusResponse: () => json({ state: "learning", sessionId: "session-1" }),
    startResponse: async () => {
      await new Promise((resolve) => setTimeout(resolve, 300));
      return json({
        sessionId: "session-1",
        applianceId: "appliance-1",
        controllerId: "main-ir",
        state: "learning",
        expiresAt: "2026-12-06T00:01:00Z",
      });
    },
    stopResponse: () => {
      stopCalls += 1;
      if (stopCalls === 1) {
        return json({ error: "home-relay unreachable" }, 500);
      }
      return json({ ok: true, state: "stopped" });
    },
  });
  const starts = () =>
    calls.filter(
      (call) => call.startsWith("POST") && call.endsWith("/ir/learn/start"),
    );
  const { setOpen } = renderModalWithOpenControl();

  await startLearning();
  fireEvent.click(screen.getByRole("button", { name: /キャンセル/ }));
  setOpen(false);

  // 閉じた後に応答が届き、停止が失敗する。
  await waitFor(() => assert.equal(stopCalls, 1), { timeout: 2000 });

  setOpen(true);
  fireEvent.click(await screen.findByRole("button", { name: "学習を開始" }));

  // 残した ID で停止を再送し、成功してから開始する。
  await waitFor(() => assert.equal(stopCalls, 2), { timeout: 2000 });
  await waitFor(() => assert.equal(starts().length, 2), { timeout: 2000 });
});
