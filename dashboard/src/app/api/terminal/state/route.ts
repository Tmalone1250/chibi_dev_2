import { proxyOperatorJson } from "@/lib/backend-proxy";

export const dynamic = "force-dynamic";

export async function GET(req: Request) {
  return proxyOperatorJson(req, "/api/terminal/state", { method: "GET" });
}
