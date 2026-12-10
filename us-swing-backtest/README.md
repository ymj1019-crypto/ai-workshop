# us-swing-backtest

미장 소액($680) 스윙·추세 전략을 **오프라인에서 재현**하는 백테스트 시뮬레이터다.
`kis-us-dual-mom/` 실전 실행기와 **완전히 분리**되어 있고(파일·설정·상태 공유 없음),
주문 API를 호출하지 않는다. 표준 라이브러리만 쓴다(설치할 패키지 없음, Python 3.10+).

- 설계 근거: [`data/reports/mugeuk-us-active-strategy-design-20261210.md`](../data/reports/mugeuk-us-active-strategy-design-20261210.md)
- 반증 기준: [`data/reports/joy-us-active-redteam-criteria-20261210.md`](../data/reports/joy-us-active-redteam-criteria-20261210.md)
- 아키텍처: [`data/reports/muse-us-active-architecture-20261210.md`](../data/reports/muse-us-active-architecture-20261210.md)

## 빠른 시작

```bash
cd ai-workshop/us-swing-backtest
python3 -m ussb fetch --years 5          # Yahoo 일봉 → data/cache/
python3 -m ussb run --years 5 --capital 680
python3 -m ussb run --years 5 --offline  # 캐시만 사용(네트워크 0회)
python3 -m unittest discover -s tests -v  # 단위 테스트
```

결과: `reports/us-swing-backtest-{날짜}.md`(사람용) + `.json`(기계용).

## 무엇을 비교하나

| 계열 | 전략 | 규칙 |
|---|---|---|
| ① | **A 65/35** | QQQM/SPYM 중 M12가 큰 자산 65% + SGOV 35%, 월말, 밴드 5%p |
| ② | **C1 (k=없음 / 6.0 / 4.5)** | 월간 6·12개월 등가중 모멘텀 + SMA200 게이트, 1종목 100% + ATR 트레일 |
| ② | **A70 + C1(6.0) 30**, **A90 + C1(6.0) 10** | 코어 + 추세 위성 |
| ③ | **A90 + SSO 10**, **A80 + SSO 20**, **A90 + TQQQ 10** | 월간 레짐 위성(QQQ>SMA200 & M6/M12>0) |
| ④ | **저단가 ETF 스윙** | $10~$60 ETF, Donchian20 돌파 + 4ATR 트레일, 주 1회 스캔, 5일 쿨다운 |
| 참고 | 매수보유 SPY·QQQ | 비교 기준 |

## 실행 규약 (미래참조 없음)

```
t일 종가 신호 → t+1일 시가 체결(지정가 아님, 슬리피지 편도 0.05%)
수량 = floor(예산 ÷ (시가×(1+슬리피지)×(1+수수료)))     ← 소수점 주식 불가
현금은 BIL 일간수익률로 이자
매도 먼저 → 매수 나중, 0주면 '스킵'으로 기록
```

비용(한투 표준·우대 미적용): 위탁 0.25%/편도 + 매도 SEC 0.00206% + 슬리피지 0.05%/편도
→ **수수료 왕복 0.503%, 총 왕복 0.602%**. 스트레스는 수수료 0.375%·슬리피지 0.15%.

## 검증 항목

리포트에 자동으로 들어간다.

- 설계 §5.1 게이트 G1~G7 (A 65/35 대비 수익·낙폭·샤프·표본·OOS·비용 스트레스·비용 예산)
- IS/OOS 분할(기본 60/40) + OOS 일간수익 블록 부트스트랩 95% CI
- 파라미터 민감도: C1 트레일 k, A 밴드, 저단가 ETF 돌파일·트레일 — 부호 유지율·절벽 비율
- CSCV PBO(S=10) — 과최적화 확률
- 비용 2배 / 스트레스 / 슬리피지 3배 재실행
- 정수주 vs 분수주 CAGR 차이, 0주 스킵률, 평균 유휴현금
- 조이 R-1 항목(1-1·1-2·1-3·1-4·1-5·1-6·1-7·1-9)
- 트레이드 통계: 승률·PF·평균보유·최대연속손실·t값

## 실행 기록 (2026-12-11, 이 저장소에서 실제 실행)

| 실행 | 리포트 | 기간 | A 65/35 | C1 k=없음 | A70+C1(6.0)30 |
|---|---|---|---|---|---|
| 10년 | `reports/us-swing-backtest-20261211.md` | 2016-01-04~2026-12-10 | 10.62% / −18.56% / 0.92 | 10.94% / −19.23% / 0.77 | 10.68% / −16.66% / 0.92 |
| 5년(오프라인) | `reports/us-swing-backtest-20261211-5y.md` | 2021-12-13~2026-12-10 | 7.16% / −11.82% / 0.75 | 5.73% / −14.93% / 0.50 | 6.56% / −11.08% / 0.72 |

(CAGR / 일간 MDD / 샤프. 두 실행 모두 정수주·자본 $680·왕복 0.602% 기준.)

## 파일 구조

```
us-swing-backtest/
  ussb/
    data.py         Yahoo chart API + 캐시 + CSV + 프록시(상장 전 대체)
    costs.py        수수료·슬리피지 모형
    indicators.py   SMA·ATR·RSI·Donchian
    engine.py       정수주 체결 엔진(현금·원가·스킵 추적)
    strategies.py   A65 / C1 / 위성 / 저단가 스윙 / 벤치마크
    metrics.py      CAGR·MDD·샤프·승률·회전·유휴현금
    robustness.py   게이트·IS/OOS·부트스트랩·PBO·R-1 감사
    report.py       마크다운 리포트
    cli.py          fetch / run / all
  tests/            unittest (네트워크 0회, 합성 데이터)
  data/cache/       일봉 캐시(git 제외)
  reports/          실행 리포트
```

## 안전선

- `kis-us-dual-mom/runner.py`, `usdm/`, `scripts/`, `tests/`, `kis-trader-v3/`, `kis-smallmid/`,
  `.env`, 국장 섀도 설정을 **수정하지 않는다**. 이 폴더는 읽기 전용으로 그 코드를 참조하지도 않는다
  (규칙은 설계 문서에서 옮겼다).
- 주문·잔고 API 호출 0회. 네트워크는 Yahoo 일봉 GET뿐이다.
- 산출물은 **가상 원장 모형값**이며 투자 조언이 아니다.
