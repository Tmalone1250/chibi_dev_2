import { proxyBackendJson } from "@/lib/backend-proxy";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function POST() {
  return proxyBackendJson("/api/webhooks/helius/sync", { method: "POST" });
}
