"""리포트 렌더러 — study dict를 마크다운으로 바꾼다.

숫자는 전부 study에서 계산된 값을 그대로 쓰고, 여기서 새로 추정하지 않는다.
"""
from __future__ import annotations

from .metrics import Metrics


def pct(x: float | None, d: int = 2, sign: bool = False) -> str:
    if x is None:
        return "—"
    return f"{x * 100:+.{d}f}%" if sign else f"{x * 100:.{d}f}%"


def pnum(x: float | None, d: int = 2) -> str:
    """이미 % 단위로 계산된 값을 그대로 표기."""
    if x is None:
        return "—"
    return f"{x:.{d}f}%"


def num(x: float | None, d: int = 2) -> str:
    if x is None:
        return "—"
    return f"{x:.{d}f}"


def usd(x: float | None, d: int = 0) -> str:
    if x is None:
        return "—"
    return f"${x:,.{d}f}"


def mark(ok: bool | None) -> str:
    if ok is None:
        return "—"
    return "✅" if ok else "❌"


def gate_value(g: dict) -> str:
    """게이트 값 표기(단위 포함)."""
    x = g.get("value")
    if x is None:
        return "—"
    if g.get("unit") == "건":
        return f"{int(round(x))}건"
    return f"{x:.2f}{g.get('unit', '')}"


def table(headers: list[str], rows: list[list[str]], align: str | None = None) -> str:
    align = align or ("l" + "r" * (len(headers) - 1))
    sep = []
    for a in align:
        sep.append(":---" if a == "l" else "---:")
    out = ["| " + " | ".join(headers) + " |", "| " + " | ".join(sep) + " |"]
    for r in rows:
        out.append("| " + " | ".join(str(c) for c in r) + " |")
    return "\n".join(out)


def render_markdown(study: dict) -> str:
    meta = study["meta"]
    base: Metrics = study["base"]
    detail = study["detail"]
    L: list[str] = []
    add = L.append

    add("# 미장 오프라인 스윙 백테스트 — 실행 리포트")
    add("")
    add(f"- 생성: {study['generated_at']}")
    add(f"- 평가 기간: **{meta['eval_start']} ~ {meta['eval_end']}** "
        f"(데이터 수집 {meta['data_start']}~)")
    add(f"- 초기 자본: **${meta['capital']:,.0f}** · 주문 단위: **{'분수주' if meta['fractional'] else '정수주'}**"
        f" · 최소주문 ${meta['min_trade_usd']:,.0f}")
    add(f"- 비용: 수수료 왕복 **{meta['commission_roundtrip'] * 100:.3f}%** + 슬리피지 편도 "
        f"{meta['slippage_side'] * 100:.2f}% = **총 왕복 {meta['roundtrip'] * 100:.3f}%** "
        f"(한투 표준 요율·우대 미적용)")
    add(f"- IS/OOS 분할: {meta['split_date']} (앞 {meta['split_ratio'] * 100:.0f}% / 뒤 "
        f"{(1 - meta['split_ratio']) * 100:.0f}%)")
    if meta["proxies"]:
        add("- 상장 전 구간 대체: " + ", ".join(
            f"{tk}→{info['proxy']} ({info['until']} 이전)" for tk, info in meta["proxies"].items()))
    add("")
    add("> 가상 원장 모형값이다. 실제 계좌·자산과 무관하고 투자 조언이 아니다. "
        "과거·가상 성과는 미래를 보장하지 않는다. 이 스크립트는 주문 API를 호출하지 않는다.")
    add("")

    # ── 0. 요약 ──────────────────────────────────────────────
    add("## 0. 한 화면 요약")
    add("")
    rows = []
    for name, d in detail.items():
        m: Metrics = d["metrics"]
        rows.append([name, pct(m.cagr), pct(m.mdd), num(m.sharpe), str(m.sells),
                     pnum(m.annual_cost_pct), usd(m.final), d["gate_summary"]])
    add(table(["전략", "CAGR", "일간 MDD", "샤프", "매도건", "연비용", "최종자본", "게이트"], rows))
    add("")
    best = max(detail.items(), key=lambda kv: kv[1]["metrics"].cagr)
    best_sharpe = max(detail.items(), key=lambda kv: kv[1]["metrics"].sharpe)
    add(f"- 수익 1위: **{best[0]}** {pct(best[1]['metrics'].cagr)} (MDD {pct(best[1]['metrics'].mdd)}, "
        f"샤프 {num(best[1]['metrics'].sharpe)})")
    add(f"- 위험조정 1위: **{best_sharpe[0]}** 샤프 {num(best_sharpe[1]['metrics'].sharpe)} "
        f"(CAGR {pct(best_sharpe[1]['metrics'].cagr)})")
    add(f"- 기준선 A 65/35: CAGR {pct(base.cagr)} · MDD {pct(base.mdd)} · 샤프 {num(base.sharpe)} · "
        f"매도 {base.sells}건 · 연비용 {pnum(base.annual_cost_pct)}")
    passed_all = [n for n, d in detail.items() if n != "A 65/35" and all(g["pass"] for g in d["gates"])]
    add(f"- A 65/35를 게이트 7개 전항으로 이긴 후보: "
        f"{', '.join(passed_all) if passed_all else '**없음**'}")
    add("")
    add("### 판정 요약")
    add("")
    for name, d in detail.items():
        m: Metrics = d["metrics"]
        fails = [g for g in d["gates"] if not g["pass"]]
        if not fails:
            add(f"- **{name}** — 게이트 7/7 통과. CAGR {pct(m.cagr)} · MDD {pct(m.mdd)} · "
                f"샤프 {num(m.sharpe)} · OOS {pct(d['oos'].cagr)}")
            continue
        why = ", ".join(f"{g['key']}({gate_value(g)} / 기준 {g['need']})" for g in fails)
        add(f"- **{name}** — {d['gate_summary']}. 미달: {why}. "
            f"(CAGR {pct(m.cagr)}, MDD {pct(m.mdd)}, 샤프 {num(m.sharpe)}, "
            f"비용 2배 {pct(d['stress']['비용 2배'].cagr)})")
    add("")

    # ── 1. 검증 전제 ─────────────────────────────────────────
    add("## 1. 검증 전제")
    add("")
    add("- 신호는 t일 종가, 체결은 **t+1일 시가**(지정가 아님). 지표는 t일까지의 봉만 쓴다.")
    add("- 수량은 " + ("분수 단위" if meta["fractional"] else
        "`floor(예산 ÷ (시가×(1+슬리피지)×(1+수수료)))` — **소수점 주식 불가**") + ".")
    add("- 현금은 BIL 일간수익률로 이자를 받는다(분수 단위). 현금 0% 가정이면 C1 계열은 더 낮아진다.")
    add("- 반영: 수수료·SEC Fee·슬리피지·정수주 잔차·0주 스킵.")
    add("- 미반영: 환전 스프레드, 배당 15% 원천징수, 양도세, 지정가 미체결, 장중 갭(시가 체결로 근사).")
    add(f"- 티커 {len(meta['tickers'])}개: {', '.join(meta['tickers'][:14])}"
        + (" 외" if len(meta["tickers"]) > 14 else ""))
    add("")

    # ── 2. 후보별 성과 ───────────────────────────────────────
    add("## 2. 후보별 성과 (동일 엔진·동일 비용·정수주)")
    add("")
    rows = []
    for name, d in detail.items():
        m: Metrics = d["metrics"]
        rows.append([
            name, pct(m.cagr), pct(m.mdd), num(m.sharpe), pct(m.vol), pct(m.worst_12m) if m.worst_12m is not None else "—",
            str(m.sells), pct(m.exposure, 0), pct(m.idle_cash, 0), pnum(m.annual_cost_pct), num(m.turnover, 2),
            usd(m.final),
        ])
    add(table(["전략", "CAGR", "MDD", "샤프", "연변동성", "최악 12개월", "매도", "노출", "유휴현금",
               "연비용", "회전", "최종"], rows))
    add("")
    add("**범례**: 매도=청산 건수, 노출=평균 투자비중, 유휴현금=평균 현금비중, "
        "연비용=수수료+슬리피지÷평균NAV, 회전=거래명목÷평균NAV÷년.")
    add("")
    bench = study.get("benchmarks") or {}
    if bench:
        rows = [[n, pct(m.cagr), pct(m.mdd), num(m.sharpe), pct(m.vol),
                 pct(m.worst_12m) if m.worst_12m is not None else "—", usd(m.final)]
                for n, m in bench.items()]
        add("참고 벤치마크(같은 기간·같은 비용):")
        add("")
        add(table(["전략", "CAGR", "MDD", "샤프", "연변동성", "최악 12개월", "최종"], rows))
        add("")

    # ── 3. 연도별 ────────────────────────────────────────────
    add("## 3. 연도별 수익률 (%)")
    add("")
    years: list[str] = []
    for d in detail.values():
        for y in d["yearly"]:
            if y not in years:
                years.append(y)
    years.sort()
    rows = []
    for name, d in detail.items():
        y = d["yearly"]
        rows.append([name] + [f"{y[k]:+.1f}" if k in y else "—" for k in years])
    add(table(["전략"] + years, rows))
    add("")
    add("첫 해는 평가 시작일 이후 구간이다. 마지막 해는 연말까지가 아닌 평가 종료일까지다.")
    add("")

    # ── 4. 게이트 ────────────────────────────────────────────
    add("## 4. A 65/35 대비 게이트 판정 (설계 §5.1)")
    add("")
    add("G1 CAGR ≥ A · G2 MDD ≥ −20% · G3 샤프 ≥ 0.90 · G4 매도 ≥ 24건 · "
        f"G5 OOS CAGR ≥ 6% · G6 스트레스 CAGR ≥ 9% · G7 연비용 ≤ 2.5%")
    add("")
    rows = []
    for name, d in detail.items():
        g = {x["key"]: x for x in d["gates"]}
        rows.append([name] + [mark(g[k]["pass"]) for k in ["G1", "G2", "G3", "G4", "G5", "G6", "G7"]]
                    + [d["gate_summary"]])
    add(table(["전략", "G1", "G2", "G3", "G4", "G5", "G6", "G7", "통과"], rows))
    add("")
    add("A 65/35는 기준선 자신이므로 G1(수익 ≥ A)은 자기 비교로 항상 만족한다. "
        "따라서 판정은 'A를 이기는 후보가 있는가'로 읽는다.")
    add("")
    from datetime import date as _date
    _yrs = (_date.fromisoformat(meta["eval_end"]) - _date.fromisoformat(meta["eval_start"])).days / 365.25
    if _yrs < 9.0:
        add(f"> **기간 주의**: 게이트 G1~G7은 10년 실측(설계 §5.1)에서 사전 등록된 문턱이다. "
            f"이 실행은 평가 기간 {_yrs:.1f}년이라 G6(스트레스 CAGR ≥ 9%) 같은 **절대 수익 문턱이 "
            f"기간에 맞지 않는다**. 5년 실행의 게이트 수는 10년 실행과 직접 비교하지 말 것.")
        add("")
    add("")
    add("### 값 상세")
    add("")
    rows = []
    for name, d in detail.items():
        g = {x["key"]: x for x in d["gates"]}
        def gv(k, unit=""):
            x = g[k]["value"]
            if x is None:
                return "—"
            if unit == "건":
                return f"{int(round(x))}건"
            return f"{x:.2f}{unit}"
        rows.append([name, gv("G1", "%"), gv("G2", "%"), gv("G3"), gv("G4", "건"),
                     gv("G5", "%"), gv("G6", "%"), gv("G7", "%")])
    add(table(["전략", "G1 CAGR", "G2 MDD", "G3 샤프", "G4 건수", "G5 OOS", "G6 스트레스", "G7 연비용"], rows))
    add("")

    # ── 5. 반증 검증 ─────────────────────────────────────────
    add("## 5. 과최적화·소액 반증 검증")
    add("")
    add("### 5.1 표본내/표본외 (IS/OOS)")
    add("")
    rows = []
    for name, d in detail.items():
        i, o = d["is"], d["oos"]
        ci = d.get("oos_ci")
        ci_txt = (f"[{ci[0] * 100:+.1f}%, {ci[1] * 100:+.1f}%]" if ci else "—")
        ci_txt = ci_txt.replace("-0.0%", "0.0%")
        rows.append([name, pct(i.cagr), pct(i.mdd), pct(o.cagr), pct(o.mdd),
                     f"{(o.cagr / i.cagr):.2f}" if i.cagr else "—", ci_txt])
    add(table(["전략", "IS CAGR", "IS MDD", "OOS CAGR", "OOS MDD", "OOS/IS", "OOS 연율평균 95%CI"], rows))
    add("")
    add("CI는 OOS 일간수익률 블록 부트스트랩(블록 5일, 500회)이다. 하한이 0 이하이면 "
        "'그 국면에서 살아남았다'로만 읽어야 한다(조이 R-2 2-1).")
    add("")

    add("### 5.2 파라미터 민감도")
    add("")
    for label, s in study["sensitivity"].items():
        rows = []
        for r in s["rows"]:
            rows.append([r["label"], pct(r["cagr"]), pct(r["mdd"]), num(r["sharpe"]),
                         str(r["sells"]), pnum(r["cost"]), usd(r["final"])])
        add(f"**{label}** — 부호 유지율 {pct(s.get('sign_retention'), 0)} · "
            f"최적/이웃 중앙값 {num(s.get('cliff'), 2)}")
        add("")
        add(table(["값", "CAGR", "MDD", "샤프", "매도", "연비용", "최종"], rows))
        add("")
    add(f"**PBO(CSCV, S=10, C1 트레일 격자)** = {num(study.get('pbo'), 2)}  "
        "(0.5 미만이면 최적화가 잡음이 아님, 0.7 이상이면 과최적화 의심)")
    add("")

    add("### 5.3 비용 스트레스")
    add("")
    rows = []
    for name, d in detail.items():
        st = d["stress"]
        rows.append([name, pct(d["metrics"].cagr)]
                    + [pct(st[k].cagr) for k in st] + [pct(d["fractional"].cagr)])
    add(table(["전략", "기본", "비용 2배", "스트레스", "슬리피지 3배", "분수주(참고)"], rows))
    add("")
    add("- 비용 2배 = 수수료·SEC·슬리피지 전부 2배(왕복 1.206%). "
        "스트레스 = 수수료 편도 0.375%·슬리피지 편도 0.15%. "
        "슬리피지 3배 = 편도 0.15%만.")
    add("- **정수주 원장이 판정 원장**이다. 분수주 열은 '신호 품질' 참고용이고, "
        "그 성과로 채택하지 않는다(조이 R-1 소액 보완).")
    add("")

    add("### 5.4 정수주·소액 감사")
    add("")
    rows = []
    for name, d in detail.items():
        m, f = d["metrics"], d["fractional"]
        diff = (m.cagr - f.cagr) * 100
        rows.append([name, pct(f.cagr), pct(m.cagr), f"{diff:+.2f}%p",
                     pct(m.idle_cash, 0), pct(m.idle_cash_holding, 0),
                     str(m.skips), pct(m.skip_ratio, 1)])
    add(table(["전략", "분수주 CAGR", "정수주 CAGR", "차이", "평균 유휴", "보유중 유휴", "0주 스킵", "스킵률"], rows))
    add("")
    add("차이가 +면 정수주 제약이 성과를 깎은 것이다(조이 1-5: 1.5%p 이하는 Pass).")
    add("")

    add("### 5.5 조이 R-1 체크 (오프라인 계산 가능 항목)")
    add("")
    keys = ["A 65/35", "C1 k=없음", "C1 k=6.0", "A70 + C1(6.0) 30", "저단가 ETF 스윙"]
    keys = [k for k in keys if k in detail]
    rows = []
    for k in keys:
        d = detail[k]
        j = {x["key"]: x for x in d["joy"]}
        def cell(key):
            x = j.get(key)
            if not x:
                return "—"
            v = x["value"]
            if v is None:
                return f"{mark(x['pass'])} —"
            unit = x["unit"]
            txt = f"{v:+.2f}{unit}" if unit == "%p" else (f"{v:.2f}{unit}" if unit else f"{v:.2f}")
            return f"{mark(x['pass'])} {txt}"
        rows.append([k,
                     cell("1-1"), cell("1-2"), cell("1-4"), cell("1-5"),
                     cell("1-6"), cell("1-7"), cell("1-9")])
    add(table(["전략", "1-1 건당(2배)", "1-2 PF(2배)", "1-4 비용/이익", "1-5 정수주차",
               "1-6 스킵률", "1-7 유휴", "1-9 승률−본전"], rows))
    add("")
    add("판정 순서는 R-1 → R-5 → R-2 → R-3 → R-4이며, **R-1에서 하나라도 Fail이면 기각**이다"
        "(조이 §3.6). 위 표에서 1-1·1-2·1-4가 핵심이다. "
        "A·혼합 계열의 '건당' 값은 리밸런싱 부분 매도로 계산돼 단일 진입·청산 전략(C1·저단가)과 "
        "직접 비교하지 않는다.")
    add("")

    # ── 6. 트레이드 통계 ─────────────────────────────────────
    add("## 6. 트레이드 통계")
    add("")
    rows = []
    for name, d in detail.items():
        m: Metrics = d["metrics"]
        rows.append([name, str(m.sells), pct(m.win_rate, 1), num(m.profit_factor),
                     usd(m.avg_win), usd(m.avg_loss), num(m.avg_hold, 1),
                     str(m.max_consec_losses), str(m.max_dd_days), num(m.t_stat)])
    add(table(["전략", "청산", "승률", "PF", "평균이익", "평균손실", "평균보유(일)",
               "최대연속손실", "MDD 지속(일)", "t값"], rows))
    add("")
    add("t값은 청산 거래의 수익률 표본에서 계산했다. 3.0 미만이면 다중검정을 감안해 "
        "'유의하다'고 말할 수 없다(조이 5-10). "
        "A·혼합 계열은 부분 매도가 겹쳐 보유일·t값이 포지션 수명 기준으로 부풀려진다 — "
        "단일 포지션 전략(C1·저단가)의 값만 참고한다.")
    add("")

    # ── 7. 한계 ──────────────────────────────────────────────
    add("## 7. 한계와 미구현")
    add("")
    add("1. **표본 구간이 상승장이다.** 2016~2026은 QQQ 연 17%대 구간으로, 추세·스톱의 방어력은 "
        "과소평가되고 A의 완충은 과대평가될 수 있다.")
    add("2. 파라미터를 사후 최적화하지 않았다. 민감도 표의 흔들림 폭 자체가 불확실성이다.")
    add("3. 체결은 시가+슬리피지 가정이다. 지정가 미체결·장중 갭·반일장은 반영하지 않았다.")
    add("4. 환전 스프레드·배당 원천징수·양도세는 미반영이다(회전이 높은 후보가 더 크게 낮아진다).")
    if meta["proxies"]:
        add("5. **상장 전 구간은 프록시로 이었다** — " +
            ", ".join(f"{tk}→{info['proxy']}" for tk, info in meta["proxies"].items()) +
            ". 실제 상품의 추적오차·보수는 반영되지 않았다.")
    add("6. 미구현: 종목 무작위화 셔플(3-9), 섹터 HHI(3-8), 실전 20건 슬리피지 실측(1-8), "
        "일중(장중) 손절·갭 체결 모형.")
    add("")

    # ── 8. 재현 ──────────────────────────────────────────────
    add("## 8. 재현 명령 (집 PC 점점용)")
    add("")
    add("```bash")
    add("# 1) 저장소 최신화 후 이 폴더로 이동")
    add("cd ai-workshop/us-swing-backtest")
    add("")
    add("# 2) 5년 일봉 수집(네트워크) — 캐시는 data/cache/ 에 저장")
    add("python3 -m ussb fetch --years 5")
    add("")
    add("# 3) 백테스트 실행(정수주·자본 $680)")
    add("python3 -m ussb run --years 5 --capital 680")
    add("")
    add("# 4) 완전 오프라인 재실행(캐시만 사용, 네트워크 0회)")
    add("python3 -m ussb run --years 5 --offline")
    add("```")
    add("")
    add("Windows PowerShell에서는 `python -m ussb run --years 5 --capital 680`으로 실행한다. "
        "결과는 `reports/us-swing-backtest-{날짜}.md`·`.json`에 남는다.")
    add("")

    add("## 부록 — 데이터 가용 구간")
    add("")
    rows = []
    raw_first = study["meta"].get("raw_first") or {}
    syn = study["meta"].get("proxies") or {}
    for tk, (d0, d1) in study["book_dates"].items():
        first = raw_first.get(tk, d0)
        note = f" (프록시 {syn[tk]['proxy']}로 이전 구간 대체)" if tk in syn else ""
        rows.append([tk, first + note, d1])
    add(table(["티커", "실제/대체 포함 첫 봉", "마지막 봉"], rows))
    add("")

    # 설계 문서 대조 -------------------------------------------------
    doc_ref = {
        "A 65/35": (11.01, -19.05, 0.90),
        "C1 k=없음": (10.31, -19.91, 0.81),
        "C1 k=6.0": (9.92, -15.80, 0.81),
        "C1 k=4.5": (9.08, -14.48, 0.80),
        "A70 + C1(6.0) 30": (10.76, -16.93, 0.94),
        "A90 + SSO 10": (11.75, -23.09, 0.90),
        "A80 + SSO 20": (12.46, -27.47, 0.88),
        "A90 + TQQQ 10": (13.42, -24.99, 0.88),
    }
    if any(k in detail for k in doc_ref):
        add("## 부록 — 설계 문서 값과의 대조 (참고)")
        add("")
        add("무극 설계 문서(20261210) §4.1·§6.3의 공개 수치와 본 엔진 재현값이다. "
            "기간(2016-01-04~2026-12-09 vs 2026-12-10)·프록시·ATR 정의·정수주 구현이 달라 "
            "소수점 차이는 정상이다. 1%p를 넘는 차이는 그 후보의 파라미터 민감도로 읽는다.")
        add("")
        rows = []
        for name, (dc, dm, ds) in doc_ref.items():
            if name not in detail:
                continue
            m = detail[name]["metrics"]
            rows.append([name, f"{dc:.2f}%", pct(m.cagr), f"{(m.cagr * 100 - dc):+.2f}%p",
                         f"{dm:.2f}%", pct(m.mdd), f"{ds:.2f}", num(m.sharpe)])
        add(table(["전략", "문서 CAGR", "본 엔진", "차이", "문서 MDD", "본 엔진 MDD",
                   "문서 샤프", "본 엔진 샤프"], rows))
        add("")
    return "\n".join(L) + "\n"
