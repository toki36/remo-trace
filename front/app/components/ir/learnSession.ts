/** 赤外線学習モーダルの状態。 */
export type LearnPhase = "idle" | "starting" | "learning" | "captured" | "error";

/**
 * 画面を離れるときに停止すべき学習セッションの ID を返す。
 * learn/start 済みで、まだ終了していない（learning / captured）ときだけ返す。
 */
export function sessionToStop(
  sessionId: string | null,
  phase: LearnPhase,
): string | null {
  if (!sessionId) {
    return null;
  }
  return phase === "learning" || phase === "captured" ? sessionId : null;
}
