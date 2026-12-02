/**
 * Cloud Run の起動・ヘルスチェック用。本文を持たず 200 を返すだけ。
 */
export function loader() {
  return new Response(JSON.stringify({ status: "ok" }), {
    status: 200,
    headers: {
      "Content-Type": "application/json",
      "Cache-Control": "no-store",
    },
  });
}
