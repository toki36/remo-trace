import type { ExecuteActionResponse } from "~/types/backendApi";

export interface ExecutionNotice {
  level: "success" | "info";
  text: string;
}

/** 実行結果を、送信完了（success）とキュー受付（info）に分ける。 */
export function executionNotice(
  result: ExecuteActionResponse,
  actionName: string,
): ExecutionNotice {
  if (result.queued) {
    return {
      level: "info",
      text:
        result.message ??
        `「${actionName}」を中継役のキューに保存しました（まだ送信は完了していません）`,
    };
  }
  return { level: "success", text: `「${actionName}」を送信しました` };
}
