# kis-trader 업그레이드 패키지 (v2)

`work/oi-trading-logic-upgrade-2026-12-04.md` 설계서의 부속 코드입니다.
집 PC(`C:\kis-trader-pc-2`)에 그대로 복사해 쓸 수 있게 표준 라이브러리만 씁니다.

| 파일 | 역할 |
|---|---|
| `strategy_v2.py` | 계산만 하는 모듈 — 시장 체제, 유니버스 필터, T3/T1 신호, 포지션 사이징, 청산 계획. **주문을 내지 않습니다.** |
| `test_strategy_v2.py` | 위 모듈의 단위 테스트(가짜 데이터, 네트워크 불필요) |
| `backtest_v2.py` | 기존 로직 vs 개선안 13개 비교 백테스트(네이버 일봉 50종목, 2021-12~2026-12) |
| `backtest_results.json` | 백테스트 결과 원자료(재현 시 `bars/` 자동 생성) |

## 바로 확인하기

```
python strategy_v2.py --selftest     # 오늘 지수 체제 + 샘플 종목 필터/신호 (네이버 접속 필요)
python test_strategy_v2.py           # 계산 로직 검증 (네트워크 불필요)
python backtest_v2.py                # 백테스트 (약 1분, bars/ 에 캐시)
```

2026-12-04 실행 결과: 코스피 5,241.55(-5.01%) → `caution`(신규 매수 중단), 코스닥 `caution`.
50종목 중 가격·거래대금 필터 통과 21개, T3 후보 0건.

백테스트 주요 결과(1회 30만 원 고정):

| 안 | 승률 | 건당 기대값 | 5년 수익률 | 최대낙폭 |
|---|---|---|---|---|
| V0 기존 로직(10종목) | 31.3% | +1.16% | +34.8% | 33.4% |
| V8 제안(리스크 1.0%) | 51.1% | +1.50% | +79.5% | 10.0% |

## 1단계: auto_trader.py 에 붙이는 방법 (최소 변경)

### (1) 파일 복사
`strategy_v2.py` 를 `C:\kis-trader-pc-2\` 에 복사합니다.

### (2) 확정 봉 사용 — `analyze()` 호출 직전

```python
# auto_trader.py  scan_market() 안
bars = fetch_daily(code)
today = datetime.date.today().strftime("%Y%m%d")
if bars and bars[-1]["date"].replace("-", "") == today:
    bars = bars[:-1]          # 오늘 장중 봉은 버리고 '확정된 어제 봉'까지로 판단
a = analyze(code, name, bars)
```

### (3) 시장 체제 확인 — `run_once()` 신규 진입 직전

```python
import strategy_v2 as sv2

regime = sv2.market_regime(sv2.fetch_daily("KOSPI"))
log.info("시장 체제: %s (코스피 %.2f, 20일선 %.2f, %+.2f%%)" % (
    regime["state"], regime["close"], regime["ma20"], regime["chg_pct"]))
state["regime"] = {"date": today_str(), **{k: regime[k] for k in ("state", "close", "ma20", "chg_pct")}}

if regime["state"] != "normal":
    log.info("체제가 %s라 오늘은 신규 매수를 하지 않습니다." % regime["state"])
    entries = []
```

### (4) 유니버스 필터 — 매수 후보 루프

```python
ok, why = sv2.universe_ok(fetch_daily(code))
if not ok:
    log.info("%s(%s): 유니버스 제외 - %s" % (name, code, why))
    continue
```

### (5) T2 진입 금지 — `analyze()` 안

```python
ENABLE_T2 = str(os.environ.get("ENABLE_T2", "false")).lower() in ("true", "1", "yes")
...
if ENABLE_T2 and (T2 조건):
    result["signals"].append({...})
```

### (6) 매수 주문이 체결되게 — `place_order` 호출부

```python
# 기존: 지정가('00')에 현재가 그대로 → 호가 위로 안 올라가면 미체결
if cfg["order_type"] == "00" and side == "buy":
    price = kis_client.round_to_tick(price * 1.002)   # 현재가 +0.2% (호가 2~3칸 위)
# 3분 내 미체결이면 취소 후 1회 재주문하는 로직을 추가 (2단계)
```

## 2단계: 청산·리스크 (설계서 §6)

`strategy_v2.py` 의 `position_size()`, `exit_plan()`, `decide_exit()` 를 그대로 씁니다.

```python
# 진입 시
qty, info = sv2.position_size(price, atr_value, equity=total_eval)
plan = sv2.exit_plan(price, atr_value)
state["positions"][code] = {
    "name": name, "qty": qty, "entry_qty": qty, "entry_price": price,
    "stop": plan["stop"], "first_target": plan["first_target"], "first_done": False,
    "peak": price, "r_pct": plan["stop_pct"], "atr": atr_value, "days": 0,
    "signal": best["name"], "since": today_str(),
}

# 10분마다 보유 종목 관리 (handle_exits 대체)
for h in holdings:
    pos = state["positions"].get(h["code"])
    if not pos:
        continue
    bar = {"high": max(pos["peak"], h["cur_price"]), "low": h["cur_price"], "close": h["cur_price"]}
    d = sv2.decide_exit(pos, bar)
    pos["peak"] = max(pos["peak"], h["cur_price"])
    pos["days"] = pos.get("days", 0) + (1 if new_day else 0)
    pos["stop"] = d["stop"]
    if d["action"] == "sell_all":
        place_order(... d["qty"] ...)
    elif d["action"] == "sell_part":
        place_order(... d["qty"] ...); pos["first_done"] = True
```

주의: 위 10분 관리용 `bar` 는 근사값입니다. 장중에는 `cur_price` 만 있으므로
"오늘 고가/저가"를 state 에 누적해 쓰고, 손절·목표 판정은 `cur_price` 로 하는 편이 정확합니다.

## 손대지 말아야 할 것

- `DRY_RUN=true` 기본값 유지. 실주문 전환은 설계서 §5 게이트 통과 후 사용자가 직접.
- `handle_exits()` 가 "자동매매가 산 종목만 매도"하는 안전장치는 유지 (직접 산 종목 보호).
- `.env` 의 APP Key / 계좌번호는 이 폴더나 메신저에 절대 붙여넣지 않습니다.

## 백테스트 유니버스 바꾸기

`backtest_v2.py` 상단 `UNIVERSE` 목록만 고치면 됩니다. 종목코드는 6자리,
상장폐지 종목은 네이버에서 조회가 끊기므로 결과에 포함되지 않습니다(생존편향).
