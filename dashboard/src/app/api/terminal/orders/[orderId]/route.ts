import { proxyOperatorJson } from "@/lib/backend-proxy";

export const dynamic = "force-dynamic";

export async function PATCH(
  req: Request,
  context: { params: Promise<{ orderId: string }> },
) {
  const { orderId } = await context.params;
  return proxyOperatorJson(req, `/api/terminal/orders/${encodeURIComponent(orderId)}`, {
    method: "PATCH",
  });
}

export async function DELETE(
  req: Request,
  context: { params: Promise<{ orderId: string }> },
) {
  const { orderId } = await context.params;
  return proxyOperatorJson(req, `/api/terminal/orders/${encodeURIComponent(orderId)}`, {
    method: "DELETE",
  });
}
