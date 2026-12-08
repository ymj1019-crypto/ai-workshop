"""Pipeline, export spec and the snapshot ledger."""

from __future__ import annotations

import csv
import json
from datetime import date, datetime

import pytest

from alpha_finder.backtest import (
    EXPORT_COLUMNS,
    PipelineConfig,
    export_snapshot_csv,
    export_spec,
    run_backtest,
    run_pipeline,
    verify_ledger,
)
from alpha_finder.fixtures import T0
from alpha_finder.schema import KST
from alpha_finder.scoring import SnapshotLedger


def test_pipeline_ranks_the_whole_universe(store):
    result = run_pipeline(store, T0, PipelineConfig())
    assert len(result.snapshot.rows) == len(result.universe.members) == 6
    assert len(result.universe.excluded) == 10


def test_pipeline_has_valuation_for_every_ranked_name(store):
    result = run_pipeline(store, T0, PipelineConfig())
    for ticker in result.snapshot.tickers():
        assert result.valuations[ticker] is not None
        assert result.views[ticker] is not None
        assert result.flows[ticker] is not None


def test_pipeline_before_any_data_is_empty_not_an_error(store):
    result = run_pipeline(store, datetime(2017, 1, 3, 18, 0, tzinfo=KST), PipelineConfig())
    assert result.universe.members == ()
    assert result.snapshot.rows == ()
    assert result.snapshot.sha256()


def test_pipeline_at_earlier_date_still_works(store):
    result = run_pipeline(store, datetime(2026, 10, 30, 18, 0, tzinfo=KST), PipelineConfig())
    # the stock delisted on 2026-11-20 was still investable in October
    assert "100015" in result.universe.tickers
    assert len(result.universe.members) == 7


def test_export_columns_are_frozen(tmp_path, store):
    result = run_pipeline(store, T0, PipelineConfig())
    path = export_snapshot_csv(result.snapshot, tmp_path / "ranking.csv")
    with path.open(encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        assert tuple(reader.fieldnames) == EXPORT_COLUMNS
        rows = list(reader)
    assert len(rows) == 6
    assert rows[0]["snapshot_sha256"] == result.snapshot.sha256()
    assert rows[0]["as_of"] == T0.isoformat()


def test_export_spec_matches_columns():
    spec = export_spec()
    assert tuple(spec["columns"]) == EXPORT_COLUMNS
    assert spec["key"] == ["as_of", "ticker"]


def test_backtest_ledger_records_and_verifies(tmp_path, store):
    days = [date(2026, 10, 30), date(2026, 11, 13), date(2026, 11, 30)]
    ledger = SnapshotLedger(tmp_path / "snapshots.jsonl")
    snapshots = run_backtest(store, days, PipelineConfig(), ledger)
    assert len(snapshots) == 3
    checks = verify_ledger(store, days, PipelineConfig(), ledger)
    assert all(c["ok"] for c in checks)


def test_tampered_ledger_is_detected(tmp_path, store):
    days = [date(2026, 11, 30)]
    ledger = SnapshotLedger(tmp_path / "snapshots.jsonl")
    run_backtest(store, days, PipelineConfig(), ledger)
    lines = ledger.path.read_text(encoding="utf-8").splitlines()
    entry = json.loads(lines[0])
    entry["sha256"] = "0" * 64
    ledger.path.write_text(json.dumps(entry, ensure_ascii=False) + "\n", encoding="utf-8")
    checks = verify_ledger(store, days, PipelineConfig(), ledger)
    assert checks[0]["ok"] is False


def test_audit_run_reports_contamination_and_missing_rates(store):
    from alpha_finder.backtest import audit_run

    result = run_pipeline(store, T0, PipelineConfig())
    audit = audit_run(store, result)
    assert audit["future_records"] == 0
    assert audit["delisted_in_universe"] == 0
    assert audit["universe_reconstruction"]["same_tickers"] is True
    assert audit["universe_reconstruction"]["same_config"] is True
    assert "score_flags" in audit["missing_rate"]
