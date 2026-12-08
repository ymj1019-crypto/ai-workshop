# AF 데이터 수집기 (KRX Open API · OpenDART)

`KR Alpha Finder`의 **AF-G0 데이터 계층**입니다. 엔진(`../research/`)은 합성 픽스처로만
돌고 있었고, G0은 "날짜가 찍힌 실제 시장 데이터"가 없어 막혀 있었습니다. 이 패키지가
그 원본을 받아 **날짜·시장별 파티션**으로 쌓습니다.

| 항목 | 값 |
|---|---|
| 원천 | KRX Open API(승인 7개 서비스), OpenDART |
| 저장 형식 | Parquet(pyarrow 있을 때) · CSV 대체 가능 |
| 파티션 | `<dataset>/market=<시장>/key=<YYYY-MM-DD>/` |
| 테스트 | `python3 -m pytest data/tests` → **157 passed** (네트워크 없이) |
| 실호출 검증 | KRX 2026-12-03~07, 2026-01-01~02 백필 성공 / OpenDART는 **미검증**(아래 참고) |
| 미조인 분류 | **합성 fixture로만 검증** — 실제 109건 분류는 **아직 미실행** |

```
data/
├── krx_client.py        승인 7개 서비스 얇은 클라이언트 (키·날짜·빈 응답·재시도)
├── opendart_client.py   corpCode.xml(ZIP) · company.json · list.json(페이지네이션)
├── krx_calendar.py      휴장표 코드 자산 + 빈 응답 3분기(휴장/보류/장애) 판정
├── krx_calendar_data.json  검증된 휴장일 표(2026년 17일 · 2025-12) — 출처 병기
├── safety.py            일일 호출 카운터(80%/95%) · 체크포인트 · 스로틀 · 재시도 금지
├── store.py             결정적 파티션 저장소 (매니페스트·멱등·해시 무결성)
├── backfill.py          재개 가능한 날짜 범위 백필 CLI (+ dry-run 비용 계획)
├── unmapped.py          KRX↔OpenDART 미조인 자동 분류 + ticker↔ISIN + 2단 조인
├── _http.py             stdlib GET + 지수 백오프 재시도 (공용)
└── tests/               픽스처 기반 157건
```

## 1. 키 설정 — 리포지토리에 절대 넣지 않는다

두 키 모두 **환경변수로만** 읽습니다. 코드·픽스처·매니페스트 어디에도 값이 남지 않고,
`repr()`에도 마스킹됩니다.

```bash
# 이미 만들어 둔 비밀 파일(리포지토리 밖)
set -a; . /workspace/.secrets/krx.env;      set +a   # KRX_AUTH_KEY
set -a; . /workspace/.secrets/opendart.env; set +a   # OPENDART_API_KEY
```

키가 없으면 **요청을 보내기 전에** `KRXAuthError` / `DartAuthError`로 멈춥니다.
키 없는 401을 호출 한도로 태우지 않기 위해서입니다.

## 2. 백필 실행

```bash
cd kr-alpha-finder

# 계획만 확인 (호출 0회, 키도 필요 없다) — 예상 호출 수가 실제와 ±0으로 맞는다
python3 -m data.backfill --from 2026-12-01 --to 2026-12-07 --dry-run

# 실제 수집 — 시세·지수·종목 마스터 전부
python3 -m data.backfill --from 2026-12-01 --to 2026-12-07

# 시세·지수만 (마스터 2×250콜을 아끼고 싶을 때)
python3 -m data.backfill --from 2025-01-01 --to 2026-12-07 --datasets krx_daily_quotes,krx_index_series

# 실행 시각을 고정해 재현(판정 규칙은 시각과 무관하지만, 기록용으로)
python3 -m data.backfill --from 2026-12-04 --to 2026-12-07 --now 2026-12-09T21:30:00+09:00
```

dry-run 출력(1년치):

```
[dry-run] 2025-12-01 ~ 2026-12-07 · 데이터셋 3종 · 예상 호출 1,777회 (호출은 하지 않는다)
  기간: 평일 266 · 거래일 249 · 휴장 17 · 주말 106 · 보류 0 · 달력미보장 0
  데이터셋별 예상 호출
    · krx_daily_quotes   하루 2회 · 거래일 498회 + 휴장 확인 34회 = 532회
    · krx_index_series   하루 3회 · 거래일 747회 = 747회
    · krx_stock_master   하루 2회 · 거래일 498회 = 498회
  일 최대 7회 (일 한도 10,000의 0.07%) · 총 1,777회 (한도의 17.8%)
  일별 누적
    2025-12-01 (월) TRADING 7회 · 누적 7회 (일 한도 0.07%)
    ...
  · 마스터 2종 포함(krx_stock_master: KOSPI·KOSDAQ)
```

실행 출력은 하루 한 줄입니다.

```
2026-12-07 (월) 저장 7개 파티션/5,678행
기간 2026-12-03 ~ 2026-12-07: 거래일 3일 · 휴장 0일 · 저장 21개 파티션/17,034행 · 오류 0건 · HTTP 21회 · 무결성 21개 검사/실패 0
```

- **재개 가능**: 파티션마다 매니페스트가 있어, 같은 명령을 다시 돌리면 이미 받은 날짜는
  HTTP 호출 없이 `건너뜀`으로 넘어갑니다. 중간에 죽어도 다음 실행이 이어받습니다.
- **재개 판정이 해시를 본다**: 기본값이 `verify()`입니다. 12바이트로 잘린 파티션은
  "이미 수집됨"으로 건너뛰지 않고 **다시 받아 고칩니다**(로그에 `복구 1`).
  `--no-verify`로 옛 동작(존재만 확인)을 쓸 수 있지만, 그 경로는 조용한 구멍을 남깁니다.
- **종료 시 무결성 감사**: 요청한 데이터셋의 **전 파티션 해시를 검사**합니다
  (`--skip-audit`로 생략). 실패는 `무결성 ... 실패`로 출력되고 종료 코드 1입니다.
- **멈추지 않음**: 한 엔드포인트가 실패해도 그 날 나머지는 계속 받고, 오류는 날짜별로
  모아 마지막에 `오류 N건`으로 보고합니다(`--fail-fast`로 즉시 중단 가능).
- **주말은 호출하지 않음**(로컬 판정). **공휴일은 표로 알므로** 시세 2종만 확인하고 끝냅니다.
- **시세 2종 선호출**: 둘 다 빈 응답이면 그날은 끝냅니다(지수·마스터 호출 0). 그래서
  1년치 호출이 `거래일 249×7 + 휴장 17×2 = 1,777회`가 됩니다 — 보고서 수치와 코드가 같습니다.
- 종료 코드: `0` 정상, `1` 수집 오류·무결성 실패, `2` 설정 오류(키·인자).

### 주요 옵션

| 옵션 | 뜻 |
|---|---|
| `--dry-run` | 계획만(호출 0). 거래일·휴장·주말·보류·데이터셋별 호출 수·일별 누적 % |
| `--interval` | 요청 사이 최소 간격(기본 **0.65초** — 조이 C7) |
| `--no-verify` | 재개 판정에서 해시를 보지 않는다 |
| `--skip-audit` | 종료 시 전 파티션 해시 검사 생략 |
| `--daily-limit` | 일일 호출 한도(기본 10,000 — KRX 약관). 80% 경고·95% 정지 |
| `--state-dir` | 카운터·체크포인트 위치(기본 `<root>/_state`) |
| `--now` | 실행 시각 고정(ISO8601). 재현·검증용 |

## 3. 휴장 캘린더와 "빈 응답" 3분기

KRX Open API는 **거래일 캘린더를 제공하지 않습니다**(FAQ). 그래서 휴장을 "빈 응답"으로만
알 수 있었고, **당일 데이터가 아직 게시 전인데 실행하면 거래일이 휴장으로 기록**됐습니다.
이제 휴장표가 코드 자산(`krx_calendar_data.json`)이고, 빈 응답은 셋으로 나뉩니다.

| 판정 | 뜻 | 동작 |
|---|---|---|
| `HOLIDAY` | 표에 있는 휴장일 | 저장하지 않음. **표와 응답을 대조**해 불일치면 경고 + 거래일 처리 |
| `PENDING` | 거래일이지만 **직전 거래일 데이터가 아직 게시 전**(익영업일 08:00) | 보류. 다음 실행에서 채움 |
| `FAULT` | 거래일인데 게시 시한이 지났는데 비었다 / **달력에 없는 날** | **오류로 승격** (`오류 N건`, 종료 코드 1) |

- 게시 시각은 KRX FAQ 그대로 **다음 영업일 08:00 KST**입니다. 금요일 데이터의 게시 시한은
  월요일 08:00이고, 12/24 데이터는 12/25(휴장)·주말을 건너 12/28 08:00입니다.
- 표 범위: **2026년 평일 휴장 17일(거래일 244일)** + **2025-12**(거래소 연말 공지).
  독립 마캡 226세션(2026-01-02~12-03)과 양방향 차집합 0으로 교차검증됐습니다.
- **2015~2024와 2025-01~11은 표가 없습니다.** 그 구간의 빈 응답은 `FAULT`(달력 미보장)입니다
  — 추정으로 휴장일을 채우지 않습니다. 표 확장은 데이터 편집입니다(`coverage`·`holidays`에
  출처와 함께 추가). G0-L 게이트 **L1(11년분 휴장표)**이 이 지점입니다.

```python
from data.krx_calendar import default_calendar
cal = default_calendar()
cal.status("2026-10-09")                      # 'HOLIDAY'
len(cal.trading_days("2026-01-01", "2026-12-31"))   # 244
cal.classify_empty("2026-12-07", now=...)     # HOLIDAY / PENDING / FAULT
```

## 4. 데이터셋과 AF-G0에서의 용도

| 데이터셋 | KRX 서비스 | 무엇인가 | AF-G0에서 |
|---|---|---|---|
| `krx_index_series` | `idx/kospi_dd_trd`, `idx/kosdaq_dd_trd`, `idx/krx_dd_trd` | 지수 일별 OHLC·거래대금·시총 | **레짐 게이트** — 시장 국면 판정의 기준 시계열 |
| `krx_daily_quotes` | `sto/stk_bydd_trd`, `sto/ksq_bydd_trd` | 종목별 종가·등락률·거래량·거래대금·시총·상장주식수 | **유니버스·유동성** — ADV20, 시총 필터 |
| `krx_stock_master` | `sto/stk_isu_base_info`, `sto/ksq_isu_base_info` | 기준일 시점 **상장 종목 목록** + 상장일·시장구분·주식종류 | **PIT 유니버스 멤버십** — 그 날 존재했던 종목만 |

### 실측으로 확인한 사실 (2026-12-08 확인)

- 7개 서비스 모두 `basDd=YYYYMMDD` 하나로 동작하고, 응답은 `{"OutBlock_1":[...]}`입니다.
- **값은 전부 문자열**이고, 지수 통합 행처럼 일부 열이 **빈 문자열**인 행이 섞입니다
  (`코스닥 (외국주포함)`의 `CLSPRC_IDX=""`). 그래서 저장 계층은 캐스팅하지 않고
  문자열 그대로 보존합니다. ""를 `0`이나 NaN으로 바꾸면 PIT 비교에 조용히 새어 듭니다.
- **빈 배열의 뜻이 데이터셋마다 다릅니다.**
  - 시세·지수: 주말·공휴일 → 빈 배열 = **휴장**(표로 대조).
  - 종목 마스터: 공휴일에도 **직전 거래일 상장 목록**이 옵니다(2026-01-01에 958행).
    당일 장중에는 아직 게시 전이라 빈 배열입니다(2026-12-08 13시 확인).
    그래서 마스터의 빈 응답은 `KRXEmptyResponseError`(휴장 아님)로 구분하고,
    백필은 휴장일에는 마스터를 **일부러 받지 않습니다**(직전 스냅샷과 같은 중복 파티션 방지).
- **종목 마스터는 PIT 멤버십입니다**: 2026-12-07 코스피 935종목, 2015-01-02 899종목,
  2015년 스냅샷에 2015-01-02 이후 상장 종목은 **0건**. 날짜 없이 부르면 빈 배열.
- **`ISU_CD` 열 이름이 두 데이터셋에서 다릅니다**(같은 이름, 다른 코드체계).
  시세는 6자리(`060310`), 마스터는 표준코드(`KR7095570008`)이고 교집합은 0입니다.
  신원은 `시세.ISU_CD → 마스터.ISU_SRT_CD → 마스터.ISU_CD`의 **2단 조인**으로만 붙습니다
  (아래 §6).

## 5. 저장 레이아웃과 멱등성

```
<root>/krx_daily_quotes/market=KOSDAQ/key=2026-12-07/
    data.parquet
    _manifest.json
```

`_manifest.json` 예시(값은 문자열, 키·개인정보 없음):

```json
{
  "dataset": "krx_daily_quotes",
  "market": "KOSDAQ",
  "partition_key": "2026-12-07",
  "rows": 1837,
  "columns": ["BAS_DD", "ISU_CD", "..."],
  "format": "parquet",
  "sha256": "…",
  "bytes": 128934,
  "collected_at": "2026-12-08T13:05:11+09:00",
  "source": "krx:sto/ksq_bydd_trd?basDd=20261207",
  "af_schema_version": "af-data-v1"
}
```

- **멱등**: 매니페스트+데이터가 있고 **해시가 맞으면** `already_collected`로 건너뜁니다
  (`--overwrite` 예외). 해시가 틀리면 다시 받아 고칩니다.
- **무결성**: `sha256`은 파일 바이트 해시입니다. 읽을 때 대조해서 중간에 끊긴 파티션을
  조용히 쓰지 않습니다(`StoreIntegrityError`). `SnapshotStore.audit()`이 전 파티션을 검사합니다.
- **PIT 감사**: `collected_at`이 "이 값을 처음 본 시각"입니다. 나중에 KRX가 값을 고쳐도
  기존 파티션의 사실은 바뀌지 않습니다.
- **결정적**: 컬럼 순서는 `store.DATASET_COLUMNS`로 고정하고, 응답에 없는 열은 `""`로
  채웁니다. 그래서 날마다 스키마가 흔들리지 않습니다.
- **빈 파티션은 쓰지 않습니다**(`EmptyPartitionError`) — 휴장과 수집 실패를 구분하기 위해.
- Parquet을 쓰려면 `pyarrow`가 필요합니다. 없으면 자동으로 CSV(`data.csv`)로 떨어지고,
  매니페스트의 `format`이 실제 형식을 가리킵니다.

읽기 예:

```python
from data.store import SnapshotStore

store = SnapshotStore("kr-alpha-finder/data/_store")
rows = store.read("krx_daily_quotes", "KOSDAQ", "2026-12-07")
print(len(rows), rows[0]["ISU_NM"], rows[0]["TDD_CLSPRC"])   # 값은 문자열
print(store.audit(["krx_daily_quotes"]))                     # (검사 수, 실패 목록)
```

## 6. 미조인 자동 분류 (KRX ↔ OpenDART)

KRX 마스터는 **거래 증권 단위**(우선주·종류주도 한 행)이고, OpenDART `corpCode.xml`은
**법인당 보통주 1개**입니다. 그래서 미조인은 "원인 미분류"가 아니라 **설계상 유니버스 밖**이고,
경보는 **"보통주인데 미조인"만** 올립니다.

파이프라인(순서 고정): **6자리 문자열 고정**(`^[0-9A-Z]{6}$`) → **`주권 & 보통주` 1차 필터**
→ **`corpCode` exact match** → **6유형 자동 태깅**(우선주·종류주 / 리츠·선박·인프라 /
외국법인·KDR / 스팩·영숫자 / 신규상장 7영업일 시차 / ETF·ETN·신주인수권) →
**보통주 미조인만 `unmapped_unknown`**.

처리 상태는 **3값**입니다 — `RETRY`(다음 스냅샷 재시도) · `EXCLUDE`(유니버스 밖) ·
`RELINK`(이름으로 본 코드 변경 후보, `corp_code` 병기). 조인된 행은 `MAPPED`입니다.

```bash
# 오프라인 fixture로 분류표(CSV/JSON)를 낸다
python3 -m data.unmapped \
  --master data/tests/fixtures/unmapped_109/master_20261203.json \
  --corp   data/tests/fixtures/unmapped_109/corp_codes.json \
  --quotes data/tests/fixtures/unmapped_109/quotes_20261203.json \
  --as-of 2026-12-03 --out /tmp/unmapped.csv --json-out /tmp/unmapped.json

# 경보가 있으면 CI를 세운다
python3 -m data.unmapped ... --fail-on-alarm        # 종료 코드 3
```

출력:

```
⚠ 합성 fixture다 — 실제 미조인 109건 분류는 아직 미실행(집 PC 코드 목록 필요)
[분류] as_of=2026-12-03 · 마스터 149건 (미조인 109건) · **합성 fixture — 실데이터 아님**
  처리 상태: EXCLUDE 105 · MAPPED 40 · RETRY 3 · RELINK 1
  원인: PREFERRED_OR_CLASS 100 · MAPPED 40 · UNMAPPED_UNKNOWN 3 · NON_EQUITY_GROUP 2 · …
  경보(보통주 미조인): 2건 (유니버스 2,665 보통주 중 0.08%)
  2단 조인(quotes↔master): 400건 중 1건 실패 = 0.25% (문턱 0.50% 이내)
```

- **`ticker ↔ ISIN` 유효기간 매핑**: `(ticker, isin, valid_from, valid_to)`. 단축코드는
  재사용될 수 있어 날짜 구간으로 자릅니다(`ticker_isin_map`).
- **2단 조인 실패율**을 계산해 문턱(기본 0.5%)과 비교합니다(`join_quotes_to_master`).
  시세 `ISU_CD`에 표준코드가 들어오면 실패율 100%가 나옵니다 — 그게 F4였습니다.
- **실데이터 분류는 아직 미실행입니다.** 실제 미조인 109건의 코드 목록이 저장소에 없어서
  `data/tests/fixtures/unmapped_109/`의 **합성 fixture**(이름이 전부 "합성…")로만
  검증했습니다. 실데이터가 들어오면 같은 CLI에 실제 마스터 파티션을 주면 됩니다
  (코드는 fixture에 의존하지 않습니다).

## 7. 안전장치 — 한도·스로틀·재시도

| 장치 | 값 | 근거 |
|---|---|---|
| 일일 호출 카운터 | 80% 경고 · **95% 정지** | KRX 키당 10,000/일, DART 20,000/일 |
| 스로틀 | 기본 **0.65초** | DART 분당 1,000회 초과 시 IP 1시간 차단 |
| 체크포인트 | `_state/backfill_checkpoint.json` | 재개에서 **휴장 확인된 날**의 확인 호출(2회)을 아낀다 |
| 재시도 | 5xx만. **429·`020`은 재시도 금지** | 429·020은 일일 한도 초과 — 재시도는 한도만 태운다 |

- 카운터는 파일(`_state/call_counter_krx.json`)로 남겨 같은 날 두 번 세지 않고, 자정에 0으로
  돌아갑니다. 정지선에 닿으면 그날 수집을 멈추고 종료 코드 1로 끝냅니다.
- 클라이언트에 그대로 붙일 수도 있습니다: `KRXClient(throttle=Throttle(), budget=CallBudget(...))`.

## 8. OpenDART — **이 환경에서는 실호출 미검증**

샌드박스 셸은 `opendart.fss.or.kr`에 **닿지 못합니다**(연결 타임아웃). 그래서
`opendart_client.py`는 모의 응답으로만 단위 테스트했고, 실호출은 검증하지 못했습니다.
네트워크되는 곳(사용자 PC, CI 러너)에서 같은 코드가 돌아야 합니다. 닿지 못하면
`DartNetworkError`가 그 사실을 그대로 알려 줍니다.

```python
from data.opendart_client import OpenDartClient, stock_code_index

client = OpenDartClient(cache_dir="kr-alpha-finder/data/_store/_dart")
company = client.company("00126380")                 # status 000 확인 후 dict
mapping = client.corp_codes()                        # corpCode.xml(ZIP) 파싱·캐시
by_stock = stock_code_index(mapping)                 # 6자리 종목코드 → corp_code (KRX 조인)
for filing in client.iter_filings("2026-12-01", "2026-12-07", pblntf_ty="B"):
    ...
```

상태 코드 처리는 타입으로 구분합니다.

| status | 뜻 | 예외 |
|---|---|---|
| `000` | 정상 | — (dict/`DartPage` 반환) |
| `013` | 조회된 데이터 없음 | `DartNoDataError` (`company`) / **빈 `DartPage`**(`list.json`) |
| `010/011/012/901` | 키 문제 | `DartAuthError` |
| `020` 등 그 외 | 요청 제한·시스템 오류 | `DartStatusError` — **재시도하지 않는다** |

`list.json`은 `page_count`(1~100)·`page_no`로 페이지네이션하고, `iter_filings`가
`total_page`까지 넘기며 `max_pages` 상한을 둡니다. 하루 호출 한도(20,000건)를 아끼려고
`page_sleep`으로 페이지 간 대기를 넣을 수 있습니다.

## 9. 테스트

```bash
cd kr-alpha-finder
python3 -m pytest data/tests          # 157 passed
```

네트워크를 쓰지 않습니다. 픽스처는 `tests/fixtures/`에 있고, KRX 픽스처는 실제 응답을
2~3행으로 줄인 것, OpenDART 픽스처는 형태만 맞춘 **가상 회사**, 미조인 fixture는
**합성**(이름이 "합성…")입니다. 키는 전부 `TEST_KEY`입니다.

포함된 검증:

- 클라이언트: 빈 `OutBlock_1` 처리(휴장 vs 마스터 데이터 부재), 키 누락 오류, 5xx 재시도와
  지수 백오프, **429 미재시도**, 401 미재시도, JSON 파싱 오류, 승인 외 엔드포인트 거절,
  값 문자열 보존, `list.json` 페이지네이션·013, corpCode ZIP 파싱·캐시, DART `020` 미재시도.
- 캘린더: 2026년 휴장 17일·거래일 244일, 2025-12 21거래일, 마캡 226세션 교차검증,
  게시 시한(익영업일 08:00)·보류/장애 경계, 표 미보장 연도의 오류 승격, 출처 기록.
- 백필: 휴장/주말/재개/부분 재개/마스터/리포트, **1년치 1,777회**, dry-run 예상=실제,
  시계 주입(00:30~23:59 동일 결과), 12바이트 파티션 재수집, 종료 감사, 체크포인트,
  카운터 정지, 스로틀 간격.
- 저장소: 멱등성·해시 무결성·`verify=True` 조회·`audit()`·컬럼 순서·CSV 왕복·경로 이탈 거절.
- 미조인: 6자리 고정, 109건 100% 분류(원인·3값 처리 상태), 보통주 미조인만 경보,
  7영업일 경계, 코드 변경 후보(RELINK), `ticker↔ISIN` 구간, 2단 조인 실패율 0.25%/문턱.

## 10. 하지 않는 것

- 승인된 7개 서비스 외 KRX 호출 (다른 경로는 `KRXEndpointError`).
- 실주문·KIS OpenAPI 호출. `kis-*`(v3·upgrade·us-dual-mom·smallmid) 설정·`miniapp/`·`research/` 수정.
- 키·토큰·`.env`·개인정보 커밋. 스냅샷(`data/_store/`)도 커밋하지 않습니다.
- `data/status.json`·`data/handoff.md` 수정(메인 오이가 관리).
- 휴장표에 **없는 연도를 추정으로 채우기**(2015~2024는 게이트 L1에서 보류).
- 실제 미조인 109건 분류(코드 목록 미확보 — 합성 fixture로만 검증).
