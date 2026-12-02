import { proxyOperatorJson } from "@/lib/backend-proxy";

export const dynamic = "force-dynamic";

export async function GET(
  req: Request,
  context: { params: Promise<{ pairAddress: string }> },
) {
  const { pairAddress } = await context.params;
  const url = new URL(req.url);
  return proxyOperatorJson(
    req,
    `/api/terminal/candles/${encodeURIComponent(pairAddress)}`,
    { method: "GET", search: url.search, timeoutMs: 12000 },
  );
}
