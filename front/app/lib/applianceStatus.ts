import type { ApplianceState } from "~/hooks/useApplianceState";

export type ApplianceStatusLabel = "オンライン" | "オフライン" | "確認中" | "不明";
export type ApplianceStatusColor = "success" | "error" | "default" | "processing";

export interface ApplianceStatus {
  label: ApplianceStatusLabel;
  color: ApplianceStatusColor;
  detail?: string;
}

const UNKNOWN: ApplianceStatus = { label: "不明", color: "default" };

/**
 * 一覧の機器状態を、バックエンドの /api/appliances/{id}/state の応答から決める。
 *
 * - 取得中: 確認中
 * - クエリ失敗・dry-run・no-action・状態不明: 不明（オフラインとは区別する）
 * - online=false（20404 など、バックエンドがオフラインと判断した状態）: オフライン
 * - 複数 switch は states を見て、既知の状態がすべて online ならオンライン。
 */
export function resolveApplianceStatus({
  state,
  isLoading,
  isError,
  error,
}: {
  state: ApplianceState | undefined;
  isLoading: boolean;
  isError: boolean;
  error?: Error | null;
}): ApplianceStatus {
  if (isLoading) {
    return { label: "確認中", color: "processing" };
  }
  if (isError || !state) {
    return { ...UNKNOWN, detail: error?.message };
  }
  if (state.states?.length) {
    const known = state.states.filter(
      (item) => item.source === "tuya" || item.source === "esp32-ir",
    );
    // 20404 などで確定したオフラインは、別 switch の取得エラーより優先する。
    if (known.some((item) => !item.online)) {
      return { label: "オフライン", color: "error" };
    }
    // オンラインの項目だけでも、トップレベルにエラーがあれば状態は確定しない。
    if (state.error) {
      return { ...UNKNOWN, detail: state.error };
    }
    if (
      known.length === 0 ||
      known.length !== state.states.length
    ) {
      return UNKNOWN;
    }
    return { label: "オンライン", color: "success" };
  }

  if (state.error) {
    return { ...UNKNOWN, detail: state.error };
  }
  if (state.source === "dry-run" || state.source === "no-action") {
    return UNKNOWN;
  }

  return state.online
    ? { label: "オンライン", color: "success" }
    : { label: "オフライン", color: "error" };
}
