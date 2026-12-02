import { afterEach, describe, it } from "node:test";
import assert from "node:assert/strict";

import {
  alignApiHost,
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


describe("alignApiHost", () => {
  it("localhost の画面から 127.0.0.1 の API を同じホストに寄せる", () => {
    assert.equal(
      alignApiHost("http://127.0.0.1:8080", "localhost"),
      "http://localhost:8080",
    );
    assert.equal(
      alignApiHost("http://localhost:8080", "127.0.0.1"),
      "http://127.0.0.1:8080",
    );
  });

  it("外部ホストの API や外部ホストの画面では変えない", () => {
    assert.equal(
      alignApiHost("https://api.example.com", "localhost"),
      "https://api.example.com",
    );
    assert.equal(
      alignApiHost("http://127.0.0.1:8080", "example.com"),
      "http://127.0.0.1:8080",
    );
  });
});
