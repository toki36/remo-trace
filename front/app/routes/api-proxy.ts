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
