# AF 데이터 수집기 (KRX Open API · OpenDART)

`KR Alpha Finder`의 **AF-G0 데이터 계층**입니다. 엔진(`../research/`)은 합성 픽스처로만
돌고 있었고, G0은 "날짜가 찍힌 실제 시장 데이터"가 없어 막혀 있었습니다. 이 패키지가
그 원본을 받아 **날짜·시장별 파티션**으로 쌓습니다.

| 항목 | 값 |
|---|---|
| 원천 | KRX Open API(승인 7개 서비스), OpenDART |
| 저장 형식 | Parquet(pyarrow 있을 때) · CSV 대체 가능 |
| 파티션 | `<dataset>/market=<시장>/key=<YYYY-MM-DD>/` |
| 테스트 | `python3 -m pytest data/tests` → **66 passed** (네트워크 없이) |
| 실호출 검증 | KRX 2026-12-03~07, 2026-01-01~02 백필 성공 / OpenDART는 **미검증**(아래 참고) |

```
data/
├── krx_client.py       승인 7개 서비스 얇은 클라이언트 (키·날짜·빈 응답·재시도)
├── opendart_client.py  corpCode.xml(ZIP) · company.json · list.json(페이지네이션)
├── store.py            결정적 파티션 저장소 (매니페스트·멱등·무결성)
├── backfill.py         재개 가능한 날짜 범위 백필 CLI
├── _http.py            stdlib GET + 지수 백오프 재시도 (공용)
└── tests/              픽스처 기반 66건
```

## 1. 키 설정 — 리포지토리에 절대 넣지 않는다

두 키 모두 **환경변수로만** 읽습니다. 코드·픽스처·매니페스트 어디에도 값이 남지 않고,
`repr()`에도 마스킹됩니다.

```bash
# 이미 만들어 둔 비밀 파일(리포지토리 밖)
set -a; . /workspace/.secrets/krx.env;      set +a   # KRX_AUTH_KEY
set -a; . /workspace/.secrets/opendart.env; set +a   # OPENDART_API_KEY

# 또는 직접
export KRX_AUTH_KEY='...'
export OPENDART_API_KEY='...'
```

키가 없으면 **요청을 보내기 전에** `KRXAuthError` / `DartAuthError`로 멈춥니다.
키 없는 401을 호출 한도로 태우지 않기 위해서입니다.

## 2. 백필 실행

```bash
cd kr-alpha-finder

# 계획만 확인 (호출 0회)
python3 -m data.backfill --from 2026-12-01 --to 2026-12-07 --dry-run

# 실제 수집 — 시세·지수·종목 마스터 전부
python3 -m data.backfill --from 2026-12-01 --to 2026-12-07

# 시세·지수만 (마스터 2×250콜을 아끼고 싶을 때)
python3 -m data.backfill --from 2025-01-01 --to 2026-12-07 --datasets krx_daily_quotes,krx_index_series

# 저장 위치·형식 지정
python3 -m data.backfill --from 2026-12-01 --to 2026-12-07 --root /data/af-store --format parquet
```

출력은 하루 한 줄입니다.

```
2026-12-07 (월) 저장 7개 파티션/5,678행
기간 2026-12-03 ~ 2026-12-07: 거래일 3일 · 휴장 0일 · 저장 21개 파티션/17,034행 · 오류 0건 · HTTP 21회
```

- **재개 가능**: 파티션마다 매니페스트가 있어, 같은 명령을 다시 돌리면 이미 받은 날짜는
  HTTP 호출 없이 `건너뜀`으로 넘어갑니다. 중간에 죽어도 다음 실행이 이어받습니다.
- **멈추지 않음**: 한 엔드포인트가 실패해도 그 날 나머지는 계속 받고, 오류는 날짜별로
  모아 마지막에 `오류 N건`으로 보고합니다(`--fail-fast`로 즉시 중단 가능).
- **주말은 호출하지 않음**(로컬 판정), **공휴일은 호출해서 빈 응답으로 확인**합니다.
- 종료 코드: `0` 정상, `1` 수집 오류 있음, `2` 설정 오류(키·인자).

## 3. 데이터셋과 AF-G0에서의 용도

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
  - 시세·지수: 주말·공휴일 → 빈 배열 = **휴장**(정상).
  - 종목 마스터: 공휴일에도 **직전 거래일 상장 목록**이 옵니다(2026-01-01에 958행).
    당일 장중에는 아직 게시 전이라 빈 배열입니다(2026-12-08 13시 확인).
    그래서 마스터의 빈 응답은 `KRXEmptyResponseError`(휴장 아님)로 구분하고,
    백필은 휴장일에는 마스터를 **일부러 받지 않습니다**(직전 스냅샷과 같은 중복 파티션 방지).
- **종목 마스터는 PIT 멤버십입니다**: 2026-12-07 코스피 935종목, 2015-01-02 899종목,
  2015년 스냅샷에 2015-01-02 이후 상장 종목은 **0건**. 날짜 없이 부르면 빈 배열.
- **당일 데이터는 장 마감 후 게시**됩니다. 18:00 이전에 오늘 날짜를 돌리면
  `당일 — 장 마감 후 게시, 수집 보류`로 표시하고 저장하지 않습니다(휴장으로 오인 금지).

## 4. 저장 레이아웃과 멱등성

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

- **멱등**: 매니페스트+데이터가 있으면 `already_collected`로 건너뜁니다(`--overwrite` 예외).
- **무결성**: `sha256`은 파일 바이트 해시입니다. 읽을 때 대조해서 중간에 끊긴 파티션을
  조용히 쓰지 않습니다(`StoreIntegrityError`).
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
```

## 5. OpenDART — **이 환경에서는 실호출 미검증**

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
| `020` 등 그 외 | 요청 제한·시스템 오류 | `DartStatusError` |

`list.json`은 `page_count`(1~100)·`page_no`로 페이지네이션하고, `iter_filings`가
`total_page`까지 넘기며 `max_pages` 상한을 둡니다. 하루 호출 한도(20,000건)를 아끼려고
`page_sleep`으로 페이지 간 대기를 넣을 수 있습니다.

## 6. 테스트

```bash
cd kr-alpha-finder
python3 -m pytest data/tests          # 66 passed
```

네트워크를 쓰지 않습니다. 픽스처는 `tests/fixtures/`에 있고, KRX 픽스처는 실제 응답을
2~3행으로 줄인 것, OpenDART 픽스처는 형태만 맞춘 **가상 회사**입니다. 키는 전부
`TEST_KEY`입니다.

포함된 검증: 빈 `OutBlock_1` 처리(휴장 vs 마스터 데이터 부재), 키 누락 오류, 5xx/429
재시도와 지수 백오프, 401 미재시도, JSON 파싱 오류, 승인 외 엔드포인트 거절, 값 문자열
보존, `list.json` 페이지네이션·013, corpCode ZIP 파싱·캐시, 네트워크 실패 타입,
저장 멱등성·해시 무결성·컬럼 순서·CSV 왕복·경로 이탈 거절, 백필 휴장/주말/재개/부분
재개/마스터/리포트.

## 7. 하지 않는 것

- 승인된 7개 서비스 외 KRX 호출 (다른 경로는 `KRXEndpointError`).
- 실주문·KIS OpenAPI 호출. `kis-*`·`miniapp/`·`research/` 수정.
- 키·토큰·`.env`·개인정보 커밋. 스냅샷(`data/_store/`)도 커밋하지 않습니다.
- `data/status.json`·`data/handoff.md` 수정(메인 오이가 관리).
