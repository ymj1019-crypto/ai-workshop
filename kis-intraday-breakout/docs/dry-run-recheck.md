# kis-intraday-breakout DRY_RUN 재검증 체크리스트 (Windows 집 PC)

> **v0 는 REST 섀도 전용이며 실주문 코드가 없습니다.** 이 문서는 집 PC(Windows, Python 3.15, 명령어 `python`)에서 오프라인 재검증 스크립트를 돌리고, 별도 수동 확인 항목과 표본 분리 기준을 기록하기 위한 체크리스트입니다.
>
> **작성 시점에는 어떤 점검도 실행하지 않았습니다.** 아래 모든 항목은 `미실행` 상태로 남겨 두었으며, 실행한 뒤 실제 결과만 기록하세요.

---

## 1. 사전 확인

- [ ] 작업 저장소 루트에서 실행 준비가 되어 있는가? (다른 워크트리/브랜치 혼동 주의)
- [ ] `python --version` 이 Python 3.15 환경인지 확인했는가?
- [ ] 현재 셸(PowerShell 등)에 `DRY_RUN=false` 또는 `ALLOW_LIVE=true` 가 남아 있지 않은가?
  - 스크립트는 부모 환경의 `DRY_RUN`/`ALLOW_LIVE` 를 덮어 숨기지 않고 이상 시 `FAIL` 로 보고한다.
- [ ] 현재 셸에 `KIS_*`·`INTRADAY_*`·`MAX_PER_SYMBOL_KRW`·`MAX_TOTAL_KRW` 환경변수가 잡혀 있어도 오프라인 점검 스크립트 자식 프로세스에서는 자동 제거된다.
- [ ] `.env`, 토큰 캐시(`state/token_cache.json`), 키 파일의 내용을 출력하거나 커밋하지 않는가?
- [ ] `config*.json`, `env.example`, `intraday/guard.py` 를 수정하지 않은 상태인가?
- [ ] 실행 전 `DRY_RUN=true`, `ALLOW_LIVE=false` 및 섀도 설정(`shared_lock_dir: "state"`, `swing_exposure_strict: true`)이 유지되어 있는가?

---

## 2. 오프라인 자동 점검 실행 방법 및 결과 읽는 법

### 실행 명령 (저장소 루트 기준)

```powershell
python kis-intraday-breakout/tools/dry_run_recheck.py
```

- 표준 라이브러리만 사용하며 네트워크 호출, `--source kis`, `fetch`, `watch`, `scan` 을 실행하지 않는다.
- `doctor` 와 리허설은 임시 폴더에 만든 `config.example.json` 사본으로 실행한다.
  - `state_dir`, `log_dir`, `shared_lock_dir`, `universe.scanner.cache_dir`, `api.cooldown_file` 은 임시 폴더로 돌린다(원본 `state/`, `logs/` 쓰기 방지).
  - `sample_dir`, `swing_state_dir` 은 트랙 폴더 기준 절대경로로 바꿔 해석이 깨지지 않게 한다. 스윙 트랙의 `state/` 는 원본 경로를 **읽기 전용**으로 참조한다(쓰지 않음).
  - 점검 종료 시 임시 폴더를 삭제한다.
- 단위 테스트(`tests/test_*.py`)는 파일 단위로 최대 4개 프로세스로 병렬 실행한다.

### 종료코드

| 종료코드 | 의미 |
|---:|---|
| `0` | 모든 점검 항목 통과 (`PASS`) |
| `1` | 1개 이상 점검 실패 (`FAIL`) 또는 실행 예외/시간 초과 |

### 항목별 읽는 법

| 항목 | 기대 결과 | 실패(`FAIL`) 시 확인 포인트 |
|---|---|---|
| 부모 환경변수(`DRY_RUN`/`ALLOW_LIVE`) | 미설정 또는 `DRY_RUN=true` / `ALLOW_LIVE=false` | 셸 환경변수 정리 후 재실행(스크립트가 덮어 숨기지 않음) |
| `(a) env.example 기본 잠금` | `DRY_RUN=true`, `ALLOW_LIVE=false` 각 1회 | `kis-intraday-breakout/env.example` 변경/중복 키 확인 |
| `(b) runner.py doctor` | 종료코드 `0` | 출력 끝부분의 설정/경로/import 오류 확인 |
| `(c-1) --live doctor` | 종료코드 `9` + `[차단]` 줄의 해당 사유 | 전역 옵션 `--live` 가 서브커맨드 앞에서 차단되는지 확인 |
| `(c-2) DRY_RUN=false doctor` | 종료코드 `9` + `[차단]` 줄의 해당 사유 | `guard.v0_shadow_gate` 차단 동작 확인 |
| `(c-3) ALLOW_LIVE=true doctor` | 종료코드 `9` + `[차단]` 줄의 해당 사유 | `guard.v0_shadow_gate` 차단 동작 확인 |
| `(d) 단위 테스트(병렬)` | 모든 `test_*.py` 종료코드 `0` 및 파일당 실제 실행(건너뜀 제외) 1개 이상 | 출력된 실패 테스트 이름(`FAIL:`/`ERROR:`)과 원문 끝부분 확인 |
| `(e-1) rehearsal --simulated` | 종료코드 `0` | 인조 거래일 리허설 오류/시간 초과 확인 |
| `(e-2) rehearsal (기본)` | 종료코드 `0` | `sample/` 내 저장 샘플 경로 및 리허설 오류 확인 |
| `(f) 파일 무결성(SHA-256)` | `config*.json`, `env.example`, `intraday/guard.py` 전후 동일 | 추가/삭제/변경된 파일과 해시 변경 내역 확인 |
| `(g) 원본 state/·logs/ 무변경` | 파일 목록·크기·수정 시각 전후 동일 | 점검 중 다른 `watch`/`scan` 이 돌고 있었는지 확인 후 재실행 |

### 알려진 사항 (숨기지 말고 그대로 기록)

- Windows 환경에서 `test_scanner.RunLockTest.test_lock_blocks_second_holder_and_releases` 가 `KeyError 'pid'` 로 실패하는 것으로 알려져 있다(**수정 전 `main` 에서도 동일**). 로컬 브랜치 `fix/intraday-windows-run-lock` 의 수정이 포함된 코드에서는 통과해야 하며, 그때 이 실패가 나오면 새 문제로 본다.
- 이 실패가 발생해도 스크립트는 **정상적으로 `FAIL`(종료코드 `1`)로 보고**하며 실패 테스트 이름을 출력한다.
- 결과 기록 시 위 알려진 실패 **외에 추가 실패가 없는지** 반드시 구분해서 적는다.

---

## 3. 사용자가 직접 할 KIS 조회 전용 확인 항목 (**자동 실행 안 함**)

> 아래 항목은 **오프라인 재검증 스크립트에서 자동 실행하지 않습니다.**
> 근거: [`kis-intraday-breakout/README.md`](../README.md) 의 `한계·미확인`, `시장 전체 돌파 스캐너`, `다음 단계`.
> KIS 접근토큰은 직접 발급하지 않고(POST 없음), `KIS_ACCESS_TOKEN` 환경변수 또는 스윙 트랙의 `state/token_cache.json` 을 **읽기만** 합니다.

- [ ] **(수동, 자동 실행 안 함)** `python kis-intraday-breakout/runner.py watch --once --source kis` 실행 후 오류/종료코드 확인 (실주문 0건, 조회 전용)
- [ ] **(수동, 자동 실행 안 함)** 필요 시 스캐너 설정 사본으로 `python kis-intraday-breakout/runner.py --config kis-intraday-breakout/config.scanner.json scan --once --source kis` 1회 실행
- [ ] **(수동, 자동 실행 안 함)** 현재가(`FHKST01010100`, `output`) 응답 필드 확인: `stck_sdpr`, `vi_cls_code`, `temp_stop_yn`
  - 코드(`feed_rest.parse_quote`)는 이 응답에서 `askp1`/`bidp1`/`askp_rsqn1`/`bidp_rsqn1` 과 `trht_yn` 도 읽지만, KIS 공식 예제의 현재가 필드 목록에는 없다. 실제 응답에 있는지 적는다.
  - 호가가 없으면 `0` 이 되어 C8 에서 탈락한다. `trht_yn` 이 없으면 거래정지를 **감지하지 못한다**(공식 필드는 `temp_stop_yn`, 현재 `parse_quote` 는 읽지 않음).
- [ ] **(수동, 자동 실행 안 함)** 호가 필드의 공식 위치 참고: 호가/예상체결 `FHKST01010200` 의 `output1`(`askp1`, `bidp1`, `askp_rsqn1`, `bidp_rsqn1`). 현재 코드는 이 TR 을 호출하지 않는다.
- [ ] **(수동, 자동 실행 안 함)** 순위 API 응답 확인: `FHPST01710000`·`FHPST01700000` 응답 키(`output`/`Output`, `mksc_shrn_iscd`/`stck_shrn_iscd`), 시장 코드 `0000` vs `0001`/`1001`, 모의 지원 여부, `avrg_vol` 기간 의미
- [ ] **(수동, 자동 실행 안 함)** 지수 일봉(`FHKUP03500100`, `bstp_nmix_prpr`, 1회 최대 50건 페이지 조회) 및 MA60 산출 여부 확인
- [ ] **(수동, 자동 실행 안 함)** KIS 일봉 직전 종가 vs 네이버 전일 종가 대조(`prev_close_tolerance_pct`, 기본 0.3% 초과 시 `D1` 진입 차단) 확인
- [ ] **(수동, 자동 실행 안 함)** 1분봉 증분 조회(`stck_cntg_hour`, 중복 제거) 동작 확인
- [ ] **(수동, 자동 실행 안 함)** 비용 상수 확인: 계좌 실제 위탁 수수료율(기본 가정 0.015%) 재확인, 거래세율(0.20%) 참고
  - 설계 §4.5 의 손익분기 승률 45.8% 는 거래세 0.15%(왕복 비용 0.45%) 가정이다. 0.20% 로 바꾸면 왕복 0.50%, `1.70 / (1.70 + 1.90)` = **약 47.2%** 다. 이에 따라 M5 통과 기준을 46% 에서 **48%** 로 올렸다(2026-12-28 사용자 결정).

---

## 4. 합산 캡 수정(당일 매수 총액 기준) 병합 전후 섀도 표본 분리

합산 캡 계산 로직의 수정(**당일 매수 총액 기준**)이 병합된 시점을 기준으로 섀도 표본을 반드시 나눠 기록·해석한다.

- **병합 전 표본**과 **병합 후 표본**을 같은 승률·손익·예산 차단 집계에 섞지 않는다.
- 각 표본 묶음에 다음 메타데이터를 함께 남긴다.
  - `cap_basis`: `buy_sell_sum`(수정 전, 매수+매도 합산) / `daily_buy_total`(수정 후, 종목별·합산 한도 모두 당일 매수 총액 + 한도 90% 이상 매수 종목 재진입 금지)
  - 기준 커밋 SHA 및 병합 구분 (`합산 캡 수정 전` / `합산 캡 수정 후`)
  - 수집 기간(날짜 범위) 및 `universe.mode` (`static` / `scanner` / `fixed_watch_symbols`)
  - `swing_exposure_strict` 값(기본 `true`, fail-closed) 및 `shared_lock_dir` 위치(기본 `state`, 자기 폴더)
- 저장 스냅샷 리허설(예: 2026-12-24) 결과는 동작 확인용이며 성과 표본에 넣지 않는다.
- README 의 표본 분리 기준을 그대로 적용한다.
  - `sample_bucket`: `normal` / `restricted`(시장 필터 OFF 또는 블랙아웃) / `unverified`(필터 불명 또는 코스피 `034020` 의 `NOT_APPLICABLE`)
  - `invalid_sample`: 전일 종가 소스 불일치 등으로 무효 표시된 날짜(예: `2026-12-14`)는 별도 표기하고 `normal_only` 집계에서 제외
  - 승격 판단은 **`normal_only` 칸** 기준으로 하며, 병합 전후 비교 시에도 `normal_only` 끼리 비교한다.

---

## 5. 중단 조건

아래 중 하나라도 해당하면 즉시 추가 실행·승격을 중단하고, 원문 로그(키·토큰·계좌번호 마스킹)를 보존한 뒤 원인을 확인한다.

- `(c-1)`~`(c-3)`(`--live`, `DRY_RUN=false`, `ALLOW_LIVE=true`) 중 하나라도 종료코드 `9` 가 아닐 때
- `env.example` 의 `DRY_RUN=true` / `ALLOW_LIVE=false` 불일치 또는 부모 환경변수 오염이 확인될 때
- 점검 전후 `config*.json`, `env.example`, `intraday/guard.py` SHA-256 해시가 달라졌을 때
- `test_guard.py` 실패(주문 TR/경로/POST 금지 등 안전선 위반 포함)
- 알려진 실패(`test_scanner.RunLockTest.test_lock_blocks_second_holder_and_releases`, `KeyError 'pid'`) **외의** 신규 단위 테스트 실패가 발생했을 때
- `doctor` 출력에 `swing_exposure_strict=false`(fail-open · 실전 불가) 또는 의도하지 않은 외부 `shared_lock_dir` 경고가 나타났을 때
- 리허설 종료코드가 `0` 이 아니거나, 원본 `state/`·`logs/` 에 예기치 않은 파일이 생성·수정되었을 때
- 수동 KIS 조회 시 `EGW00123`(토큰 만료, 종료코드 `14`), `EGW00201`/429 유량 제한 반복, 또는 `state/scanner/watch-rejected-*.jsonl` 무결성 거부가 발생할 때

---

## 6. 결과 기록 칸

> 실행 전에는 `미실행` 상태를 유지한다. 실행하지 않은 결과를 `PASS` 로 적지 마세요.

### 실행 정보

| 항목 | 기록 |
|---|---|
| 실행 일시 | |
| OS / Python 버전 | |
| 명령어 | `python kis-intraday-breakout/tools/dry_run_recheck.py` |
| 대상 커밋 SHA | |
| `cap_basis` | `[ ] buy_sell_sum   [ ] daily_buy_total` |
| 합산 캡 표본 구분 | `[ ] 병합 전   [ ] 병합 후 (당일 매수 총액 기준)` |
| 실행 스크립트 종료코드 | `미실행` |
| 총 소요 시간 | |

### 오프라인 자동 점검 결과

| 항목 | 상태 (`미실행`/`PASS`/`FAIL`) | 종료코드 / 수치 | 비고 |
|---|---|---|---|
| 부모 환경변수(`DRY_RUN`/`ALLOW_LIVE`) | `미실행` | | |
| `(a) env.example 기본 잠금` | `미실행` | | |
| `(b) runner.py doctor` | `미실행` | | |
| `(c-1) --live doctor` | `미실행` | | 기대 `9` |
| `(c-2) DRY_RUN=false doctor` | `미실행` | | 기대 `9` |
| `(c-3) ALLOW_LIVE=true doctor` | `미실행` | | 기대 `9` |
| `(d) 단위 테스트(병렬)` | `미실행` | 통과 파일 / 전체, 실행 테스트 수 | |
| `(e-1) rehearsal --simulated` | `미실행` | | |
| `(e-2) rehearsal (기본)` | `미실행` | | |
| `(f) 파일 무결성(SHA-256)` | `미실행` | | |
| `(g) 원본 state/·logs/ 무변경` | `미실행` | | |

### 알려진 실패 확인

| 테스트 이름 | 상태 (`미실행`/`재현`/`미재현`/`다른 오류`) | 비고 |
|---|---|---|
| `test_scanner.RunLockTest.test_lock_blocks_second_holder_and_releases` | `미실행` | 알려진 오류: `KeyError 'pid'` (수정 전 `main` 동일) |

### 수동 KIS 조회 전용 확인 결과 (자동 실행 안 함)

| 항목 | 상태 (`미실행`/`PASS`/`FAIL`/`보류`) | 비고 |
|---|---|---|
| `watch --once --source kis` | `미실행` | |
| `scan --once --source kis` | `미실행` | 필요 시 |
| 현재가 `FHKST01010100` 필드(`stck_sdpr`, `vi_cls_code`, `temp_stop_yn`) | `미실행` | |
| 현재가 응답에 `askp1`/`bidp1`/`askp_rsqn1`/`bidp_rsqn1`·`trht_yn` 이 실제로 있는가 | `미실행` | 공식 예제 목록에는 없음 |
| 순위 API 응답 키·시장 코드·모의 지원·`avrg_vol` | `미실행` | |
| 지수 일봉(`FHKUP03500100`, `bstp_nmix_prpr`, 50건 페이지) | `미실행` | |
| KIS vs 네이버 전일 종가 대조(`D1`) | `미실행` | |
| 1분봉 증분 조회(`stck_cntg_hour`, 중복 제거) | `미실행` | |
| 비용 상수(수수료 0.015% / 거래세 0.20%) 확인 | `미실행` | |

### 특이사항 및 후속 조치

- (여기에 기록 — 계좌번호, API 키, 토큰, 실명, 개인 경로 기재 금지)
