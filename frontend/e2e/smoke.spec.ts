import { expect, test } from "@playwright/test";

test("QuantCopilot renders the workstation or the auth gate", async ({ page }) => {
  await page.goto("/");
  const authGate = page.getByText(/Sign in to the multi-tenant trading workstation/i);
  const desk = page.getByRole("button", { name: /F&O Trading Desk/i });
  await expect(page.getByText(/quantcopilot/i).first()).toBeVisible({ timeout: 30_000 });
  await expect(authGate.or(desk)).toBeVisible({ timeout: 30_000 });
  if (await desk.isVisible().catch(() => false)) {
    await desk.click();
    await expect(page.getByText(/F&O MATRIX|OPTION CHAIN|CALL OPTIONS/i).first()).toBeVisible({ timeout: 30_000 });
  }
});
