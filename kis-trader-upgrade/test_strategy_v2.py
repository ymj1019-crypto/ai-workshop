#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""strategy_v2.py 의 계산이 의도대로 동작하는지 확인하는 단위 테스트.

실행: python test_strategy_v2.py
네트워크를 쓰지 않습니다(가짜 일봉 데이터로만 검사).
"""
import strategy_v2 as sv


def make_bars(n=80, price=30_000, drift=0.0, vol=1_000_000, zigzag=False):
    """zigzag=True 면 오르내림이 섞여 RSI가 100이 되지 않는 일봉을 만든다."""
    bars = []
    p = float(price)
    for i in range(n):
        step = drift
        if zigzag:
            step = drift + (0.006 if i % 2 else -0.005)
        p = p * (1 + step)
        bars.append({"date": "2026-01-%02d" % (i % 28 + 1),
                     "open": p * 0.995, "high": p * 1.01, "low": p * 0.99,
                     "close": p, "volume": vol})
    return bars


def test_regime():
    # 20일선 위 + 오늘 +0.5% => normal
    bars = make_bars(30, 1000, 0.002)
    r = sv.market_regime(bars)
    assert r["state"] == "normal", r
    # 20일선 아래로 내려간 경우 => caution
    bars2 = make_bars(30, 1000, 0.002)
    for b in bars2[-3:]:
        b["close"] *= 0.90
    r2 = sv.market_regime(bars2)
    assert r2["state"] == "caution", r2
    # 20일선 아래 + -5% => danger
    bars3 = make_bars(30, 1000, 0.002)
    for b in bars3[-3:]:
        b["close"] *= 0.90
    bars3[-1]["close"] = bars3[-2]["close"] * 0.95
    r3 = sv.market_regime(bars3)
    assert r3["state"] == "danger", r3
    print("  시장체제 3단계 OK", r["state"], r2["state"], r3["state"])


def test_universe():
    bars = make_bars(80, 30_000)
    ok, why = sv.universe_ok(bars)
    assert ok, why
    ok2, why2 = sv.universe_ok(make_bars(80, 200_000))
    assert not ok2 and "가격대" in why2, why2
    ok3, why3 = sv.universe_ok(make_bars(80, 30_000, vol=1000))
    assert not ok3 and "거래대금" in why3, why3
    print("  유니버스 필터 OK", why2, "/", why3)


def test_signals():
    # 20일 고가를 거래량 2배로 돌파 => T3
    bars = make_bars(80, 30_000, 0.0005, zigzag=True)
    last = bars[-1]
    prev_high = max(b["high"] for b in bars[-21:-1])
    last["close"] = prev_high * 1.02
    last["high"] = last["close"]
    last["volume"] = 2_500_000
    s = sv.signal_t3(bars)
    assert s and s["signal"] == "T3_돌파", s
    # 거래량이 평균 수준이면 신호 없음
    last["volume"] = 1_000_000
    assert sv.signal_t3(bars) is None
    print("  T3 돌파 OK (거래량 조건도 함께 확인)")


def test_sizing():
    qty, info = sv.position_size(30_000, 900, 1_500_000)
    # 손절 4.5% => 리스크 한도 15,000원 / 1,350원 = 11주, 1회 한도로는 10주 → 10주
    assert qty == 10 and info["amount"] == 300_000, (qty, info)
    assert info["stop_pct"] == 4.5, info
    # 고가·저변동성 종목: 손절 하한 4% → 리스크 기준 2주(28만원), 1회 한도도 2주
    qty2, info2 = sv.position_size(140_000, 1400, 1_500_000)
    assert qty2 == 2 and info2["stop_pct"] == 4.0, (qty2, info2)
    # 2만원 종목: 리스크 기준 18주, 1회 한도 15주 → 한도가 먼저 걸린다
    qty3, info3 = sv.position_size(20_000, 400, 1_500_000)
    assert qty3 == 15 and info3["amount"] == 300_000, (qty3, info3)
    print("  포지션 사이징 OK", qty, "주", info, "/", qty2, "주 /", qty3, "주")


def test_exit():
    plan = sv.exit_plan(30_000, 900)
    assert plan["stop"] == 28_650, plan            # -4.5%
    assert plan["first_target"] == 31_350, plan    # +4.5% (1R)
    pos = {"entry": 30_000, "qty": 7, "stop": plan["stop"],
           "first_target": plan["first_target"], "first_done": False,
           "peak": 30_000, "atr": 900, "days": 3}
    # 1차 목표 터치 => 절반(3주) 익절
    e = sv.decide_exit(pos, {"high": 31_400, "low": 30_100, "close": 31_200})
    assert e["action"] == "sell_part" and e["qty"] == 3, e
    # 손절가 이탈 => 전량
    e2 = sv.decide_exit(dict(pos, first_done=True, peak=32_000),
                        {"high": 31_000, "low": 27_000, "close": 27_500})
    assert e2["action"] == "sell_all", e2
    # 2주 이하 포지션은 1차 목표에서 전량
    pos2 = dict(pos, qty=2)
    e4 = sv.decide_exit(pos2, {"high": 31_400, "low": 30_100, "close": 31_200})
    assert e4["action"] == "sell_all" and "전량" in e4["why"], e4
    # 시간 청산
    pos3 = dict(pos, days=sv.PARAMS["max_hold_days"])
    e3 = sv.decide_exit(pos3, {"high": 30_500, "low": 30_000, "close": 30_200})
    assert e3["action"] == "sell_all" and "보유" in e3["why"], e3
    print("  청산 계획 OK (분할/손절/시간청산)")


if __name__ == "__main__":
    print("strategy_v2 단위 테스트")
    test_regime()
    test_universe()
    test_signals()
    test_sizing()
    test_exit()
    print("전부 통과")
