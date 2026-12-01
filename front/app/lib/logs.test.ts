import { describe, it } from "node:test";
import assert from "node:assert/strict";
import type { ActionLog } from "~/types/backendApi";
import {
  appendOlderLogs,
  appendOlderPageIfCurrent,
  hasMoreLogs,
  mergeLogList,
  mergeLogSnapshot,
  mergeLogWindow,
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

describe("mergeLogWindow", () => {
  const page = (ids: string[]) => ids.map((id) => createLog(id));
  const ids = (logs: ActionLog[]) => logs.map((log) => log.id);

  it("keeps the newest 200-entry window before older pages are loaded", () => {
    const current = page(["log-0", "log-1", "log-2"]);
    const snapshot = page(["log-new", "log-0", "log-1"]);

    assert.deepEqual(ids(mergeLogWindow(current, snapshot, false).logs), [
      "log-new",
      "log-0",
      "log-1",
    ]);
  });

  it("merges the boundary when older pages are loaded", () => {
    const current = page(["log-0", "log-1", "log-2"]);
    const snapshot = page(["log-new", "log-0", "log-1"]);

    assert.deepEqual(ids(mergeLogWindow(current, snapshot, true).logs), [
      "log-new",
      "log-0",
      "log-1",
      "log-2",
    ]);
  });

  it("resets the older pages when the newest page does not overlap", () => {
    const current = page(["old-0", "old-1"]);
    const snapshot = page(["new-0", "new-1"]);

    const window = mergeLogWindow(current, snapshot, true);

    assert.deepEqual(ids(window.logs), ["new-0", "new-1"]);
    assert.equal(window.resetOlder, true);
  });

  it("resets when an SSE log overlaps but the boundary is missing", () => {
    const current = page(["old-0", "old-1", "old-2"]);
    const snapshot = page(["old-0", "bulk-1", "bulk-2"]);

    const window = mergeLogWindow(current, snapshot, true);

    assert.deepEqual(ids(window.logs), ["old-0", "bulk-1", "bulk-2"]);
    assert.equal(window.resetOlder, true);
  });

  it("reloads older pages contiguously after the reset", () => {
    const newest = page(["new-0", "new-1"]);
    const older = page(["old-0", "old-1", "old-2"]);

    assert.equal(mergeLogWindow([], newest, false).resetOlder, undefined);
    assert.deepEqual(
      ids(appendOlderLogs(newest, older)),
      ["new-0", "new-1", "old-0", "old-1", "old-2"],
    );
  });
});

describe("mergeLogSnapshot with a large reconnect", () => {
  const page = (ids: string[]) => ids.map((id) => createLog(id));
  const ids = (logs: ActionLog[]) => logs.map((log) => log.id);

  it("keeps the boundary for a 200-old + 201-new snapshot with overlap", () => {
    const current = page(
      Array.from({ length: 200 }, (_, index) => `old-${index}`),
    );
    const snapshot = page(
      Array.from({ length: 200 }, (_, index) => `new-${index + 1}`),
    );
    const bridgePage = page([
      "new-0",
      ...Array.from({ length: 199 }, (_, index) => `old-${index}`),
    ]);

    const merged = mergeLogSnapshot(
      current,
      appendOlderLogs(snapshot, bridgePage),
    );

    assert.equal(merged.length, 401);
    assert.deepEqual(ids(merged).slice(197, 203), [
      "new-198",
      "new-199",
      "new-200",
      "new-0",
      "old-0",
      "old-1",
    ]);
  });
});

describe("appendOlderPageIfCurrent", () => {
  const page = (ids: string[]) => ids.map((id) => createLog(id));
  const ids = (logs: ActionLog[]) => logs.map((log) => log.id);

  it("appends the page when the tail still matches the request", () => {
    const current = page(["log-0", "log-1"]);
    const older = page(["log-2", "log-3"]);

    assert.deepEqual(
      ids(appendOlderPageIfCurrent(current, "log-1", older) ?? []),
      ["log-0", "log-1", "log-2", "log-3"],
    );
  });

  it("drops a page whose cursor is no longer the displayed tail", () => {
    // An SSE log moved the 200-entry window (and its tail) before the
    // response for the old cursor arrived.
    const current = page(["log-new", "log-0"]);
    const stalePage = page(["log-1"]);

    assert.equal(appendOlderPageIfCurrent(current, "log-1", stalePage), undefined);
  });

  it("retries from the new tail without a gap", () => {
    const shifted = page(["log-new", "log-0"]);
    const retried = page(["log-1", "log-2"]);

    assert.deepEqual(
      ids(appendOlderPageIfCurrent(shifted, "log-0", retried) ?? []),
      ["log-new", "log-0", "log-1", "log-2"],
    );
  });

  it("drops a stale page after the newest page was reset", () => {
    const reset = page(["new-0", "new-1"]);
    const stalePage = page(["old-0"]);

    assert.equal(appendOlderPageIfCurrent(reset, "old-9", stalePage), undefined);
    assert.deepEqual(
      ids(appendOlderPageIfCurrent(reset, "new-1", stalePage) ?? []),
      ["new-0", "new-1", "old-0"],
    );
  });
});
