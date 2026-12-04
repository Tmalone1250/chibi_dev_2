import { proxyOperatorJson } from "@/lib/backend-proxy";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type RouteContext = {
  params: Promise<{ path: string[] }>;
};

async function forward(
  req: Request,
  context: RouteContext,
  method: "GET" | "POST" | "PATCH" | "DELETE",
): Promise<Response> {
  const { path } = await context.params;
  if (
    !Array.isArray(path) ||
    path.length === 0 ||
    path.some((seg) => !seg || seg === "." || seg === ".." || seg.includes("/"))
  ) {
    return Response.json(
      { detail: "Invalid telegram-calls path.", code: "INVALID_PATH" },
      { status: 400 },
    );
  }
  const url = new URL(req.url);
  const backendPath = `/api/telegram-calls/${path.map(encodeURIComponent).join("/")}`;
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

export async function PATCH(req: Request, context: RouteContext) {
  return forward(req, context, "PATCH");
}

export async function DELETE(req: Request, context: RouteContext) {
  return forward(req, context, "DELETE");
}
