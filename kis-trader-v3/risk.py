#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v3 리스크 — 1% 사이징·섹터 상한·일/주 한도·연속 손실·DD 램프.

이 모듈은 계산만 하고 주문을 내지 않습니다(표준 라이브러리만).

포함
  1) position_size — 계좌 1% 리스크 ÷ 손절폭 7% ≈ 1회 21만 원(상한 30만 원)
  2) 섹터 상한 — 같은 섹터 최대 2종목, 슬롯 최대 5
  3) 일 한도 — 당일 -1.5% 신규 중단, -3% 전량 청산
  4) 주 한도 — 주 -4% 다음 주 신규 중단
  5) 연속 손실 — 5연패 자동 중단(사람이 재개)
  6) DD 램프 — 고점 대비 -3% / -5% / -8% 단계별 비중 축소·중단

설계 기준 자본 150만 원은 **가정치**이며 실제 계좌 잔고가 아닙니다.
DD 임계값은 자료마다 다릅니다(탭오이 -2.5/-5, 점점 -3/-5/-8, 오이 -3/-5/-8).
v3는 오이 백테스트 기준인 -3/-5/-8을 채택했습니다(리포트 §5).
"""
from __future__ import annotations

DEFAULTS = {
    "risk_per_trade_pct": 1.0,     # 1건당 최대 손실 = 계좌의 1.0%
    "stop_pct": 7.0,               # 고정 손절폭
    "max_order_amount": 300_000,   # 1회 주문 상한
    "min_order_amount": 0,         # 하한(0이면 제한 없음)
    "max_positions": 5,
    "sector_max_names": 2,
    "daily_stop_new_pct": -1.5,    # 당일 -1.5% → 신규 중단
    "daily_liquidate_pct": -3.0,   # 당일 -3% → 전량 청산
    "weekly_stop_pct": -4.0,       # 주 -4% → 다음 주 신규 중단
    "loss_streak_stop": 5,         # 5연패 → 자동 중단
    "dd_scale_at": -3.0,           # -3% → 비중 50%
    "dd_reduce_at": -5.0,          # -5% → 비중 25%, 신규 1건
    "dd_stop_at": -8.0,            # -8% → 신규 중단
}


def position_size(equity, price, *, params=None, cash=None, cash_buffer_pct=20.0):
    """1회 매수 수량. (dict) qty, amount, risk_krw, capped_by.

    amount = min(리스크예산 ÷ 손절폭, 1회 상한, 가용현금×(1-버퍼))
    qty    = floor(amount / price)
    한 주도 살 수 없으면 qty=0입니다.
    """
    p = dict(DEFAULTS, **(params or {}))
    if equity <= 0 or price <= 0:
        return {"qty": 0, "amount": 0, "risk_krw": 0.0, "risk_pct": 0.0, "capped_by": "입력오류"}
    risk_budget = equity * p["risk_per_trade_pct"] / 100.0
    raw = risk_budget / (p["stop_pct"] / 100.0)
    amount = raw
    if p["max_order_amount"] and amount > p["max_order_amount"]:
        amount = p["max_order_amount"]
    if cash is not None:
        usable = max(0.0, cash * (1.0 - cash_buffer_pct / 100.0))
        if amount > usable:
            amount = usable
    if p["min_order_amount"] and amount < p["min_order_amount"]:
        return {"qty": 0, "amount": 0, "risk_krw": 0.0, "risk_pct": 0.0,
                "capped_by": "min_order 미달"}
    qty = int(amount // price)
    if qty <= 0:
        return {"qty": 0, "amount": 0, "risk_krw": 0.0, "risk_pct": 0.0,
                "capped_by": "1주 미만"}
    actual = qty * price
    risk = actual * p["stop_pct"] / 100.0
    capped_by = "risk"
    if actual >= p["max_order_amount"]:
        capped_by = "max_order"
    elif cash is not None and actual >= max(0.0, cash * (1.0 - cash_buffer_pct / 100.0)):
        capped_by = "cash_buffer"
    return {"qty": qty, "amount": actual, "risk_krw": risk,
            "risk_pct": risk / equity * 100.0, "capped_by": capped_by}


def sector_cap_ok(sector, positions, params=None):
    """같은 섹터 보유 종목이 상한(기본 2) 미만인지.

    positions: [{"sector": "반도체"}, ...] 형태(ETF 포함 look-through).
    """
    p = dict(DEFAULTS, **(params or {}))
    count = sum(1 for pos in positions if pos.get("sector") == sector)
    return count < p["sector_max_names"]


def slots_ok(positions, params=None):
    p = dict(DEFAULTS, **(params or {}))
    return len(positions or []) < p["max_positions"]


def daily_entry_gate(day_pnl_pct, params=None):
    """당일 손익률(%)로 신규 진입·청산 여부를 판단합니다.

    반환: {"allowed": bool, "action": "normal"|"stop_new"|"liquidate_all", "reason": str}
    """
    p = dict(DEFAULTS, **(params or {}))
    if day_pnl_pct is None:
        return {"allowed": False, "action": "stop_new", "reason": "당일 손익 미확인"}
    if day_pnl_pct <= p["daily_liquidate_pct"]:
        return {"allowed": False, "action": "liquidate_all",
                "reason": "당일 %.2f%% (<= %.1f%%) 전량 청산" % (day_pnl_pct, p["daily_liquidate_pct"])}
    if day_pnl_pct <= p["daily_stop_new_pct"]:
        return {"allowed": False, "action": "stop_new",
                "reason": "당일 %.2f%% (<= %.1f%%) 신규 중단" % (day_pnl_pct, p["daily_stop_new_pct"])}
    return {"allowed": True, "action": "normal", "reason": "정상"}


def weekly_gate(week_pnl_pct, params=None):
    """주 손익률(%) — -4% 이하면 다음 주 신규 중단."""
    p = dict(DEFAULTS, **(params or {}))
    if week_pnl_pct is None:
        return {"allowed": False, "reason": "주 손익 미확인"}
    if week_pnl_pct <= p["weekly_stop_pct"]:
        return {"allowed": False,
                "reason": "주 %.2f%% (<= %.1f%%) 신규 중단" % (week_pnl_pct, p["weekly_stop_pct"])}
    return {"allowed": True, "reason": "정상"}


def loss_streak_gate(streak, params=None):
    """연속 손절 횟수 — 5연패면 자동 중단(사람이 재개)."""
    p = dict(DEFAULTS, **(params or {}))
    streak = int(streak or 0)
    if streak >= p["loss_streak_stop"]:
        return {"allowed": False, "reason": "%d연패 — 자동 중단" % streak}
    return {"allowed": True, "reason": "정상"}


def dd_multiplier(dd_pct, params=None):
    """고점 대비 DD(%)에 따른 신규 진입 비중 배수.

    DD > -3%      → 1.00 (정상, 최대 5슬롯)
    -5% < DD <= -3% → 0.50 (비중 절반, 최대 2슬롯)
    -8% < DD <= -5% → 0.25 (비중 1/4, 신규 1건)
    DD <= -8%     → 0.00 (신규 중단)
    """
    p = dict(DEFAULTS, **(params or {}))
    if dd_pct is None:
        return 0.0
    if dd_pct <= p["dd_stop_at"]:
        return 0.0
    if dd_pct <= p["dd_reduce_at"]:
        return 0.25
    if dd_pct <= p["dd_scale_at"]:
        return 0.50
    return 1.0


def dd_stage(dd_pct, params=None):
    """DD 단계 이름 — 로그·알림용."""
    m = dd_multiplier(dd_pct, params)
    if m == 0.0:
        return "중단"
    if m < 0.5:
        return "축소2"
    if m < 1.0:
        return "축소1"
    return "정상"


def dd_max_positions(dd_pct, params=None):
    """DD 단계별 최대 보유 슬롯."""
    m = dd_multiplier(dd_pct, params)
    if m == 0.0:
        return 0
    if m <= 0.25:
        return 1
    if m <= 0.5:
        return 2
    return dict(DEFAULTS, **(params or {}))["max_positions"]


OBSERVATION_OBSERVED = "observed"
OBSERVATION_COLD_START = "cold_start"
OBSERVATION_FEED_ERROR = "feed_error"


def _normalize_observation(observation):
    """관측 상태 문자열 정규화 — None·빈 값·모르는 값은 '미확인'으로 본다."""
    if observation is None:
        return None
    text = str(observation).strip().lower()
    return text or None


def is_cold_start(day_pnl_pct=None, week_pnl_pct=None, dd_pct=None, *,
                  observation=None):
    """정상 초기(미거래) 상태인지 — **명시적으로 확인된 콜드스타트만** True.

    PR #53 은 일간·주간 손익과 DD 가 모두 None 이기만 하면 True 를 돌려줬는데,
    이는 손익 피드 장애(전부 None)와 정상 초기 상태를 구분하지 못해 게이트가 열리는
    fail-open 구멍이었다. 이제 호출자가 `observation="cold_start"` 로 정상 조회 결과
    확인된 미거래/초기 상태를 **명시적으로 통보한 경우에만** True 다.
    `None`(미확인)·`"observed"`(관측했는데 값이 없음)·`"feed_error"`(조회 실패)는
    모두 False → `entry_gate` 가 fail-closed 로 차단한다.
    """
    obs = _normalize_observation(observation)
    return (obs == OBSERVATION_COLD_START
            and day_pnl_pct is None and week_pnl_pct is None and dd_pct is None)


def entry_gate(*, day_pnl_pct=None, week_pnl_pct=None, loss_streak=0,
               dd_pct=None, sector=None, positions=None, params=None,
               observation=None):
    """신규 진입 직전 종합 판정. 하나라도 막으면 allowed=False.

    **관측 상태(observation) 명시 구분 — 기본은 fail-closed(PR #53 후속 P1)**
      * `"cold_start"` — 손익 피드 정상 조회 결과 **미거래/초기 상태 확인됨**.
        일간·주간 손익·DD 가 모두 None 이면 `cold_start=True` 중립 초기 상태
        (multiplier 1.0, 정상 슬롯)로 판정한다. 연패·섹터·슬롯 상한은 그대로 적용.
        값이 함께 오면 그 값으로 아래 기존 게이트를 적용한다.
      * `"observed"` — 손익을 정상 관측했다. 일간·주간 손익·DD 중 하나라도 None 이면
        기존 게이트가 미관측 입력을 차단한다. 전부 None 이면 관측 불가로 차단.
      * `"feed_error"` — 손익 피드 조회 실패. 값 유무와 관계없이 **무조건 차단(fail-closed)**.
      * `None`·기타 — 관측 상태 미확인. 전부 None 이면 콜드스타트로 보지 않고 차단한다.

    반환: {"allowed": bool, "cold_start": bool, "feed_error": bool,
           "observation": str, "multiplier": float, "max_positions": int,
           "reasons": [str, ...], "note": str}
    """
    p = dict(DEFAULTS, **(params or {}))
    positions = positions or []
    reasons = []
    obs = _normalize_observation(observation) or "unverified"

    def _blocked(feed_error, reason):
        return {"allowed": False, "cold_start": False, "feed_error": feed_error,
                "observation": obs, "multiplier": 0.0, "max_positions": 0,
                "reasons": [reason], "note": ""}

    if obs == OBSERVATION_FEED_ERROR:
        return _blocked(True, "손익 피드 장애 — 관측 실패(observation=feed_error, fail-closed)")

    all_none = day_pnl_pct is None and week_pnl_pct is None and dd_pct is None
    if is_cold_start(day_pnl_pct, week_pnl_pct, dd_pct, observation=obs):
        note = "초기(관측 전) — 손익 피드 정상 확인된 미거래/초기 상태, 중립 기준 적용"
        ls = loss_streak_gate(loss_streak, p)
        if not ls["allowed"]:
            reasons.append(ls["reason"])
        if sector is not None and not sector_cap_ok(sector, positions, p):
            reasons.append("섹터 상한(%s) 초과: %s" % (p["sector_max_names"], sector))
        max_pos = dd_max_positions(0.0, p)
        if len(positions) >= max_pos:
            reasons.append("슬롯 가득(%d/%d)" % (len(positions), max_pos))
        return {"allowed": not reasons, "cold_start": True, "feed_error": False,
                "observation": obs, "multiplier": 1.0,
                "max_positions": max_pos, "reasons": reasons, "note": note}
    if all_none:
        # observed 인데 값이 전부 없거나 관측 상태가 미확인 → 정상 초기로 간주하지 않는다.
        return _blocked(False, "손익·DD 관측 불가 — 초기 상태 확인 없음(observation=%s, fail-closed)" % obs)

    d = daily_entry_gate(day_pnl_pct, p)
    if not d["allowed"]:
        reasons.append(d["reason"])
    w = weekly_gate(week_pnl_pct, p)
    if not w["allowed"]:
        reasons.append(w["reason"])
    ls = loss_streak_gate(loss_streak, p)
    if not ls["allowed"]:
        reasons.append(ls["reason"])
    mult = dd_multiplier(dd_pct, p)
    if mult == 0.0:
        reasons.append("DD %.2f%% — 신규 중단" % (dd_pct if dd_pct is not None else 0.0))
    if sector is not None and not sector_cap_ok(sector, positions, p):
        reasons.append("섹터 상한(%s) 초과: %s" % (p["sector_max_names"], sector))
    max_pos = dd_max_positions(dd_pct, p)
    if len(positions) >= max_pos:
        reasons.append("슬롯 가득(%d/%d)" % (len(positions), max_pos))

    return {"allowed": not reasons, "cold_start": False, "feed_error": False,
            "observation": obs, "multiplier": mult,
            "max_positions": max_pos, "reasons": reasons, "note": ""}


def apply_multiplier(size, multiplier):
    """사이징 결과에 DD 배수를 적용해 수량을 다시 계산합니다."""
    if not size or size.get("qty", 0) <= 0 or multiplier <= 0:
        return {"qty": 0, "amount": 0}
    qty = int(size["qty"] * multiplier)
    amount = size.get("amount", 0) / size["qty"] * qty if size.get("qty") else 0
    return {"qty": qty, "amount": amount}
