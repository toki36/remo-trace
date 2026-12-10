import assert from "node:assert/strict";
import { test } from "node:test";

import {
  isLoginPath,
  loginUrl,
  safeNextPath,
  UnauthorizedError,
} from "./auth";

test("loginUrl は今のパスとクエリを next に残す", () => {
  assert.equal(loginUrl("/logs", "?limit=20"), "/login?next=%2Flogs%3Flimit%3D20");
  assert.equal(loginUrl("/"), "/login?next=%2F");
});

test("loginUrl はログイン画面では next を付けない", () => {
  assert.equal(loginUrl("/login"), "/login");
  assert.equal(loginUrl("/login", "?next=%2Flogs"), "/login");
});

test("isLoginPath はログイン配下だけを真にする", () => {
  assert.equal(isLoginPath("/login"), true);
  assert.equal(isLoginPath("/login/"), true);
  assert.equal(isLoginPath("/logs"), false);
  assert.equal(isLoginPath("/login-help"), false);
});

test("UnauthorizedError は 401 の目印になる", () => {
  const error = new UnauthorizedError();
  assert.equal(error.name, "UnauthorizedError");
  assert.equal(error.message, "ログインが必要です");
  assert.equal(error.status, 401);
});

test("safeNextPath は内部パスだけを受け付ける", () => {
  assert.equal(safeNextPath("/logs?limit=20"), "/logs?limit=20");
  assert.equal(safeNextPath(null), "/");
  assert.equal(safeNextPath("https://evil.example"), "/");
  assert.equal(safeNextPath("//evil.example"), "/");
  assert.equal(safeNextPath("/login"), "/");
});
