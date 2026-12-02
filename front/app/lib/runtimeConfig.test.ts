import { afterEach, describe, it } from "node:test";
import assert from "node:assert/strict";

import {
  apiBaseUrlFromEnv,
  getApiBaseUrl,
  resetApiBaseUrl,
  setApiBaseUrl,
} from "./runtimeConfig";

const originalBackendUrl = process.env.BACKEND_PUBLIC_URL;

afterEach(() => {
  if (originalBackendUrl === undefined) {
    delete process.env.BACKEND_PUBLIC_URL;
  } else {
    process.env.BACKEND_PUBLIC_URL = originalBackendUrl;
  }
  resetApiBaseUrl();
});

describe("apiBaseUrlFromEnv", () => {
  it("uses BACKEND_PUBLIC_URL and strips a trailing slash", () => {
    process.env.BACKEND_PUBLIC_URL = "https://api.example.com/";

    assert.equal(apiBaseUrlFromEnv(), "https://api.example.com");
  });

  it("falls back to localhost when BACKEND_PUBLIC_URL is empty", () => {
    process.env.BACKEND_PUBLIC_URL = "   ";

    assert.equal(apiBaseUrlFromEnv(), "http://localhost:8080");
  });
});

describe("getApiBaseUrl", () => {
  it("caches the value until reset", () => {
    resetApiBaseUrl();
    process.env.BACKEND_PUBLIC_URL = "https://one.example";
    assert.equal(getApiBaseUrl(), "https://one.example");

    process.env.BACKEND_PUBLIC_URL = "https://two.example";
    assert.equal(getApiBaseUrl(), "https://one.example");

    resetApiBaseUrl();
    assert.equal(getApiBaseUrl(), "https://two.example");
  });

  it("accepts an injected value", () => {
    setApiBaseUrl("https://set.example/");

    assert.equal(getApiBaseUrl(), "https://set.example");
  });
});
