import { proxyBackendCsv } from "@/lib/backend-proxy";

export const dynamic = "force-dynamic";

export async function GET(req: Request) {
  const url = new URL(req.url);
  return proxyBackendCsv(
    "/api/export/discovery.csv",
    "chibi_discovery_telemetry.csv",
    url.search,
  );
}
