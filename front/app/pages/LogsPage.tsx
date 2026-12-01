import { useEffect, useRef, useState } from "react";
import {
  Button,
  Descriptions,
  Drawer,
  Space,
  Table,
  Tag,
  Typography,
  message,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import dayjs from "dayjs";
import { BackToDashboard } from "~/components/common/BackToDashboard";
import { useLogs } from "~/hooks/useLogs";
import {
  appendOlderPageIfCurrent,
  hasMoreLogs,
  mergeLogWindow,
} from "~/lib/logs";

import { getLogs } from "~/services/backendApiClient";
import type { ActionLog } from "~/types/backendApi";

const { Title } = Typography;

const statusConfig: Record<string, { color: string; label: string }> = {
  SUCCESS: { color: "success", label: "成功" },
  FAILED: { color: "error", label: "失敗" },
  COOLING_DOWN: { color: "warning", label: "クールダウン" },
};

const columns: ColumnsType<ActionLog> = [
  {
    title: "Status",
    dataIndex: "status",
    key: "status",
    width: 120,
    render: (status: string) => {
      const cfg = statusConfig[status] ?? { color: "default", label: status };
      return <Tag color={cfg.color}>{cfg.label}</Tag>;
    },
  },
  {
    title: "Motion",
    key: "motion",
    render: (_: unknown, record: ActionLog) =>
      record.motionName ?? record.motionCode,
  },
  {
    title: "Action",
    key: "action",
    render: (_: unknown, record: ActionLog) =>
      record.actionName ?? record.actionId ?? "—",
  },
  {
    title: "Camera",
    key: "camera",
    render: (_: unknown, record: ActionLog) =>
      record.cameraName ?? record.cameraId,
  },
  {
    title: "Date",
    dataIndex: "detectedAt",
    key: "date",
    width: 180,
    render: (val: string) => dayjs(val).format("YYYY/MM/DD HH:mm:ss"),
  },
];

const LOG_PAGE_SIZE = 200;

export function LogsPage() {
  const { data: logs = [], isLoading } = useLogs(LOG_PAGE_SIZE);
  const [selectedLog, setSelectedLog] = useState<ActionLog | null>(null);
  const [displayedLogs, setDisplayedLogs] = useState<ActionLog[]>([]);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [reachedOldest, setReachedOldest] = useState(false);
  const displayedLogsRef = useRef<ActionLog[]>([]);
  const olderLoadedRef = useRef(false);

  const showLogs = (next: ActionLog[]) => {
    displayedLogsRef.current = next;
    setDisplayedLogs(next);
  };

  // Keep the displayed range contiguous when a refetch (or SSE update) shifts
  // the newest page while older pages are loaded. Without older pages the
  // newest 200-entry window is kept as it was.
  useEffect(() => {
    const current = displayedLogsRef.current;
    const win = mergeLogWindow(
      current,
      logs,
      olderLoadedRef.current,
    );
    if (win.resetOlder) {
      olderLoadedRef.current = false;
      setReachedOldest(false);
    }
    showLogs(win.logs);
    // showLogs only mirrors state into a ref, so the effect depends on logs.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [logs]);

  const lastLogId = displayedLogs[displayedLogs.length - 1]?.id;
  const canLoadOlder = displayedLogs.length >= LOG_PAGE_SIZE;

  const loadOlder = async () => {
    if (!lastLogId || loadingOlder) return;
    setLoadingOlder(true);
    try {
      let from: string | undefined = lastLogId;
      for (let attempt = 0; attempt < 2 && from; attempt += 1) {
        const older = await getLogs({
          limit: LOG_PAGE_SIZE,
          before: from,
        });
        const current = displayedLogsRef.current;
        const next = appendOlderPageIfCurrent(current, from, older);
        if (next) {
          if (older.length > 0) olderLoadedRef.current = true;
          showLogs(next);
          setReachedOldest(!hasMoreLogs(older.length, LOG_PAGE_SIZE));
          return;
        }
        // The newest page moved while the request was in flight: retry from
        // the current tail so the appended range stays contiguous.
        from = current[current.length - 1]?.id;
      }
    } catch (error) {
      message.error(
        error instanceof Error
          ? error.message
          : "古い操作ログを取得できませんでした",
      );
    } finally {
      setLoadingOlder(false);
    }
  };

  return (
    <Space direction="vertical" size="middle" style={{ width: "100%" }}>
      <BackToDashboard />
      <Title level={3} style={{ margin: 0 }}>
        Action Logs
      </Title>
      <Table
        columns={columns}
        dataSource={displayedLogs}
        rowKey="id"
        loading={isLoading}
        pagination={{ pageSize: 50, showSizeChanger: false }}
        size="middle"
        footer={() => {
          if (isLoading) return null;
          if (!canLoadOlder || reachedOldest) {
            return (
              <Typography.Text type="secondary">
                これより古い操作ログはありません
              </Typography.Text>
            );
          }
          return (
            <Button block loading={loadingOlder} onClick={() => void loadOlder()}>
              さらに読み込む
            </Button>
          );
        }}
        onRow={(record) => ({
          onClick: () => setSelectedLog(record),
          onKeyDown: (event) => {
            if (event.key !== "Enter" && event.key !== " ") return;
            event.preventDefault();
            setSelectedLog(record);
          },
          tabIndex: 0,
          "aria-label": `${record.motionName ?? record.motionCode} の操作ログ詳細を開く`,
          style: { cursor: "pointer" },
        })}
      />
      <Drawer
        title="Log Detail"
        open={!!selectedLog}
        onClose={() => setSelectedLog(null)}
        width={480}
      >
        {selectedLog && (
          <Descriptions column={1} bordered size="small">
            <Descriptions.Item label="ID">{selectedLog.id}</Descriptions.Item>
            <Descriptions.Item label="Event ID">
              {selectedLog.eventId}
            </Descriptions.Item>
            <Descriptions.Item label="Camera">
              {selectedLog.cameraName ?? selectedLog.cameraId}
            </Descriptions.Item>
            <Descriptions.Item label="Motion">
              {selectedLog.motionName ?? selectedLog.motionCode}
            </Descriptions.Item>
            <Descriptions.Item label="Action">
              {selectedLog.actionName ?? selectedLog.actionId ?? "—"}
            </Descriptions.Item>
            <Descriptions.Item label="Status">
              <Tag
                color={
                  statusConfig[selectedLog.status]?.color ?? "default"
                }
              >
                {statusConfig[selectedLog.status]?.label ?? selectedLog.status}
              </Tag>
            </Descriptions.Item>
            <Descriptions.Item label="Confidence">—</Descriptions.Item>
            <Descriptions.Item label="Error Message">
              {selectedLog.errorMessage ?? "—"}
            </Descriptions.Item>
            <Descriptions.Item label="Detected At">
              {dayjs(selectedLog.detectedAt).format("YYYY/MM/DD HH:mm:ss")}
            </Descriptions.Item>
          </Descriptions>
        )}
      </Drawer>
    </Space>
  );
}
