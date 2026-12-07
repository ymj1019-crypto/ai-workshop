"""smallmid v2 research engine (independent, offline, order-free).

This package never imports ``kis-trader-v3`` and never calls a broker API.
It exists for research/replay only: past or synthetic data in, reports out.

Module map
----------
config/          parameter registry with hard ranges (no silent clamping)
data_loader      PIT frame build, hashes, missing-rate report, memory vs yearly
synthetic        deterministic synthetic market + intraday + order-book fixtures
pit_universe     point-in-time universe construction (no survivorship, no futures)
corporate_actions split/share-change detection, adjustment factor, position events
features         PIT-safe rolling features (MA/ATR/RSI/ADV/HH/vol)
regime           index gate with hysteresis
strategy_base    plugin registry + Signal/ExitRule types
strategies/      p1_pullback, p2_breakout, vsum_breakout, baseline_v1
execution        5 fill modes, 13 failure scenarios, ADV participation stress
costs            fee/tax/slippage by market-year, market impact
risk             sizing caps, daily/weekly/streak/MDD kill switches (stateful)
ledger/          operational ledger  +  research signal ledger (separated classes)
portfolio        valuation, slots, heat, integer shares, mark-to-market
diagnostics      reject attribution, MFE/MAE, 1R/2R, non-entry reasons
metrics          26 required metrics (realized vs unrealized split, idle periods)
validation       S-gates/G-gates, walk-forward, sensitivity, determinism
experiment       14-stage runner, run_id/commit/data-hash/seed manifest
report           CSV/JSON/MD output
tests/           >=100 unit/integration tests
"""

__version__ = "2.0.0-research"
ENGINE_TAG = "smallmid-v2-research"
