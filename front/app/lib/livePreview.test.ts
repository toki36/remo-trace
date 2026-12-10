import assert from "node:assert/strict";
import { test } from "node:test";

import {
  HAND_CONNECTIONS,
  nextReconnectDelay,
  parsePreviewMessage,
  previewProtocols,
} from "./livePreview";

test("previewProtocols はサブプロトコルとトークンをこの順で返す", () => {
  const token = `v1.1765422000.${"a".repeat(64)}`;
  assert.deepEqual(previewProtocols(token), ["remo-preview.v1", token]);
});

test("previewProtocols は形式の違うトークンを拒否する", () => {
  for (const token of ["", "v1.123", "v1.abc.def", `v1.1.${"z".repeat(64)}`]) {
    assert.throws(() => previewProtocols(token));
  }
});

test("nextReconnectDelay は 1 秒から 30 秒で頭打ちになる", () => {
  assert.equal(nextReconnectDelay(1), 1_000);
  assert.equal(nextReconnectDelay(2), 2_000);
  assert.equal(nextReconnectDelay(3), 4_000);
  assert.equal(nextReconnectDelay(10), 30_000);
});

test("parsePreviewMessage は meta を読む", () => {
  const message = parsePreviewMessage(
    JSON.stringify({
      type: "meta",
      seq: 3,
      capturedAt: "2026-12-10T03:00:00Z",
      width: 640,
      height: 480,
      motion: { code: "POSE_RIGHT_HAND_UP", confidence: 0.91, detectedAt: "2026-12-10T03:00:00Z" },
      hands: [{ handedness: "Right", landmarks: [{ x: 0.1, y: 0.2 }] }],
    }),
  );
  assert.equal(message?.type, "meta");
  if (message?.type === "meta") {
    assert.equal(message.width, 640);
    assert.equal(message.hands[0]?.landmarks[0]?.x, 0.1);
    assert.equal(message.motion?.code, "POSE_RIGHT_HAND_UP");
  }
});

test("parsePreviewMessage は待機状態を読む", () => {
  assert.deepEqual(parsePreviewMessage('{"type":"status","state":"waiting"}'), {
    type: "status",
    state: "waiting",
  });
});

test("parsePreviewMessage は壊れた入力を無視する", () => {
  for (const raw of [
    "not json",
    "{}",
    '{"type":"unknown"}',
    '{"type":"meta","seq":1}',
    '{"type":"meta","seq":1,"capturedAt":"x","width":1,"height":1,"hands":[{"handedness":"Right"}]}',
    '{"type":"meta","seq":1,"capturedAt":"x","width":1,"height":1,"hands":[],"motion":{"code":1}}',
    '{"type":"status","state":3}',
  ]) {
    assert.equal(parsePreviewMessage(raw), null, raw);
  }
});

test("HAND_CONNECTIONS は 21 点の骨格をつなぐ", () => {
  assert.equal(HAND_CONNECTIONS.length, 21);
  for (const [from, to] of HAND_CONNECTIONS) {
    assert.ok(from >= 0 && from < 21, `${from}`);
    assert.ok(to >= 0 && to < 21, `${to}`);
  }
});
