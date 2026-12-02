import { proxyOperatorJson } from "@/lib/backend-proxy";

export const dynamic = "force-dynamic";

export async function POST(
  req: Request,
  context: { params: Promise<{ mint: string; action: string }> },
) {
  const { mint, action } = await context.params;
  if (action !== "ownership" && action !== "protection" && action !== "sell") {
    return Response.json({ detail: "Invalid position action" }, { status: 400 });
  }
  return proxyOperatorJson(
    req,
    `/api/terminal/positions/${encodeURIComponent(mint)}/${action}`,
    { method: "POST", timeoutMs: 15000 },
  );
}
