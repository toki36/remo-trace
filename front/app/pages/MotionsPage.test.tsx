import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";

import { queryKeys } from "~/hooks/queryKeys";
import type { Motion } from "~/types/backendApi";

import { MotionsPage } from "./MotionsPage";

const originalFetch = globalThis.fetch;

afterEach(() => {
  cleanup();
  globalThis.fetch = originalFetch;
});

const motions: Motion[] = [
  {
    id: "motion-clap",
    code: "MOTION_CLAP",
    name: "拍手",
    description: "左右の手を離した状態から近づけて叩く",
    isEnabled: false,
  },
  {
    id: "motion-pose-right-hand-up",
    code: "POSE_RIGHT_HAND_UP",
    name: "右手上げ",
    description: "右手首を右肩より上で0.45秒保持",
    isEnabled: true,
  },
];

interface PendingPatch {
  body: string;
  resolve: (response: Response) => void;
}

function deferredFetch(
  server: Map<string, boolean>,
  pending: Map<string, PendingPatch>,
) {
  return (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === "PATCH") {
      const id = decodeURIComponent(url.split("/").pop() ?? "");
      return new Promise<Response>((resolve) => {
        pending.set(id, { body: String(init.body ?? ""), resolve });
      });
    }
    return Promise.resolve(
      new Response(
        JSON.stringify({
          motions: motions.map((motion) => ({
            ...motion,
            isEnabled: server.get(motion.id) ?? motion.isEnabled,
          })),
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
  };
}

function resolvePatch(
  pending: Map<string, PendingPatch>,
  server: Map<string, boolean>,
  id: string,
  status = 200,
) {
  const request = pending.get(id);
  assert.ok(request);
  if (status === 200) {
    server.set(id, Boolean(JSON.parse(request.body).isEnabled));
  }
  request.resolve(
    new Response(
      JSON.stringify({
        ...motions.find((motion) => motion.id === id),
        isEnabled: server.get(id) ?? false,
      }),
      { status, headers: { "Content-Type": "application/json" } },
    ),
  );
}

function renderMotionsPage() {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, staleTime: Infinity, gcTime: Infinity },
      mutations: { retry: false },
    },
  });
  queryClient.setQueryData(queryKeys.motions, motions);
  render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <MotionsPage />
      </QueryClientProvider>
    </MemoryRouter>,
  );
  return queryClient;
}

test("MotionsPage はモーションの判定を PATCH で切り替える", async () => {
  let requestUrl = "";
  let requestMethod = "";
  let requestBody = "";
  globalThis.fetch = async (input, init) => {
    if (init?.method === "PATCH") {
      requestUrl = String(input);
      requestMethod = init.method;
      requestBody = String(init?.body ?? "");
      return new Response(
        JSON.stringify({ ...motions[0], isEnabled: true }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    return new Response(
      JSON.stringify({
        motions: motions.map((motion) =>
          motion.id === "motion-clap" ? { ...motion, isEnabled: true } : motion,
        ),
      }),
      { status: 200, headers: { "Content-Type": "application/json" } },
    );
  };
  renderMotionsPage();

  fireEvent.click(screen.getByRole("switch", { name: "拍手 の判定をオンにする" }));

  await waitFor(() => {
    assert.equal(requestMethod, "PATCH");
  });
  assert.equal(requestUrl, "/api/motions/motion-clap");
  assert.deepEqual(JSON.parse(requestBody), { isEnabled: true });
  await screen.findByRole("switch", { name: "拍手 の判定をオフにする" });
});

test("MotionsPage は切り替えに失敗したら表示を元に戻す", async () => {
  let patchCalls = 0;
  globalThis.fetch = async (_input, init) => {
    if (init?.method === "PATCH") {
      patchCalls += 1;
      // 楽観更新の後に失敗させ、onError のロールバックを確かめる。
      await Promise.resolve();
      return new Response(JSON.stringify({ error: "保存できません" }), {
        status: 500,
        headers: { "Content-Type": "application/json" },
      });
    }
    return new Response(JSON.stringify({ motions }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };
  const queryClient = renderMotionsPage();

  fireEvent.click(screen.getByRole("switch", { name: "拍手 の判定をオンにする" }));

  await waitFor(() => {
    assert.equal(patchCalls, 1);
    const cached = queryClient.getQueryData<Motion[]>(queryKeys.motions);
    assert.equal(
      cached?.find((motion) => motion.id === "motion-clap")?.isEnabled,
      false,
    );
  });
  await screen.findByRole("switch", { name: "拍手 の判定をオンにする" });
});

test("別々の行を続けて切り替えても両方が完了する", async () => {
  const server = new Map<string, boolean>([
    ["motion-clap", false],
    ["motion-pose-right-hand-up", true],
  ]);
  const pending = new Map<string, PendingPatch>();
  globalThis.fetch = deferredFetch(server, pending);
  renderMotionsPage();

  fireEvent.click(screen.getByRole("switch", { name: "拍手 の判定をオンにする" }));
  fireEvent.click(screen.getByRole("switch", { name: "右手上げ の判定をオフにする" }));

  await waitFor(() => assert.equal(pending.size, 2));
  // 先に押した行も、後から押した行も保留中として無効になる。
  assert.equal(
    screen
      .getByRole("switch", { name: "拍手 の判定をオフにする" })
      .hasAttribute("disabled"),
    true,
  );
  assert.equal(
    screen
      .getByRole("switch", { name: "右手上げ の判定をオンにする" })
      .hasAttribute("disabled"),
    true,
  );

  resolvePatch(pending, server, "motion-clap");
  resolvePatch(pending, server, "motion-pose-right-hand-up");

  await waitFor(() => {
    const clap = screen.getByRole("switch", { name: "拍手 の判定をオフにする" });
    const right = screen.getByRole("switch", { name: "右手上げ の判定をオンにする" });
    assert.equal(clap.hasAttribute("disabled"), false);
    assert.equal(right.hasAttribute("disabled"), false);
  });
});

test("1行の失敗ロールバックは別の行の表示を巻き戻さない", async () => {
  const server = new Map<string, boolean>([
    ["motion-clap", false],
    ["motion-pose-right-hand-up", true],
  ]);
  const pending = new Map<string, PendingPatch>();
  globalThis.fetch = deferredFetch(server, pending);
  renderMotionsPage();

  fireEvent.click(screen.getByRole("switch", { name: "拍手 の判定をオンにする" }));
  fireEvent.click(screen.getByRole("switch", { name: "右手上げ の判定をオフにする" }));

  await waitFor(() => assert.equal(pending.size, 2));

  // 拍手だけ失敗させる。右手上げはまだ保留中。
  resolvePatch(pending, server, "motion-clap", 500);

  await waitFor(() => {
    const clap = screen.getByRole("switch", { name: "拍手 の判定をオンにする" });
    assert.equal(clap.hasAttribute("disabled"), false);
  });
  const right = screen.getByRole("switch", { name: "右手上げ の判定をオンにする" });
  assert.equal(right.getAttribute("aria-checked"), "false");
  assert.equal(right.hasAttribute("disabled"), true);

  resolvePatch(pending, server, "motion-pose-right-hand-up");
  await waitFor(() => {
    assert.equal(
      screen
        .getByRole("switch", { name: "右手上げ の判定をオンにする" })
        .hasAttribute("disabled"),
      false,
    );
  });
});
