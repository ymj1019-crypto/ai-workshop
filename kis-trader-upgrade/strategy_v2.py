#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""전략 v2 (2026-12-04 설계안) — 순수 계산 모듈.

이 파일은 주문을 내지 않습니다. auto_trader.py 가 "언제 사고 언제 팔지"를
판단할 때 쓰는 계산만 모아 둔 모듈입니다. 표준 라이브러리만 사용합니다.

포함
  1) 시장 체제(market regime): KOSPI/KOSDAQ 지수 20일선 + 당일 등락
  2) 유니버스 필터: 가격대·거래대금·상장기간
  3) 신호: T3 돌파(확정 종가 기준) + T1 눌림목(선택)
  4) 포지션 사이징: 1회 한도 + 계좌 리스크 기준
  5) 청산 계획: ATR 손절, 1R 절반 익절, 트레일링, 시간 청산

자가 점검: python strategy_v2.py --selftest
"""
import ast
import datetime
import sys
import urllib.parse
import urllib.request

NAVER = ("https://api.finance.naver.com/siseJson.naver"
         "?symbol={sym}&requestType=1&startTime={start}&endTime={end}&timeframe=day")

# ---------------- 기본 파라미터 (설계안 기본값) ----------------
PARAMS = {
    "price_min": 5_000,          # 1주 5,000원 미만(동전주) 제외
    "price_max": 150_000,        # 주간 리포트의 '15만 원 초과는 관찰만'과 동일
    "min_turnover_eok": 50,      # 직전 20거래일 평균 거래대금 50억 원 이상
    "min_history_days": 60,      # 상장·거래 이력 최소 60거래일
    "breakout_lookback": 20,     # T3: 직전 20거래일 고가 돌파
    "breakout_vol_mult": 1.5,    # T3: 20일 평균 거래량의 1.5배
    "rsi_max": 75,               # 과열 추격 방지(기존 85 → 75)
    "stop_atr_mult": 1.5,        # 손절: 1.5 x ATR14
    "stop_pct_cap": 8.0,         # 손절 최대 -8%
    "stop_pct_min": 4.0,         # 손절 최소 -4%
    "first_target_r": 1.0,       # 1차 익절: 1R(손절폭) 만큼 오르면 절반
    "first_target_ratio": 0.5,   # 1차 익절 비중
    "trail_atr_mult": 4.0,       # 잔여 물량 트레일링 폭
    "max_hold_days": 40,         # 시간 청산
    "risk_per_trade_pct": 1.0,   # 1건당 최대 손실 = 계좌의 1.0% (보수적으로 0.7)
    "max_order_amount": 300_000,
    "max_positions": 4,
    "max_daily_entries": 2,
    "daily_loss_stop_pct": 1.5,  # 당일 -1.5%면 신규 매수 중단
    "index_drop_stop_pct": 1.5,  # 지수 당일 -1.5% 이하면 신규 매수 중단
}


# ---------------- 데이터 ----------------
def fetch_daily(symbol, days=400, timeout=15):
    end = datetime.date.today()
    start = end - datetime.timedelta(days=days)
    url = NAVER.format(sym=symbol, start=start.strftime("%Y%m%d"),
                       end=end.strftime("%Y%m%d"))
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0",
                                              "Referer": "https://finance.naver.com/"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read().decode("utf-8", errors="replace").strip()
    rows = ast.literal_eval(body)
    bars = []
    for row in rows[1:]:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            continue
        d = str(row[0]).strip().strip('"')
        if len(d) != 8 or not d.isdigit():
            continue
        bars.append({"date": f"{d[:4]}-{d[4:6]}-{d[6:8]}",
                     "open": float(row[1]), "high": float(row[2]),
                     "low": float(row[3]), "close": float(row[4]),
                     "volume": float(row[5])})
    bars.sort(key=lambda b: b["date"])
    return bars


def sma(values, n):
    return sum(values[-n:]) / float(n) if len(values) >= n else None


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


def atr(bars, period=14):
    if len(bars) < period + 1:
        return None
    trs = []
    for i in range(1, len(bars)):
        h, l, pc = bars[i]["high"], bars[i]["low"], bars[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    a = sum(trs[:period]) / period
    for t in trs[period:]:
        a = (a * (period - 1) + t) / period
    return a


# ---------------- 1) 시장 체제 ----------------
def market_regime(index_bars, params=None):
    """KOSPI 또는 KOSDAQ 일봉을 받아 3단계 체제를 돌려줍니다.

    normal : 지수 > 20일선  → 정상 (신규 매수 허용)
    caution: 지수 <= 20일선 또는 당일 -1.5% 이하 → 신규 매수 중단 (기존 보유만 관리)
    danger : 지수 <= 20일선 이고 당일 -3% 이하 → 자동매매 보유 전량 청산
    """
    p = params or PARAMS
    closes = [b["close"] for b in index_bars]
    if len(closes) < 21:
        return {"state": "caution", "why": "지수 데이터 부족"}
    ma20 = sma(closes, 20)
    last, prev = index_bars[-1], index_bars[-2]
    chg = (last["close"] / prev["close"] - 1.0) * 100.0
    above = last["close"] > ma20
    if not above and chg <= -3.0:
        state = "danger"
    elif not above or chg <= -p["index_drop_stop_pct"]:
        state = "caution"
    else:
        state = "normal"
    if state == "normal":
        why = "20일선 위, 당일 %+.1f%%" % chg
    elif state == "caution":
        why = ("20일선 아래" if not above else "20일선 위") + ", 당일 %+.1f%%" % chg
    else:
        why = "20일선 아래 + 당일 %+.1f%%" % chg
    return {"state": state, "close": last["close"], "ma20": round(ma20, 2),
            "chg_pct": round(chg, 2), "date": last["date"],
            "above_ma20": above, "why": why}


def market_regimes(params=None):
    return {"KOSPI": market_regime(fetch_daily("KOSPI"), params),
            "KOSDAQ": market_regime(fetch_daily("KOSDAQ"), params)}


# ---------------- 2) 유니버스 필터 ----------------
def universe_ok(bars, params=None):
    """가격대·거래대금·이력 필터. (ok, reason)"""
    p = params or PARAMS
    if len(bars) < max(p["min_history_days"], 21):
        return False, "이력부족"
    closes = [b["close"] for b in bars]
    price = closes[-1]
    if not (p["price_min"] <= price <= p["price_max"]):
        return False, "가격대(%.0f원)" % price
    recent = bars[-20:]
    turnover = sum(b["close"] * b["volume"] for b in recent) / len(recent)
    if turnover < p["min_turnover_eok"] * 1e8:
        return False, "거래대금(%.0f억)" % (turnover / 1e8)
    return True, "통과"


# ---------------- 3) 신호 ----------------
def signal_t3(bars, params=None):
    """T3 돌파 — 확정된 일봉 종가 기준. 오늘 장중 미완성 봉으로 판단하지 않습니다."""
    p = params or PARAMS
    need = max(p["breakout_lookback"] + 1, 61)
    if len(bars) < need:
        return None
    closes = [b["close"] for b in bars]
    highs = [b["high"] for b in bars]
    vols = [b["volume"] for b in bars]
    price = closes[-1]
    prev_high = max(highs[-p["breakout_lookback"] - 1:-1])
    vol_avg = sma(vols[:-1], 20)
    r = rsi(closes)
    if price <= prev_high:
        return None
    if not vol_avg or vols[-1] < vol_avg * p["breakout_vol_mult"]:
        return None
    if r is None or r > p["rsi_max"]:
        return None
    if price > closes[-2] * 1.15:      # 하루 +15% 이상 급등 추격 금지
        return None
    return {"signal": "T3_돌파", "price": price, "prev_high": prev_high,
            "vol_ratio": round(vols[-1] / vol_avg, 2), "rsi": round(r, 1),
            "atr": atr(bars), "date": bars[-1]["date"]}


def signal_t1(bars, params=None):
    """T1 눌림목 반등 — MA60 위에서 RSI가 35 이하까지 식었다가 돌아서는 날."""
    if len(bars) < 61:
        return None
    closes = [b["close"] for b in bars]
    ma60 = sma(closes, 60)
    r_now = rsi(closes)
    r_prev = rsi(closes[:-1])
    recent = [rsi(closes[:i]) for i in range(len(closes) - 5, len(closes))]
    recent = [x for x in recent if x is not None]
    if not ma60 or r_now is None or r_prev is None or not recent:
        return None
    if not (closes[-1] > ma60 and min(recent) <= 35 and r_now > r_prev
            and 30 <= r_now < 50 and closes[-1] > closes[-2]):
        return None
    return {"signal": "T1_반등", "price": closes[-1], "rsi": round(r_now, 1),
            "atr": atr(bars), "date": bars[-1]["date"]}


# ---------------- 4) 포지션 사이징 ----------------
def position_size(price, atr_value, equity, params=None):
    """1회 주문 수량. 1회 한도와 계좌 리스크(기본 1.0%) 중 작은 쪽을 지킵니다."""
    p = params or PARAMS
    if price <= 0:
        return 0, {}
    stop_pct = stop_pct_of(atr_value, price, p) / 100.0
    max_loss = equity * p["risk_per_trade_pct"] / 100.0
    qty_risk = int(max_loss / (price * stop_pct)) if stop_pct > 0 else 0
    qty_cap = int(p["max_order_amount"] // price)
    qty = max(0, min(qty_risk, qty_cap))
    return qty, {"stop_pct": round(stop_pct * 100, 2), "qty_risk": qty_risk,
                 "qty_cap": qty_cap, "amount": int(qty * price)}


def stop_pct_of(atr_value, price, params=None):
    p = params or PARAMS
    if not atr_value:
        return p["stop_pct_cap"]
    pct = p["stop_atr_mult"] * atr_value / price * 100.0
    return max(p["stop_pct_min"], min(p["stop_pct_cap"], pct))


# ---------------- 5) 청산 계획 ----------------
def exit_plan(entry_price, atr_value, params=None):
    p = params or PARAMS
    stop_pct = stop_pct_of(atr_value, entry_price, p)
    return {
        "stop": round(entry_price * (1 - stop_pct / 100.0)),
        "stop_pct": round(stop_pct, 2),
        "first_target": round(entry_price * (1 + p["first_target_r"] * stop_pct / 100.0)),
        "first_ratio": p["first_target_ratio"],
        "trail_atr": p["trail_atr_mult"],
        "max_hold_days": p["max_hold_days"],
    }


def decide_exit(pos, today_bar, params=None):
    """보유 포지션 1건의 오늘 할 일을 돌려줍니다.

    pos: {"entry","qty","stop","first_target","first_done","peak","atr","days"}
    today_bar: 오늘의 일봉(장중이면 현재가가 close)
    반환: {"action": "hold"|"sell_all"|"sell_part", "qty": n, "why": str, "stop": new_stop}
    """
    p = params or PARAMS
    entry, qty = pos["entry"], pos["qty"]
    stop = pos["stop"]
    peak = max(pos.get("peak", entry), today_bar["high"])
    price = today_bar["close"]

    new_stop = stop
    if pos.get("first_done"):
        trail = peak - p["trail_atr_mult"] * (pos.get("atr") or entry * 0.03)
        new_stop = max(stop, trail)

    if today_bar["low"] <= new_stop:
        return {"action": "sell_all", "qty": qty, "why": "손절/트레일 %.0f원" % new_stop,
                "stop": new_stop}
    if not pos.get("first_done") and today_bar["high"] >= pos["first_target"]:
        # 2주 이하로는 절반 분할이 의미가 없으므로 1차 목표에서 전량 청산
        if qty < 3:
            return {"action": "sell_all", "qty": qty,
                    "why": "1차 목표 %.0f원(수량 적어 전량)" % pos["first_target"],
                    "stop": new_stop}
        part = max(1, int(qty * p["first_target_ratio"]))
        return {"action": "sell_part", "qty": part,
                "why": "1차 목표 %.0f원" % pos["first_target"], "stop": new_stop}
    if pos.get("days", 0) >= p["max_hold_days"]:
        return {"action": "sell_all", "qty": qty, "why": "보유 %d일 초과" % pos["days"],
                "stop": new_stop}
    return {"action": "hold", "qty": 0, "why": "", "stop": new_stop, "peak": peak,
            "price": price}


# ---------------- 자가 점검 ----------------
def selftest():
    print("[1] 지수 체제")
    regs = market_regimes()
    for name, r in regs.items():
        print("   %s: %s (종가 %.2f, 20일선 %.2f, %+.2f%%) - %s"
              % (name, r["state"], r["close"], r["ma20"], r["chg_pct"], r["why"]))
    print("[2] 유니버스·신호 (샘플 12종목)")
    samples = ["005930", "000660", "005380", "035420", "035720", "034020",
               "000270", "066570", "010120", "053800", "042700", "267260"]
    hits = 0
    for code in samples:
        try:
            bars = fetch_daily(code)
        except Exception as e:  # noqa: BLE001
            print("   %s 조회 실패: %s" % (code, e))
            continue
        ok, why = universe_ok(bars)
        s3 = signal_t3(bars) if ok else None
        s1 = signal_t1(bars) if ok else None
        print("   %s %s 종가 %.0f | 필터 %s | T3 %s | T1 %s"
              % (code, bars[-1]["date"], bars[-1]["close"], why,
                 "O" if s3 else "-", "O" if s1 else "-"))
        if s3:
            hits += 1
            plan = exit_plan(s3["price"], s3["atr"])
            qty, info = position_size(s3["price"], s3["atr"], 1_500_000)
            print("        → 손절 %.0f원(%s%%), 1차목표 %.0f원, 수량 %d주(%s)"
                  % (plan["stop"], plan["stop_pct"], plan["first_target"], qty, info))
    print("[3] 오늘 T3 후보: %d건 / 지수 체제: KOSPI %s, KOSDAQ %s"
          % (hits, regs["KOSPI"]["state"], regs["KOSDAQ"]["state"]))
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    print(__doc__)
