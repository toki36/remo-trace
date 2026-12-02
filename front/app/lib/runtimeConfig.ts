/**
 * 実行時に決まる設定。
 *
 * クラウド（Cloud Run）では front と backend が別のサービス URL になるため、
 * ブラウザから backend を直接叩くと Cookie が別サイト扱いになる。
 * そのためブラウザは常に front と同じオリジンの `/api`（front サーバーのプロキシ）を使い、
 * backend の URL は front サーバーだけが知る。
 * 優先順位: BACKEND_INTERNAL_URL → BACKEND_PUBLIC_URL → VITE_API_BASE_URL
 * → VITE_API_BASE_URL（ビルド時）→ 既定値。
 * - SSR: process.env を直接読む（プロキシと /config.json 用）
 * - ブラウザ: 常に同じオリジン（空文字）
 */

const DEFAULT_API_BASE_URL = "http://localhost:8080";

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

/** Vite がビルド時に埋め込む値（無ければ undefined）。 */
function buildTimeApiBaseUrl(): string | undefined {
  return import.meta.env?.VITE_API_BASE_URL;
}

/** サーバー側で環境変数から backend の URL を決める。 */
export function apiBaseUrlFromEnv(): string {
  const runtime =
    typeof process !== "undefined" && process.env
      ? (process.env.BACKEND_INTERNAL_URL ??
        process.env.BACKEND_PUBLIC_URL ??
        process.env.VITE_API_BASE_URL)
      : undefined;
  return resolveApiBaseUrl({ runtime, buildTime: buildTimeApiBaseUrl() });
}

/**
 * ブラウザと SSR の両方で使う API のベース。
 * ブラウザは同じオリジンの `/api` を使うため空文字を返す。
 */
export function getApiBaseUrl(): string {
  if (cached !== undefined) return cached;
  cached = typeof window !== "undefined" ? "" : apiBaseUrlFromEnv();
  return cached;
}

/** テスト用。 */
export function setApiBaseUrl(value: string): void {
  cached = normalize(value);
}

/** テスト用。 */
export function resetApiBaseUrl(): void {
  cached = undefined;
}
