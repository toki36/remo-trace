import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { resolveApplianceStatus } from "./applianceStatus";
import type { ApplianceState } from "~/hooks/useApplianceState";

function state(overrides: Partial<ApplianceState> = {}): ApplianceState {
  return {
    applianceId: "appliance-1",
    online: true,
    value: true,
    switchCode: "switch_1",
    source: "tuya",
    fetchedAt: "2026-12-05T00:00:00Z",
    ...overrides,
  };
}

describe("resolveApplianceStatus", () => {
  it("shows 確認中 while loading", () => {
    assert.deepEqual(
      resolveApplianceStatus({ state: undefined, isLoading: true, isError: false }),
      { label: "確認中", color: "processing" },
    );
  });

  it("shows オンライン and オフライン from online", () => {
    assert.equal(
      resolveApplianceStatus({ state: state(), isLoading: false, isError: false }).label,
      "オンライン",
    );
    assert.equal(
      resolveApplianceStatus({
        state: state({ online: false, value: null }),
        isLoading: false,
        isError: false,
      }).label,
      "オフライン",
    );
  });

  it("shows 不明 on query error", () => {
    const result = resolveApplianceStatus({
      state: undefined,
      isLoading: false,
      isError: true,
      error: new Error("network"),
    });
    assert.equal(result.label, "不明");
    assert.equal(result.detail, "network");
  });

  it("shows 不明 for dry-run and no-action", () => {
    assert.equal(
      resolveApplianceStatus({
        state: state({ source: "dry-run", value: null }),
        isLoading: false,
        isError: false,
      }).label,
      "不明",
    );
    assert.equal(
      resolveApplianceStatus({
        state: state({ source: "no-action", value: null }),
        isLoading: false,
        isError: false,
      }).label,
      "不明",
    );
  });

  it("shows 不明 when the provider returned an error", () => {
    assert.equal(
      resolveApplianceStatus({
        state: state({ source: "error", online: false, value: null, error: "denied" }),
        isLoading: false,
        isError: false,
      }).label,
      "不明",
    );
  });

  it("derives multi-switch status from states instead of the aggregate online", () => {
    const base = state({ online: false, switchCode: "", value: null, source: "tuya" });
    const bothOnline = {
      ...base,
      states: [
        { switchCode: "switch_1", online: true, value: true, source: "tuya" },
        { switchCode: "switch_2", online: true, value: false, source: "tuya" },
      ],
    };
    assert.equal(
      resolveApplianceStatus({ state: bothOnline, isLoading: false, isError: false }).label,
      "オンライン",
    );

    const oneOffline = {
      ...base,
      states: [
        { switchCode: "switch_1", online: true, value: true, source: "tuya" },
        { switchCode: "switch_2", online: false, value: null, source: "tuya" },
      ],
    };
    assert.equal(
      resolveApplianceStatus({ state: oneOffline, isLoading: false, isError: false }).label,
      "オフライン",
    );
  });

  it("shows 不明 when all listed switches are online but a top-level error exists", () => {
    const base = state({ online: false, switchCode: "", value: null, source: "tuya" });
    const mixed = {
      ...base,
      error: "resolve device failed",
      states: [
        { switchCode: "switch_1", online: true, value: true, source: "tuya" },
      ],
    };
    assert.equal(
      resolveApplianceStatus({ state: mixed, isLoading: false, isError: false }).label,
      "不明",
    );
  });

  it("prioritizes a confirmed offline switch over an error in another switch", () => {
    const base = state({ online: false, switchCode: "", value: null, source: "mixed" });
    const mixed = {
      ...base,
      error: "switch_2: denied",
      states: [
        { switchCode: "switch_1", online: false, value: null, source: "tuya" },
        { switchCode: "switch_2", online: false, value: null, source: "error", error: "denied" },
      ],
    };
    assert.equal(
      resolveApplianceStatus({ state: mixed, isLoading: false, isError: false }).label,
      "オフライン",
    );
  });

  it("shows 不明 for mixed dry-run or error states", () => {
    const base = state({ online: false, switchCode: "", value: null, source: "mixed" });
    assert.equal(
      resolveApplianceStatus({
        state: {
          ...base,
          states: [
            { switchCode: "switch_1", online: true, value: true, source: "tuya" },
            { switchCode: "switch_2", online: false, value: null, source: "dry-run" },
          ],
        },
        isLoading: false,
        isError: false,
      }).label,
      "不明",
    );
    assert.equal(
      resolveApplianceStatus({
        state: {
          ...base,
          states: [
            { switchCode: "switch_1", online: true, value: true, source: "tuya" },
            { switchCode: "switch_2", online: false, value: null, source: "error", error: "x" },
          ],
        },
        isLoading: false,
        isError: false,
      }).label,
      "不明",
    );
  });
});
