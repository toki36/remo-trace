/**
 * `/live` ページの接続管理。
 *
 * - backend から 60 秒の視聴トークンを取り、認識サービスの /preview へつなぐ
 * - 映像が届かないときは「映像待ち」、切れたときは指数バックオフで再接続
 * - 受信は最新フレームだけを残し、古い画像 URL は解放する
 */

import { useEffect, useRef, useState } from "react";

import { createPreviewToken } from "~/services/backendApiClient";
import type { PreviewMetaMessage, PreviewToken } from "~/types/backendApi";
import { nextReconnectDelay, parsePreviewMessage, previewProtocols } from "~/lib/livePreview";

export type LiveStatus =
  | "connecting"
  | "live"
  | "waiting"
  | "retrying"
  | "error"
  | "blocked";

/** JPEG とそのフレームの骨格メタデータの組。画像を描いた時点で骨格も描く。 */
export interface LiveFrame {
  url: string;
  meta: PreviewMetaMessage | null;
}

export interface LivePreviewState {
  status: LiveStatus;
  message: string | null;
  frame: LiveFrame | null;
  fps: number;
  lastFrameAt: number | null;
}

export interface LivePreview extends LivePreviewState {
  /** 手動の再接続。視聴枠が埋まっていたり、自動再接続を止めたあとに使う。 */
  reconnect: () => void;
}

const INITIAL: LivePreviewState = {
  status: "connecting",
  message: null,
  frame: null,
  fps: 0,
  lastFrameAt: null,
};

const STALE_AFTER_MS = 3_000;
const FPS_WINDOW_MS = 2_000;
/** フレームを1枚も受け取れない接続の連続失敗。これを超えたら自動再接続を止める。 */
const FAILURE_LIMIT = 3;
const BLOCKED_MESSAGE =
  "接続できませんでした。視聴枠（同時4人）が埋まっている可能性があります。他のタブや端末のライブ表示を閉じてから「再接続」を押してください。";

function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message) return error.message;
  return "プレビューを開始できません";
}

function httpStatus(error: unknown): number | undefined {
  if (typeof error === "object" && error !== null && "status" in error) {
    const status = (error as { status?: unknown }).status;
    return typeof status === "number" ? status : undefined;
  }
  return undefined;
}

export function useLivePreview(): LivePreview {
  const [state, setState] = useState<LivePreviewState>(INITIAL);
  const reconnectRef = useRef<() => void>(() => {});

  useEffect(() => {
    let disposed = false;
    let socket: WebSocket | null = null;
    let retryTimer: ReturnType<typeof setTimeout> | null = null;
    let attempt = 0;
    // フレームを1枚も受け取れないまま切れた接続の連続回数。フレームが届けば戻す。
    let failures = 0;
    let receivedFrame = false;
    let objectUrl: string | null = null;
    let pendingMeta: PreviewMetaMessage | null = null;
    let lastFrameAt = 0;
    let frameTimes: number[] = [];

    const update = (patch: Partial<LivePreviewState>) => {
      if (disposed) return;
      setState((previous) => ({ ...previous, ...patch }));
    };

    const scheduleReconnect = (message: string) => {
      if (disposed) return;
      attempt += 1;
      update({ status: "retrying", message });
      retryTimer = setTimeout(() => {
        void connect();
      }, nextReconnectDelay(attempt));
    };

    const blockAfterFailures = (): boolean => {
      if (!disposed && failures >= FAILURE_LIMIT) {
        update({ status: "blocked", message: BLOCKED_MESSAGE });
        return true;
      }
      return false;
    };

    // フレームを受け取れない接続の失敗。続けて失敗したら自動再接続を止める。
    const failWithoutFrame = (message: string) => {
      if (disposed) return;
      failures += 1;
      if (blockAfterFailures()) return;
      scheduleReconnect(message);
    };

    const handleText = (raw: string) => {
      const message = parsePreviewMessage(raw);
      if (message === null) return;
      if (message.type === "meta") {
        // 画像が届くまで骨格は描かない。直後のバイナリと組にして state へ入れる。
        pendingMeta = message;
      } else if (message.state === "waiting") {
        update({ status: "waiting", message: "映像待ち" });
      }
    };

    const handleFrame = (blob: Blob) => {
      const now = Date.now();
      lastFrameAt = now;
      frameTimes = frameTimes.filter((time) => now - time < FPS_WINDOW_MS);
      frameTimes.push(now);
      const previous = objectUrl;
      objectUrl = URL.createObjectURL(blob);
      // この JPEG に対応するメタデータだけを組にする（後続のメタデータとは混ぜない）。
      const meta = pendingMeta;
      pendingMeta = null;
      update({
        status: "live",
        message: null,
        frame: { url: objectUrl, meta },
        fps: Math.round((frameTimes.length / (FPS_WINDOW_MS / 1_000)) * 10) / 10,
        lastFrameAt: now,
      });
      // 表示中の img が読み終わるまで、前の URL は少し残す。
      if (previous) setTimeout(() => URL.revokeObjectURL(previous), 1_000);
    };

    const connect = async () => {
      if (disposed) return;
      receivedFrame = false;
      update({ status: "connecting", message: null });
      let token: PreviewToken;
      try {
        token = await createPreviewToken();
      } catch (error) {
        const status = httpStatus(error);
        if (status === 401 || status === 503) {
          update({ status: "error", message: errorMessage(error) });
          return;
        }
        failWithoutFrame("プレビューに接続できません。再接続します");
        return;
      }
      if (disposed) return;

      let nextSocket: WebSocket;
      try {
        nextSocket = new WebSocket(token.url, previewProtocols(token.token));
      } catch {
        failWithoutFrame("プレビューに接続できません。再接続します");
        return;
      }
      socket = nextSocket;
      nextSocket.binaryType = "blob";

      nextSocket.onopen = () => {
        if (disposed) return;
        update({ status: "waiting", message: "映像待ち" });
      };
      nextSocket.onmessage = (event) => {
        if (disposed) return;
        if (typeof event.data === "string") {
          handleText(event.data);
        } else if (event.data instanceof Blob) {
          // 最初のフレームが届いてからバックオフと連続失敗の回数を戻す
          // （開いてすぐ切れる場合に再接続を連打しない）。
          attempt = 0;
          failures = 0;
          receivedFrame = true;
          handleFrame(event.data);
        }
      };
      nextSocket.onclose = () => {
        if (disposed) return;
        // 手動の再接続で置き換えた古い接続の close は数えない。
        if (socket !== nextSocket) return;
        socket = null;
        if (receivedFrame) {
          failures = 0;
          scheduleReconnect("接続が切れました。再接続します");
          return;
        }
        failWithoutFrame("接続が切れました。再接続します");
      };
      nextSocket.onerror = () => {
        // 続けて onclose が来るので、ここでは何もしない。
      };
    };

    const reconnect = () => {
      if (disposed) return;
      if (retryTimer) {
        clearTimeout(retryTimer);
        retryTimer = null;
      }
      // 古い接続は閉じる。socket を先に外し、その onclose は数えない。
      const stale = socket;
      socket = null;
      stale?.close();
      attempt = 0;
      failures = 0;
      void connect();
    };
    reconnectRef.current = reconnect;

    void connect();

    const ticker = setInterval(() => {
      if (disposed || !lastFrameAt) return;
      setState((previous) => {
        if (previous.status === "live" && Date.now() - lastFrameAt > STALE_AFTER_MS) {
          return { ...previous, status: "waiting", message: "映像待ち" };
        }
        return previous;
      });
    }, 1_000);

    return () => {
      disposed = true;
      clearInterval(ticker);
      if (retryTimer) clearTimeout(retryTimer);
      socket?.close();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, []);

  return { ...state, reconnect: () => reconnectRef.current() };
}
