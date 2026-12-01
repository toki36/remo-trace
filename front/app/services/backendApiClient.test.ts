import { afterEach, describe, it } from "node:test";
import assert from "node:assert/strict";
import { deleteAction, deleteBinding, getLogs } from "./backendApiClient";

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

    assert.equal(requestUrl, "http://localhost:8080/api/bindings/binding%2Fone");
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

    assert.equal(requestUrl, "http://localhost:8080/api/actions/action%2Fone");
    assert.equal(requestMethod, "DELETE");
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
      "http://localhost:8080/api/logs?limit=200&before=log-abc",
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

    assert.equal(requestUrl, "http://localhost:8080/api/logs?limit=100");
  });
});
