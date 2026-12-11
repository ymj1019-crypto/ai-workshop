# kis-protina-curiox — 프로티나(468530) + 큐리옥스바이오시스템즈(445680) 2종목 전용 매매기

코스닥 2종목 전용 **분할 매수·ATR 손절·추적 익절·시간청산** 계획기이자, **장중 자동 감시·실주문 실행기**입니다.

두 가지 실행 모드가 있고 **기본은 섀도(주문 0건)** 입니다.

| 모드 | 조건 | 동작 |
|---|---|---|
| **섀도/계획(기본)** | `DRY_RUN=true`(기본) · `ALLOW_LIVE` 없음 | KIS 전송 어댑터를 **만들지 않는다**. 로컬 `sample/` JSON(또는 읽기 전용 조회)으로 계획만 낸다. |
| **실전 자동** | `KIS_ENV=live` + `DRY_RUN=false` + `ALLOW_LIVE=true` **셋 다** | 그때만 `HttpTransport` 를 주입. `--source live`(실시간 시세)일 때만 지정가(00) 매수/매도가 나간다. |

실전이라도 종목 화이트리스트·종목당 40만/합산 80만 하드캡·당일 락(`O_CREAT|O_EXCL`)·일일 건수/금액·
갭/슬리피지/유동성 가드가 **주문 앞에서 그대로** 막습니다.

- 근거 명세: `data/reports/mugeuk-protina-1y-watchlist-20261207.md` §2~§3 (B안 = 코스닥 MA60 + 눌림 재돌파)
- 판정: `data/reports/gptdot-protina-8-validation-20261207.md` (섀도 관찰 전용)
- 이번 분석·타이밍: `data/reports/taboi-protina-curiox-analysis-20261211.md`,
  `data/reports/taboi-protina-analysis-20261211.md`(프로티나 단독 상세)

> **기존 매매 코드와 완전히 분리.** `kis-trader-v3/`, `kis-us-dual-mom/`, `us-swing-backtest/` 의
> 코드·설정·상태·로그를 한 줄도 공유하지 않고, 이 작업에서 그 파일들을 수정하지 않았습니다.

## 한도 구조 (2종목)

400만 원 슬리브의 1회 2% 리스크 규칙 상한(프로티나 42.8만 원·큐리옥스 36.4만 원)에 맞춰
**종목당 40만 원 이하, 2종목 합산 80만 원 상한**으로 확정했습니다.

| 값 | 기본 | 하드캡(넘을 수 없음) | 의미 |
|---|---:|---:|---|
| `MAX_PER_SYMBOL_KRW` | **400,000** | `HARD_CAP_PER_SYMBOL_KRW` = 400,000 | 종목 하나에 넣는 금액 |
| `MAX_TOTAL_KRW` | **800,000** | `HARD_CAP_TOTAL_KRW` = 800,000 | 2종목 합산 금액 |

두 값은 **독립**이고 환경변수로 **낮출 수만** 있습니다.

- **종목당 40만 원 모드(기본, per=40만·total=80만)**: A가 30만 원이어도 B는 40만 원까지.
- **합산 40만 원 모드(per=40만·total=40만)**: A가 30만 원이면 B는 **10만 원**까지.
- 설정이 하드캡을 넘으면 조용히 깎지 않고 **설정 오류(종료코드 2)** 로 거부합니다.
- 계획 단위(`guards.require_caps`)와 주문 1건 단위(`KisClient.place_order`)에서 두 번 확인합니다.
- **매도(리스크 청산)는 매수 상한에 막지 않습니다** — 오른 포지션을 손절할 때 40만 원 상한 때문에
  팔지 못하는 일이 없어야 합니다. 매수 상한 자체는 그대로입니다.

## 안전선

| 항목 | 동작 |
|---|---|
| 실행 모드 표기 | CLI 첫 줄과 `--json` 의 `mode`/`notice` 필드에 `shadow`/`live` 를 표기. |
| 2중 잠금 (실주문) | `KIS_ENV=live` + `DRY_RUN=false` + `ALLOW_LIVE=true` **셋 다** 참일 때만 전송 경로로 들어갑니다. 하나라도 빠지면 계획·payload만 출력하고 **종료코드 9**. `ALLOW_LIVE` 는 환경변수로만 읽습니다. |
| 실시간 데이터 필수 | 잠금이 열려도 `--source live` 가 아니면 **주문 0건(종료코드 14)**. 샘플 JSON 으로는 어떤 경우에도 주문하지 않습니다. |
| 종목 화이트리스트 | `468530`·`445680` 외 종목은 조회·주문 모두 **종료코드 4**. |
| 2종목 합산 | 한 종목 계획이라도 `기존 보유 평가액 + 새 계획`으로 합산 상한을 봅니다. |
| 일일 상한 | 당일 누적 주문금액(합산)·건수(기본 6)를 **실제 전송된 건만** 세어 확인합니다. |
| 당일 중복 | 종목별 `state/YYYY-MM-DD-send-{종목}.lock`·`exit-{종목}-{사유}.lock` 을 `O_CREAT\|O_EXCL` 로 원자적 점유. 같은 계획 키·청산 키가 장부에 있으면 전송 전 차단. |
| 시장 필터 | 코스닥(`^KQ11` → KIS 업종 `1001`) 종가 > MA60 일 때만 신규 진입(B안). 지수 조회 실패·봉 부족이면 **막는 쪽**(종료코드 5). |
| 주문구분 | 지정가(`00`) 고정 — 시장가는 설정 단계에서 거부. |
| 시세 대조(실주문 직전) | 현재가가 신호 종가 대비 **+6%/−5% 갭**이면 그날 진입 취소, 지정가가 기준가 대비 **0.6%** 넘게 비싸면 미주문, 스프레드가 **3틱** 초과면 미주문. |
| 유동성 | 1회 주문 ≤ 20일 평균 거래대금의 0.5%, 20일 평균 < 30억이면 신호 폐기. |
| 데이터 fail-closed | 일봉 61봉 미만·지수 60봉 미만·조회 실패는 계획을 만들지 않습니다(**종료코드 14 또는 5**). 장중 미확정 봉(평일 15:30 이전의 오늘 봉)은 **버립니다**. |
| 토큰 | 접근토큰은 `state/token_cache.json` 에 캐시(앱키 **지문**만 저장). 만료 5분 전 자동 갱신. `state/*` 는 커밋 금지(.gitignore). |
| 비밀값 | 앱키·시크릿·계좌번호는 환경변수/`.env` 에서만. `config.json`·`.env`·`state/`·`logs/` 는 커밋 금지(.gitignore). |

## 종료코드

| 코드 | 의미 |
|---|---|
| 0 | 정상(계획 출력 / 전송 완료 / 오늘 계획 없음 / 감시 주기 완료) |
| 2 | 설정 오류(상한 초과 설정, 형식 오류, 실시간 조회 자격증명 없음) |
| 3 | `DRY_RUN` 이 켜진 상태에서 `--send` 요구 |
| 4 | 종목 화이트리스트 위반 |
| 5 | 시장 필터 차단(코스닥 < MA60, 지수 조회 실패·봉 부족, 지수 데이터 없음) |
| 6 | 당일 주문 건수 상한 초과 |
| 9 | 실주문 2중 잠금 미충족 — **주문 0건** |
| 10 | 하드캡·합산·일일 금액·유동성 가드 초과 |
| 12 | 당일 중복 주문(락/장부) |
| 13 | 계획 무효(수량 0, 갭·슬리피지·스프레드 취소) 또는 **KIS 주문 거부** |
| 14 | 시세·일봉·지수 조회 실패, 샘플 데이터로 실주문 시도(fail-closed) |
| 16 | 전송 결과 미확인(네트워크·타임아웃) — **재전송하지 않고 락을 남김** |

## 실행 예시

```bash
# 1) 두 종목 한 화면 (기본 명령, 오프라인 샘플)
python3 kis-protina-curiox/runner.py portfolio

# 2) 실시간 조회 — KIS 자격증명(.env) 필요, 읽기 전용이라 잠금과 무관
python3 kis-protina-curiox/runner.py portfolio --source live
python3 kis-protina-curiox/runner.py plan --source live

# 3) 종목별 진입 계획 — 2026-12-10 마감 기준 샘플
python3 kis-protina-curiox/runner.py plan
python3 kis-protina-curiox/runner.py plan --as-of 2026-12-09 --no-market-filter

# 4) 보유 상태 / 상태머신 평가(드라이런, --save 로 저장)
python3 kis-protina-curiox/runner.py status
python3 kis-protina-curiox/runner.py eval --save

# 5) 주문 (잠금 닫힘 → 종료코드 9, 주문 0건)
python3 kis-protina-curiox/runner.py send --source live --symbol 468530

# 6) 장중 자동 감시 — 1회 점검 / 상시 루프
python3 kis-protina-curiox/runner.py watch --once --source live
python3 kis-protina-curiox/runner.py watch --source live --interval 60
python3 kis-protina-curiox/run_loop.py --source live --interval 60      # 로그·재시작 포함
```

2026-12-10 기준 샘플 출력:

```
- 프로티나(468530) 종가 71,700원 · MA20이격 +13.9% · ATR14 9.6% · 신호 BLOCKED_MARKET · 보유 0주
- 큐리옥스바이오시스템즈(445680) 종가 44,600원 · MA20이격 +1.4% · ATR14 11.7% · 신호 BLOCKED_MARKET · 보유 0주
합산 노출 0원 / 상한 800,000원 (여유 800,000원)
```

### 집 PC(Windows) 상시 실행

```powershell
# .env 준비 (env.example 복사 후 값 채우기)
Copy-Item env.example .env
notepad .env

.\start_protina_curiox.ps1            # 섀도 감시(주문 0건)
.\start_protina_curiox.ps1 -Live      # 실전 자동매매 (2중 잠금 3조건)
.\start_protina_curiox.ps1 -Live -Once   # 1주기만 점검
```

- 스크립트는 `.env` → 환경변수로 올리고, **평일 09:00~15:30** 에만 실행합니다(`-Force` 로 무시).
- `-Live` 는 `KIS_ENV=live · DRY_RUN=false · ALLOW_LIVE=true` 를 켭니다. 자격증명이 없으면 **중단(2)**.
- 로그: `logs/watch-YYYYMMDD.log`. 비정상 종료면 `run_loop.py` 가 60초 뒤 최대 3회 재시작합니다.
- 작업 스케줄러 예시: 평일 08:55 트리거, `powershell -NoProfile -ExecutionPolicy Bypass -File .\start_protina_curiox.ps1 -Live`

### 감시 1주기가 하는 일

1. (실시간) 종목 2개 일봉·코스닥 지수 일봉·현재가를 조회하고, **오늘 미확정 봉은 버립니다**.
2. **보유 종목**: 확정 봉으로 손절·본절·추적·절반익절·추세/시간청산 상태를 전진시켜 저장합니다.
   - 현재가 ≤ 손절가 → 전량 매도, `trend_exit`/`time_exit` 예약 → 전량 매도,
     +2R 절반익절 액션 → 그 수량만 매도. **종목·사유별 하루 1회**(락+장부).
3. **미보유 종목**: 진입 신호가 나오면 계획(1·2차 분할)을 만들고, 시세 갭·스프레드·슬리피지·
   유동성 가드 → 종목/합산 상한 → 당일 락 순서로 통과했을 때만 전송합니다.
4. 잠금이 닫혀 있으면(기본) 계획만 출력하고 **주문 0건**.

## 구조

```
kis-protina-curiox/
  runner.py                    CLI — portfolio / plan / status / eval / send / watch
  run_loop.py                  상시 실행기(.env 로드·로그·재시작)
  start_protina_curiox.ps1     Windows 집 PC 실행 스크립트
  protina_curiox/
    config.py                  2종목 화이트리스트 · 종목당/합산 상한 · 2중 잠금
    guards.py                  종목·잠금·상한(2단)·일일건수·유동성·갭·슬리피지 + 종료코드
    indicators.py              MA / Wilder ATR14 / RSI14 / 거래대금 / 스냅샷
    signals.py                 눌림 재돌파 · 20일 돌파(보조) · 과열 · 코스닥 MA60
    plan.py                    호가단위 · 분할 배분(1차 얕은 눌림/2차 깊은 눌림) · 손절·목표가
    risk.py                    초기 손절 → 본절 → 추적 → 절반익절 → 추세이탈 → 시간청산
    state.py                   종목별 포지션 파일 · 원자 락 · 주문 장부(JSONL)
    kis.py                     payload 빌더 · 토큰 발급/캐시 · HttpTransport · TR 구분
    feed.py                    데이터 공급자(sample / KIS 실시간) · 확정봉 규칙
    backtest.py                1년 재현 백테스트(B안/A안) + 상관 계산
  sample/                      2026-12-10 마감 200봉(468530·445680·^KQ11)
  tests/                       단위테스트(전부 오프라인)
  config.example.json · env.example(루트 .gitignore 가 `.env.*` 를 막아 이름을 바꿨다 — 복사해서 `.env` 로)
```

## 설계 메모

- **종목별 완전 독립**: 포지션 파일(`position-{종목}.json`), 락(`send-{종목}`·`exit-{종목}-{사유}`),
  계획·손절이 모두 종목 단위로 분리됩니다.
- **2차 가격대는 자동 정렬**: 프로티나처럼 MA5 > MA20 이면 1차 MA5·2차 MA20, 큐리옥스처럼
  MA20 > MA5 면 1차 MA20·2차 MA5 — **항상 싼 쪽이 2차**가 되게 정렬합니다.
- **손절폭이 20% 안팎인 이유**: 두 종목 ATR14가 9.6%·11.7%라 2×ATR 이 19~23%입니다. 실질 청산은
  대개 MA20 2일 이탈에서 먼저 나고, 손절은 재난선입니다. `계획 최대 손실`을 화면에 같이 찍습니다.
- **토큰 캐시가 필요한 이유**: KIS 토큰 발급은 앱키당 분당 1회 제한이라, 캐시가 없으면 재시작할
  때마다 1분을 기다리거나 `EGW00133` 으로 주문이 끊깁니다. 캐시에는 앱키 원문 대신 지문만 남깁니다.
- **주문 POST 는 재시도하지 않습니다**: 401·타임아웃에서 재전송하면 접수된 주문 위에 또 주문이
  나갈 수 있습니다. 시세 GET 만 토큰 갱신 후 1회 재시도합니다. 결과 미확인이면 락을 남기고 멈춥니다
  (다음 실행이 막히는 편이 두 번 체결되는 것보다 낫다).
- **체결 대사는 수동**: 이 프로그램은 잔고 API 를 조회하지 않습니다. 청산을 보낸 뒤 포지션 파일에는
  `pending_exit=watch_stop_sent` 가 남고, 다음 `eval --save` 에서 정리됩니다. 실제 체결 수량·단가는
  증권사 앱/잔고와 하루 1회 맞춰 보세요(특히 부분체결).

## 테스트

```bash
python3 -m unittest discover -s kis-protina-curiox/tests
```

200개 전부 통과(오프라인). 검증 범위: 2중 잠금 3조건, **종목당 40만·합산 80만 경계(400,000원 통과 /
400,001원 차단, 800,000원 통과 / 800,001원 차단)**, **합산 40만 모드(A 30만 보유 → B 10만 한도)**,
종목 화이트리스트, 분할 수량·총액 상한, 호가단위, 손절 8~22% 클램프, 본절·추적·절반익절·추세이탈·시간청산,
같은 봉 손절 우선, 갭·슬리피지·스프레드, 종목별 락 중복(12), 장부 집계, payload 필드·TR ID,
transport 미주입 시 네트워크 0회, CLI 모드 문구, 백테스트 룩어헤드 없음, **토큰 캐시 왕복·만료·앱키
지문**, **토큰 401 재시도는 GET 1회뿐(주문 POST 재시도 없음)**, **주문 거부(rt_cd≠0) 처리**, **매도는
매수 상한 미적용**, **KIS 응답 정규화(빈 날짜·고가<저가 행 제거)**, **장중 미확정 봉 제거**, **지수
조회 실패 시 진입 차단(5)**, **watch 1주기 진입/청산/중복 방지/샘플 데이터 주문 금지**.
