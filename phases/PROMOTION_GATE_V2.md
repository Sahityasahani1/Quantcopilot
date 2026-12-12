# Promotion Gate v2 — Tradeable Evidence over Directional Accuracy

**Status:** implemented in `ml_service/validation.py::evaluate_tradeable_promotion`
and wired into `ml_service/eval_oos.py` (TASK-AA18F4E5).
**Current verdict on the 211-name model:** **BLOCKED (6 failed gates)** — expected,
and consistent with `phases/WEEK0_XS_BACKTEST_FINDINGS.md`.

## Why the old gate was wrong

The previous gate required `h20 directional_accuracy >= 56%`. On a rising
universe that metric is dominated by the unconditional up-rate (`base_rate_up`
= 55.43% for h=20), so a model can "pass" by learning the market drift while
ranking returns no better than noise. It also used the vol-normalised
beta-residual target, which is not directly tradeable.

Evidence (h=20, `xs_backtest_report.json`):

| Metric | Value |
|---|---:|
| IC vs vol-normalised target (old headline) | 0.0563 |
| **IC vs raw forward return** | **0.0099** |
| **Long-only alpha vs equal-weight, after costs** | **-0.63%/yr (t = -0.24)** |
| **Beta-neutral long/short net spread** | **-3.09%/yr (t = -0.61)** |
| **Model-selection PBO** | **0.986** |
| Strategy-grid PBO | 0.014 |

## New gating criteria (h=20)

| Gate | Threshold | Current | Result |
|---|---|---:|---|
| Raw-return Rank IC | ≥ 0.02 | 0.0099 | GAP |
| Beta-residual Rank IC | ≥ 0.03 | 0.0415 | PASS |
| Long-only alpha vs EW (net) | ≥ +1.0%/yr | -0.63 | GAP |
| Long-only alpha t-stat | ≥ 2.0 | -0.24 | GAP |
| Beta-neutral L/S net spread | ≥ +2.0%/yr | -3.09 | GAP |
| Beta-neutral L/S net t-stat | ≥ 2.0 | -0.61 | GAP |
| Strategy-grid PBO | ≤ 0.50 | 0.014 | PASS |
| Model-selection PBO | ≤ 0.50 | 0.986 | GAP |

Safety/calibration gates are unchanged and still pass: features (56), CQR
coverage (80.00% / 95.00%), DRL max single class (55.27%), DRL net Sharpe
(1.663), DRL Deflated Sharpe Z (3.712).

## Sector neutrality (disclosed limitation)

The repository has no sector map, so a true sector-neutral PBO cannot be
computed. The gate uses the **beta-neutral long/short book** as the disclosed
proxy and says so in its output. Adding a sector map is a prerequisite for a
strict sector-neutral variant.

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
.\.venv\Scripts\python.exe -m ml_service.eval_oos       # exit 0 = promote, 2 = blocked
.\.venv\Scripts\python.exe -m pytest ml_service/tests/test_model_gates.py -q
```

`evaluate_tradeable_promotion(report, xs_report, horizon="20", thresholds={...})`
is importable, so shadow/CI promotion flows can call the same contract. Tests
cover an evidence-of-edge report (promotes), a no-edge report (blocks), and a
missing backtest report (fails closed).
