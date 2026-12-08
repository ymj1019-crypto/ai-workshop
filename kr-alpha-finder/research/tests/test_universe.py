"""Universe funnel: every exclusion has one fixture company, and missing data
shrinks the universe instead of being assumed away."""

from __future__ import annotations

from dataclasses import replace

import pytest

from alpha_finder.fixtures import EXPECTED_MEMBERS_AT_T0, T0, build_full_fixture
from alpha_finder.universe import (
    SENSITIVITY_GRID,
    UniverseConfig,
    build_universe,
)


def test_expected_members_at_t0(store):
    universe = build_universe(store, T0)
    assert universe.tickers == EXPECTED_MEMBERS_AT_T0


def test_each_exclusion_reason_has_a_company(store):
    universe = build_universe(store, T0)
    reasons = {e.reason for e in universe.excluded}
    expected = {
        "SECURITY_TYPE", "DELISTED", "TRADING_HALT", "ADMIN_ISSUE",
        "ADMIN_UNKNOWN", "MARCAP_LOW", "MARCAP_HIGH", "ADV_LOW",
    }
    assert expected <= reasons
    details = {e.ticker: e for e in universe.excluded}
    assert details["100007"].reason == "SECURITY_TYPE"     # 리츠
    assert details["100009"].reason == "SECURITY_TYPE"     # 우선주
    assert details["100015"].reason == "DELISTED"
    assert details["100013"].reason == "ADMIN_ISSUE"
    assert details["100014"].reason == "TRADING_HALT"
    assert details["100016"].reason == "ADMIN_UNKNOWN"
    assert details["100012"].reason == "MARCAP_LOW"
    assert details["100011"].reason == "MARCAP_HIGH"
    assert details["100010"].reason == "ADV_LOW"


def test_funnel_is_reproducible(store):
    a = build_universe(store, T0).funnel()
    b = build_universe(store, T0).funnel()
    assert a == b
    assert a["universe"] == 6


def test_missing_share_count_shrinks_the_universe():
    store = build_full_fixture("no-shares", include_shares=False)
    universe = build_universe(store, T0)
    assert universe.members == ()
    reasons = {e.reason for e in universe.excluded}
    assert "DATA_MISSING" in reasons
    assert len(reasons) > 1   # type/halt/admin rules still run first


def test_admin_history_missing_flag_policy_keeps_the_stock():
    store = build_full_fixture("flag-policy")
    cfg = UniverseConfig(missing_policy="flag")
    universe = build_universe(store, T0, cfg)
    member = [m for m in universe.members if m.ticker == "100016"]
    assert member and "ADMIN_UNKNOWN" in member[0].flags
    assert any("관리 이력 결측" in n for n in universe.notes)


def test_delisted_stock_is_still_in_the_universe_before_delisting(store):
    from datetime import datetime

    from alpha_finder.schema import KST

    before = build_universe(store, datetime(2026, 11, 10, 18, 0, tzinfo=KST))
    assert "100015" in before.tickers


def test_bounds_are_hypothesis_values_not_tuned(store):
    cfg = UniverseConfig()
    assert cfg.marcap_min == 50_000_000_000
    assert cfg.marcap_max == 3_000_000_000_000
    assert cfg.adv20_min == 3_000_000_000
    assert cfg.label == "hypothesis-v0"


def test_sensitivity_grid_lists_nine_variants(store):
    variants = UniverseConfig().sensitivity_variants()
    assert len(variants) == len(SENSITIVITY_GRID) == 9
    assert len({v.fingerprint() for v in variants}) == 9
    # widening the ADV floor must never add members
    counts = [len(build_universe(store, T0, v).members) for v in sorted(variants, key=lambda c: c.adv20_min)]
    assert counts[-1] <= counts[0]


def test_config_fingerprint_changes_with_bounds():
    a = UniverseConfig().fingerprint()
    b = replace(UniverseConfig(), marcap_min=30_000_000_000).fingerprint()
    assert a != b


def test_sector_unknown_is_a_flag_not_an_exclusion(store):
    from datetime import datetime

    from alpha_finder.schema import KST

    # the REIT company has sector=None but is excluded for its type; build a
    # config that includes REIT to reach the sector-flag branch
    cfg = UniverseConfig(include_reit=True)
    universe = build_universe(store, T0, cfg)
    reit = [m for m in universe.members if m.ticker == "100007"]
    assert reit and "SECTOR_UNKNOWN" in reit[0].flags


def test_selection_halt_below_min_members(store):
    from alpha_finder.backtest import PipelineConfig, run_pipeline

    cfg = UniverseConfig(min_members=100)
    universe = build_universe(store, T0, cfg)
    assert universe.selection_halted is True
    assert any("신규 선정 중단" in n for n in universe.notes)
    result = run_pipeline(store, T0, PipelineConfig(universe=cfg))
    assert any(w.startswith("SELECTION_HALTED") for w in result.warnings)


def test_selection_halt_off_by_default(store):
    assert build_universe(store, T0).selection_halted is False


def test_invalid_bars_do_not_count_toward_history_or_adv():
    from alpha_finder.fixtures import build_full_fixture
    from alpha_finder.schema import KST, PriceBar
    from datetime import date, datetime, timedelta

    store = build_full_fixture("invalid-bar")
    target = [r for r in store.records if isinstance(r, PriceBar) and r.ticker == "100001"][-1]
    n_before = len(build_universe(store, T0).members)
    store.append(target.corrected(
        published_at=target.published_at,
        as_of=datetime(2026, 11, 30, 16, 0, tzinfo=KST),
        source="KRX:fix:invalid", reason="무거래 봉 표시",
        changes=(("valid_bar", True, False),), valid_bar=False,
    ))
    universe = build_universe(store, T0)
    member = [m for m in universe.members if m.ticker == "100001"][0]
    assert member.sessions == 299
    assert len(universe.members) == n_before


def test_sector_lookahead_is_a_stated_condition_not_a_silent_assumption(store):
    """결정 ⑥: 시점별 업종 태그는 연 1회 사업보고서 기준 — 결과 라벨에 고정한다."""
    universe = build_universe(store, T0, UniverseConfig())
    assert any(n.startswith("SECTOR_LOOKAHEAD") for n in universe.notes)
    assert universe.payload()["config"]["sector_lookahead"] is True

    strict = build_universe(store, T0, UniverseConfig(sector_lookahead=False))
    assert not any(n.startswith("SECTOR_LOOKAHEAD") for n in strict.notes)
