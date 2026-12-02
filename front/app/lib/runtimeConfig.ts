/**
 * 実行時に決まる設定。
 *
 * クラウド（Cloud Run）では backend の URL がデプロイごとに変わるため、
 * ビルド時に VITE_* を埋め込まず、サーバー起動時の環境変数から決める。
 * 優先順位: BACKEND_PUBLIC_URL（実行時）→ VITE_API_BASE_URL（実行時）
 * → VITE_API_BASE_URL（ビルド時に埋め込まれた値）→ 既定値。
 * - SSR: process.env を直接読む
 * - ブラウザ: サーバーが HTML に埋め込む window.__REMOTRACE_API_BASE_URL__
 * - /config.json でも同じ値を返す（確認・デバッグ用）
 */

const DEFAULT_API_BASE_URL = "http://localhost:8080";

declare global {
  interface Window {
    __REMOTRACE_API_BASE_URL__?: string;
  }
}

let cached: string | undefined;

function normalize(value: string): string {
  return value.replace(/\/$/, "");
}

interface ApiBaseUrlSources {
  runtime?: string;
  buildTime?: string;
}

/** 実行時・ビルド時の候補から API の公開 URL を決める（空や空白は飛ばす）。 */
export function resolveApiBaseUrl(sources: ApiBaseUrlSources): string {
  for (const candidate of [sources.runtime, sources.buildTime]) {
    const trimmed = candidate?.trim();
    if (trimmed) return normalize(trimmed);
  }
  return DEFAULT_API_BASE_URL;
}

function isLoopbackHost(hostname: string): boolean {
  return hostname === "localhost" || hostname === "127.0.0.1";
}

/**
 * ローカルで front を localhost / 127.0.0.1 のどちらから開いても、
 * API と Cookie のホストを画面側に合わせる（別ホスト扱いでログインが切れないように）。
 */
export function alignApiHost(
  base: string,
  pageHostname: string | undefined,
): string {
  if (!pageHostname || !isLoopbackHost(pageHostname)) return base;
  let url: URL;
  try {
    url = new URL(base);
  } catch {
    return base;
  }
  if (!isLoopbackHost(url.hostname) || url.hostname === pageHostname) {
    return base;
  }
  url.hostname = pageHostname;
  return normalize(url.toString());
}

/** Vite がビルド時に埋め込む値（無ければ undefined）。 */
function buildTimeApiBaseUrl(): string | undefined {
  return import.meta.env?.VITE_API_BASE_URL;
}

/** サーバー側で環境変数から API の公開 URL を決める。 */
export function apiBaseUrlFromEnv(): string {
  const runtime =
    typeof process !== "undefined" && process.env
      ? (process.env.BACKEND_PUBLIC_URL ?? process.env.VITE_API_BASE_URL)
      : undefined;
  return resolveApiBaseUrl({ runtime, buildTime: buildTimeApiBaseUrl() });
}

/** SSR / CSR の両方で使う API の公開 URL。 */
export function getApiBaseUrl(): string {
  if (cached) return cached;
  const pageHostname =
    typeof window !== "undefined" ? window.location.hostname : undefined;
  if (typeof window !== "undefined") {
    const injected = window.__REMOTRACE_API_BASE_URL__;
    if (injected) {
      cached = alignApiHost(normalize(injected), pageHostname);
      return cached;
    }
  }
  cached = alignApiHost(apiBaseUrlFromEnv(), pageHostname);
  return cached;
}

// <script> を途中で閉じさせない（HTML の文脈で安全に埋め込む）。
function escapeForInlineScript(json: string): string {
  return json
    .replace(/</g, "\\u003c")
    .replace(/>/g, "\\u003e")
    .replace(/&/g, "\\u0026")
    .replace(/\u2028/g, "\\u2028")
    .replace(/\u2029/g, "\\u2029");
}

/** サーバーが HTML に埋め込む script の中身。 */
export function apiBaseUrlScript(): string {
  return `window.__REMOTRACE_API_BASE_URL__=${escapeForInlineScript(
    JSON.stringify(getApiBaseUrl()),
  )};`;
}

/** テスト用。 */
export function setApiBaseUrl(value: string): void {
  cached = normalize(value);
}

/** テスト用。 */
export function resetApiBaseUrl(): void {
  cached = undefined;
}
