import { apiBaseUrlFromEnv } from "~/lib/runtimeConfig";

/**
 * ブラウザ・確認用の実行時設定。値はサーバー起動時の環境変数から決まる。
 */
export function loader() {
  return new Response(JSON.stringify({ apiBaseUrl: apiBaseUrlFromEnv() }), {
    status: 200,
    headers: {
      "Content-Type": "application/json",
      "Cache-Control": "no-store",
    },
  });
}
