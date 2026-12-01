import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { formatApiError } from "./apiError";

describe("formatApiError", () => {
  it("keeps the API error message", () => {
    assert.equal(
      formatApiError(new Error("storage is unavailable")),
      "storage is unavailable",
    );
  });

  it("explains an unreachable server", () => {
    assert.equal(
      formatApiError(new TypeError("Failed to fetch")),
      "サーバーに接続できませんでした",
    );
  });

  it("falls back for empty or unknown errors", () => {
    assert.equal(formatApiError(new Error("   ")), "通信に失敗しました");
    assert.equal(formatApiError(undefined), "通信に失敗しました");
    assert.equal(formatApiError("boom"), "通信に失敗しました");
  });
});
