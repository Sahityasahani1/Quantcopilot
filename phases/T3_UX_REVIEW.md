# QuantCopilot frontend UX review

**Scope:** `frontend/` only. Source review plus local Next.js build and HTTP smoke check. Interactive browser review was blocked because the CUA browser host reported `The browser access host is unavailable`; therefore there are no screenshots or observed post-click states. Backend API calls also timed out, so signal/backtest/risk behavior could not be verified against live responses.

## Verification evidence

- `cd frontend && npm ci --foreground-scripts --no-audit --no-fund` — completed, 167 packages installed using the existing `package-lock.json`.
- `npm run build` — passed; Next.js 16.3.0 compiled, type-checked, and prerendered `/`, `/fno` and `/_not-found`.
- `npm run dev` — server ready at `http://localhost:3000`. `Invoke-WebRequest http://localhost:3000` returned **HTTP 200**, 77,984 bytes of HTML. This confirms document delivery, not hydrated UI interaction.
- Requests to `http://localhost:8000/api/v1/strategy/drl-agent/RELIANCE`, `/api/v1/strategy/drl-backtest`, `/api/v1/strategy/deep-forecast/RELIANCE?horizon=20`, and `/api/v1/portfolio/risk/gnn-metrics` each timed out after 3 seconds. No backend/API response or browser console was available.
- Browser inventory via `cua.getState()` returned `Browsers: Error: The browser access host is unavailable` (native apps unavailable too).

## Findings

### P1 — Strategy Lab presents plausible model output when API data is absent

`frontend/components/StrategyLab.tsx:181-185` only logs fetch exceptions to the console and clears the loading state; there is no visible error/retry state. A non-OK response also leaves state unchanged (`:144-180`). Meanwhile, forecast summary defaults to `BULLISH`, `74.2%`, `+2.5%`, and `±4.8%` (`:1314-1330`); confidence breakdown defaults to `82%`, `3.8%`, and `1.4%` (`:687-696`). Backtest chart legends and execution stats also show `+24.5%`, `+11.2%`, `<3.5 ms`, and `65.5%` without a result (`:868-872`, `:1034-1038`). With the API unreachable in this run, users could mistake fallback demo values for live model results. Show an explicit unavailable/demo state and suppress all numeric fallback claims until sourced.

### P1 — CQR confidence coverage is not explained at the point of use

The only explicit CQR wording found is in settings copy: “CQR quantile envelope (±80%/95%)” in `frontend/components/WorkstationSettingsView.tsx:335`. Strategy Lab’s trajectory table labels lower/upper 80% and 95% values but does not explain what those coverage levels mean, how they were calibrated, or whether they are empirical coverage (`frontend/components/StrategyLab.tsx:1680-1703`). The separate “Action Confidence,” “Neural Trend Confidence,” and “Model Certainty” are distinct measures but their relationship to the quantile bands is not made clear (`:536-541`, `:687-696`, `:1318-1320`). Add plain-language definitions/tooltips, horizon/unit context, and distinguish prediction intervals from directional confidence. Runtime values could not be checked because forecast API timed out.

### P1 — Small-screen navigation has no responsive collapse behavior

The app shell always lays out sidebar and main content side-by-side (`frontend/app/layout.tsx:22-25`). Sidebar width is fixed at 16rem or 4rem, with no breakpoint-based hide/drawer rule (`frontend/components/Sidebar.tsx:148-153`). On a phone the expanded navigation consumes a quarter or more of the viewport and leaves dense tables/charts cramped; users must know to collapse it, and no mobile menu affordance is evident. Add a mobile drawer/menu and verify key views at narrow widths.

### P2 — Portfolio inputs and icon-only actions have weak accessible names

In `frontend/components/AddPositionModal.tsx:75-103`, `:133-155`, and `:189-200`, labels are adjacent to controls but do not use `htmlFor`/matching IDs or wrap the inputs, so they are not programmatically associated. The ticker search relies on placeholder text for identification. The remove-position control in `frontend/app/page.tsx:375-380` is icon-only and its `title` is not a reliable accessible name; it is also visually hidden until row hover (`opacity-0 group-hover:opacity-100`), which excludes a clear keyboard-focus cue. Associate labels, add `aria-label` and `focus-visible` styles, and expose row actions on focus/touch.

### P2 — Strategy/backtest labels mix units and hide empty results

The forecast table uses `t+N` and “Time Offset” without stating whether steps are bars, days, or another interval (`frontend/components/StrategyLab.tsx:1695-1709`), while summary labels call horizon bars “Day” (`:1324`). The labels “Action Confidence,” “Conviction,” “Model Certainty,” and “Neural Trend Confidence” can read as interchangeable (`:536-541`, `:687-696`, `:1318-1320`). Backtest charts use sample-looking legend text even in the no-data state (see P1), and trade logs instead show a no-logs message (`:1056-1097`). Define units and terms consistently; use one explicit empty/error state across panels.

## Prioritized fix list

1. **P1:** Replace fabricated-looking fallbacks with explicit loading, live, demo, empty, and error states; retain the API error visibly and offer retry.
2. **P1:** Explain CQR interval coverage and calibration, label horizon units, and clearly separate interval coverage from directional/model confidence.
3. **P1:** Add responsive mobile navigation and test dense panels at phone/tablet widths.
4. **P2:** Programmatically associate form labels and name/focus icon-only actions for keyboard and assistive technology users.
5. **P2:** Standardize confidence/backtest terminology and empty-state copy across Strategy Lab panels.

**Journey status:** Portfolio input, signal view, backtest/risk panels, and CQR display were traced in source. Interactive journey completion, responsive rendering, accessibility tree, and browser console checks remain unverified due to unavailable browser host; signal/backtest/forecast/risk data remain unverified due to API timeouts.

**Remediation status (updated):** The P1/P2 UX fixes (explicit loading/error/empty states in `StrategyLab.tsx`, CQR interval/confidence explanations, responsive sidebar/navigation, accessible form labels and icon-only actions, and fixed 20-bar horizon on `/api/v1/strategy/deep-forecast/{symbol}`) have been implemented across `frontend/` and `backend/app/routers/strategy.py`.
