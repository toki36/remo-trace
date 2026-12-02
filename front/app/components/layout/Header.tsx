import { Button, Layout, Space, theme } from "antd";
import { LogoutOutlined } from "@ant-design/icons";
import { useQuery } from "@tanstack/react-query";
import { ApiStatusBadge } from "../dashboard/ApiStatusBadge";
import { getSession, logout } from "~/services/backendApiClient";

const { Header: AntHeader } = Layout;

export function Header() {
  const { token } = theme.useToken();
  const session = useQuery({
    queryKey: ["session"],
    queryFn: getSession,
    retry: false,
    staleTime: 60_000,
  });

  const onLogout = async () => {
    try {
      await logout();
    } catch {
      // セッションが既に切れていてもログイン画面へは戻す。
    }
    window.location.assign("/login");
  };

  return (
    <AntHeader
      style={{
        background: token.colorBgContainer,
        padding: "0 24px",
        display: "flex",
        alignItems: "center",
        justifyContent: "space-between",
        borderBottom: `1px solid ${token.colorBorderSecondary}`,
      }}
    >
      <img
        src="/remo-trace-logo.png"
        alt="Remo-Trace"
        style={{ display: "block", width: 150, height: "auto" }}
      />
      <Space size="middle">
        <ApiStatusBadge />
        {session.data?.authEnabled === false ? null : (
          <Button icon={<LogoutOutlined />} onClick={onLogout}>
            ログアウト
          </Button>
        )}
      </Space>
    </AntHeader>
  );
}
