import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";

import { IRControllerStatus } from "./IRControllerStatus";

const originalFetch = globalThis.fetch;

afterEach(() => {
  cleanup();
  globalThis.fetch = originalFetch;
});

test("中継役方式では not configured の赤いエラーではなく home-relay 経由と表示する", async () => {
  globalThis.fetch = (async () =>
    new Response(
      JSON.stringify({
        ok: true,
        state: "relay",
        wifiConnected: false,
        relayMode: true,
        message: "クラウドからは直接使えません（home-relay 経由）",
      }),
      { status: 200, headers: { "Content-Type": "application/json" } },
    )) as typeof fetch;

  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  });
  render(
    <QueryClientProvider client={queryClient}>
      <IRControllerStatus applianceId="appliance-1" />
    </QueryClientProvider>,
  );

  const message = await screen.findByText("home-relay 経由で使えます");
  assert.ok(message);
  assert.ok(screen.getByText(/LEDテストは中継モードでは未対応/));
  assert.equal(
    screen.queryByText("赤外線コントローラーに接続できません"),
    null,
  );
});
