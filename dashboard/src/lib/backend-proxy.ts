/**
 * Server-only proxy helper for Next.js Route Handlers -> FastAPI backend.
 * - Uses BACKEND_API_URL (with SOLANA_AGENT_URL compatibility fallback), BACKEND_API_KEY, BACKEND_TIMEOUT_MS.
 * - Never falls back to localhost in production / Vercel.
 * - Enforces HTTPS for remote upstreams, rejects embedded credentials, rejects redirects on authenticated telemetry.
 * - Distinguishes MISSING_CONFIG, INVALID_CONFIG, TIMEOUT, UPSTREAM_UNREACHABLE, UPSTREAM_UNAUTHORIZED,
 *   UPSTREAM_HTTP_ERROR, INVALID_JSON, and INVALID_SCHEMA without leaking secrets or raw upstream bodies.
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
  | "INVALID_SCHEMA"
  | "CSRF_REJECTED";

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
  const configured = (
    process.env.BACKEND_API_URL ||
    process.env.SOLANA_AGENT_URL ||
    ""
  ).trim();

  if (!configured) {
    if (isProductionRuntime()) {
      throw new ProxyConfigError(
        "MISSING_CONFIG",
        "Backend telemetry origin is not configured.",
      );
    }
    return new URL(LOCAL_DEV_DEFAULT_URL);
  }

  let origin: URL;
  try {
    origin = new URL(configured);
  } catch {
    throw new ProxyConfigError("INVALID_CONFIG", "Backend telemetry origin URL is invalid.");
  }

  if (origin.username || origin.password) {
    throw new ProxyConfigError(
      "INVALID_CONFIG",
      "Backend telemetry origin must not contain embedded credentials.",
    );
  }
  if (origin.protocol !== "https:" && !isPrivateOrLocalHost(origin.hostname)) {
    throw new ProxyConfigError(
      "INVALID_CONFIG",
      "Remote backend telemetry origin must use HTTPS.",
    );
  }
  return origin;
}

export function resolveTimeoutMs(): number {
  const parsed = Number(process.env.BACKEND_TIMEOUT_MS || DEFAULT_TIMEOUT_MS);
  return Number.isFinite(parsed) && parsed >= 1000 ? parsed : DEFAULT_TIMEOUT_MS;
}

export function isValidReconstructedTelemetry(payload: unknown): boolean {
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
    return false;
  }
  const obj = payload as Record<string, unknown>;
  if (typeof obj.focus_state !== "string" || typeof obj.execution_mode !== "string") {
    return false;
  }
  if (typeof obj.sol_balance !== "number" || !Number.isFinite(obj.sol_balance)) {
    return false;
  }
  if (typeof obj.daily_pnl_sol !== "number" || !Number.isFinite(obj.daily_pnl_sol)) {
    return false;
  }
  const hasPositions =
    Array.isArray(obj.active_positions) ||
    Array.isArray(obj.chart_positions) ||
    Array.isArray(obj.whale_positions);
  return hasPositions;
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
    method?: "GET" | "POST";
    body?: string;
    search?: string;
    validate?: (payload: unknown) => boolean;
  },
): Promise<Response> {
  const method = options?.method ?? "GET";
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
  if (options?.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }

  let upstream: Response;
  try {
    upstream = await fetch(target.href, {
      method,
      headers,
      body: options?.body,
      cache: "no-store",
      // Reject redirects so Bearer credentials or authenticated telemetry are never redirected unexpectedly
      redirect: "error",
      signal: AbortSignal.timeout(resolveTimeoutMs()),
    });
  } catch (err) {
    const isTimeout =
      err instanceof Error &&
      (err.name === "TimeoutError" || err.name === "AbortError");
    console.error(`[backend-proxy] ${method} ${path} failed (${isTimeout ? "TIMEOUT" : "UNREACHABLE"})`);
    return errorResponse(
      isTimeout ? "TIMEOUT" : "UPSTREAM_UNREACHABLE",
      isTimeout ? "Backend telemetry request timed out." : "Backend telemetry service is unreachable.",
      503,
    );
  }

  if (upstream.status === 401 || upstream.status === 403) {
    return errorResponse(
      "UPSTREAM_UNAUTHORIZED",
      "Backend telemetry authentication failed.",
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
      "Backend telemetry payload does not match the expected contract.",
      502,
    );
  }

  return Response.json(parsed, {
    status: 200,
    headers: NO_STORE_HEADERS,
  });
}

export async function proxyBackendCsv(
  path: string,
  filename: string,
  search?: string,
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
  if (search) {
    target.search = search;
  }

  const headers: Record<string, string> = {};
  const apiKey = (process.env.BACKEND_API_KEY || "").trim();
  if (apiKey) {
    headers.Authorization = `Bearer ${apiKey}`;
  }

  try {
    const upstream = await fetch(target.href, {
      method: "GET",
      headers,
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(Math.max(resolveTimeoutMs(), 15000)),
    });

    if (upstream.status === 401 || upstream.status === 403) {
      return errorResponse("UPSTREAM_UNAUTHORIZED", "Export authentication failed.", upstream.status);
    }
    if (!upstream.ok) {
      return errorResponse("UPSTREAM_HTTP_ERROR", `CSV export failed with HTTP ${upstream.status}.`, 502);
    }

    const csvText = await upstream.text();
    return new Response(csvText, {
      status: 200,
      headers: {
        ...NO_STORE_HEADERS,
        "Content-Type": "text/csv; charset=utf-8",
        "Content-Disposition": `attachment; filename="${filename}"`,
      },
    });
  } catch (err) {
    const isTimeout =
      err instanceof Error &&
      (err.name === "TimeoutError" || err.name === "AbortError");
    return errorResponse(
      isTimeout ? "TIMEOUT" : "UPSTREAM_UNREACHABLE",
      isTimeout ? "CSV export timed out." : "CSV export unavailable.",
      503,
    );
  }
}

export function isSameOriginMutation(req: Request): boolean {
  const method = req.method.toUpperCase();
  if (method === "GET" || method === "HEAD" || method === "OPTIONS") {
    return true;
  }
  const host = (req.headers.get("x-forwarded-host") || req.headers.get("host") || "").trim().toLowerCase();
  const originHeader = (req.headers.get("origin") || "").trim();
  const refererHeader = (req.headers.get("referer") || "").trim();

  if (!host) {
    return true;
  }
  if (originHeader) {
    try {
      const originUrl = new URL(originHeader);
      return originUrl.host.toLowerCase() === host;
    } catch {
      return false;
    }
  }
  if (refererHeader) {
    try {
      const refUrl = new URL(refererHeader);
      return refUrl.host.toLowerCase() === host;
    } catch {
      return false;
    }
  }
  // Allow same-origin server-side/CLI calls with no Origin/Referer only when Fetch-Site is not cross-site
  const secFetchSite = (req.headers.get("sec-fetch-site") || "").trim().toLowerCase();
  if (secFetchSite && secFetchSite !== "same-origin" && secFetchSite !== "none") {
    return false;
  }
  return true;
}

export async function proxyOperatorJson(
  req: Request,
  path: string,
  options?: {
    method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
    search?: string;
    timeoutMs?: number;
  },
): Promise<Response> {
  const method = (options?.method ?? req.method.toUpperCase()) as "GET" | "POST" | "PUT" | "PATCH" | "DELETE";

  if (!isSameOriginMutation(req)) {
    return errorResponse("CSRF_REJECTED", "Cross-origin operator mutation rejected.", 403);
  }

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
  const opKey = (process.env.OPERATOR_API_KEY || process.env.BACKEND_API_KEY || "").trim();
  if (opKey) {
    headers.Authorization = `Bearer ${opKey}`;
    headers["X-Operator-Key"] = opKey;
  }
  const idemKey = (req.headers.get("x-idempotency-key") || "").trim();
  if (idemKey) {
    headers["X-Idempotency-Key"] = idemKey;
  }

  let bodyText: string | undefined;
  if (method === "POST" || method === "PATCH" || method === "PUT") {
    try {
      const raw = await req.text();
      if (raw.trim()) {
        bodyText = raw;
        headers["Content-Type"] = "application/json";
      }
    } catch {
      bodyText = undefined;
    }
  }

  let upstream: Response;
  try {
    upstream = await fetch(target.href, {
      method,
      headers,
      body: bodyText,
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(options?.timeoutMs ?? Math.max(resolveTimeoutMs(), 12000)),
    });
  } catch (err) {
    const isTimeout =
      err instanceof Error &&
      (err.name === "TimeoutError" || err.name === "AbortError");
    return errorResponse(
      isTimeout ? "TIMEOUT" : "UPSTREAM_UNREACHABLE",
      isTimeout ? "Operator backend request timed out." : "Operator backend service is unreachable.",
      503,
    );
  }

  let parsed: unknown = null;
  try {
    parsed = await upstream.json();
  } catch {
    parsed = null;
  }

  if (!upstream.ok) {
    const detail =
      parsed && typeof parsed === "object" && "detail" in parsed && typeof (parsed as Record<string, unknown>).detail === "string"
        ? String((parsed as Record<string, unknown>).detail)
        : `Backend returned HTTP ${upstream.status}.`;
    const code: ProxyErrorCode =
      upstream.status === 401 || upstream.status === 403 ? "UPSTREAM_UNAUTHORIZED" : "UPSTREAM_HTTP_ERROR";
    return errorResponse(code, detail, upstream.status >= 500 ? 502 : upstream.status);
  }

  if (parsed === null) {
    return errorResponse("INVALID_JSON", "Backend returned invalid JSON.", 502);
  }

  return Response.json(parsed, {
    status: 200,
    headers: NO_STORE_HEADERS,
  });
}
