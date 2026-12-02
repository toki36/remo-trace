import { afterEach, describe, it } from "node:test";
import assert from "node:assert/strict";

import {
  apiBaseUrlFromEnv,
  getApiBaseUrl,
  resetApiBaseUrl,
  resolveApiBaseUrl,
  setApiBaseUrl,
} from "./runtimeConfig";

const originalInternalUrl = process.env.BACKEND_INTERNAL_URL;
const originalBackendUrl = process.env.BACKEND_PUBLIC_URL;

afterEach(() => {
  for (const [key, value] of [
    ["BACKEND_INTERNAL_URL", originalInternalUrl],
    ["BACKEND_PUBLIC_URL", originalBackendUrl],
  ] as const) {
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
  resetApiBaseUrl();
});

describe("apiBaseUrlFromEnv", () => {
  it("prefers BACKEND_INTERNAL_URL and strips a trailing slash", () => {
    process.env.BACKEND_INTERNAL_URL = "http://backend:8080/";
    process.env.BACKEND_PUBLIC_URL = "https://api.example.com";

    assert.equal(apiBaseUrlFromEnv(), "http://backend:8080");
  });

  it("falls back to BACKEND_PUBLIC_URL", () => {
    delete process.env.BACKEND_INTERNAL_URL;
    process.env.BACKEND_PUBLIC_URL = "https://api.example.com/";

    assert.equal(apiBaseUrlFromEnv(), "https://api.example.com");
  });

  it("falls back to localhost when both are empty", () => {
    delete process.env.BACKEND_INTERNAL_URL;
    process.env.BACKEND_PUBLIC_URL = "   ";

    assert.equal(apiBaseUrlFromEnv(), "http://localhost:8080");
  });
});

describe("getApiBaseUrl", () => {
  it("uses the same origin in the browser", () => {
    // テストは jsdom 上で動くため window がある。
    process.env.BACKEND_INTERNAL_URL = "http://backend:8080";

    assert.equal(getApiBaseUrl(), "");
  });

  it("accepts an explicit value until reset", () => {
    setApiBaseUrl("https://set.example/");
    assert.equal(getApiBaseUrl(), "https://set.example");

    resetApiBaseUrl();
    assert.equal(getApiBaseUrl(), "");
  });
});

describe("resolveApiBaseUrl", () => {
  it("prefers the runtime value over the build-time value", () => {
    assert.equal(
      resolveApiBaseUrl({
        runtime: " https://runtime.example/ ",
        buildTime: "https://build.example",
      }),
      "https://runtime.example",
    );
  });

  it("falls back to the build-time value", () => {
    assert.equal(
      resolveApiBaseUrl({ buildTime: "https://build.example/" }),
      "https://build.example",
    );
  });

  it("uses localhost when both are empty", () => {
    assert.equal(
      resolveApiBaseUrl({ runtime: " ", buildTime: "" }),
      "http://localhost:8080",
    );
  });
});
