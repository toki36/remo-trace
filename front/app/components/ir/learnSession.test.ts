import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { sessionToStop, type LearnPhase } from "./learnSession";

describe("sessionToStop", () => {
  it("学習中と受信済みは停止する", () => {
    assert.equal(sessionToStop("session-1", "learning"), "session-1");
    assert.equal(sessionToStop("session-1", "captured"), "session-1");
  });

  it("開始前・開始中・エラー・セッションなしは停止しない", () => {
    const phases: LearnPhase[] = ["idle", "starting", "error"];
    for (const phase of phases) {
      assert.equal(sessionToStop("session-1", phase), null);
    }
    assert.equal(sessionToStop(null, "learning"), null);
    assert.equal(sessionToStop(null, "captured"), null);
    assert.equal(sessionToStop(null, "idle"), null);
  });
});
