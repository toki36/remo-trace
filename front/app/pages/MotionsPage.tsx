import { useRef, useState } from "react";
import { Button, Modal, Space, Switch, Table, Typography, message } from "antd";
import { PlayCircleOutlined } from "@ant-design/icons";
import type { ColumnsType } from "antd/es/table";
import { ApiErrorAlert } from "~/components/common/ApiErrorAlert";
import { BackToDashboard } from "~/components/common/BackToDashboard";
import { getMotionClip, MotionPreview, MotionThumb } from "~/components/motion-preview";
import { useMotions, useUpdateMotionEnabled } from "~/hooks/useMotions";
import type { Motion } from "~/types/backendApi";

const { Title, Text } = Typography;

export function MotionsPage() {
  const {
    data: motions = [],
    isLoading,
    isError,
    error,
    refetch,
    isFetching,
  } = useMotions();
  const updateMotion = useUpdateMotionEnabled();
  const [previewMotion, setPreviewMotion] = useState<Motion | null>(null);
  const [pendingIds, setPendingIds] = useState<Set<string>>(new Set());
  // 同じ行の二重送信を同期的に止める。表示用の state とは別に持つ。
  const pendingRef = useRef<Set<string>>(new Set());

  const previewClip = previewMotion ? getMotionClip(previewMotion.code) : undefined;

  const toggleMotion = async (motion: Motion, isEnabled: boolean) => {
    if (pendingRef.current.has(motion.id)) return;
    pendingRef.current.add(motion.id);
    setPendingIds(new Set(pendingRef.current));
    try {
      await updateMotion.mutateAsync({ motionId: motion.id, isEnabled });
    } catch (mutationError) {
      message.error(
        `${motion.name} を切り替えられませんでした: ${
          mutationError instanceof Error
            ? mutationError.message
            : String(mutationError)
        }`,
      );
    } finally {
      pendingRef.current.delete(motion.id);
      setPendingIds(new Set(pendingRef.current));
    }
  };

  const columns: ColumnsType<Motion> = [
    {
      title: "Preview",
      key: "preview",
      width: 120,
      render: (_: unknown, motion: Motion) => {
        const clip = getMotionClip(motion.code);
        return (
          <Space size="small" align="center">
            <MotionThumb clip={clip} width={44} />
            <Button
              type="text"
              size="small"
              icon={<PlayCircleOutlined />}
              disabled={!clip}
              onClick={() => setPreviewMotion(motion)}
              aria-label={`${motion.name} の3Dプレビューを再生`}
            />
          </Space>
        );
      },
    },
    {
      title: "Name",
      dataIndex: "name",
      key: "name",
      width: 200,
    },
    {
      title: "Code",
      dataIndex: "code",
      key: "code",
      width: 240,
    },
    {
      title: "Description",
      dataIndex: "description",
      key: "description",
    },
    {
      title: "判定",
      key: "isEnabled",
      width: 110,
      render: (_: unknown, motion: Motion) => (
        <Switch
          checked={motion.isEnabled}
          loading={pendingIds.has(motion.id)}
          disabled={pendingIds.has(motion.id)}
          onChange={(checked) => void toggleMotion(motion, checked)}
          aria-label={`${motion.name} の判定を${motion.isEnabled ? "オフ" : "オン"}にする`}
        />
      ),
    },
  ];

  return (
    <Space direction="vertical" size="middle" style={{ width: "100%" }}>
      <BackToDashboard />
      <Title level={1} style={{ margin: 0, fontSize: 24 }}>
        Motions
      </Title>
      {isError && (
        <ApiErrorAlert
          error={error}
          onRetry={() => void refetch()}
          retrying={isFetching}
        />
      )}
      <Text type="secondary">
        オフにすると、そのモーションは認識されず、操作ログにも残りません（反映まで最大30秒ほど）。
      </Text>
      <Table
        columns={columns}
        dataSource={motions}
        rowKey="id"
        loading={isLoading}
        pagination={false}
        size="middle"
      />

      <Modal
        open={previewMotion !== null}
        title={previewMotion ? `${previewMotion.name} (${previewMotion.code})` : ""}
        footer={null}
        width={520}
        onCancel={() => setPreviewMotion(null)}
        destroyOnHidden
      >
        {previewMotion && (
          <Space direction="vertical" size="small" style={{ width: "100%" }}>
            {previewClip ? (
              <MotionPreview clip={previewClip} height={360} />
            ) : (
              <MotionThumb clip={undefined} width={120} />
            )}
            <Text type="secondary">{previewMotion.description}</Text>
          </Space>
        )}
      </Modal>
    </Space>
  );
}
