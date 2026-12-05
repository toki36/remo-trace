import assert from "node:assert/strict";
import { test } from "node:test";

import { executionNotice } from "./executionNotice";

test("キュー受付は info で、送信完了とは別の文言にする", () => {
  const notice = executionNotice(
    {
      success: true,
      queued: true,
      message: "中継役のキューに保存しました（home-relay 経由）",
    },
    "冷房 ON",
  );

  assert.equal(notice.level, "info");
  assert.match(notice.text, /キュー/);
  assert.doesNotMatch(notice.text, /送信しました/);
});

test("キュー受付で message が無い場合も送信完了と言わない", () => {
  const notice = executionNotice({ success: true, queued: true }, "冷房 ON");

  assert.equal(notice.level, "info");
  assert.match(notice.text, /まだ送信は完了していません/);
});

test("直接送信は success で送信完了を表示する", () => {
  const notice = executionNotice({ success: true }, "冷房 ON");

  assert.equal(notice.level, "success");
  assert.match(notice.text, /送信しました/);
});
