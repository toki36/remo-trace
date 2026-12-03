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

test("1 MiB を超える本文は backend へ送らず 413 を返す", async () => {
  let called = false;
  globalThis.fetch = async () => {
    called = true;
    return new Response("{}", { status: 200 });
  };

  const response = await proxyRequest(
    new Request("http://front.local/api/actions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "x".repeat(1024 * 1024 + 1),
    }),
  );

  assert.equal(response.status, 413);
  assert.equal(called, false);
});

test("1 MiB 以内の本文はそのまま送る", async () => {
  let size = 0;
  globalThis.fetch = async (_input, init) => {
    size = (init?.body as ArrayBuffer).byteLength;
    return new Response("{}", { status: 200 });
  };

  const response = await proxyRequest(
    new Request("http://front.local/api/actions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "x".repeat(1024 * 1024),
    }),
  );

  assert.equal(response.status, 200);
  assert.equal(size, 1024 * 1024);
});

test("長さを宣言しない大きな本文でも接続を切らずに 413 を返す", async () => {
  let called = false;
  globalThis.fetch = async () => {
    called = true;
    return new Response("{}", { status: 200 });
  };

  // Content-Length を付けない（chunked 相当）ストリーム。
  const chunks = [new Uint8Array(700 * 1024), new Uint8Array(700 * 1024)];
  const body = new ReadableStream<Uint8Array>({
    pull(controller) {
      const chunk = chunks.shift();
      if (chunk) controller.enqueue(chunk);
      else controller.close();
    },
  });

  const response = await proxyRequest(
    new Request("http://front.local/api/actions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body,
      duplex: "half",
    } as RequestInit),
  );

  assert.equal(response.status, 413);
  assert.equal(called, false);
});

test("X-Forwarded-For は右端（Cloud Run が足す実 IP）だけに正規化する", async () => {
  let forwarded: string | null = null;
  let forwardedHeader: string | null = null;
  let realIP: string | null = null;
  globalThis.fetch = async (_input, init) => {
    const headers = new Headers(init?.headers);
    forwarded = headers.get("x-forwarded-for");
    forwardedHeader = headers.get("forwarded");
    realIP = headers.get("x-real-ip");
    return new Response("{}", { status: 200 });
  };

  await proxyRequest(
    new Request("http://front.local/api/auth/login", {
      method: "POST",
      headers: {
        "X-Forwarded-For": "198.51.100.7, 203.0.113.9",
        Forwarded: "for=198.51.100.7",
        "X-Real-IP": "198.51.100.7",
      },
      body: "{}",
    }),
  );

  assert.equal(forwarded, "203.0.113.9");
  assert.equal(forwardedHeader, null);
  assert.equal(realIP, null);
});

test("左側に偽の IP を足しても正規化後の値は変わらない", async () => {
  const forwarded: (string | null)[] = [];
  globalThis.fetch = async (_input, init) => {
    forwarded.push(new Headers(init?.headers).get("x-forwarded-for"));
    return new Response("{}", { status: 200 });
  };

  for (const spoofed of ["10.0.0.1", "192.0.2.55", "not-an-ip"]) {
    await proxyRequest(
      new Request("http://front.local/api/auth/login", {
        method: "POST",
        headers: { "X-Forwarded-For": `${spoofed}, 203.0.113.9` },
        body: "{}",
      }),
    );
  }

  assert.deepEqual(forwarded, ["203.0.113.9", "203.0.113.9", "203.0.113.9"]);
});

test("IPv6 は表記を正規化し、不正な値は渡さない", async () => {
  const forwarded: (string | null)[] = [];
  globalThis.fetch = async (_input, init) => {
    forwarded.push(new Headers(init?.headers).get("x-forwarded-for"));
    return new Response("{}", { status: 200 });
  };

  await proxyRequest(
    new Request("http://front.local/api/auth/login", {
      method: "POST",
      headers: { "X-Forwarded-For": "2001:0DB8:0:0:0:0:0:1" },
      body: "{}",
    }),
  );
  await proxyRequest(
    new Request("http://front.local/api/auth/login", {
      method: "POST",
      headers: { "X-Forwarded-For": "not-an-ip" },
      body: "{}",
    }),
  );

  assert.deepEqual(forwarded, ["2001:db8::1", null]);
});

test("共有鍵があるときは実 IP を署名付きヘッダーで渡す", async () => {
  const original = process.env.INTERNAL_API_KEY;
  process.env.INTERNAL_API_KEY = "proxy-shared-key";
  let headers: Headers | undefined;
  globalThis.fetch = async (_input, init) => {
    headers = new Headers(init?.headers);
    return new Response("{}", { status: 200 });
  };

  try {
    await proxyRequest(
      new Request("http://front.local/api/auth/login", {
        method: "POST",
        headers: {
          "X-Forwarded-For": "198.51.100.7, 203.0.113.9",
          // クライアントが付けた署名ヘッダーは使わせない。
          "X-Client-IP": "192.0.2.99",
          "X-Proxy-Secret": "guess",
        },
        body: "{}",
      }),
    );
  } finally {
    if (original === undefined) delete process.env.INTERNAL_API_KEY;
    else process.env.INTERNAL_API_KEY = original;
  }

  assert.equal(headers?.get("x-client-ip"), "203.0.113.9");
  assert.equal(headers?.get("x-proxy-secret"), "proxy-shared-key");
  assert.equal(headers?.get("x-forwarded-for"), "203.0.113.9");
});

test("共有鍵が無いときは署名ヘッダーを付けない", async () => {
  const original = process.env.INTERNAL_API_KEY;
  delete process.env.INTERNAL_API_KEY;
  let headers: Headers | undefined;
  globalThis.fetch = async (_input, init) => {
    headers = new Headers(init?.headers);
    return new Response("{}", { status: 200 });
  };

  try {
    await proxyRequest(
      new Request("http://front.local/api/auth/login", {
        method: "POST",
        headers: {
          "X-Forwarded-For": "203.0.113.9",
          "X-Client-IP": "192.0.2.99",
          "X-Proxy-Secret": "guess",
        },
        body: "{}",
      }),
    );
  } finally {
    if (original === undefined) delete process.env.INTERNAL_API_KEY;
    else process.env.INTERNAL_API_KEY = original;
  }

  assert.equal(headers?.get("x-client-ip"), null);
  assert.equal(headers?.get("x-proxy-secret"), null);
  assert.equal(headers?.get("x-forwarded-for"), "203.0.113.9");
});
