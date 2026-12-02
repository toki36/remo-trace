import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { SummaryCard } from "./SummaryCard";

afterEach(cleanup);

test("SummaryCard は Enter と Space で onClick を呼ぶ", () => {
  let opened = 0;
  render(
    <SummaryCard
      title="カメラ"
      value={2}
      onClick={() => {
        opened += 1;
      }}
    />,
  );

  const card = screen.getByRole("button", { name: "カメラ を開く" });
  card.focus();
  fireEvent.keyDown(card, { key: "Enter" });
  assert.equal(opened, 1);

  fireEvent.keyDown(card, { key: " " });
  assert.equal(opened, 2);

  fireEvent.keyDown(card, { key: "Tab" });
  assert.equal(opened, 2);
});

test("SummaryCard は onClick が無ければボタンにならない", () => {
  render(<SummaryCard title="モーション" value={3} />);

  assert.equal(screen.queryByRole("button"), null);
});
