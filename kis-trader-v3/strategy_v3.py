#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v3 전략 — 시장 체제·전략 B/A 신호·100점 팩터 점수·청산 판단.

이 모듈은 **주문을 내지 않습니다.** 확정 일봉과 현재가·5분봉 VWAP을 받아 "살까/팔까"만
계산합니다. 표준 라이브러리만 씁니다.

포함
  1) 시장 체제 normal / caution / danger — caution은 신규 중단, danger는 보유 청산
  2) 전략 B(주식 코어) — 강한 섹터의 후발 눌림목
  3) 전략 A(ETF 위성) — 같은 섹터 3종목 이상 클러스터 돌파 시 그 섹터 ETF 1건
  4) 100점 다중 팩터 점수(라이브 순위용, 합격선 60점)
  5) 진입 규칙 — +3% 초과 시가 추격 금지(5분봉 VWAP '진입 대기'는 쓰지 않음)
  6) 청산 — 고정 -7% / +20% / 60거래일 + 1R 도달 후 5분봉 VWAP 이탈 정리

버린 규칙(백테스트에서 해로움)
  - V8 청산(1R 절반 익절 + 4ATR 트레일): v3 눌림 전략에서 +12.0%로 악화
  - 5분봉 VWAP 위 유지 확인 후 진입: 09:30까지 기다리면 진입가 +1.10% 악화
  - ATR 손절(1.5배): 고정 7%보다 나쁨(+61.6% vs +75.7%)
"""
from __future__ import annotations

# ---------------- 기본 파라미터(설계 기준값) ----------------
PARAMS = {
    "sector_mom_min": 0.0,        # 섹터 20일 모멘텀 > 0
    "rs_min": -20.0,              # 종목 상대강도 하한(%p)
    "rs_max": 0.0,                # 종목 상대강도 상한(%p) — 0 이상(이미 주도주)은 제외
    "trend_ma_short": 5,
    "trend_ma_mid": 20,
    "trend_ma_long": 60,
    "ma20_slope_days": 5,         # MA20이 5거래일 전보다 높아야
    "close_over_ma60_pct": 1.0,   # 종가 > MA60 × 1.01
    "pullback_days": 5,           # 최근 5일 안에 저가가 MA5 아래를 터치
    "overheat_day_pct": 6.0,      # 오늘 +6% 초과 제외
    "max_vol_mult": 3.0,          # 20일 평균 거래량의 3배 초과 제외
    "max_ma20_dev_pct": 15.0,     # MA20 이격 +15% 초과 제외
    "max_chase_pct": 3.0,         # 전일 종가 대비 +3% 초과면 그날 매수 금지
    "stop_pct": 7.0,
    "target_pct": 20.0,
    "max_hold_days": 60,
    "first_target_r": 1.0,        # 1R = 손절폭(7%)만큼 상승
    "score_min": 60.0,
    "core_pct": 80,               # 주식 코어 자본 비중
    "satellite_pct": 20,          # ETF 위성 자본 비중
    "satellite_max_positions": 2,
    "max_positions": 5,
}

# 100점 팩터 배점(오이 v3 설계 §4.3). 백테스트 검증 여부를 주석으로 남깁니다.
FACTOR_WEIGHTS = {
    "sector": 25,     # 섹터 20일 모멘텀(%) — 검증됨
    "late": 25,       # 후발 강도 max(0, -RS20) — 검증됨
    "volume": 15,     # 거래량 급증(1~3배 선형) — 검증됨
    "strength": 15,   # 체결강도(라이브 전용)
    "flow": 10,       # 외국인+기관 3일 연속 순매수(라이브 전용)
    "trend": 10,      # MA5>MA20>MA60(효과 미미)
}


# ---------------- 계산 도우미 ----------------
def sma(values, n, offset=0):
    """values의 끝에서 offset만큼 뒤로 간 시점의 n일 단순이동평균."""
    end = len(values) - offset
    if end < n or n <= 0:
        return None
    window = values[end - n:end]
    return sum(window) / float(n)


def sma_series(values, n):
    """각 시점의 n일 이동평균 리스트(앞부분은 None)."""
    out = [None] * len(values)
    for i in range(len(values)):
        if i + 1 >= n:
            out[i] = sum(values[i + 1 - n:i + 1]) / float(n)
    return out


def change_pct(prev, now):
    if not prev:
        return None
    return (now / prev - 1.0) * 100.0


def vwap(bars):
    """5분봉/1분봉 리스트의 VWAP. Σ(가격×거래량)/Σ(거래량). 봉이 없으면 None."""
    total_value = 0.0
    total_volume = 0.0
    for b in bars or []:
        price = b.get("close")
        volume = b.get("volume") or 0.0
        if price is None:
            continue
        total_value += price * volume
        total_volume += volume
    if total_volume <= 0:
        return None
    return total_value / total_volume


def atr(bars, period=14):
    if not bars or len(bars) < period + 1:
        return None
    trs = []
    for i in range(1, len(bars)):
        h, l, pc = bars[i]["high"], bars[i]["low"], bars[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    a = sum(trs[:period]) / period
    for t in trs[period:]:
        a = (a * (period - 1) + t) / period
    return a


def rsi(closes, period=14):
    if len(closes) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(closes)):
        ch = closes[i] - closes[i - 1]
        gains.append(max(ch, 0.0))
        losses.append(max(-ch, 0.0))
    ag = sum(gains[:period]) / period
    al = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        ag = (ag * (period - 1) + gains[i]) / period
        al = (al * (period - 1) + losses[i]) / period
    if al == 0:
        return 100.0
    return 100.0 - 100.0 / (1.0 + ag / al)


def avg_volume(bars, lookback=20):
    """오늘 봉을 제외한 직전 lookback봉 평균 거래량."""
    if not bars or len(bars) < lookback + 1:
        return None
    window = bars[-1 - lookback:-1]
    return sum(b["volume"] for b in window) / float(lookback)


def pct_return(bars, lookback=20):
    """일봉 리스트의 lookback 거래일 수익률(%). 봉이 모자라면 None."""
    if not bars or len(bars) < lookback + 1:
        return None
    first = bars[-1 - lookback]["close"]
    if not first:
        return None
    return (bars[-1]["close"] / first - 1.0) * 100.0


def relative_strength(stock_bars, index_bars, lookback=20):
    """지수 대비 상대수익률(%p). 둘 중 하나라도 모자라면 None."""
    s = pct_return(stock_bars, lookback)
    i = pct_return(index_bars, lookback)
    if s is None or i is None:
        return None
    return s - i


# ---------------- 1) 시장 체제 ----------------
INDEX_HISTORY_SHORT = "INDEX_HISTORY_SHORT"      # 지수 봉 20개 미만 — 시장 판정 불가(데이터 오류)


def market_regime(index_bars, params=None):
    """지수 일봉으로 normal / caution / danger를 판정합니다.

    normal : 지수 > 20일선 이고 당일 -1.5% 초과 하락이 아님 → 신규 매수 허용
    caution: 지수 <= 20일선 또는 당일 -1.5% 이하 → 신규 매수 중단(보유만 관리)
    danger : 지수 <= 20일선 **이고** 당일 -3% 이하 → 보유 전량 청산
    데이터 오류: 지수 봉이 20개 미만이면 상태는 안전하게 caution 로 두되, 시장 판정과
    구분되도록 `code="INDEX_HISTORY_SHORT"`, `data_insufficient=True` 를 함께 돌려줍니다
    (조용히 시장 caution 으로 위장하지 않는다).

    반환: {"state":..., "code":..., "data_insufficient":..., "close":..., "ma20":...,
           "chg_pct":..., "reason":...}
    """
    closes = [b["close"] for b in index_bars or []]
    if len(closes) < 20:
        return {"state": "caution", "code": INDEX_HISTORY_SHORT, "data_insufficient": True,
                "bars": len(closes), "close": closes[-1] if closes else None,
                "ma20": None, "chg_pct": None,
                "reason": "지수 이력 부족(%d봉 < 20봉) — 20일선 계산 불가" % len(closes)}
    ma20 = sma(closes, 20)
    close = closes[-1]
    chg = change_pct(closes[-2], close) if len(closes) >= 2 else None
    below = close <= ma20
    if below and chg is not None and chg <= -3.0:
        return {"state": "danger", "code": "DANGER", "data_insufficient": False,
                "close": close, "ma20": ma20, "chg_pct": chg,
                "reason": "20일선 아래 + 당일 %.2f%%" % chg}
    if below:
        return {"state": "caution", "code": "CAUTION_BELOW_MA20", "data_insufficient": False,
                "close": close, "ma20": ma20, "chg_pct": chg,
                "reason": "20일선 아래(%.2f <= %.2f)" % (close, ma20)}
    if chg is not None and chg <= -1.5:
        return {"state": "caution", "code": "CAUTION_DROP", "data_insufficient": False,
                "close": close, "ma20": ma20, "chg_pct": chg,
                "reason": "당일 -1.5%% 초과 하락(%.2f%%)" % chg}
    return {"state": "normal", "code": "NORMAL", "data_insufficient": False,
            "close": close, "ma20": ma20, "chg_pct": chg,
            "reason": "20일선 위 + 정상 등락"}


# ---------------- 2) 전략 B — 섹터 후발 눌림목 ----------------
def _fail(reason, **meta):
    return {"signal": False, "reasons": [reason], "meta": meta}


def strategy_b_signal(bars, index_bars, sector_mom20, regime=None, params=None):
    """전략 B(주식 코어) 신호. 확정 일봉 기준.

    bars: 후보 종목 일봉(오늘 확정 봉 포함), index_bars: 해당 시장 지수 일봉
    sector_mom20: 그 종목이 속한 섹터 바스켓의 20일 모멘텀(%)
    regime: market_regime() 결과 dict (또는 'normal' 문자열)
    """
    p = dict(PARAMS, **(params or {}))
    regime_code = regime.get("code", "") if isinstance(regime, dict) else ""
    state = regime.get("state") if isinstance(regime, dict) else (regime or "normal")
    if state != "normal":
        if regime_code == INDEX_HISTORY_SHORT or (isinstance(regime, dict)
                                                   and regime.get("data_insufficient")):
            return _fail("시장 체제 데이터 오류(%s) — 지수 이력 부족" % INDEX_HISTORY_SHORT,
                         regime_code=INDEX_HISTORY_SHORT)
        return _fail("시장 체제 %s — 신규 매수 중단" % state, regime_code=regime_code)

    # MA60 은 60봉이면 계산된다 — L1 최소 이력(scanner.MIN_HISTORY_DAYS=60)과 정합
    # (이전에는 <= 60 이라 61봉부터만 통과해 60봉 종목이 항상 탈락하는 off-by-one 이었다).
    if not bars or len(bars) < p["trend_ma_long"]:
        return _fail("일봉 이력 부족(%s봉 < %s봉)" % (len(bars or []), p["trend_ma_long"]))

    closes = [b["close"] for b in bars]
    ma5 = sma(closes, p["trend_ma_short"])
    ma20 = sma(closes, p["trend_ma_mid"])
    ma60 = sma(closes, p["trend_ma_long"])
    ma20_prev = sma(closes, p["trend_ma_mid"], offset=p["ma20_slope_days"])
    close = closes[-1]
    prev_close = closes[-2]
    day_chg = change_pct(prev_close, close)

    meta = {"close": close, "ma5": ma5, "ma20": ma20, "ma60": ma60,
            "day_chg_pct": day_chg, "sector_mom20": sector_mom20}

    # (1) 섹터 모멘텀
    if sector_mom20 is None or sector_mom20 <= p["sector_mom_min"]:
        return _fail("섹터 모멘텀 부족(%s)" % sector_mom20, **meta)

    # (2) 종목 상대강도 역방향
    rs = relative_strength(bars, index_bars, lookback=p["trend_ma_mid"])
    meta["rs20"] = rs
    if rs is None:
        return _fail("상대강도 계산 불가", **meta)
    if not (p["rs_min"] <= rs < p["rs_max"]):
        return _fail("상대강도 구간 이탈(%.2f%%)" % rs, **meta)

    # (3) 추세 구조
    if ma5 is None or ma20 is None or ma60 is None or ma20_prev is None:
        return _fail("이동평균 계산 불가", **meta)
    if not (ma5 > ma20 > ma60):
        return _fail("정배열 아님(MA5 %.0f / MA20 %.0f / MA60 %.0f)" % (ma5, ma20, ma60), **meta)
    if ma20 <= ma20_prev:
        return _fail("MA20 상승 아님", **meta)
    if close <= ma60 * (1.0 + p["close_over_ma60_pct"] / 100.0):
        return _fail("종가가 MA60 대비 충분히 높지 않음", **meta)

    # (4) 눌림 후 회복
    ma5_series = sma_series(closes, p["trend_ma_short"])
    recent = range(len(bars) - min(p["pullback_days"], len(bars)), len(bars))
    touched = any(ma5_series[i] is not None and bars[i]["low"] < ma5_series[i]
                  for i in recent)
    if not touched:
        return _fail("최근 %d일 MA5 눌림 없음" % p["pullback_days"], **meta)
    if close < ma5:
        return _fail("오늘 종가가 MA5 아래(%.0f < %.0f)" % (close, ma5), **meta)
    if day_chg is None or day_chg <= 0:
        return _fail("오늘 상승 아님(%s)" % day_chg, **meta)

    # (5) 과열 배제
    if day_chg > p["overheat_day_pct"]:
        return _fail("오늘 +%.1f%% 초과 상승" % p["overheat_day_pct"], **meta)
    vol_avg = avg_volume(bars, 20)
    vol_mult = (bars[-1]["volume"] / vol_avg) if vol_avg else None
    meta["vol_mult"] = vol_mult
    if vol_mult is not None and vol_mult > p["max_vol_mult"]:
        return _fail("거래량 %.1f배(> %.1f배) 과열" % (vol_mult, p["max_vol_mult"]), **meta)
    ma20_dev = change_pct(ma20, close)
    meta["ma20_dev_pct"] = ma20_dev
    if ma20_dev is not None and ma20_dev > p["max_ma20_dev_pct"]:
        return _fail("MA20 이격 +%.1f%% 초과" % ma20_dev, **meta)

    return {"signal": True, "reasons": ["전략 B 조건 충족"], "meta": meta}


# ---------------- 3) 전략 A — 클러스터 돌파 섹터 ETF ----------------
def t3_breakout(bars, lookback=20, vol_mult=1.5, rsi_max=75):
    """T3 돌파: 직전 20일 고가 돌파 + 거래량 1.5배 + RSI<=75 (오늘 확정 봉)."""
    if not bars or len(bars) < lookback + 2:
        return False
    closes = [b["close"] for b in bars]
    prior_high = max(b["high"] for b in bars[-1 - lookback:-1])
    avg_vol = avg_volume(bars, 20)
    r = rsi(closes)
    if avg_vol is None or r is None:
        return False
    return (bars[-1]["close"] > prior_high
            and bars[-1]["volume"] >= avg_vol * vol_mult
            and r <= rsi_max)


def strategy_a_signal(cluster_codes, etf_code, etf_tradable, now_hhmm=None, params=None):
    """전략 A(ETF 위성). 클러스터가 있고 ETF가 거래 가능하면 1건 신호.

    cluster_codes: 감지된 클러스터의 종목코드 리스트
    etf_tradable: (bool, reason) — sector.etf_tradable() 결과를 그대로 전달
    """
    p = dict(PARAMS, **(params or {}))
    if not cluster_codes or len(cluster_codes) < 3:
        return {"signal": False, "reasons": ["클러스터 아님(3종목 미만)"]}
    if not etf_code:
        return {"signal": False, "reasons": ["섹터 ETF 매핑 없음"]}
    ok, why = etf_tradable
    if not ok:
        return {"signal": False, "reasons": ["ETF 거래 불가: %s" % why]}
    return {"signal": True,
            "reasons": ["클러스터 %d종목 → 섹터 ETF 1건" % len(cluster_codes)],
            "meta": {"etf_code": etf_code, "cluster": list(cluster_codes),
                     "amount": 150_000, "now": now_hhmm,
                     "max_positions": p["satellite_max_positions"]}}


# ---------------- 4) 100점 팩터 점수 ----------------
def score_candidate(sector_mom20=None, rs20=None, vol_mult=None, tday_rltv=None,
                    flow_days=None, trend_ok=False, weights=None):
    """라이브 후보 0~100점. 합격선은 PARAMS['score_min'](60).

    - sector   : 섹터 20일 모멘텀(%)을 0~25로 자름
    - late     : max(0, -RS20)을 0~25로 자름
    - volume   : 거래량 배수 1~3배를 0~15로 선형 배점
    - strength : 체결강도 100 이상 15점, 90~100 8점
    - flow     : 외국인+기관 연속 순매수 일수 0~3일을 0~10으로
    - trend    : MA5>MA20>MA60이면 10점

    **결측 축 규칙(PR #53 후속 P1)**: 라이브 전용 축(strength·flow 등)의 입력이 `None`(미수집)이면
    그 축은 0점으로 두고 **원래 총 가중치(기본 100) 분모를 그대로 유지**한다. 남은 축만으로
    100점 만점 재환산하지 않으므로 결측 축이 있어도 점수가 부풀지 않는다. 결측 축이 있으면
    `incomplete_axes=True` 로 표시하고 `missing`·`available_weight`·`max_possible` 를 함께 남긴다.
    검증된 축만으로 60점(합격선)에 도달하는 것은 그대로 가능하다
    (strength·flow 결측 시 검증 축 상한 75점).
    """
    w = dict(FACTOR_WEIGHTS, **(weights or {}))
    parts = {}
    missing = []

    if sector_mom20 is None:
        parts["sector"] = 0.0
        missing.append("sector")
    else:
        parts["sector"] = max(0.0, min(float(sector_mom20), 25.0)) / 25.0 * w["sector"]

    if rs20 is None:
        parts["late"] = 0.0
        missing.append("late")
    else:
        parts["late"] = max(0.0, min(-float(rs20), 25.0)) / 25.0 * w["late"]

    if vol_mult is None:
        parts["volume"] = 0.0
        missing.append("volume")
    else:
        ratio = (float(vol_mult) - 1.0) / 2.0      # 1배=0, 3배=1
        parts["volume"] = max(0.0, min(ratio, 1.0)) * w["volume"]

    if tday_rltv is None:
        parts["strength"] = 0.0
        missing.append("strength")
    elif tday_rltv >= 100:
        parts["strength"] = float(w["strength"])
    elif tday_rltv >= 90:
        parts["strength"] = w["strength"] * 8.0 / 15.0
    else:
        parts["strength"] = 0.0

    if flow_days is None:
        parts["flow"] = 0.0
        missing.append("flow")
    else:
        parts["flow"] = max(0.0, min(float(flow_days), 3.0)) / 3.0 * w["flow"]

    parts["trend"] = float(w["trend"]) if trend_ok else 0.0

    total_weight = float(sum(w.values()))
    available_weight = total_weight - float(sum(w[name] for name in missing))
    raw = sum(parts.values())
    # 결측 축은 0점·원래 총 가중치 분모 유지 — 남은 축으로 100점 재환산하지 않는다(점수 부풀림 방지).
    total = max(0.0, min(raw, 100.0))
    return {"total": total, "parts": parts, "missing": missing,
            "available_weight": available_weight, "total_weight": total_weight,
            "max_possible": max(0.0, min(available_weight, 100.0)),
            "incomplete_axes": bool(missing)}


def score_passes(score, params=None):
    p = dict(PARAMS, **(params or {}))
    return score >= p["score_min"]


# ---------------- 5) 진입 규칙 ----------------
def chase_allowed(entry_price, prev_close, params=None):
    """전일 종가 대비 +3% 초과면 그날은 사지 않습니다(시가 추격 금지)."""
    p = dict(PARAMS, **(params or {}))
    chg = change_pct(prev_close, entry_price)
    if chg is None:
        return False
    return chg <= p["max_chase_pct"] + 1e-9


# ---------------- 6) 청산 ----------------
def exit_plan(entry_price, params=None):
    """진입 시 고정 청산 계획 — 손절 -7%, 목표 +20%, 60거래일."""
    p = dict(PARAMS, **(params or {}))
    return {
        "stop": entry_price * (1.0 - p["stop_pct"] / 100.0),
        "target": entry_price * (1.0 + p["target_pct"] / 100.0),
        "stop_pct": p["stop_pct"],
        "target_pct": p["target_pct"],
        "max_hold_days": p["max_hold_days"],
        "first_target": entry_price * (1.0 + p["stop_pct"] * p["first_target_r"] / 100.0),
    }


def decide_exit(position, price, *, vwap_5m=None, params=None):
    """보유 포지션의 청산 판단.

    position: {"entry": 진입가, "days": 보유 거래일, "first_done": bool}
    price: 현재가, vwap_5m: 5분봉 VWAP(1차 목표 후 이탈 정리용)

    반환: {"action": "hold"|"sell_all", "reason":..., "first_done": bool}
    """
    p = dict(PARAMS, **(params or {}))
    entry = position.get("entry")
    if not entry:
        return {"action": "hold", "reason": "진입가 없음", "first_done": position.get("first_done", False)}
    stop = entry * (1.0 - p["stop_pct"] / 100.0)
    target = entry * (1.0 + p["target_pct"] / 100.0)
    first = entry * (1.0 + p["stop_pct"] * p["first_target_r"] / 100.0)
    first_done = bool(position.get("first_done"))

    if price <= stop:
        return {"action": "sell_all", "reason": "손절(-%.1f%%)" % p["stop_pct"], "first_done": first_done}
    if price >= target:
        return {"action": "sell_all", "reason": "익절(+%.1f%%)" % p["target_pct"], "first_done": first_done}
    if int(position.get("days") or 0) >= p["max_hold_days"]:
        return {"action": "sell_all", "reason": "시간청산(%d거래일)" % p["max_hold_days"],
                "first_done": first_done}

    # 이번 판단에서 1R에 새로 닿았는지와, 이미 1R을 지난 상태인지를 구분합니다.
    # VWAP 이탈 정리는 **1R을 지난 뒤**의 판단부터 적용합니다(같은 봉에서 즉시 정리하지 않음).
    was_first_done = first_done
    if not first_done and price >= first:
        first_done = True

    # 1R 도달 뒤 5분봉 VWAP 아래로 꺾이면 남은 수량 정리(트레일 대체)
    if was_first_done and vwap_5m is not None and price < vwap_5m:
        return {"action": "sell_all", "reason": "1차 목표 후 5분봉 VWAP 이탈", "first_done": True}

    reason = "1R 도달(정리 대기)" if first_done and price >= first else "보유"
    return {"action": "hold", "reason": reason, "first_done": first_done}
