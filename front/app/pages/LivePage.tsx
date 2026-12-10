import { useEffect, useRef } from "react";
import { Alert, Button, Card, Space, Tag, Typography } from "antd";
import { VideoCameraOutlined } from "@ant-design/icons";

import { useLivePreview, type LiveStatus } from "~/hooks/useLivePreview";
import { useMotions } from "~/hooks/useMotions";
import { drawHands } from "~/lib/livePreview";
import type { PreviewMetaMessage } from "~/types/backendApi";

const { Title, Text } = Typography;

const STATUS_LABEL: Record<LiveStatus, { text: string; color: string }> = {
  connecting: { text: "接続中", color: "processing" },
  live: { text: "ライブ", color: "success" },
  waiting: { text: "映像待ち", color: "warning" },
  retrying: { text: "再接続中", color: "warning" },
  error: { text: "利用できません", color: "error" },
  blocked: { text: "接続できません", color: "warning" },
};

function formatTime(value: number | null): string {
  if (!value) return "—";
  return new Date(value).toLocaleTimeString();
}

function percent(confidence: number): string {
  return `${Math.round(confidence * 100)}%`;
}

export function LivePage() {
  const { status, message, frame, fps, lastFrameAt, reconnect } =
    useLivePreview();
  const { data: motions = [] } = useMotions();
  const imageRef = useRef<HTMLCanvasElement>(null);
  const overlayRef = useRef<HTMLCanvasElement>(null);

  // JPEG と骨格を組のまま受ける。画像を描けた時点で同じ組の骨格を描く。
  useEffect(() => {
    if (!frame) return;
    let cancelled = false;
    const image = new Image();
    image.onload = () => {
      if (cancelled) return;
      const canvas = imageRef.current;
      if (!canvas) return;
      canvas.width = image.naturalWidth;
      canvas.height = image.naturalHeight;
      canvas.getContext("2d")?.drawImage(image, 0, 0);
      drawOverlay(overlayRef.current, canvas.width, canvas.height, frame.meta);
    };
    image.src = frame.url;
    return () => {
      cancelled = true;
    };
  }, [frame]);

  const meta = frame?.meta ?? null;
  const motion = meta?.motion ?? null;
  const motionName =
    motions.find((candidate) => candidate.code === motion?.code)?.name ??
    motion?.code;
  const state = STATUS_LABEL[status];

  return (
    <Space direction="vertical" size="large" style={{ width: "100%" }}>
      <div>
        <Title level={2} style={{ marginBottom: 4 }}>
          <VideoCameraOutlined /> Live
        </Title>
        <Text type="secondary">
          カメラ映像に手の骨格と判定中のモーションを重ねて表示します。映像は保存しません。
        </Text>
      </div>

      {status === "error" && (
        <Alert
          type="error"
          showIcon
          message="ライブ表示を開始できません"
          description={
            message ??
            "サーバー側でライブ表示が有効になっていない可能性があります。"
          }
        />
      )}

      {status === "blocked" && (
        <Alert
          type="warning"
          showIcon
          message="ライブ表示に接続できません"
          description={message}
          action={
            <Button size="small" onClick={reconnect}>
              再接続
            </Button>
          }
        />
      )}

      <Card
        styles={{ body: { padding: 16 } }}
        title={
          <Space size="middle" wrap>
            <Tag color={state.color} data-testid="live-status">
              {state.text}
            </Tag>
            <Text>最終更新: {formatTime(lastFrameAt)}</Text>
            <Text>{fps.toFixed(1)} fps</Text>
            {motion && motionName && (
              <Text strong>
                判定: {motionName} {percent(motion.confidence)}
              </Text>
            )}
          </Space>
        }
      >
        <div
          style={{
            position: "relative",
            width: "100%",
            maxWidth: 960,
            margin: "0 auto",
            aspectRatio: "4 / 3",
            background: "#000",
            borderRadius: 8,
            overflow: "hidden",
          }}
        >
          <canvas
            ref={imageRef}
            role="img"
            aria-label="カメラ映像"
            data-testid="live-frame"
            style={{
              position: "absolute",
              inset: 0,
              width: "100%",
              height: "100%",
              objectFit: "contain",
            }}
          />
          <canvas
            ref={overlayRef}
            aria-hidden="true"
            data-testid="live-skeleton"
            style={{
              position: "absolute",
              inset: 0,
              width: "100%",
              height: "100%",
              objectFit: "contain",
              pointerEvents: "none",
            }}
          />
          {!frame && status !== "error" && status !== "blocked" && (
            <div
              style={{
                position: "absolute",
                inset: 0,
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                color: "rgba(255,255,255,0.75)",
                fontSize: 16,
              }}
            >
              {status === "connecting" ? "接続しています…" : "映像待ち"}
            </div>
          )}
        </div>
        {message && status !== "error" && status !== "blocked" && (
          <Text type="secondary" style={{ display: "block", marginTop: 12 }}>
            {message}
          </Text>
        )}
      </Card>
    </Space>
  );
}

function drawOverlay(
  canvas: HTMLCanvasElement | null,
  width: number,
  height: number,
  meta: PreviewMetaMessage | null,
): void {
  if (!canvas) return;
  if (width > 0 && height > 0) {
    canvas.width = width;
    canvas.height = height;
  }
  const context = canvas.getContext("2d");
  if (!context) return;
  context.clearRect(0, 0, canvas.width, canvas.height);
  if (meta && meta.hands.length > 0) {
    drawHands(context, meta.hands, canvas.width, canvas.height);
  }
}
