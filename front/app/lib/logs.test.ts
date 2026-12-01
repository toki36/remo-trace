import { describe, it } from "node:test";
import assert from "node:assert/strict";
import type { ActionLog } from "~/types/backendApi";
import {
  appendOlderLogs,
  hasMoreLogs,
  mergeLogList,
  mergeLogSnapshot,
} from "./logs";

const createLog = (id: string): ActionLog => ({
  id,
  eventId: id,
  cameraId: "demo-camera-1",
  motionCode: "POSE_RIGHT_HAND_UP",
  status: "SUCCESS",
  detectedAt: "2026-08-18T00:00:00Z",
});

describe("mergeLogList", () => {
  it("keeps an SSE log when applied to a stale HTTP response", () => {
    const existing = createLog("existing");
    const latest = createLog("latest");

    assert.deepEqual(mergeLogList([existing], latest, 100), [latest, existing]);
  });

  it("deduplicates an SSE log and respects the limit", () => {
    const existing = createLog("existing");
    const latest = createLog("latest");

    assert.deepEqual(mergeLogList([latest, existing], latest, 1), [latest]);
  });
});

describe("appendOlderLogs", () => {
  it("appends older pages after the current logs", () => {
    const current = [createLog("newest"), createLog("middle")];
    const older = [createLog("old"), createLog("oldest")];

    assert.deepEqual(
      appendOlderLogs(current, older).map((log) => log.id),
      ["newest", "middle", "old", "oldest"],
    );
  });

  it("drops entries that are already displayed", () => {
    const current = [createLog("newest"), createLog("middle")];
    const older = [createLog("middle"), createLog("old")];

    assert.deepEqual(
      appendOlderLogs(current, older).map((log) => log.id),
      ["newest", "middle", "old"],
    );
  });
});

describe("hasMoreLogs", () => {
  it("needs a full page to continue", () => {
    assert.equal(hasMoreLogs(200, 200), true);
    assert.equal(hasMoreLogs(199, 200), false);
    assert.equal(hasMoreLogs(0, 200), false);
  });
});

describe("mergeLogSnapshot", () => {
  const page = (ids: string[]) => ids.map((id) => createLog(id));
  const ids = (logs: ActionLog[]) => logs.map((log) => log.id);

  it("keeps the boundary log when new logs shift the newest page", () => {
    const current = page(
      Array.from({ length: 262 }, (_, index) => `log-${index}`),
    );
    const snapshot = page([
      "log-new",
      ...Array.from({ length: 199 }, (_, index) => `log-${index}`),
    ]);

    const merged = mergeLogSnapshot(current, snapshot);

    assert.equal(merged.length, 263);
    assert.deepEqual(
      ids(merged),
      ["log-new", ...Array.from({ length: 262 }, (_, index) => `log-${index}`)],
    );
    assert.ok(ids(merged).includes("log-199"));
  });

  it("keeps an unchanged snapshot as-is", () => {
    const current = page(Array.from({ length: 4 }, (_, index) => `log-${index}`));
    const snapshot = page(
      Array.from({ length: 3 }, (_, index) => `log-${index}`),
    );

    assert.deepEqual(
      ids(mergeLogSnapshot(current, snapshot)),
      ["log-0", "log-1", "log-2", "log-3"],
    );
  });

  it("returns the snapshot for the first load", () => {
    const snapshot = page(["log-2", "log-1"]);

    assert.deepEqual(ids(mergeLogSnapshot([], snapshot)), ["log-2", "log-1"]);
  });
});
