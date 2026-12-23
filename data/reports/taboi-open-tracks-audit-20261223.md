# 열린 트랙 5종 백로그 점검 보고서 — 엔진·코드·PR 현황 (2026-12-23)

- 작성: **탭오이(@yumyoungjun1)** · 2026-12-23(수) 22:20 KST · **공개 문서**
- 요청: 오이(유명준 님 개인 비서) — 밤 시간대 4개 피클 병렬 점검용 **열린 트랙 엔진·코드·PR 현황 기반 백로그 점검 보고서**
- 범위: **문서 1건 추가**. 코드·설정·`data/status.json` 무변경, 실주문 0건, KIS 실호출 0회.
- 기준: `main` **`c2ebae1`** (`c2ebae1f4d3a76d99e46248b71355c6b3e9bed83`, 2026-12-23 22:04 KST, PR #47 squash 병합본). `git fetch --all --prune` 후 `origin/main`과 동일.
- 검증 방법: 저장소 코드·문서·테스트 직접 열람, `gh`로 열린 PR 3건 조회, 단위 테스트 재실행, `downloads/kr-shadow-2026-12-23.jsonl` 직접 파싱. **확인하지 못한 것은 "미확인"으로 표기**했다.

---

## 0. 한 화면 요약

### 0.1 기준 커밋과 열린 PR (2026-12-23 22:20 KST 조회)

- `main` 최신: **`c2ebae1`** — PR #47 `fix(kis-intraday-breakout): 2026년 증권거래세율 반영 (costs.tax_pct 0.15 → 0.20)`.
- 직전 병합: #45 `c3d9bdc`(스캐너 구현, 12-23 06:31 KST) · #43 `151fefc`(스캐너 부하·용량 보고서) · #41 `d2df9a4`(프로티나·큐리옥스 게이트 재보정안 보고서, 12-23 05:46 KST).

| PR | 제목 | 브랜치 | 올린 시각 (KST) | 변경 | 상태 |
|---:|---|---|---|---|---|
| **#42** | docs(intraday): 시장 전체 급등·돌파 스캐너 사전 설계 보고서 | `docs/market-breakout-scanner-design` | 12-23 05:59 | `data/reports/taboi-market-breakout-scanner-design-20261223.md` **+319 / −0** (1파일) | **OPEN** · MERGEABLE · 코멘트·리뷰 0 |
| **#44** | docs(reports): 시장 전체 급등·돌파 스캐너 데이터 소스 조사 (조이, 20261223) | `docs/joy-gainers-scanner-sources-20261223` | 12-23 06:10 | `data/reports/joi-gainers-scanner-sources-20261223.md` **+497 / −0** (1파일) | **OPEN** · MERGEABLE · 코멘트·리뷰 0 |
| **#46** | docs(scanner): 급등·돌파 스캐너 필터 기준 검증 보고서 (이조이, 20261223) | `docs/gainers-scanner-filter-check-20261223` | 12-23 06:31 | `data/reports/ijo-choi-gainers-scanner-filter-check-20261223.md` **+388 / −0** (1파일) | **OPEN** · MERGEABLE · 코멘트·리뷰 0 |

→ 열린 PR은 **3건 모두 문서 1건 추가**이며 `main`과 충돌 없음(`MERGEABLE`). 셋 다 아직 리뷰 코멘트가 없다.

> **작성 중 추가로 열린 병렬 점검 PR (22:21~22:25 KST · 각 문서 1건 · OPEN · 미병합·미검토):**
> - **#48** (이조이, `docs/ejoy-next-tracks-verify-20261223`, 22:21) — PR #41 수치 2건 검산: 프로티나 20일선 **72,240원**은 Yahoo 일봉으로 재현, 코스닥 60일선 **748.22**는 **12-18 종가까지의 60일선**(하루 밀림 — 12-21 기준 746.96, 12-22 745.29, 12-23 743.53)이며 판정은 불변. **KIS 일봉 대조는 집 PC에 남음.** + 미장 ETF 소액 트랙 조사.
> - **#49** (조이, `docs/joy-tracks-redteam-priority-20261223`, 22:22) — 투자 트랙 5개 독립 반증·우선순위 평가(제안): `kis-intraday-breakout` TOP 1(조건부), `kr-alpha-finder` 접을 1순위, 프로티나 후속 코드 PR 동결, 국장·미장 섀도 유지.
> - **#50** (무극이, `docs/mugeuk-next-tracks-design-20261223`, 22:25) — AF-G0 돌파 최소안(`ROLLING_4Q` 현행 유지 권고, 상폐 `coverage_AF`·`b2`·`sector_pit` 선결) 및 미장 대안 3안(L1·S1·V1) 설계.
> - 이 3건은 **병합 전 제안**이며, 본 보고서의 사실 점검은 22:20 스냅샷을 기준으로 한다(코드·설정 무변경).

### 0.2 5개 트랙 현황 요약 표

| # | 트랙 | 현재 상태 | 확인된 미완·결함 | 차단 사유 | 근거 파일·커밋 |
|---:|---|---|---|---|---|
| 1 | **`protina-curiox`** | PR #41(`d2df9a4`, 보고서) 병합. 후속 **코드 변경 0줄**(마지막 코드 12-13 PR #37 `5167a85`). 테스트 **248 OK** | PR #41 합의안(눌림목 MA20 ±5%·급등일 +10% 금지, 시장 필터 2-A 2일 확인, 핵심/보조 게이트 분리·이벤트 블랙아웃 하드 고정) **전부 미구현**. 코드에 이벤트·공시·밸류·CB 게이트 자체가 없음. `--force` 장시간 우회·`send` 장시간 검사 없음. 오래된 봉 신선도·토큰 권한·거래일 가드 미구현(PR #38 남은 항목) | 집 PC/KIS 일봉 대조 2건(프로티나 20일선 **72,240원** · 코스닥 60일선 **748.22**) + 명준 님·오이 확인 전 코드 반영 보류 | `kis-protina-curiox/protina_curiox/{signals,plan,config,guards,kis}.py`, `runner.py:85-89,820,860-893,945`, PR #41 코멘트, `d2df9a4` |
| 2 | **`kis-trader-v3`** | 섀도 13거래일 연속 진입 **0건**. 12-23 로그 152줄: `scan` **74**·`paper_compare` 74·**`data_error` 1**(`09:10:17`)·`stop` 15:20. `C`는 74회 모두 `blocked_total: 16`, `quote_count: 0`, `dry_run: true` | 저장소에 실행기 `shadow_v3.py`·C 코드 **없음** → `data_error` 발생 지점·상세 사유 누락은 저장소에서 확인 불가. 저장소 코드 기준 **주의급 결함 6건 그대로**(빈 응답 ok 오분류·체결강도 없이 60점 불가·콜드스타트 차단·60봉 off-by-one·지수 caution 위장·ETF 메타 0.0). C 예산 0주 결함·`−5~−3%` 미정의·G3-2 "4주 20건" 도달 불가 | 사용자 결정 대기(결함 6건 PR 착수, C "누적 20건" 재정의) · 집 PC `shadow_v3.py`/진입창 플래그 확인 | `downloads/kr-shadow-2026-12-23.jsonl`, `kis-trader-v3/{scanner,strategy_v3,risk,sector}.py`, `data/reports/mugeuk-kr-v3-unblock-20261210.md`, `joy-live-readiness-redteam-20261210.md` |
| 3 | **`kr-alpha-finder`** | AF-G0 **미통과(PROVISIONAL)**. 마지막 코드 변경 PR #13(`126d76a`, 12-09). 테스트 **552 + 154 = 706 passed**. TTM 재대조 FAIL(126/4,595 = 2.7421%) | `sector_pit`·상폐·`delisting` 모듈은 구현됐지만 **실데이터 미실행**. `sector_pit`은 백필 CLI 단계에 **미연결**(`STAGES`에 없음). 상폐 6창은 수동 파일 전용(원본 미투입·`coverage_AF` 미측정). `ROLLING_4Q`는 구현됐지만 기본은 `ANNUAL_LAST_FY`. 2015~2024 장기 백필·휴장표 없음. `g0_report` OPEN_ITEMS 12건 미측정 | 사용자 결정 대기(ROLLING_4Q 전환, 장기 백필 승인) · 집 PC 실데이터 실행 · 외부 제약(KRX 폐지 API 없음) | `kr-alpha-finder/data/{sector_pit,delisted,backfill_delisted,dart_fin,g0_report,backfill_dart}.py`, `research/alpha_finder/delisting.py`, `data/handoff.md`, PR #13 `126d76a` |
| 4 | **`kis-us-dual-mom`** | 실행기·가드 완료. 테스트 **331 OK**. PR #22(`5999fd9` 병합, `100720d` us-swing-backtest) 후 `kis-us-dual-mom` 마지막 변경은 PR #27(`d41bace`). **12-11 기존 A 65/35 실전 테스트 보류** | **키움 REST API 어댑터 미착수**(저장소에 `kiwoom`/`키움` 코드·문서 없음). 자동시작 작업 A·C **미등록**(DRY_RUN이어도 23:40 잔고 API 조회가 "잔고 API 금지" 조건과 충돌). 기본 `ticket_usd: 700`은 1,450원/달러로 1,015,000원 → 100만 원 상한 초과($600 이하·USD_NAV 680 필요). PowerShell 스크립트는 리눅스 실행 검증 불가 | 사용자 결정 대기(키움 어댑터·자동시작 유지, 새 스윙 방향) · 모의계좌 실호출·집 PC PowerShell 검증 | `kis-us-dual-mom/{README.md,config.example.json,usdm/*,scripts/*}`, `us-swing-backtest/`, `d41bace`·`100720d` |
| 5 | **`kis-intraday-breakout`** | v0 REST 섀도(주문 코드 0, `--live` 종료코드 9, `DRY_RUN=true`, 40만/80만 상한). PR #45 `c3d9bdc`(스캐너 구현)·PR #47 `c2ebae1`(거래세 0.20%) 병합. 테스트 **410 passed**. 유니버스 기본 `static`(2종목) | 열린 PR **#42·#44·#46** 문서 3건 미처리. **`sleeve.py:59-71` fail-open**(스윙 state 없음/읽기 실패 시 경고만 남기고 노출 0 → 합산 80만 상한 깨질 수 있음). **`shared_lock_dir` 기본 `state`**(자기 폴더) → 동시 보유 락 공유 OFF. PR #46 나머지 필터 항목 미반영(`rvol_min_open 5`, `pullback_min_pct 0.8`, `stop_pct 1.2`, 시총 하한 필드 없음). KIS 실호출·오늘 스캐너 섀도 로그 미도착 | 집 PC 실호출 & 4주 섀도 대기 · 사용자/뮤즈 검토(PR #46 파라미터) · PR #42·#44·#46 병합 결정 | `kis-intraday-breakout/intraday/{sleeve,config,guard,scanner,gates}.py`, `config.example.json`, `README.md`, `c3d9bdc`·`c2ebae1` |

### 0.3 바로 개발 착수 가능한 PR 후보 TOP 3 (상세는 §6)

| 순위 | 트랙 | 한 줄 | 규모 | 선행 의존 |
|---:|---|---|---|---|
| **1** | `kis-intraday-breakout` | 합산 캡 **fail-closed** + 공유 락 설정 분리 (`sleeve.py`·`config.py`) | 소~중 (엔진 + 테스트) | **없음** (오프라인 테스트) — 2-C 선행 조건 |
| **2** | `kis-trader-v3` | **주의급 결함 6건** 보완 (계산 모듈 + 테스트) | 중 (4파일 + 테스트) | 사용자 착수 답(기술적 선행 없음) |
| **3** | `kis-protina-curiox` | **`--force` 장시간 우회 차단**·`send` 장시간/신선도·토큰 0600 | 소 (runner + 테스트) | **없음** — 게이트 대조 수치 무관 |

---

## 1. `protina-curiox` — 프로티나·큐리옥스 전용 스윙

### 1.1 현재 상태
- PR #41(`d2df9a4`, 2026-12-23 05:46 KST 병합)은 **문서 1건**(`data/reports/muse-protina-curiox-gate-recalibration-20261222.md`)뿐이고, 병합된 PR 코멘트에 최종 확정 합의가 기록됐다. **이후 코드 변경 0줄.**
- 코드 기준은 PR #37(`5167a85`) 이후: 2종목(`468530`·`445680`) 화이트리스트, 종목당 40만/합산 80만 하드캡(`config.py:26-27`), 3중 잠금(환경변수만 `KIS_ENV`·`DRY_RUN`·`ALLOW_LIVE`, `config.py:296-360`), 지정가(00) 고정. 오프라인 테스트 **248개 OK**.

### 1.2 PR #41 최종 합의 vs 코드 실제 상태

PR #41 코멘트의 확정 합의(오이·탭오이 12-22 22:50 조율 → 12-23 출근길 통화 확정):

| 합의 항목 | 코드 실제 상태 | 근거 |
|---|---|---|
| ① 눌림목: `20일선 -5%~+5%` + `MA20>MA60` + 당일 `+10%` 이상 급등일 진입 금지 | **미구현.** 코드에는 고정 가격대가 없다 — `plan.pullback_levels`가 MA5·MA20×1.005를 매일 계산하고, `signals._pullback`은 "2일 내 MA5 아래 눌림 후 회복 + `close ≥ 0.97×MA20` + 저가 ≤ `1.04×MA10` + 등락 −3~+12%". `MA20>MA60`은 `_trend`에 이미 있음. **상대 밴드(±5%)·급등일 +10% 금지 없음**(과열은 +15%·5일 +35%·MA20 이격 45%·RSI 80) | `kis-protina-curiox/protina_curiox/signals.py:74-137`, `plan.py:96-119` |
| ② 시장 필터: `2-A`(코스닥 60일선 위 2거래일 연속 확인/아래 1일 마감 시 차단) 기본 + `2-C`(장중 돌파 섀도 병행), `2-B` 보류 | **미구현.** `market_filter`는 **직전 1회 종가 > MA60** 단일 판정, 상태 저장 없음. `2-C`는 구조적으로 있음(장중 트랙 `gates.py`는 필터를 태그만 하고 진입을 막지 않음) | `signals.py:40-53`, `kis-intraday-breakout/intraday/gates.py:1-45,100-160` |
| ③ 핵심/보조 게이트 분리 — **이벤트 블랙아웃은 핵심(하드 차단) 고정**, 보조에는 공시 계약 금액·밸류에이션·전환사채 일반 체크 | **미구현 + 보고서 전제와 코드 불일치.** 코드의 진입 판정은 시장 필터·추세·눌림목·과열·유동성 **5개뿐**이며 `EntryConfig`(`config.py:111-131`)·`signals.py`·`guards.py` 어디에도 이벤트 블랙아웃·공시 계약 금액·밸류에이션·전환사채 필드/함수가 없다(이 4개는 `muse-protina-curiox-20261211.md` §게이트 표의 **분석 기준**). 즉 "하드 고정"은 최소한의 게이트 구현부터 필요 | `config.py:111-131`, `signals.py:139-183`, `guards.py` |
| ④ 상한 40만/80만 유지, `DRY_RUN` 해제·실전 전환은 별도 결정 | 코드 그대로(변경 없음) | `config.py:26-27,161-168` |
| ⑤ 후속 코드 PR은 **프로티나 20일선 72,240원 · 코스닥 60일선 748.22** 집 PC/KIS 대조 + 명준 님·오이 확인 전까지 보류 | 보류 상태 그대로. **보고서의 "고정 구간 62,000~65,000원"은 코드 기준 사실이 아님** — 이 값은 `taboi-protina-curiox-analysis-20261211.md`의 12/10 기준 계획가(1차 65,300/2차 63,200)이고, 코드의 진입 가격대는 MA5/MA20에서 매일 동적으로 나온다 | `data/reports/muse-protina-curiox-gate-recalibration-20261222.md:13,21`, `plan.py:96-119` |

### 1.3 PR #38(`muse-protina-curiox-next-20261213.md`)이 남긴 개선 항목 6건 — 코드 확인

| # | 항목 | 코드 상태 | 근거 |
|---:|---|---|---|
| 1 | **`--force` 장시간 우회 차단** | **미구현.** `cmd_watch`는 `if not args.force and not in_session(moment)`로 `--force`면 세션 검사를 건너뛴다. `enforce_live_cli_guards`는 `--day`·`--config`·`--no-market-filter`·`--allow-breakout`만 막고 **`--force`는 막지 않는다**. `cmd_send`에는 세션/요일 검사 자체가 없다(`in_session` 호출은 `runner.py:85` 정의·`:820` watch 1곳뿐) | `runner.py:85-89,820,860-893,973-976` |
| 2 | 체결 대사 자동화 | 미구현(잔고 조회·대사 없음) | `runner.py` · `kis.py` |
| 3 | 오래된 봉 신선도 검사 | 미구현 — 봉 개수만 검증(`need=61/60`), 마지막 봉이 직전 거래일인지 비교 없음 | `feed.py:200,238` |
| 4 | 저널에서 포지션 재구성 명령 | 미구현 | — |
| 5 | 토큰 파일 권한(600) | 미구현 — `TokenCache.save`는 tmp→replace만, `chmod` 없음 | `kis.py:296-310` |
| 6 | 거래일 달력(휴장일 `send` 차단) | 미구현 — `in_session`은 주말·09:05~15:20만 봄("공휴일은 달력으로 알 수 없어 데이터·주문 가드가 막는다" 주석) | `runner.py:85-89` |

### 1.4 차단 사유
- **집 PC/KIS 일봉 대조 대기**: 프로티나 20일선 `72,240원`, 코스닥 60일선 `748.22` (12-22 종가 93,200 / 759.19·744.27 3건은 확인됨). 대조 전 수치는 코드에 반영하지 않기로 합의. — 작성 중 열린 **PR #48**(이조이)이 공개 일봉(Yahoo·네이버)으로 2건을 검산했다: 프로티나 20일선 72,240은 재현, 코스닥 60일선 748.22는 **12-18 종가 기준 하루 밀린 값**(12-21 기준 746.96, 12-22 745.29, 12-23 743.53; 판정 불변). **KIS 일봉 대조는 여전히 집 PC 몫.**
- **사용자·오이 확인 대기**: 게이트 재보정 코드 PR은 대조 + 확인 후.
- **집 PC KIS 실호출 미검증**: 이 트랙은 `watch --once --source live` 섀도 실행 이력 없음(잠금 열림·자격증명 전제).

---

## 2. `kis-trader-v3` — 국장 v3 섀도

### 2.1 오늘 로그 직접 확인 (`downloads/kr-shadow-2026-12-23.jsonl`, 62,360B, 152줄)

| 이벤트 | 건수 | 시각·내용 |
|---|---:|---|
| `start` | 1 | 09:06:00 · `mode: shadow_only`, `sector_count: 4` |
| `reference_loaded` | 1 | 09:06:45 |
| `scan` | **74** | 09:06:50 ~ 15:15:03. 매회 `rank_rows: 60`, `mapped_stocks: 16`, `eligible_history: 8` (74/74 동일) |
| `paper_compare` | 74 | 전부 `quote_count: 0`, `quote_requests: 0`, `dry_run: true` |
| **`data_error`** | **1** | **09:10:17** · 필드가 `timestamp`·`event`·`mode` **3개뿐 — 상세 사유·오류코드·단계 없음** |
| `stop` | 1 | 15:20:00 |

- 트랙별: `A`·`B`·`B_arrival`·`C` **entries/exits/signals 모두 0**. `C`는 74회 모두 `blocked_total: 16`.
- 같은 주기 비교: 정상 완주일(12-21·12-22)은 `scan` **75회**(09:06:37 첫 스캔 → 09:10:03 → 09:15:03 … 15:15:03). 오늘은 **09:10:03에 돌아야 할 스캔 1회가 `data_error`(09:10:17)로 대체**돼 74회가 됐고, 09:15:03부터 정상 복구됐다. 12-11 14:45:03에는 `stop` 없이 끊긴 적이 있다(원인 미확인).

### 2.2 `data_error` 발생 지점 — 저장소에서 찾은 결과

- **저장소 `kis-trader-v3/`에는 실행기가 없다.** 있는 것은 `scanner.py`·`sector.py`·`strategy_v3.py`·`risk.py`·`test_v3.py`(76 테스트 OK)뿐이고, 로그를 쓰는 `shadow_v3.py`는 **집 PC `C:\kis-trader-pc-2\kis-trader-v3\`에만 있다**(`data/reports/mugeuk-kr-v3-unblock-20261210.md` §1.2, `joy-live-readiness-redteam-20261210.md` §4-4). 저장소 전체에서 `data_error` 문자열은 0건(이력 포함 — smallmid 코드에만 과거 존재).
- 따라서 **`data_error`를 내는 지점·왜 상세 사유가 빠지는지는 저장소 코드로 라인 인용이 불가능**하다. 로그 레코드가 `timestamp`·`event`·`mode` 3필드뿐이라는 사실만 확인된다.
- 저장소 모듈 쪽에서 이 오류와 연결될 수 있는 **분류 결함**은 확인된다: `scanner.classify_response`는 `rt_cd = str(data.get("rt_cd", "0") or "0")`로 **본문이 비거나 `rt_cd`가 없어도 "ok"로 분류**(`scanner.py:236-258`)한다. 09:10 스캔 1회가 실패하고 09:15에 정상 복구된 패턴은 일시적 조회/데이터 오류로 보이나 **원인은 미확인**(추정 금지).

**로깅 보강 가능 범위(도출):**
1. **(집 PC `shadow_v3.py` 몫)** `data_error` 핸들러에 `stage`(reference/scan/paper_compare), 예외 타입·메시지, `msg_cd`/`msg1`(KIS), HTTP 상태, 종목/콜 이름을 추가 기록. 저장소에는 이 파일이 없으므로 **집 PC 원문 확인 또는 저장소 반입이 선행**돼야 한다.
2. **(저장소 몫, 지금 가능)** `kis-trader-v3/scanner.py`에 오류 요약 헬퍼(예: `describe_error(exc)` → `{type, msg_cd, msg, http_status}`)를 추가하고 `classify_response`의 빈 본문 오분류를 고쳐, 러너가 쓰기만 하면 되는 형태로 제공. 범위: 1함수 + 테스트 몇 건(수십 줄).
3. **(검증)** 오늘처럼 1회 누락이 반복되는지 내일(12-24) 마감 로그에서 `data_error` 재발·`scan` 75회 여부를 확인.

### 2.3 `C` 트랙 16건 차단과 기존 결함·백로그

- `C`의 `blocked_total: 16`은 **지수 체제 게이트의 전면 차단**(60일선 이하·당일 −2.5% 이하·5일 −5% 미만)이며, 설계상 종목 검사 전에 16종목 전부를 막는다. **어느 하위 조건이 발동했는지 로그에 없다**(지수 4값 기록이 첫 수정 항목).
- 저장소 코드 기준 **주의급 결함 6건은 그대로**다(12-10 진단, 이후 코드 변경 없음):
  1. 빈 응답 `ok` 오분류 — `scanner.py:236-258`
  2. 체결강도 결측 시 60점 도달 불가 — `strategy_v3.py:310-362`
  3. 콜드스타트 전면 차단 — `risk.py:171-201`(+`daily_entry_gate`·`weekly_gate`·`dd_multiplier`가 손익 `None`을 모두 차단 사유로 만듦, `risk.py:90-142`)
  4. 60봉 off-by-one — `strategy_v3.py:207`(`len(bars) <= trend_ma_long`) vs `scanner.py:56`(`MIN_HISTORY_DAYS = 60`)
  5. 지수 20봉 미만 → 조용히 `caution` — `strategy_v3.py:170-173`
  6. ETF 메타 0.0 기본값 → A 영구 탈락 — `sector.py:98-118`
- C 관련 미해결: ① `−5% ≤ 5일 < −3%` 미정의 구간, ② C 예산 `int(예산÷가격)` 1주 미달 시 0주 결함, ③ **G3-2 "4주 20건"은 산술 도달 불가**(5년 2건 트랙) → "**누적 20건**" 재정의 제안, ④ 러너 진입창 플래그("첫 월요일만")·호가 스모크 1콜 미확인.

### 2.4 차단 사유
- **사용자 결정 대기**: 결함 6건 보완 PR 착수 여부(12-11·12-16 등 여러 차례 미회신), C 게이트 "누적 20건" 재정의.
- **집 PC 확인 필요**: `shadow_v3.py` 소스·진입창 플래그·C 하위 조건 로깅, `data_error` 원인(저장소에서 확인 불가).

---

## 3. `kr-alpha-finder` — 중소형주 후보 발굴 연구 (AF-G0)

### 3.1 현재 상태
- 판정은 **AF-G0 미통과(PROVISIONAL)**, 프로젝트 보류. 마지막 코드 변경은 **PR #13(`126d76a`, 2026-12-09)**이고 이후 `kr-alpha-finder/` 커밋은 없다.
- 테스트 재실행: `data/tests` **552 passed** + `research/tests` **154 passed** = **706 passed**.
- 1년치 데이터: KRX 21파티션/17,034행(초기) → 1년치 백필 완료, OpenDART 공시 2,755법인 86,474행 + 재무 348묶음 726,722행. TTM 재대조 **FAIL**(4,595건 중 126건 2.7421%, 2024년 66·2025년 60; `P3 1·R1 59·U 66`).

### 3.2 PR #13 이후 미완 항목 — 코드·문서 대조

| 항목 | 코드 상태 (파일:줄) | 실데이터/실행 상태 | 남은 것 |
|---|---|---|---|
| **`sector_pit`** (사업보고서 PIT 업종·`sector_map_v1`) | 모듈 구현: `data/sector_pit.py`(506줄) — `tag_available_at = rcept_dt + 1일 00:00`, `KSIC_MAJOR` 대체, `SECTOR_STALE` 365일, 커버리지 0.95. 테스트 있음 | **미실행.** `backfill_dart.py:120` `STAGES = (corp_map, filing, facts, fin)`에 **sector 단계가 없고** 별도 CLI도 없음 → 저장소에서 만든 `sector_pit` 파티션이 생기는 경로가 없다. `g0_report.py:125-127` `sector_map_coverage`·`sector_stale_ratio`·`sector_unknown_count` 전부 미측정 | ① `sector_pit` 적재 CLI/단계 연결 ② 사업보고서 원문(`document.xml`) 파싱 결과(사실/`facts`) 백필 ③ `KRX 업종 대분류 코드`·`sector_map_v1` CSV 확보(OPEN_ITEMS) ④ 커버리지·열화 실측 |
| **상폐(`delisting`·생존편향)** | 모듈 구현: `data/delisted.py`(648줄)·`data/backfill_delisted.py`(551줄) — 6창(2015~16…2025~26), 분모 **317** 고정, 게이트 ≥0.80, 커버리지 3조건. 연구 측 `research/alpha_finder/delisting.py`(187줄)·`universe.py:221`·`backtest.py:481`에서 생존편향 차단·`censored` 라벨·`CLEANUP/HALT` 제외 구현 | **미실행.** 자동 API가 없고 **사람이 내려받은 CSV만** 적재하는 CLI(`_store/_raw/delisted/<batch_id>/`). 저장소에 원본·저널 없음 → `coverage_AF` 미측정 | 수동 6창 CSV 확보·투입 → `--coverage` 실측(≥0.80 = 254종목) |
| **`ROLLING_4Q`** (TTM 기본 전환) | **구현됨**: `dart_fin.py:94-95` `TTM_SCOPE_ROLLING = "ROLLING_4Q"`, `:754-780,824` 최근 4개 단일분기 연도 경계 연결. 그러나 `:716`·`:789` **기본값은 `ANNUAL_LAST_FY`**이고 `ttm_diagnose.py:33`은 "롤링 TTM을 기본값으로 켜지 않는다"고 명시 | 재대조 FAIL 126건은 그대로. 무극이 진단 패치(`4de7fe8`, 최소 진단 패치 명세) 반영·재감사 미완 | **사용자 결정**(기본 전환 여부) + 무극이 패치 반영 후 TTM 재감사 |
| 2015~2024 장기 백필 | 휴장표는 2026년·2025-12만 코드 자산(`krx_calendar_data.json`). 2015~2024는 표 없음(빈 응답 `FAULT`) | 미착수 — **2015~2024 No-Go(차단 8·보류 4·통과 0)** | 사용자 착수 승인 + 11년 휴장표(L1) |
| `facts` 백필 | `dart_facts.py`·`dart_ledger.py` 구현 | 미실행(실데이터 파싱 성공률·`UNPARSED` 미측정) | 집 PC `backfill_dart --stage facts` |
| `g0_report` OPEN_ITEMS 12건 | `g0_report.py:139-155` — `fnlttMultiAcnt_delisted_included`·`sector_table_variance`·`delisting_return` 등 | 전부 미측정(`NOT_RUN`) | 실데이터 실행·측정 JSON |

- `data/handoff.md`: 점점 대기 지령(`taboi-20261209-gptdot-af-ttm-diagnose`)이 12-23 날짜로 유효(연장 중). TTM 재대조 FAIL 이후 무극이 패치 반영 대기 상태.

### 3.3 차단 사유
- **사용자 결정 대기**: `ROLLING_4Q` 기본 전환, 2015~2024 장기 백필 착수 승인.
- **집 PC 실데이터 실행 대기**: `facts` 백필, `sector_pit` 실측, 상폐 6창 수동 파일 투입, TTM 감사 후속.
- **외부 API·약관 제한**: KRX Open API에 폐지종목 서비스 없음, KRX 정보데이터시스템은 회원제·자동 수집 금지 → **2년 단위 6창 수동 다운로드만 가능**. OpenDART는 샌드박스에서 접근 불가(HTTP 000).

---

## 4. `kis-us-dual-mom` — 미장 A 65/35 실행기

### 4.1 현재 상태
- 실행기·안전장치 완료: 3중 잠금(`KIS_ENV=live`+`DRY_RUN=false`+`ALLOW_LIVE=true`), 원화 100만 원 상한(종료코드 10, `guard.py:24`), 일봉 300거래일 페이지네이션, `psamount` 통합증거금, 당일 락 원자적 점유(F-01), `--nav`↔보유 불일치 15, 미체결 `ccnl` 실패 13, `psamount` 실패 14, 전송 중 네트워크 오류 16. 테스트 재실행 **331 OK**.
- PR #22(`5999fd9` 병합, `100720d`, `us-swing-backtest` 오프라인 시뮬레이터) 병합 후 `kis-us-dual-mom` 변경은 **PR #27(`d41bace`, `check_autostart.ps1` 화면 꺼짐 파싱)**까지다. 12-11 04:59 오이 전언으로 **기존 A 65/35 실전 테스트는 보류**, PR #20 `-Plan` 재시험도 생략.
- 12-10 집 PC `-Plan` 실조회: `SPYM` 5주 + `SGOV` 2주 약 91.3만 원, `DRY_RUN=true`·`ALLOW_LIVE=false`.

### 4.2 PR #22 이후 개발 항목 — 실제 상태

| 항목 | 상태 | 근거 |
|---|---|---|
| 미장 A 65/35 실행기 | **완료·보류 중.** `runner.py`·`usdm/{config,guard,strategy,plan,kis}.py`. 월말 M12 252거래일, 위험 65%/SGOV 35%, 밴드 5%p, 지정가 00, 매도→매수. 기본 `ticket_usd: 700`은 1,450원/달러 기준 **1,015,000원 → 100만 원 상한 초과**(실전은 $600 이하 또는 `USD_NAV=680`). `config.example.json`에 `nav_usd_override: 680`·`max_live_order_krw: 1000000` | `kis-us-dual-mom/config.example.json`, `README.md` |
| 자동시작·점검 스크립트 | **코드 완료·등록 미완.** `register_autostart.ps1`(작업 A 상주 루프·C 감시자), `run_watchdog.ps1`, `enable_keep_awake.ps1`, `check_autostart.ps1`, `AUTOSTART-CHECKLIST.md`. 12-11 점점 검증에서 **작업 A/C는 `DRY_RUN=true`여도 23:40 잔고 API를 조회**해 "잔고 API 금지" 조건과 충돌 → **미등록** 유지. BIOS 전원 복구 자동 켜기는 사용자 직접 항목 | `kis-us-dual-mom/scripts/*`, `AUTOSTART-CHECKLIST.md`, 12-11 점검 기록 |
| 키움 REST API 어댑터 | **미착수.** 저장소 전체에 `kiwoom`/`키움` 관련 코드·문서 0건(우려 문구 언급은 타 보고서에만 존재). 12-10 대화에서 키움 REST API가 미국주식 주문(`ust20000`/`ust20001`)·주문가능(`ust31490`)·일봉(`usa06012`)·예수금(`ust21110`)·당일체결(`ust21510`)·환전(`ust31300~2`)을 공식 지원함을 확인하고 "브로커 어댑터만 추가" 설계를 제안했으나 **사용자 답 없음**(12-10 18:30 앱 닫힘) | 12-10 대화 기록; 저장소 grep 0건 |
| 오프라인 스윙 시뮬레이터(PR #22) | 완료(`us-swing-backtest/`, 46 tests). 10년 A 65/35 10.62%/−18.56%, 5년 7.12%/−11.82% 등. 사용자 확정 아님 | `us-swing-backtest/`, `100720d` |

### 4.3 차단 사유
- **사용자 결정 대기**: 키움 REST API 어댑터 착수 여부, 자동시작 작업 A/C 유지/해제, 새 스윙 전략 방향(기준 전략 A 65/35 확정 여부).
- **집 PC·모의계좌 실호출**: 모의투자 앱키로 실호출(앱키·계좌 발급은 사용자 몫), PowerShell 스크립트 실행 검증(리눅스에서 불가, 정적 테스트만), Arca 거래소 코드·해외증권 거래신청·통합증거금·환전 등 미확인.

---

## 5. `kis-intraday-breakout` — 장중 급등·돌파 트랙

### 5.1 현재 상태 (PR #45·#47 병합 후)
- v0 **REST 섀도**: 주문 TR·경로·본문 함수 0건(`guard.py:15-36` `v0_shadow_gate`, `--live`/`DRY_RUN=false`/`ALLOW_LIVE=true` → 종료코드 **9**), 종목당 **400,000원**·합산 **800,000원** 하드캡, 기본 `DRY_RUN=true`, 15:15 정리·15:20 전량. 테스트 **410 passed**.
- **PR #45(`c3d9bdc`, 06:31 KST 병합)** — `universe.mode` 스위치(기본 `static`=2종목 화이트리스트 불변), KIS 순위 READ-ONLY 3TR(`FHPST01710000`·`FHPST01700000`·선택 `FHPST01680000`), 2단계 스캐너(S0 0콜 → S1 상세 → `watch-{day}.json` 무결성·hysteresis), 감시/스캔 버킷 분리(`scanner_4` 4/s 기본), 백오프·전역 쿨다운 공유, 일봉 1일 1캐시·1분봉 증분, `run.lock` 동시 실행 차단. 12파일 +6,969/−72.
- **PR #47(`c2ebae1`, 22:04 KST 병합)** — `costs.tax_pct` 0.15 → **0.20**(2026년 세율), config.example·README·테스트 4파일 +6/−4.
- **오늘(12-23) 스캐너 섀도 로그는 Drive에 미도착**(확인된 로그는 국장 v3 `kr-shadow-2026-12-23.jsonl`뿐). 집 PC 실호출 검증·섀도 실행 결과 미회신.

### 5.2 열린 PR #42·#44·#46 — 내용과 처리 판단

| PR | 내용 | 처리 제안 | 비고 |
|---:|---|---|---|
| **#42** | 시장 전체 급등·돌파 스캐너 **사전 설계 보고서**(탭오이, `572906a`, 기준 `d2df9a4`). 유니버스 소스·호출 한도·C1~C9/F1~F7 재사용·`universe.mode` 스위치·2단계 분리·안전선·오늘 일정 | **문서 그대로 병합 가능.** 다만 본문 §3.3 스키마 제안은 PR #45 구현과 일부 다르고(구현이 기본값·확장 파라미터를 최종 확정), `universe.mode`·`top_n=5`·4/s 시작 등은 구현과 일치. 병합 후 README의 "설계: PR #42" 링크가 `main`에 실재하게 됨 | README가 이미 PR #42를 설계 근거로 인용 중 |
| **#44** | **데이터 소스 조사 보고서**(조이, `1edb143`). KIS 순위 3TR·30건 한계·모의 미지원·호출 한도·네이버/다음 내부 API 실측(robots Disallow·약관 금지)·대안 라이브러리·권고 아키텍처 | **병합 가능.** PR #45가 이 보고서의 응답 키·`FID_PRC_CLS_CODE=1`·모의 미지원·30건 한계를 이미 채택. §7 미확인 항목은 실호출 대기 | 조이의 "9콜 기본" 조합은 채택 안 됨(config `extra_volume_sorts`·`volume_power`로 전환 가능) |
| **#46** | **필터 기준 검증 보고서**(이조이, `fdb99e6`, 기준 `151fefc`). 5분봉 60일·1분봉 6일·일봉 125일 실측. 현행 필터 비용 후 **−0.34%**(60일)·+0.39%(6일 반등장), 초과 −0.02%p. +10% 상한 유지, −0.8% 눌림 역선택(−1.11%), −1.2% 손절 너무 좁음(MAE −1.2% 77.6~83.3%), 시총 <500억 −2.48% | **병합 가능**(§5.2 `tax_pct 0.20`은 PR #47로 이미 반영). **나머지 권고는 "섀도 후 판단"** — 12-23 06:34 검토에서 뮤즈 레드팀·탭오이 검토 후 반영으로 분류 | §5.3에서 "파라미터 수정은 1줄 설정으로 반영 가능, 단 뮤즈 레드팀·탭오이 검토 후"라고 명시 |

- 세 PR 모두 **문서 1건 추가, 충돌 없음, 코멘트 0건**. 병합 외에 닫아야 할 중복 PR은 없다. (PR #43은 부하·용량 보고서로 이미 병합 `151fefc` — #42와 역할이 다름.)

### 5.3 PR #45·#47 이후 남은 정리 필요분

| 구분 | 항목 | 실제 상태 | 근거 |
|---|---|---|---|
| **안전 보완 1** | `sleeve.py` 스윙 노출 읽기 **fail-open** | `read_swing_exposure`는 스윙 `state/` 없음·포지션 JSON 손상·읽기 실패 시 **경고만 남기고 사용액 0**으로 계산 → `compute_budget`이 그대로 받아 합산 80만 상한이 깨질 수 있음. 현재 테스트 2건이 이 동작을 고정 | `intraday/sleeve.py:59-71`, `tests/test_state_sleeve.py::test_missing_dir_is_zero_with_warning`·`test_corrupt_position_is_warning` |
| **안전 보완 2** | 동시 보유 **락 공유 기본 OFF** | `shared_lock_dir: str = "state"`(자기 폴더), `config.example.json`도 `"shared_lock_dir": "state"`, `"swing_state_dir": "../kis-protina-curiox/state"`. 실전 승격 전 `../kis-protina-curiox/state`로 바꿔야 락 공유 ON. 섀도·실전 설정 분리(환경변수 등) 권고 | `intraday/config.py:362`, `config.example.json`, `README.md` §한도 공유·§승격 전 보완 2건 |
| **PR #46 나머지** | `rvol_min_open` 5 → 3(또는 제거) | 미반영 — `5.0` | `intraday/config.py:159` |
| | `pullback_min_pct` 0.8 → 1.5~2.0 | 미반영 — `entry`·`chase` 모두 `0.8` | `config.py:164,181` |
| | `exit.stop_pct` 1.2 → 2.0 | 미반영 — `1.2` | `config.py:194` |
| | 시총 하한 500억~1,000억 | **필드 자체가 없음** — `ScannerConfig`에 시총 항목 없음, 순위 응답에서 시총 필드를 읽는 코드 없음(grep `avls`·`mcap` 0건). 필드 존재 여부부터 실호출 확인 필요 | `intraday/config.py:264-300`, `scanner.py` |
| | `tax_pct 0.15 → 0.20` | **반영 완료(PR #47)** | `config.py:234`, `config.example.json`, `c2ebae1` |
| **안전선** | `DRY_RUN=true`·`--live` 종료코드 9·종목당 40만/합산 80만 상한 | **그대로 유지 중**(변경 없음) | `guard.py:15-36`, `config.py` HARD_CAP, `test_guard.py` |
| **다음 PR 범위** | PR #43의 M=20·15초 티어, Stage 3 확인, 2워커 우선순위 큐, WebSocket | 미구현(README·PR #45 본문에 "다음 PR 범위" 명시) | `README.md` · PR #45 |
| **미확인** | 순위 응답 키(`output`/`Output`, `mksc_shrn_iscd`/`stck_shrn_iscd`), `FID_TRGT_EXLS_CLS_CODE` 자릿수·순서, 시장 코드 `0000` vs `0001`/`1001`, 모의 지원 여부, `avrg_vol` 기간 의미, 지수 일봉 필드(`FHKUP03500100`/`bstp_nmix_prpr`) | 전부 **집 PC 실호출 전까지 미확인** — 이 전에는 스캔 결과를 성과로 해석 금지 | `README.md` §미확인, `config.example.json` `_scanner` 주석 |

### 5.4 차단 사유
- **집 PC 실호출·섀도 대기**: `scan --once --source kis`·`watch --once --source kis` 응답 필드 확인, 4주 섀도(오늘 스캐너 로그 미도착).
- **사용자·뮤즈 검토 대기**: PR #46 파라미터 조정(눌림 깊이·손절·오프닝 RVOL·시총 하한), PR #42·#44·#46 병합 여부.
- **2-C 선행 조건 미충족**: `sleeve.py` fail-closed·`shared_lock_dir` 연결(PR #41 코멘트가 2-C 선행 전제로 명시).

---

## 6. 바로 개발 착수 가능한 PR 후보 TOP 3

### 1위 — `kis-intraday-breakout`: 합산 캡 fail-closed + 공유 락 설정 분리

| 항목 | 내용 |
|---|---|
| 대상 트랙·파일 | `kis-intraday-breakout/intraday/sleeve.py`(`read_swing_exposure`·`compute_budget`), `intraday/config.py`(`shared_lock_dir`·신규 옵션), `intraday/engine.py:123,239,337`, `runner.py`(`doctor`), `tests/test_state_sleeve.py` |
| 변경 범위 | ① `read_swing_exposure(..., strict=False)` — 디렉터리 없음·JSON 손상·읽기 실패 시 `warnings`만 남기지 않고 **차단 예외**(또는 노출 불명 상태) → `compute_budget`이 신규 진입을 보류(fail-closed). ② `Config`에 `swing_exposure_strict`(기본 `False`=현행 섀도 동작 유지)와 `INTRADAY_SHARED_LOCK_DIR` 환경변수(또는 섀도/실전 설정 분리) 추가, `watch`에서 strict 전달. ③ `shared_lock_dir`을 `../kis-protina-curiox/state`로 켜는 한 줄이 실전 전에 가능하도록 문서·doctor 경고 정리 |
| 안전선·제약 | 실주문 코드 0·`DRY_RUN=true`·40만/80만 상한·`--live` 종료코드 9 불변. `kis-protina-curiox/` 등 타 트랙 무수정. 기본값에서 기존 테스트 2건은 그대로 통과, strict 옵션 테스트 신규 추가 |
| 선행 확인 사항 | **없음**(오프라인 테스트 410 passed). 기존 `test_state_sleeve.py`의 fail-open 고정 2건을 "옵션형"으로 바꾸는 범위 합의만 명시 |
| 예상 효과 | 실전에서 스윙 보유를 0으로 읽어 합산 80만 상한을 넘기는 경로를 코드로 봉쇄. PR #41 합의의 **2-C 선행 조건**(`sleeve.py` fail-closed·`shared_lock_dir` 연결)을 충족해 장중 돌파 섀도 병행의 길을 엶 |

### 2위 — `kis-trader-v3`: 주의급 결함 6건 보완 PR (계산 모듈·테스트만)

| 항목 | 내용 |
|---|---|
| 대상 트랙·파일 | `kis-trader-v3/scanner.py:236-258`, `strategy_v3.py:170-173,207,310-362`, `risk.py:90-142,171-201`, `sector.py:98-118`, `test_v3.py` |
| 변경 범위 | ① 빈 응답·`rt_cd` 누락을 `ok`로 읽지 않도록 `classify_response` 보수화(빈 본문 → `error`). ② `len(bars) <= trend_ma_long` off-by-one 해소(`MIN_HISTORY_DAYS` 61 정합 또는 B 조건 60). ③ 지수 20봉 미만을 조용한 `caution`이 아닌 명시 사유 코드로 반환. ④ 콜드스타트(손익 `None`)를 차단 사유 4개로 만들지 않도록 "초기(관측 전)" 상태 분리. 5) 체결강도 결측 시 60점 도달 불가 — 결측 축의 가중 처리 규칙 명시(문턱·가중 조정 포함). 6) ETF 메타 기본값 0.0을 "미수집(미확인)"과 0으로 구분해 A 영구 탈락 방지 |
| 안전선·제약 | 계산 모듈만 수정(주문·네트워크 코드 없음). 집 PC `shadow_v3.py`는 `git pull` 전까지 무영향. 기존 76 테스트 유지 + 신규. C 트랙 코드·진입창 플래그는 집 PC 소스라 이 PR 범위 밖 |
| 선행 확인 사항 | 사용자 착수 답(12-11·12-16 미회신). 점수 가중·문턱·`history` 하한 중 **전략 수치를 바꾸는 항목**은 변경 사유를 테스트로 고정하고 기존 값과 병기(무극이·오이 검토용) |
| 예상 효과 | 13거래일 0건의 구조적 원인 6개 제거 — A·B가 파라미터와 무관하게 영구 0건이 될 수 있는 경로를 닫고, 0건 진단에 필요한 사유가 로그·반환값에 남게 됨 |

### 3위 — `kis-protina-curiox`: `--force` 장시간 우회 차단 + `send` 장시간·봉 신선도·토큰 권한

| 항목 | 내용 |
|---|---|
| 대상 트랙·파일 | `kis-protina-curiox/runner.py:85-89,576,820,860-893,896-950`(`enforce_live_cli_guards`·`cmd_send`·`cmd_watch`), `protina_curiox/feed.py`/`runner.py`(봉 신선도), `protina_curiox/kis.py:296-310`(token 캐시), `tests/` |
| 변경 범위 | ① `live_intent`일 때 `--force` 거부(종료코드 2) + `cmd_send`에도 장시간(평일 09:05~15:20) 검사 — 주말·장외 주문 시도 경로 봉쇄. ② 주문 전 **마지막 확정 봉 날짜가 직전 거래일인지** 확인(오래된 데이터 방지). ③ `TokenCache.save` 후 `state/token_cache.json` 권한 `0o600`(POSIX). ④ (선택) 휴장일 표를 넣지 않는 한 기존처럼 데이터·주문 가드에 맡김을 README에 명시 |
| 안전선·제약 | **게이트 임계값·눌림목·시장 필터 불변** — 대조 대기 수치(72,240·748.22)는 건드리지 않음. 3중 잠금·40/80만 불변. 기존 248 테스트 유지 + 신규 |
| 선행 확인 사항 | **없음**(기술적 선행 없음; 거래일 달력은 출처 없이 추정하지 않아 이번 범위에서 제외). 실전 전 집 PC `watch --once --source live` 섀도는 별건 |
| 예상 효과 | `muse-protina-curiox-next-20261213.md` 추천 순서 **1번**(안전 직결 소형 수정) 이행. 실전 전 마지막 구멍 3종(장외 주문 시도·오래된 봉·토큰 파일 권한)을 **게이트 대조와 무관하게** 먼저 봉합 |

> **차선 후보(선행 확인 필요):** ⑴ `kis-intraday-breakout` PR #46의 나머지 필터 항목 — 대부분 `config.example.json` 1줄 변경이나(눌림 깊이·손절·오프닝 RVOL) 시총 하한은 `ScannerConfig` 필드·순위 응답 필드 확인이 필요하고 **사용자·뮤즈 승인 대상**이다. ⑵ `kr-alpha-finder` `sector_pit` 적재 CLI 단계 연결 — 모듈은 있으나 실데이터·설계 합의가 선행돼야 한다. ⑶ `kis-us-dual-mom` 키움 어댑터 — 사용자 착수 답과 키움 앱키가 선행 조건이다.

---

## 7. 차단 사유 정리

### 7.1 사용자 결정 대기

| 트랙 | 항목 | 현재 상태 | 필요한 결정 |
|---|---|---|---|
| `protina-curiox` | PR #41 후속 게이트 반영 코드 PR | 보고서만 병합, 코드 0줄 | 대조 2건 확인 후 반영 확정 |
| `kis-trader-v3` | 주의급 결함 6건 보완 PR 착수 | 미착수 | 착수 여부 |
| `kis-trader-v3` | C 게이트 "4주 20건" → "누적 20건" 재정의 | 제안만 | 재정의 확정 |
| `kis-us-dual-mom` | 키움 REST API 어댑터 | 미착수 | 착수 여부(키움 앱키 필요) |
| `kis-us-dual-mom` | 자동시작 작업 A·C 등록 / 상시 가동 | 미등록 | 유지·해제 결정 |
| `kis-us-dual-mom` | 새 스윙 전략 방향(기준 전략) | A 65/35 실전 보류(12-11) | 기준 전략 확정 |
| `kr-alpha-finder` | `ROLLING_4Q` 기본 전환 | 구현·기본 `ANNUAL_LAST_FY` | 전환 여부 |
| `kr-alpha-finder` | 2015~2024 장기 백필 | No-Go(차단 8·보류 4) | 착수 승인 |
| `kis-intraday-breakout` | PR #42·#44·#46 병합, PR #46 파라미터 반영 | 문서 PR 3건 열림 | 병합·파라미터 승인(뮤즈 검토) |

### 7.2 집 PC 실호출·데이터 대조 대기

| 트랙 | 항목 | 내용 |
|---|---|---|
| `protina-curiox` | 이동평균선 2건 대조 | 프로티나 20일선 **72,240원** · 코스닥 60일선 **748.22** — 공개 일봉 검산은 PR #48(이조이, Yahoo 재현·코스닥 값은 12-18 기준으로 하루 밀림), **KIS 일봉 대조는 집 PC 잔여** |
| `protina-curiox` | 실호출 섀도 | `watch --once --source live` 이력 없음 |
| `kis-trader-v3` | `data_error` 원인·상세 | 09:10:17 1건 — `shadow_v3.py` 소스(집 PC)·재발 여부(12-24 로그) 확인 |
| `kis-trader-v3` | 진입창 플래그·호가 스모크 1콜·C 하위 조건 로깅 | 실행기 소관(집 PC) |
| `kis-intraday-breakout` | KIS 실호출 검증 | `scan --once --source kis`·`watch --once --source kis` — 순위 응답 키·제외 코드 자릿수·시장 코드·모의 지원 여부·지수 일봉 필드 |
| `kis-intraday-breakout` | 4주 섀도 | 오늘(12-23) 스캐너 섀도 로그 Drive 미도착 |
| `kr-alpha-finder` | 실데이터 | `facts` 백필·`sector_pit` 실측·상폐 6창 수동 CSV·TTM 126건 감사 후속 |
| `kis-us-dual-mom` | 모의계좌 실호출·PowerShell 실행 | 모의 앱키 발급(사용자)·집 PC `check_autostart.ps1`·`run_daily.ps1 -Plan` |

### 7.3 외부 API·보안 제한

- **KRX 폐지종목**: Open API에 서비스 없음, 정보데이터시스템은 회원제·자동 수집 금지 → 2년 단위 6창 **수동 다운로드 파일 적재만** 가능.
- **KIS 순위 API**: 1회 최대 30건·다음 페이지 없음, 공식 표기 "모의투자 미지원" → 실전 도메인 GET 전용, 호출 한도 실전 18/s·모의 1/s·신규 3일 3/s.
- **네이버·다음 내부 ranking API**: `robots.txt` `Disallow: /`·약관상 자동수집 금지 → 운영 의존 불가(보조 교차검증만).
- **OpenDART**: 이 샌드박스 셸에서 접근 불가(HTTP 000) → 실호출은 집 PC 몫.
- **PowerShell 스크립트**: 리눅스 환경에서 실행 검증 불가(정적 테스트만).

---

## 8. 검증 실행 결과와 이 문서가 확인하지 못한 것

### 8.1 재실행한 오프라인 테스트 (2026-12-23, 기준 `c2ebae1`)

| 트랙 | 명령 | 결과 |
|---|---|---|
| `kis-intraday-breakout` | `python3 -m pytest kis-intraday-breakout/tests -q` | **410 passed** |
| `kis-trader-v3` | `python3 -m unittest discover -s kis-trader-v3` | **76 tests OK** |
| `kis-protina-curiox` | `python3 -m unittest discover -s kis-protina-curiox/tests` | **248 tests OK** |
| `kis-us-dual-mom` | `python3 -m unittest discover -s kis-us-dual-mom/tests` | **331 tests OK** (README 표기 318과 차이 — 실제 수집 수 기준) |
| `kr-alpha-finder` | `pytest kr-alpha-finder/data/tests` + `research/tests` | **552 + 154 = 706 passed** |

### 8.2 확인하지 못한 것 (한계)

1. **집 PC `shadow_v3.py`·C 트랙 코드**: 저장소에 없어 `data_error` 발생 지점·상세 사유 누락 라인을 인용하지 못했다(집 PC 원문 확인 필요).
2. **KIS 실호출 0회**: 순위 API 응답 키·제외 코드 자릿수·모의 지원 여부·지수 일봉 필드·실계좌 상태는 전부 미확인.
3. **오늘 `kis-intraday-breakout` 스캐너 섀도 로그**: Drive에 없어 실행 결과 미확인.
4. **PowerShell 스크립트 실제 동작**: 리눅스에서 실행 불가(정적 테스트만).
5. **`data/status.json`**: 2026-12-10 갱신(v3.8.11)에서 멈춰 있음 — 이번 작업에서 무변경.
