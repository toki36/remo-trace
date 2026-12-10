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
