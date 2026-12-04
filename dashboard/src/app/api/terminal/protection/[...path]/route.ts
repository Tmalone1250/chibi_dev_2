import { proxyOperatorJson } from "@/lib/backend-proxy";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type RouteContext = {
  params: Promise<{ path: string[] }>;
};

const ALLOWED_PREFIXES = new Set([
  "protections",
  "protection-presets",
  "alerts",
  "positions",
]);

async function forward(
  req: Request,
  context: RouteContext,
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE",
): Promise<Response> {
  const { path } = await context.params;
  if (
    !Array.isArray(path) ||
    path.length === 0 ||
    !ALLOWED_PREFIXES.has(path[0]) ||
    path.some((seg) => !seg || seg === "." || seg === ".." || seg.includes("/"))
  ) {
    return Response.json(
      { detail: "Invalid protection API path.", code: "INVALID_PATH" },
      { status: 400 },
    );
  }
  const url = new URL(req.url);
  const backendPath = `/api/terminal/${path.map(encodeURIComponent).join("/")}`;
  return proxyOperatorJson(req, backendPath, {
    method,
    search: url.search,
  });
}

export async function GET(req: Request, context: RouteContext) {
  return forward(req, context, "GET");
}

export async function POST(req: Request, context: RouteContext) {
  return forward(req, context, "POST");
}

export async function PUT(req: Request, context: RouteContext) {
  return forward(req, context, "PUT");
}

export async function PATCH(req: Request, context: RouteContext) {
  return forward(req, context, "PATCH");
}

export async function DELETE(req: Request, context: RouteContext) {
  return forward(req, context, "DELETE");
}
