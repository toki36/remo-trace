import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook } from "@testing-library/react";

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

test("SSE が届かないときは約5秒で再取得する", async () => {
  (globalThis as { EventSource?: unknown }).EventSource = SilentEventSource;
  let calls = 0;
  globalThis.fetch = (async () => {
    calls += 1;
    return new Response(JSON.stringify({ logs: [] }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;

  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, staleTime: Infinity, gcTime: Infinity },
    },
  });
  const { unmount } = renderHook(() => useLogs(100), {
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

  const initialCalls = calls;
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 6500));
  });
  assert.ok(calls > initialCalls, "SSE 不通でも5秒で再取得する");
  unmount();
});
