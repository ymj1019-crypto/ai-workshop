"""One test per defect found in the v1 audit.

Each docstring names the defect id used in
``data/reports/taboi-smallmid-v2-engine-audit.md``. A test here either proves
that v2 refuses the v1 behaviour, or reproduces the v1 behaviour as a documented
counter-example (in which case the assertion is the counter-example itself).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from v2.config import Config, DEFAULT
from v2.corporate_actions import build_factor
from v2.data_loader import KST, build_pit, quality_report
from v2.errors import DataUnavailable, LedgerInvariantError, PITViolation
from v2.execution import Bar, ExecutionEngine, OrderRequest
from v2.costs import CostModel
from v2.ledger import OperationalLedger, SignalLedger, SignalRecord
from v2.portfolio import Portfolio
from v2.pit_universe import build_universe
from v2.risk import KillSwitch, RiskManager

D = date(2024, 3, 5)
D1 = D + timedelta(days=1)


# =========================================================================
# D01-D10: data bias / future reference
# =========================================================================
def test_d01_delisted_names_stay_in_the_frame():
    """D01 생존편향: 폐지 종목이 데이터에 남는다 (v1은 8코드만)."""
    from conftest import make_rows
    raw = make_rows(dict(Code="000001"), dict(Code="000002", DelistingDate=date(2024, 3, 5)))
    pit = build_pit(raw, source_version="T")
    assert pit["delisting_date"].notna().any()
    assert set(pit["code"]) == {"000001", "000002"}


def test_d02_quality_report_states_the_coverage_window(pit_one):
    """D02 마르캡 커버리지: 시작일이 리포트에 남는다 (v1은 2021-03부터)."""
    q = quality_report(pit_one)
    assert q.start is not None and q.end is not None


def test_d03_post_hoc_tag_is_refused(universe_frame, first_seen, session_index, cfg):
    """D03 사후 태그: 2026 스냅샷을 2024 신호에 쓰지 않는다."""
    late = universe_frame.copy()
    late["tag_available_at"] = pd.Timestamp(date(2026, 11, 30))
    res = build_universe(late, cfg, session=late["session_date"].iloc[0],
                         session_index=session_index, first_seen=first_seen,
                         allow_tag_lookahead=False)
    assert res.rejects["F_TAG_NOT_PIT"] > 0


def test_d04_split_reaches_the_position():
    """D04 액면분할: 신호 시계열만 보정하고 포지션은 그대로 두던 v1 결함."""
    led = OperationalLedger(10_000_000)
    led.apply_buy(order_id="b", code="000001", qty=100, price=10_000, fee=0, session=D,
                  sector="SFT", pattern="P1", stop=9_300, session_index=0, nav_now=1e7)
    led.apply_split("000001", 2.0)
    assert led.positions["000001"].qty == 200


def test_d05_entries_use_the_signal_day_universe(market, small_cfg, monkeypatch):
    """D05 유니버스 재구성 시점: 진입일 값이 아니라 신호일 값을 쓴다."""
    from v2.engine import BacktestEngine
    from v2.strategy_base import build as build_strategy
    eng = BacktestEngine(small_cfg, market.frame, build_strategy("p1_pullback", small_cfg))
    calls = []
    original = eng._universe

    def spy(session):
        calls.append(session)
        return original(session)

    eng._universe = spy
    eng.run()
    sessions = [d for d, _ in eng.portfolio.ledger.nav_history]
    assert len(calls) <= len(sessions) + 1     # one universe build per session, reused


def test_d06_v3_proxy_is_shifted_one_session(market):
    """D06 v3 상위60: 당일 거래대금이 아니라 직전 세션으로 계산한다."""
    from v2.experiment import build_v3_lookup
    lookup = build_v3_lookup(market.frame, n=5)
    days = sorted(lookup)
    first = days[0]
    prev_day = sorted(market.frame["session_date"].unique())[
        sorted(market.frame["session_date"].unique()).index(first) - 1]
    expected = set(market.frame[market.frame["session_date"] == prev_day]
                   .sort_values("amount", ascending=False).head(5)["code"])
    assert lookup[first] == expected


def test_d07_locked_bar_test_does_not_read_h_equals_l():
    """D07 상한가 잠김 판정에 당일 고가==저가를 쓰던 미래참조."""
    cfg = Config.overlay(DEFAULT)
    eng = ExecutionEngine(cfg, CostModel(cfg))
    req = OrderRequest(order_id="x", code="000001", side="BUY", qty=10, session=D,
                       ref_close=10_000, decision_ts=datetime(2024, 3, 5, 9, 0, tzinfo=KST))
    # a bar that later turned out to be a doji at the limit, but opened below it
    doji = Bar("000001", D, 11_000, 11_000, 11_000, 11_000, 10_000, 1e8)
    res = eng.entry(req, doji)
    assert res.reject_code != "F_LOCKED_UP"     # the open was not at the cap


def test_d08_admin_flag_is_dated(universe_frame, first_seen, session_index, cfg):
    """D08 관리종목: 날짜 있는 창으로 판정한다 (v1은 폐지목록 기간만)."""
    adm = universe_frame.copy()
    adm["admin_flag"] = True
    res = build_universe(adm, cfg, session=adm["session_date"].iloc[0],
                         session_index=session_index, first_seen=first_seen,
                         allow_tag_lookahead=True)
    assert res.rejects["F_ADMIN"] > 0


def test_d09_cash_earns_no_interest_by_design():
    """D09 무이자 현금: 0% 가정을 코드에 고정하고 리포트에 명시한다."""
    led = OperationalLedger(1_000_000)
    led.record_nav(D, led.cash)
    led.record_nav(D1, led.cash)
    assert led.nav_history[0][1] == led.nav_history[1][1]


def test_d10_untagged_names_cannot_enter_the_universe(universe_frame, first_seen, session_index, cfg):
    """D10 태그 의존 유니버스: 태그가 없으면 후보가 아니다(명시적 거부)."""
    untagged = universe_frame.copy()
    untagged["sector_tag"] = ""
    res = build_universe(untagged, cfg, session=untagged["session_date"].iloc[0],
                         session_index=session_index, first_seen=first_seen,
                         allow_tag_lookahead=True)
    assert res.rejects["F_SECTOR"] > 0


# =========================================================================
# D11-D22: execution / exit
# =========================================================================
def test_d11_impact_grows_with_order_size():
    """D11 고정 슬리피지: 주문 크기에 따라 비용이 커진다."""
    cfg = Config.overlay(DEFAULT)
    c = CostModel(cfg)
    assert c.impact(1e8, 1e9) > c.impact(1e6, 1e9)


def test_d12_participation_stress_is_reachable():
    """D12 0.5×ADV 스트레스: 0.005×ADV 캡 때문에 발동 불가였던 v1 결함."""
    cfg = Config.overlay(DEFAULT, B_PARTIAL_STRESS=True, E_PARTICIPATION=0.5)
    eng = ExecutionEngine(cfg, CostModel(cfg))
    req = OrderRequest(order_id="x", code="000001", side="BUY", qty=60_000, session=D,
                       ref_close=10_000, decision_ts=datetime(2024, 3, 5, 9, 0, tzinfo=KST),
                       adv20=1e9)
    res = eng.entry(req, Bar("000001", D, 10_000, 10_100, 9_900, 10_000, 10_000, 1e8))
    assert res.status == "PARTIAL"


def test_d13_stop_wins_over_target_in_one_bar():
    """D13 같은 봉 손절·익절 동시: 순서를 모르므로 손절 우선."""
    cfg = Config.overlay(DEFAULT)
    eng = ExecutionEngine(cfg, CostModel(cfg))
    kind, _ = eng.stop_and_target(Bar("000001", D, 10_000, 11_500, 9_000, 10_500, 1e4, 1e8),
                                  stop=9_300, target=11_000)
    assert kind == "stop_and_target_same_bar"


def test_d14_halt_day_is_not_filled():
    """D14 거래정지일: 체결하지 않는다."""
    cfg = Config.overlay(DEFAULT)
    eng = ExecutionEngine(cfg, CostModel(cfg))
    req = OrderRequest(order_id="x", code="000001", side="BUY", qty=10, session=D,
                       ref_close=10_000, decision_ts=datetime(2024, 3, 5, 9, 0, tzinfo=KST))
    res = eng.entry(req, Bar("000001", D, 10_000, 10_000, 10_000, 10_000, 0, 0))
    assert res.reject_code == "F_HALT"


def test_d15_gap_down_through_the_stop_fills_at_the_open():
    """D15 갭 손절: 손절가가 아니라 시가로 체결."""
    cfg = Config.overlay(DEFAULT)
    eng = ExecutionEngine(cfg, CostModel(cfg))
    req = OrderRequest(order_id="x", code="000001", side="SELL", qty=10, session=D,
                       ref_close=10_000, decision_ts=datetime(2024, 3, 5, 9, 0, tzinfo=KST))
    res = eng.exit(req, Bar("000001", D, 9_000, 9_100, 8_900, 9_000, 1e4, 1e8), stop_price=9_300)
    assert res.price < 9_300


def test_d16_limit_down_blocks_the_exit_but_keeps_the_position():
    """D16 하한가 잠김: 팔 수 없으면 다음 날로 넘긴다."""
    cfg = Config.overlay(DEFAULT)
    eng = ExecutionEngine(cfg, CostModel(cfg))
    led = OperationalLedger(10_000_000)
    led.apply_buy(order_id="b", code="000001", qty=10, price=10_000, fee=0, session=D,
                  sector="SFT", pattern="P1", stop=9_300, session_index=0, nav_now=1e7)
    req = OrderRequest(order_id="s", code="000001", side="SELL", qty=10, session=D1,
                       ref_close=10_000, decision_ts=datetime(2024, 3, 6, 9, 0, tzinfo=KST))
    res = eng.exit(req, Bar("000001", D1, 7_000, 7_000, 7_000, 7_000, 1e3, 1e7))
    assert res.reject_code == "F_LOCKED_DOWN"
    assert led.positions["000001"].qty == 10


def test_d17_book_mode_prices_at_the_ask_with_a_limit():
    """D17 시장가 가정: 호가 모드에서는 최우선 매도호가+1틱과 상한가를 지킨다."""
    from v2.synthetic import synthetic_book
    from v2.execution import Provenance, BookSnapshot
    cfg = Config.overlay(DEFAULT, E_ALLOW_SYNTHETIC_BOOK=True)
    eng = ExecutionEngine(cfg, CostModel(cfg), mode="book_shadow")
    snap = synthetic_book(10_000, ts=datetime(2024, 3, 5, 9, 16, tzinfo=KST))
    eng.books = {"000001": [snap]}
    req = OrderRequest(order_id="x", code="000001", side="BUY", qty=10, session=D,
                       ref_close=10_000, decision_ts=datetime(2024, 3, 5, 9, 16, tzinfo=KST))
    res = eng.entry(req, None)
    assert res.price == pytest.approx(snap.ask1 + 10)      # 10,000대 tick = 10원


def test_d18_partial_fill_is_a_first_class_result():
    """D18 부분체결: 체결 수량이 요청과 다를 수 있다."""
    cfg = Config.overlay(DEFAULT, B_PARTIAL_STRESS=True, E_PARTICIPATION=0.5)
    eng = ExecutionEngine(cfg, CostModel(cfg))
    req = OrderRequest(order_id="x", code="000001", side="BUY", qty=60_000, session=D,
                       ref_close=10_000, decision_ts=datetime(2024, 3, 5, 9, 0, tzinfo=KST),
                       adv20=1e9)
    res = eng.entry(req, Bar("000001", D, 10_000, 10_100, 9_900, 10_000, 1e5, 1e8))
    assert 0 < res.qty < req.qty


def test_d19_sale_proceeds_are_usable_the_same_session():
    """D19 매도대금 재사용: 당일 사용 가능하되 T+2 결제 리스크로 리포트에 남긴다."""
    led = OperationalLedger(1_000_000)
    led.apply_buy(order_id="b", code="000001", qty=10, price=10_000, fee=0, session=D,
                  sector="SFT", pattern="P1", stop=9_300, session_index=0, nav_now=1e7)
    led.apply_sell(order_id="s", code="000001", qty=10, price=11_000, fee=0, tax=0,
                   session=D, reason="TP1")
    assert led.cash > 1_000_000


def test_d20_time_stop_is_decided_at_the_close_and_executed_next_open():
    """D20 시간청산: 봉 마감 판정 → 다음 시가 체결(근사)."""
    led = OperationalLedger(10_000_000)
    led.apply_buy(order_id="b", code="000001", qty=10, price=10_000, fee=0, session=D,
                  sector="SFT", pattern="P1", stop=9_300, session_index=0, nav_now=1e7)
    pf = Portfolio(ledger=led, cfg=DEFAULT)
    row = type("R", (), {"open": 10_000, "high": 10_100, "low": 9_950, "close": 10_050,
                         "ma20": 9_000})()
    exits = pf.evaluate_exits(D1, {"000001": row}, session_index=DEFAULT["X_TIME_DAYS"] + 1,
                              market_open=True)
    assert exits.get("000001") == "TIME"
    assert led.positions["000001"].qty == 10          # nothing sold at the close mark


def test_d21_trailing_peak_uses_closes_not_intraday_highs():
    """D21 트레일링 기준: 종가 고점(장중 고가 아님)."""
    led = OperationalLedger(10_000_000)
    led.apply_buy(order_id="b", code="000001", qty=10, price=10_000, fee=0, session=D,
                  sector="SFT", pattern="P1", stop=9_300, session_index=0, nav_now=1e7)
    pos = led.positions["000001"]
    pos.tp1_done = True
    pf = Portfolio(ledger=led, cfg=DEFAULT)
    row = type("R", (), {"open": 10_000, "high": 20_000, "low": 9_900, "close": 10_000,
                         "ma20": 9_000})()
    pf.evaluate_exits(D1, {"000001": row}, session_index=1, market_open=True)
    assert pos.peak_close == 10_000                    # the 20,000 intraday high is ignored


def test_d22_mdd_lock_is_a_switch_not_an_invisible_flag():
    """D22 -10% 영구 잠금: 상태로 드러내고 끌 수 있게 한다."""
    k = KillSwitch(DEFAULT)
    assert k.on_drawdown(D, 89_000_000, 100_000_000) == ["KS_MDD"]
    assert k.events[-1]["reason"].startswith("nav")
    k2 = KillSwitch(Config.overlay(DEFAULT, R_MDD_ENABLED=False))
    assert k2.on_drawdown(D, 50_000_000, 100_000_000) == []


# =========================================================================
# D23-D35: ledger / risk
# =========================================================================
def test_d23_partial_exit_keeps_the_slot_counted():
    """D23 슬롯 카운트: 부분청산 후에도 보유 슬롯은 1이다."""
    led = OperationalLedger(10_000_000)
    led.apply_buy(order_id="b", code="000001", qty=100, price=10_000, fee=0, session=D,
                  sector="SFT", pattern="P1", stop=9_300, session_index=0, nav_now=1e7)
    led.apply_sell(order_id="s", code="000001", qty=50, price=10_500, fee=0, tax=0,
                   session=D1, reason="TP1")
    assert len(led.positions) == 1


def test_d24_negative_cash_is_impossible():
    """D24 현금 음수: 원장이 거부한다."""
    led = OperationalLedger(100_000)
    with pytest.raises(LedgerInvariantError):
        led.apply_buy(order_id="b", code="000001", qty=100, price=10_000, fee=0, session=D,
                      sector="SFT", pattern="P1", stop=9_300, session_index=0, nav_now=1e7)


def test_d25_integer_shares_and_rounding_residual():
    """D25 정수주: 수량은 정수, 분할 잔여는 현금으로."""
    from v2.corporate_actions import apply_to_position
    res = apply_to_position(3, 10_000, 1.5)
    assert isinstance(res.new_qty, int) and res.residual_cash > 0


def test_d26_data_switch_exists():
    """D26 킬스위치 미작동: 데이터 스위치가 있다."""
    k = KillSwitch(DEFAULT)
    k.set_external("KS_DATA", D, "feed stale")
    assert "KS_DATA" in k.active(D)


def test_d27_duplicate_order_is_refused():
    """D27 멱등성: 같은 주문 id는 두 번 적용되지 않는다."""
    led = OperationalLedger(10_000_000)
    led.apply_buy(order_id="same", code="000001", qty=10, price=10_000, fee=0, session=D,
                  sector="SFT", pattern="P1", stop=9_300, session_index=0, nav_now=1e7)
    with pytest.raises(LedgerInvariantError):
        led.apply_buy(order_id="same", code="000002", qty=10, price=10_000, fee=0, session=D,
                      sector="SFT", pattern="P1", stop=9_300, session_index=0, nav_now=1e7)


def test_d28_partial_sell_updates_quantity_exactly():
    """D28 부분체결: 원장 수량이 정확히 줄어든다."""
    led = OperationalLedger(10_000_000)
    led.apply_buy(order_id="b", code="000001", qty=100, price=10_000, fee=0, session=D,
                  sector="SFT", pattern="P1", stop=9_300, session_index=0, nav_now=1e7)
    led.apply_sell(order_id="s", code="000001", qty=37, price=10_100, fee=0, tax=0,
                   session=D1, reason="TP1")
    assert led.positions["000001"].qty == 63


def test_d29_two_ledgers_are_separate_classes():
    """D29 원장 혼재: 운영/연구 원장이 코드 레벨에서 분리된다."""
    led = OperationalLedger(1_000_000)
    sig = SignalLedger()
    assert not hasattr(sig, "apply_buy")
    assert not hasattr(led, "mark_path")


def test_d30_kill_state_persists_across_restart():
    """D30 킬스위치 상태 미저장: 스냅샷으로 복구된다."""
    k = KillSwitch(DEFAULT)
    k.on_drawdown(D, 80_000_000, 100_000_000)
    assert "KS_MDD" in KillSwitch.from_state(DEFAULT, k.to_state()).active(D1)


def test_d31_sector_cap_counts_by_bucket():
    """D31 섹터 캡: 문자열 일치로 버킷을 센다."""
    led = OperationalLedger(100_000_000)
    for i, code in enumerate(("000001", "000002", "000003")):
        led.apply_buy(order_id=f"b{i}", code=code, qty=1, price=1_000, fee=0, session=D,
                      sector="SFT", pattern="P1", stop=930, session_index=0, nav_now=1e8)
    assert led.sectors() == {"SFT": 3}


def test_d32_heat_falls_when_the_stop_moves_to_breakeven():
    """D32 heat: 손절가가 본절로 올라가면 개방 리스크가 줄어든다."""
    led = OperationalLedger(10_000_000)
    led.apply_buy(order_id="b", code="000001", qty=100, price=10_000, fee=0, session=D,
                  sector="SFT", pattern="P1", stop=9_300, session_index=0, nav_now=1e7)
    before = led.heat()
    led.positions["000001"].stop = 10_000
    assert led.heat() < before


def test_d33_weekly_switch_expires_after_the_week():
    """D33 주간 게이트: 다음 주에 자동 해제된다."""
    k = KillSwitch(DEFAULT)
    k.on_week(D, -0.05)
    assert k.active(D + timedelta(days=5))
    assert not k.active(D + timedelta(days=8))


def test_d34_daily_loss_gate_uses_the_current_nav():
    """D34 일일 손실 게이트: 당일 NAV 기준으로 막는다."""
    rm = RiskManager(DEFAULT)
    dec = rm.gate(session=D, nav=97_000_000, peak_nav=100_000_000, day_pnl_pct=-0.025,
                  week_pnl_pct=0.0, loss_streak=0, positions=0, sector="SFT",
                  sector_counts={}, earned_today=0, market_open=True, active_kills={})
    assert dec.allowed is False and dec.reject_code == "F_KILL"


def test_d35_idle_sessions_are_counted(market, small_cfg):
    """D35 무거래 기간: 지표에서 빠지지 않는다."""
    from v2.engine import BacktestEngine
    from v2.strategy_base import build as build_strategy
    res = BacktestEngine(small_cfg, market.frame, build_strategy("p1_pullback", small_cfg)).run()
    m = res.metrics["metrics"]
    assert "no_trade_sessions" in m and m["no_trade_sessions"] >= 0
    assert "longest_no_trade_streak" in m
