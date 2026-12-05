import { Tag } from "antd";
import { useApplianceState } from "~/hooks/useApplianceState";
import { resolveApplianceStatus } from "~/lib/applianceStatus";

interface ApplianceStatusTagProps {
  applianceId: string;
}

/** 機器1台分の現在状態を取得して表示する。一覧の各行で使う。 */
export function ApplianceStatusTag({ applianceId }: ApplianceStatusTagProps) {
  const { data, isLoading, isError, error } = useApplianceState(applianceId);
  const status = resolveApplianceStatus({ state: data, isLoading, isError, error });

  return (
    <Tag color={status.color} title={status.detail}>
      {status.label}
    </Tag>
  );
}
