/**
 * Server-only proxy helper for Next.js Route Handlers -> CHIBI Terminal FastAPI backend.
 * - Uses BACKEND_API_URL, BACKEND_API_KEY, and BACKEND_TIMEOUT_MS (server-side only).
 * - Never falls back to localhost in production / Vercel.
 * - Enforces HTTPS for remote upstreams, rejects embedded credentials, and rejects redirects.
 * - Returns structured error codes without leaking secrets or raw upstream bodies.
 */

const LOCAL_DEV_DEFAULT_URL = "http://127.0.0.1:8002";
const DEFAULT_TIMEOUT_MS = 8000;
const NO_STORE_HEADERS = { "Cache-Control": "no-store, max-age=0" };

export type ProxyErrorCode =
  | "MISSING_CONFIG"
  | "INVALID_CONFIG"
  | "TIMEOUT"
  | "UPSTREAM_UNREACHABLE"
  | "UPSTREAM_UNAUTHORIZED"
  | "UPSTREAM_HTTP_ERROR"
  | "INVALID_JSON"
  | "INVALID_SCHEMA";

export class ProxyConfigError extends Error {
  readonly code: "MISSING_CONFIG" | "INVALID_CONFIG";

  constructor(code: "MISSING_CONFIG" | "INVALID_CONFIG", message: string) {
    super(message);
    this.name = "ProxyConfigError";
    this.code = code;
  }
}

function isProductionRuntime(): boolean {
  return process.env.VERCEL === "1" || process.env.NODE_ENV === "production";
}

function isPrivateOrLocalHost(hostname: string): boolean {
  const h = hostname.toLowerCase();
  if (h === "localhost" || h === "127.0.0.1" || h === "::1" || h === "backend") {
    return true;
  }
  if (h.startsWith("10.") || h.startsWith("192.168.") || h.startsWith("100.")) {
    return true;
  }
  return false;
}

export function resolveBackendOrigin(): URL {
  const configured = (process.env.BACKEND_API_URL || "").trim();

  if (!configured) {
    if (isProductionRuntime()) {
      throw new ProxyConfigError(
        "MISSING_CONFIG",
        "Backend API origin is not configured.",
      );
    }
    return new URL(LOCAL_DEV_DEFAULT_URL);
  }

  let origin: URL;
  try {
    origin = new URL(configured);
  } catch {
    throw new ProxyConfigError("INVALID_CONFIG", "Backend API origin URL is invalid.");
  }

  if (origin.username || origin.password) {
    throw new ProxyConfigError(
      "INVALID_CONFIG",
      "Backend API origin must not contain embedded credentials.",
    );
  }
  if (origin.protocol !== "https:" && !isPrivateOrLocalHost(origin.hostname)) {
    throw new ProxyConfigError(
      "INVALID_CONFIG",
      "Remote backend API origin must use HTTPS.",
    );
  }
  return origin;
}

export function resolveTimeoutMs(): number {
  const parsed = Number(process.env.BACKEND_TIMEOUT_MS || DEFAULT_TIMEOUT_MS);
  return Number.isFinite(parsed) && parsed >= 1000 ? parsed : DEFAULT_TIMEOUT_MS;
}

function errorResponse(code: ProxyErrorCode, detail: string, status: number): Response {
  return Response.json(
    { detail, code },
    { status, headers: NO_STORE_HEADERS },
  );
}

export async function proxyBackendJson(
  path: string,
  options?: {
    search?: string;
    validate?: (payload: unknown) => boolean;
  },
): Promise<Response> {
  let origin: URL;
  try {
    origin = resolveBackendOrigin();
  } catch (err) {
    if (err instanceof ProxyConfigError) {
      return errorResponse(err.code, err.message, 503);
    }
    return errorResponse("INVALID_CONFIG", "Invalid backend configuration.", 503);
  }

  const target = new URL(path, origin);
  if (options?.search) {
    target.search = options.search;
  }

  const headers: Record<string, string> = {
    Accept: "application/json",
  };
  const apiKey = (process.env.BACKEND_API_KEY || "").trim();
  if (apiKey) {
    headers.Authorization = `Bearer ${apiKey}`;
  }

  let upstream: Response;
  try {
    upstream = await fetch(target.href, {
      method: "GET",
      headers,
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(resolveTimeoutMs()),
    });
  } catch (err) {
    const isTimeout =
      err instanceof Error &&
      (err.name === "TimeoutError" || err.name === "AbortError");
    console.error(`[backend-proxy] GET ${path} failed (${isTimeout ? "TIMEOUT" : "UNREACHABLE"})`);
    return errorResponse(
      isTimeout ? "TIMEOUT" : "UPSTREAM_UNREACHABLE",
      isTimeout ? "Backend request timed out." : "Backend service is unreachable.",
      503,
    );
  }

  if (upstream.status === 401 || upstream.status === 403) {
    return errorResponse(
      "UPSTREAM_UNAUTHORIZED",
      "Backend authentication failed.",
      upstream.status,
    );
  }

  if (!upstream.ok) {
    return errorResponse(
      "UPSTREAM_HTTP_ERROR",
      `Backend returned HTTP ${upstream.status}.`,
      upstream.status >= 500 ? 502 : upstream.status,
    );
  }

  let parsed: unknown;
  try {
    parsed = await upstream.json();
  } catch {
    return errorResponse("INVALID_JSON", "Backend returned invalid JSON.", 502);
  }

  if (options?.validate && !options.validate(parsed)) {
    return errorResponse(
      "INVALID_SCHEMA",
      "Backend response does not match expected contract.",
      502,
    );
  }

  return Response.json(parsed, {
    status: 200,
    headers: NO_STORE_HEADERS,
  });
}
