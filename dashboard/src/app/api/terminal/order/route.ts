import { proxyOperatorJson } from "@/lib/backend-proxy";

export const dynamic = "force-dynamic";

export async function POST(req: Request) {
  return proxyOperatorJson(req, "/api/terminal/order", { method: "POST", timeoutMs: 15000 });
}
