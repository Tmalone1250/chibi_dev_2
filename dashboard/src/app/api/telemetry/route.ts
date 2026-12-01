import {
  isValidReconstructedTelemetry,
  proxyBackendJson,
} from "@/lib/backend-proxy";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET() {
  return proxyBackendJson("/api/telemetry", {
    validate: isValidReconstructedTelemetry,
  });
}
