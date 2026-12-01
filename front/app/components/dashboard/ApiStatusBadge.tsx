import { Badge, Space, Typography } from "antd";
import { useApiHealth } from "~/hooks/useApiHealth";
import { getApiBaseUrl } from "~/services/backendApiClient";

const { Text } = Typography;

export function ApiStatusBadge() {
  const apiBaseUrl = getApiBaseUrl();
  const health = useApiHealth();
  // useApiHealth refetches every 10 seconds and reports errors instead of
  // throwing, so a stopped backend only turns the badge offline.
  const online = !health.isError && health.data?.status === "ok";

  return (
    <Space>
      <Badge
        status={online ? "success" : "error"}
        text={online ? "オンライン" : "オフライン"}
      />
      <Text type="secondary" style={{ fontSize: 12 }}>
        {apiBaseUrl}
      </Text>
    </Space>
  );
}
