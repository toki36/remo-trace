import { useState } from "react";
import {
  Button,
  Card,
  message,
  Popconfirm,
  Space,
  Switch,
  Table,
  Typography,
} from "antd";
import { PlusOutlined } from "@ant-design/icons";
import type { ColumnsType } from "antd/es/table";
import {
  useBindings,
  useCreateBinding,
  useDeleteBinding,
  useUpdateBinding,
} from "~/hooks/useBindings";
import { useMotions } from "~/hooks/useMotions";
import { useActions } from "~/hooks/useActions";
import { useAppliances } from "~/hooks/useAppliances";
import { NewMotionModal } from "./NewMotionModal";
import { ApplianceStatusTag } from "~/components/appliance/ApplianceStatusTag";
import type { MotionBinding, Appliance, Motion, Action } from "~/types/backendApi";

interface BindingRow {
  key: string;
  binding: MotionBinding;
  appliance?: Appliance;
  motion?: Motion;
  action?: Action;
}

interface DeviceBindingPanelProps {
  appliances: Appliance[];
  motions: Motion[];
  actions: Action[];
  bindings: MotionBinding[];
  loading?: boolean;
}

export function DeviceBindingPanel({
  appliances,
  motions,
  actions,
  bindings,
  loading,
}: DeviceBindingPanelProps) {
  const [modalOpen, setModalOpen] = useState(false);
  const deleteMutation = useDeleteBinding();
  const updateMutation = useUpdateBinding();

  const bindingRows: BindingRow[] = bindings.map((b) => ({
    key: b.id,
    binding: b,
    motion: motions.find((m) => m.id === b.motionId),
    action: actions.find((a) => a.id === b.actionId),
    appliance: appliances.find((a) =>
      actions.find((ac) => ac.id === b.actionId && ac.applianceId === a.id),
    ),
  }));

  const deviceColumns: ColumnsType<Appliance> = [
    { title: "Title", dataIndex: "name", key: "name" },
    {
      title: "Status",
      key: "status",
      render: (_: unknown, record: Appliance) => (
        <ApplianceStatusTag applianceId={record.id} />
      ),
    },
  ];

  const bindingColumns: ColumnsType<BindingRow> = [
    {
      title: "Device title",
      dataIndex: ["appliance", "name"],
      key: "device",
      render: (_: unknown, row: BindingRow) =>
        row.appliance?.name ?? row.binding.actionId,
    },
    {
      title: "Status",
      key: "status",
      width: 140,
      render: (_: unknown, row: BindingRow) => (
        <Popconfirm
          title={
            row.binding.isEnabled
              ? "この紐付けを無効にしますか？"
              : "この紐付けを有効にしますか？"
          }
          onConfirm={async () => {
            try {
              await updateMutation.mutateAsync({
                bindingId: row.binding.id,
                isEnabled: !row.binding.isEnabled,
              });
              message.success(
                row.binding.isEnabled
                  ? "紐付けを無効にしました"
                  : "紐付けを有効にしました",
              );
            } catch (error) {
              message.error(
                error instanceof Error
                  ? error.message
                  : "紐付けの更新に失敗しました",
              );
            }
          }}
        >
          <Switch
            checked={row.binding.isEnabled}
            checkedChildren="有効"
            unCheckedChildren="無効"
            loading={updateMutation.isPending}
          />
        </Popconfirm>
      ),
    },
    {
      title: "Bound Motion",
      key: "motion",
      render: (_: unknown, row: BindingRow) =>
        row.motion?.name ?? row.binding.motionId,
    },
    {
      title: "Del",
      key: "del",
      width: 80,
      render: (_: unknown, row: BindingRow) => (
        <Popconfirm
          title="この紐付けを削除しますか？"
          onConfirm={async () => {
            try {
              await deleteMutation.mutateAsync(row.binding.id);
              message.success("バインディングを削除しました");
            } catch (error) {
              message.error(
                error instanceof Error
                  ? error.message
                  : "バインディングの削除に失敗しました",
              );
            }
          }}
        >
          <Button danger size="small" loading={deleteMutation.isPending}>
            削除
          </Button>
        </Popconfirm>
      ),
    },
  ];

  return (
    <Space direction="vertical" size="middle" style={{ width: "100%" }}>
      <Card title="Devices" size="small">
        <Table
          columns={deviceColumns}
          dataSource={appliances}
          rowKey="id"
          pagination={false}
          size="small"
          loading={loading}
        />
      </Card>

      <Card
        title="Bindings"
        size="small"
        extra={
          <Button
            type="primary"
            size="small"
            icon={<PlusOutlined />}
            onClick={() => setModalOpen(true)}
          >
            New Motion
          </Button>
        }
      >
        <Table
          columns={bindingColumns}
          dataSource={bindingRows}
          rowKey="key"
          pagination={false}
          size="small"
          loading={loading}
        />
      </Card>

      <NewMotionModal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        motions={motions}
        actions={actions}
        appliances={appliances}
      />
    </Space>
  );
}
