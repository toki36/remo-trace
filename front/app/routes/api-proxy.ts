import type { Route } from "./+types/api-proxy";

import { apiBaseUrlFromEnv } from "~/lib/runtimeConfig";

/**
 * ブラウザの `/api/*` を backend へ中継する。
 * front と backend が別ホスト（Cloud Run の別サービス）でも、
 * ブラウザから見たオリジンを front にそろえて Cookie を成立させる。
 */

const METADATA_ID_TOKEN_URL =
  "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity";

// Cloud Run では backend を「未認証を許可しない」設定にできる。その場合、
// front の実行用サービスアカウントの ID トークンで backend を呼ぶ。
let cachedIdToken: { value: string; expiresAt: number } | undefined;

async function backendIdToken(audience: string): Promise<string | undefined> {
  if (process.env.BACKEND_ID_TOKEN) return process.env.BACKEND_ID_TOKEN;
  // ローカル（K_SERVICE なし）ではメタデータサーバーを叩かない。
  if (!process.env.K_SERVICE) return undefined;
  if (cachedIdToken && cachedIdToken.expiresAt > Date.now()) {
    return cachedIdToken.value;
  }
  try {
    const response = await fetch(
      `${METADATA_ID_TOKEN_URL}?audience=${encodeURIComponent(audience)}`,
      {
        headers: { "Metadata-Flavor": "Google" },
        signal: AbortSignal.timeout(2000),
      },
    );
    if (!response.ok) return undefined;
    const token = (await response.text()).trim();
    if (!token) return undefined;
    cachedIdToken = { value: token, expiresAt: Date.now() + 50 * 60 * 1000 };
    return token;
  } catch {
    return undefined;
  }
}

// backend の BodyLimit と同じ上限。中継で読み切る前にここで止める。
const MAX_BODY_BYTES = 1024 * 1024;

const PROXY_SECRET_HEADER = "x-proxy-secret";
const CLIENT_IP_HEADER = "x-client-ip";

const IPV4_PATTERN = /^(?:\d{1,3}\.){3}\d{1,3}$/;

// 表記ゆれ（先頭のゼロ、IPv6 の大文字・省略形）で制限を回避されないよう正規化する。
function normalizeIP(value: string): string | undefined {
  const trimmed = value.trim().toLowerCase();
  if (IPV4_PATTERN.test(trimmed)) {
    const parts = trimmed.split(".").map(Number);
    if (parts.some((part) => part > 255)) return undefined;
    return parts.join(".");
  }
  if (trimmed.includes(":")) {
    try {
      const host = new URL(`http://[${trimmed}]`).hostname;
      return host.slice(1, -1);
    } catch {
      return undefined;
    }
  }
  return undefined;
}

// Cloud Run は X-Forwarded-For の右端に実クライアント IP を足す。左側は
// クライアントが自由に書けるため、右端の有効な IP だけを信頼する。
function clientIPFromHeaders(headers: Headers): string | undefined {
  const raw = headers.get("x-forwarded-for");
  if (!raw) return undefined;
  const entries = raw.split(",");
  for (let i = entries.length - 1; i >= 0; i--) {
    const ip = normalizeIP(entries[i]);
    if (ip) return ip;
  }
  return undefined;
}

class BodyTooLargeError extends Error {}

async function readBodyLimited(request: Request): Promise<ArrayBuffer | undefined> {
  if (request.method === "GET" || request.method === "HEAD") return undefined;
  const declared = Number(request.headers.get("content-length") ?? "");
  if (Number.isFinite(declared) && declared > MAX_BODY_BYTES) {
    throw new BodyTooLargeError();
  }
  if (!request.body) return new ArrayBuffer(0);

  const reader = request.body.getReader();
  let chunks: Uint8Array[] = [];
  let total = 0;
  let tooLarge = false;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > MAX_BODY_BYTES) {
      // 途中で cancel すると接続が切れて 413 を返せないため、残りは読み捨てる。
      // 上限は Cloud Run 側（32 MiB）で頭打ちになる。
      tooLarge = true;
      chunks = [];
      continue;
    }
    if (!tooLarge) chunks.push(value);
  }
  if (tooLarge) throw new BodyTooLargeError();

  const body = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return body.buffer;
}

const HOP_BY_HOP_HEADERS = [
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
  "host",
];

export async function proxyRequest(request: Request): Promise<Response> {
  const incoming = new URL(request.url);
  const upstreamBase = apiBaseUrlFromEnv();
  const upstream = new URL(`${upstreamBase}${incoming.pathname}${incoming.search}`);

  const headers = new Headers(request.headers);
  for (const name of HOP_BY_HOP_HEADERS) headers.delete(name);
  // 圧縮は中継で解凍されるため、上流には identity で返してもらう。
  headers.delete("accept-encoding");
  // 上流のホスト名を偽装しない。
  headers.delete("x-forwarded-host");
  // クライアントが付けた転送ヘッダーは捨て、実クライアント IP だけに正規化する。
  headers.delete("forwarded");
  headers.delete("x-real-ip");
  headers.delete(PROXY_SECRET_HEADER);
  headers.delete(CLIENT_IP_HEADER);
  const clientIP = clientIPFromHeaders(headers);
  if (clientIP) {
    // backend の Cloud Run は XFF の右端に front の IP を足すため、XFF だけでは
    // 全ブラウザが同じキーになる。共有鍵（internal-api-key）を付けて、backend に
    // 実ブラウザ IP を front 由来として信頼させる。鍵が無いローカルでは XFF だけ。
    headers.set("x-forwarded-for", clientIP);
    const proxySecret = process.env.INTERNAL_API_KEY?.trim();
    if (proxySecret) {
      headers.set(CLIENT_IP_HEADER, clientIP);
      headers.set(PROXY_SECRET_HEADER, proxySecret);
    }
  } else {
    headers.delete("x-forwarded-for");
  }

  const init: RequestInit = {
    method: request.method,
    headers,
    redirect: "manual",
  };
  try {
    init.body = await readBodyLimited(request);
  } catch (error) {
    if (error instanceof BodyTooLargeError) {
      return Response.json(
        { error: "request body too large" },
        { status: 413 },
      );
    }
    throw error;
  }
  // 認証付きの Cloud Run backend を呼ぶ場合だけ ID トークンを付ける。
  if (upstream.protocol === "https:" && !headers.has("authorization")) {
    const token = await backendIdToken(upstream.origin);
    if (token) headers.set("authorization", `Bearer ${token}`);
  }

  const response = await fetch(upstream, init);
  const outHeaders = new Headers();
  response.headers.forEach((value, name) => {
    if (name === "set-cookie" || name === "content-length" || name === "content-encoding") {
      return;
    }
    outHeaders.set(name, value);
  });
  // Set-Cookie は複数あり得るので 1 つずつ渡す。
  for (const cookie of response.headers.getSetCookie?.() ?? []) {
    outHeaders.append("set-cookie", cookie);
  }

  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers: outHeaders,
  });
}

export async function loader({ request }: Route.LoaderArgs) {
  return proxyRequest(request);
}

export async function action({ request }: Route.ActionArgs) {
  return proxyRequest(request);
}
