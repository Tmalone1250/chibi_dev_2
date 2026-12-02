import { proxyOperatorJson } from "@/lib/backend-proxy";

export const dynamic = "force-dynamic";

export async function POST(
  req: Request,
  context: { params: Promise<{ proposalId: string; action: string }> },
) {
  const { proposalId, action } = await context.params;
  if (action !== "approve" && action !== "reject") {
    return Response.json({ detail: "Invalid proposal action" }, { status: 400 });
  }
  return proxyOperatorJson(
    req,
    `/api/terminal/proposals/${encodeURIComponent(proposalId)}/${action}`,
    { method: "POST", timeoutMs: 15000 },
  );
}
