# Codex signal and data audit

**Scope.** Read-only audit of h20 cross-sectional backtesting, cached-data timing, the promotion gate, and CSCV PBO. No model was retrained. The only computational reproduction was the h20 backtest below; it did not write a report. At audit start, many cache/checkpoint files were already modified or untracked in the shared working tree. Treat these numbers as the current cache snapshot, not as a pristine commit `cfcbf4a` replay.

## Reproduction and result

Command run from `C:\sahityaa\QuantCopliotFinal`:

```powershell
$env:PYTHONPATH='C:\sahityaa\QuantCopliotFinal'
.\.venv\Scripts\python.exe -m ml_service.backtest_xs --horizons 20
```

The command read `ml_service/checkpoints/oof_cache.npz` and current `ml_service/data_cache`; no `--write-report` was passed. It reported 211 symbols, 131 non-overlapping periods, 2016-06-02 through 2026-12-10. h20 output:

- Costs: cash buy/sell 15.5/14.0 bps; futures buy/sell 1.6/3.4 bps.
- Equal-weight benchmark: Sharpe 1.14, CAGR 23.24%.
- Signal IC: normalized target **0.0563**, raw return **0.0310**, beta-residual **0.0585**.
- Long-only: net Sharpe 1.275, CAGR 28.70%, net alpha vs EW +3.93%/yr (t=1.99), cost 3.72%/yr.
- Beta-neutral long/short: net CAGR +5.19%, t=0.54. Futures L/S net CAGR +9.31%.
- CSCV: full 90-variant grid PBO **0.2714286**; 30-variant long-only subset **0.2285714**.

The current cache therefore does **not** reproduce the cited raw IC 0.0099 / normalized IC 0.0563 pair: its raw IC is 0.0310. The committed-on-disk `xs_backtest_report.json` instead contains the older pair 0.0409 / 0.0099 and the older h20 PBO 0.0142857 (shortlist 0.4428571). `PROMOTION_GATE_V2.md` also describes that older snapshot. The normalized 0.0563 in `phase1_oos_report.json` is `daily_mean_ic` for its 211-name panel; it is not directly comparable to the older backtest diagnostic. The *current* rerun happens to report 0.0563 for its normalized target as well, while using a different date set and raw return ranking. The approximate 5.7x IC gap is valid for the old saved report only; it is not validated against the currently loaded cache. Keep the OOF cache, phase report, backtest report, and docs versioned/fingerprinted together before relying on a single gate verdict.

## PBO and promotion gate findings

The run above recomputes CSCV from current h20 returns: the code constructs 90 variants and calls `compute_pbo(matrix, n_splits=8, max_combos=500)` (`ml_service/backtest_xs.py`, `build_report`). For 131 periods, 8 contiguous blocks give 70 symmetric half-splits, all evaluated; observed PBO is 0.2714. This is a valid descriptive estimate for that tested strategy grid, not evidence that the best strategy has positive edge. The long-only subset is 0.2286 on the same run. The saved 0.014 and documented 0.44 long-only values are stale relative to the current run.

The model-selection PBO of 0.9857 in the phase report is not comparable evidence to the strategy-grid PBO. In `tune_and_train.py`, it is calculated over just six thresholds `(0, .01, .02, .03, .05, .08)` on a composite h20/h5/h1 signal times **one-day raw returns**, aggregated per date, with no transaction costs, turnover, or non-overlapping h20 holding (`pbo_trials` block around lines 973–981). It is best named threshold-rule sensitivity PBO; the promotion doc's “model-selection trials” description overstates what it tests. It can remain a conservative blocker, but should not be interpreted as PBO across model fits or be compared apples-to-apples with the h20 portfolio-grid PBO.

`evaluate_tradeable_promotion` uses finite-value checks and fails closed when required metrics are missing. It reads the backtest report as supplied; `eval_oos.py` does not recompute it. For the older saved reports, the stated BLOCKED result follows the coded thresholds: raw IC 0.0099, alpha -0.63/t=-0.24, L/S CAGR -3.09/t=-0.61, and model PBO 0.986 fail; beta-residual IC 0.0415 and strategy PBO 0.014 pass. That verdict is arithmetically correct **for those artifacts**. It is not established for the current cache snapshot: current raw IC and returns differ, and the current run’s alpha t=1.99 narrowly misses the 2.0 threshold, L/S t=0.54 misses, and strategy PBO=0.271 passes; the stale phase report still supplies the 0.986 threshold-rule PBO. Re-run/freeze the complete reports as one snapshot before making a current promotion decision.

Two measurement caveats: (1) the strategy gate calls `long_short_beta_neutral.metrics.cagr_pct` “net spread” and compares it to +2%; CAGR of the beta-neutral portfolio is not the same as a stationary annualized long-minus-short arithmetic spread, and its ordinary `t_stat` is not an alpha t-stat versus a matched benchmark. (2) `alpha_beta` annualizes intercept by multiplying mean period alpha by 252/h and uses a conventional OLS t-stat over rebalance periods; this is a useful diagnostic, but serial/regime dependence and overlapping h-day labels in the upstream OOF panel require care. The portfolio returns are sampled non-overlapping by date stride; the underlying OOF examples are daily and overlapping, so model IC/PBO and strategy-return PBO have different effective sample units.

## Loader timing / lookahead audit

- **NSE flows (`ml_service/nse_flow_loader.py`, `load_cached_flow_df`, lines 473–505):** default lag is on; raw FII/DII and end-of-day F&O values are shifted before use, and no `bfill` is applied. This prevents same-date use. The implementation shifts one row of the union of sparse report dates, not explicitly one session on the target equity calendar; it is conservative/stale around missing publication dates rather than a precise session lag. `apply_lag=False` is an unsafe opt-out and should stay out of training/inference. I found no call site consuming this loader in the current feature construction, so these flow values are not evidence used by the reproduced model/backtest.
- **Yahoo macro (`ml_service/macro_loader.py`, `load_cached_macro_df`, lines 60–89; `feature_engine_v2.py`, `_align_series_by_date`, lines 112–161 and macro block lines 328–352):** macro values are forward-filled, shifted one row on the sorted union of available macro dates, then backward-as-of aligned; there is no backfill. For date-labeled daily series, this prevents exact same-label values from being used and is causal by date. However, it is not a true per-source or Indian-session `t-1` lag: union calendars/holidays can add stale delay, and date labels do not encode publication timestamps. In particular, global market close timestamps can differ from the date label. Add timestamp-aware, per-series availability alignment if claiming strict PIT for international series.
- **NIFTY market covariate:** V2 aligns benchmark `Close` with `lag_steps=0` (`feature_engine_v2.py` line 291); the target beta/residual construction also uses same-date market close (`targets.py` lines 182–186). This is consistent only if predictions are generated after that session’s close. The feature/target definitions also use stock OHLCV through close T while forward returns start at close T (`targets.py` lines 174–220). A strategy trading at that same close cannot know the final close-derived features before execution. The backtest should explicitly model next-session execution or document post-close signal/next-open fills; the current horizon return/cost convention does not model this timing slippage.

## Verdict

The old report’s 0.0563-vs-0.0099 IC gap and 0.014 grid PBO are internally present in its saved artifacts, but the requested run on the current cache returns 0.0563-vs-0.0310 and 0.2714 PBO. The v2 gate’s threshold mechanics and old-artifact BLOCKED result are correct; its current conclusion is stale unless its input reports are regenerated from the same cache snapshot. The most material next audit fix is point-in-time execution/date alignment, followed by relabeling the six-threshold statistic and ensuring report/cache snapshots match.
