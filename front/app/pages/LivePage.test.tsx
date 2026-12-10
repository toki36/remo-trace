import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { LivePage } from "./LivePage";
import { setLoginNavigator } from "~/lib/auth";

const TOKEN = `v1.1765422000.${"a".repeat(64)}`;

class FakeWebSocket {
  static instances: FakeWebSocket[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: unknown }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  binaryType = "blob";

  constructor(
    readonly url: string,
    readonly protocols: string[],
  ) {
    FakeWebSocket.instances.push(this);
    queueMicrotask(() => this.onopen?.());
  }

  close() {
    this.onclose?.();
  }
}

const globals = globalThis as unknown as Record<string, unknown>;
const originalWebSocket = globals.WebSocket;
const originalFetch = globals.fetch;
const originalImage = globals.Image;

afterEach(() => {
  cleanup();
  FakeWebSocket.instances = [];
  globals.WebSocket = originalWebSocket;
  globals.fetch = originalFetch;
  globals.Image = originalImage;
});

function reply(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } },
  });
  queryClient.setQueryData(["motions"], []);
  render(
    <QueryClientProvider client={queryClient}>
      <LivePage />
    </QueryClientProvider>,
  );
}

test("LivePage はトークンを取り、視聴トークンをサブプロトコルで渡す", async () => {
  globals.WebSocket = FakeWebSocket;
  globals.fetch = async (input: unknown) => {
    const url = String(input);
    if (url.endsWith("/api/preview/token")) {
      return reply({
        token: TOKEN,
        url: "wss://recognition.example/preview",
        expiresAt: "2026-12-10T03:01:00Z",
        ttlSeconds: 60,
      });
    }
    return reply({ motions: [] });
  };

  renderPage();

  const status = await screen.findByTestId("live-status", undefined, { timeout: 3000 });
  await waitFor(() => assert.equal(status.textContent, "映像待ち"));
  assert.equal(FakeWebSocket.instances.length, 1);
  assert.equal(FakeWebSocket.instances[0]?.url, "wss://recognition.example/preview");
  assert.deepEqual(FakeWebSocket.instances[0]?.protocols, [
    "remo-preview.v1",
    TOKEN,
  ]);
  assert.match(screen.getByTestId("live-frame").getAttribute("aria-label") ?? "", /カメラ映像/);
});

test("LivePage はプレビュー無効（503）のときエラーを表示して再接続しない", async () => {
  globals.WebSocket = FakeWebSocket;
  globals.fetch = async () =>
    reply({ error: "live preview is not configured" }, 503);

  renderPage();

  await screen.findByText("ライブ表示を開始できません", undefined, { timeout: 3000 });
  assert.match(
    screen.getByTestId("live-status").textContent ?? "",
    /利用できません/,
  );
  assert.equal(FakeWebSocket.instances.length, 0);
});

test("LivePage はトークン取得が401のときログインへ移動し、再接続しない", async () => {
  let redirected = "";
  setLoginNavigator((url) => {
    redirected = url;
  });
  globals.WebSocket = FakeWebSocket;
  let tokenRequests = 0;
  globals.fetch = async (input: unknown) => {
    if (String(input).endsWith("/api/preview/token")) {
      tokenRequests += 1;
      return reply({ error: "login required" }, 401);
    }
    return reply({ motions: [] });
  };

  try {
    renderPage();

    await waitFor(() => assert.equal(redirected, "/login?next=%2F"), {
      timeout: 3000,
    });
    await screen.findByText("ライブ表示を開始できません", undefined, {
      timeout: 3000,
    });
    assert.match(
      screen.getByTestId("live-status").textContent ?? "",
      /利用できません/,
    );

    // 再接続する実装なら 1 秒後にトークンを取り直す。ここでは増えないこと。
    await new Promise((resolve) => setTimeout(resolve, 1100));
    assert.equal(tokenRequests, 1, "401 の後に視聴トークンを取り直した");
    assert.equal(FakeWebSocket.instances.length, 0);
  } finally {
    setLoginNavigator(undefined);
  }
});

test("LivePage はフレーム無しの接続失敗が続くと自動再接続を止め、理由と再接続ボタンを出す", async () => {
  globals.WebSocket = FakeWebSocket;
  globals.fetch = async (input: unknown) => {
    if (String(input).endsWith("/api/preview/token")) {
      return reply({
        token: TOKEN,
        url: "wss://recognition.example/preview",
        expiresAt: "2026-12-10T03:01:00Z",
        ttlSeconds: 60,
      });
    }
    return reply({ motions: [] });
  };

  renderPage();
  await waitFor(() => assert.equal(FakeWebSocket.instances.length, 1), {
    timeout: 3000,
  });

  // 5 人目がはじかれるときのように、開いてもフレームが来ずに切れる。
  FakeWebSocket.instances.at(-1)?.close();
  await waitFor(() => assert.equal(FakeWebSocket.instances.length, 2), {
    timeout: 3000,
  });
  FakeWebSocket.instances.at(-1)?.close();
  await waitFor(() => assert.equal(FakeWebSocket.instances.length, 3), {
    timeout: 5000,
  });
  FakeWebSocket.instances.at(-1)?.close();

  await screen.findByText("ライブ表示に接続できません", undefined, {
    timeout: 3000,
  });
  assert.match(
    screen.getByTestId("live-status").textContent ?? "",
    /接続できません/,
  );
  const blockedMessage = screen.getByText(/視聴できる人数の上限/).textContent ?? "";
  assert.match(blockedMessage, /他のタブ/);
  // 上限は PREVIEW_MAX_VIEWERS で変えられるため、固定の人数を出さない。
  assert.doesNotMatch(blockedMessage, /同時\d+人/);

  // 止めたあとは自動で再接続しない。
  await new Promise((resolve) => setTimeout(resolve, 1200));
  assert.equal(FakeWebSocket.instances.length, 3, "止めた後も再接続した");

  // 画面のボタンで手動の再接続ができる。
  fireEvent.click(screen.getByRole("button", { name: "再接続" }));
  await waitFor(() => assert.equal(FakeWebSocket.instances.length, 4), {
    timeout: 3000,
  });
  await waitFor(
    () =>
      assert.match(
        screen.getByTestId("live-status").textContent ?? "",
        /映像待ち/,
      ),
    { timeout: 3000 },
  );
});

test("LivePage はフレームを受け取った後の切断で連続失敗の回数を戻す", async () => {
  globals.WebSocket = FakeWebSocket;
  globals.fetch = async (input: unknown) => {
    if (String(input).endsWith("/api/preview/token")) {
      return reply({
        token: TOKEN,
        url: "wss://recognition.example/preview",
        expiresAt: "2026-12-10T03:01:00Z",
        ttlSeconds: 60,
      });
    }
    return reply({ motions: [] });
  };
  const originalCreateObjectURL = URL.createObjectURL;
  const originalRevokeObjectURL = URL.revokeObjectURL;
  URL.createObjectURL = () => "blob:preview";
  URL.revokeObjectURL = () => {};

  try {
    renderPage();
    await waitFor(() => assert.equal(FakeWebSocket.instances.length, 1), {
      timeout: 3000,
    });

    // 1 枚受信してから切れる。受信済みなので連続失敗には数えない。
    FakeWebSocket.instances[0]?.onmessage?.({ data: new Blob(["frame"]) });
    await waitFor(
      () =>
        assert.match(
          screen.getByTestId("live-status").textContent ?? "",
          /ライブ/,
        ),
      { timeout: 3000 },
    );
    FakeWebSocket.instances[0]?.close();

    await waitFor(() => assert.equal(FakeWebSocket.instances.length, 2), {
      timeout: 3000,
    });
    FakeWebSocket.instances.at(-1)?.close();
    await waitFor(() => assert.equal(FakeWebSocket.instances.length, 3), {
      timeout: 4000,
    });
    FakeWebSocket.instances.at(-1)?.close();

    // フレーム無しの失敗は 2 回目なので、まだ止めない（受信後に戻っている）。
    await new Promise((resolve) => setTimeout(resolve, 100));
    assert.match(
      screen.getByTestId("live-status").textContent ?? "",
      /再接続中/,
    );
    assert.equal(screen.queryByText("ライブ表示に接続できません"), null);
  } finally {
    URL.createObjectURL = originalCreateObjectURL;
    URL.revokeObjectURL = originalRevokeObjectURL;
  }
});

function metaMessage(seq: number, code: string) {
  return JSON.stringify({
    type: "meta",
    seq,
    capturedAt: "2026-12-10T03:00:00Z",
    width: 640,
    height: 480,
    hands: [
      {
        handedness: "Right",
        landmarks: Array.from({ length: 21 }, () => ({ x: 0.5, y: 0.5 })),
      },
    ],
    motion: {
      code,
      confidence: 0.9,
      detectedAt: "2026-12-10T03:00:00Z",
    },
  });
}

class RecordingContext {
  cleared = 0;
  strokes = 0;
  filled = 0;
  strokeStyle = "";
  fillStyle = "";
  lineWidth = 0;
  lineCap = "";
  clearRect() {
    this.cleared += 1;
  }
  beginPath() {}
  moveTo() {}
  lineTo() {}
  arc() {}
  stroke() {
    this.strokes += 1;
  }
  fill() {
    this.filled += 1;
  }
  drawImage() {}
}

class DeferredImage {
  static instances: DeferredImage[] = [];
  onload: (() => void) | null = null;
  naturalWidth = 640;
  naturalHeight = 480;
  src = "";
  constructor() {
    DeferredImage.instances.push(this);
  }
  load() {
    this.onload?.();
  }
}

test("LivePage は JPEG を読み込んだ時点で、その組の骨格を描く", async () => {
  globals.WebSocket = FakeWebSocket;
  globals.fetch = async (input: unknown) => {
    const url = String(input);
    if (url.endsWith("/api/preview/token")) {
      return reply({
        token: TOKEN,
        url: "wss://recognition.example/preview",
        expiresAt: "2026-12-10T03:01:00Z",
        ttlSeconds: 60,
      });
    }
    return reply({ motions: [] });
  };
  DeferredImage.instances = [];
  globals.Image = DeferredImage;

  const contexts = new WeakMap<Element, RecordingContext>();
  const canvasPrototype = (globals.HTMLCanvasElement as {
    prototype: Record<string, unknown>;
  }).prototype;
  const originalGetContext = canvasPrototype.getContext;
  canvasPrototype.getContext = function (this: Element) {
    let context = contexts.get(this);
    if (!context) {
      context = new RecordingContext();
      contexts.set(this, context);
    }
    return context;
  };
  const originalCreateObjectURL = URL.createObjectURL;
  const originalRevokeObjectURL = URL.revokeObjectURL;
  URL.createObjectURL = () => "blob:preview";
  URL.revokeObjectURL = () => {};

  try {
    renderPage();
    await screen.findByTestId("live-status", undefined, { timeout: 3000 });
    const socket = FakeWebSocket.instances[0];
    assert.ok(socket);
    socket.onmessage?.({ data: metaMessage(1, "MOTION_A") });

    // まだ JPEG が無いので、骨格も判定も出さない。
    assert.equal(screen.queryByText(/判定:/), null);
    const overlay = screen.getByTestId("live-skeleton") as HTMLCanvasElement;
    const overlayContext = contexts.get(overlay) as RecordingContext;
    assert.equal(
      overlayContext?.strokes ?? 0,
      0,
      "JPEG が届いていないのに骨格を描いた",
    );

    socket.onmessage?.({ data: new Blob(["frame-1"]) });
    await waitFor(() => assert.match(screen.getByText(/判定:/).textContent ?? "", /MOTION_A/), {
      timeout: 3000,
    });
    const firstImage = DeferredImage.instances.at(-1);
    assert.ok(firstImage);
    assert.equal(
      contexts.get(overlay)?.strokes ?? 0,
      0,
      "JPEG の読み込み前に骨格を描いた",
    );

    // 画像を読み終えた時点で、同じ組の骨格を描く。
    firstImage.load();
    await waitFor(() => assert.ok((contexts.get(overlay)?.strokes ?? 0) > 0), {
      timeout: 3000,
    });

    // 次のメタデータだけが届いても、表示中の画像の組は変えない。
    socket.onmessage?.({ data: metaMessage(2, "MOTION_B") });
    await new Promise((resolve) => setTimeout(resolve, 100));
    assert.match(screen.getByText(/判定:/).textContent ?? "", /MOTION_A/);
    assert.equal(DeferredImage.instances.length, 1, "JPEG 無しで画像を差し替えた");

    // 次の JPEG と組になって初めて、骨格もその組へ切り替わる。
    socket.onmessage?.({ data: new Blob(["frame-2"]) });
    await waitFor(() => assert.match(screen.getByText(/判定:/).textContent ?? "", /MOTION_B/), {
      timeout: 3000,
    });
    assert.equal(DeferredImage.instances.length, 2);
  } finally {
    canvasPrototype.getContext = originalGetContext;
    URL.createObjectURL = originalCreateObjectURL;
    URL.revokeObjectURL = originalRevokeObjectURL;
  }
});
