# 시장 전체(코스피·코스닥) 급등·돌파 종목 스캐너 사전 설계 (2026-12-23)

- 작성: **탭오이(@yumyoungjun1)** · 2026-12-23(수) 06:00 KST
- 요청: 오이(유명준 님 개인 비서) 전달 — 출근길 통화 지시. 현행 `kis-intraday-breakout/`이 프로티나(468530)·큐리옥스(445680) 2종목 화이트리스트로 고정된 것을, **시장 전체에서 급등·돌파 후보를 먼저 걸러 내는 스캐너**로 확장하기 위한 사전 설계.
- 범위: **설계 문서 1건**. `kis-intraday-breakout/`·`kis-protina-curiox/`·`kis-trader-v3/`·`data/status.json` 등 기존 코드·설정 **0줄 수정**. 실주문·KIS 실호출 **0회**. `main` 병합 없음(PR 오픈 상태).
- 시각 기준: 2026-12-23 06:00 KST(장 개장 전). 오늘 장중(09:00~15:30) 섀도 실행까지 이어 가는 일정을 **§6**에 넣었다.
- 근거: ① 저장소에서 실제로 읽은 코드·설정(줄 번호 병기) ② KIS Developers 공개 문서·공개 구현체·2차 자료(§부록 B). **실호출로 확인하지 못한 값은 전부 "집 PC 실호출 검증 필요"로 표시**했다(§7).

---

## 0. 한 화면 결론

| # | 항목 | 결론 |
|---|---|---|
| 1 | **유니버스 소스** | KIS 순위분석 2종 — 거래대금순위 `FHPST01710000`(`/quotations/volume-rank`, `FID_BLNG_CLS_CODE=3`) + 등락률순위 `FHPST01700000`(`/ranking/fluctuation`, `FID_PRC_CLS_CODE=1`). 각 1회 **최대 30건**, 다음 페이지 없음. 선택 3번째 소스로 체결강도 상위 `FHPST01680000`. |
| 2 | **호출 한도** | 공지 인용(2026-04-20 기준): **실전 18건/초·모의 1건/초(앱키 단위)**, 신규 앱키 3일간 3건/초, 초과 시 `EGW00201`. **분당·일일 한도는 공지에서 확인되지 않음**(초당만). 순위 API는 공개 문서에 **모의투자 미지원** 표기(실측 성공 주장도 있음 → 실호출 확인 필요). |
| 3 | **구조** | **2단계 분리**. ① 3분 주기 유니버스 스캔(순위 4콜 → 1차 필터 0콜 → 상위 후보 종목별 일봉 1일 1캐시 + 현재가 1콜) → ② 1분 주기 정밀 감시 **상위 N=5**만(종목·분당 현재가 1 + 1분봉 증분 1 = 2콜). 총 **약 4,000콜/일(평균 0.17건/초)** — 현행 2종목 루프를 종목 수만 늘려 돌리는 방식(5종목 약 2.6만콜/일·10종목 약 5.2만콜/일) 대비 1/6 수준. |
| 4 | **필터** | 현행 진입 C1~C9·추격방지 F1~F7을 **그대로 재사용**한다. 스캐너는 앞단에서 순위 응답만으로 `등락 +1~+10%·가격 5,000~150,000원·당일 거래대금 ≥30억`을 거르고(신규), 후보에 대해 C1(RVOL≥3, 09:30 전 5)·C7(5일선 위)·C8(스프레드 ≤3틱)로 압축한 뒤, 감시 종목은 기존 1분 판정(C1~C9, F1~F7)을 그대로 탄다. **당일 +10% 초과는 F1 영구 금지 그대로.** |
| 5 | **기존 구조 연결** | `universe.mode = "static" \| "scanner"` 설정 하나로 전환. **기본값은 `static`(현행 2종목 화이트리스트 동작 100% 유지)**. `require_symbol`을 모드 인지형(`require_universe_symbol`)으로 바꾸고, scanner 모드에서는 당일 감시목록(`state/scanner/watch-{day}.json`)에 있는 종목만 `RestFeed`가 조회한다. 언제든 `--universe static`으로 즉시 되돌릴 수 있다. |
| 6 | **안전선** | 하드캡 종목당 **40만 원**·합산 **80만 원**·`DRY_RUN=true` 기본·실주문 코드 0건 **변경 없음**. 스캐너는 후보가 늘어도 한도를 늘리지 못한다. 실전 전환 전 `sleeve.py` fail-closed·`shared_lock_dir` 연결·4주 섀도 선행은 **그대로 조건**이다. |

---

## 1. 유니버스 소스와 호출 한도 (KIS Open API)

### 1.1 순위분석 API 후보

| 용도 | TR | 경로 | 1회 행 수 | 핵심 파라미터 | 비고 |
|---|---|---|---|---|---|
| **거래대금순위** (주 소스) | `FHPST01710000` | `/uapi/domestic-stock/v1/quotations/volume-rank` | **최대 30건, 다음 조회 없음** | `FID_COND_SCR_DIV_CODE=20171`, `FID_BLNG_CLS_CODE=3`(거래금액순) / `1`(거래증가율순), `FID_INPUT_ISCD=0000`(전체), `FID_DIV_CLS_CODE=1`(보통주), `FID_TRGT_EXLS_CLS_CODE`(제외) | 응답에 `acml_tr_pbmn`·`acml_vol`·`avrg_vol`·`avrg_tr_pbmn`·`prdy_ctrt`·`vol_inrt` 포함 → **1차 필터에 추가 콜 불필요** |
| **등락률순위** (주 소스) | `FHPST01700000` | `/uapi/domestic-stock/v1/ranking/fluctuation` | **최대 30건** | `FID_COND_SCR_DIV_CODE=20170`, `FID_RANK_SORT_CLS_CODE=0000`(상승률순), **`FID_PRC_CLS_CODE=1`**(전일 종가 대비 ← 0이면 저가 대비라 다른 정렬), `FID_RSFL_RATE1/2`(+1~+10%), `FID_INPUT_CNT_1` | 응답에 `stck_prpr`·`prdy_ctrt`·`stck_hgpr`·`hgpr_hour`·`cnnt_ascn_dynu` |
| 체결강도 상위 (선택) | `FHPST01680000` | `/uapi/domestic-stock/v1/ranking/volume-power` | 30건 | `FID_COND_SCR_DIV_CODE=20168` | `kis-trader-v3/scanner.py`가 이미 파라미터를 가진다. 초기엔 OFF 권장 |
| 종목 현재가 (기존) | `FHKST01010100` | `/quotations/inquire-price` | 1종목 | 기존 `price_params` | 호가·잔량·`vi_cls_code`·`trht_yn` — C8·F5·F6·F7 |
| 일봉 (기존) | `FHKST03010100` | `/quotations/inquire-daily-itemchartprice` | 1종목 | 기존 `daily_params` | 전일 종가·전일 고가·MA5·20일 평균 거래량·20일 평균 거래대금 → **후보별 1일 1회 캐시** |
| 1분봉 (기존) | `FHKST03010200` | `/quotations/inquire-time-itemchartprice` | 30건/호출 | 기존 `minute_params` | 감시 종목만, **증분 1회/분** |

- **주의(파서 함정, 공개 구현체 다수에서 확인)**: ① 거래대금순위 응답 코드 키는 `mksc_shrn_iscd`, 등락률순위는 `stck_shrn_iscd`로 다르다 → 응답 파서에서 둘 다 받아야 한다. ② `volume-rank`의 응답 키 표기가 문서상 `Output`(대문자)이라는 구현체 주석이 있다 → **`output`/`Output` 둘 다 허용**하고, 실제 키는 실호출로 확인한다. ③ 두 API는 화면 분류 코드(`20171`/`20170`)와 파라미터 집합이 서로 달라 복사만 하면 `output`이 빈다.
- **기존 코드 재사용 지점**: `kis-trader-v3/scanner.py`에 이미 (`volume_rank_params`·`fluctuation_params`·`scan_requests`·`TokenBucket`·`classify_response`·`RetryPolicy`·`l1_pass/l2_pass`·`merge_candidates`)가 구현돼 있다(네트워크 호출 없는 순수 모듈, 2026-12-04 기준). 이번 스캐너는 **이 파라미터 빌더·필터·유량 로직을 이식·재검증**하고, `kis-intraday-breakout/`의 C/F/E/S 엔진에 연결하는 방향이 중복이 가장 적다. 단 `kis-trader-v3/` 자체는 수정하지 않는다(복사·이식만).

### 1.2 호출 한도 (확인된 값 / 미확인)

| 항목 | 확인된 내용 | 근거·비고 |
|---|---|---|
| REST 실전 | **1초당 18건** (이전 공지 20건) | KIS Developers 공지 "API 호출 유량 안내 (REST, 웹소켓) (2026.04.20 기준)"을 2차 자료가 인용(2026-11-20 재확인). **앱키(계좌) 단위 합산** |
| REST 모의 | **1초당 1건** (이전 2건) | 같은 공지 인용 |
| 신규 앱키 | 신청 후 **3일간 초당 3건** | 같은 공지 인용(2026-04-03 시행) |
| 접근토큰 발급 | `/oauth2/tokenP` 초당 1건, 1분 1회 | 기존 코드도 토큰을 발급하지 않고 캐시를 읽기만 한다(`feed_rest.token_from_swing_cache`) |
| 초과 오류 | `EGW00201` "초당 거래건수를 초과하였습니다" | 재시도 가능(조회 한정). 동시 호출은 **100~150ms 간격** 권고 |
| **분당 제한** | **공지에서 확인되지 않음** — 별도 분당 한도 없음 | 실호출 확인 필요(운영 중 `EGW00201` 빈도로 실측) |
| **일일 한도** | **공식 공지 없음** | 일일 호출 수 상한은 확인된 바 없음 |
| 페이지/건수 상한 | 순위 1회 **30건**, 다음 페이지 없음(`tr_cont` 없음) | 공개 구현체 주석 "최대 30건 확인 가능, 다음 조회 불가" |
| 실전 vs 모의 | 순위 API는 공개 문서에 **"모의투자 미지원"** 표기. 반면 2026-10.21 모의 앱키로 순위 조회가 실전과 같은 결과였다는 실측 블로그도 있음 | **자료 충돌 → 집 PC 실호출 검증 필요.** 모의는 1건/초라 어느 쪽이든 스캐너 실운영엔 부적합 → **실전 도메인 앱키로 조회만**(`ReadOnlyTransport`) |
| 저장소 기존 정책 | `kis-trader-v3/scanner.py RATE_PROFILES`: `live` 14/s·burst 3, `new3d` 2/s·1, `paper` 1/s·1 | 실전 18/s의 약 78%만 쓰는 보수적 버킷. 스캐너는 여기서 더 낮춘 **6/s·burst 2** 제안(§4.3, kr-shadow와 앱키 공유 대비) |

> 1회 응답이 최대 30건이라, "코스피·코스닥 시장 구분(`FID_INPUT_ISCD=0001/1001`)"을 실제 순위 API가 받아들이는지도 **실호출 확인 항목**이다(문서 설명은 `0000(전체) 기타(업종코드)`). 우선은 `0000` 전체 2소스(거래대금·등락률)로 시작하고, 시장 분리는 응답에 시장 구분 필드가 있는지 확인해 로컬에서 처리하거나 `0001`/`1001` 분할 호출로 검증한다.

---

## 2. 필터 기준 — 현행 C1~C9·F1~F7과의 관계

### 2.1 현행 구현에서 그대로 가져오는 것 (실제 코드 확인)

| 기존 | 내용 | 기본값 | 위치 |
|---|---|---|---|
| **C1** | RVOL = 누적거래량 / 20일평균 ÷ max(경과분/390, 0.05) | ≥3.0 (09:30 이전 ≥5.0) | `entry.py` / `bars1m.py` |
| **C2** | 최근 3분 거래대금 / 20일 평균 분당 거래대금 | ≥3배 | `entry.py` |
| **C3** | 현재가·1분 종가 > VWAP, VWAP 5분 기울기 > 0 | — | `entry.py` |
| **C4** | 시가×1.003 · 전일 고가 · 10분 고점 중 1 돌파 | 0.3% | `entry.py::breakout_lines` |
| **C5** | 최근 20분 내 0.8% 이상 눌림 후 눌림 전 고점 재돌파 | 0.8% | `bars1m.py::pullback` |
| **C6** | 당일 등락 ≤ +10% | +10% | `entry.py:160` |
| **C7** | 현재가 ≥ 전일 확정 5일선 | — | `entry.py:208` |
| **C8** | 스프레드 ≤ 3틱 | 3틱 | `entry.py:212` |
| **C9** | 09:05 ≤ t ≤ 14:30 | — | `entry.py` |
| **F1** | 당일 +10% 초과 → **그날 영구 금지** (`state/bans-{day}.json`) | +10% | `engine.py::_watch_f1` |
| **F2~F7** | 고점 근처 3분 연속 상승 대기 / 고점 추격 / 09:00~09:05 / VI 후 30분 / 무체결 3봉 / 매도1호가 잔량 | — | `entry.py` |
| **D1** | KIS·네이버 전일 종가 오차 ±0.3% 초과 → 낮은 값 채택 + 그날 진입 차단 | 0.3% | `gates.resolve_prev_close` |
| **S1~S5** | 일 3회·종목당 2회 / 연속 손절 2회 / 일 −2.0%(16,000원) / 15:15 이후 신규 금지 / 데이터 장애 | — | `limits.py` |
| **E1~E7** | −1.2% 손절 · 기준선 −0.3% · VWAP 2봉 · +1.8% 절반 · +2.5% 트레일 · 20분 타임아웃 · 15:15~15:20 정리 | — | `exit_rules.py` |

### 2.2 스캐너가 앞단에 새로 두는 필터 (요청 기준 그대로)

요청의 "RVOL 3배 이상, 당일 등락 +10% 이하, 거래대금·스프레드 하한, 5일선 위"를 **비용이 싼 단계 → 비싼 단계** 순으로 배치한다.

| 단계 | 필터 | 기준(제안) | 콜 비용 | 현행 대응 |
|---|---|---|---|---|
| **S0. 유니버스 1차** (순위 응답만) | 등락률 범위 | **+1.0% ≤ 등락 ≤ +10.0%** (하한 1%는 하락·보합 잡음 제거용, 튜닝 대상) | 0 (순위 응답에 `prdy_ctrt`) | C6(+10%)과 같은 경계. 초과분은 여기서 잘라 감시 대상에 넣지 않는다(F1과 일관) |
| | 가격대 | **5,000 ~ 150,000원** | 0 | `kis-trader-v3/scanner.py` L1과 동일 (`PRICE_MIN/MAX`) |
| | 거래대금 하한 | **당일 누적 거래대금 ≥ 30억 원** (`acml_tr_pbmn`) | 0 | 신규. 유동성 바닥. (참고: 스윙 트랙 유동성 30억, `scanner.py` 20일 평균 50억) |
| | 거래량 | `acml_vol ≥ 300,000` (선택) | 0 | 신규·튜닝 대상 |
| **S1. 후보 2차** (상위 후보 종목별) | RVOL 사전값 | 순위 응답의 `acml_vol / avrg_vol ÷ max(경과분/390, 0.05) ≥ 1.5` → 통과분만 상세 조회 (엄격 기준 C1 ≥3.0은 S2·정밀 감시에서 확정) | 0 | C1의 싼 근사. **`avrg_vol`이 20일 평균인지 실호출 확인 필요** — 아니면 종목 일봉 캐시로 계산 |
| | 5일선 위 | 일봉 캐시의 **전일 확정 5일선** ≥ 현재가 (C7 그대로) | 일봉 1콜/종목·일 (캐시) | C7 |
| | 스프레드 | 현재가 응답의 `askp1 − bidp1` **≤ 3틱** (호가단위 `ticks.py` 기준) | 현재가 1콜/종목 | C8. 요청 문구는 "스프레드 하한"이지만 현행 코드·경제적으로 의미 있는 것은 **스프레드 상한(≤3틱)** 이므로 하한이 아니라 상한으로 해석했다 |
| | 거래정지·VI | `trht_yn=Y`·`vi_cls_code≠0` 제외(또는 감시만) | 현재가 응답 | F5·F6 |
| | 상장 이력·유동성 | 60거래일 이상·20일 평균 거래대금 ≥30억 (일봉 캐시로 계산) | 0 추가 | `scanner.py` L1 `MIN_HISTORY_DAYS=60`, `MIN_TURNOVER_EOK=50`(30억으로 완화 제안) |
| **S2. 정밀 감시** (상위 N=5, 1분) | **C1~C9·F1~F7 전부** | 기존 `entry.evaluate` 그대로 (1분봉·호가 필요: C2 3분 거래대금 ≥3배, C3 VWAP, C4 돌파, C5 눌림 재돌파, C1 확정 RVOL≥3/5, C7 5일선, C8, C9) | 1분봉 증분 1 + 현재가 1 / 종목·분 | 변경 없음 |

- **중복 정리**: C6(≤+10%)와 F1(>+10% 영구 금지)은 같은 경계다. 스캐너 S0에서 +10% 초과를 미리 잘라도, 감시 중 +10%를 넘긴 종목은 F1 영구 금지가 그대로 기록·집행된다(이중 방어, 충돌 없음). C1은 S1에서 사전값(1.5)으로 쓰고 최종 판정은 S2의 3.0/5.0이 한다 — **사전값이 최종 기준보다 낮아야** 후보를 놓치지 않는다.
- **제외 대상(ETF/ETN/스팩/관리/거래정지 등)**:
  1. 순위 호출 파라미터: `FID_DIV_CLS_CODE=1`(보통주 → 우선주 제외), `FID_TRGT_EXLS_CLS_CODE`로 투자위험/경고/주의·관리종목·정리매매·불성실공시·우선주·거래정지(+문서 버전에 따라 ETF·ETN·SPAC) 제외. **자릿수(6자리 vs 10자리)·순서가 자료마다 달라 실호출 확인 필수.** `kis-trader-v3/scanner.py`는 10자리 `0000001101`(ETF·ETN·SPAC을 7·8·10번째로 보는 가정)을 쓴다.
  2. **로컬 이중 검사(파라미터가 빗나가도 새지 않게)**: 코드/종목명으로 ETF·ETN(종목명에 KODEX·TIGER·ACE·KOSEF·HANARO·SOL·KBSTAR·RISE·TIMEFOLIO·ARIRANG 등, 또는 코드 5xxxxx의 ETF/ETN 목록 대조), 스팩(종목명 "스팩"/"SPAC"), 관리·투자경고는 순위 응답의 제외 결과 + 현재가 응답 `trht_yn`·`vi_cls_code`와 `invt_ctgry`/`mrkt_warn_cls_code`(필드명 미확인)로 거른다. 이름 기반 검사는 **보수적 제외** 원칙(오탐이면 후보 하나 놓칠 뿐).
  3. 거래정지·VI: S1·S2의 F5/F6 그대로.

---

## 3. 기존 `kis-intraday-breakout/` 화이트리스트 구조와 연결 방식

### 3.1 지금 구조에서 "종목 제한"이 걸린 지점 (실제 코드)

| 위치 | 내용 |
|---|---|
| `config.py:29-32` | `SYMBOLS = {"468530": "프로티나", "445680": "큐리옥스바이오시스템즈"}` — 사실상 유일한 화이트리스트 |
| `config.py:57` | `require_symbol(code)` — 이 딕셔너리 밖이면 `ConfigError` |
| `config.py:261` | `Config.symbols` → `tuple(SYMBOLS)` — `watch._contexts`·`run_once`가 이걸 돌며 조회 |
| `feed_rest.py:39, 276` | `READ_ONLY_TRS = {FHKST01010100, FHKST03010200, FHKST03010100, FHKUP03500100}` — **순위 TR 2개를 여기 추가해야 함**(여전히 GET·본문 없음) |
| `feed_rest.py:320, 324, 354` | `quote`·`minute_bars`·`daily_bars`가 각각 `require_symbol(symbol)`을 부른다 — 동적 종목을 쓰려면 이 게이트를 모드 인지형으로 바꿔야 함 |
| `sleeve.py:46` | `read_swing_exposure(..., symbols=tuple(SYMBOLS))` — 예산 계산은 종목 코드에 무관하게 `position-*.json`·`orders-{day}.jsonl`에서 읽으므로 동적 종목에도 그대로 동작. 락 이름 `send-{symbol}`도 종목 코드를 그대로 받는다(`sleeve.lock_key`) |

### 3.2 연결 방식 — 전환이 아니라 **모드 스위치**

1. **설정 스키마에 `universe` 블록 추가(기본 `mode:"static"`)**. `static`이면 지금 코드 경로와 100% 동일(화이트리스트 2종목, 298 테스트 그대로 통과). `scanner`면 `cfg.allowed_symbols()`가 `{정적 2종목} ∪ {당일 감시목록}`을 돌려주고, 조회 게이트는 `require_universe_symbol(cfg, symbol)`로 이 집합만 허용한다. 화이트리스트 밖 조회는 계속 거부하되, **허용 집합이 설정 파일이 아니라 당일 스캐너 산출물(`state/scanner/watch-{day}.json`)에서 온다** — 주문 경로는 여전히 없다.
2. **`Config.symbols`를 런타임 감시목록으로**: `scanner` 모드에서 `run_once`/`_contexts`가 도는 대상 = `watch-{day}.json`(상위 N, hysteresis 포함, 최대 5). 감시목록이 바뀌면 새 종목은 그날 일봉 캐시로 `DayContext`를 즉시 만들고(1콜), 빠진 종목은 진행 상태(`progress-{day}.json`)를 남긴 채 뺀다. 보유 중인 종목(모의 포지션)은 목록에서 빠져도 청산 감시는 계속한다.
3. **새 CLI(구현 단계에서 추가)**
   - `runner.py scan --once --source kis` — 유니버스 1회 스캔 결과(후보·탈락 사유·호출 수)만 출력. **실호출 필드 검증용.**
   - `runner.py watch --loop --source kis --universe scanner` — 스캔 3분 + 정밀 감시 1분. `--universe` 생략 시 설정값(기본 static).
   - `runner.py report` — 기존 요약에 스캐너 후보 수·소스별 합집합·탈락 사유 분포 추가.
4. **기존 2종목 섀도 호환**: `config.example.json`은 이번 PR에서 건드리지 않는다(구현 PR에서 `universe` 블록 추가, 기본 static). 점점이 오늘 아침 돌리는 `watch --once --source kis`·`watch --loop ... --interval 60` 명령은 수정 없이 그대로 동작한다. 동적 스캐너는 별도 실행(`--universe scanner`) 또는 별도 config 파일(`config.scanner.json`)로 띄운다 — **같은 프로세스·같은 `state/`를 두 모드가 동시에 쓰지 않는다**(`progress-{day}.json`·`circuit-{day}.json` 충돌 방지).

### 3.3 `config.example.json` 스키마 제안 (구현 PR에서 반영, 이번 PR은 문서만)

```json
{
  "universe": {
    "mode": "static",
    "static_symbols": ["468530", "445680"],
    "scanner": {
      "sources": ["value_rank", "fluctuation"],
      "volume_power": false,
      "market_codes": ["0000"],
      "scan_interval_sec": 180,
      "filter_interval_sec": 15,
      "rank_sort": {"volume": "3", "fluctuation": "0"},
      "top_n": 30,
      "watch_top_n": 5,
      "watch_ttl_min": 20,
      "min_change_pct": 1.0,
      "max_change_pct": 10.0,
      "min_price": 5000,
      "max_price": 150000,
      "min_turnover_krw": 3000000000,
      "min_avg_turnover_krw": 3000000000,
      "rvol_prefilter_min": 1.5,
      "div_cls_code": "1",
      "trgt_exls_code": "000000111111",
      "exclude_names": ["스팩", "SPAC", "KODEX", "TIGER", "ACE", "KOSEF", "HANARO", "SOL", "KBSTAR", "RISE", "TIMEFOLIO", "ARIRANG"],
      "cache_dir": "state/scanner"
    }
  },
  "api": {
    "profile": "live_share",
    "rate_per_sec": 6.0,
    "burst": 2,
    "min_spacing_ms": 120,
    "max_retries": 3,
    "backoff_cap_s": 5.0
  }
}
```

- `api.profile`: `live`(14/s·3) / `live_share`(6/s·2, **kr-shadow와 앱키 공유 대비 기본값**) / `new3d`(2/s·1) / `paper`(1/s·1). `kis-trader-v3/scanner.py RATE_PROFILES`와 같은 이름·값 체계(거기에 `live_share` 하나 추가).
- `trgt_exls_code` 자릿수와 `market_codes`(`0000` vs `["0001","1001"]`), `rank_sort.fluctuation`의 `FID_PRC_CLS_CODE` 값은 **실호출로 확정한 뒤** 기본값을 고정한다(§7).

---

## 4. 집 PC(점점) 실행 방식과 1분 폴링 부담

### 4.1 지금 1분 루프의 호출 구조 — 종목 수만 늘리면 안 되는 이유

현재 `watch.run_once`는 실행 1회마다 종목마다 이렇게 호출한다(코드 확인):

- `_contexts`: `daily_rows` 1콜 + `minute_bars`(`minute_bars_paged`, **하루 치를 다시 거슬러 올라가며 최대 14콜**) + `quote` 1콜 + 네이버 대조(무료)
- `run_once` 본문: `minute_bars`를 **한 번 더** (같은 `minute_bars_paged` 재호출) + 새 봉마다 `quote` 1콜

10:30(약 90분 경과)이면 대략 종목당 `1 + 3×2 + 1 + 2 ≈ 10콜/분`, 14:00이면 `1 + 10×2 + 1 + 2 ≈ 24콜/분`이다. 2종목이면 문제없지만(최대 약 50콜/분 ≈ 0.8건/초), **같은 코드로 5종목을 돌리면 최대 120콜/분, 10종목이면 240콜/분(4건/초)이고 한 실행에 몰아 쏘므로 `EGW00201`이 난다.** 모의(1건/초)에서는 아예 불가능하다. 그래서 아래 두 가지를 같이 한다.

### 4.2 2단계 분리 구조 (권장안)

```
[유니버스 스캔 · 3분 주기 · 09:05~14:45]
  rank 4콜 (거래대금 KOSPI/KOSDAQ + 등락률 KOSPI/KOSDAQ; 전체 0000 하나면 2콜)
    → S0 1차 필터(0콜: 등락 +1~+10% · 가격대 · 당일 거래대금 ≥30억)
    → 합집합·중복 소스 수 가중 순위(0콜: merge_candidates·rank_candidates 이식)
    → 상위 후보(최대 30 → S1 통과분)
        일봉 캐시(없는 종목만 1콜/종목·일) → 전일 종가·MA5·20일 평균
        현재가 1콜/종목 → 스프레드(C8) · VI · 거래정지 · RVOL 사전값(C1)
        → S1 통과 상위 watch_top_n(5) → watch-{day}.json (hysteresis 20분)
[정밀 감시 · 1분 주기 · 09:05~15:20]
  감시목록 ≤5종목에 대해서만
    분봉: 증분 조회 1콜/종목·분 (마지막 처리 봉 이후만; FID_INPUT_HOUR_1=현재 시각 → 최근 30봉)
    현재가: 1콜/종목·분 (새 봉이 있을 때만; C8·F7·VI)
    → 기존 Engine.on_bar (C1~C9·F1~F7·E1~E7·S1~S5) 그대로
```

- **증분 분봉**: 현행 `minute_bars_paged`는 호출마다 09:00까지 거슬러 올라간다. 스캐너의 감시 모드는 `progress[종목]` 이후 봉만 요청한다(평소 1콜, 장 시작 후 첫 조회·오래 끊겼을 때만 추가 페이지). 코드 수정 시 `minute_bars_since(symbol, after_hhmm)`를 새로 두고 기존 함수는 그대로 둔다(정적 모드 호환).
- **캐시**: 일봉은 종목·일 단위 파일 캐시(`state/scanner/daily-{day}-{code}.json`), 순위 응답은 사이클 내 1회만, 지수 일봉(코스닥 60일선)은 기존 `KisShadowFeed.market_rows` 1일 1회 캐시. 토큰은 기존처럼 스윙 `state/token_cache.json` 읽기 전용.

### 4.3 호출 수 계산 (390분 장, 진입 가능 시간 09:05~14:30 = 325분)

| 항목 | 3분 스캔·N=5 (권장) | 1분 스캔·N=5 (비교) | 1분·N=10 (비교) |
|---|---|---|---|
| 유니버스 순위(4콜/사이클) | 65 사이클 × 4 = **260** | 195 × 4 = 780 | 195 × 4 = 780 |
| 일봉 캐시(신규 후보 등장) | 30~60 | 30~60 | 50~100 |
| S1 현재가(후보 30→S1 통과 5~10/사이클, 당일 캐시 재사용) | 사이클당 5~10, 하루 200~500 | 하루 500~1,000 | 하루 500~1,000 |
| 정밀 감시(2콜×N×325분) | 2×5×325 = **3,250** | 3,250 | 6,500 |
| 지수 일봉 + 기타 | ~5 | ~5 | ~5 |
| **합계/일** | **약 3,900~4,100콜** | 약 4,800~5,000콜 | 약 8,300~8,500콜 |
| **평균 호출/초** (장 시간 23,400초) | **0.17** | 0.21 | 0.36 |
| **분당 최대**(초당 환산) | 12~14콜/분 (0.23/s) | 14콜/분 | 24콜/분 |
| 18건/초 한도 대비 | 여유 (평균 1%) | 여유 | 여유 |
| 모의 1건/초라면 | 호출 시간 합계 약 68분 (6.5시간에 분산 가능) | 약 92분 | 약 2.6시간 → **모의엔 부적합** |

> 결론: **1분 폴링 자체는 한도(18건/초)에 여유가 있다.** 진짜 부담은 ① 현행 코드의 "매 실행 하루 치 분봉 재페이지" ② 후보 종목마다 일봉을 매번 재조회 ③ 한 번에 몰아 쏘는 버스트다. 2단계 분리 + 증분 분봉 + 일봉 캐시로 **3분 스캔·N=5를 기본**으로 두고, 호출 실측(로그의 `api_calls` 카운터)을 보고 1분 스캔으로 좁힌다.

### 4.4 캐시·429(`EGW00201`) 백오프

- **유량 제한기**: `kis-trader-v3/scanner.py`의 `TokenBucket`(단일 지점, 버킷 용량을 작게 — `live_share`: 6/s·burst 2)을 모든 호출 앞에 둔다. 모든 호출 사이 최소 **120ms 간격**(KIS 권고 100~150ms). 프로필 값은 설정 파일에 둔다.
- **재시도**: `EGW00201`·HTTP 429/5xx는 지수 백오프+지터(1·2·4초, 상한 5초, 최대 3회) 후 재시도. 3회 실패하면 **그 사이클을 버리고 직전 감시목록을 유지**(유니버스 실패를 "후보 0"으로 해석하지 않는다). 현재가 조회가 `quote_fail_limit=3` 연속 실패하면 기존 S5 "데이터 장애 → 당일 신규 중단"을 그대로 발동(청산은 계속).
- **429/EGW00201은 전역 쿨다운**: 한 호출이 `EGW00201`을 받으면 프로세스 전체의 다음 호출을 최소 1초 쉰다(같은 초에 다른 호출이 또 맞지 않게).
- **감사 기록**: 사이클마다 `state/scanner/scan-{day}.jsonl`에 `{시각, 소스별 행 수, 후보 수, 탈락 사유 분포, 호출 수, api_error}` 1줄 → 다음날 호출 예산 재계산의 근거.

### 4.5 기존 `kr-shadow`와의 시간·API 쿼터 충돌 방지

- **확인된 사실**: 집 PC 국장 v3 섀도(`kr-shadow`)는 09:06:01~15:20:00, **75회 스캔**(약 5분 간격)으로 돌고, 12/22 마감 로그 기준 `quote_count: 0 · quote_requests: 0` — **현재는 KIS REST 호출을 사실상 쓰지 않는다**. 다만 같은 KIS 앱키를 쓰면 한도(18/s)는 합산이고, kr-shadow가 시세 호출을 늘리면 그만큼 줄어든다.
- **대응**:
  1. 스캐너는 **`live_share` 6/s·burst 2**로 제한 → kr-shadow가 실전 버킷(14/s)을 다 써도 합산 20이 아니라 **스캐너가 먼저 물러남**(`EGW00201` 수신 시 스캐너 쪽 쿨다운). 같은 앱키 공유 시 총합의 상한은 18/s 그대로.
  2. **스캔 타이밍을 kr-shadow 스캔 직후로 살짝 비켜 둔다**: kr-shadow 스캔이 09:06:01 + 5분 배수(관찰값)이므로, 유니버스 스캔은 09:05:30·08:30·11:30·14:30처럼 **kr-shadow 스캔 시각에서 ≥20초 떨어진 초(예: 매 사이클 ±초 오프셋 2~5초)** 에 시작한다. 4콜이므로 충돌 시점에도 0.3초 안에 끝난다.
  3. 가능하면 **별도 앱키**(다른 계좌/모의 앱키)를 쓰라는 권고를 남긴다 — 다만 순위 API 모의 지원 여부가 미확인이라 지금은 같은 실전 앱키 공유 전제로 설계.
  4. **시간 충돌 없음**: 스캐너는 조회 전용·주문 없음 → kr-shadow의 상태 파일·락과 겹치지 않는다. 단, 두 프로그램을 같은 PC에서 돌리므로 메모리/네트워크는 독립 프로세스로 분리하고, 스캐너 `state/`는 `kis-intraday-breakout/state/scanner/`(자기 폴더)로 둔다.

---

## 5. 안전선 유지 (변경 없음)

| 항목 | 값·동작 | 강제 위치(현행) | 스캐너 확장 시 |
|---|---|---|---|
| 종목당 상한 | **400,000원** | `config.py:25` `HARD_CAP_PER_SYMBOL_KRW`, `_as_krw`가 초과 거부(종료코드 2) | 그대로. 후보가 늘어도 올릴 수 없다 |
| 합산 상한 | **800,000원** | `config.py:26` `HARD_CAP_TOTAL_KRW`, 스윙과 합산 공유 | 그대로. `sleeve.compute_budget`이 `min(40만−종목 사용액, 80만−합산 사용액)` |
| 기본 잠금 | `DRY_RUN=true`·`ALLOW_LIVE=false`·`KIS_ENV` | 환경변수로만 읽힘(`config.py`), 파일의 `dry_run=false`는 설정오류 2 | 그대로. 실전 도메인 앱키로 **조회만** 해도 잠금은 켜져 있음 |
| 실주문 | **0건 (코드 없음)** | `guard.v0_shadow_gate` → `--live`/`DRY_RUN=false` 종료코드 9. `ReadOnlyTransport`가 `READ_ONLY_TRS` 밖·본문 있는 호출 거부 | 순위 TR 2개를 `READ_ONLY_TRS`/`READ_ONLY_PATHS`에 추가하되 **GET·본문 없음** 유지. 주문 TR·경로·본문 생성 함수는 추가하지 않는다 |
| 일 손실 한도·진입 한도 | 16,000원(−2.0%) · 일 3회 · 종목당 2회 · 연속 손절 2회 | S1~S3 `limits.py` | 그대로. 후보 수가 많아도 진입 총량은 같다 |
| 이월 금지 | 15:15 정리 시작 → 15:20 전량 | E7 | 그대로 |
| 락 공유 | `shared_lock_dir` 기본 `state`(자기 폴더) | `config.py:247` | 그대로(스캐너 섀도는 스윙 락 미점유) |
| **실전 전환 선행 조건** | ① `sleeve.py` `read_swing_exposure()` **fail-open → fail-closed**(`strict=True`; 현재는 state/ 없음·파싱 실패 시 0원+경고) ② `shared_lock_dir = "../kis-protina-curiox/state"`로 락 공유 켜기 ③ **4주 섀도(G1)** 후 G2 소액 실전 | README §실전 승격 전 보완 2건 | **그대로.** 스캐너는 "동적 종목"이라도 위 3개를 우회하지 않는다. 추가로 4주 섀도 대상이 "스캐너 후보 전체"인지 "실제 감시·진입 후보"인지 승격 전에 정해야 한다 |

- 스캐너가 동적으로 만드는 종목도 `require_universe_symbol` 밖이면 `RestFeed` 조회 자체가 거부된다(화이트리스트를 없애는 게 아니라 **허용 집합을 당일 감시목록으로 좁히는** 것).
- F1 영구 금지(`state/bans-{day}.json`)·D1 전일 종가 보수 판정은 종목 코드와 무관하게 동작하므로 동적 종목에도 그대로 걸린다.

---

## 6. 오늘(2026-12-23) 일정 — 오전 PR → 확인 → 구현 → 장중 섀도

현재 06:00 KST, 개장까지 약 3시간. 명준 님 속도 요청 반영 일정이다. **코드 구현은 이 보고서 확인 후 착수**하고, 실주문·실전 전환은 없다.

| 시각(KST) | 할 일 | 담당 | 통과 조건 |
|---|---|---|---|
| ~06:30 | 이 설계 보고서 PR 오픈(문서 1건) | 탭오이 | PR 번호·링크 보고 |
| 06:30~06:50 | 보고서 확인·승인 (구현 착수 GO/보류) | 명준 님·오이 | "진행" 답 |
| 06:50~07:50 | **구현 1**: `universe` 설정 스키마(`mode` 기본 static) + `scanner` 모듈(순위 파라미터 빌더·S0/S1 필터·합집합 순위·TokenBucket·백오프) + 단위 테스트(가짜 응답) | 구현 담당 | 기존 298 테스트 + 신규 통과, 기본 static 동작 불변 |
| 07:50~08:30 | **구현 2**: `feed_rest`에 순위 TR 2개(read-only) · `require_universe_symbol` · 증분 분봉 `minute_bars_since` · 일봉 캐시 · `runner.py scan --once` / `watch --universe scanner` | 구현 담당 | `doctor` 정상, `--live` 종료코드 9 유지 |
| 08:30~08:50 | **집 PC 실호출 검증(필수)**: `scan --once --source kis` 1회 — 순위 2 API 응답 키·필드, 시장 코드, 제외 코드 자릿수, 모의 지원 여부, 호출 시간 | 점점(집 PC) | 응답 파싱 성공·후보 출력. 실패 시 아래 대체안 |
| 08:50~09:00 | 점점 지령문 전달(스캐너 섀도 실행 명령). 기존 2종목 `watch`와 별도 프로세스·config | 오이·탭오이 | 명령 전달 완료 |
| 09:05~14:45 | 유니버스 3분 스캔 / 09:05~15:20 정밀 감시 1분, **섀도(`DRY_RUN=true`)·모의 체결만** | 점점(집 PC) | `scan-{day}.jsonl` 증가, `shadow-{day}.jsonl` event |
| 15:20~15:45 | 마감 집계: 후보 수·전환율(후보→감시→진입)·차단 사유 분포·호출 수·`EGW00201` 횟수 | 오이·탭오이 | C1(RVOL)·F1 차단 분포 확인 |

**대체안(08:30까지 실호출 검증이 안 끝나면)**:
- (a) 그날은 **기존 2종목 화이트리스트 섀도만** 그대로 돌리고(이미 오늘 아침 점점 지시문 전달됨), 스캐너는 `scan --once` 로그만 남기는 "관측 모드"로 1~2회 확인 → 다음 거래일 09:00 전 본 실행.
- (b) 검증이 09:30까지 끝나면 스캐너는 장중 어느 시점에도 시작 가능하다(일봉·전일 종가·MA5·거래대금이 당일 캐시로 확보되므로 시가 의존 C4-A만 그 시점 이후 기준). 단 그날의 스캐너 섀도는 "반쪽 표본"으로 태그하고 성과로 읽지 않는다.
- 어떤 경우에도 **기존 2종목 섀도·`kr-shadow` 파이프라인을 중단시키지 않는다.**

---

## 7. 미확인 — 집 PC 실호출 검증 필요

| # | 항목 | 현재 아는 것 | 확인 방법 |
|---|---|---|---|
| 1 | 거래대금순위 `FHPST01710000` 응답 구조 | 공개 문서·구현체: `output`(문서 표기는 `Output`이라는 주석 있음), 행 최대 30건, `mksc_shrn_iscd`·`acml_tr_pbmn`·`avrg_vol`·`avrg_tr_pbmn`·`prdy_ctrt`·`vol_inrt` | `scan --once --source kis` 1회, 원본 JSON 1개 저장 |
| 2 | 등락률순위 `FHPST01700000` `FID_PRC_CLS_CODE=1` 정렬 | 1=전일 종가 대비(실측 블로그), 0=저가 대비 | 같은 1회 |
| 3 | `FID_TRGT_EXLS_CLS_CODE` 자릿수·순서 | 문서 6자리(투자위험/경고/주의·관리·정리매매·불성실공시·우선주·거래정지) vs 10자리(ETF·ETN·SPAC 포함) 주장 공존. `scanner.py`는 10자리 `0000001101` 가정 | 제외 있는 호출·없는 호출 비교, ETF(예: KODEX 200) 포함 여부 확인 |
| 4 | `FID_INPUT_ISCD` 시장 코드 | `0000` 전체 / `0001`·`1001`이 업종코드로 동작하는지 미확인 | `0000`과 분할 호출 결과 비교 |
| 5 | 순위 API **모의투자 지원 여부** | 공개 문서 "모의투자 미지원" vs 실측 성공 주장 | 모의 도메인에서 1회 호출 |
| 6 | 초당 한도 최신값 | 공지 인용 실전 18/s·모의 1/s (이전 20/2), 신규 3일 3/s | 운영 로그의 `EGW00201` 빈도로 실측 |
| 7 | 분당·일일 한도 | 공지에서 확인 안 됨 | 위와 같음 |
| 8 | `avrg_vol`·`avrg_tr_pbmn`의 기간 의미 | "평균 거래량/평균 거래대금" — 20일 평균인지 미확인 | 응답값과 일봉 20일 평균 비교 |
| 9 | 순위 응답의 VI·거래정지·관리종목 필드 | 없거나 이름 미확인 | 현재가 응답(`vi_cls_code`·`trht_yn`)으로 보완 확인 |
| 10 | 스윙 토큰 캐시의 앱키 종류(실전/모의) | `token_from_swing_cache`가 읽기 전용 | 집 PC `token_cache.json` 발급 시 사용한 도메인 확인 |
| 11 | 1분봉 `FID_INPUT_HOUR_1` 증분 조회 동작 | 기존 `minute_bars_paged`는 하루 치 재페이지. 최근 30봉만 받는 증분 호출은 미검증 | `scan`과 함께 감시 1사이클 로그로 확인 |

---

## 부록 A. 이 문서가 읽은 코드·설정 (기준 커밋 `d2df9a4` 이후 `main`)

- `kis-intraday-breakout/README.md` — 안전선·C1~C9·F1~F7·E1~E7·S1~S5·승격 전 보완 2건
- `kis-intraday-breakout/config.example.json` — 기존 설정(변경 없음)
- `kis-intraday-breakout/runner.py` — `doctor`/`watch` CLI, `--source shadow|kis`, `--interval 60`, `--live` 종료코드 9
- `kis-intraday-breakout/intraday/config.py` — 하드캡·`SYMBOLS`·`require_symbol`·`shared_lock_dir`
- `kis-intraday-breakout/intraday/feed_rest.py` — `READ_ONLY_TRS` 4개, `minute_bars_paged`(최대 14콜), `quote/min/sec/daily`
- `kis-intraday-breakout/intraday/watch.py` — `_contexts`·`run_once`의 조회 순서, `KisShadowFeed`
- `kis-intraday-breakout/intraday/sleeve.py` — 노출 읽기 전용·`read_swing_exposure` fail-open·락 이름
- `kis-intraday-breakout/intraday/entry.py`·`gates.py`·`engine.py`·`limits.py`·`bars1m.py` — C/F/게이트/영구금지/서킷
- `kis-trader-v3/scanner.py` — 순위 파라미터 빌더(재사용 후보)·`RATE_PROFILES`·`TokenBucket`·`RetryPolicy`·`l1_pass/l2_pass`
- `data/reports/taboi-intraday-breakout-track-20261214.md` — 기존 트랙 설계 §1~§5
- 작업 기록 `scheduled-actions/📊-국장-섀도-로그-마감-확인/notes.md` — 12/22 `kr-shadow` 실행 창(09:06:01~15:20:00), 75회 스캔, `quote_requests 0`

## 부록 B. 외부 근거 (2차 자료 포함 — 실호출 확인 전에는 단정하지 않음)

- KIS Developers 거래량순위 `FHPST01710000` 문서 재현: `seodeveloper.tistory.com` "거래량순위[v1_국내주식-047]" / `github.com/kenshin579/korea-investment-stock` `domestic/ranking.go`
- 등락률순위 `FHPST01700000`·`FID_PRC_CLS_CODE` 정렬 실측: `wikidocs.net/457728` "국내주식 순위·시세 조회"(2026-10), `github.com/kenshin579/korea-investment-stock`
- 순위 API 제외 필터 자릿수 함정: `algolab.co.kr/blog/stock-screener-volume-rank-fluctuation-kis-api-2026` (2026-08-17)
- 호출 유량 공지 인용: `algolab.co.kr/blog/kis-egw00201-rate-limit-fix-2026` (2026-11-20 재확인), `kyeyangdak.tistory.com` (2026-10-21), 공지 원문 인용 블로그(2026-02-25 기준 20/2건)
- 유량 실측 편차·429류: `anchorforest.com/posts/kis-api-rate-limit-paper-trading/` (2026-12-01)
