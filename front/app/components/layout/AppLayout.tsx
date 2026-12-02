import { useEffect, useState } from "react";
import { Outlet } from "react-router";
import { Layout, theme } from "antd";
import { useQuery } from "@tanstack/react-query";
import { Sidebar } from "./Sidebar";
import { Header } from "./Header";
import { getSession } from "~/services/backendApiClient";
import { redirectToLogin } from "~/lib/auth";

const { Sider, Content } = Layout;

export default function AppLayout() {
  const [collapsed, setCollapsed] = useState(false);
  const { token } = theme.useToken();
  const session = useQuery({
    queryKey: ["session"],
    queryFn: getSession,
    retry: false,
    staleTime: 60_000,
  });

  // ログインしていない、またはセッションが切れたらログイン画面へ戻す。
  useEffect(() => {
    if (session.data && !session.data.authenticated) {
      redirectToLogin();
    }
  }, [session.data]);

  return (
    <Layout style={{ minHeight: "100vh" }}>
      <a href="#main-content" className="skip-link">
        本文へスキップ
      </a>
      <Header />
      <Layout style={{ flex: 1, minHeight: 0 }}>
        <Sider
          collapsible
          collapsed={collapsed}
          onCollapse={setCollapsed}
          breakpoint="lg"
          theme="dark"
          width={240}
          style={{
            borderRight: `1px solid ${token.colorBorderSecondary}`,
          }}
        >
          <Sidebar />
        </Sider>
        <Content
          id="main-content"
          tabIndex={-1}
          style={{
            padding: 48,
            background: token.colorBgLayout,
            overflow: "auto",
          }}
        >
          <Outlet />
        </Content>
      </Layout>
    </Layout>
  );
}
