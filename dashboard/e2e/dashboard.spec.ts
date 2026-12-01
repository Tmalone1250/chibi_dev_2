import { expect, test } from "@playwright/test";

test("renders main dashboard panels from /api/telemetry", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Chibi Trading Agent" })).toBeVisible();
  await expect(page.getByTestId("focus-state-badge")).toBeVisible();
  await expect(page.getByTestId("sol-equity")).toContainText("SOL");
  await expect(page.getByRole("heading", { name: /Rotating Watchlist/i })).toBeVisible();
  await expect(page.getByRole("heading", { name: /Whale Radar/i })).toBeVisible();
  await expect(page.getByRole("heading", { name: /Recent Closed Trades/i })).toBeVisible();
});
