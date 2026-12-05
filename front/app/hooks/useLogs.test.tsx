import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook } from "@testing-library/react";

import type { ActionLog } from "~/types/backendApi";

import { useLogs } from "./useLogs";

const originalFetch = globalThis.fetch;
const originalEventSource = (globalThis as { EventSource?: unknown })
  .EventSource;

afterEach(() => {
  cleanup();
  globalThis.fetch = originalFetch;
  (globalThis as { EventSource?: unknown }).EventSource = originalEventSource;
});

class SilentEventSource {
  addEventListener() {}
  removeEventListener() {}
  close() {}
}

const log: ActionLog = {
  id: "log-after-refetch",
  eventId: "event-1",
  cameraId: "demo-camera-1",
  cameraName: "カメラ1",
  motionCode: "POSE_RIGHT_HAND_UP",
  motionName: "右手上げ",
  actionId: "action-plug-a-on",
  actionName: "プラグA オン",
  status: "SUCCESS",
  detectedAt: "2026-08-05T03:00:00Z",
};

test("SSE 不通でも約5秒の再取得で新しいログが結果に現れる", async () => {
  (globalThis as { EventSource?: unknown }).EventSource = SilentEventSource;
  let calls = 0;
  globalThis.fetch = (async () => {
    calls += 1;
    // 初回は空。再取得では新しいログを 1 件返す。
    const logs = calls === 1 ? [] : [log];
    return new Response(JSON.stringify({ logs }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;

  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, staleTime: Infinity, gcTime: Infinity },
    },
  });
  const { result, unmount } = renderHook(() => useLogs(100), {
    wrapper: ({ children }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    ),
  });

  await act(async () => {
    const started = Date.now();
    while (calls < 1 && Date.now() - started < 2000) {
      await new Promise((resolve) => setTimeout(resolve, 20));
    }
  });
  assert.ok(calls >= 1, "初回の取得が走る");
  assert.equal(result.current.data?.length ?? 0, 0);

  const initialCalls = calls;
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 6500));
  });
  assert.ok(calls > initialCalls, "SSE 不通でも5秒で再取得する");
  assert.equal(result.current.data?.[0]?.id, log.id);
  unmount();
});
