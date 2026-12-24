# kis-trader-v3 — v3 설계 계산 모듈 (표준 라이브러리만)

`data/reports/final-trading-v3-blueprint-20261204.md` 청사진의 부속 코드입니다.
집 PC(`C:\kis-trader-pc-2`)에 복사해 쓰는 것을 전제로, **주문을 내지 않는 계산·정책 모듈만**
담았습니다. 외부 패키지 없이 파이썬 3.8+ 표준 라이브러리로 동작합니다.

| 파일 | 역할 |
|---|---|
| `scanner.py` | KIS 순위 API 파라미터 빌더(거래대금·등락률·체결강도), `TokenBucket` 유량 제어(실전 14/s·신규 2/s), 오류 분류(`EGW00201`·`EGW00300`·`EGW00123`·`MCA05918`·HTTP 429/5xx), `RetryPolicy` 지수 백오프, `TokenManager` Single-flight 토큰, `OrderRetryGuard` 주문 재전송 전 대사, L1/L2 가격·유동성·상한가 필터, 후보 합집합 |
| `sector.py` | 섹터 바스켓 20일 모멘텀·상대강도, 클러스터 돌파(3종목+) 감지, 비레버리지 국내주식형 현물 ETF 필터(AUM·거래대금·스프레드·괴리율), LP 호가 공백 시간대(09:00~09:05, 15:20~15:30) 차단 |
| `strategy_v3.py` | 시장 체제(normal/caution/danger), 전략 B(섹터 후발 눌림목), 전략 A(클러스터 섹터 ETF), 100점 팩터 점수, +3% 추격 금지, 고정 -7%/+20%/60일 청산 + 1R 이후 5분봉 VWAP 이탈 정리 |
| `risk.py` | 계좌 1% 리스크 사이징(1회 약 21만 원, 상한 30만 원), 섹터 상한 2종목, 일 -1.5%/-3%·주 -4%·5연패 중단, DD 램프(-3%/-5%/-8%) |
| `test_v3.py` | 위 4개 모듈의 단위 테스트 82개(네트워크·실계좌 불필요) |

## 테스트 실행

저장소 루트에서:

```
python3 -m unittest discover -s work/ai-workshop-repo/kis-trader-v3 -v
```

폴더 안에서:

```
cd work/ai-workshop-repo/kis-trader-v3
python3 -m unittest test_v3 -v
```

2026-12-04 실행 결과: **76개 테스트 전부 통과** → 2026-12-23 주의급 결함 6건 보완 회귀 6건 추가로 **82개 전부 통과**(`Ran 82 tests ... OK`).
네트워크를 쓰지 않으므로 장 마감·휴장일에도 그대로 돌릴 수 있습니다.

## DRY_RUN 기본 원칙

- **`DRY_RUN=true`가 기본값입니다.** 이 폴더의 모듈은 주문 함수 자체를 갖지 않으므로,
  실행기(`auto_trader.py`)가 `DRY_RUN` 분기를 지우기 전에는 실주문이 나갈 수 없습니다.
- 실주문 전환은 청사진 §8 게이트(G1 → G3-1 섀도 → G3-2 소액 → G3-3)를 통과한 뒤
  **사용자가 직접** 합니다.
- 앱키·계좌번호·비밀번호는 이 폴더나 문서에 넣지 않습니다. `.env` 또는 OS 자격증명
  저장소에 두고 로그에서는 마스킹합니다.
- 검증 중에는 실전 앱키 + 로컬 가상 체결을 씁니다(모의 계좌는 순위 API 미지원이라
  v3 스캔을 검증할 수 없음).

## 실행기에 붙이는 순서 (요약)

```
08:20  L1: 일봉 캐시 갱신 → scanner.l1_pass() → 감시풀 200~300
08:40  sector.sector_momentum() → 강한 섹터 목록
08:50  strategy_v3.market_regime() → normal/caution/danger
09:00  WebSocket 41슬롯 구독(보유 + 후보 32 + 체결통보 1)
09:05  strategy_v3.strategy_b_signal() → 점수 상위 → 09:05~09:20 진입
       (strategy_v3.chase_allowed()로 +3% 초과 스킵)
09:05~15:20  5분마다 L2 스캔(scanner.scan_requests() 5~6콜)
             클러스터 감지 시 sector.detect_clusters() → ETF 1건
             보유: strategy_v3.decide_exit() 로 손절/익절/시간/VWAP 정리
15:20  당일 손익 기록, 1분봉 저장 마감
```

REST 호출은 반드시 `scanner.TokenBucket` 하나를 통과시키고, 주문·잔고는 스캔보다
우선순위를 높입니다. 주문 타임아웃이 나면 `OrderRetryGuard.submit(order_fn, lookup_fn)`로
당일 주문체결조회를 먼저 확인한 뒤에만 재전송합니다.

## 파라미터

- 필터·가격대: `scanner.FilterParams`, `scanner.RATE_PROFILES`
- 전략·청산·점수: `strategy_v3.PARAMS`, `strategy_v3.FACTOR_WEIGHTS`
- 리스크·DD: `risk.DEFAULTS`
- ETF 필터: `sector.ETF_*`

값은 모두 **설계 기준 가정치**입니다. 실계좌 금액·종목·수익률이 아니며, 게이트를
통과하며 조정하는 출발점입니다.

## 주의급 결함 6건 보완 (2026-12-23, 탭오이)

1. `scanner.classify_response` — 빈 응답·비-dict·`rt_cd` 누락을 `ok`가 아니라 `error`로 분류(fail-closed).
2. `strategy_v3.score_candidate` — 라이브 전용 축(체결강도·수급 등)이 `None`이면 0점으로 깎지 않고 결측 축을 표시. *(PR #53 후속 P1 에서 100점 재환산은 제거 — 아래 후속 보완 참고)*
3. `risk.entry_gate` — 일간·주간 손익·DD가 모두 `None`인 초기 상태를 `cold_start=True` 중립 상태로 분리. *(PR #53 후속 P1 에서 `observation="cold_start"` 명시 확인 시에만 허용하도록 강화 — 아래 후속 보완 참고)*
4. `strategy_v3.strategy_b_signal` — `len(bars) < trend_ma_long`(60봉 허용)으로 `scanner.MIN_HISTORY_DAYS=60`과 정합.
5. `strategy_v3.market_regime` — 지수 20봉 미만은 `code="INDEX_HISTORY_SHORT"`·`data_insufficient=True`로 명시(상태는 안전하게 caution 유지).
6. `sector.EtfInfo` — 메타 수치 기본값을 `0.0`에서 `None`(미수집)으로 바꾸고 `etf_filter_check`·`etf_missing_metadata` 로 '미확인'과 '0 미달'을 구분.

## PR #53 후속 P1 보완 (2026-12-24)

뮤지(구 뮤즈) 레드팀 검토 P1 지적 2건을 반영했습니다.

1. **콜드스타트 vs 손익 피드 장애 구분 (`risk.entry_gate`·`risk.is_cold_start`)** — 이전에는 일간·주간 손익·DD가 모두 `None`이면 무조건 `cold_start` 로 게이트가 열렸습니다. 이제 `observation` 인자로 관측 상태를 명시 구분합니다.
   - `"cold_start"` — 손익 피드 정상 조회 결과 **미거래/초기 상태 확인됨**. 전부 `None`이면 중립 초기 상태(`cold_start=True`, multiplier 1.0, 정상 슬롯) 허용(연패·섹터·슬롯 상한은 그대로).
   - `"observed"` — 정상 관측. 일부라도 `None`이면 기존 게이트가 차단하고, 전부 `None`이면 관측 불가로 차단.
   - `"feed_error"` — 피드 장애. 값 유무와 관계없이 **무조건 차단(fail-closed)**, `feed_error=True`.
   - 미지정(`None`)·기타 — 관측 상태 미확인. 전부 `None`이면 콜드스타트가 아니라 관측 불가로 **차단(fail-closed)**.
   - 반환에 `feed_error`·`observation` 필드와 차단 시 `multiplier=0.0`·`max_positions=0` 추가.
2. **결측 축 점수 부풀림 방지 (`strategy_v3.score_candidate`)** — 결측 축은 0점으로 두고 **원래 총 가중치(기본 100) 분모를 유지**합니다. 남은 축만으로 100점 만점 재환산하지 않으므로 결측이 있어도 점수가 부풀지 않습니다(예: strength 결측·나머지 52.5점 → 구 61.76점 → 52.5점). 대신 검증된 축만으로 60점 도달은 그대로 가능합니다(strength·flow 결측 시 검증 축 상한 75점). 반환에 `incomplete_axes`(결측 여부)·`max_possible`·`total_weight` 를 추가하고 `missing`·`available_weight` 는 유지합니다.

- **선택 근거**: 결측 축 0점 + 원래 총 가중치 분모 유지는 기존 배점표(FACTOR_WEIGHTS 합 100)와 100점 만점 스케일을 그대로 보존하고, 입력 누락이 점수를 **올리는** 경로를 원천 차단합니다. `incomplete_axes` 로 소비자가 결측 후보를 명시적으로 구분할 수 있습니다.
- **회귀 테스트**: `test_v3.py::TestWarningDefects.test_2_score_missing_axis_not_inflated`·`test_3_cold_start_is_separate_state`·`test_7_feed_failure_all_none_is_fail_closed`. `python3 -m unittest discover -s kis-trader-v3` → 83 tests OK.

## 아직 확인해야 하는 것

1. `FID_TRGT_EXLS_CLS_CODE` 10자리 순서 — 2026-12-24 공식 예제 저장소(`koreainvestment/open-trading-api`)
   도큐스트링으로 자리 순서를 확인했습니다: 1 투자위험/경고/주의 · 2 관리종목 · 3 정리매매 ·
   4 불성실공시 · 5 우선주 · 6 거래정지 · 7 ETF · 8 ETN · 9 신용주문불가 · 10 SPAC.
   기본값 `0000001101`은 7·8·10번째(ETF·ETN·SPAC)만 제외하는 **현금 전용 정책** 그대로 두었고
   (9 신용주문불가는 제외 안 함 — PR #59의 `0000001111`과는 이 9번째 비트 하나만 다름), 실호출 대조는
   2026-12-05 `run_check` 거래대금 순위 1회(30건 수신)까지입니다.
2. 실제 섹터 ETF 코드·AUM·괴리율 — `sector.SECTOR_ETF_MAP_EXAMPLE`은 예시입니다.
   운영은 `data/sectors.json`에서 읽고 매일 갱신하세요.
3. KIS 유량 정책(실전 18/s, 신규 3일 3/s, 모의 1/s) — 공지가 바뀌면 `RATE_PROFILES`만 수정.
4. 과거 분봉 백테스트는 KIS로 불가능합니다(당일 분봉 30건/콜). 1분봉을 매일 저장해
   6개월 뒤 5분봉 VWAP 규칙을 재검증합니다.
