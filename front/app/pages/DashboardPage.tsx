import { Row, Space, Typography } from "antd";
import {
  DashboardOutlined,
  BulbOutlined,
  LinkOutlined,
  FileTextOutlined,
} from "@ant-design/icons";
import { useNavigate } from "react-router";
import { useMotions } from "~/hooks/useMotions";
import { useAppliances } from "~/hooks/useAppliances";
import { useBindings } from "~/hooks/useBindings";
import { useLogs } from "~/hooks/useLogs";
import { ApiErrorAlert } from "~/components/common/ApiErrorAlert";
import { SummaryCard } from "../components/dashboard/SummaryCard";
import { LogsTable } from "../components/dashboard/LogsTable";

const { Title } = Typography;

export function DashboardPage() {
  const navigate = useNavigate();
  const motionsQuery = useMotions();
  const appliancesQuery = useAppliances();
  const bindingsQuery = useBindings();
  const logsQuery = useLogs(100);

  const { data: motions = [], isLoading: motionsLoading } = motionsQuery;
  const { data: appliances = [], isLoading: appliancesLoading } =
    appliancesQuery;
  const { data: bindings = [], isLoading: bindingsLoading } = bindingsQuery;
  const { data: logs = [], isLoading: logsLoading } = logsQuery;

  const failures = [
    { label: "モーション", query: motionsQuery },
    { label: "家電", query: appliancesQuery },
    { label: "紐付け", query: bindingsQuery },
    { label: "操作ログ", query: logsQuery },
  ].filter((failure) => failure.query.isError);

  const retryFailed = () => {
    for (const failure of failures) {
      void failure.query.refetch();
    }
  };

  return (
    <Space direction="vertical" size="large" style={{ width: "100%" }}>
      {/* ページの主見出し。見た目を変えずに h1 を用意する。 */}
      <h1
        style={{
          position: "absolute",
          width: 1,
          height: 1,
          padding: 0,
          margin: -1,
          overflow: "hidden",
          clip: "rect(0 0 0 0)",
          whiteSpace: "nowrap",
          border: 0,
        }}
      >
        Dashboard
      </h1>
      {failures.length > 0 && (
        <ApiErrorAlert
          title={
            failures.length === 4
              ? "データを取得できませんでした"
              : `一部のデータを取得できませんでした（${failures
                  .map((failure) => failure.label)
                  .join("、")}）`
          }
          error={failures[0].query.error}
          onRetry={retryFailed}
          retrying={failures.some((failure) => failure.query.isFetching)}
        />
      )}
      {/* Summary Cards */}
      <Row gutter={[16, 16]}>
        <SummaryCard
          title="Motions"
          value={motions.length}
          icon={<DashboardOutlined />}
          onClick={() => navigate("/motions")}
          loading={motionsLoading}
        />
        <SummaryCard
          title="Devices"
          value={appliances.length}
          icon={<BulbOutlined />}
          onClick={() => navigate("/devices")}
          loading={appliancesLoading}
        />
        <SummaryCard
          title="Bindings"
          value={bindings.length}
          icon={<LinkOutlined />}
          onClick={() => navigate("/bindings")}
          loading={bindingsLoading}
        />
        <SummaryCard
          title="Recent Logs"
          value={logs.length}
          icon={<FileTextOutlined />}
          onClick={() => navigate("/logs")}
          loading={logsLoading}
        />
      </Row>

      {/* Recent Logs */}
      <div>
        <Title level={2} style={{ fontSize: 20 }}>
          Recent Logs
        </Title>
        <LogsTable logs={logs} loading={logsLoading} />
      </div>
    </Space>
  );
}
