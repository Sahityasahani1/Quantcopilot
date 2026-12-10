# Week 0 — Cross-Sectional Edge & Cost Reality Check

> **Verdict: the reported 20-day IC of 0.041 does not survive contact with costs.**
> Measured against **tradeable raw returns** the rank IC is **0.010** (4× smaller).
> The top-quintile long-only book has **no alpha vs. the equal-weight universe**
> (`alpha = -0.6%/yr`, `t = -0.24`), the long/short spread is **~0 net of costs**,
> and the one apparently strong result — a beta-hedged top-quintile book at
> `11.3%/yr` — is reproduced by a **no-model low-volatility quintile at `10.2%/yr`**.
> No model-specific, cost-surviving edge exists in the current 64-name signal.
> This is the correct baseline to build the 90-day plan against.

## What was built

| Artefact | Purpose |
|---|---|
| `ml_service/backtest_xs.py` | Non-overlapping cross-sectional backtester: cash/futures Indian cost model, beta-neutral legs, equal-weight benchmark, ADV capacity, per-year signal diagnostics, variant grid. |
| `ml_service/validation.py::compute_pbo` | CSCV Probability of Backtest Overfitting (Bailey–López de Prado), 1,000-split cap, works on any `(trials × periods)` return matrix. |
| `ml_service/tests/test_backtest_xs.py` | 11 tests: weight neutrality, symbol-keyed turnover, cost monotonicity, no-lookahead, PBO stable/overfit cases. |
| `ml_service/checkpoints/xs_backtest_report.json` | Full reproducible report for h=5 and h=20. |

Reproduce:

```powershell
$env:PYTHONPATH="C:\sahityaa\QuantCopliotFinal"
.\.venv\Scripts\python.exe -m ml_service.backtest_xs --horizons 5 20 --write-report
```

## Method

- Source: `ml_service/checkpoints/oof_cache.npz` (walk-forward OOF, 64 NSE names, 2016-06-08 → 2026-12-07).
- Rebalance every `h` **trading days**, hold exactly `h` days → **non-overlapping** realised returns
  (no overlapping-window Sharpe inflation).
- Costs: cash delivery STT 0.10%/side + brokerage 0.03% + exchange + SEBI + stamp + GST
  ≈ **15.5 bps buy / 14.0 bps sell**; single-stock futures ≈ 1.6 / 3.4 bps.
- Slippage is a scenario knob (0/5/10/20/40 bps/side); 10 bps is the base case.
- Capacity: max AUM keeping every position ≤ 1% of the name's 60-day traded value.
- PBO: CSCV over the variant grid (signal family × quantile × leg mode × neutralisation).

## Results (h = 20, the horizon the project claims)

| Portfolio | Net Sharpe | CAGR | Cost | Beta | Alpha vs EW | Alpha t |
|---|---:|---:|---:|---:|---:|---:|
| Equal-weight universe (benchmark) | 0.88 | 15.4% | — | 1.00 | — | — |
| Top-quintile long-only | 0.97 | 17.6% | 4.4%/yr | 0.97 | **-0.6%/yr** | **-0.24** |
| Long/short (dollar-neutral) | -0.20 | -3.1% | 9.1%/yr | -0.05 | -1.4%/yr | -0.33 |
| Long/short via futures | 0.17 | 1.4% | 4.6%/yr | -0.05 | — | — |

| Signal diagnostic (h=20) | Value |
|---|---:|
| IC vs volatility-normalised target (the reported metric) | 0.0409 |
| **IC vs raw forward return** | **0.0099** |
| IC vs beta-residual return | 0.0415 |
| Top-quintile raw excess | +0.8%/yr (t=1.23) |
| Long/short residual spread | +3.6%/yr gross-2, negative after costs |
| Capacity @ 1% ADV | ₹8.3 cr median, ₹0.7 cr p10 |
| PBO (90-variant grid) | 0.014 |
| **PBO (30 long-only variants)** | **0.44** |

h = 5 is unambiguously worse: long-only net Sharpe 0.41 with **alpha -11.7%/yr (t=-4.55)**,
costs 14.3%/yr, capacity ₹8.8 cr. There is no case for the short horizon.

## The four findings

1. **The headline IC is measured on the wrong target.** `y_true` is a volatility-normalised
   beta-residual. Ranking by it does not rank raw returns: IC drops **0.041 → 0.010**.
   Any 90-day target of "IC ≥ 0.05" must be restated on raw/excess returns or it optimises
   a metric that cannot be traded.

2. **The short leg has no signal.** Top-minus-bottom quintile residual spread is ≈ 0
   (t≈0.05, overlapping) and the bottom quintile is indistinguishable from average.
   Cross-sectional long/short is not supportable in this universe.

3. **The apparent hedged alpha is a low-volatility factor, not model skill.**

   | Hedged top-quintile book | Ann. return | Vol | Sharpe |
   |---|---:|---:|---:|
   | Model signal | 11.3% | 9.3% | 1.21 |
   | No-model low-beta quintile | 8.6% | 10.1% | 0.85 |
   | **No-model low-vol quintile** | **10.2%** | **8.1%** | **1.25** |

   The model's residual contribution over a free low-vol basket is ≈ 1%/yr — inside noise.

4. **Costs dominate at the current signal strength.** Monthly cash delivery costs
   ~4.4%/yr at 8.9× turnover; the raw top-quintile excess is 0.8%/yr. Even a perfect
   implementation is below the cost line. The edge must roughly triple before any
   cash-equity construction is viable.

## What this means for the 90-day plan

**Re-prioritise:**

1. **Fix the objective function before touching the model.** Add raw-return and
   beta-residual rank IC to `eval_oos.py` / `test_model_gates.py`; gate on
   *net spread after costs*, not normalised-target IC. Keep the old number as a
   diagnostic only.
2. **Train for the tradeable target.** The ensemble predicts the normalised z-score;
   add a cross-sectional ranking objective (RankIC / LambdaRank) or train on beta-residual
   returns directly, and report decile spread as a first-class metric.
3. **Breadth before architecture.** 64 names → NSE 200–500 raises the achievable
   information ratio roughly with √N; this is the cheapest real improvement.
4. **Own the low-vol factor explicitly or drop the claim.** If the product's honest edge
   is a low-volatility/quality tilt, say so, benchmark it against a low-vol index, and stop
   attributing it to the forecaster. If the product needs selection alpha, the current
   features are insufficient.
5. **De-prioritise** the DRL collapse fix and the ranges/UI polish until raw IC > 0.02
   and net long-only spread > costs. A confident UI over a zero-alpha signal is the
   fastest way to lose credibility.
6. **Keep the measurement harness permanently.** `backtest_xs.py` + `compute_pbo` become
   the promotion gate for every future model: no variant ships without a positive,
   cost-surviving, low-PBO net spread.

## Limitations (disclose, don't hide)

- 64-name universe; decile = 6 names, quintile = 12. Cross-sectional estimates are noisy.
- Equal-weight universe benchmark (no NIFTY history before 2023-08 in the cache).
- No sector map in the repo → beta-neutral only; sector neutrality unimplemented.
- Capacity at 1% ADV with a 60-day average; no square-root impact model or borrow costs.
- 2026 is a partial year and is the worst recent year (IC -0.085, top-excess -6%/yr) —
  possible regime break, not yet diagnosed.
