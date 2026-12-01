import { NextRequest } from "next/server";
import { proxyBackendCsv } from "@/lib/backend-proxy";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: NextRequest) {
  return proxyBackendCsv(
    "/api/export/decisions.csv",
    "chibi_decisions.csv",
    request.nextUrl.search,
  );
}
