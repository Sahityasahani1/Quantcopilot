import { expect, test, type Page } from "@playwright/test";

/**
 * TRL 6 end-to-end flow.
 *
 * Run against a staging frontend built with:
 *   NEXT_PUBLIC_AUTH_REQUIRED=true
 *   NEXT_PUBLIC_API_URL=<api_gateway>
 *
 * The suite is serial because it registers one account, mutates its risk
 * limits, and finally latches the kill switch.
 */
test.describe.configure({ mode: "serial" });
test.use({ acceptDownloads: true });

const EMAIL = `e2e-${Date.now()}@example.com`;
const PASSWORD = "e2e-password-123";
const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

async function ensureAuthenticated(page: Page): Promise<void> {
  await page.goto("/");
  const signInCopy = page.getByText(/Sign in to the multi-tenant trading workstation/i);
  const desk = page.getByRole("button", { name: /F&O Trading Desk/i });
  // Wait for either the auth gate or the workstation; an immediate isVisible()
  // races client hydration on a slow CI runner.
  await expect(signInCopy.or(desk)).toBeVisible({ timeout: 30_000 });
  if (await desk.isVisible().catch(() => false)) {
    return; // Auth disabled in this build.
  }

  // Try the shared E2E account first; register it on the first run.
  await page.getByPlaceholder("trader@example.com").fill(EMAIL);
  await page.getByPlaceholder("At least 8 characters").fill(PASSWORD);
  await page.getByRole("button", { name: /^Sign in$/ }).click();

  const invalid = page.getByText(/Invalid email or password/i);
  const needsRegistration = await invalid
    .waitFor({ state: "visible", timeout: 4_000 })
    .then(() => true)
    .catch(() => false);

  if (needsRegistration) {
    await page.getByRole("button", { name: /Need an account\? Register/i }).click();
    await page.getByPlaceholder("trader@example.com").fill(EMAIL);
    await page.getByPlaceholder("At least 8 characters").fill(PASSWORD);
    await page.getByRole("button", { name: /^Create account$/ }).click();
  }

  await expect(desk).toBeVisible({
    timeout: 30_000,
  });
}

async function accessToken(page: Page): Promise<string> {
  return page.evaluate(() => {
    const raw = window.localStorage.getItem("qc.session.v1");
    if (!raw) return "";
    try {
      return (JSON.parse(raw) as { access_token?: string }).access_token || "";
    } catch {
      return "";
    }
  });
}

test.beforeEach(async ({ page }) => {
  await ensureAuthenticated(page);
});

test("registers and renders the trading desk", async ({ page }) => {
  await expect(page.getByText("QUANTCOPILOT", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: /F&O Trading Desk/i }).click();
  await expect(page.getByText(/F&O MATRIX|OPTION CHAIN|CALL OPTIONS/i).first()).toBeVisible({ timeout: 30_000 });
});

test("loads the Strategy Lab and deploys a signal to the OMS", async ({ page }) => {
  test.setTimeout(180_000);

  // The checkpoint usually emits HOLD_WAIT. Pin one actionable PPO stance so the
  // deploy path is exercised deterministically; the order still goes through the
  // real gateway OMS/RMS.
  const fakeSignal = {
    symbol: "INFY",
    currentPrice: 1500.0,
    recommendedAction: "SELL_SHORT",
    confidencePct: 61.5,
    stateValue: 0.12,
    policyEntropy: 0.94,
    actionDistribution: [
      { action: "BUY_LONG", probability: 0.1, probPct: 10.0, qValue: 0.0 },
      { action: "SELL_SHORT", probability: 0.615, probPct: 61.5, qValue: 0.2 },
      { action: "HOLD_WAIT", probability: 0.2, probPct: 20.0, qValue: 0.0 },
      { action: "HEDGE_REDUCE", probability: 0.085, probPct: 8.5, qValue: -0.1 },
    ],
    topSignalDrivers: [{ feature: "momentum_20d", importancePct: 31.2 }],
    suggestedStopLoss: 1470.0,
    suggestedTarget: 1560.0,
    recommendedQuantity: 10,
    sizingFactor: 0.5,
    timestamp: new Date().toISOString(),
  };
  await page.route("**/api/v1/strategy/drl-agent/**", async (route) => {
    await route.fulfill({
      status: 200,
      headers: {
        "content-type": "application/json",
        "access-control-allow-origin": "*",
      },
      body: JSON.stringify(fakeSignal),
    });
  });

  let orderPayload: Record<string, unknown> | null = null;
  page.on("request", (request) => {
    if (request.method() === "POST" && request.url().endsWith("/api/v1/orders")) {
      orderPayload = JSON.parse(request.postData() || "{}") as Record<string, unknown>;
    }
  });

  await page.getByRole("button", { name: /Strategy Lab/i }).click();
  const deploy = page.getByRole("button", { name: /Deploy Signal to OMS/i });
  await expect(deploy).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText("SHORT", { exact: true }).first()).toBeVisible({
    timeout: 30_000,
  });
  await expect(deploy).toBeEnabled({ timeout: 30_000 });

  await deploy.click();
  // A market-hours rejection is legitimate evidence: the request reached RMS.
  await expect(
    page.getByText(/OMS filled|Pre-trade risk|Cash market|KILL_SWITCH|HEDGE signals require/i).first(),
  ).toBeVisible({ timeout: 30_000 });

  expect(orderPayload).not.toBeNull();
  expect(orderPayload!.symbol).toBe("INFY");
  expect(orderPayload!.side).toBe("SELL");
  expect(orderPayload!.algo_id).toBe("strategy_lab_drl");
});

test("exports the account audit trail as CSV", async ({ page }) => {
  await page.getByRole("button", { name: /Order Blotter & Audit/i }).click();
  await expect(page.getByText(/Order Blotter & Audit Trail/i)).toBeVisible();
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: /Export Audit CSV/i }).click();
  const file = await download;
  expect(file.suggestedFilename()).toMatch(/sebi-audit-.*\.csv$/);
});

test("persists risk limits and enforces the kill switch", async ({ page }) => {
  await page.getByRole("button", { name: /Workstation Settings/i }).click();
  await expect(page.getByText(/WORKSTATION SETTINGS/i).first()).toBeVisible();

  const notional = page.getByLabel(/Max Order Notional/i);
  await notional.fill("250000");
  await page.getByRole("button", { name: /Save Risk Limits/i }).click();
  await expect(page.getByText(/Saved Successfully/i)).toBeVisible({ timeout: 15_000 });

  await page.reload();
  await page.getByRole("button", { name: /Workstation Settings/i }).click();
  await expect(page.getByLabel(/Max Order Notional/i)).toHaveValue("250000", { timeout: 15_000 });

  await page.getByRole("button", { name: /Emergency Kill Switch/i }).first().click();
  await page.getByRole("button", { name: /Engage Kill Switch/i }).click();
  await expect(page.getByText(/Trading is halted for this account/i)).toBeVisible({ timeout: 15_000 });

  const token = await accessToken(page);
  const response = await page.request.post(`${API_BASE}/api/v1/orders`, {
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    data: {
      client_order_id: `e2e-kill-${Date.now()}`,
      symbol: "RELIANCE",
      exchange: "NSE",
      segment: "EQ",
      product_type: "INTRADAY",
      side: "BUY",
      order_type: "MARKET",
      qty: 1,
      ltp: 100.0,
    },
  });
  expect(response.ok()).toBeTruthy();
  const order = (await response.json()) as { status: string; rejection_rule: string | null };
  expect(order.status).toBe("RISK_REJECTED");
  expect(order.rejection_rule).toBe("KILL_SWITCH");
});
