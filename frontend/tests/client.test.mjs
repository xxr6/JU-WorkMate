import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import ts from "typescript";

const source = await readFile(
  new URL("../src/api/client.ts", import.meta.url),
  "utf8",
);
const javascript = ts.transpileModule(source, {
  compilerOptions: {
    target: ts.ScriptTarget.ES2022,
    module: ts.ModuleKind.ES2022,
  },
}).outputText;
let serial = 0;
async function client(fetcher) {
  const values = new Map();
  globalThis.sessionStorage = {
    getItem: (k) => values.get(k) ?? null,
    setItem: (k, v) => values.set(k, String(v)),
    removeItem: (k) => values.delete(k),
  };
  globalThis.fetch = fetcher;
  const module = await import(
    `data:text/javascript;base64,${Buffer.from(javascript).toString("base64")}#${serial++}`
  );
  module.saveSession({
    access_token: "old-access",
    refresh_token: "old-refresh",
  });
  return module;
}
const response = (body, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

test("concurrent expired requests share exactly one refresh rotation", async () => {
  let rotations = 0;
  const api = await client(async (path, options) => {
    if (path.endsWith("/auth/refresh")) {
      rotations++;
      await new Promise((r) => setTimeout(r, 10));
      return response({
        access_token: "new-access",
        refresh_token: "new-refresh",
      });
    }
    return options.headers.get("Authorization") === "Bearer new-access"
      ? response({ ok: true })
      : response({ code: "UNAUTHENTICATED" }, 401);
  });
  const result = await Promise.all([
    api.api("/me"),
    api.api("/knowledge-bases"),
  ]);
  assert.equal(rotations, 1);
  assert.ok(result.every((r) => r.ok));
  assert.equal(sessionStorage.getItem("jwm_refresh"), "new-refresh");
});

test("tenant switch aborts an active HTTP request", async () => {
  let signal;
  const api = await client(
    (_path, options) =>
      new Promise((_resolve, reject) => {
        signal = options.signal;
        signal.addEventListener("abort", () =>
          reject(new DOMException("aborted", "AbortError")),
        );
      }),
  );
  const pending = api.api("/documents");
  api.clearSession();
  await assert.rejects(pending, { name: "AbortError" });
  assert.equal(signal.aborted, true);
  assert.equal(api.hasSession(), false);
});

test("tenant switch rejects an old response body after headers have arrived", async () => {
  let release;
  const api = await client(
    async () =>
      new Response(
        new ReadableStream({
          start(controller) {
            release = () => {
              controller.enqueue(
                new TextEncoder().encode('{"oldTenant":"secret"}'),
              );
              controller.close();
            };
          },
        }),
      ),
  );
  const result = await api.request("/chat/stream");
  const pending = result.text();
  api.saveSession({
    access_token: "other-tenant",
    refresh_token: "other-refresh",
  });
  release();
  await assert.rejects(pending, { name: "AbortError" });
  assert.equal(sessionStorage.getItem("jwm_access"), "other-tenant");
});

test("old refresh result cannot overwrite a newly selected tenant", async () => {
  let release;
  const api = await client(async (path) =>
    path.endsWith("/auth/refresh")
      ? new Promise((resolve) => {
          release = () =>
            resolve(
              response({
                access_token: "late-old",
                refresh_token: "late-refresh",
              }),
            );
        })
      : response({ code: "UNAUTHENTICATED" }, 401),
  );
  let expired = 0;
  api.onExpired(() => expired++);
  const pending = api.api("/me");
  while (!release) await new Promise((r) => setImmediate(r));
  api.saveSession({
    access_token: "other-tenant",
    refresh_token: "other-refresh",
  });
  release();
  await assert.rejects(pending, { name: "AbortError" });
  assert.equal(sessionStorage.getItem("jwm_access"), "other-tenant");
  assert.equal(expired, 0);
});

test("revoked refresh clears session and invokes expiry handler", async () => {
  const api = await client(async () =>
    response({ code: "UNAUTHENTICATED" }, 401),
  );
  let expired = 0;
  api.onExpired(() => expired++);
  await assert.rejects(api.api("/me"), { code: "UNAUTHENTICATED" });
  assert.equal(api.hasSession(), false);
  assert.equal(expired, 1);
});

test("revision conflicts remain visible and never auto-retry mutations", async () => {
  let calls = 0;
  const api = await client(async () => {
    calls++;
    return response(
      {
        code: "REVISION_CONFLICT",
        trace_id: "trace-check",
        message: "untrusted-detail",
      },
      409,
    );
  });
  await assert.rejects(
    api.api("/roles/one", api.json("PUT", {})),
    (error) =>
      error.code === "REVISION_CONFLICT" &&
      error.message.includes("trace-check") &&
      !error.message.includes("untrusted-detail"),
  );
  assert.equal(calls, 1);
});

test("late unauthorized error body cannot clear a newly selected tenant", async () => {
  let release;
  const api = await client(
    async () =>
      new Response(
        new ReadableStream({
          start(controller) {
            release = () => {
              controller.enqueue(
                new TextEncoder().encode('{"code":"UNAUTHENTICATED"}'),
              );
              controller.close();
            };
          },
        }),
        { status: 401 },
      ),
  );
  const pending = api.request("/me", {}, true, false);
  while (!release) await new Promise((r) => setImmediate(r));
  api.saveSession({
    access_token: "other-tenant",
    refresh_token: "other-refresh",
  });
  release();
  await assert.rejects(pending, { name: "AbortError" });
  assert.equal(sessionStorage.getItem("jwm_access"), "other-tenant");
});
