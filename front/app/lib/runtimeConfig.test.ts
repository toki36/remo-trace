import { afterEach, describe, it } from "node:test";
import assert from "node:assert/strict";

import {
  alignApiHost,
  apiBaseUrlFromEnv,
  apiBaseUrlScript,
  getApiBaseUrl,
  resetApiBaseUrl,
  resolveApiBaseUrl,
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
    assert.equal(resolveApiBaseUrl({ runtime: " ", buildTime: "" }), "http://localhost:8080");
  });
});

describe("apiBaseUrlScript", () => {
  it("escapes characters that could close the script element", () => {
    setApiBaseUrl("http://x.example/</script><script>alert(1)</script>");

    const script = apiBaseUrlScript();

    assert.ok(!script.includes("</script>"));
    assert.ok(script.includes("\\u003c/script\\u003e"));
    assert.ok(script.startsWith("window.__REMOTRACE_API_BASE_URL__="));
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
