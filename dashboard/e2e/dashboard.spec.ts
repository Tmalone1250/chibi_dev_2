import { expect, test } from "@playwright/test";

test("renders CHIBI workstation panels on desktop and mobile without horizontal overflow", async ({
  page,
}) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "CHIBI" })).toBeVisible();
  await expect(page.getByTestId("connection-badge")).toBeVisible();
  await expect(page.getByTestId("sol-equity")).toContainText("SOL");
  await expect(page.getByRole("heading", { name: /Selected Active Position/i })).toBeVisible();
  await expect(page.getByRole("heading", { name: /Active Trades/i })).toBeVisible();
  await expect(page.getByRole("heading", { name: /Candidate Pipeline/i })).toBeVisible();
  await expect(page.getByRole("heading", { name: /AI Decisions Feed/i })).toBeVisible();
  await expect(page.getByRole("heading", { name: /Recent Closed Lifecycles/i })).toBeVisible();

  // Mobile layout check (390x844): no whole-page horizontal overflow
  await page.setViewportSize({ width: 390, height: 844 });
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
  );
  expect(overflow).toBe(false);
});
