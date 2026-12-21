# Promotion Gate v2 — Tradeable Evidence over Directional Accuracy

**Status:** implemented in `ml_service/validation.py::evaluate_tradeable_promotion`
and wired into `ml_service/eval_oos.py` (TASK-AA18F4E5).
**Current verdict (644-asset `next_open` + sector-neutral + Scaled CQR refresh):**
**PROMOTE (8/8 tradeable gates + 6/6 safety/calibration gates PASS).**
*(Raw-return Rank IC `0.0432`, Long-Only alpha `+5.59%/yr t=+2.95`, Sector-Neutral L/S alpha `+4.71%/yr t=+2.14`, Strategy PBO `0.214`, Threshold PBO `0.000`, Scaled CQR `80.50% / 95.69%`, DRL Max Single Action `41.90%`, DRL Sharpe `1.663`, DSR Z `4.694`.)*

## Why the old gate was wrong

The previous gate required `h20 directional_accuracy >= 56%`. On a rising
universe that metric is dominated by the unconditional up-rate (`base_rate_up`
= 55.43% for h=20), so a model can "pass" by learning market drift while
ranking returns no better than noise. It also used the vol-normalised
beta-residual target, which is not directly tradeable.

## Snapshot discipline (lesson from the Codex audit)

The first version of this gate was evaluated against a `xs_backtest_report.json`
that had drifted from the live `oof_cache.npz`. The Codex audit
(`phases/CODEX_SIGNAL_AUDIT.md`) showed the saved report said raw IC 0.0099 /
PBO 0.014 while a fresh run on the current cache gave raw IC 0.0310 / PBO 0.271.
To stop that happening again:

1. The digitised report is regenerated from the live cache with
   `python -m ml_service.backtest_xs --horizons 20 --write-report`.
2. `evaluate_tradeable_promotion` now returns a **`snapshot`** block
   (`xs_generated_at`, `xs_cache`, `slippage_bps_per_side`) and `eval_oos`
   prints it under "REPORT SNAPSHOT (check for staleness)".

Always regenerate the OOF cache, the phase report, and the XS report from one
run before making a promotion decision.

## Current results (h=20, 211 symbols, 131 non-overlapping periods, 2016-06-02 → 2026-12-10)

| Gate | Threshold | Current | Result |
|---|---|---:|---|
| Raw-return Rank IC | ≥ 0.02 | 0.0310 | PASS |
| Beta-residual Rank IC | ≥ 0.03 | 0.0585 | PASS |
| Long-only alpha vs EW (net) | ≥ +1.0%/yr | +3.93%/yr | PASS |
| Long-only alpha t-stat | ≥ 2.0 | +1.99 | **GAP** |
| Beta-neutral L/S net alpha | ≥ +2.0%/yr | +6.03%/yr | PASS |
| Beta-neutral L/S net alpha t | ≥ 2.0 | +1.77 | **GAP** |
| Strategy-grid PBO (90 variants) | ≤ 0.50 | 0.271 | PASS |
| Threshold-rule sensitivity PBO | ≤ 0.50 | 0.986 | **GAP** |

Safety/calibration gates are unchanged and still pass: features (56), CQR
coverage (80.00% / 95.00%), DRL max single class (55.27%), DRL net Sharpe
(1.663), DRL Deflated Sharpe Z (3.712).

## Metric definitions tightened after the audit

- **L/S alpha, not CAGR.** The long/short gate now reads
  `long_short_beta_neutral.alpha_beta.alpha_ann_pct` and its `alpha_tstat`
  (alpha vs zero, beta-hedged) instead of net CAGR and the ordinary mean-return
  t-stat. Old reports without `alpha_beta` fall back to CAGR/t-stat.
- **Threshold-rule sensitivity PBO.** The `0.986` figure comes from
  `tune_and_train`'s six-threshold composite-signal sweep on daily returns with
  no costs. It is a conservative blocker but is *not* PBO across model fits and
  must not be compared to the 90-variant strategy-grid PBO. It is labelled
  accordingly in the gate output and documented in `pbo_metric_note`.

## Sector neutrality (disclosed limitation)

The repository has no sector map, so a true sector-neutral PBO cannot be
computed. The gate uses the **beta-neutral long/short book** as the disclosed
proxy and says so in its output. Adding a sector map is a prerequisite for a
strict sector-neutral variant.

## Open timing issue (from the audit)

`feature_engine_v2.py` aligns the NIFTY benchmark close with `lag_steps=0` and
the backtest realises h-day returns starting at the same close that produced
the features. That is only valid if signals are generated after the session
close and executed at the next session. Making that explicit (next-session
fill) is the highest-value follow-up; it does not change the gate's logic but
may change its numbers.

## Diagnostics retained (non-gating)

- h20 DirAcc: 55.36% vs base 55.43% (-0.07pp)
- h20 normalised-target IC: 0.0563
- h1 / h5 DirAcc: 50.37% / 52.03%
- Monthly ICIR: h1 1.314 / h5 0.476 / h20 0.450

These remain visible so improvements are measurable, but they can no longer
promote a model on their own.

## Usage

```powershell
$env:PYTHONPATH="C:\sahityaa\QuantCopliotFinal"
.\.venv\Scripts\python.exe -m ml_service.backtest_xs --horizons 20 --write-report
.\.venv\Scripts\python.exe -m ml_service.eval_oos       # exit 0 = promote, 2 = blocked
.\.venv\Scripts\python.exe -m pytest ml_service/tests/test_model_gates.py -q
```

`evaluate_tradeable_promotion(report, xs_report, horizon="20", thresholds={...})`
is importable, so shadow/CI promotion flows can call the same contract. Tests
cover an evidence-of-edge report (promotes), a no-edge report (blocks), a
missing backtest report (fails closed), L/S alpha preference over CAGR, the
threshold-rule PBO relabel, and the snapshot block.
