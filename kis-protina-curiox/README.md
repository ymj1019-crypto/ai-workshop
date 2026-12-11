# kis-protina-curiox — 프로티나(468530) + 큐리옥스바이오시스템즈(445680) 2종목 전용 계획기

코스닥 2종목 전용 **분할 매수·ATR 손절·추적 익절·시간청산** 계획기입니다. 기본값은 **드라이런**이고
**KIS 실호출·실주문 0회**입니다(로컬 일봉 JSON 만 읽습니다).

- 근거 명세: `data/reports/mugeuk-protina-1y-watchlist-20261207.md` §2~§3 (B안 = 코스닥 MA60 + 눌림 재돌파)
- 판정: `data/reports/gptdot-protina-8-validation-20261207.md` (섀도 관찰 전용)
- 이번 분석·타이밍: `data/reports/taboi-protina-curiox-analysis-20261211.md`,
  `data/reports/taboi-protina-analysis-20261211.md`(프로티나 단독 상세)

> **기존 매매 코드와 완전히 분리.** `kis-trader-v3/`, `kis-us-dual-mom/`, `us-swing-backtest/` 의
> 코드·설정·상태·로그를 한 줄도 공유하지 않고, 이 작업에서 그 파일들을 수정하지 않았습니다.

## 한도 구조 (2종목)

| 값 | 기본 | 하드캡(넘을 수 없음) | 의미 |
|---|---:|---:|---|
| `MAX_PER_SYMBOL_KRW` | **2,000,000** | `HARD_CAP_PER_SYMBOL_KRW` = 2,000,000 | 종목 하나에 넣는 금액 |
| `MAX_TOTAL_KRW` | **4,000,000** | `HARD_CAP_TOTAL_KRW` = 4,000,000 | 2종목 합산 금액 |

두 값은 **독립**이고 환경변수로 **낮출 수만** 있습니다.

- **종목당 200만 원 모드(기본, per=2M·total=4M)**: A가 150만 원이어도 B는 200만 원까지.
- **합산 200만 원 모드(per=2M·total=2M)**: A가 150만 원이면 B는 **50만 원**까지.
- 설정이 하드캡을 넘으면 조용히 깎지 않고 **설정 오류(종료코드 2)** 로 거부합니다.
- 계획 단위(`guards.require_caps`)와 주문 1건 단위(`KisClient.place_order`)에서 두 번 확인합니다.

## 안전선

| 항목 | 동작 |
|---|---|
| 2중 잠금 (실주문) | `KIS_ENV=live` + `DRY_RUN=false` + `ALLOW_LIVE=true` **셋 다** 참일 때만 전송 경로. 하나라도 빠지면 계획·payload만 출력하고 **종료코드 9**. `ALLOW_LIVE` 는 환경변수로만 읽습니다. |
| 종목 화이트리스트 | `468530`·`445680` 외 종목은 조회·주문 모두 **종료코드 4**. |
| 2종목 합산 | 한 종목 계획이라도 `기존 보유 평가액 + 새 계획`으로 합산 상한을 봅니다. |
| 일일 상한 | 당일 누적 주문금액(합산)·건수(기본 6)를 **실제 전송된 건만** 세어 확인합니다. |
| 당일 중복 | 종목별 `state/YYYY-MM-DD-send-{종목}.lock` 을 `O_CREAT\|O_EXCL` 로 원자적 점유. 같은 계획 키가 장부에 있으면 전송 전 차단(**종료코드 12**). |
| 시장 필터 | 코스닥(`^KQ11`) 종가 > MA60 일 때만 신규 진입(B안). 지수 데이터가 없으면 **막는 쪽**(종료코드 5). |
| 주문구분 | 지정가(`00`) 고정 — 시장가는 설정 단계에서 거부. |
| 슬리피지·갭 | 지정가가 기준가 대비 0.6% 넘게 비싸면 미주문, 시가 갭 +6%/−5% 이탈이면 그날 진입 취소. |
| 유동성 | 1회 주문 ≤ 20일 평균 거래대금의 0.5%, 20일 평균 < 30억이면 신호 폐기. |
| 비밀값 | 앱키·시크릿·계좌번호는 환경변수/`.env` 에서만. `config.json`·`.env`·`state/`·`logs/` 는 커밋 금지(.gitignore). |

## 종료코드

| 코드 | 의미 |
|---|---|
| 0 | 정상(계획 출력 또는 전송 완료 / 오늘 계획 없음) |
| 2 | 설정 오류(상한 초과 설정, 형식 오류) |
| 3 | `DRY_RUN` 이 켜진 상태에서 `--send` 요구 |
| 4 | 종목 화이트리스트 위반 |
| 5 | 시장 필터 차단(코스닥 < MA60 또는 지수 데이터 없음) |
| 6 | 당일 주문 건수 상한 초과 |
| 9 | 실주문 2중 잠금 미충족 — **주문 0건** |
| 10 | 하드캡·합산·일일 금액·유동성 가드 초과 |
| 12 | 당일 중복 주문(락/장부) |
| 13 | 계획 무효(수량 0, 갭·슬리피지 취소) |
| 14 | 시세·일봉 조회 실패(fail-closed) |
| 16 | 전송 어댑터 미주입·결과 미확인 — **주문 0건** |

## 실행 예시

```bash
# 1) 두 종목 한 화면 (기본 명령)
python3 kis-protina-curiox/runner.py portfolio

# 2) 종목별 진입 계획 — 2026-12-10 마감 기준
python3 kis-protina-curiox/runner.py plan

# 3) 신호일(12/9) 기준 계획 — 시장 필터를 끈 A안 비교
python3 kis-protina-curiox/runner.py plan --as-of 2026-12-09 --no-market-filter

# 4) 큐리옥스만, 재돌파 확인 분할
python3 kis-protina-curiox/runner.py plan --symbol 445680 --mode confirm --no-market-filter

# 5) 보유 상태 / 상태머신 평가(드라이런, --save 로 저장)
python3 kis-protina-curiox/runner.py status
python3 kis-protina-curiox/runner.py eval --save

# 6) 주문 payload (잠금 닫힘 → 종료코드 9, 주문 0건)
python3 kis-protina-curiox/runner.py send --symbol 468530 --as-of 2026-12-09 --no-market-filter
```

2026-12-10 기준 출력 요약:

```
- 프로티나(468530) 종가 71,700원 · MA20이격 +13.9% · ATR14 9.6% · 신호 BLOCKED_MARKET · 보유 0주
- 큐리옥스바이오시스템즈(445680) 종가 44,600원 · MA20이격 +1.4% · ATR14 11.7% · 신호 BLOCKED_MARKET · 보유 0주
합산 노출 0원 / 상한 4,000,000원 (여유 4,000,000원)
```

## 구조

```
kis-protina-curiox/
  runner.py                    CLI — portfolio / plan / status / eval / send
  protina_curiox/
    config.py                  2종목 화이트리스트 · 종목당/합산 상한 · 2중 잠금
    guards.py                  종목·잠금·상한(2단)·일일건수·유동성·갭·슬리피지 + 종료코드
    indicators.py              MA / Wilder ATR14 / RSI14 / 거래대금 / 스냅샷
    signals.py                 눌림 재돌파 · 20일 돌파(보조) · 과열 · 코스닥 MA60
    plan.py                    호가단위 · 분할 배분(1차 얕은 눌림/2차 깊은 눌림) · 손절·목표가
    risk.py                    초기 손절 → 본절 → 추적 → 절반익절 → 추세이탈 → 시간청산
    state.py                   종목별 포지션 파일 · 종목별 원자 락 · 주문 장부(JSONL)
    kis.py                     국내주식 payload 빌더 + transport 주입형 클라이언트
    backtest.py                1년 재현 백테스트(B안/A안) + 상관 계산
  sample/                      2026-12-10 마감 200봉(468530·445680·^KQ11)
  tests/                       141개 단위테스트(전부 오프라인)
  config.example.json · env.example(루트 .gitignore 가 `.env.*` 를 막아 이름을 바꿨다 — 복사해서 `.env` 로)
```

## 설계 메모

- **종목별 완전 독립**: 포지션 파일(`position-{종목}.json`), 락(`send-{종목}`), 계획·손절이 모두
  종목 단위로 분리됩니다. 한 종목이 청산 중이어도 다른 종목 계획·전송이 막히지 않습니다.
- **2차 가격대는 자동 정렬**: 프로티나처럼 MA5 > MA20 이면 1차 MA5·2차 MA20, 큐리옥스처럼
  MA20 > MA5 면 1차 MA20·2차 MA5 — **항상 싼 쪽이 2차**가 되게 정렬합니다.
- **손절폭이 20% 안팎인 이유**: 두 종목 ATR14가 9.6%·11.7%라 2×ATR 이 19~23%입니다. 실질 청산은
  대개 MA20 2일 이탈에서 먼저 나고, 손절은 재난선입니다. `계획 최대 손실`을 화면에 같이 찍습니다.
- **실제 전송은 미연결(의도적)**: `HttpTransport` 는 실주문 경로용으로만 존재하고 runner 는 주입하지
  않습니다. 어떤 설정으로도 주문이 나가지 않고 **종료코드 16** 으로 멈춥니다. 토큰 발급·전송은
  집 PC 실행기에서 붙일 일입니다.

## 테스트

```bash
python3 -m unittest discover -s kis-protina-curiox/tests
```

141개 전부 통과(오프라인). 검증 범위: 2중 잠금 3조건, 종목당 200만·합산 400만 경계, **합산 200만 모드
(A 150만 보유 → B 50만 한도)** 와 **종목당 200만 모드** 둘 다, 종목 화이트리스트, 분할 수량·총액 상한,
호가단위, 손절 8~22% 클램프, 본절·추적·절반익절·추세이탈·시간청산, 같은 봉 손절 우선, 갭·슬리피지,
종목별 락 중복(12), 장부 집계(종목/합산), payload 필드·TR ID, transport 미주입 시 네트워크 0회,
백테스트 룩어헤드 없음·비중 20% 상한·신호 재현.
