import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import { proxyRequest } from "./api-proxy";

const originalFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = originalFetch;
});

test("Cookie と本文を backend へ中継し、Set-Cookie を返す", async () => {
  let upstreamUrl = "";
  let upstream: RequestInit | undefined;
  globalThis.fetch = async (input, init) => {
    upstreamUrl = String(input);
    upstream = init;
    return new Response(JSON.stringify({ ok: true }), {
      status: 201,
      headers: [
        ["Content-Type", "application/json"],
        ["Set-Cookie", "remo_session=abc; Path=/; HttpOnly"],
      ],
    });
  };

  const response = await proxyRequest(
    new Request("http://front.local/api/bindings/b-1?x=1", {
      method: "PATCH",
      headers: {
        Cookie: "remo_session=abc",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ isEnabled: false }),
    }),
  );

  assert.equal(upstreamUrl, "http://localhost:8080/api/bindings/b-1?x=1");
  assert.equal(upstream?.method, "PATCH");
  assert.equal(
    new Headers(upstream?.headers).get("cookie"),
    "remo_session=abc",
  );
  assert.equal(upstream?.body instanceof ArrayBuffer, true);
  assert.equal(response.status, 201);
  assert.equal(
    response.headers.get("set-cookie"),
    "remo_session=abc; Path=/; HttpOnly",
  );
});

test("SSE の content-type をそのまま返す", async () => {
  globalThis.fetch = async () =>
    new Response("event: connected\ndata: {}\n\n", {
      status: 200,
      headers: { "Content-Type": "text/event-stream" },
    });

  const response = await proxyRequest(
    new Request("http://front.local/api/logs/stream"),
  );

  assert.equal(response.headers.get("content-type"), "text/event-stream");
});

test("https の backend には ID トークンを付ける", async () => {
  const originalInternal = process.env.BACKEND_INTERNAL_URL;
  const originalPublic = process.env.BACKEND_PUBLIC_URL;
  const originalToken = process.env.BACKEND_ID_TOKEN;
  process.env.BACKEND_INTERNAL_URL = "https://backend.example";
  delete process.env.BACKEND_PUBLIC_URL;
  process.env.BACKEND_ID_TOKEN = "test-token";

  let authorization = "";
  globalThis.fetch = async (_input, init) => {
    authorization = new Headers(init?.headers).get("authorization") ?? "";
    return new Response("{}", { status: 200 });
  };

  try {
    await proxyRequest(new Request("http://front.local/api/cameras"));
  } finally {
    for (const [key, value] of [
      ["BACKEND_INTERNAL_URL", originalInternal],
      ["BACKEND_PUBLIC_URL", originalPublic],
      ["BACKEND_ID_TOKEN", originalToken],
    ] as const) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
  }

  assert.equal(authorization, "Bearer test-token");
});
