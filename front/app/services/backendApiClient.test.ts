import { afterEach, describe, it } from "node:test";
import assert from "node:assert/strict";
import {
  deleteAction,
  deleteBinding,
  getLogs,
  updateBinding,
  updateMotionEnabled,
} from "./backendApiClient";

const originalFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = originalFetch;
});

describe("deleteBinding", () => {
  it("sends the binding ID and accepts a 204 response", async () => {
    let requestUrl = "";
    let requestMethod = "";
    globalThis.fetch = async (input, init) => {
      requestUrl = String(input);
      requestMethod = init?.method ?? "";
      return new Response(null, { status: 204 });
    };

    await deleteBinding("binding/one");

    assert.equal(requestUrl, "/api/bindings/binding%2Fone");
    assert.equal(requestMethod, "DELETE");
  });
});

describe("deleteAction", () => {
  it("sends the encoded action ID and accepts a 204 response", async () => {
    let requestUrl = "";
    let requestMethod = "";
    globalThis.fetch = async (input, init) => {
      requestUrl = String(input);
      requestMethod = init?.method ?? "";
      return new Response(null, { status: 204 });
    };

    await deleteAction("action/one");

    assert.equal(requestUrl, "/api/actions/action%2Fone");
    assert.equal(requestMethod, "DELETE");
  });
});

describe("updateMotionEnabled", () => {
  it("patches the encoded motion ID with isEnabled", async () => {
    let requestUrl = "";
    let requestMethod = "";
    let requestBody = "";
    globalThis.fetch = async (input, init) => {
      requestUrl = String(input);
      requestMethod = init?.method ?? "";
      requestBody = String(init?.body ?? "");
      return new Response(
        JSON.stringify({
          id: "motion/clap",
          code: "MOTION_CLAP",
          name: "拍手",
          description: "",
          isEnabled: true,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    };

    const motion = await updateMotionEnabled("motion/clap", true);

    assert.equal(requestUrl, "/api/motions/motion%2Fclap");
    assert.equal(requestMethod, "PATCH");
    assert.deepEqual(JSON.parse(requestBody), { isEnabled: true });
    assert.equal(motion.isEnabled, true);
  });
});

describe("getLogs", () => {
  it("requests older logs with the before cursor", async () => {
    let requestUrl = "";
    globalThis.fetch = async (input) => {
      requestUrl = String(input);
      return new Response(JSON.stringify({ logs: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    };

    const logs = await getLogs({ limit: 200, before: "log-abc" });

    assert.equal(
      requestUrl,
      "/api/logs?limit=200&before=log-abc",
    );
    assert.deepEqual(logs, []);
  });

  it("omits the cursor for the first page", async () => {
    let requestUrl = "";
    globalThis.fetch = async (input) => {
      requestUrl = String(input);
      return new Response(JSON.stringify({ logs: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    };

    await getLogs({ limit: 100 });

    assert.equal(requestUrl, "/api/logs?limit=100");
  });
});

describe("updateBinding", () => {
  it("sends a PATCH with the new enabled state", async () => {
    let requestUrl = "";
    let requestMethod = "";
    let requestBody = "";
    globalThis.fetch = async (input, init) => {
      requestUrl = String(input);
      requestMethod = init?.method ?? "";
      requestBody = String(init?.body ?? "");
      return new Response(
        JSON.stringify({
          id: "binding/one",
          motionId: "motion-1",
          actionId: "action-1",
          isEnabled: false,
          createdAt: "2026-12-01T00:00:00Z",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    };

    const binding = await updateBinding("binding/one", false);

    assert.equal(
      requestUrl,
      "/api/bindings/binding%2Fone",
    );
    assert.equal(requestMethod, "PATCH");
    assert.equal(requestBody, JSON.stringify({ isEnabled: false }));
    assert.equal(binding.isEnabled, false);
  });
});

describe("401 handling", () => {
  it("redirects to the login page and throws UnauthorizedError", async () => {
    const { setLoginNavigator } = await import("~/lib/auth");
    let redirected = "";
    setLoginNavigator((url) => {
      redirected = url;
    });
    globalThis.fetch = async () =>
      new Response(JSON.stringify({ error: "login required" }), {
        status: 401,
        headers: { "Content-Type": "application/json" },
      });

    await assert.rejects(
      () => import("./backendApiClient").then((m) => m.getSession()),
      (error: unknown) =>
        error instanceof Error && error.name === "UnauthorizedError",
    );
    assert.equal(redirected, "/login?next=%2F");
    setLoginNavigator(undefined);
  });
});
