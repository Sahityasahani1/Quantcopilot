"""Generate a styled multi-page PDF detailing the Top 5 Unique Features for QuantCopilot AI."""

from __future__ import annotations

import os
import pymupdf

OUTPUT_PDF = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "QuantCopilot_Top5_Unique_Features.pdf")

HTML_CONTENT = """
<!DOCTYPE html>
<html>
<head>
<style>
  body {
    font-family: Helvetica, Arial, sans-serif;
    color: #1e293b;
    font-size: 9.5pt;
    line-height: 1.38;
  }
  .hero {
    background-color: #0f172a;
    color: #f8fafc;
    padding: 18px 20px;
    border-radius: 6px;
    margin-bottom: 14px;
  }
  .eyebrow {
    color: #38bdf8;
    font-size: 8.5pt;
    font-weight: bold;
    letter-spacing: 1px;
    text-transform: uppercase;
    margin-bottom: 4px;
  }
  h1 {
    font-size: 19pt;
    margin: 0 0 6px 0;
    color: #ffffff;
  }
  .subtitle {
    font-size: 9.5pt;
    color: #cbd5e1;
    margin: 0;
  }
  .meta-bar {
    width: 100%;
    border-collapse: collapse;
    margin-bottom: 14px;
  }
  .meta-bar td {
    background-color: #f1f5f9;
    border: 1px solid #cbd5e1;
    padding: 6px 10px;
    font-size: 8.5pt;
    width: 25%;
  }
  .meta-label {
    color: #64748b;
    font-weight: bold;
    text-transform: uppercase;
    font-size: 7.5pt;
    display: block;
  }
  .card {
    border: 1px solid #cbd5e1;
    border-left: 4px solid #059669;
    background-color: #ffffff;
    padding: 8px 12px;
    margin-bottom: 8px;
    border-radius: 4px;
    page-break-inside: avoid;
    break-inside: avoid;
  }
  .card-header {
    margin-bottom: 5px;
  }
  .badge {
    background-color: #0f172a;
    color: #38bdf8;
    font-size: 7.5pt;
    font-weight: bold;
    padding: 2px 6px;
    border-radius: 3px;
    text-transform: uppercase;
  }
  .badge-green {
    background-color: #ecfdf5;
    color: #047857;
    border: 1px solid #a7f3d0;
    font-size: 7.5pt;
    font-weight: bold;
    padding: 2px 6px;
    border-radius: 3px;
    margin-left: 6px;
  }
  h2 {
    font-size: 12.5pt;
    color: #0f172a;
    margin: 4px 0 4px 0;
  }
  p {
    margin: 3px 0 6px 0;
  }
  ul {
    margin: 4px 0 6px 16px;
    padding: 0;
  }
  li {
    margin-bottom: 3px;
  }
  .tech {
    background-color: #f8fafc;
    border: 1px solid #e2e8f0;
    padding: 5px 8px;
    font-size: 8.5pt;
    color: #334155;
    border-radius: 3px;
  }
  table.matrix {
    width: 100%;
    border-collapse: collapse;
    margin-top: 8px;
    font-size: 8.5pt;
    page-break-inside: avoid;
    break-inside: avoid;
  }
  table.matrix th {
    background-color: #0f172a;
    color: #ffffff;
    text-align: left;
    padding: 6px 8px;
    border: 1px solid #0f172a;
  }
  table.matrix td {
    padding: 6px 8px;
    border: 1px solid #cbd5e1;
    vertical-align: top;
  }
  table.matrix tr:nth-child(even) td {
    background-color: #f8fafc;
  }
  .section-title {
    font-size: 13pt;
    color: #0f172a;
    border-bottom: 2px solid #0284c7;
    padding-bottom: 3px;
    margin: 14px 0 8px 0;
  }
</style>
</head>
<body>

<div class="hero">
  <div class="eyebrow">QuantCopilot AI &bull; Product Differentiation Roadmap</div>
  <h1>Top 5 Unique High-Impact Features</h1>
  <p class="subtitle">
    Actionable intelligence features that leverage QuantCopilot's existing 56-alpha Forecaster,
    CQR Conformal Calibration, PPO-GAE Agent, CausalGraphX GNN, Options Greeks Engine, and n8n Automation.
  </p>
</div>

<table class="meta-bar">
  <tr>
    <td><span class="meta-label">Target Markets</span>NSE &amp; BSE Equities + F&amp;O</td>
    <td><span class="meta-label">Architecture Readiness</span>TRL 6 / Gate v2 PROMOTE</td>
    <td><span class="meta-label">Core Differentiator</span>AI + GNN + Live Risk Guard</td>
    <td><span class="meta-label">Integration Path</span>Zero New Data Vendors Needed</td>
  </tr>
</table>

<div class="card">
  <div class="card-header">
    <span class="badge">Feature #1 &bull; Highest ROI</span>
    <span class="badge-green">Pre-Trade Safety &amp; Alpha</span>
    <h2>1. Pre-Trade "AI Trade Co-Pilot &amp; Trap Detector"</h2>
  </div>
  <p>
    Embedded directly inside <b>OrderExecutionModal.tsx</b> right before a user clicks Place Order,
    running a sub-100ms multi-model audit and returning a <b>Trade Quality Score (0&ndash;100)</b>:
  </p>
  <ul>
    <li><b>Model Conflict Warning:</b> Alerts if the trade opposes the 20-day CausalTFTLite outlook or PPO-GAE policy stance.</li>
    <li><b>F&amp;O IV-Crush Trap Detector:</b> Warns option buyers when Implied Volatility Percentile exceeds 80% right before expiry or events.</li>
    <li><b>SEBI &amp; Circuit Guard:</b> Flags ASM/GSM surveillance stocks and proximity to exchange circuit bands.</li>
    <li><b>Auto-Fill Risk Sizing:</b> One-click Half-Kelly quantity + Stop-Loss/Target derived from calibrated CQR 80% bounds.</li>
  </ul>
  <div class="tech">
    <b>Existing Hooks:</b> deep_forecaster.py &bull; drl_policy.py &bull; sebi_policy_tracker.py &bull; options_math.py &bull; OrderExecutionModal.tsx
  </div>
</div>

<div class="card">
  <div class="card-header">
    <span class="badge">Feature #2 &bull; Most Unique</span>
    <span class="badge-green">Institutional Risk Desk</span>
    <h2>2. Interactive GNN "Crash &amp; Contagion Simulator" + Auto-Hedge</h2>
  </div>
  <p>
    Turns the trained <b>CausalGraphXGAT</b> contagion network inside <b>RiskHeatmap.tsx</b> and
    <b>LivePortfolioLab.tsx</b> into an interactive stress-testing and hedging engine:
  </p>
  <ul>
    <li><b>Custom Scenario Shocks:</b> Test events such as <i>"HDFC Bank -6%"</i>, <i>"Brent Crude +12%"</i>, or <i>"India VIX = 24"</i>.</li>
    <li><b>Cascading Contagion P&amp;L:</b> Propagates shocks across correlated holdings to project exact Rupee drawdown per stock and sector.</li>
    <li><b>One-Click NSE Lot-Rounded Hedge:</b> Computes the exact NIFTY / BANKNIFTY Put or Futures contract quantity (using <code>fno_master.json</code>) to cap tail loss.</li>
  </ul>
  <div class="tech">
    <b>Existing Hooks:</b> gnn_engine.py &bull; causal_gat.py &bull; fno_master.json &bull; portfolio_risk.py &bull; RiskHeatmap.tsx
  </div>
</div>

<div class="card">
  <div class="card-header">
    <span class="badge">Feature #3 &bull; F&amp;O Power Tool</span>
    <span class="badge-green">Options Desk</span>
    <h2>3. Multi-Leg F&amp;O Payoff Builder with Live IV-Crush &amp; Theta Sliders</h2>
  </div>
  <p>
    Upgrades <b>OptionChain.tsx</b> and <b>TradingTerminal.tsx</b> so clicking multiple strikes (Iron Condor, Straddle,
    Bull Call Spread) launches a real-time strategy payoff visualizer:
  </p>
  <ul>
    <li><b>T+0 vs. Expiry Curves:</b> Displays instant MTM vs. expiration payoff, Max Profit, Max Loss, Breakevens, and Probability of Profit (POP).</li>
    <li><b>Interactive Stress Sliders:</b> Drag Spot %, IV Shift %, and Days-to-Expiry sliders powered by vectorized Black-Scholes / Black-76 Greeks.</li>
    <li><b>Margin &amp; Basket Routing:</b> Estimates net span/exposure benefit before submitting multi-leg paper or live orders.</li>
  </ul>
  <div class="tech">
    <b>Existing Hooks:</b> options_math.py &bull; OptionChain.tsx &bull; TradingTerminal.tsx &bull; charges.py
  </div>
</div>

<div class="card">
  <div class="card-header">
    <span class="badge">Feature #4 &bull; India-Specific Edge</span>
    <span class="badge-green">Market Microstructure</span>
    <h2>4. NSE "Smart-Money Quadrant" (Futures OI Buildup + Delivery Spike Radar)</h2>
  </div>
  <p>
    Combines QuantCopilot's already-ingested NSE Bhavcopy Delivery %, FII/DII flows, and F&amp;O Open Interest
    into a live 4-quadrant institutional flow radar on both Equity and F&amp;O terminals:
  </p>
  <ul>
    <li><b>4-Quadrant OI Classification:</b> Automatically labels F&amp;O stocks as <i>Long Buildup</i> (Price &uarr;, OI &uarr;), <i>Short Covering</i> (Price &uarr;, OI &darr;), <i>Short Buildup</i> (Price &darr;, OI &uarr;), or <i>Long Unwinding</i> (Price &darr;, OI &darr;).</li>
    <li><b>Institutional Delivery Alerts:</b> Highlights abnormal NSE Delivery Z-Score &gt; 2.0 spikes alongside FII/DII index positioning.</li>
  </ul>
  <div class="tech">
    <b>Existing Hooks:</b> nse_flow_loader.py &bull; FO_SUMMARY.csv &bull; FII_DII.csv &bull; MarketDepthWatchlist.tsx &bull; EquityTerminalView.tsx
  </div>
</div>

<div class="card">
  <div class="card-header">
    <span class="badge">Feature #5 &bull; Automation</span>
    <span class="badge-green">n8n Human-in-the-Loop</span>
    <h2>5. Two-Way Interactive Telegram / WhatsApp Trading Concierge (via n8n)</h2>
  </div>
  <p>
    Elevates n8n from passive notifications into a secure, conversational mobile command center connected
    to QuantCopilot's FastAPI gateway:
  </p>
  <ul>
    <li><b>On-Demand Chat Queries:</b> Send <code>/scan</code> or <code>/risk RELIANCE</code> to receive live DRL stance, CQR 80% price bounds, RSI/MACD, and GNN contagion score.</li>
    <li><b>One-Tap Order Approval:</b> High-conviction setups arrive with inline <code>[Approve Paper Order]</code> / <code>[Skip]</code> buttons; approvals route through <code>OrderService</code> RMS and kill-switch checks.</li>
  </ul>
  <div class="tech">
    <b>Existing Hooks:</b> n8n (:5678) &bull; strategy.py &bull; oms.py &bull; rms.py &bull; kill_switch.py
  </div>
</div>

<div class="section-title">Implementation Priority &amp; Impact Matrix</div>
<table class="matrix">
  <tr>
    <th style="width: 24%;">Feature</th>
    <th style="width: 14%;">Effort</th>
    <th style="width: 18%;">User Impact</th>
    <th style="width: 44%;">Primary Value Delivered</th>
  </tr>
  <tr>
    <td><b>1. AI Trade Co-Pilot &amp; Trap Detector</b></td>
    <td>Low (2&ndash;3 days)</td>
    <td>Very High</td>
    <td>Prevents bad entries (IV crush, ASM traps, model conflicts) at checkout.</td>
  </tr>
  <tr>
    <td><b>2. GNN Crash Simulator &amp; Hedge</b></td>
    <td>Medium (4&ndash;5 days)</td>
    <td>Very High</td>
    <td>Turns CausalGraphX into live portfolio stress-testing &amp; lot-sized hedging.</td>
  </tr>
  <tr>
    <td><b>3. Multi-Leg F&amp;O Payoff Builder</b></td>
    <td>Medium (4&ndash;5 days)</td>
    <td>High</td>
    <td>Visualizes T+0 decay, breakevens &amp; IV crush before multi-leg execution.</td>
  </tr>
  <tr>
    <td><b>4. NSE Smart-Money Quadrant</b></td>
    <td>Low (2&ndash;3 days)</td>
    <td>High</td>
    <td>Exposes Indian institutional Delivery % &amp; F&amp;O OI positioning in real time.</td>
  </tr>
  <tr>
    <td><b>5. n8n Two-Way Mobile Concierge</b></td>
    <td>Low (2&ndash;3 days)</td>
    <td>High</td>
    <td>Enables mobile AI scans &amp; gated human-in-the-loop order approval.</td>
  </tr>
</table>

</body>
</html>
"""


def build_pdf(out_path: str = OUTPUT_PDF) -> str:
    story = pymupdf.Story(html=HTML_CONTENT)
    writer = pymupdf.DocumentWriter(out_path)
    mediabox = pymupdf.paper_rect("a4")
    where = mediabox + (36, 36, -36, -36)

    more = True
    while more:
        dev = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(dev, None)
        writer.end_page()

    writer.close()
    return out_path


if __name__ == "__main__":
    path = build_pdf()
    doc = pymupdf.open(path)
    print(f"Generated {path} ({len(doc)} pages)")
