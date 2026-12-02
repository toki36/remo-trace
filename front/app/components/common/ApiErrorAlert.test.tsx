import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { ApiErrorAlert } from "./ApiErrorAlert";

afterEach(cleanup);

test("ApiErrorAlert は再試行ボタンで onRetry を1回呼ぶ", () => {
  let calls = 0;
  render(
    <ApiErrorAlert
      error={new Error("backend unavailable")}
      onRetry={() => {
        calls += 1;
      }}
    />,
  );

  assert.equal(screen.getByText("データを取得できませんでした").textContent, "データを取得できませんでした");
  assert.equal(screen.getByText("backend unavailable").textContent, "backend unavailable");

  fireEvent.click(screen.getByRole("button", { name: "再試行" }));

  assert.equal(calls, 1);
});
