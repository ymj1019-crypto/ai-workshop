# kis-intraday-breakout — 장중 급등·돌파 트랙 v0 (REST 섀도)

프로티나(468530)·큐리옥스바이오시스템즈(445680) **전용** 장중 돌파 트랙입니다.
설계서: [`data/reports/taboi-intraday-breakout-track-20261214.md`](../data/reports/taboi-intraday-breakout-track-20261214.md)
(커밋 `1552e85`) §1~§5 를 그대로 옮겼습니다.

> **v0 는 REST 섀도입니다. 실주문 코드가 없습니다.**
> 주문 TR(`TTTC0802U` 등)·주문 경로(`/trading/order-cash`)·주문 본문을 만드는 함수가 이
> 디렉터리에 **하나도 없고**, 조회 전송기(`intraday/feed_rest.py`)는 화이트리스트 밖 호출과
> 본문이 있는 호출을 거부합니다. `--live` 또는 `DRY_RUN=false` 는 "잠금이 열렸다"가 아니라
> **실행 거부(종료코드 9)** 입니다. `tests/test_guard.py` 가 이 사실을 문자열 단위로 검사합니다.

## 레드팀 필수 수정 4건 (v0.2, 2026-12-14)

뮤즈 측 레드팀 검토(PR #39, 커밋 `6402bc0` 대상) 후속입니다. **PR 만 만들고 `main` 은 머지하지
않았습니다.** 모든 변경은 이 디렉터리 안입니다.

| # | 지적 | 수정 | 위치 |
|---|---|---|---|
| 1 | KIS 일봉 키 불일치 → 전일 종가 0 → **항상 차단** | `parse_daily_rows` 가 네이버 파서와 **같은 키**(`date/open/high/low/close/volume`, 날짜 `YYYY-MM-DD`)를 낸다 | `feed_rest.py` / `tests/test_feed.py::KisDailyKeyAlignmentTest` |
| 2 | F1(+10%)이 **기록만 되고 집행 안 됨** → 고점 이탈 후 재진입 | 매 봉 +10% 를 감시해 `state/bans-{day}.json` 에 영구 기록, 진입 게이트가 그 기록을 읽어 차단(재시작해도 유지) | `engine.py`(`_watch_f1`·`_apply_day_blocks`) / `state.py` / `tests/test_engine.py::F1PermanentBanTest` |
| 3 | 전일 종가 소스 미확정(네이버 68,900 vs 실제 67,500) | 전일 종가는 **KIS 실값**을 쓰고 네이버 15:30 정규장 종가와 대조. 허용 오차(기본 0.3%) 밖이면 **낮은 값 채택 + 그날 그 종목 진입 차단**(`D1`). 12/14 리허설은 **무효 표본**으로 표시 | `gates.py::resolve_prev_close` / `watch.py::_contexts` / `tests/test_gates.py::PrevCloseSourceTest` |
| 4 | 시장 필터·AET 블랙아웃 상태가 기록·집계에 없음 | 모든 사건에 `market_filter`·`market_ma60`·`blackout`·`sample_bucket` 필드를 붙이고, 요약·리허설 집계를 **정상/필터·블랙아웃/미검증**으로 분리 | `gates.py` / `engine.py::_tags` / `shadow.py::summarize` / `replay.py::totals` / `tests/test_watch.py`·`test_replay.py` |

> **진입을 막는 것은 2·3번뿐입니다.** 설계 §1.2 가 시장 필터를 이 트랙의 **필수 조건으로 두지
> 않기로** 했으므로, 4번은 **태깅·집계 분리**만 합니다(필터 OFF 라도 진입은 규칙대로).

## 안전선

| 항목 | 값 | 강제 위치 |
|---|---|---|
| 종목 화이트리스트 | `468530`, `445680` (+ 설정한 `universe.fixed_watch_symbols`, 기본 없음) | `config.require_symbol`·`require_universe_symbol` (조회·계획 모두) |
| 종목당 상한 | **400,000원** | `HARD_CAP_PER_SYMBOL_KRW` — 설정으로 올릴 수 없음 |
| 합산 상한 | **800,000원** | `HARD_CAP_TOTAL_KRW` — 스윙 트랙과 **합산 공유** |
| 일일 손실 한도 | 16,000원 (80만 × 2.0%) | S3 |
| 주문구분 | 지정가(00)만 | `orders.ord_dvsn` 검증(2) |
| 잠금 | `DRY_RUN=true` · `ALLOW_LIVE=false` 기본 | 환경변수로만 읽음, 파일은 잠금 못 엶 |
| 실주문 | **0건 (코드 없음)** | `guard.v0_shadow_gate` + 패키지에 주문 TR·경로 없음 |
| 이월 | 없음 — 15:15 정리, 15:20 전량 | E7 |
| 그날 영구 금지 | **F1(+10% 초과)** — `state/bans-{day}.json` 에 기록, 재시작해도 유지 | `engine._watch_f1`·`_apply_day_blocks` |
| 전일 종가 | **KIS 실값** + 네이버 대조(오차 ±0.3% 초과 → `D1` 진입 차단) | `gates.resolve_prev_close` |

## 빠른 시작 (외부 패키지 0개, 표준 라이브러리만)

```bash
python3 kis-intraday-breakout/runner.py doctor                    # 설정·안전선 점검
python3 kis-intraday-breakout/runner.py fetch                     # 네이버 분봉·일봉 → sample/
python3 kis-intraday-breakout/runner.py rehearsal --simulated     # 인조 거래일 3일 재생
python3 kis-intraday-breakout/runner.py rehearsal                 # 저장된 8거래일 재생(G0)
python3 kis-intraday-breakout/runner.py watch --once --source shadow
python3 kis-intraday-breakout/runner.py watch --loop --source kis --interval 60
python3 kis-intraday-breakout/runner.py scan --once --source fixture          # 스캐너 1회(오프라인)
python3 kis-intraday-breakout/runner.py scan --once --source kis              # 집 PC 실호출 검증용
python3 kis-intraday-breakout/runner.py watch --loop --source kis --universe scanner --interval 60
python3 kis-intraday-breakout/runner.py report                    # 오늘 섀도 로그 요약
python3 -m unittest discover -s kis-intraday-breakout/tests -v    # 테스트 437개
```

`--source shadow` 는 네이버 공개 분봉(인증 없음), `--source kis` 는 KIS REST 조회입니다.
`kis` 는 접근토큰이 필요하고 **토큰을 발급하지 않습니다**(POST 없음) — `KIS_ACCESS_TOKEN`
환경변수, 또는 스윙 트랙이 남긴 `state/token_cache.json` 을 **읽기만** 씁니다.

감시는 `progress-{day}.json` 까지의 봉으로 당일 지표를 복원하고 새 봉부터 판정합니다.
`loop-{day}.json` 에 종료 거래와 대기 신호를 저장합니다. 신호 시각이 해당 종목의 진행 시각과 같고 보유 포지션이 없을 때만 다음 봉에서 체결을 판정합니다.
대기 신호는 15:30 봉 처리 후 폐기하며 다음 거래일로 넘어가지 않습니다.

## 구조

```
kis-intraday-breakout/
  runner.py            CLI (doctor·fetch·rehearsal·watch·report)
  intraday/
    config.py          설정·하드캡·퍼센트 범위 검증
    guard.py           v0 섀도 잠금 (--live/DRY_RUN=false → 종료코드 9)
    errors.py          차단 예외 + 종료코드
    clock.py           KST·HHMM·경과분·RVOL 시간분모
    ticks.py           KRX 호가단위 (스윙과 같은 표 — test_compat 이 동일성 검사)
    bars1m.py          1분봉 버퍼: VWAP·10분 고점·RVOL·눌림 패턴·연속 카운트
    entry.py           C1~C9 · F1~F7 (순수 함수)
    exit_rules.py      E1~E7 · Position (스윙 포맷 호환 키)
    limits.py          S1~S5 서킷브레이커
    sleeve.py          합산 캡 공유: 스윙 state 읽기전용 + 락 이름 공유 + 예산
    state.py           당일 락·장부·포지션·서킷·진행(progress)
    feed_rest.py       KIS REST 조회 전용 (FHKST01010100 · FHKST03010200 · 일봉·지수 일봉
                       · 순위 FHPST01710000/FHPST01700000 · 증분 1분봉 · 토큰 재로드 훅)
    scanner.py         시장 전체 스캐너(S0 0콜 → S1 상세 → watch-{day}.json 원자적 저장·무결성)
    ratelimit.py       TokenBucket·CallGate(최소 간격·전역 쿨다운 공유 파일)·감시/스캔 버킷 분리·백오프
    feed_naver.py      네이버 분봉/일봉·지수 일봉 파서 · sample 저장/로드 · 전일확정 통계
    gates.py           그날의 게이트: 코스닥 60일선 · 이벤트 블랙아웃 · 전일 종가 소스 보수 판정
    watch.py           실시간 섀도 1회/반복
    replay.py          1분봉 재생(G0) + 집계(M1~M8) + 게이트·무효 표본 분리
    simulator.py       인조 거래일(이기는 날·손절 나는 날·F1 로 막히는 날)
    shadow.py          JSONL 섀도 로그·요약(표본 분류별 집계)
  sample/              468530.json · 445680.json · KQ11.json(코스닥 지수 일봉)
                       scanner-fixture.json(오프라인 테스트용 가짜 스캐너 응답)
  state/  logs/        런타임(.gitignore) · state/scanner/ 스캐너 캐시·감시목록
  tests/               410 tests
```

## 시장 전체 돌파 스캐너 (2026-12-23, `universe.mode` 스위치)

설계: PR #42 `data/reports/taboi-market-breakout-scanner-design-20261223.md` (커밋 `572906a`) + 뮤즈 레드팀 P0 5건 반영.

* **`universe.mode`** — 기본 `static`(기존 468530·445680 화이트리스트 **100% 불변**). `scanner` 로 바꾸면
  정적 2종목 + 당일 스캐너 산출물(`state/scanner/watch-{day}.json`, `candidates-{day}.json`)에 있는 종목만
  `require_universe_symbol` 이 허용한다. 감시 루프가 도는 종목(`cfg.symbols`)은 정적 2종목 + watch 목록뿐이다.
* **고정 감시 추가(`universe.fixed_watch_symbols`, 기본 `[]`)** — 기본 static 2종목은 그대로 두고, 감시할
  종목을 설정으로만 추가한다. 허용 목록은 `config.FIXED_WATCH_SYMBOLS`(현재 **`034020` 두산에너빌리티**,
  코스피·기계)뿐이며 static 화이트리스트를 늘리는 용도가 아니다. 예시 설정 **`config.doosan.json`**
  (`fixed_watch_symbols: ["034020"]`)으로 `doctor`/`watch`/`plan` 에서 3종목 감시가 된다.
  **034020 은 코스피라 코스닥 60일선 필터를 적용하지 않는다** — `gates_for_market()` 이
  `market_filter: "NOT_APPLICABLE"`(지수 값 0)로 태그하며 `sample_bucket` 은 `unverified` 다(코스닥 필터
  정상 통과 표본으로 세지 않음). 블랙아웃·무효 표본 판정은 그대로다. 종목당 40만·합산 80만 상한 불변.
* **KIS 순위분석(조회 전용 GET)** — `FHPST01710000`(거래대금순위 `/quotations/volume-rank`) ·
  `FHPST01700000`(등락률순위 `/ranking/fluctuation`). `READ_ONLY_TRS` 에만 추가했고 주문 TR·경로 0건 그대로.
  2026-12-24 집 PC 실호출에서 드러난 규격 오류를 공식 API 문서(국내주식 등락률 순위[v1_국내주식-088],
  거래량순위[v1_국내주식-047], 국내주식 체결강도 상위[v1_국내주식-101])로 확인해 맞췄다 — 등락률 순위
  `FID_RANK_SORT_CLS_CODE` 는 길이 2의 `"0"`(상승율순), `FID_INPUT_CNT_1`·`FID_TRGT_CLS_CODE`·
  `FID_TRGT_EXLS_CLS_CODE`·`FID_DIV_CLS_CODE` 는 `0`(전체), `FID_VOL_CNT` 는 공란(전체)다. 체결강도 상위
  요청의 규격 밖 `FID_INPUT_CNT_1` 은 빼고 `FID_VOL_CNT` 를 넣었다. 거래량순위 `FID_VOL_CNT` 에는 후보 수
  상한이 아니라 거래량 하한(`min_volume`, 0 이면 공란)이 들어가고, 제외 비트열 기본값은 공식 10자리
  `0000001111`(ETF·ETN·신용주문불가·SPAC 제외)이다.
* **지수 일봉(MA60) 페이지 조회** — `FHKUP03500100`(**1회 최대 50건**)은 1년 범위 1회 호출로는 유효
  49거래일만 와서 `MA60 UNKNOWN` 이 됐다. `RestFeed.index_daily` 가 가장 오래된 행의 전날을 종료일로
  다시 조회하며 과거로 밀어(기본 목표 100거래일·최대 4회, 중복 제거·오름차순) 60일선 창을 채운다.
* **전일 종가 대조·1분봉 필드** — 현재가 `stck_sdpr`(기준가)를 `Quote.prev_close` 로 읽어 일봉 직전
  거래일 종가(`stck_clpr`)와 `gates.prev_close_tolerance_pct` 이상 갈리면 S1 에서 `S1_PREV_CLOSE` 로
  탈락시킨다. 1분봉 체결 시각 필드는 공식 이름 `stck_cntg_hour` 를 읽는다(예전 `stck_cntg_hotc` 오타로
  실호출에서 봉이 0개였다 — 구 fixture 호환으로 hotc 도 받는다). 같은 분 중복은 먼저 온 행을 남긴다.
* **2단계 분리** — S0(0콜): 등락 +1~+10% · 가격 5,000~150,000원 · 당일 거래대금 ≥30억 · ETF/ETN/스팩/관리/
  거래정지/우선주/리츠/외국기업(9xxxxx) 제외(코드·종목명 이중 필터). S1: RVOL 사전 1.5 · C7(`현재가 ≥ 전일 확정
  5일선`) · C8(스프레드 ≤3틱) · VI/거래정지 제외 → 상위 `top_n`(기본 5)을 `watch-{day}.json` 에 원자적 저장.
  모든 임계값은 `config.example.json` 의 `universe.scanner` 에서 1줄로 조정한다.
* **무결성(뮤즈 P0 #3)** — `watch-{day}.json` 에 `producer` · `generated_at`(당일 · `watch_file_ttl_min` 신선도)
  · `payload_sha256`(내용 SHA-256)을 기록한다. 불일치·만료·훼손이면 fail-closed(종목 차단)이고
  `state/scanner/watch-rejected-{day}.jsonl` 에 경고를 남긴다.
* **유량 제어(뮤즈 P0 #2 · PR #43 정합)** — `api` 블록 기본 `scanner_4`(PR #43 초기 1~2주 권고):
  스캔·감시 합 4/s·burst 2·최소 간격 120ms. 감시 버킷(`watch_rate_per_sec` 3/s)과 스캔 버킷
  (`scan_rate_per_sec` 1/s)을 분리해 스캔이 몰려도 감시 호출이 밀리지 않는다. 4주 무오류 후
  `profile: "scanner_8"`(8/s·burst 2, 감시 6/s·스캔 2/s)로 1줄 전환한다. 자동화 전체 캡 12/s·burst 3,
  예비 1.5/s 는 `api.automation_*`·`reserve_rate_per_sec` 로 검증·기록한다.
  `EGW00201`·429 는 지수 백오프(1·2·4초, 상한 5초, 최대 3회) + 전역 쿨다운(`cooldown_file` 로 프로세스 간 공유),
  스캔 루프는 `rate_limit` 연속 수신 시 간격을 최대 3배까지 늘린다. 일봉은 `state/scanner/daily-{day}-{code}.json`
  1일 1캐시, 1분봉은 `RestFeed.minute_bars_since` 증분 조회 + 감시 피드 주기 내 메모를 쓴다
  (무극이 PR #43 §1.3(3) 지적: 하루 치 재페이지·중복 호출 제거).
* **오늘 첫 섀도 기본값 = PR #42 안전 퍼널** — 순위 2콜/3분(거래대금·등락률 × `0000`) → S1 상위 30 상세 →
  감시 상위 5·1분. **PR #43 확장은 config 만으로 전환**한다(코드 수정 없음):
  Stage0 5콜/60초는 `market_codes ["0001","1001"]` + `volume_power true` + `scan_interval_sec 60`,
  추가 축은 `extra_volume_sorts ["1","4"]`(거래증가율·평균거래금액회전율), 감시풀 확장은 `top_n`(최대 100)·
  `s1_candidate_cap`(최대 150). PR #43 의 M=20·15초 티어·Stage 3 확인·2워커 우선순위 큐·WebSocket 은 다음 PR 범위다.
* **토큰 만료(뮤즈 P0 #4)** — `ReadOnlyTransport` 가 만료 임박(캐시 10분 여유)·HTTP 401·`EGW00123` 을 보면
  env·스윙 토큰 캐시를 **다시 읽어**(발급 POST 없음) 1회 재시도한다. 그래도 실패하면 `KisCallError(msg_cd=EGW00123)`
  로 분류해 내보낸다(스캔 = 직전 감시목록 유지, 감시 루프 = 종료코드 14 fail-closed).
* **동시 실행 잠금(뮤즈 P0 #5)** — 감시 루프(`watch`)는 `state/run.lock` 에 OS 파일 잠금(fcntl/msvcrt)과
  PID·모드·시각을 적어 static·scanner 동시 실행을 차단한다(종료코드 12). 스캔 루프는 `state/scanner/run.lock`
  만 잡으므로 감시 루프와 함께 돌 수 있다.
* **미확인** — 순위 응답 키 변형·시장 코드·모의 지원 여부·`avrg_vol` 집계 기간, 장중 분봉 증분 갱신,
  VI·거래정지 발동 응답. 실전 승격 전 `sleeve.py` fail-closed · `shared_lock_dir` 연결 · 4주 섀도는 선행 조건이다.

```bash
# 준비: config.example.json 을 복사해 config.scanner.json 의 universe.mode 를 "scanner" 로 1줄 수정
# 집 PC(점점) 08:30~08:50 실호출 검증(1회) — 응답 키·제외 코드·후보 출력 확인
python3 kis-intraday-breakout/runner.py --config kis-intraday-breakout/config.scanner.json scan --once --source kis
# 09:05~15:20 섀도 실행(스캔 3분 + 감시 1분, 각각 별도 프로세스 — 서로 다른 잠금)
python3 kis-intraday-breakout/runner.py --config kis-intraday-breakout/config.scanner.json scan --loop --source kis
python3 kis-intraday-breakout/runner.py --config kis-intraday-breakout/config.scanner.json watch --loop --source kis --interval 60
```

### 두산에너빌리티(034020) 고정 감시 추가 (별도 설정 예시)

```bash
# 기본 config.example.json(468530·445680)은 바뀌지 않는다 — 따로 예시 config 를 쓴다
python3 kis-intraday-breakout/runner.py --config kis-intraday-breakout/config.doosan.json doctor
python3 kis-intraday-breakout/runner.py --config kis-intraday-breakout/config.doosan.json watch --once --source kis
```

`config.doosan.json` = `config.example.json` + `universe.fixed_watch_symbols: ["034020"]`. 코스피 종목이라
`market_filter` 는 `NOT_APPLICABLE` 로 태그되고 코스닥 60일선 필터는 오적용되지 않는다. `DRY_RUN=true`·
종목당 40만·합산 80만·`--live` 종료코드 9 는 그대로다.

## 규칙 요약

**진입 C1~C9 (모두 참일 때 1회)**

| ID | 조건 | 기본값 |
|---|---|---|
| C1 | RVOL = 누적거래량/20일평균 ÷ max(경과분/390, 0.05) | ≥3.0 (09:30 이전 ≥5.0) |
| C2 | 최근 3분 거래대금 / 20일 평균 분당 거래대금 | ≥3배 |
| C3 | 현재가·1분 종가 > VWAP, VWAP 5분 기울기 > 0 | — |
| C4 | 시가×1.003 · 전일 고가 · 10분 고점 중 1 돌파 | 0.3% |
| C5 | 최근 20분 내 0.8% 이상 눌림 + 눌림 전 고점 재돌파 | 0.8% |
| C6 | 당일 등락 ≤ +10% | +10% |
| C7 | 현재가 ≥ 전일 확정 5일선 | — |
| C8 | 스프레드 ≤ 3틱 | 3틱 |
| C9 | 09:05 ≤ t ≤ 14:30 | — |

**추격 방지 F1~F7** — F1(당일 +10% 초과)은 **그날 영구 금지**, F2(고점 0.1% 이내 + 3분 연속
상승)는 1분 대기, F3(눌림 없는 고점 추격), F4(09:00~09:05), F5(VI 후 30분·당일 2회), F6(거래정지·
1분봉 3개 무체결), F7(매도1호가 잔량 < 주문×3).

**그날 단위 차단 D1** — 전일 종가 소스(KIS vs 네이버)가 허용 오차(기본 0.3%)를 넘게 갈리면
그날 그 종목은 진입하지 않습니다(보수 판정). 두 값 중 **낮은 쪽**을 전일 종가로 씁니다 — 등락률을
크게 보아 +10% 상한을 더 엄격히 적용하기 위해서입니다.

**게이트 태깅(진입을 막지 않음)** — 모든 사건에 그날의 상태를 남깁니다.

| 필드 | 값 |
|---|---|
| `market_filter` | `ON` / `OFF` / `UNKNOWN` (코스닥 종가 vs 60거래일선) · 코스피 종목(034020)은 `NOT_APPLICABLE` |
| `market_close` · `market_ma60` · `market_sessions` | 판정에 쓴 값(직전 확정 일봉까지) |
| `blackout` · `blackout_name` · `blackout_window` | 이벤트 블랙아웃 창(기본 AET 2026 = 2026-12-07~12-18) |
| `sample_bucket` | `normal` / `restricted`(필터 OFF 또는 블랙아웃) / `unverified`(필터 모름·코스피 `NOT_APPLICABLE`) |
| `invalid_sample` | 무효 표본 여부(2026-12-14) — 사유는 `gates.INVALID_SAMPLE_DATES` |

**청산 E1~E7 (위에서 먼저 닿는 것)**

| ID | 조건 | 수량 |
|---|---|---|
| E1 | 현재가 ≤ 진입가 × 0.988 (−1.2%) | 전량 |
| E2 | 현재가 ≤ 돌파 기준선 × 0.997 | 전량 |
| E3 | 1분 종가 2개 연속 < VWAP | 전량 |
| E4 | 현재가 ≥ 진입가 × 1.018 | 절반(5주→2주, 1회) |
| E5 | +2.5% 도달 후 고점 −0.8% | 잔여 |
| E6 | 20분 경과 & 최고 +0.5% 미달 | 전량 |
| E7 | 15:15 | 잔량 전량 |

**서킷브레이커 S1~S5** — 일 3회·종목당 2회, 연속 손절 2회, 일 −2.0%(16,000원), 15:15 이후
신규 금지, 데이터 장애(무수신·조회 3회 연속 실패) 시 당일 신규 중단. **청산은 계속합니다.**

## 스윙 트랙과 한도 공유 (설계 §3.3 A안)

스윙 트랙(`kis-protina-curiox/`)은 **한 줄도 고치지 않았습니다.** 공유는 세 가지로 성립합니다.

1. **락 이름 공유** — `{day}-send-{종목}.lock` 을 `O_CREAT|O_EXCL` 로 점유합니다. 스윙은 같은
   이름의 파일이 있으면 `DuplicateBlocked`(종료코드 12)로 그날 그 종목을 못 삽니다 →
   같은 종목 동시 보유가 구조적으로 불가능. 2회째 진입은 `{day}-send-{종목}-i2`.
2. **노출은 읽기 전용** — `state/position-*.json`(qty×avg_price)과 `orders-{day}.jsonl`
   (`side=buy`·`state in sent/accepted/filled`)을 **읽기만** 해 스윙 사용액을 구합니다.
3. **예산** — `min(40만 − 같은 종목 사용액, 80만 − 합산 사용액)`.
   자기 사용액은 **당일 매수 총액**이다(팔아도 줄지 않는다). 그날 한 종목을 한도의 90% 이상
   샀으면 남은 금액이 있어도 그 종목은 재진입하지 않는다(`symbol_reentry_closed`).

> **v0 기본값은 `shared_lock_dir: "state"`(자기 폴더)입니다.** 섀도 실행이 스윙의 실제 락을
> 점유하면 스윙의 실주문을 막아버리기 때문입니다. 위 1번(구조적 동시 보유 차단)은 **실전
> 단계에서 `shared_lock_dir` 을 `"../kis-protina-curiox/state"` 로 바꾸는 한 줄**로 켜집니다.
> 파일 하나로 섀도·실전을 나누려면 환경변수 `INTRADAY_SHARED_LOCK_DIR=../kis-protina-curiox/state`
> 를 섀도 실행에는 넘기지 않고 실전에만 넘기면 됩니다.
> v0 에서 이미 켜져 있는 것은 2·3번(노출·예산)입니다.
>
> **합산 캡 fail-closed(`swing_exposure_strict`)** — **기본 `true`** 입니다(PR #52 후속 P1).
> 스윙 state 의 누락·손상·읽기 실패·비정상 값(음수·비수치·비유한)을 **노출 불명**으로 보고
> 예산을 0으로 두어 신규 진입을 보류합니다(`Budget.blocked=true`,
> `blocked_reason="swing_exposure_unknown"`). 환경변수 `INTRADAY_SWING_EXPOSURE_STRICT` 는
> **강화(`1`/`true`)만** 가능하며 `false`/`0` 으로 설정 파일의 `true` 를 하향 완화하지 못합니다.
> 설정 파일에서 `swing_exposure_strict: false` 를 명시한 경우에만 꺼지며, 그때 `doctor` 는
> `fail-open` · `실전 불가` 경고를 출력합니다.

## 종료코드

| 코드 | 뜻 |
|---|---|
| 0 | 정상 |
| 2 | 설정 오류(하드캡 초과·범위 오류·파일이 잠금을 열려 함) |
| 4 | 화이트리스트 밖 종목 |
| 9 | **실주문 요청(`--live`·`DRY_RUN=false`·`ALLOW_LIVE=true`) — v0 는 시작하지 않음** |
| 10 | 상한 초과 |
| 12 | 당일 락 중복(다른 트랙/회차가 점유) |
| 13 | 계획 무효 |
| 14 | 시세 조회 실패(fail-closed) |
| 20 | 장중 신규 진입 중단(서킷·F1) |
| 21 | 데이터 무수신(stall) |

## 검증 결과 (2026-12-14, v0.2)

### 단위 테스트

```
python3 -m unittest discover -s kis-intraday-breakout/tests -q
Ran 298 tests — OK (13.1s)
```

C1~C9·F1~F7 각 조건의 통과/차단, E1~E7 우선순위(E1 > E4 같은 봉), 절반 익절 수량, 트레일 무장,
서킷 S1~S5, 하드캡 거부, 락 `O_EXCL`, 스윙 노출 읽기전용 계산, KIS/네이버 응답 파서,
전송기 화이트리스트, `--live` 거부, 주문 토큰 부재, 스윙 호가단위·락 이름·포지션 포맷 호환에
더해 **KIS 일봉 키 정합·F1 영구 금지 집행·전일 종가 보수 판정·게이트 태깅/집계 분리**가 포함됩니다.

### 네이버 7거래일 분봉 리허설 (G0)

| 구간 | 봉 | 신호 | 진입 | 완결 거래 | 승률 | 비용 후 건당 | 합계 | 15:20 미청산 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 12/04·12/07~12/14 (7일) | 4,864 | 3 | 2 | 2 | 100% | +1.94% | **+14,348원** | 0 |

- 12/11 프로티나: 09:32 진입 @71,800 → 09:42 E4 2주 @73,000 → 10:06 E5 3주 @73,100 (+1.57%).
- 12/14 프로티나: 09:31 진입 @75,500(돌파 B, 전일 고가 74,400) → 09:54 E4 2주 @77,800 →
  10:02 E5 3주 @77,100 (+2.31%). **무효 표본** — 아래 §게이트·표본 분리 참고.
- 차단 사유 상위는 **C1(RVOL)** 과 **F1(+10% 초과)** 입니다 — 설계가 의도한 보수적 동작입니다.

### 게이트·표본 분리 (이번 수정의 핵심 결과)

지수 일봉(`sample/KQ11.json`, 233행)으로 60일선을 계산하니 **7거래일 전부가 `restricted`** 입니다.

| 날짜 | 코스닥 종가 | 60일선 | 필터 | AET 블랙아웃 | 표본 | 진입 |
|---|---:|---:|---|---|---|---:|
| 12/04 | 711.39 | 765.39 | OFF | — | restricted | 0 |
| 12/07 | 707.27 | 763.55 | OFF | 창 안 | restricted | 0 |
| 12/08 | 729.53 | 761.80 | OFF | 창 안 | restricted | 0 |
| 12/09 | 724.63 | 760.12 | OFF | 창 안 | restricted | 0 |
| 12/10 | 733.78 | 758.25 | OFF | 창 안 | restricted | 0 |
| 12/11 | 707.88 | 756.80 | OFF | 창 안 | restricted | 1 |
| 12/14 | 734.17 | 755.16 | OFF | 창 안 | restricted · **무효** | 1 |

- **정상 통과 + 유효 표본: 0일 · 0건 · 0원.** 즉 지금 있는 리허설 성과 2건은 **전부 시장 필터
  OFF + 블랙아웃 기간**의 표본입니다. "규칙이 돌았다"는 확인은 유효하지만, 이 숫자를 성과로
  읽으면 안 된다는 사실이 집계에 드러납니다(레드팀 지적 4번의 목적).
- **12/14 무효 표본 사유**: 전일(12/11) 종가가 네이버 **68,900** vs 실제/Yahoo **67,500** 으로 갈립니다.
  네이버 기준 등락은 +9.58%(상한 안)지만 실제 기준 **+11.85%**(F1 초과)라 판정이 뒤집힙니다.
  `totals["valid"]`·`totals["normal_only"]` 에서 빠지고, 원본 집계에는 사유와 함께 남습니다.
- 실시간 섀도(`watch --source shadow`, 2026-12-14 18:22 실행)에서 **F1 영구 금지가 실제로 기록**됐습니다:
  프로티나 12:03 봉 +11.32%(76,700), 큐리옥스 14:10 봉 +10.25%(46,250) → `state/bans-2026-12-14.json`.
  (그 실행이 처음 처리한 봉이 12:03 이었습니다 — 09~12시 봉은 낮 12:04 실행이 이미 처리.) 수정 전에는 이 상황에서 재진입이 열려 있었습니다.

### 인조 거래일 리허설(시험용)

| 날 | 시나리오 | 진입 | 청산 | 손익 |
|---|---|---:|---|---:|
| 12-01 | 09:22 재돌파 → +1.98% 절반 → 트레일 | 2종목 | E4·E5 ×2 | +16,922원 |
| 12-02 | 같은 진입 → 4분 뒤 −1.2% | 2종목 | E1 ×2 | −13,128원, **S2 중단** |
| 12-03 | 시가 +10.4% → F1 | 0 | — | 0 |

3거래일 합계 4건 · 승률 50% · 손익비 1.29 · 비용 후 건당 +0.25% · 15:20 미청산 0건.
**E4→E5 경로, E1 손절, S2 중단, F1 종일 차단이 실제로 실행되는지**를 보이는 것이 목적입니다.

## 한계·미확인 (먼저 읽을 것)

| 항목 | 상태 |
|---|---|
| KIS 실호출 | 2026-12-29 09:01 응답에서 현재가(`FHKST01010100`)의 `stck_sdpr`·VI·정지 필드와 별도 호가(`FHKST01010200`)의 `output1` 가격·잔량을 확인했습니다. 분봉을 `153000`으로 조회하면 미래 30행(15:01~15:30)이 왔고 `acml_vol`은 없었습니다. 감시는 현재 KST(최대 15:30)부터 조회하고 미래 봉을 버립니다. 2026-12-24에는 지수 일봉의 `bstp_nmix_prpr`과 거래대금·거래량 순위 응답을 확인했고, 등락률 순위의 파라미터 길이 오류(`OPSQ2002`)를 수정했습니다. |
| 1분봉 OHLC | 네이버는 종가·누적거래량만 줍니다 → 시가=직전 종가, 고가·저가=종가로 근사. 장중 터치 판정이 **늦어지는 쪽**(보수적)입니다. KIS `FHKST03010200` 은 OHLC 를 주지만 당일 30건/호출 제약이 있습니다. |
| C8·F7 | 리허설 표본에 호가가 없어 **1틱 가정으로 통과**시켰습니다. 실시간 섀도(`--source kis`)에서만 검증됩니다. |
| VI·거래정지 | 현재가의 `vi_cls_code=N`·`temp_stop_yn=N`·`iscd_stat_cls_code=57/55`를 확인했습니다. VI 코드가 `N`이 아니거나 누락되면 F5, 임시정지 값이 `N`이 아니거나 종목 상태가 `58` 또는 누락이면 F6으로 차단합니다. 실제 VI·거래정지 발동 응답은 아직 미확인입니다. |
| 과거 1분봉 | KIS 는 당일 30건·전일 미제공 → **과거 백테스트 불가**. 8거래일 표본은 성과 평가가 아닙니다(설계 §4.1). |
| 비용 상수 | 거래세 0.20%(2026-01-01 시행 증권거래세법 시행령 대통령령 제36001호 — 코스피 0.05%+농어촌특별세 0.15%, 코스닥 0.20%). 위탁 0.015% 는 저장소 기존 보고서 상수로 계좌 수수료 재확인 필요. |
| 전일 종가 소스 | `watch --source kis` 는 KIS 일봉과 네이버 15:30 분봉 종가(`naver_regular_close`)를 대조합니다. 대조값이 없거나 더 오래되면 `single_source` 와 함께 사건·종목별 요약에 `SKIPPED_MISSING` 또는 `SKIPPED_STALE` 을 기록합니다(오래된 값의 날짜·종가 포함). 섀도는 관측을 계속하며, `DRY_RUN=false` 또는 `ALLOW_LIVE=true` 인 엔진 설정은 대조 생략을 `D1` 로 차단합니다. 대조하지 못한 표본은 `normal` 이 아니라 `unverified` 로 셉니다. KIS 종가가 없거나 네이버보다 오래되면 섀도에서도 `D1` 입니다. 허용 오차(기본 0.3%)를 넘으면 항상 `D1` 입니다. 새 표본의 `daily` 는 같은 날짜의 15:30 봉이 있을 때만 `close` 를 교체합니다. `siseJson` 종가에는 넥스트레이드 시간외 거래가 반영될 수 있습니다. |
| 지수 일봉 필드 | `FHKUP03500100` 의 지수 필드명(`bstp_nmix_prpr`)은 **2026-12-24 실호출로 확인**됐습니다. 1회 최대 50건이라 `RestFeed.index_daily` 가 날짜 범위를 과거로 밀며 반복 조회합니다(기본 100거래일·최대 4회). |
| 시장 필터 해석 | 필터는 **진입 필수 조건이 아닙니다**(설계 §1.2). 태그·집계 분리용이므로 필터 OFF 인 날에도 규칙이 서면 진입합니다. 실전에서 막을지는 승격 단계에서 사람이 정합니다. |
| S3 기준 | 일일 손실 한도를 **80만 원(합산 상한)의 2%** 로 계산합니다. 슬리브 총액을 다르게 볼 여지가 있습니다. |
| 락 공유 | v0 기본값은 자기 `state/` 입니다(위 §한도 공유 참고). 실전 전환 시 한 줄 변경 — 아래 §승격 전 보완 참고. |

## 실전 승격 전 보완 2건 (PR #52 반영 · #52 후속 P1 에서 fail-closed 기본값 전환)

### 1) `sleeve.py:59-71` — 스윙 노출 읽기가 **fail-open**

`read_swing_exposure()` 는 스윙 `state/` 디렉터리가 없거나 포지션·장부 파일을 읽지 못하면
**경고만 남기고 사용액 0으로 계산**합니다(`warnings` 누적 후 계속). `compute_budget()` 은 그 0을
그대로 받으므로, 실제로는 스윙이 40만 원을 물고 있어도 장중 트랙이 자기 40만 원을 다 쓸 수
있습니다. 섀도에서는 영향이 0이지만, **실전에서는 합산 80만 원 상한이 깨지는 경로**입니다
(두 트랙이 각각 40만 원 → 80만 원, 이건 정상 범위지만 스윙이 그 이상 보유한 경우 초과).

- 확인된 동작: 디렉터리 없음 → 0 + 경고 / 파일 JSON 깨짐 → 0 + 경고 +
  `tests/test_state_sleeve.py::test_missing_dir_is_zero_with_warning`·`test_corrupt_position_is_warning`
  이 **현재 동작을 고정**하고 있습니다.
- **반영됨**: `Config.swing_exposure_strict` 는 **기본 `true`** 입니다(PR #52 후속 P1).
  `read_swing_exposure()` 의 `warnings` 를 노출 불명(`ok=False`)으로 보고 `compute_budget()` 이
  예산 0·`blocked=true` 로 신규 진입을 보류합니다. 환경변수
  `INTRADAY_SWING_EXPOSURE_STRICT` 는 `config or env` 단조 강화 구조라 `false`/`0` 으로
  `true` 를 완화하지 못합니다. `strict=False`(명시적 파일 opt-out)일 때는 `doctor` 가
  `! 스윙 노출 fail-closed 꺼짐 — fail-open · 실전 불가` 경고를 강제로 출력합니다.
  `StrictExposureTest` 가 기본값·하향 차단·`doctor` 표시를 고정하고, 구 fail-open 동작은
  `test_strict_flag_off_keeps_legacy` 로만 남겼습니다.

### 2) `config.py:219` — 동시 보유 락 공유가 **기본 OFF**

`shared_lock_dir: str = "state"` — 기본값이 **이 트랙 자기 폴더**입니다. 그래서 v0 섀도에서는
스윙 트랙과 **같은 이름의 락을 점유하지 않습니다**(스윙의 실주문을 막지 않기 위해 의도한 기본값).
즉 설계 §3.3 의 "같은 종목 동시 보유 구조적 차단"은 **아직 켜져 있지 않습니다** — 지금 켜져 있는
것은 노출 기반 예산(2·3번)뿐입니다.

- 확인된 동작: `doctor` 가 `공유 락 위치 …/kis-intraday-breakout/state` 와
  `! 공유 락이 이 트랙의 state/ 밖을 가리킵니다` 경고를 출력하는 것으로 확인됩니다.
- **반영됨(옵션)**: 환경변수 `INTRADAY_SHARED_LOCK_DIR` 을 추가해 설정 파일을 바꾸지 않고
  실행별로 락 위치를 분리할 수 있습니다(빈 값 무시, 셸에서 섀도 실행에만 덜 넘김). 실전 G2 진입 시
  `INTRADAY_SHARED_LOCK_DIR=../kis-protina-curiox/state` 를 켜면 됩니다(fail-closed 는 이제 기본
  `true` 라 따로 켤 필요가 없고, `INTRADAY_SWING_EXPOSURE_STRICT=1` 을 함께 넘겨도 동일합니다).

## 다음 단계

1. 집 PC에서 `watch --once --source kis` 로 **응답 필드 확인**(토큰 필요, 주문 0건). 이번에 추가한
   지수 일봉(`FHKUP03500100`, `bstp_nmix_prpr`)과 전일 종가 대조(네이버)도 같이 확인됩니다.
2. 4주간 매일 분봉 저장 + 실시간 섀도(G1). 통과 기준 M1~M10 — 특히 M5 승률 ≥46%, M6 비용 후
   손익 > 0, M8 15:20 미청산 0건. **판정은 `normal_only` 칸으로** 합니다(필터·블랙아웃
   기간 표본은 빼고). 4주간 `restricted` 만 쌓이면 표본이 부족하다고 판정해야 합니다.
3. G1 통과 뒤 `shared_lock_dir` 을 스윙 `state/` 로 바꿔 락 공유를 켜고(위 §승격 전 보완 2건의
   fail-closed 보완과 함께), G2(종목당 2주) 로 소액 실전. **v1(웹소켓)** 은 v0 섀도 로그와
   M4(추격률)·M6 이 실제로 좋아질 때만.
