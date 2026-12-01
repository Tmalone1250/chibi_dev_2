/**
 * Server-only proxy helper for Next.js Route Handlers -> FastAPI backend.
 * Keeps BACKEND_API_URL and BACKEND_API_KEY strictly off the browser bundle,
 * supports local HTTP (localhost/127.0.0.1/private hosts) and HTTPS Cloudflare Tunnels,
 * and surfaces clear diagnostics on failure.
 */

const DEFAULT_BACKEND_URL = "http://127.0.0.1:8002";
const DEFAULT_TIMEOUT_MS = 8000;
const NO_STORE_HEADERS = { "Cache-Control": "no-store, max-age=0" };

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
  const raw = (
    process.env.BACKEND_API_URL ||
    process.env.SOLANA_AGENT_URL ||
    DEFAULT_BACKEND_URL
  ).trim();
  const origin = new URL(raw);
  if (origin.username || origin.password) {
    throw new Error("BACKEND_API_URL must not contain embedded credentials");
  }
  if (origin.protocol !== "https:" && !isPrivateOrLocalHost(origin.hostname)) {
    throw new Error(
      `Refusing insecure HTTP to remote host '${origin.hostname}'. Use https:// (e.g., Cloudflare Tunnel).`,
    );
  }
  return origin;
}

export function resolveTimeoutMs(): number {
  const parsed = Number(process.env.BACKEND_TIMEOUT_MS || DEFAULT_TIMEOUT_MS);
  return Number.isFinite(parsed) && parsed >= 1000 ? parsed : DEFAULT_TIMEOUT_MS;
}

export async function proxyBackendJson(
  path: string,
  options?: { method?: "GET" | "POST"; body?: string; search?: string },
): Promise<Response> {
  const method = options?.method ?? "GET";
  try {
    const origin = resolveBackendOrigin();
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

    const upstream = await fetch(target.href, {
      method,
      headers,
      body: options?.body,
      cache: "no-store",
      redirect: target.protocol === "https:" ? "follow" : "error",
      signal: AbortSignal.timeout(resolveTimeoutMs()),
    });

    const text = await upstream.text();
    let parsed: unknown = null;
    try {
      parsed = text ? JSON.parse(text) : {};
    } catch {
      parsed = { detail: text || `Upstream returned HTTP ${upstream.status}` };
    }

    return Response.json(parsed, {
      status: upstream.status,
      headers: NO_STORE_HEADERS,
    });
  } catch (err) {
    const message = err instanceof Error ? err.message : "Unknown proxy error";
    console.error(`[backend-proxy] ${method} ${path} failed:`, message);
    return Response.json(
      {
        detail: "Backend unreachable",
        error: message,
        path,
      },
      { status: 503, headers: NO_STORE_HEADERS },
    );
  }
}

export async function proxyBackendCsv(
  path: string,
  filename: string,
  search?: string,
): Promise<Response> {
  try {
    const origin = resolveBackendOrigin();
    const target = new URL(path, origin);
    if (search) {
      target.search = search;
    }

    const headers: Record<string, string> = {};
    const apiKey = (process.env.BACKEND_API_KEY || "").trim();
    if (apiKey) {
      headers.Authorization = `Bearer ${apiKey}`;
    }

    const upstream = await fetch(target.href, {
      method: "GET",
      headers,
      cache: "no-store",
      redirect: target.protocol === "https:" ? "follow" : "error",
      signal: AbortSignal.timeout(Math.max(resolveTimeoutMs(), 15000)),
    });

    if (!upstream.ok) {
      return Response.json(
        { detail: `CSV export failed with HTTP ${upstream.status}` },
        { status: upstream.status, headers: NO_STORE_HEADERS },
      );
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
    const message = err instanceof Error ? err.message : "Unknown CSV proxy error";
    console.error(`[backend-proxy] CSV ${path} failed:`, message);
    return Response.json(
      { detail: "CSV export unavailable", error: message },
      { status: 503, headers: NO_STORE_HEADERS },
    );
  }
}
