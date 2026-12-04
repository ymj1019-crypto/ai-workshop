#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""기존 T1/T2/T3 로직과 개선안을 같은 데이터·같은 비용으로 비교하는 백테스트.

가정
- 데이터: 네이버 일봉(비공식) + KOSPI 일봉. 2021-09 ~ 2026-12 (약 5.2년)
- 신호: auto_trader.py 의 analyze() 조건을 그대로 옮김(일봉 종가 기준)
- 진입: 신호 발생일 다음 거래일 시가
- 청산: 일중 고가/저가로 판정. 같은 날 익절·손절이 모두 닿으면 손절 먼저(보수적)
- 비용: 매수 수수료 0.015% + 매도 수수료 0.015% + 증권거래세 0.20%(2026년 개정)
        + 슬리피지 편도 0.05% => 왕복 약 0.33%
"""
import ast
import datetime
import json
import os
import time
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(BASE, "bars")
os.makedirs(CACHE, exist_ok=True)

NAVER = ("https://api.finance.naver.com/siseJson.naver"
         "?symbol={code}&requestType=1&startTime={start}&endTime={end}&timeframe=day")

ORIGINAL10 = ["005930", "000660", "005380", "035420", "035720",
              "012450", "329180", "034020", "003230", "196170"]

UNIVERSE = [
    ("005930", "삼성전자"), ("000660", "SK하이닉스"), ("005380", "현대차"),
    ("035420", "NAVER"), ("035720", "카카오"), ("012450", "한화에어로스페이스"),
    ("329180", "HD현대중공업"), ("034020", "두산에너빌리티"), ("003230", "삼양식품"),
    ("196170", "알테오젠"),
    ("066570", "LG전자"), ("000270", "기아"), ("005490", "POSCO홀딩스"),
    ("068270", "셀트리온"), ("006400", "삼성SDI"), ("051910", "LG화학"),
    ("259960", "크래프톤"), ("352820", "하이브"), ("247540", "에코프로비엠"),
    ("058470", "리노공업"), ("039030", "이오테크닉스"), ("240810", "원익IPS"),
    ("005290", "동진쎄미켐"), ("222800", "심텍"), ("140860", "파크시스템스"),
    ("214150", "클래시스"), ("145020", "휴젤"), ("237690", "에스티팜"),
    ("014620", "성광벤드"), ("023160", "태광"), ("052690", "한전기술"),
    ("010120", "LS ELECTRIC"), ("042700", "한미반도체"), ("267260", "HD현대일렉트릭"),
    ("053800", "안랩"), ("356680", "엑스게이트"), ("011200", "HMM"),
    ("086790", "하나금융지주"), ("105560", "KB금융"), ("055550", "신한지주"),
    ("316140", "우리금융지주"), ("012330", "현대모비스"), ("011070", "LG이노텍"),
    ("009150", "삼성전기"), ("018260", "삼성에스디에스"), ("036460", "한국가스공사"),
    ("015760", "한국전력"), ("032830", "삼성생명"), ("017670", "SK텔레콤"),
    ("030200", "KT"),
]
NAME = dict(UNIVERSE)

BUY_FEE, SELL_FEE, TAX, SLIP = 0.00015, 0.00015, 0.0020, 0.0005


def fetch_daily(code, days=1900, timeout=20):
    path = os.path.join(CACHE, code + ".json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    end = datetime.date.today()
    start = end - datetime.timedelta(days=days)
    url = NAVER.format(code=code, start=start.strftime("%Y%m%d"), end=end.strftime("%Y%m%d"))
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0",
                                               "Referer": "https://finance.naver.com/"})
    last = None
    for attempt in range(3):
        try:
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
            if len(bars) < 250:
                raise ValueError("too few bars %d" % len(bars))
            with open(path, "w", encoding="utf-8") as f:
                json.dump(bars, f)
            time.sleep(0.15)
            return bars
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.0 + attempt)
    raise RuntimeError("%s: %s" % (code, last))


# ---------------------------------------------------------------- 지표
def sma(v, n):
    return sum(v[-n:]) / float(n) if len(v) >= n else None


def rsi_series(closes, period=14):
    out = [None] * len(closes)
    if len(closes) < period + 1:
        return out
    gains, losses = [], []
    for i in range(1, len(closes)):
        ch = closes[i] - closes[i - 1]
        gains.append(max(ch, 0.0))
        losses.append(max(-ch, 0.0))
    ag, al = sum(gains[:period]) / period, sum(losses[:period]) / period

    def val(g, l):
        return 100.0 if l == 0 else 100.0 - 100.0 / (1.0 + g / l)

    out[period] = val(ag, al)
    for i in range(period, len(gains)):
        ag = (ag * (period - 1) + gains[i]) / period
        al = (al * (period - 1) + losses[i]) / period
        out[i + 1] = val(ag, al)
    return out


def atr_series(bars, period=14):
    trs = [0.0]
    for i in range(1, len(bars)):
        h, l, pc = bars[i]["high"], bars[i]["low"], bars[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    out = [None] * len(bars)
    if len(trs) <= period:
        return out
    a = sum(trs[1:period + 1]) / period
    out[period] = a
    for i in range(period + 1, len(bars)):
        a = (a * (period - 1) + trs[i]) / period
        out[i] = a
    return out


def prepare(bars):
    closes = [b["close"] for b in bars]
    highs = [b["high"] for b in bars]
    vols = [b["volume"] for b in bars]
    rsis = rsi_series(closes)
    atrs = atr_series(bars)
    rows = []
    for i in range(len(bars)):
        if i < 61:
            rows.append(None)
            continue
        rows.append({
            "i": i, "date": bars[i]["date"],
            "open": bars[i]["open"], "high": bars[i]["high"],
            "low": bars[i]["low"], "close": closes[i],
            "ma5": sma(closes[:i + 1], 5), "ma20": sma(closes[:i + 1], 20),
            "ma60": sma(closes[:i + 1], 60), "ma20p5": sma(closes[:i - 4], 20),
            "high20": max(highs[i - 20:i]),
            "vol_ratio": (vols[i] / sma(vols[:i], 20)) if sma(vols[:i], 20) else 0.0,
            "rsi": rsis[i], "rsi_prev": rsis[i - 1],
            "rsi_min5": min([v for v in rsis[i - 5:i] if v is not None] or [None]),
            "atr": atrs[i], "atr_pct": (atrs[i] / closes[i] * 100.0) if atrs[i] else None,
            "turnover": closes[i] * vols[i],
            "prev_close": closes[i - 1],
        })
    return rows


def signals_at(r):
    """auto_trader.py 의 T1/T2/T3 그대로."""
    out = []
    if r["rsi"] is None or r["rsi_prev"] is None:
        return out
    if r["close"] > r["high20"] and r["vol_ratio"] >= 1.5 and r["rsi"] <= 85:
        out.append(("T3_돌파", 3.0))
    if (r["ma5"] and r["ma20"] and r["ma60"] and r["ma5"] > r["ma20"] > r["ma60"]
            and r["ma20p5"] and r["ma20"] > r["ma20p5"] and r["close"] >= r["ma20"]
            and 45 <= r["rsi"] <= 72):
        out.append(("T2_트렌드", 2.0))
    if (r["ma60"] and r["rsi_min5"] is not None and r["close"] > r["ma60"]
            and r["rsi_min5"] <= 35 and r["rsi"] > r["rsi_prev"]
            and 30 <= r["rsi"] < 50 and r["close"] > r["prev_close"]):
        out.append(("T1_반등", 1.0))
    return out


def build_regime(index_bars):
    closes = [b["close"] for b in index_bars]
    out = {}
    for i, b in enumerate(index_bars):
        if i < 20:
            continue
        out[b["date"]] = {
            "close": b["close"],
            "ma20": sum(closes[i - 19:i + 1]) / 20.0,
            "chg": (closes[i] / closes[i - 1] - 1.0) * 100.0 if i else 0.0,
            "above20": b["close"] > sum(closes[i - 19:i + 1]) / 20.0,
        }
    return out


# ---------------------------------------------------------------- 신호 단위 연구
def signal_study(universe):
    """포트폴리오 제약 없이, 신호 1건씩 '다음날 시가 진입'해서 결과를 모은다."""
    out = {}
    for code, rows in universe.items():
        dates = [r["date"] if r else None for r in rows]
        for k, r in enumerate(rows):
            if not r:
                continue
            for sig, score in signals_at(r):
                if k + 1 >= len(rows) or rows[k + 1] is None:
                    continue
                nxt = rows[k + 1]
                entry = nxt["open"]
                if entry <= 0:
                    continue
                rec = out.setdefault(sig, {
                    "n": 0, "tp20": 0, "sl7": 0, "open60": 0, "days": [],
                    "ret20_tp": [], "mae": [], "price": [], "turnover": []})
                rec["n"] += 1
                rec["price"].append(r["close"])
                rec["turnover"].append(r["turnover"])
                sl_p = entry * 0.93
                tp_p = entry * 1.20
                hit = None
                mae = 0.0
                for j in range(k + 1, min(k + 61, len(rows))):
                    b = rows[j]
                    if not b:
                        break
                    mae = min(mae, (b["low"] / entry - 1.0) * 100.0)
                    if b["open"] <= sl_p:
                        hit = ("sl7", j - k, b["open"])
                        break
                    if b["low"] <= sl_p:
                        hit = ("sl7", j - k, sl_p)
                        break
                    if b["open"] >= tp_p:
                        hit = ("tp20", j - k, b["open"])
                        break
                    if b["high"] >= tp_p:
                        hit = ("tp20", j - k, tp_p)
                        break
                if hit is None:
                    rec["open60"] += 1
                else:
                    rec[hit[0]] += 1
                    rec["days"].append(hit[1])
                    gross = hit[2] / entry - 1.0
                    net = gross - (BUY_FEE + SELL_FEE + TAX + 2 * SLIP)
                    rec["ret20_tp"].append(net * 100.0)
                rec["mae"].append(mae)
    summary = {}
    for sig, rec in out.items():
        n = rec["n"]
        avg_net = (sum(rec["ret20_tp"]) / len(rec["ret20_tp"])) if rec["ret20_tp"] else 0.0
        summary[sig] = {
            "signals": n,
            "tp20_rate": round(rec["tp20"] / n * 100, 1),
            "sl7_rate": round(rec["sl7"] / n * 100, 1),
            "open_after_60d_rate": round(rec["open60"] / n * 100, 1),
            "median_days_to_exit": sorted(rec["days"])[len(rec["days"]) // 2] if rec["days"] else None,
            "avg_net_on_closed": round(avg_net, 2),
            "avg_mae_pct": round(sum(rec["mae"]) / n, 2),
            "median_price": sorted(rec["price"])[len(rec["price"]) // 2],
            "share_price_over_150k": round(sum(1 for p in rec["price"] if p > 150_000) / n * 100, 1),
            "share_price_over_300k_unbuyable": round(sum(1 for p in rec["price"] if p > 300_000) / n * 100, 1),
            "median_turnover_eok": round(sorted(rec["turnover"])[n // 2] / 1e8, 0),
        }
    return summary




# ---------------------------------------------------------------- 신호 x 조건 교차 연구
def signal_study2(universe, regime):
    """신호 1건 = 진입 1건. 고정 +20%/-7%, 60거래일 시간청산, 비용 반영.
    시장체제(코스피 20일선 위/아래) x 가격대 x 신호별로 기대값을 나눠 본다."""
    buckets = {}

    def put(key, net, win):
        b = buckets.setdefault(key, {"n": 0, "sum": 0.0, "wins": 0, "days": []})
        b["n"] += 1
        b["sum"] += net
        if net > 0:
            b["wins"] += 1

    for code, rows in universe.items():
        for k, r in enumerate(rows):
            if not r or k + 1 >= len(rows) or rows[k + 1] is None:
                continue
            for sig, _ in signals_at(r):
                entry = rows[k + 1]["open"]
                if entry <= 0:
                    continue
                tp, sl = entry * 1.20, entry * 0.93
                exit_px, days = None, 0
                for j in range(k + 1, min(k + 61, len(rows))):
                    b = rows[j]
                    if not b:
                        break
                    days = j - k
                    if b["open"] <= sl:
                        exit_px = b["open"]; break
                    if b["low"] <= sl:
                        exit_px = sl; break
                    if b["open"] >= tp:
                        exit_px = b["open"]; break
                    if b["high"] >= tp:
                        exit_px = tp; break
                if exit_px is None:
                    last = rows[min(k + 60, len(rows) - 1)]
                    exit_px = last["close"]
                net = (exit_px / entry - 1.0) * 100.0 - (BUY_FEE + SELL_FEE + TAX + 2 * SLIP) * 100.0
                reg = regime.get(r["date"])
                above = "위" if (reg and reg["above20"]) else "아래"
                price_b = "15만이하" if r["close"] <= 150_000 else ("15만~30만" if r["close"] <= 300_000 else "30만초과")
                put((sig, "전체"), net, net > 0)
                put((sig, "지수20일선" + above), net, net > 0)
                put((sig, price_b), net, net > 0)
                put((sig + "/지수" + above, price_b), net, net > 0)
    out = {}
    for key, b in buckets.items():
        label = " | ".join(key) if isinstance(key, tuple) else key
        out[label] = {"n": b["n"], "win_rate": round(b["wins"] / b["n"] * 100, 1),
                      "expectancy_pct": round(b["sum"] / b["n"], 2)}
    return out

# ---------------------------------------------------------------- 포트폴리오 시뮬레이션
def simulate(universe, regime, cfg):
    capital = cfg["capital"]
    cash = capital
    max_order = cfg["max_order"]
    max_daily = cfg["max_daily"]
    max_pos = cfg.get("max_pos", 6)
    price_cap = cfg.get("price_cap")
    min_turnover = cfg.get("min_turnover", 0)
    use_regime = cfg.get("use_regime", False)
    daily_stop = cfg.get("daily_loss_stop")   # % (None이면 없음)
    tp_pct, sl_pct = cfg.get("tp_pct"), cfg.get("sl_pct")
    atr_sl, atr_sl_cap = cfg.get("atr_sl"), cfg.get("atr_sl_cap")
    scale_out = cfg.get("scale_out")
    trail_atr = cfg.get("trail_atr")
    max_hold = cfg.get("max_hold")
    sig_filter = cfg.get("signal_filter")
    limit_codes = cfg.get("only_codes")

    dates = sorted({r["date"] for rows in universe.values() for r in rows if r})
    by_date = {code: {r["date"]: r for r in rows if r} for code, rows in universe.items()}

    positions, trades, eq_curve = [], [], []
    last_equity = capital

    def sell_part(p, qty, px):
        nonlocal cash
        qty = min(qty, p["qty"])
        proceeds = qty * px * (1 - SELL_FEE - TAX - SLIP)
        cash += proceeds
        p["proceeds"] += proceeds
        p["qty"] -= qty
        return qty

    def close(p, date, why):
        net = (p["proceeds"] / p["cost"] - 1.0) * 100.0
        trades.append({"code": p["code"], "name": p["name"], "signal": p["signal"],
                       "entry_date": p["entry_date"], "exit_date": date,
                       "entry": p["entry"], "net_pct": net, "why": why,
                       "days": p["days"]})

    for di, date in enumerate(dates):
        # ---- 1) 청산
        keep = []
        for p in positions:
            b = by_date[p["code"]].get(date)
            if b is None:
                keep.append(p)
                continue
            p["days"] += 1
            exit_px, why = None, None
            if b["open"] <= p["sl"]:
                exit_px, why = b["open"], "gap_sl"
            elif p["tp"] and b["open"] >= p["tp"]:
                exit_px, why = b["open"], "gap_tp"
            elif b["low"] <= p["sl"]:
                exit_px, why = p["sl"], "sl"
            elif p["tp"] and b["high"] >= p["tp"]:
                exit_px, why = p["tp"], "tp"
            else:
                # 분할 익절
                while p["scale"]:
                    lvl, portion = p["scale"][0]
                    trig = p["entry"] * (1 + lvl * p["r_pct"])
                    if b["high"] < trig:
                        break
                    sell_part(p, int(round(p["qty0"] * portion)), trig)
                    p["scale"].pop(0)
                p["peak"] = max(p["peak"], b["high"])
                if trail_atr and not p["scale"]:
                    p["sl"] = max(p["sl"], p["peak"] - trail_atr * (p["atr"] or 0))
                if p["qty"] <= 0:
                    close(p, date, "scale_done")
                    continue
                if max_hold and p["days"] >= max_hold:
                    exit_px, why = b["close"], "time"
            if exit_px:
                sell_part(p, p["qty"], exit_px)
                close(p, date, why)
                continue
            keep.append(p)
        positions = keep

        equity = cash + sum(p["qty"] * by_date[p["code"]].get(date, {}).get("close", p["entry"])
                            for p in positions)
        eq_curve.append((date, equity))
        daily_ret = (equity / last_equity - 1.0) * 100.0 if last_equity else 0.0
        last_equity = equity

        # ---- 2) 진입
        if di + 1 >= len(dates):
            continue
        if daily_stop and daily_ret <= -daily_stop:
            continue
        if use_regime:
            reg = regime.get(date)
            if reg is None or not reg["above20"] or reg["chg"] <= -1.5:
                continue
        if len(positions) >= max_pos or cash < 50_000:
            continue
        nxt_date = dates[di + 1]
        cands = []
        for code, rows in by_date.items():
            if limit_codes and code not in limit_codes:
                continue
            r = rows.get(date)
            if not r:
                continue
            sigs = signals_at(r)
            if not sigs:
                continue
            if price_cap and r["close"] > price_cap:
                continue
            if min_turnover and r["turnover"] < min_turnover:
                continue
            best = max(sigs, key=lambda s: s[1])
            if sig_filter and best[0] not in sig_filter:
                continue
            cands.append((code, r, best))
        cands.sort(key=lambda c: (-c[2][1], -(c[1]["vol_ratio"] or 0)))
        taken = 0
        for code, r, best in cands:
            if taken >= max_daily:
                break
            if any(p["code"] == code for p in positions):
                continue
            nb = by_date[code].get(nxt_date)
            if not nb:
                continue
            entry = nb["open"]
            if entry <= 0:
                continue
            budget = min(max_order, cash)
            if atr_sl and r["atr"]:
                r_pct = atr_sl * r["atr"] / entry
                if atr_sl_cap:
                    r_pct = min(r_pct, atr_sl_cap / 100.0)
            else:
                r_pct = abs(sl_pct) / 100.0
            if cfg.get("risk_sizing"):
                r_min = cfg.get("stop_pct_min", 4.0) / 100.0
                r_pct = max(r_pct, r_min)
                equity_now = cash + sum(pp["qty"] * by_date[pp["code"]].get(date, {}).get("close", pp["entry"])
                                        for pp in positions)
                risk_amt = equity_now * cfg["risk_sizing"] / 100.0
                qty_risk = int(risk_amt / (entry * r_pct))
                qty = max(0, min(qty_risk, int(budget // (entry * (1 + BUY_FEE + SLIP)))))
            else:
                qty = int(budget // (entry * (1 + BUY_FEE + SLIP)))
            if qty <= 0:
                continue
            cost = qty * entry * (1 + BUY_FEE + SLIP)
            cash -= cost
            positions.append({
                "code": code, "name": NAME.get(code, code), "signal": best[0],
                "entry_date": nxt_date, "entry": entry, "qty0": qty, "qty": qty,
                "cost": cost, "proceeds": 0.0, "days": 0, "peak": entry,
                "sl": entry * (1 - r_pct), "r_pct": r_pct,
                "tp": entry * (1 + tp_pct / 100.0) if tp_pct else None,
                "scale": list(scale_out) if scale_out else [],
                "atr": r["atr"],
            })
            taken += 1

    for p in positions:
        rows = by_date[p["code"]]
        last_b = rows[max(rows)]
        sell_part(p, p["qty"], last_b["close"])
        close(p, last_b["date"], "open_at_end")
    eq_curve.append((dates[-1], cash))
    return trades, eq_curve, capital


def stats(trades, eq_curve, capital):
    if not trades:
        return {"trades": 0}
    pnls = [t["net_pct"] for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gw, gl = sum(wins), -sum(losses)
    peak, mdd = capital, 0.0
    for _, eq in eq_curve:
        peak = max(peak, eq)
        mdd = max(mdd, (peak - eq) / peak * 100.0)
    by_sig = {}
    for t in trades:
        by_sig.setdefault(t["signal"], []).append(t["net_pct"])
    yearly = {}
    prev_eq = capital
    last_year = None
    for d, eq in eq_curve:
        y = d[:4]
        if y != last_year:
            if last_year:
                yearly[last_year] = round((prev_eq / year_start - 1) * 100, 1)
            year_start = prev_eq
            last_year = y
        prev_eq = eq
    if last_year:
        yearly[last_year] = round((prev_eq / year_start - 1) * 100, 1)
    years = len(yearly)
    return {
        "trades": len(trades),
        "per_year": round(len(trades) / max(1, years), 1),
        "win_rate": round(len(wins) / len(trades) * 100, 1),
        "avg_net_pct": round(sum(pnls) / len(pnls), 2),
        "avg_win": round(sum(wins) / len(wins), 2) if wins else 0.0,
        "avg_loss": round(sum(losses) / len(losses), 2) if losses else 0.0,
        "pf": round(gw / gl, 2) if gl > 0 else None,
        "final_equity": int(eq_curve[-1][1]),
        "return_pct": round((eq_curve[-1][1] / capital - 1) * 100, 1),
        "mdd_pct": round(mdd, 1),
        "avg_hold_days": round(sum(t["days"] for t in trades) / len(trades), 1),
        "by_signal": {k: {"n": len(v), "avg": round(sum(v) / len(v), 2)} for k, v in by_sig.items()},
        "yearly_pct": yearly,
    }


def main():
    universe = {code: prepare(fetch_daily(code)) for code, _ in UNIVERSE}
    kospi = fetch_daily("KOSPI")
    kosdaq = fetch_daily("KOSDAQ")
    regime = build_regime(kospi)
    regime_kd = build_regime(kosdaq)

    study = signal_study(universe)
    study2 = signal_study2(universe, regime)

    base = dict(capital=1_500_000, max_order=300_000, max_daily=2)
    configs = {
        "V0_기존로직(10종목,20%익절/-7%손절)": dict(base, tp_pct=20.0, sl_pct=-7.0, only_codes=set(ORIGINAL10)),
        "V0b_기존로직(넓은 50종목)": dict(base, tp_pct=20.0, sl_pct=-7.0),
        "V1_+시장체제필터": dict(base, tp_pct=20.0, sl_pct=-7.0, use_regime=True),
        "V2_+가격15만/거래대금50억": dict(base, tp_pct=20.0, sl_pct=-7.0, use_regime=True,
                                     price_cap=150_000, min_turnover=5e9),
        "V3_+ATR손절·분할익절·트레일·시간청산": dict(base, use_regime=True, price_cap=150_000,
                                            min_turnover=5e9, atr_sl=1.5, atr_sl_cap=8.0,
                                            scale_out=[(1.0, 0.5)], trail_atr=2.0, max_hold=20),
        "V4_+T3/T1만(추세돌파·눌림목)": dict(base, use_regime=True, price_cap=150_000,
                                         min_turnover=5e9, atr_sl=1.5, atr_sl_cap=8.0,
                                         scale_out=[(1.0, 0.5)], trail_atr=2.0, max_hold=20,
                                         signal_filter={"T3_돌파", "T1_반등"}),
        "V5_V4+일일손실-1.5%중단": dict(base, use_regime=True, price_cap=150_000,
                                    min_turnover=5e9, atr_sl=1.5, atr_sl_cap=8.0,
                                    scale_out=[(1.0, 0.5)], trail_atr=2.0, max_hold=20,
                                    signal_filter={"T3_돌파", "T1_반등"},
                                    daily_loss_stop=1.5),
    }
    configs["V6_2ATR손절+1.5R절반+3ATR트레일+30일"] = dict(
        base, use_regime=True, price_cap=150_000, min_turnover=5e9,
        atr_sl=2.0, atr_sl_cap=10.0, scale_out=[(1.5, 0.5)], trail_atr=3.0, max_hold=30,
        signal_filter={"T3_돌파"}, daily_loss_stop=1.5)
    configs["V7_T3만+고정20/7(최소변경)"] = dict(
        base, tp_pct=20.0, sl_pct=-7.0, use_regime=True, price_cap=150_000,
        min_turnover=5e9, signal_filter={"T3_돌파"}, max_hold=40)
    configs["V8_V7+분할익절(1R절반)+4ATR트레일"] = dict(
        base, tp_pct=20.0, sl_pct=-7.0, use_regime=True, price_cap=150_000,
        min_turnover=5e9, signal_filter={"T3_돌파"}, max_hold=40,
        scale_out=[(1.0, 0.5)], trail_atr=4.0, daily_loss_stop=1.5)
    configs["V9_체제필터없는 T3만"] = dict(
        base, tp_pct=20.0, sl_pct=-7.0, price_cap=150_000, min_turnover=5e9,
        signal_filter={"T3_돌파"}, max_hold=40)

    configs["V8a_제안+리스크1.0%"] = dict(
        base, use_regime=True, price_cap=150_000, min_turnover=5e9,
        signal_filter={"T3_돌파"}, max_hold=40, scale_out=[(1.0, 0.5)],
        trail_atr=4.0, daily_loss_stop=1.5, tp_pct=20.0, sl_pct=-7.0,
        risk_sizing=1.0, stop_pct_min=4.0)
    configs["V8b_제안+리스크0.7%"] = dict(
        base, use_regime=True, price_cap=150_000, min_turnover=5e9,
        signal_filter={"T3_돌파"}, max_hold=40, scale_out=[(1.0, 0.5)],
        trail_atr=4.0, daily_loss_stop=1.5, tp_pct=20.0, sl_pct=-7.0,
        risk_sizing=0.7, stop_pct_min=4.0)

    results = {}
    for name, cfg in configs.items():
        trades, eq, cap = simulate(universe, regime, cfg)
        results[name] = stats(trades, eq, cap)

    out = {"period": {"start": min(r["date"] for rows in universe.values() for r in rows if r),
                      "end": max(r["date"] for rows in universe.values() for r in rows if r)},
           "universe_size": len(universe), "signal_study": study,
           "signal_study2": study2, "portfolio": results}
    with open(os.path.join(BASE, "results.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
