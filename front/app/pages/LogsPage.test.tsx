import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";

import { queryKeys } from "~/hooks/queryKeys";
import type { ActionLog } from "~/types/backendApi";

import { LogsPage } from "./LogsPage";

afterEach(cleanup);

const log: ActionLog = {
  id: "log-1",
  eventId: "event-1",
  cameraId: "demo-camera-1",
  cameraName: "カメラ1",
  motionCode: "POSE_RIGHT_HAND_UP",
  motionName: "右手上げ",
  actionId: "action-plug-a-on",
  actionName: "プラグA オン",
  status: "SUCCESS",
  detectedAt: "2026-08-05T03:00:00Z",
};

function renderLogsPage() {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, staleTime: Infinity, gcTime: Infinity },
    },
  });
  queryClient.setQueryData(queryKeys.logs(200), [log]);
  render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <LogsPage />
      </QueryClientProvider>
    </MemoryRouter>,
  );
  return screen.findByLabelText("右手上げ の操作ログ詳細を開く", undefined, {
    timeout: 3000,
  });
}

test("LogsPage は行の Enter で操作ログの詳細を開く", async () => {
  const row = await renderLogsPage();

  row.focus();
  fireEvent.keyDown(row, { key: "Enter" });

  await screen.findByText("Log Detail");
  assert.ok(screen.getByText("log-1"));
});

test("LogsPage は行の Space で操作ログの詳細を開く", async () => {
  const row = await renderLogsPage();

  row.focus();
  fireEvent.keyDown(row, { key: " " });

  await screen.findByText("Log Detail");
  assert.ok(screen.getByText("log-1"));
});

test("LogsPage は Enter/Space 以外のキーでは詳細を開かない", async () => {
  const row = await renderLogsPage();

  row.focus();
  fireEvent.keyDown(row, { key: "Tab" });

  assert.equal(screen.queryByText("Log Detail"), null);
});
