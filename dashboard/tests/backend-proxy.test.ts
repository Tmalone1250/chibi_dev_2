import assert from "node:assert/strict";
import test from "node:test";
import { ProxyConfigError, resolveBackendOrigin, resolveTimeoutMs } from "../src/lib/backend-proxy.ts";

test("resolveBackendOrigin defaults to local dev URL when unset in development", () => {
  const prevUrl = process.env.BACKEND_API_URL;
  const prevEnv = process.env.NODE_ENV;
  const prevVercel = process.env.VERCEL;
  try {
    delete process.env.BACKEND_API_URL;
    delete process.env.VERCEL;
    (process.env as Record<string, string | undefined>).NODE_ENV = "development";
    const origin = resolveBackendOrigin();
    assert.equal(origin.href, "http://127.0.0.1:8002/");
  } finally {
    process.env.BACKEND_API_URL = prevUrl;
    (process.env as Record<string, string | undefined>).NODE_ENV = prevEnv;
    process.env.VERCEL = prevVercel;
  }
});

test("resolveBackendOrigin rejects missing config in production", () => {
  const prevUrl = process.env.BACKEND_API_URL;
  const prevEnv = process.env.NODE_ENV;
  try {
    delete process.env.BACKEND_API_URL;
    (process.env as Record<string, string | undefined>).NODE_ENV = "production";
    assert.throws(
      () => resolveBackendOrigin(),
      (err: unknown) => err instanceof ProxyConfigError && err.code === "MISSING_CONFIG",
    );
  } finally {
    process.env.BACKEND_API_URL = prevUrl;
    (process.env as Record<string, string | undefined>).NODE_ENV = prevEnv;
  }
});

test("resolveBackendOrigin enforces HTTPS on remote hosts and rejects embedded credentials", () => {
  const prevUrl = process.env.BACKEND_API_URL;
  try {
    process.env.BACKEND_API_URL = "http://example.com:8002";
    assert.throws(
      () => resolveBackendOrigin(),
      (err: unknown) => err instanceof ProxyConfigError && err.code === "INVALID_CONFIG",
    );

    process.env.BACKEND_API_URL = "https://user:pass@example.com";
    assert.throws(
      () => resolveBackendOrigin(),
      (err: unknown) => err instanceof ProxyConfigError && err.code === "INVALID_CONFIG",
    );

    process.env.BACKEND_API_URL = "https://api.example.com";
    assert.equal(resolveBackendOrigin().href, "https://api.example.com/");
  } finally {
    process.env.BACKEND_API_URL = prevUrl;
  }
});

test("resolveTimeoutMs clamps invalid values to default", () => {
  const prev = process.env.BACKEND_TIMEOUT_MS;
  try {
    process.env.BACKEND_TIMEOUT_MS = "250";
    assert.equal(resolveTimeoutMs(), 8000);
    process.env.BACKEND_TIMEOUT_MS = "12000";
    assert.equal(resolveTimeoutMs(), 12000);
  } finally {
    process.env.BACKEND_TIMEOUT_MS = prev;
  }
});
