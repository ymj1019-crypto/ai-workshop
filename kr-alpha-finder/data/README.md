# AF 데이터 수집기 (KRX Open API · OpenDART)

`KR Alpha Finder`의 **AF-G0 데이터 계층**입니다. 엔진(`../research/`)은 합성 픽스처로만
돌고 있었고, G0은 "날짜가 찍힌 실제 시장 데이터"가 없어 막혀 있었습니다. 이 패키지가
그 원본을 받아 **날짜·시장별 파티션**으로 쌓습니다.

| 항목 | 값 |
|---|---|
| 원천 | KRX Open API(승인 7개 서비스), OpenDART |
| 저장 형식 | Parquet(pyarrow 있을 때) · CSV 대체 가능 |
| 파티션 | `<dataset>/market=<시장>/key=<YYYY-MM-DD>/` |
| 테스트 | `python3 -m pytest tests` → **550 passed** (네트워크 없이) |
| 실호출 검증 | KRX 2026-12-03~07, 2026-01-01~02 백필 성공 / OpenDART는 **미검증**(아래 참고) |
| 미조인 분류 | **합성 fixture로만 검증** — 실제 109건 분류는 **아직 미실행** |
| DART 원장·fact·재무 | 코드·픽스처 테스트만 — **실데이터 파싱 미실행** |
| TTM 불일치 감사 | 코드·픽스처 테스트만 — **집 PC 실데이터 실행은 미실행**(126건 전수 분류·판정은 첫 실행이 정한다) |
| 상폐 6창 | 적재 코드·커버리지 계산만 — **수동 파일 미투입(실호출 0회)** |

```
data/
├── krx_client.py        승인 7개 서비스 얇은 클라이언트 (키·날짜·빈 응답·재시도)
├── opendart_client.py   corpCode.xml · company · list(3개월 자동 분할) · document.xml · fnltt*
├── krx_calendar.py      휴장표 코드 자산 + 빈 응답 3분기(휴장/보류/장애) 판정
├── krx_calendar_data.json  검증된 휴장일 표(2026년 17일 · 2025-12) — 출처 병기
├── safety.py            일일 호출 카운터(80%/95%) · 체크포인트 · 스로틀 · 재시도 금지
├── store.py             결정적 파티션 저장소 (매니페스트·멱등·해시 무결성)
├── backfill.py          재개 가능한 날짜 범위 백필 CLI (+ dry-run 비용 계획)
├── unmapped.py          KRX↔OpenDART 미조인 자동 분류 + ticker↔ISIN + 2단 조인
├── dart_ledger.py       dart_corp_map · dart_filing — 접수일 2값·asof·정정 8값·available_at 3단·PIT 판
├── dart_facts.py        document.xml → dart_filing_fact (fact_type 12값·표 파싱)
├── dart_fin.py          dart_fin_q1/h1/q3/annual — 결산월·TTM·TTM_MISMATCH
├── ttm_diagnose.py      TTM 불일치 원인 분해 CLI(저장된 분기 재무만 읽기·HTTP 0회)
├── b2.py                c_ratio·c_size·shareholder_return·new_business 원값 + 도입 게이트
├── sector_pit.py        사업보고서 PIT 업종 태그 + sector_map_v1 + KSIC_MAJOR 대체
├── delisted.py          상폐 2년 6창 — 목록·시세·state·커버리지·batch_journal
├── backfill_dart.py     DART 백필 CLI (단계별 재개·dry-run)
├── backfill_delisted.py 수동 폐지 파일 적재 CLI (거래소 호출 0회)
├── g0_report.py         G0 2단계 판정 리포트 — 미실행은 숫자 없이 표기
├── _http.py             stdlib GET + 지수 백오프 재시도 (공용)
└── tests/               픽스처 기반 393건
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

## 8-B. DART 원장·fact·재무 (AF-G0 2순위)

```bash
# 계획만 — 호출 0회, 키도 필요 없다 (실측 전 값은 [미측정]으로 남는다)
python3 -m data.backfill_dart --stage all --from 2015-01-01 --to 2026-12-07 --dry-run

# 매핑 1회 → 공시 원장 → 정량 fact → 분기 재무
python3 -m data.backfill_dart --stage corp_map
python3 -m data.backfill_dart --stage filing --from 2015-01-01 --to 2026-12-07
python3 -m data.backfill_dart --stage facts  --from 2025-01-01 --to 2025-12-31
python3 -m data.backfill_dart --stage fin    --years 2015-2026

# 시장별 법인 목록을 사람이 고정(마스터 조인 생략)
# {"KOSPI": ["00000001", ...], "KOSDAQ": ["00000002", ...]}
python3 -m data.backfill_dart --stage filing --from 2025-01-01 --to 2025-12-31 \
  --corp-codes-json corp_codes.json
```

**시장별 법인 목록은 저장소에서 만듭니다.** `corpCode.xml`(`dart_corp_map`)에는 시장
구분이 없어서, `krx_stock_master`(요청 기간 파티션의 `ISU_SRT_CD` 합집합)와 `stock_code`를
조인해 KOSPI/KOSDAQ 목록을 만듭니다(`build_corp_universe`, 호출 0회). 목록을 만들 수
없으면(스냅샷·마스터 없음·손상, 또는 한 시장이 빔) **공시 수집 전에 종료 코드 2로
멈춥니다** — 빈 목록으로 0건 수집을 하지 않습니다. 상장인데 요청 시장 마스터에 없는
법인(코넥스·폐지 등)은 버리지 않고 `미분류`로 보고합니다.

**재개 판정은 저장물이 근거입니다.** 법인·묶음 단위 체크포인트는 호출을 아끼는 *힌트*이고,
범위를 건너뛰려면 ⑴ 범위 안 파티션이 전부 매니페스트 해시 검증을 통과하고 ⑵ 체크포인트
영수증(`meta.filing_receipts`)의 법인 목록 지문이 현재 목록과 같아야 합니다. 손상
파티션이 있거나 저장물이 사라졌으면 표시를 버리고 다시 받습니다. 부분 실패·예산 정지·
`--max-units` 중단은 완료로 승격하지 않고, 하루 파티션은 기존 행과 병합해 다시 씁니다
(행 유실 금지). fact 단계도 원문 일부만 받은 날은 파티션을 만들지 않습니다.

**예상 호출 수는 두 원천이 다릅니다(모순 아님).** 1년치 백필 보고서의 **1,777회**는 KRX
일별 시세 모델(거래일 249×7 + 휴장 17×2)이고, DART 계획은 **법인×유형**으로 셉니다.
`plan_dart_backfill(stage="all", years=3년)` = corp_map 1 + filing 2,772사×4유형×2페이지
= 22,176 + fin (10+19)묶음×4보고서×3년 = 348 → **22,525회**입니다(공시 원문
`document.xml` 조회는 [미측정]이라 빠져 있음).

### 8-B.1 공시 접수일 규칙 — 둘 다 보존 · as-of는 늦은 날 · 판정 불가만 중단

OpenDART는 접수번호(`rcept_no`)와 접수일자(`rcept_dt`)를 **별도 필드**로 줍니다. 2026-12-09
실측에서 이 둘이 **하루 다른 공시 1건** 때문에 공시 배치가 6회째에 멈췄습니다(저장 0행).
날짜를 임의로 바꾸면 백테스트가 공시를 실제보다 **일찍 본 것**으로 계산되므로, 규칙을
다음과 같이 고정했습니다.

| 규칙 | 구현 |
|---|---|
| 둘 다 보존 | `rcept_dt`=응답 접수일자, `rcept_no_dt`=접수번호 앞 8자리. 어느 쪽도 덮지 않는다 |
| as-of는 더 늦은 날 | `asof_dt = max(rcept_no_dt, rcept_dt)` 별도 열. `published_at`·`available_at`이 이 값을 쓴다(이른 시점 금지) |
| 불일치는 태깅만 | `date_status=DATE_MISMATCH`·`date_diff_days`, 파티션 매니페스트 `extra.rcept_date_mismatch`·`rcept_date_max_diff_days`, 배치 메타 `meta.filing_date_quality`. **행을 버리지 않는다** |
| 판정 불가만 중단 | 접수일자가 없거나 형식이 깨지면 `dart_filing_unresolved`로 분리 보관(원 응답 그대로) + 범위 영수증 미기록 + 종료 코드 1 |
| 중복 응답 1행 | 최신 응답 값 + `response_count`, `pblntf_ty_q` 연결. 값이 다르면 `MERGE_CONFLICT:<필드>` 노트 |
| 게이트 | `g0_report --filing-store <root>`가 불일치 건수·비율·최대 일수·미해소 건수를 내고, 미해소>0이면 판정문에 드러낸다 |

`dart_filing` 파티션 키는 **응답 접수일자**이고, 시점 판단은 파티션 키가 아니라 행의
`asof_dt`가 합니다. 이 패치 전 파티션(`asof_dt` 열 없음)은 읽을 때 두 값에서 다시 계산합니다.

```bash
# 배치 후 접수일 품질을 게이트 형식으로 확인
python3 -m data.g0_report --filing-store data/_store --out -

# 판정 불가로 멈춘 경우 — 원 응답을 그대로 보관한 분리 보관소를 본다
ls data/_store/dart_filing_unresolved/market=KOSPI/
```

재개는 그대로 `--stage filing`을 다시 돌리면 됩니다(파티션 0·완료 표시 0이면 그대로 이어짐).
실데이터의 **실제 불일치율은 [미측정]**입니다 — 첫 배치가 그 값을 정합니다.

| 모듈 | 무엇을 고정하나 |
|---|---|
| `dart_ledger.py` | `rcept_no` 앞 8자리 접수일 + 응답 `rcept_dt`를 **둘 다 보존**, `asof_dt`(둘 중 늦은 날) 별도 열, `DATE_MISMATCH` 태깅·`UNRESOLVED_DATE` 분리, `available_at` **3단**(정밀 / 18:00 / **as-of+1일 00:00 기본**), 정정 **8값 enum**(원공시+6분류+철회), `rm_ascollected`, `parent_rcept_no` 연결, 같은 접수번호 1행(`I+B`)·`response_count` |
| `dart_facts.py` | `fact_type` **11행(값 12개)**, 표 파싱(`locator`·`parse_confidence`), `fact_status` 4값(UNPARSED도 저장), `NA:NO_NOBODY`(0) vs `NA:PENDING`(None), `BUYBACK` 중복 집계 금지, 계약 해지 차감(음수 유지), 소액 필터 5% |
| `dart_fin.py` | 데이터셋 4종 · key=결산일, `acc_mt` 결산월, 누적→단일분기, `TTM_MISMATCH`(0.5%), `CFS` 우선·`OFS` 대체 플래그, `rcept_no` 없으면 `RCEPT_NO_MISSING` |
| `b2.py` | `c_ratio`·`c_size`·`shareholder_return`·`new_business` **원값**, 적용 가능 3상태, **도입 최소선 19/25=76%** 게이트 |
| `sector_pit.py` | `valid_from`=접수일+1일, `valid_to`=다음 태그−1일(폐지는 폐지일), `SECTOR_STALE_RATIO`, `sector_map_v1`(사람이 고정), 실패 시 `SECTOR_BASIS=KSIC_MAJOR` |
| `backfill_delisted.py` | 2년 창 6개, 수동 CSV 적재, `state`(NORMAL/CLEANUP/HALT), `coverage_AF`(분모 317·게이트 0.80), `batch_journal.jsonl` + 원본 sha256 |
| `g0_report.py` | 측정 기록만 리포트로 — `MEASURED`는 값·출처 필수, `NOT_RUN`/`NO_DATA`는 **값을 가질 수 없다** |

**정정 8값의 값 처리는 표로 고정됩니다.** 기재정정만 정정 접수일부터 새 값이고,
첨부정정·첨부추가는 값이 바뀌지 않으며, 정정명령부과·정정제출요구는 값 대체가 아니라
신뢰도 하향, 철회는 철회 접수일부터 원공시 무효입니다. 정정 전 판은 지우지 않습니다
(`data.dart_ledger.effective_facts`).

**`b2`를 켜는 실행은 새 원장입니다.** `research/`의 `af-v3`(배점 35/29/18/12/6,
재정규화 없음)이고 `af-v2`와 순위를 비교하지 않습니다. 계약만(12/25)에서 켜면 전 종목이
`SCORE_INCOMPLETE:b2`로 순위에서 빠지는 현상을 테스트가 재현합니다.

### 8-B.2 TTM 불일치 감사 — `ttm_diagnose`

`TTM_MISMATCH`(0.5%)는 "원장이 틀렸다"는 판정이 아니라 "저장된 네 분기로 만든 TTM이
연간과 0.5% 넘게 다르다"는 신호입니다. 이 도구는 **저장된 파티션만 읽어**(HTTP 0회,
쓰기 없음) 126건을 전수 분류하고, 고친 코드 기준으로 다시 재서 판정합니다.
근거: 무극이 설계 `18ee504` · 조이 레드팀 `7e8c197`.

```bash
cd kr-alpha-finder
# 3종 산출물(마크다운·JSON·케이스 CSV)
python3 -m data.ttm_diagnose --root data/_store --years 2024,2025 --out-dir /tmp/ttm-audit
# 점점 하네스의 (법인, 연도) 비율을 주면 S0(측정 절차 불일치)까지 대조한다
python3 -m data.ttm_diagnose --root data/_store --harness-csv harness_126.csv --out-dir /tmp/ttm-audit
```

- **두 측정을 나란히** 냅니다: `legacy`(고치기 전 `single()` 재현 — PR #12의 126건)와
  `fixed`(고친 코드). 판정은 `fixed` 기준이고, 126건의 원인 귀속은 `legacy` 기준입니다.
- **판정식은 무극이 §4.3 그대로**입니다. 결함 클래스(`S0`·`P1`·`P3`·`P4`)가 1건이라도
  있으면 비율과 무관하게 FAIL, 미측정 항목이 남으면 HOLD입니다.
- **분류 순서도 §3.2 그대로** — `S0` → `P1` → `P3` → `R2` → `R1` → `U` (배타).
  불일치로 안 잡히는 `P2`·`P5`·`R3`는 별도 지표로 셉니다.
- 출력은 마크다운 + JSON + **케이스 CSV**(무극이 고정 열 + 감사용 추가 열). 같은 입력이면
  같은 바이트입니다(`--as-of` 고정).
- 종료 코드: `0` 정상, `2` 저장 루트 없음·`dart_fin` 파티션 0개·인자 오류·하네스 CSV 없음.

| 코드 | 무엇을 근거로 잡나 | 값 처리 제안 |
|---|---|---|
| `S0` | 하네스가 잡았는데 정본(옛 셀렉터 재현)으로 재현되지 않음 — 측정 절차 차이 | 변경 없음(재측정) |
| `P1` | 연간 행에 누적이 있어 옛 코드가 **연간 금액을 4분기로** 셈(`Σ ≈ 연간+Q1+Q2+Q3`) | 연간 누적 사용 |
| `P3` | 4분기 `unit_mult` 2종 이상, 또는 비율 > 100%에 자릿수 10³배 이상 차이 | `NA:NO_REV` |
| `R2` | `0 < \|차이\| ≤ 4u` (u = 표시단위) — 반올림 | 그대로 |
| `R1` | 전기 비교치(`frmtrm_amount`)가 전년 저장값과 다르거나 같은 보고서 접수번호가 둘 이상 — 판본 혼재 | 판본 재구성 |
| `U` | 위 어디에도 없음 — 원문(주석·정정공시) 대조 후보 | 격리 |
| `P2` | 4분기 매출 계정(`rev_key`)이 서로 다르거나, 필터 없이 고른 행이 매출이 아님 | `NA:NO_REV` |
| `P5` | 분기 간격이 3개월이 아니거나 기대 결산일과 다름 | `NA:NO_REV` |
| `R3` | 한 판(CFS/OFS)으로는 4분기가 안 되고 두 판을 섞어야 채워짐 | `NO_TTM` 유지 |
| `P4` | 괄호·`△` 부호 — **원문 문자열이 저장돼 있지 않아 과거 행에서는 검출 불가**(파서는 수정) | — |

`data/reports/`에 새 리포트 파일을 만들지 않습니다(무극이 §3.2) — 산출물은 `--out-dir` 로
준 곳에만 씁니다.

## 8-C. 이 구현이 **하지 않은 것** (실데이터 미검증)

| 항목 | 상태 |
|---|---|
| OpenDART 실호출 | **0회** — 이 환경은 `opendart.fss.or.kr`에 닿지 못한다. 전부 픽스처 테스트 |
| 실데이터 접수일 불일치율 | **미측정** — 규칙·집계는 구현, 실제 비율·최대 일수는 첫 배치가 정한다 |
| 실데이터 공시 원문 파싱 성공률 | **미실행** — 표 구조 편차는 첫 배치에서 측정 |
| `fnlttMultiAcnt`의 폐지 종목 포함 여부 | **미확인**(선행 실측은 PS일렉트로닉스 1건만) |
| 상폐 6창 수동 파일 | **미투입** — `coverage_AF`는 저장소에 적재된 데이터로만 계산 |
| `coverage_AF` 값 자체 | **미측정** — 317 코드 목록과 거래일 목록이 있어야 계산된다 |
| KRX / OpenDART 실호출 | **0회** (이 작업의 안전선) |
| `b2` 첫 배치 파싱 성공률·TTM 불일치율 | **미측정** — `g0_report`가 `미실행`으로 표기 |
| TTM 불일치 감사(126건·판정) | **미실행** — 코드·픽스처 테스트만. 집 PC의 `data/_store`로 돌려 2024년 66·2025년 60과 대조해야 하고, `S0`는 점점 하네스 CSV가 있어야 측정된다(그전까지 판정은 HOLD) |

거래일 목록이 없는 연도(2015~2024)는 커버리지를 계산하지 않고 **"미실행"으로 출력**합니다 —
없는 거래일 표를 추정으로 만들지 않습니다.

## 9. 테스트

```bash
cd kr-alpha-finder
python3 -m pytest data/tests          # 442 passed
python3 -m pytest research/tests      # 154 passed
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
- DART 원장: `rcept_no` 접수일, `available_at` 3단, 정정 8값(접두어 6종+철회), 중복 접수번호
  병합, 원공시 연결·고아 표시, **정정 전/후 값의 시점 분리**, 철회 후 창 제외.
- 접수일: 두 날짜 보존, as-of가 이른 쪽을 쓰지 않음(양방향), 형식 깨짐 판정 불가, 불일치 행
  미삭제, 파티션·배치 메타 건수, **백테스트 시점에 미래참조 없음**, 판정 불가 분리 보관·배치
  미완료, 중복 응답 1행·응답 수, 게이트 지표 4종.
- 재무: 결산월 6월의 분기 말일, 금액 단위(백억·백만원), `rcept_no` 없음/파생, TTM 4분기 합·
  `TTM_MISMATCH` 0.5%, 결산일 중복 판 우선순위, `CFS`→`OFS` 대체.
- fact: 제목 12종 매핑, 계약 금액·기간·관계, 금액 유보(UNDISCLOSED), 표 없음(UNPARSED 저장),
  배당 DPS, 자기주식 결정/결과 중복 금지, 부문 매출 표, 계약 합계 음수 유지·소액 필터·시총 대체.
- b2: 도입 최소선(48% 차단·76% 허용), 70% 성립 규칙(`PENDING` vs `NO_NOBODY`), 주주환원
  0.6/0.4, 신규사업 L0/L1/L2 식, 금융·지주 적용 불가.
- sector_pit: 접수일 당일은 옛 태그, 유효구간 연결·폐지 절단, 1년 초과 STALE,
  `KSIC_MAJOR` 대체, 매핑표 최장 접두어 일치·미매핑 거절.
- 상폐: 6창, 수동 CSV 별칭·창 밖 거절, sha256, 커버리지 3조건(파편·꼬리·존재율), 254/317,
  CLEANUP/HALT, 폐지일 이후 행 없음, 수정주가 역산, 정리매매 손실 `데이터 없음`.
- CLI: 계획=실행 함수, dry-run 호출 0회, 재실행 HTTP 0회(체크포인트), 12바이트 파티션 복구,
  빈 응답은 파티션 미생성, 원장 재현.
- g0_report: `MEASURED` 값·출처 필수, `NOT_RUN`에 숫자 금지, #5는 측정≥0.80일 때만 닫힘,
  #1·#6이 남아 G0는 미통과.

## 10. 하지 않는 것

- 승인된 7개 서비스 외 KRX 호출 (다른 경로는 `KRXEndpointError`).
- 실주문·KIS OpenAPI 호출. `kis-*`(v3·upgrade·us-dual-mom·smallmid) 설정·`miniapp/`·`research/` 수정.
- 키·토큰·`.env`·개인정보 커밋. 스냅샷(`data/_store/`)도 커밋하지 않습니다.
- `data/status.json`·`data/handoff.md` 수정(메인 오이가 관리).
- 휴장표에 **없는 연도를 추정으로 채우기**(2015~2024는 게이트 L1에서 보류).
- 실제 미조인 109건 분류(코드 목록 미확보 — 합성 fixture로만 검증).
- OpenDART·KRX 실호출(이 작업은 **0회**). 실데이터 공시 파싱·상폐 6창 적재는 미실행.
- 거래소 화면 자동 수집(폐지 시세·목록은 **사람이 내려받은 파일만**) — 약관.
- `last_reprt_at=Y`(정정 전 원공시가 사라져 과거를 재현할 수 없다).
- 없는 값을 0으로 채우기(금액 미공개·수정주가 없음·커버리지 파편).
