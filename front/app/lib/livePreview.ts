/**
 * ライブプレビューの純粋な道具。
 *
 * WebSocket の接続そのものは `useLivePreview` が持ち、ここでは
 * - 視聴トークンをサブプロトコルとして渡す形
 * - 再接続の待ち時間
 * - 受信メッセージの検査
 * - 骨格の線（21 点）のつなぎ方
 * だけを扱う。テストしやすくするため副作用を持たない。
 */

import type {
  PreviewHand,
  PreviewMessage,
  PreviewMetaMessage,
  PreviewMotion,
} from "~/types/backendApi";

export const PREVIEW_SUBPROTOCOL = "remo-preview.v1";

const TOKEN_PATTERN = /^v1\.\d{1,12}\.[0-9a-f]{64}$/;

/** ブラウザが提示するサブプロトコル。鍵は 2 番目に置き、URL には出さない。 */
export function previewProtocols(token: string): string[] {
  if (!TOKEN_PATTERN.test(token)) {
    throw new Error("視聴トークンの形式が不正です");
  }
  return [PREVIEW_SUBPROTOCOL, token];
}

/** 再接続の待ち時間。1 秒から始めて最大 30 秒。 */
export function nextReconnectDelay(attempt: number): number {
  const step = Math.max(1, Math.floor(attempt));
  return Math.min(30_000, 1_000 * 2 ** (step - 1));
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function isHand(value: unknown): value is PreviewHand {
  if (!isRecord(value)) return false;
  if (typeof value.handedness !== "string") return false;
  if (!Array.isArray(value.landmarks)) return false;
  return value.landmarks.every(
    (point) =>
      isRecord(point) &&
      typeof point.x === "number" &&
      typeof point.y === "number",
  );
}

/** 受信した文字列を検証する。知らない形は null（画面は無視する）。 */
export function parsePreviewMessage(raw: string): PreviewMessage | null {
  let value: unknown;
  try {
    value = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!isRecord(value) || typeof value.type !== "string") return null;

  if (value.type === "status") {
    if (typeof value.state !== "string") return null;
    return { type: "status", state: value.state };
  }

  if (value.type === "meta") {
    if (
      typeof value.seq !== "number" ||
      typeof value.capturedAt !== "string" ||
      typeof value.width !== "number" ||
      typeof value.height !== "number" ||
      !Array.isArray(value.hands) ||
      !value.hands.every(isHand)
    ) {
      return null;
    }
    const rawMotion = value.motion;
    let motion: PreviewMotion | null = null;
    if (rawMotion !== null) {
      if (
        !isRecord(rawMotion) ||
        typeof rawMotion.code !== "string" ||
        typeof rawMotion.confidence !== "number" ||
        typeof rawMotion.detectedAt !== "string"
      ) {
        return null;
      }
      motion = {
        code: rawMotion.code,
        confidence: rawMotion.confidence,
        detectedAt: rawMotion.detectedAt,
      };
    }
    const meta: PreviewMetaMessage = {
      type: "meta",
      seq: value.seq,
      capturedAt: value.capturedAt,
      width: value.width,
      height: value.height,
      hands: value.hands,
      motion,
    };
    return meta;
  }

  return null;
}

/** MediaPipe Hands の 21 点のつなぎ方。 */
export const HAND_CONNECTIONS: ReadonlyArray<readonly [number, number]> = [
  [0, 1],
  [1, 2],
  [2, 3],
  [3, 4],
  [0, 5],
  [5, 6],
  [6, 7],
  [7, 8],
  [5, 9],
  [9, 10],
  [10, 11],
  [11, 12],
  [9, 13],
  [13, 14],
  [14, 15],
  [15, 16],
  [13, 17],
  [17, 18],
  [18, 19],
  [19, 20],
  [0, 17],
];

/** 骨格を描く。座標は画像に対する 0〜1 の正規化値。 */
export function drawHands(
  context: CanvasRenderingContext2D,
  hands: PreviewHand[],
  width: number,
  height: number,
): void {
  const lineWidth = Math.max(2, Math.round(width / 240));
  for (const hand of hands) {
    const color = hand.handedness === "Left" ? "#22d3ee" : "#fb923c";
    context.strokeStyle = color;
    context.fillStyle = color;
    context.lineWidth = lineWidth;
    context.lineCap = "round";
    for (const [from, to] of HAND_CONNECTIONS) {
      const a = hand.landmarks[from];
      const b = hand.landmarks[to];
      if (!a || !b) continue;
      context.beginPath();
      context.moveTo(a.x * width, a.y * height);
      context.lineTo(b.x * width, b.y * height);
      context.stroke();
    }
    for (const point of hand.landmarks) {
      context.beginPath();
      context.arc(point.x * width, point.y * height, lineWidth, 0, Math.PI * 2);
      context.fill();
    }
  }
}
