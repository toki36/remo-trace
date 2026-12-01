/**
 * Converts a failed API request into text for the error alert.
 * The API client throws an Error whose message is the server's error body;
 * fetch itself rejects with a TypeError when the server is unreachable.
 */
export function formatApiError(error: unknown): string {
  if (error instanceof TypeError) {
    return "サーバーに接続できませんでした";
  }
  if (error instanceof Error && error.message.trim() !== "") {
    return error.message.trim();
  }
  return "通信に失敗しました";
}
