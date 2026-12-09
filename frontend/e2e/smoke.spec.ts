import { expect, test } from "@playwright/test";

test("QuantCopilot trading desk renders core widgets cleanly", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText(/QUANTCOPILOT AI/i)).toBeVisible();
  await expect(page.getByText(/OPTION CHAIN/i)).toBeVisible();
});
