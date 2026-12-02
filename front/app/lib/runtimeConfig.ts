/**
 * 実行時に決まる設定。
 *
 * クラウド（Cloud Run）では backend の URL がデプロイごとに変わるため、
 * ビルド時に VITE_* を埋め込まず、サーバー起動時の環境変数から決める。
 * - SSR: process.env.BACKEND_PUBLIC_URL（無ければ VITE_API_BASE_URL）
 * - ブラウザ: サーバーが HTML に埋め込む window.__REMOTRACE_API_BASE_URL__
 * - /config.json でも同じ値を返す（確認・デバッグ용）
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

/** サーバー側で環境変数から API の公開 URL を決める。 */
export function apiBaseUrlFromEnv(): string {
  const env =
    typeof process !== "undefined" && process.env
      ? (process.env.BACKEND_PUBLIC_URL ?? process.env.VITE_API_BASE_URL)
      : undefined;
  return normalize((env ?? "").trim() || DEFAULT_API_BASE_URL);
}

/** SSR / CSR の両方で使う API の公開 URL。 */
export function getApiBaseUrl(): string {
  if (cached) return cached;
  if (typeof window !== "undefined") {
    const injected = window.__REMOTRACE_API_BASE_URL__;
    if (injected) {
      cached = normalize(injected);
      return cached;
    }
  }
  cached = apiBaseUrlFromEnv();
  return cached;
}

/** サーバーが HTML に埋め込む値（JSON の文字列）。 */
export function apiBaseUrlScript(): string {
  return `window.__REMOTRACE_API_BASE_URL__=${JSON.stringify(getApiBaseUrl())};`;
}

/** テスト用。 */
export function setApiBaseUrl(value: string): void {
  cached = normalize(value);
}

/** テスト用。 */
export function resetApiBaseUrl(): void {
  cached = undefined;
}
