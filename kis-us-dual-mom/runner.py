#!/usr/bin/env python3
"""미국장 A 65/35 실행기 — 모의투자(VTS) 기본, 실전은 2중 잠금 + 100만 원 상한.

사용 예
  # 1) 오프라인 드라이런(주문 없음). 신호·목표비중·주문계획만 계산
  python runner.py --plan --prices sample/prices_20261204.json --nav 7500

  # 2) 모의계좌에서 일봉·잔고·총자산을 실제로 조회(주문 없음)
  python runner.py --plan --fetch

  # 3) 모의 주문 전송 — DRY_RUN=false 이고 KIS_ENV=paper 일 때만
  DRY_RUN=false python runner.py --send --fetch

  # 4) 실전 주문 전송 — 2중 잠금(ALLOW_LIVE=true) + 원화 상한 통과가 필요
  DRY_RUN=false ALLOW_LIVE=true python runner.py --send --fetch

  # 5) 체결 대사
  python runner.py --reconcile 20261208

안전장치
  - 기본값은 DRY_RUN=true. --send 는 DRY_RUN=false 를 요구한다(종료코드 3).
  - KIS_ENV=live 에서 --send 는 ALLOW_LIVE=true 가 함께 켜지지 않으면
    LiveTradingBlocked 로 즉시 중단(종료코드 9). ALLOW_LIVE 는 env 로만 켜진다.
  - 실전 매수 소요(매수대금+수수료) × 환율이 원화 상한(기본·절대 1,000,000원)을 넘으면
    주문을 한 건도 보내지 않고 중단한다(종료코드 10). 매도 포함 계획 전체가 멈춘다.
  - --fetch 로 주문가능금액(psamount)을 읽었고 그 금액이 계획의 매수 소요보다 작으면,
    전송 직전에 한 건도 보내지 않고 중단한다(종료코드 11). 조회는 성공했는데 0/빈값이면
    막지 않고 경고만 남긴다(외화 $0은 통합증거금 계좌에서 정상). 이 검사는 ALLOW_LIVE·원화
    상한 **다음**에 오며 그 둘을 대체하지 않는다. 계획의 기준 자본은 여전히 --nav(또는 잔고)다.
  - 주문가능금액 조회 자체가 예외로 실패하면(네트워크·API 오류) --send 는 보내지 않고 즉시
    중단한다(종료코드 14, fail-closed). --plan 은 기존처럼 경고만 남기고 --nav 기준 미리보기를
    이어간다. 조회 대상 자체가 없는 경우(buying_power_target 이 빈 문자열)는 이 검사에서 뺀다.
  - 같은 날 두 번 전송하지 않는다(종료코드 12). state/live-send-YYYY-MM-DD.lock 이 있거나,
    오늘 주문체결내역(ccnl)에 미체결(nccs_qty>0)이 있으면 보내지 않는다. 무인 스케줄러에서
    미체결 주문을 잔고 0주로 오인해 같은 종목을 또 사는 사고를 막는다. 당일 전송 락만
    --force-resend 로 우회한다(미체결 주문 조회·확인은 다시 보낼 때도 그대로 한다).
  - 당일 락은 **전송 전에 원자적으로 점유**한다(open "x" = O_EXCL, state="sending"). 검사와
    기록 사이에 틈이 없어, 창을 두 번 띄우거나 스케줄러와 루프가 겹쳐도 한 실행만 주문을
    보낸다(다른 실행은 종료코드 12). 전송이 끝나면 같은 파일을 state="done"/"partial" 로
    갱신하고, 접수·거부 내역은 finally 에서 orders.jsonl 에 먼저 남긴다. 전송 도중 창을 닫거나
    네트워크가 끊겨도 state="sending"/"partial" 락이 남아 다음 실행을 막는다(사람이
    --reconcile 로 확인한 뒤 --force-resend).
  - 계좌 실제 보유가 --nav 와 어긋나면(전략 외 종목 보유 또는 보유 평가액 > NAV×1.05) --send
    는 주문을 한 건도 보내지 않고 중단한다(종료코드 15). --plan 은 경고만 남긴다.
  - 실전에서는 총 매도 대금도 상한(원화 상한×2 또는 NAV×1.2 중 큰 쪽)을 넘을 수 없다
    (종료코드 10). 매도는 현금을 쓰지 않지만, --nav 와 계좌가 어긋난 계획의 폭주를 막는다.
  - 전송 도중 네트워크 오류로 **결과를 확인하지 못한** 주문이 나오면 남은 주문을 보내지 않고
    멈춘다(종료코드 16). 접수 여부를 모르는 주문 위에 또 주문하지 않기 위해서다.
  - 미체결 주문 조회 자체가 실패하면(네트워크·API 오류) 확인이 안 된 상태이므로 보내지 않고
    즉시 중단한다(종료코드 13, fail-closed). '모르면 보내지 않는다' — 조회 실패를 경고로 넘기면
    미체결 주문이 있는 채로 같은 종목을 또 사는 사고가 그대로 열린다. 사람이 --reconcile 로
    확인한 뒤 명시적으로 --skip-open-order-check 를 줘야만 이 검사를 건너뛴다.
  - 검사 순서: ALLOW_LIVE(9) → DRY_RUN(3) → NAV·보유 불일치(15) → 원화 상한(10)
    → 당일 락(12) → 미체결 조회(13·12) → 주문가능 조회 실패(14) → 주문가능 부족(11)
    → 원자적 락 점유(12) → 전송(4·16).
  - 주문구분은 지정가(00) 고정, 소수점 없음, 매도 먼저 → 매수.
  - 매도 주문이 1건이라도 거부되면 남은 매수 주문은 보내지 않는다(종료코드 4).
    매도 대금을 전제로 잡힌 매수 예산이 없어진 상태라, 보내면 현금을 넘는 매수가 나간다.
  - 잔고는 NASD/NYSE/AMEX 세 거래소를 합쳐 읽는다(SGOV 같은 다른 거래소 상장 ETF 누락 방지).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path
from typing import NamedTuple

from usdm import strategy
from usdm.config import load_config
from usdm.guard import (LiveOrderLimitExceeded, buy_requirement_usd, check_live_buy_cap,
                        check_live_sell_cap, nav_holdings_mismatch)
from usdm.kis import KISClient, KISError, LiveTradingBlocked, parse_buying_power
from usdm.plan import plan_orders

ROOT = Path(__file__).resolve().parent
KST = dt.timezone(dt.timedelta(hours=9))

EXIT_DATA = 2        # 가격·NAV·신호일이 없어 계획을 못 만듬
EXIT_DRY_RUN = 3     # --send 인데 DRY_RUN=true
EXIT_SELL_FAILED = 4 # 매도 거부로 매수 중단
EXIT_LIVE_LOCK = 9   # 실전 잠금(ALLOW_LIVE 미설정/거짓)
EXIT_LIVE_CAP = 10   # 실전 매수 소요가 원화 상한 초과
EXIT_INSUFFICIENT = 11  # 주문가능금액보다 매수 소요가 큼
EXIT_DUPLICATE_SEND = 12  # 오늘 이미 전송했거나 미체결 주문이 있음
EXIT_OPEN_ORDER_CHECK_FAILED = 13  # 미체결 주문 조회 실패 — 확인 불가라 fail-closed 중단
EXIT_BUYING_POWER_CHECK_FAILED = 14  # 주문가능금액 조회 실패 — 확인 불가라 fail-closed 중단
EXIT_NAV_MISMATCH = 15  # --nav 와 계좌 실제 보유 불일치 — 계획의 분모가 틀려 매도가 폭주한다
EXIT_SEND_INCOMPLETE = 16  # 전송 중 네트워크 오류 — 일부 주문의 접수 여부 미확인


def now_kst() -> dt.datetime:
    return dt.datetime.now(KST)


def load_prices_file(path: str) -> dict[str, list[tuple[str, float]]]:
    """{"SPY": [["2026-12-04", 728.08], ...], ...} 형식."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if "tickers" in raw:
        raw = raw["tickers"]
    return {tk: sorted((str(d), float(v)) for d, v in rows) for tk, rows in raw.items()}


def fetch_prices(cfg, client: KISClient, tickers: list[str], sessions: int) -> dict:
    quote_ex = cfg.raw.get("quote_exchange", {})
    out = {}
    for tk in tickers:
        excd = quote_ex.get(tk, "NAS")
        out[tk] = client.daily(excd, tk, sessions=sessions)
    return out


def last_prices(prices: dict, fallback: dict[str, float]) -> dict[str, float]:
    out = dict(fallback)
    for tk, series in prices.items():
        if series:
            out[tk] = series[-1][1]
    return out


def print_plan(res: dict, ctx: dict) -> None:
    print(f"\n=== 신호 {ctx['signal_date']} · {ctx['as_of']} 기준 ===")
    for tk, v in ctx["m12"].items():
        print(f"  M12 {tk:5s} {v*100:8.2f}%" if v is not None else f"  M12 {tk:5s}      n/a")
    print(f"  위험자산: {ctx['risk']}  ({ctx['reason']})")
    print(f"  목표(실행 티커): {', '.join(f'{k} {v*100:.1f}%' for k, v in ctx['targets_raw'].items())}")
    print(f"  밴드 적용 후:    {', '.join(f'{k} {v*100:.1f}%' for k, v in ctx['banded'].items())}")
    print(f"  NAV ${res['nav']:,.2f} · 현금 ${res['cash_before']:,.2f}")
    if res["orders"]:
        print("  주문(매도 먼저):")
        for o in res["orders"]:
            print(f"   {o.side:4s} {o.ticker:5s} {o.qty:4d}주  지정가 ${o.limit_price:,.2f}"
                  f"  ≈${o.est_amount:,.2f}  수수료 ${o.est_fee:,.2f}  [{o.exchange}·{o.ord_dvsn}]"
                  f"  (티켓 {o.ticket})")
    else:
        print("  주문 없음(밴드 안 또는 차이 미미)")
    print(f"  예상 매도대금 ${res['sell_proceeds']:,.2f} · 매수금액 ${res['buy_spend']:,.2f}"
          f" · 비용 ${res['est_fees']:,.2f} · 주문후 현금 ${res['cash_after']:,.2f}")
    print(f"  사후 비중(체결 가정): {res['projected_weights']}")


def buying_power_target(cfg, res: dict, last: dict[str, float]) -> tuple[str, float, str]:
    """psamount 조회 대상 — 가장 큰 매수 주문, 없으면 목표 종목의 마지막 종가.

    매수가능금액은 종목·단가별로 계산되므로 '실제로 살 종목'에서 읽어야 의미가 있다.
    """
    buys = [o for o in res["orders"] if o.side == "buy"]
    if buys:
        o = max(buys, key=lambda x: x.est_amount)
        return o.ticker, float(o.limit_price), o.exchange
    for tk in sorted(last):
        px = float(last.get(tk) or 0.0)
        if px > 0:
            return tk, px, cfg.exchange_of(tk)
    return "", 0.0, ""


def buying_power_line(bp) -> str:
    """`주문가능: 외화 $0.00 / 통합 $2,498.76 → 적용 $2,498.76 (echm_af_ord_psbl_amt · 통합증거금 기준)`."""
    def usd(v):
        return "n/a" if v is None else f"${v:,.2f}"

    if bp.applied_usd > 0 and bp.source:
        tail = f"적용 ${bp.applied_usd:,.2f} ({bp.source} · {bp.basis})"
    elif bp.applied_usd > 0 and bp.basis:
        tail = f"적용 ${bp.applied_usd:,.2f} ({bp.basis})"
    else:
        tail = "적용 $0.00 (사용 가능한 금액 없음)"
    return f"주문가능: 외화 {usd(bp.foreign_usd)} / 통합 {usd(bp.integrated_usd)} → {tail}"


class BuyingPowerResult(NamedTuple):
    """주문가능금액 조회 결과 — 값과 함께 '조회했는지 / 실패했는지'를 나른다.

    bp     : 파싱된 주문가능금액(조회 성공 시). 실패·미조회면 None.
    target : 실제로 조회한 (종목, 단가, 거래소). 조회 대상이 없어 조회하지 않았으면 None.
    error  : 조회가 예외로 끝났으면 그 사유. 성공·미조회면 None.

    `bp is None` 만으로는 '조회 실패'와 '조회 대상 없음'·'전부 0/빈값'을 구별할 수 없다.
    --send 의 fail-closed(종료코드 14)는 error 로만 판단한다 — 대상이 없어 조회하지 않은
    경우와, 조회는 됐지만 0/빈값인 경우는 막지 않는다(기존 동작 유지).
    """
    bp: object | None
    target: tuple[str, float, str] | None
    error: str | None


def report_buying_power(client, cfg, res: dict, last: dict[str, float], *, out=print) -> BuyingPowerResult:
    """주문가능금액을 한 줄로 보여 주고, 계획 매수 소요가 넘으면 경고만 한다(중단 없음).

    이 값은 **표시·경고용**이다. 계획의 기준 자본(--nav/잔고)과 실전 가드
    (ALLOW_LIVE·원화 상한)는 그대로 두며, 이 값이 상한을 대체하거나 우회하지 않는다.
    조회에 실패해도 이 함수는 계획을 죽이지 않는다 — 조용히 넘어가지 않고 한 줄만 남기고,
    실패 사실은 결과(error)에 담아 --send 단계가 fail-closed(종료코드 14)로 판단하게 한다.
    """
    ticker, price, excg = buying_power_target(cfg, res, last)
    if not ticker:
        return BuyingPowerResult(None, None, None)   # 조회 대상 자체가 없음 — 검사 대상 아님
    target = (ticker, price, excg)
    try:
        output = client.psamount(ticker, price, excg)
        bp = parse_buying_power(output, price=price)
    except Exception as e:      # 조회 실패로 자동매매가 통째로 죽으면 안 된다
        out(f"  주문가능 조회 실패({ticker}): {e} — 계획은 --nav 기준으로 계속합니다."
            f" (--send 는 종료코드 {EXIT_BUYING_POWER_CHECK_FAILED} 로 중단)")
        return BuyingPowerResult(None, target, str(e))
    out("  " + buying_power_line(bp))
    need = buy_requirement_usd(res["orders"])
    if bp.applied_usd <= 0:
        out("  ⚠ 주문가능금액을 확인하지 못했습니다(외화·통합 모두 0/빈값) — 계획은 그대로 진행합니다.")
    elif need > bp.applied_usd:
        out(f"  ⚠ 계획 매수 소요 ${need:,.2f}(수수료 포함) > 주문가능 ${bp.applied_usd:,.2f}"
            f" — 주문이 거부될 수 있습니다(전송 시 종료코드 {EXIT_INSUFFICIENT}로 차단, 계획 자체는 그대로).")
    return BuyingPowerResult(bp, target, None)


def send_orders(client, orders, *, out=print, records: list[dict] | None = None) -> list[dict]:
    """매도 → 매수 순서로 전송하고 1건씩 기록한다.

    매도가 한 건이라도 거부되면 그 뒤의 매수는 보내지 않는다. 계획의 매수 예산은
    매도 정산대금을 포함해 잡히므로, 매도가 실패한 채 매수를 보내면 현금 범위를 넘는
    주문이 나가고 의도한 비중과 반대 방향의 포지션이 남는다. 매도 실패 시 남은 매수는
    'skipped' 로 기록만 하고, 사람이 --reconcile 로 매도 상태를 확인한 뒤 다시 계획한다.

    records 는 호출부가 넘긴 리스트에 **1건씩 즉시 append** 한다(반환값도 같은 리스트).
    전송 도중 예외·중단(Ctrl+C·창 닫기)이 나도 이미 접수·거부된 내역을 호출부의
    finally 가 orders.jsonl 에 남기고 락을 갱신할 수 있게 하기 위해서다(F-01).

    결과를 모르는 네트워크 실패(transport)는 '거부 1건'이 아니라 **전송 중단**이다.
    접수됐을 수도 있는 주문 위에 다음 주문을 겹쳐 보내지 않도록 즉시 멈춘다.
    """
    sent: list[dict] = [] if records is None else records
    sell_failed = False
    for o in orders:
        if o.side == "buy" and sell_failed:
            sent.append({"order": o.as_dict(), "ok": False, "skipped": True,
                         "odno": "", "msg": "매도 주문 실패로 매수 중단", "resp": {}})
            out(f"  건너뜀: {o.side} {o.ticker} {o.qty}주 @ {o.limit_price:.2f} — 앞선 매도 실패")
            continue
        try:
            body = client.order(o.side, o.ticker, o.qty, o.limit_price, o.exchange)
        except LiveTradingBlocked:
            raise
        except KISError as e:
            if getattr(e, "transport", False):
                sent.append({"order": o.as_dict(), "ok": False, "transport": True, "odno": "",
                             "msg": str(e), "resp": {}})
                out(f"  중단: {o.side} {o.ticker} {o.qty}주 — 네트워크 오류로 접수 여부를"
                    f" 확인하지 못했습니다({e}). 남은 주문은 보내지 않습니다.")
                break
            body = {"rt_cd": "1", "msg_cd": e.msg_cd, "msg1": str(e), "body": e.body}
        ok = str(body.get("rt_cd")) == "0"
        sent.append({"order": o.as_dict(), "ok": ok, "odno": (body.get("output") or {}).get("ODNO", ""),
                     "msg": body.get("msg1", ""), "resp": body})
        out(f"  {'접수' if ok else '거부'}: {o.side} {o.ticker} {o.qty}주 @ {o.limit_price:.2f}"
            f" → {sent[-1]['odno'] or sent[-1]['msg']}")
        if o.side == "sell" and not ok:
            sell_failed = True
    return sent


def signal_calendar(prices: dict, universe, fallbacks) -> list[tuple[str, float]]:
    """신호일(월말 거래일)을 셀 기준 일봉.

    신호 유니버스 첫 종목 → 방어/완충 → 남은 종목 순서로 찾는다. 기본 신호가
    SPYM/QQQM 이므로 'SPY 일봉 고정'은 쓰지 않는다(SPY 없이도 돌아가야 한다).
    월말 거래일 달력은 같은 거래소에 상장된 ETF라면 서로 같다.
    """
    for tk in [*universe, *fallbacks]:
        series = prices.get(tk)
        if series:
            return series
    for tk in sorted(prices):
        if prices[tk]:
            return prices[tk]
    return []


def send_lock_path(state_dir, day: str) -> Path:
    """당일 전송 락 파일 경로 — state/live-send-YYYY-MM-DD.lock."""
    return Path(state_dir) / f"live-send-{day}.lock"


def read_send_lock(state_dir, day: str) -> dict | None:
    """당일 전송 락을 읽는다. 없으면 None, 깨졌으면 '있음'으로 본다(보수적)."""
    p = send_lock_path(state_dir, day)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return {"at": "", "note": f"락 파일을 읽지 못했습니다: {e}"}
    return data if isinstance(data, dict) else {"at": "", "note": "락 파일 형식이 다릅니다"}


def _order_summary(orders) -> list[dict]:
    """락 파일에 남길 주문 요약 — Order 객체와 dict 를 모두 받는다."""
    if isinstance(orders, int):
        return []
    out = []
    for o in orders:
        get = (lambda k, d=None: o.get(k, d)) if isinstance(o, dict) else (lambda k, d=None: getattr(o, k, d))
        out.append({"side": get("side", ""), "ticker": get("ticker", ""),
                    "qty": get("qty", 0), "limit_price": get("limit_price", 0.0)})
    return out


def acquire_send_lock(state_dir, day: str, *, orders, force: bool = False) -> Path | None:
    """전송 **전에** 당일 락을 원자적으로 점유한다. 이겼을 때만 주문을 보낸다.

    open(..., "x") 는 O_EXCL 이라, 두 프로세스가 같은 순간에 들어와도 하나만 파일을 만든다.
    이미 파일이 있으면 FileExistsError → None(호출부는 종료코드 12). 검사와 기록 사이에
    틈이 없어 '창 두 개'나 '스케줄러 + 루프'가 겹쳐도 주문이 두 배로 나가지 않는다.

    force=True(--force-resend)는 사람이 --reconcile 로 확인한 경우다 — 기존 락을 지우고
    한 번 더 O_EXCL 로 잡는다(그마저 실패하면 다른 실행이 먼저 잡은 것이므로 None).
    """
    p = send_lock_path(state_dir, day)
    p.parent.mkdir(parents=True, exist_ok=True)
    summary = _order_summary(orders)
    payload = {
        "at": now_kst().isoformat(timespec="seconds"),
        "day": day,
        "state": "sending",
        "pid": os.getpid(),
        "orders": len(summary) if summary else (int(orders) if isinstance(orders, int) else 0),
        "order_list": summary,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    attempts = 2 if force else 1
    for i in range(attempts):
        try:
            with open(p, "x", encoding="utf-8") as f:
                f.write(text)
            return p
        except FileExistsError:
            if force and i + 1 < attempts:
                try:
                    p.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    return None
                continue
            return None
    return None


def release_send_lock(state_dir, day: str) -> bool:
    """우리가 점유한 'sending' 락을 지운다(아무 주문도 접수·미확인되지 않았을 때만).

    다른 실행이 만든 락은 건드리지 않는다 — pid 와 state 를 확인한 뒤에만 지운다.
    """
    p = send_lock_path(state_dir, day)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    if data.get("pid") != os.getpid() or data.get("state") != "sending":
        return False
    try:
        p.unlink()
        return True
    except OSError:
        return False


def _replace_with_retry(tmp: Path, p: Path, *, attempts: int = 3, delay: float = 0.05) -> None:
    """tmp → p 교체. Windows·OneDrive 동기화에서 잠김(PermissionError)이 나면 짧게 재시도한다.

    같은 저장소 계열에서 이미 겪은 문제(2b2efac)라 락 갱신에도 같은 방어를 둔다.
    """
    last: Exception | None = None
    for i in range(attempts):
        try:
            tmp.replace(p)
            return
        except PermissionError as e:      # Windows 에서 다른 프로세스가 읽는 중
            last = e
            time.sleep(delay * (i + 1))
    raise last if last is not None else OSError("락 파일 교체 실패")


def write_send_lock(state_dir, day: str, *, sent: list[dict], order_count: int,
                    state: str | None = None) -> Path:
    """당일 락 파일을 갱신한다(state=sending/done/partial).

    호출부는 (a) 접수 1건 이상이거나 (b) 결과 미확인(transport)이 있을 때만 부른다.
    그 둘 다 아니면 release_send_lock 으로 점유를 푼다 — 전부 거부된 날은 락을 남기지 않는다.
    """
    p = send_lock_path(state_dir, day)
    p.parent.mkdir(parents=True, exist_ok=True)
    ok = [s for s in sent if s.get("ok")]
    unknown = [s for s in sent if s.get("transport")]
    if state is None:
        state = "done" if (sent and len(ok) == order_count and not unknown) else "partial"
    payload = {
        "at": now_kst().isoformat(timespec="seconds"),
        "day": day,
        "state": state,
        "pid": os.getpid(),
        "orders": order_count,
        "accepted": len(ok),
        "rejected": len(sent) - len(ok),
        "unknown": len(unknown),
        "accepted_orders": [
            {"side": s["order"]["side"], "ticker": s["order"]["ticker"],
             "qty": s["order"]["qty"], "limit_price": s["order"]["limit_price"],
             "odno": s.get("odno", "")}
            for s in ok
        ],
    }
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    _replace_with_retry(tmp, p)        # 같은 볼륨 안 교체(Windows 포함)
    return p


def record_send_results(order_file: Path, sent: list[dict]) -> None:
    """접수·거부·미확인 내역을 주문 로그에 남긴다. 전송 중 예외가 나도 finally 가 부른다."""
    if not sent:
        return
    order_file.parent.mkdir(parents=True, exist_ok=True)
    with order_file.open("a", encoding="utf-8") as f:
        for s in sent:
            f.write(json.dumps({"at": now_kst().isoformat(), **s}, ensure_ascii=False) + "\n")


def finish_send_lock(state_dir, day: str, *, sent: list[dict], order_count: int) -> dict:
    """전송 후 락 상태를 done/partial 로 확정한다. 아무것도 안 남았으면 점유를 푼다."""
    ok = [s for s in sent if s.get("ok")]
    unknown = [s for s in sent if s.get("transport")]
    if ok or unknown:
        state = "done" if (len(ok) == order_count and not unknown) else "partial"
        p = write_send_lock(state_dir, day, sent=sent, order_count=order_count, state=state)
        tail = f", 미확인 {len(unknown)}건" if unknown else ""
        print(f"  당일 전송 락: {p} (state={state}, 접수 {len(ok)}건{tail})")
        return {"path": p, "state": state}
    if release_send_lock(state_dir, day):
        if sent:
            print("  모든 주문이 거부되어 당일 전송 락을 남기지 않았습니다.", file=sys.stderr)
        else:
            print("  전송 결과가 0건이라 당일 전송 락을 남기지 않았습니다.", file=sys.stderr)
    return {"path": None, "state": "none"}


def unfilled_orders(client, day: str) -> list[dict]:
    """오늘(YYYYMMDD) 주문 중 미체결(nccs_qty>0) 행.

    조회 실패는 숨기지 않고 예외로 올린다 — 호출부(`--send`)는 이를 '확인 불가'로 보아
    종료코드 13 으로 fail-closed 중단한다(경고만 남기고 보내지 않는다).
    """
    out: list[dict] = []
    for r in client.ccnl(day):
        try:
            q = int(float(r.get("nccs_qty") or 0))
        except (TypeError, ValueError):
            continue
        if q > 0:
            out.append({"odno": r.get("odno"), "ticker": r.get("pdno"),
                        "side": r.get("sll_buy_dvsn_cd_name") or r.get("sll_buy_dvsn_cd") or "",
                        "ordered": r.get("ft_ord_qty"), "unfilled": q,
                        "status": r.get("prcs_stat_name") or ""})
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="US dual-momentum A65/35 paper runner")
    p.add_argument("--config", default=str(ROOT / "config.json"))
    p.add_argument("--env", choices=["paper", "live"], default=None, help="KIS_ENV override")
    p.add_argument("--prices", default="", help="오프라인 가격 JSON")
    p.add_argument("--fetch", action="store_true", help="KIS에서 일봉·잔고 조회(모의 앱키 필요)")
    p.add_argument("--nav", type=float, default=None, help="NAV(USD) 직접 지정")
    p.add_argument("--holdings", default="", help='보유 {"SPYM": 12} JSON (오프라인용)')
    p.add_argument("--as-of", default="", help="기준일(YYYY-MM-DD). 기본: 가격 데이터 마지막 날")
    p.add_argument("--plan", action="store_true", help="계획 계산(기본 동작)")
    p.add_argument("--send", action="store_true", help="모의 주문 전송(DRY_RUN=false 필요)")
    p.add_argument("--reconcile", default="", help="주문체결내역 대사 기준일(YYYYMMDD)")
    p.add_argument("--logdir", default=str(ROOT / "logs"))
    p.add_argument("--state-dir", default=str(ROOT / "state"),
                   help="당일 전송 락 파일(state/live-send-YYYY-MM-DD.lock) 위치")
    p.add_argument("--force-resend", action="store_true",
                   help="당일 전송 락(state/live-send-YYYY-MM-DD.lock)만 건너뛴다"
                        " — 미체결 주문 조회·확인(및 조회 실패 13)은 그대로 한다")
    p.add_argument("--skip-open-order-check", action="store_true",
                   help="미체결 주문 확인(조회·미체결 유무, 조회 실패 13)까지 건너뛴다"
                        " — 사람이 --reconcile 로 확인한 뒤에만 쓰세요(위험, 당일 락은 그대로 적용)")
    args = p.parse_args(argv)

    cfg = load_config(args.config, env=args.env)
    logdir = Path(args.logdir)
    logdir.mkdir(parents=True, exist_ok=True)
    state_dir = Path(args.state_dir)
    stamp = now_kst().strftime("%Y-%m-%dT%H:%M:%S%z")

    if args.reconcile:
        return do_reconcile(cfg, args.reconcile, logdir)

    # ---- 가격 -----------------------------------------------------------
    prices: dict[str, list[tuple[str, float]]] = {}
    client = None
    if args.fetch:
        client = KISClient(cfg)
        need = sorted(set(cfg.strategy["signal_universe"]) | {cfg.strategy["defensive"],
                       cfg.raw["strategy"]["buffer"]} | {cfg.alias(t) for t in cfg.strategy["signal_universe"]}
                      | set(cfg.raw.get("quote_exchange", {})))
        prices = fetch_prices(cfg, client, need, sessions=max(300, int(cfg.strategy["lookback_sessions"]) + 30))
    if args.prices:
        prices.update(load_prices_file(args.prices))
    if not prices:
        print("가격 데이터가 없습니다. --prices FILE 또는 --fetch 를 주세요.", file=sys.stderr)
        return EXIT_DATA

    # ---- 신호 -----------------------------------------------------------
    sig = cfg.strategy
    cal = signal_calendar(prices, sig["signal_universe"], [sig["defensive"], sig["buffer"]])
    if not cal:
        print("신호 기준 일봉이 없어 신호일을 정할 수 없습니다.", file=sys.stderr)
        return EXIT_DATA
    signal_date = args.as_of or strategy.last_completed_month_end(cal, today=now_kst().date().isoformat())
    if not signal_date:
        print("완결된 월말 거래일을 찾지 못했습니다.", file=sys.stderr)
        return EXIT_DATA
    if signal_date not in {d for d, _ in cal}:
        print(f"{signal_date}는 신호 기준 일봉({sig['signal_universe'][0]})의 거래일이 아닙니다."
              " --as-of 를 거래일로 주세요.", file=sys.stderr)
        return EXIT_DATA

    pick = strategy.pick_risk(prices, signal_date,
                              risk_universe=tuple(sig["signal_universe"]),
                              defensive=sig["defensive"],
                              lookback=int(sig["lookback_sessions"]))
    if pick["risk"] is None:
        print("모멘텀 계산 불가(252거래일 이력 부족).", file=sys.stderr)
        return EXIT_DATA
    targets = strategy.target_weights(pick["risk"], float(sig["risk_ratio"]),
                                      sig["buffer"], sig["execution_alias"])
    aliased = {cfg.alias(tk): w for tk, w in targets.items()}

    # ---- 잔고·NAV --------------------------------------------------------
    holdings: dict[str, int] = {}
    if args.holdings:
        holdings = {k: int(v) for k, v in json.loads(args.holdings).items() if int(v) > 0}
    nav = args.nav or cfg.raw.get("nav_usd_override")
    if client is not None:
        if not holdings:
            holdings = client.holdings()   # NASD/NYSE/AMEX 세 거래소 합산
        if not nav:
            nav = client.nav_usd()
    if not nav:
        print("NAV를 알 수 없습니다. --nav USD 또는 KIS_NAV_USD 를 주세요.", file=sys.stderr)
        return EXIT_DATA

    last = last_prices(prices, {})
    for tk in set(holdings) | set(aliased):
        if tk not in last:
            print(f"{tk} 현재가가 없습니다(가격 파일에 마지막 종가 포함 필요).", file=sys.stderr)
            return EXIT_DATA

    # F-02. 계획의 분모(--nav)와 계좌 실제 보유가 맞는지 — 어긋나면 '목표−현재' 음수가
    # 커져 그대로 상한 밖 매도가 된다. --plan 은 경고만, --send 는 전송 전에 15로 멈춘다.
    mismatch = nav_holdings_mismatch(holdings, last, float(nav), set(aliased))

    current_w = {tk: (holdings.get(tk, 0) * last[tk]) / nav for tk in set(holdings) | set(aliased)}
    banded = strategy.apply_band(aliased, current_w, band=float(sig["band"]))

    res = plan_orders(
        banded, holdings, last, nav,
        exchange_of=cfg.exchange_of,
        fees=cfg.fees,
        cushion=float(cfg.orders["price_cushion"]),
        ticket_usd=float(cfg.orders["ticket_usd"]),
        split_tickets=bool(cfg.orders["split_tickets"]),
        min_drift_usd=float(cfg.raw.get("min_drift_usd", 0.0)),
    )

    ctx = {
        "as_of": sorted({d for s in prices.values() for d, _ in s})[-1],
        "signal_date": signal_date,
        "m12": pick["m12"],
        "risk": pick["risk"],
        "reason": pick["reason"],
        "targets_raw": aliased,
        "banded": banded,
        "current_weights": {k: round(v, 4) for k, v in current_w.items()},
    }
    print_plan(res, ctx)

    if mismatch is not None:
        stray = (", 전략 외 " + ", ".join(sorted(mismatch["stray"]))) if mismatch["stray"] else ""
        print(f"  ⚠ 계좌 보유가 --nav와 맞지 않습니다: 보유 평가 ${mismatch['held_usd']:,.2f}"
              f" / NAV ${mismatch['nav_usd']:,.2f} ({mismatch['ratio']*100:.0f}%"
              f", 허용 {100 + mismatch['tolerance']*100:.0f}%{stray})")
        if not args.send:
            print(f"  이 상태로 --send 하면 주문을 한 건도 보내지 않고 종료코드 {EXIT_NAV_MISMATCH}"
                  " 로 멈춥니다.")

    # 주문가능금액(표시·경고용). 계획·가드는 --nav 와 원화 상한 그대로다.
    # 결과에는 '조회 실패'가 함께 담겨 --send 단계가 fail-closed(14)로 판단한다.
    bp_result = None
    if client is not None:
        bp_result = report_buying_power(client, cfg, res, last)
    bp = None if bp_result is None else bp_result.bp

    # 실전이면 계획 단계에서부터 상한을 계산해 보여 준다(--send 전에 미리 알 수 있게).
    # 여기서 넘으면 --send 에서 전송 전에 차단한다(매도 포함 계획 전체).
    cap_info, cap_error = None, None
    sell_cap_info, sell_cap_error = None, None
    if cfg.env == "live" and res["orders"]:
        try:
            cap_info = check_live_buy_cap(cfg, res["orders"])
        except LiveOrderLimitExceeded as e:
            cap_error = e
            if not args.send:      # --send 면 아래 전송 단계에서 같은 예외로 차단된다
                print(f"  ⚠ 실전 상한 초과: {e}")
                print(f"  이 계획은 --send 에서 전송 전 차단됩니다(종료코드 {EXIT_LIVE_CAP}).")
        else:
            print(f"  실전 상한: 매수 소요 ${cap_info['usd']:,.2f} × {cap_info['rate']:,.2f}원/달러"
                  f" = {cap_info['krw']:,.0f}원 / 상한 {cap_info['limit_krw']:,.0f}원 — 통과"
                  f" (매수 {cap_info['buy_orders']}건 / 전체 {cap_info['orders']}건)")
        # 매도 대금도 상한을 본다 — 이번 실행이 계좌에 가하는 변화의 크기.
        try:
            sell_cap_info = check_live_sell_cap(cfg, res["orders"], nav_usd=nav)
        except LiveOrderLimitExceeded as e:
            sell_cap_error = e
            if not args.send:
                print(f"  ⚠ 실전 매도 상한 초과: {e}")
                print(f"  이 계획은 --send 에서 전송 전 차단됩니다(종료코드 {EXIT_LIVE_CAP}).")
        else:
            if sell_cap_info["sell_orders"]:
                print(f"  실전 매도 상한: 매도 대금 ${sell_cap_info['usd']:,.2f}"
                      f" / 상한 ${sell_cap_info['cap_usd']:,.2f}"
                      f"(원화×2 ${sell_cap_info['by_krw_usd']:,.2f} · NAV×1.2"
                      f" ${sell_cap_info['by_nav_usd']:,.2f}) — 통과"
                      f" (매도 {sell_cap_info['sell_orders']}건)")

    record = {
        "at": stamp, "env": cfg.env, "dry_run": cfg.dry_run, "nav": nav,
        "signal_date": signal_date, "risk": pick["risk"], "m12": pick["m12"],
        "targets": aliased, "banded": banded, "holdings": holdings, "prices": last,
        "orders": [o.as_dict() for o in res["orders"]],
        "est": {k: res[k] for k in ("sell_proceeds", "buy_spend", "est_fees", "cash_after")},
        "projected_weights": res["projected_weights"],
        "nav_mismatch": mismatch,
        "buying_power": None if bp is None else {
            "foreign_usd": bp.foreign_usd, "integrated_usd": bp.integrated_usd,
            "applied_usd": bp.applied_usd, "basis": bp.basis, "source": bp.source,
            "currency": bp.currency, "fields": bp.fields,
        },
    }
    plan_file = logdir / f"{now_kst():%Y-%m-%d}-plan.jsonl"
    with plan_file.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(f"\n계획 로그: {plan_file}")

    if not args.send:
        print("DRY_RUN: 주문을 보내지 않았습니다.")
        return 0

    # ---- 전송 -----------------------------------------------------------
    # 2중 잠금: 실전은 ALLOW_LIVE 가 함께 켜져야 한다(env 전용 스위치).
    if cfg.env == "live" and not cfg.allow_live:
        raise LiveTradingBlocked(
            "KIS_ENV=live 실전 전송은 ALLOW_LIVE=true 를 함께 켜야 합니다(2중 잠금)."
            " 모의투자는 KIS_ENV=paper 로 실행하세요.")
    if cfg.dry_run:
        print("--send 를 받았지만 DRY_RUN=true 입니다. DRY_RUN=false 로 실행해야 전송합니다.", file=sys.stderr)
        return EXIT_DRY_RUN
    # F-02. --nav 와 계좌 실제 보유의 불일치 — 계획의 분모가 틀렸으므로 매도가 폭주한다.
    # 보유가 비어 있으면(신규·--holdings 미지정) 판단할 것이 없으므로 통과.
    if mismatch is not None:
        stray = (", 전략 외 " + ", ".join(sorted(mismatch["stray"]))) if mismatch["stray"] else ""
        print(f"차단: 계좌 보유가 --nav와 맞지 않습니다(보유 평가 ${mismatch['held_usd']:,.2f}"
              f" / NAV ${mismatch['nav_usd']:,.2f}{stray})", file=sys.stderr)
        print("  목표−현재의 음수가 그대로 매도가 되어, 계좌 규모를 넘는 매도가 나갈 수 있습니다.",
              file=sys.stderr)
        print("  전용 계좌가 아니면 --nav 대신 실제 평가액을 쓰고, 전략 종목만 남긴 계좌에서 실행하세요.",
              file=sys.stderr)
        print(f"  주문을 한 건도 보내지 않았습니다. (종료코드 {EXIT_NAV_MISMATCH})", file=sys.stderr)
        return EXIT_NAV_MISMATCH

    if cfg.env == "live":
        # 100만 원 상한 — 주문을 한 건도 보내기 전에 계획 전체를 본다.
        for note in cfg.notes:
            print(f"설정 안내: {note}", file=sys.stderr)
        if cap_error is not None:
            raise cap_error
        if sell_cap_error is not None:
            raise sell_cap_error

    # ---- 전송 전 중복 방지 (ALLOW_LIVE·원화 상한을 통과한 뒤, 주문가능 검사 앞) ----
    # 무인 스케줄러가 하루에 두 번 돌거나, 미체결 주문이 잔고 0주로 보이는 상태에서 같은
    # 종목을 또 사는 사고를 막는다. 여기서는 '이미 있는 락'을 읽어 막고, 실제 점유는
    # 모든 검사를 통과한 뒤(전송 직전) acquire_send_lock 의 O_EXCL 로 원자적으로 한다.
    # 접수 1건이 없으면 finish_send_lock 이 그 점유를 풀어 락을 남기지 않는다.
    #
    # 우회 범위는 둘로 나뉜다(섞지 않는다):
    #   --force-resend          → 당일 전송 락만. 미체결 조회·확인은 그대로 한다(조회 실패는 13).
    #   --skip-open-order-check → 미체결 조회·확인만. 락은 그대로 본다(사람이 확인한 뒤 명시적으로).
    day = now_kst().strftime("%Y%m%d")
    lock_path = send_lock_path(state_dir, day)
    if args.force_resend:
        print(f"  --force-resend: 당일 전송 락만 건너뜁니다(락 {lock_path}) — 미체결 확인은 그대로 합니다.",
              file=sys.stderr)
    else:
        lock = read_send_lock(state_dir, day)
        if lock is not None:
            state = str(lock.get("state") or "")
            if state == "sending":
                print(f"차단: 오늘({day}) 전송이 진행 중이거나 중단된 기록이 있습니다 — {lock_path}"
                      f" ({lock.get('at', '시각 미상')}, 점유 pid {lock.get('pid', '?')}).",
                      file=sys.stderr)
                print("  이전 실행이 전송 도중 끝났다면 주문이 일부 살아 있을 수 있습니다."
                      " --reconcile 로 접수·체결을 확인한 뒤 --force-resend 로 다시 보내세요.",
                      file=sys.stderr)
            else:
                print(f"차단: 오늘({day}) 이미 전송한 기록이 있습니다 — {lock_path}"
                      f" ({lock.get('at', '시각 미상')}, 상태 {state or '?'}"
                      f", 접수 {lock.get('accepted', '?')}건)."
                      f" 재전송하려면 --force-resend 를 붙이세요."
                      f" (종료코드 {EXIT_DUPLICATE_SEND})", file=sys.stderr)
            return EXIT_DUPLICATE_SEND

    if args.skip_open_order_check:
        print("  --skip-open-order-check: 미체결 주문 확인을 건너뜁니다"
              " — --reconcile 로 확인한 경우에만 쓰세요(당일 락은 그대로 적용).", file=sys.stderr)
    else:
        if client is None:
            client = KISClient(cfg)
        # fail-closed: 미체결을 확인하지 못하면 보내지 않는다. 경고만 남기고 진행하면
        # 미체결 주문이 잔고 0주로 보이는 상태에서 같은 종목을 또 사는 사고가 열린다.
        # --force-resend(재전송)도 이 검사를 건너뛰지 않는다 — 락만 우회한다.
        try:
            pending = unfilled_orders(client, day)
        except Exception as e:
            print(f"차단: 미체결 주문 조회 실패({day}) — {e}", file=sys.stderr)
            print("  오늘 주문 중 미체결이 있는지 확인하지 못했습니다"
                  " — 주문을 한 건도 보내지 않았습니다.", file=sys.stderr)
            print("  --reconcile 로 체결·미체결을 확인한 뒤 다시 --plan 으로 계획하세요."
                  " 확인 없이 정말 보내려면 --skip-open-order-check.", file=sys.stderr)
            print(f"  (종료코드 {EXIT_OPEN_ORDER_CHECK_FAILED})", file=sys.stderr)
            return EXIT_OPEN_ORDER_CHECK_FAILED
        if pending:
            print(f"차단: 오늘({day}) 미체결 주문이 {len(pending)}건 있어 보내지 않습니다."
                  f" (종료코드 {EXIT_DUPLICATE_SEND})", file=sys.stderr)
            for r in pending:
                print(f"  미체결: {r['ticker']} {r['side']} 주문 {r['ordered']} / 미체결 {r['unfilled']}"
                      f" (주문번호 {r['odno']}, {r['status']})", file=sys.stderr)
            print("  --reconcile 로 체결·미체결을 확인한 뒤 다시 계획하세요."
                  " 확인한 미체결이 문제없다고 판단되면 --skip-open-order-check 로 이 검사만 건너뛸 수 있습니다.",
                  file=sys.stderr)
            return EXIT_DUPLICATE_SEND

    # 마지막 관문 1: 주문가능금액 조회 자체가 실패했으면 한 건도 보내지 않는다(fail-closed).
    # - ALLOW_LIVE(9)·DRY_RUN(3)·원화 상한(10)·당일 중복(12·13)을 통과한 뒤에만 본다(그것들을 대체하지 않는다).
    # - 매수 주문이 0건이면 막을 것도 없다(순수 매도 계획의 디리스킹 매도를 주문가능
    #   조회 실패로 막지 않는다 — W-07. 매도는 현금을 쓰지 않는다).
    # - 조회 대상이 없어 조회하지 않은 경우(target 없음)·조회는 됐는데 0/빈값인 경우는 막지 않는다.
    has_buy = any(o.side == "buy" for o in res["orders"])
    if has_buy and bp_result is not None and bp_result.error is not None:
        ticker = bp_result.target[0] if bp_result.target else "?"
        print(f"차단: 주문가능금액 조회 실패({ticker}) — {bp_result.error}", file=sys.stderr)
        print("  주문가능금액을 확인하지 못한 상태이므로 주문을 한 건도 보내지 않았습니다(fail-closed).",
              file=sys.stderr)
        print("  네트워크·API 상태를 확인한 뒤 다시 --plan 으로 주문가능금액을 조회하세요."
              f" (종료코드 {EXIT_BUYING_POWER_CHECK_FAILED})", file=sys.stderr)
        return EXIT_BUYING_POWER_CHECK_FAILED

    # 마지막 관문 2: 조회된 주문가능금액보다 매수 소요가 크면 한 건도 보내지 않는다.
    # - 조회 실패는 위에서 14 로 끝났고, 여기서는 0/빈값(외화 $0 은 통합증거금 계좌에서 정상)을 막지 않는다.
    if bp is not None and bp.applied_usd > 0:
        need = buy_requirement_usd(res["orders"])
        if need > bp.applied_usd:
            print(f"차단: 계획 매수 소요 ${need:,.2f}(수수료 포함) > 주문가능 ${bp.applied_usd:,.2f}"
                  f" ({bp.source or bp.basis or '기준 미상'}) — 주문을 보내지 않았습니다.", file=sys.stderr)
            print(f"  NAV·목표비중 또는 주문가능금액을 확인한 뒤 다시 --plan 으로 계획하세요."
                  f" (종료코드 {EXIT_INSUFFICIENT})", file=sys.stderr)
            return EXIT_INSUFFICIENT
    if not res["orders"]:
        print("보낼 주문이 없습니다 — 전송하지 않았습니다.")
        return 0
    if client is None:
        client = KISClient(cfg)

    # ---- 원자적 점유 (전송 전) -------------------------------------------
    # 검사(위)와 기록(아래) 사이에 원자적 점유가 없으면, 두 프로세스가 같은 순간에
    # 통과해 주문이 두 배로 나간다. open(..., "x") 로 이긴 실행만 보낸다(F-01).
    try:
        lock_path = acquire_send_lock(state_dir, day, orders=res["orders"],
                                      force=args.force_resend)
    except OSError as e:
        # 락을 만들지 못하면 '점유 없이 보내는' 상태가 된다 — fail-closed 로 멈춘다.
        print(f"차단: 당일 전송 락을 만들지 못했습니다({e}) — {send_lock_path(state_dir, day)}",
              file=sys.stderr)
        print("  락 없이 보내면 동시 실행에서 중복 주문이 나갑니다. 주문을 한 건도 보내지 않았습니다."
              f" (종료코드 {EXIT_DUPLICATE_SEND})", file=sys.stderr)
        return EXIT_DUPLICATE_SEND
    if lock_path is None:
        print(f"차단: 다른 실행이 오늘({day}) 전송을 점유하고 있습니다 — {lock_path}",
              file=sys.stderr)
        print("  창을 두 개 띄웠거나 스케줄러와 루프가 겹쳤을 수 있습니다 — 주문은 한 번만 나가야 합니다.",
              file=sys.stderr)
        print("  이전 실행이 남긴 락이면 --reconcile 로 접수·체결을 확인한 뒤 --force-resend 를 쓰세요.",
              file=sys.stderr)
        print(f"  (종료코드 {EXIT_DUPLICATE_SEND})", file=sys.stderr)
        return EXIT_DUPLICATE_SEND
    print(f"  당일 전송 점유: {lock_path} (state=sending)")

    # ---- 전송 + 기록 -----------------------------------------------------
    # send_orders 는 결과를 1건씩 sent 에 append 한다. 도중에 예외·중단(Ctrl+C·창 닫기)이
    # 나도 finally 가 이미 접수·거부된 내역을 orders.jsonl 에 남기고 락을 done/partial 로
    # 확정한다 — '주문은 나갔는데 락도 로그도 없는' 상태를 만들지 않는다(F-01).
    sent: list[dict] = []
    order_file = logdir / f"{now_kst():%Y-%m-%d}-orders.jsonl"
    try:
        returned = send_orders(client, res["orders"], records=sent)
        if isinstance(returned, list) and returned is not sent:
            sent = returned          # records 를 무시하는 대체 구현·테스트 호환
    finally:
        try:
            record_send_results(order_file, sent)
        except OSError as e:          # 로그를 못 남겨도 락 확정과 종료코드는 잃지 않는다
            print(f"  ⚠ 주문 로그를 남기지 못했습니다: {e} — {order_file}", file=sys.stderr)
        finally:
            try:
                finish_send_lock(state_dir, day, sent=sent, order_count=len(res["orders"]))
            except OSError as e:     # 락을 못 남겨도 주문은 이미 나갔다 — 다음 실행 전에 사람이 본다
                print(f"  ⚠ 당일 전송 락을 남기지 못했습니다: {e} — 다음 실행 전에 확인하세요.",
                      file=sys.stderr)

    print(f"주문 로그: {order_file}")
    print("접수(rt_cd=0)는 체결이 아닙니다. --reconcile 로 체결을 확인하세요.")
    unknown = [s for s in sent if s.get("transport")]
    if unknown:
        print(f"\n⚠ 전송 중 네트워크 오류로 접수 여부를 확인하지 못한 주문이 {len(unknown)}건 있습니다."
              " 남은 주문은 보내지 않았습니다.", file=sys.stderr)
        for s in unknown:
            print(f"  미확인: {s['order']['side']} {s['order']['ticker']} {s['order']['qty']}주"
                  f" — {s.get('msg', '')}", file=sys.stderr)
        print("  브로커에 접수되었을 수 있습니다. --reconcile 로 접수·체결을 확인하세요."
              " 당일 락은 partial 로 남겨 두었습니다.", file=sys.stderr)
        print(f"  (종료코드 {EXIT_SEND_INCOMPLETE})", file=sys.stderr)
        return EXIT_SEND_INCOMPLETE
    failed_sells = [s for s in sent if s["order"]["side"] == "sell" and not s["ok"]]
    skipped_buys = [s for s in sent if s.get("skipped")]
    if failed_sells:
        print(f"\n⚠ 매도 {len(failed_sells)}건이 거부되었습니다. 매수 {len(skipped_buys)}건은 보내지 않았습니다."
              f"\n  --reconcile 로 매도 상태를 확인한 뒤 다시 --plan 으로 계획하세요.", file=sys.stderr)
        return EXIT_SELL_FAILED
    return 0


def do_reconcile(cfg, day: str, logdir: Path) -> int:
    """주문체결내역으로 접수→체결 상태를 확인한다."""
    client = KISClient(cfg)
    rows = client.ccnl(day)
    out = []
    for r in rows:
        out.append({"odno": r.get("odno"), "ticker": r.get("pdno"), "side": r.get("sll_buy_dvsn_cd_name"),
                    "ordered": r.get("ft_ord_qty"), "filled": r.get("ft_ccld_qty"),
                    "unfilled": r.get("nccs_qty"), "avg_price": r.get("ft_ccld_unpr3"),
                    "status": r.get("prcs_stat_name"), "reason": r.get("rjct_rson_name")})
    f = logdir / f"{day}-reconcile.json"
    f.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    for r in out:
        print(f"{r['odno']} {r['ticker']} {r['side']} 주문{r['ordered']} 체결{r['filled']}"
              f" 미체결{r['unfilled']} {r['status']}")
    print(f"대사 결과: {f}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except LiveTradingBlocked as e:
        print(f"차단: {e}", file=sys.stderr)
        sys.exit(EXIT_LIVE_LOCK)
    except LiveOrderLimitExceeded as e:
        print(f"차단: {e}", file=sys.stderr)
        sys.exit(EXIT_LIVE_CAP)
