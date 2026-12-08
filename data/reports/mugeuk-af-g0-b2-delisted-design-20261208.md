# KR Alpha Finder — AF-G0 후속 설계: `b2` 공시·재무 정량 파서 · 상장폐지 2년 배치 · 사업보고서 PIT 업종 태그

> 작성: **무극이(mugeuk)** · 2026-12-08(화) KST · **공개 문서**
> 지위: **설계 · 사전 등록(pre-registration)**. 매매 코드·운영 코드·설정·주문 경로를 바꾸지 않는다. 매매 권유가 아니고 어떤 수익도 보장하지 않는다.
> 대응: 사용자 확정 **결정 ⑤(폐지종목 수동 2년 단위 배치)·⑥(PIT 업종 태그 연 1회 갱신 조건부 통과)** [공표: `alpha-finder-integrated-research.md` §3] · 지령 [`taboi-20261208-mugeuk-af-patch`](../directives/taboi-20261208-mugeuk-af-patch.md)의 **남은 후속 4건** 중 3건(`b2` 파이프라인 · 폐지종목 · `b3_alt` 제외)과 **G0 요구표 #4·#5** [공표: `mugeuk-alpha-finder-quant-design.md` §9·§12]
> 선행(확인한 커밋): 백필 보고서 `34c713f`·완료 표시 `1c9ae5b` · 설계 문서(`af-v2`) `cef3cddc` · 엔진 설계 `c6d7ba1`(PR #4 merge `c307704`) · 통합 판정 `7c7ef10` · 이조이 조사 `2e2ac00` · 데이터 경로 조사 `5dc2ddd` · 패치 지령 `8350fa5`
> 실행자: **점점(GPT닷)·탭오이** — 이 문서의 표·스키마·수식·의사결정 규칙만으로 수집기와 파서를 만들 수 있는 수준으로 적었다. **여기 적힌 값을 실행 중에 고르지 않는다.**

> **공개 저장소 보안 고지**
> 실명·연락처·계좌번호·API 키·보유 종목·개인 계좌 금액은 이 문서에 없다. 금액 표기는 ① 시장 공개 데이터 임계값(시가총액·거래대금·자기자본 대비 비율), ② 비율·배수, ③ 호출 수·행 수뿐이다.
> 실주문·모의주문·KIS 실호출 없음. `kis-*`·`miniapp/`·12/7 국장 섀도 설정·`data/status.json`·기존 `kr-alpha-finder/` 운영·엔진 코드는 **무변경**이다. 이 문서는 리포트 1건이며, 코드 변경은 탭오이 몫이다.

### 수치 태그 (이 문서 전체)

| 태그 | 뜻 |
|---|---|
| **[공표]** | 선행 문서·코드에 이미 있는 값(출처 병기) |
| **[설계]** | 실행 전에 정한 규칙·값. 측정값이 아니라 연구 가설 |
| **[산술]** | 이 문서에서 공표 수치로 직접 계산(계산식 병기) |
| **[미측정]** | 아무도 아직 재지 않음. **숫자를 붙이지 않는다** |
| **[미확인]** | 확인 절차가 남아 있음 |
| **[미착수]** | 원천은 있으나 수집·정규화를 아직 하지 않음 |

---

## 0. 한 화면 결론

1. **이 문서가 고정하는 것 — 3건.** ⑴ `b2`(수주·공시·사업 변화, 배점 **29**)의 **입력 스키마 4층**(공시 원장 → 정량 fact → 분기 재무 → corp_code 매핑), **산출 수식 4개**(`c_ratio`·`c_size`·`shareholder_return`·`new_business`), **PIT·정정 규칙**, **경계 사례 12행**. ⑵ **상장폐지 종목 2년 단위 수동 배치**(현 커버리지 **8/317 = 2.5%** → 목표 **≥ 80% = 254종목**)의 배치표·재개 규칙·커버리지 측정식. ⑶ **사업보고서 기반 PIT 업종 태그**(연 1회 갱신)의 추출·매핑·유효기간·결측 표기.
2. **`b2`는 "파서가 있으면 바로 켠다"가 아니다.** 블록 내부 배점의 **70% 이상**이 유니버스 전반에서 산출 가능해야 켠다 — 내부 배점 합이 25이므로 문턱은 **17.5**, 실제 조합은 **`c_ratio` 8 + `c_size` 4 + `shareholder_return` 7 = 19 (76%)** [산술]. 계약 파서만 끝난 상태(12/25 = 48%)에서 켜면 블록 성립 규칙(적용 가능 70% · 원 설계 §2.5) 때문에 **전 종목이 `SCORE_INCOMPLETE:b2`로 순위에서 사라진다**. 그래서 **켜는 순간까지는 `b2`를 원천 부재 블록으로 선언하고 `WEIGHT_RENORM` 실행을 유지**한다.
3. **`b2`가 붙는 실행은 새 원장이다.** `RULE_VERSION = "af-v3"`, 배점은 등록값 `35/29/18/12/6`(합 100)으로 복귀, `WEIGHT_RENORM:b2` 제거. 이전 `af-v2` 재산정 가중(`.49296/.25352/.16901/.08451`) 실행과 **순위를 비교하지 않는다**(§6.4). `af-quant-v2`는 **수급 도입 전용 이름**이라 쓰지 않는다(§6.1과 충돌 방지).
4. **폐지 종목은 자동 API가 없다.** KRX Open API 31개 서비스에 폐지종목 서비스가 없고 [공표: 이조이 §D.5], 정보데이터시스템 화면은 2025-12-27 회원제 + 약관상 자동 수집 금지다 [공표: 이조이 §A.2 ②]. 따라서 **결정 ⑤대로 2년 단위 수동 배치 6창**(2015~2026)으로 받고, 받은 파일을 **`krx_delisted_quotes` 데이터셋**(`krx_daily_quotes`와 같은 컬럼·같은 파티션 규칙)으로 적재한다. 커버리지 분모는 **317**(AF 대상)로 고정하고 4,254행 사내 목록은 **교차검증용**으로만 쓴다(§4.6).
5. **PIT 업종 태그는 "연 1회 + 변경 공시일"로 열화를 명시**한다. 태그의 `valid_from`은 **사업보고서 접수일 다음 00:00 KST**(보수), `valid_to`는 다음 태그−1일. KRX 업종 대분류 목록을 확보하지 못하면 **KSIC 10차 대분류로 중립화 단위를 대체**하고 결과에 `SECTOR_BASIS=KSIC_MAJOR`를 붙인다 — 추정으로 KRX 코드를 지어내지 않는다.
6. **G0는 여전히 미통과다.** 이 3건이 끝나면 #5(폐지 커버리지)가 닫히고 #4(업종)가 "조건부 통과 유지"로 남으며, #1(2021-03 이전 일봉)·#6(관리 이력)·#13(산업 노출도)이 남는다. 이 문서로 나오는 모든 순위는 **`PROVISIONAL`** 이다.

---

## 1. 전제 — 지금 상태를 코드·문서로 확인한 것

### 1.1 확인한 사실 (이 설계의 뼈대)

| # | 항목 | 확인값 | 근거 |
|---|---|---|---|
| 1 | SnapshotStore 파티션 | `<root>/<dataset>/market=<MKT>/key=<YYYY-MM-DD>/{data.parquet 또는 data.csv, _manifest.json}` · `dataset`은 `^[a-z][a-z0-9_]{2,40}$` · `market`은 `^[A-Z]{2,8}$` · `key`는 날짜 | `data/store.py` [코드] |
| 2 | 매니페스트 | `dataset·market·partition_key·rows·columns·format·sha256·bytes·collected_at·source·af_schema_version(=af-data-v1)` + 선택 `extra` | `data/store.py` `Manifest` [코드] |
| 3 | 저장 규칙 3개 | ⑴ **빈 파티션은 쓰지 않는다**(`EmptyPartitionError` — 휴장과 실패를 구분) ⑵ 같은 파티션은 `already_collected`로 건너뛴다(멱등) ⑶ 값은 **문자열 그대로**(캐스팅은 분석 계층) | `data/store.py`·`data/README.md` §4 [코드] |
| 4 | 기존 데이터셋 3종 | `krx_daily_quotes`(15열) · `krx_index_series`(12열) · `krx_stock_master`(12열), 열 순서는 `DATASET_COLUMNS`로 고정 | `data/store.py` [코드] |
| 5 | KRX 코드 형태 | 일별시세 `ISU_CD` = **6자리**(`060310`), 종목 마스터 `ISU_CD` = **ISIN 12자리**(`KR7095570008`)·`ISU_SRT_CD` = 6자리 | 픽스처 `krx_quotes_kosdaq_20261207.json`·`krx_master_kospi.json` [코드] |
| 6 | `SECT_TP_NM`의 뜻 | 일별시세의 값은 `벤처기업부`·`중견기업부`·`우량기업부` = **시장 소속부**이지 산업 업종이 아니다 | 픽스처 + 이조이 §A.2 ② [공표] |
| 7 | OpenDART 목록 행 필드 | `corp_cls·corp_name·corp_code·stock_code·report_nm·rcept_no·flr_nm·rcept_dt·rm` — **공시유형 필드는 행에 없다**(질의 파라미터로만 준다) | 픽스처 `opendart_list_page1.json` [코드] |
| 8 | `rm`·접두어 | `rm`은 조회 시점 상태(정정·철회), 접두어 `[기재정정]`·`[첨부정정]` 등은 `report_nm`에 남는다 | 이조이 §B.0·§B.4 [공표] |
| 9 | OpenDART 한도 | 일 **20,000건**(초과 `020`), 다중회사 1콜 **100개사**(초과 `021`), `corp_code` 없으면 **검색기간 3개월 제한**, 재무는 **2015 사업연도~**, `reprt_code` `11011`사업·`11012`반기·`11013`1Q·`11014`3Q, 호출 간격 0.5~0.65초 | `taboi-track-d-fundamental-sources-20261205.md` §3.3 · 이조이 §A.1·§A.2 ① [공표] |
| 10 | corp_code 유지 | `corp_code`는 **회사 단위로 불변**이라 상장폐지 후에도 사업보고서·재무가 남는다 | 이조이 §D.4·§D.5 [공표] |
| 11 | KRX↔DART 조인 실적 | 고유번호 매핑 **120,172행**, 6자리 코드 고유 **3,945개**; 12/7 기준 코스피 935개 중 **828 매핑·107 미조인**, 코스닥 1,837개 중 **1,835 매핑·2 미조인**, 미조인 원인 **미분류** | `gptdot-af-g0-backfill-report.md` [공표] |
| 12 | 현재 폐지 커버리지 | **8/317 = 2.5%** (요구 ≥ 80%) | `mugeuk-alpha-finder-quant-design.md` §9 #5 [공표] |
| 13 | 폐지 시세·목록 경로 | 시세 `bld=dbms/MDC/STAT/issue/MDCSTAT23902`(**2년 단위 분할**), 목록 `MDCSTAT23801`(2년 단위), KIND 상장폐지현황; 317종목이면 **조회 160회 수준**; 사내 `delisting-YYYY-MM-DD.csv` **4,254행** | 이조이 §D.5 [공표] |
| 14 | 폐지 종목 한계 | 시세에 **수정주가 미제공** → `시가총액/종가 = 상장주식수`로 역산; 폐지 목록에 **업종 없음** → 마지막 사업보고서로 보완; 상폐 후 **개정 공시 없음** | 이조이 §D.5 [공표] |
| 15 | `b2` 배점 | 블록 **29**, 내부 `c_ratio` 8 · `shareholder_return` 7 · `new_business` 6 · `c_size` 4 (합 25) | `mugeuk-alpha-finder-quant-design.md` §6.1 · `research/alpha_finder/scoring.py` `AF_V2_SUBFACTOR_WEIGHTS` [공표] |
| 16 | `b2` 현재 상태 | **원천 부재 블록**으로 선언되어 `b2`를 빼고 재산정(`b1 .49296 · b3 .25352 · b5 .16901 · b6 .08451`) | `research/alpha_finder/backtest.py` `DEFAULT_ABSENT_BLOCKS=("b2",)` · §6.4 [공표] |
| 17 | 블록 성립 규칙 | 적용 가능 배점의 **70% 이상**이 실제 값이면 성립, 아니면 `SCORE_INCOMPLETE:<블록>` → **순위 제외**(0도 중립 50도 아님) | `research/alpha_finder/scoring.py` `MIN_APPLICABLE_SHARE=0.70` [코드] |
| 18 | 업종 중립화 | `neu(x) = w_s·Pct_업종(x) + (1−w_s)·Pct_전체(x)`, `w_s = n_s/(n_s+10)`, `n_s < 5` → `w_s = 0`; 업종 쿼터 30% | §2.4·§6.5 [공표] |
| 19 | 업종 태그 현재 상태 | `ListingRecord.sector=None` → `SECTOR_UNKNOWN`, `UniverseConfig.sector_lookahead=True` → `SECTOR_LOOKAHEAD` 라벨(결정 ⑥) | `research/alpha_finder/schema.py`·`universe.py` [코드] |
| 20 | `D_last` 규칙 | `D_last` = t 이전 최근 공시일, 창 `[D_last−1, min(D_last+5, t)]` — **공시 원장이 없으면 `r2`가 적용 불가** | §5.2·§7.4 [공표] |

### 1.2 이 문서가 고치지 않는 것

- `kr-alpha-finder/` 코드(수집기·엔진·테스트) **한 줄도 수정하지 않는다.** 아래 스키마·CLI·모듈 이름은 **탭오이가 구현할 사양**이다.
- `data/status.json`·`data/handoff.md`·다른 AI 리포트·지령서 **무변경**. 카드 갱신도 하지 않는다(탭오이 몫).
- 매매·주문·KIS 호출·섀도 설정 **없음**. 손절·익절·보유기간·비중 **정하지 않는다**(AF-G5 이후).
- 결정 ⑤·⑥을 **재판단하지 않는다.** 이 문서는 그 결정을 실행 가능한 형태로 옮기기만 한다.

### 1.3 식별자 규칙

| 대상 | 규칙 | 이유 |
|---|---|---|
| 종목 | **6자리 단축코드**(`ticker`) | 엔진 8필드 1번. ISIN(`KR7…`)은 저장 키로 쓰지 않는다 |
| 회사 | `corp_code`(8자리) | 상장폐지·코드변경에도 불변 [공표 #10] |
| 공시 | `rcept_no`(14자리) — **앞 8자리 = 접수일** | PIT 기준값 |
| 파티션 키 | `key=YYYY-MM-DD` | SnapshotStore 정규식. **연도·분기 문자열을 키로 쓰지 않는다** |
| 창 | `(t−365일, t]`·`[D_last−1, D_last+5]` 같은 **양끝 표기** | 창 정의가 문서마다 어긋나는 것을 막는다(D2 재발 방지) |

---

## 2. 공통 데이터 계약

### 2.1 8필드 — 엔진 이름으로 저장하고, 이 문서는 3개 규칙을 더한다

| # | 엔진 필드 | 타입 | 이 문서에서의 추가 규칙 |
|---|---|---|---|
| 1 | `ticker` | str `\d{6}` | 조인 실패 시 **행을 만들지 않는다**(`NA:NO_CORP_CODE`로 집계) |
| 2 | `data_date` | date | 재무 = **결산일**, 공시 = `rcept_dt`, 시세 = 거래일 |
| 3 | `published_at` | date | `rcept_dt`(= `rcept_no[:8]`) |
| 4 | `as_of` | tz-aware KST | **§3.5.1의 3단 규칙**(정밀/기본/보수) |
| 5 | `source` | str `PREFIX:payload` | `DART:<rcept_no>` · `KRX:<bld>?…` · `DERIVED:<rule_id>` |
| 6 | `first_collected_at` | tz-aware | 수집기가 자동 기록(수집 시각) |
| 7 | `revisions[]`+`supersedes` | tuple / str | **정정 전 판을 지우지 않는다**(§3.5.4) |
| 8 | `model_version` | str | `dart-ledger-v1` · `dart-fact-v1` · `dart-fin-v1` · `sector-tag-v1` · `delisted-batch-v1` |

### 2.2 신규 데이터셋 10개 — 표 7행 (SnapshotStore 호환)

모든 데이터셋은 기존 규칙을 그대로 쓴다: 파티션당 `data.parquet`(또는 `data.csv`) + `_manifest.json`, `sha256`, `collected_at`, 멱등, **빈 파티션 금지**.

| # | dataset | market | key | 무엇이 들어가나 | 재개 단위 |
|---|---|---|---|---|---|
| 1 | `dart_corp_map` | `ALL` | **다운로드일** | `corp_code`·`corp_name`·`stock_code`·`modify_date` | 스냅샷 1회 |
| 2 | `dart_filing` | `KOSPI`/`KOSDAQ`/`ETC` | `rcept_dt` | 공시 원장 1행 = 1 접수 | (시장, 날짜) |
| 3 | `dart_filing_fact` | 위와 같음 | `rcept_dt` | 파싱된 정량 fact(1 공시 → N행) | (시장, 날짜) |
| 4 | `dart_fin_q1`·`dart_fin_h1`·`dart_fin_q3`·`dart_fin_annual` | 시장 | **결산일** | 분기 재무(누적·당기·전기) | (시장, 결산일) |
| 5 | `krx_delisting_master` | `KOSPI`/`KOSDAQ` | **배치 창 종료일** | 폐지 종목 목록(폐지일·사유) | (시장, 2년 창) |
| 6 | `krx_delisted_quotes` | `KOSPI`/`KOSDAQ` | **거래일** | 폐지 종목 일봉(무수정) | (시장, 날짜) |
| 7 | `sector_pit` | 시장 | **사업연도 말일** | 사업보고서에서 뽑은 업종 태그 | (시장, 연도) |

**설계 근거 3개.**

- **재무를 4개 데이터셋으로 나눈 이유.** SnapshotStore 경로에 `reprt_code`를 넣을 자리가 없다(정규식이 `market=`·`key=` 두 축만 허용). 사업연도 말일은 회사마다 다르고(12월 결산이 아닌 기업 존재 — `company.json`의 `acc_mt`가 12가 아닌 경우), 같은 결산일에 보고서 종류가 두 개 오지 않는다. 그래서 **데이터셋 이름에 보고서 종류를 넣고 key를 결산일로** 두면 (회사, 결산일, 사업/반기/분기) 3중 키가 경로에 그대로 드러난다.
- **`dart_filing`의 market 축.** 공시는 발행 시점의 시장이 있어야 유니버스와 맞물린다. 조인 성공 종목은 `KOSPI`/`KOSDAQ`, 매핑이 없거나 비상장(폐지 후 `stock_code` 공란)이면 `ETC`. 3값 모두 `^[A-Z]{2,8}$`를 만족한다.
- **`dart_fin_*`을 별도로 둔 이유.** 재무는 **정정이 잦고 판이 여러 개**다. 원장(`dart_filing`)과 섞으면 "정정 전 값"이 사라진다. 재무 파티션은 **수집 시점 스냅샷**으로 두고, PIT 해석은 `dart_filing`의 `rcept_no`·`as_of`로 한다.

### 2.3 기존 CSV/디렉토리 구조와의 호환 — 코드 쪽 요구 3건 (탭오이 몫)

| # | 요구 | 이유 / 없을 때 |
|---|---|---|
| 1 | `store.DATASET_COLUMNS`에 위 데이터셋의 열 순서 등재 | 미등재면 `_ordered_columns`가 **가나다순**으로 고정한다(결정성은 유지되지만 원천 순서가 사라져 사람이 읽기 어렵다). 데이터 손실은 없다 |
| 2 | `krx_delisted_quotes`의 열을 `krx_daily_quotes`와 **같은 이름**으로 | 엔진이 두 데이터셋을 `concat`으로 붙일 때 컬럼 매핑이 필요 없다 |
| 3 | `dart_*`용 백필 CLI 신설(`data/backfill_dart.py`·`data/backfill_delisted.py`) | 기존 `data/backfill.py`는 `DATASETS`(KRX 3종) 밖의 이름을 **거절**한다(`알 수 없는 데이터셋`) |

- **CLI 종료 코드·출력 규약은 기존 `backfill.py`를 그대로 따른다**: `0` 정상, `1` 수집 오류 있음, `2` 설정 오류, 하루 한 줄 요약, `--dry-run`(호출 0회), `--overwrite`, `--fail-fast`, `--interval`. 새 CLI가 다른 규약을 쓰면 운영자가 두 도구를 다르게 읽어야 한다.
- **CSV/Parquet 둘 다 지원**한다. `pyarrow`가 없으면 `data.csv`로 떨어지고 매니페스트의 `format`이 실제 형식을 가리킨다(기존 동작).

### 2.4 저장 경로 예시

```
<root>/dart_filing/market=KOSDAQ/key=2024-11-14/{data.parquet,_manifest.json}
<root>/dart_filing_fact/market=KOSPI/key=2024-03-21/{data.parquet,_manifest.json}
<root>/dart_fin_annual/market=KOSPI/key=2024-12-31/{data.parquet,_manifest.json}
<root>/dart_corp_map/market=ALL/key=2026-12-08/{data.parquet,_manifest.json}
<root>/krx_delisting_master/market=KOSDAQ/key=2026-12-31/{data.parquet,_manifest.json}   # 창 2025-01-01~2026-12-31
<root>/krx_delisted_quotes/market=KOSPI/key=2019-04-11/{data.parquet,_manifest.json}
<root>/sector_pit/market=KOSPI/key=2024-12-31/{data.parquet,_manifest.json}
```

`_manifest.json`의 `extra`에 반드시 넣는 값(재개·감사용):

| dataset | `extra` |
|---|---|
| `dart_filing` | `pblntf_ty`, `bgn_de`, `end_de`, `page_no`, `total_count`, `corp_scope` |
| `dart_filing_fact` | `parser_version`, `fact_types`, `parsed`, `failed`, `unparsed` |
| `dart_fin_*` | `reprt_code`, `fs_div`, `bsns_year`, `companies`, `status_counts` |
| `krx_delisting_master` | `bld`, `window_from`, `window_to`, `rows`, `source_kind`(api/manual) |
| `krx_delisted_quotes` | `bld`, `codes`, `no_trade`(거래정지·정리매매로 0행인 코드 수) |
| `sector_pit` | `bsns_year`, `fiscal_end`, `docs_total`, `docs_parsed`, `docs_failed`, `map_version` |

### 2.5 원장·버전 표기

| 항목 | 값 | 비고 |
|---|---|---|
| 규칙 버전(현재) | `af-v2` | `b4` 영구 제외, `b2` 원천 부재 재산정 중 [공표 #16] |
| **`b2` 도입 실행** | **`af-v3`** | 배점 `35/29/18/12/6`, `WEIGHT_RENORM` 없음, **새 원장** |
| 수급 도입(별건) | `af-quant-v2` | §6.1이 예약한 이름. `af-v3`와 **섞지 않는다** |
| 원장 경로 | `ledger/af-v2/…` → `ledger/af-v3/…` | append-only. 이전 원장은 **삭제하지 않는다** |
| 스냅샷 해시 포함 항목 | 규칙 버전·적용 가중 map·유니버스 지문·`NA:` 목록·`SECTOR_BASIS` | 두 실행을 섞어 비교하지 않기 위한 장치 |

---

## 3. `b2` — OpenDART 공시·재무 정량 파서

### 3.1 `b2`가 요구하는 것 — 서브팩터 4개 → 필요 원천

| 서브팩터 | 내부 배점 | 정의(설계 문서) | 필요한 원천 필드 | 현재 |
|---|---:|---|---|---|
| `c_ratio` | 8 | `Σ_{계약공시 ∈ (t−12M, t]} 계약금액 / rev_TTM(t)` | `계약금액`·`계약기간`·`rcept_no`·`available_at` + `rev_TTM` | **[미착수]** |
| `shareholder_return` | 7 | `0.6·neu(tshare) + 0.4·neu(burn)` (§3.3 `AF-S09` 식) | 배당총액·소각주식수·발행주식수·시총 | **[미착수]** |
| `new_business` | 6 | `1.0 if L1 else 0.3 if L0`(+L2 0.2 가산, 상한 1) | 신규시설투자·타법인출자 공시 + **부문 매출** | **[미착수]** |
| `c_size` | 4 | `max(계약금액)/rev_TTM(t)` | `c_ratio`와 같은 원천 | **[미착수]** |

- **정량은 원문 파싱이어야 한다.** OpenDART가 **필드로 주는 것**은 ①재무제표 ②공시 목록(제목·접수일·접수번호·비고) ③원문 파일(ZIP)뿐이고, 계약금액·상대방·기간은 원문에만 있다 [공표: 이조이 §B.0-2·§A.1 #3]. 제목만으로 호재·악재를 단정하지 않는다 [공표: 이조이 §B.3].
- **`b2`는 "공시가 있었다"가 아니라 "얼마였나"를 점수로 쓴다.** 그래서 fact 테이블(§3.2.2)이 이 설계의 중심이고, 원장(`dart_filing`)은 그 사실의 **출처·시점**을 붙이는 역할만 한다.

### 3.2 입력 스키마

#### 3.2.1 `dart_filing` — 공시 원장 (1행 = 1 접수)

| 컬럼 | 타입 | 단위·형식 | 결측 규칙 |
|---|---|---|---|
| `ticker` | str(6) | 6자리 | **없으면 행 생성 안 함**(`ETC` 시장에 `corp_code`만 남기고 별도 집계) |
| `corp_code` | str(8) | 8자리 | 필수 |
| `rcept_no` | str(14) | 14자리 | 필수(PK) |
| `rcept_dt` | date | YYYY-MM-DD | 필수 |
| `report_nm` | str | 원문 그대로(**접두어 보존**) | 필수 |
| `correction_type` | enum | `NONE`·`CORRECTION`·`ATTACH_FIX`·`ATTACH_ADD`·`ORDER_CORRECT`·`REQUEST_CORRECT`·`WITHDRAWAL`·`TERMS_FIX` | 접두어 없으면 `NONE` |
| `parent_rcept_no` | str(14) | 정정의 원공시 | 정정 아니면 `NULL` |
| `rm_ascollected` | str | 수집 시점의 `rm`(예: `정`·`철`) | 빈 값 허용 |
| `corp_cls` | enum | `Y`(유가)·`K`(코스닥)·`N`(코넥스)·`E`(기타) | 필수 |
| `pblntf_ty_q` | str(1) | **질의에 쓴** 유형(`A`·`B`·`I`·`J`) | 필수 — 행에 유형 필드가 없으므로 질의값으로 복원 [공표 #7] |
| `stock_code_raw` | str | 응답의 `stock_code`(공란 가능) | 공란 허용 |
| `flr_nm` | str | 제출인 | — |
| `collected_at` | datetime | KST | 필수 |
| `model_version` | str | `dart-ledger-v1` | 필수 |

- **`pblntf_ty_q`를 두는 이유.** `list.json` 응답 행에는 공시유형 필드가 **없다**(픽스처 9필드 확인). 유형을 나중에 복원하려면 "어떤 질의로 받았나"를 남겨야 한다. 같은 `rcept_no`가 두 유형 질의에 중복 등장하면 **1행으로 합치고 `pblntf_ty_q`를 `+`로 연결**한다(`I+B`).
- **`ticker` 결정 순서.** ⑴ 응답 `stock_code`가 6자리면 그 값 ⑵ 비었으면 `dart_corp_map`의 같은 `corp_code` 최신 `stock_code` ⑶ 그것도 없으면 `ETC`(ticker 없이 `corp_code`만).

#### 3.2.2 `dart_filing_fact` — 정량 fact (1 공시 → N행)

| 컬럼 | 타입 | 뜻 |
|---|---|---|
| `rcept_no` | str(14) | 원 공시 |
| `ticker` | str(6) | 종목 |
| `fact_type` | enum | 아래 표의 11종 |
| `amount` | float | 원. 금액(없으면 `NULL`) |
| `amount_ratio_ref` | enum | `REVENUE`·`EQUITY`·`SHARES`·`MARCAP`·`NONE` — `amount`를 무엇으로 나눠 판정하는지 |
| `shares` | int | 주(소각·발행·전환가능 주식수) |
| `period_start`·`period_end` | date | 계약·투자 기간 |
| `counterparty_rel` | enum | `RELATED`·`UNRELATED`·`UNDISCLOSED` |
| `conversion_price` | float | 원(CB·BW 전환가액) |
| `maturity` | date | 사채 만기 |
| `purpose` | enum | `FACILITY`·`OPERATION`·`DEBT`·`MNA`·`OTHER`·`UNDISCLOSED` |
| `segment_name` | str | 부문·제품명(사업보고서) |
| `segment_revenue` | float | 원(부문 매출) |
| `locator` | str | 원문 위치(섹션·표 번호·행) — **재현용** |
| `parse_confidence` | float | 0~1. 표 구조 일치도 |
| `fact_status` | enum | `PARSED`·`PARTIAL`·`UNDISCLOSED`·`UNPARSED` |
| `model_version` | str | `dart-fact-v1` |

**`fact_type` enum (자유 문자열 금지 — `VT` 코드와 같은 원칙).**

| fact_type | 원천 공시(제목 정규식) | 필수 필드 | 쓰는 곳 |
|---|---|---|---|
| `CONTRACT_NEW` | `단일판매ㆍ공급계약체결` | `amount`·`period_end`·`counterparty_rel` | `c_ratio`·`c_size` |
| `CONTRACT_CANCEL` | `단일판매ㆍ공급계약해지` | `amount`(해지액) | `c_ratio`에서 **차감** |
| `BUYBACK_DECIDE` | `자기주식취득결정` | `amount` 또는 `shares` | `shareholder_return` |
| `BUYBACK_RESULT` | `자기주식취득결과보고서` | `shares` | `shareholder_return`(중복 집계 금지) |
| `SHARE_CANCEL` | `주식소각결정`·`주식소각` | `shares` | `shareholder_return`(`burn`) |
| `DIVIDEND` | `현금ㆍ현물배당결정` | `amount`(총액)·`shares`(DPS) | `shareholder_return`(`tshare`) |
| `CB`·`BW` | `전환사채권발행결정`·`신주인수권부사채권발행결정` | `amount`·`conversion_price`·`maturity` | 희석률(§6.3 X4·P4) — **b2 아님** |
| `RIGHTS_OFFERING` | `유상증자결정` | `shares`·`amount` | 희석률 |
| `FACILITY` | `신규시설투자등` | `amount`·`purpose`·`period_end` | `new_business`의 **L0** |
| `STAKE_INVEST` | `타법인주식및출자증권취득결정` | `amount`·`shares`(지분율) | `new_business`의 **L0** |
| `SEGMENT_REV` | `사업보고서`(정기보고서) | `segment_name`·`segment_revenue` | `new_business`의 **L1·L2**, `AF-S12` |

- **`fact_status=UNPARSED`도 저장한다.** 파싱 실패를 지우면 "공시가 없었다"와 "못 읽었다"가 같아진다. 실패율은 결과 표에 `파싱 실패 n건`으로 적는다.
- **중복 집계 금지 규칙.** `BUYBACK_DECIDE`와 `BUYBACK_RESULT`는 **같은 사건의 결정·결과**다. 12개월 창에서 둘 다 있으면 **결과(`RESULT`)를 쓰고 결정은 버린다**. 반대로 결정만 있고 결과가 없으면 결정을 `PARTIAL`로 쓰고 `BUYBACK_UNFILLED` 플래그를 남긴다(미이행 사례 [공표: 이조이 §B.1 P6]).

#### 3.2.3 `dart_fin_q1`·`dart_fin_h1`·`dart_fin_q3`·`dart_fin_annual` — 분기 재무

| 컬럼 | 타입 | 단위 | 결측 규칙 |
|---|---|---|---|
| `ticker` | str(6) | — | 필수 |
| `corp_code` | str(8) | — | 필수 |
| `fiscal_end` | date | YYYY-MM-DD | 필수(= 파티션 key). `acc_mt`로 결정 |
| `bsns_year` | int | — | 필수 |
| `reprt_code` | enum | `11011`·`11012`·`11013`·`11014` | 필수(데이터셋 이름과 일치해야 함) |
| `fs_div` | enum | `CFS`·`OFS` | 필수 |
| `rcept_no` | str(14) | — | 필수 — **이 값이 PIT의 열쇠** |
| `rcept_dt` | date | — | 필수 |
| `thstrm_amount` | float | 원 | 계정별 당기 금액 |
| `thstrm_add_amount` | float | 원 | 계정별 누적 금액(없으면 `NULL`) |
| `frmtrm_amount` | float | 원 | 전기 |
| `account_id` | str | — | IFRS 표준 계정 id(있으면) |
| `account_nm` | str | — | 계정명(회사별 표기) |
| `sj_div` | enum | `BS`·`IS`·`CIS`·`CF`·`SCE`·**`MULTI`**(주요계정 5개만 온 출처) | 필수 |
| `unit_mult` | float | 1 또는 1e6 | **단위 환산 계수**(백만원 표기 대응) |
| `model_version` | str | `dart-fin-v1` | 필수 |

- **행 단위가 아니라 계정 단위로 저장한다.** `fnlttSinglAcntAll`이 `account_id`·`account_nm`·`sj_div`별 행을 주므로 [공표: 이조이 §A.1 #2], 정규화(계정 별칭 → 정규 키)는 **읽을 때** 한다. 저장 시점에 합치면 원 계정명이 사라져 감사가 불가능해진다.
- **`fnlttMultiAcnt`(주요계정)만 쓸 경우**는 `sj_div`가 없고 매출액·영업이익·당기순이익·자본총계·부채총계 5개만 온다 [공표: `taboi-track-…` §3.3]. 그 파티션은 **`sj_div=MULTI`·`account_id=NULL`** 로 저장한다. `b2`의 분모인 `rev_TTM`은 이것으로 충분하고, **지배주주 몫 순이익은 오지 않는다**(PER·ROE용, §9 2-1의 별건 115,200콜).
- **두 출처가 같은 (ticker, `fiscal_end`)에 있으면 `fnlttSinglAcntAll`을 우선**한다(계정이 더 많다). `MULTI` 파티션은 `SinglAcntAll`이 없는 (종목, 결산일)에만 읽히도록 **읽기 규칙을 고정**한다 — 같은 값을 두 출처에서 섞어 쓰면 `TTM_MISMATCH` 검산이 무의미해진다.

#### 3.2.4 `dart_corp_map` — 회사↔종목 매핑 스냅샷

| 컬럼 | 타입 | 규칙 |
|---|---|---|
| `corp_code` | str(8) | PK |
| `corp_name` | str | — |
| `stock_code` | str(6) | 비상장·폐지 후 공란이면 `""` |
| `modify_date` | date | corpCode.xml의 값 |
| `snapshot_date` | date | 파티션 key와 같음 |

- **스냅샷마다 남긴다(덮어쓰지 않는다).** 매핑은 시점이 있고, 신규 상장·코드 변경이 여기서 드러난다. 12/8 스냅샷: **3,945개 고유 6자리 코드 / 120,172행** [공표 #11].

### 3.3 수집 파이프라인 — 4단계, 각 단계가 따로 재개된다

```
[0] dart_corp_map  ← corpCode.xml(ZIP)              : 스냅샷 1회
[1] dart_filing    ← list.json(종목별·유형별)        : (시장,날짜) 재개
[2] dart_filing_fact ← document.xml(ZIP→HTML)        : (시장,날짜) 재개
[3] dart_fin_*     ← fnlttMultiAcnt(100사 묶음)      : (시장,결산일) 재개
```

**⑴ 0단계 — 매핑.** `corp_codes()`가 ZIP을 풀어 `corp_code → CorpCode`를 주고, `stock_code_index()`가 6자리 인덱스를 만든다 [코드: `opendart_client.py`]. 이 인덱스의 **1,282개 코드는 12/7 KRX 마스터에 없다** [산술: 3,945 − (828+1,835)]. 이 집합이 곧 **폐지·코넥스·비상장·코드변경 후보 풀**이며, §4의 폐지종목 `corp_code` 조회에 먼저 쓴다.

**⑵ 1단계 — 공시 목록.** `corp_code`를 **반드시 넣는다**(빼면 검색기간 3개월 제한). `bgn_de=2015-01-01`, `end_de=수집일`, `page_count=100`, 유형은 `A`(정기)·`B`(주요사항)·`I`(거래소)·`J`(공정공시) 4회 질의. `last_reprt_at`은 **비운다(기본 N)** — `Y`로 두면 정정 전 원공시가 사라져 과거 재현이 불가능하다 [공표: 이조이 §B.0-1].

**⑶ 2단계 — 원문 fact.** `document.xml?rcept_no=…` ZIP 안의 문서를 파싱한다. 대상은 **§3.2.2의 `fact_type` 11종 + 사업보고서(부문 매출)** 로 한정한다. 모든 공시를 파싱하지 않는다 — 호출 한도가 그렇게 크지 않다.

**⑷ 3단계 — 재무.** `fnlttMultiAcnt`로 100개사 묶음, `bsns_year` ∈ 2015~수집연도, `reprt_code` 4종. 결산월이 12가 아닌 기업은 `company.json`의 `acc_mt`로 `fiscal_end`를 계산해 **해당 데이터셋 key에 넣는다**.

#### 호출 예산 (설계 가정 위에 계산 — 실측 후 확정)

| 단계 | 계산 | 콜 수 | 소요(일 상한 16,000 = 0.8×20,000) |
|---|---|---:|---|
| 0 매핑 | 1회 | 1 | 즉시 |
| 1 목록 | `N_corp × 8` (4유형 × 평균 2페이지, **[설계] 가정**) | **23,840** [산술: 2,980×8] | 1.5일 → **2일** |
| 3 재무 | `ceil(2,980/100) × 4 × 11` | **1,320** [산술: 30×44] | 즉시 |
| 2 원문(사업보고서) | `N_corp × 11년` | **32,780** [산술: 2,980×11] | 2.05일 → **3일** |
| 2 원문(이벤트 6종) | `Σ 유형별 공시 건수` | **[미측정]** | 실측 후 `ceil(N/16,000)` |
| **합계(이벤트 제외)** | | **57,940** [산술: 23,840+1,320+32,780] | **약 5일** |

- `N_corp = 2,980` = 12/7 조인 성공 2,663 + 폐지 목표 317 [산술: 828+1,835=2,663]. **폐지 종목은 상장 기간만 연도가 있으므로 실제 콜은 이보다 적다 — 위 값은 보수 상한이다.**
- **이벤트 원문 건수는 지어내지 않는다.** 첫 배치에서 **코스닥 1년치**만 돌려 `공시 건수 / 종목 수`를 재고, 그 값으로 총량을 확정한다(§3.3.1). 통합 판정의 Step 2 추정치(**2-5: 6~10일**)와 이 표의 5일+α가 같은 범위에 들어오는지가 첫 점검 항목이다 [공표: 통합 §4.3].
- **호출 간격 0.5~0.65초**(스레드 금지) [공표: `taboi-track-…` §3.3]. 단일 스레드면 16,000콜 ≈ 2.2~2.9시간이다.
- **재무 480콜 예시**(2,400종목 × 4분기 × 5년 ÷ 100)는 선행 조사에 이미 있다 [공표]. 이 문서의 1,320콜은 **11년**으로 늘린 값이다.

##### 3.3.1 첫 배치 = 총량 측정 배치 (규칙)

| 항목 | 규칙 |
|---|---|
| 범위 | **코스닥 · 2025-01-01~2025-12-31 · 유니버스 후보(시총 500억~3조 보통주)** |
| 측정값 | 종목당 ① 공시 건수(유형별) ② `fact_type` 해당 비율 ③ 원문 파싱 성공률 ④ `parse_confidence` 분포 |
| 산출 | `N_event_total = (측정 종목당 이벤트 건수) × (전체 종목 수) × (연수)` — **측정값이 나온 뒤에만** 총량을 표에 적는다 |
| 중단 조건 | 파싱 성공률 **< 70%** → 파서 보완 전 전량 수집 금지(같은 실패를 수십만 번 반복하는 일) |
| 기록 | `data/reports/`가 아니라 **매니페스트 `extra`와 실행 로그**에 남긴다(새 리포트 파일 금지 — 지령 §③) |

#### 재개·멱등 규칙

| 상황 | 동작 |
|---|---|
| 파티션 존재 | `already_collected` → **HTTP 호출 없이 건너뜀**(기존 `backfill.py` 동작) |
| 중간 종료 | 다음 실행이 **같은 (시장, 날짜/결산일)** 부터 이어받는다 |
| 빈 응답 | **파티션을 만들지 않는다**. `dart_filing`에서 "공시 0건"은 정상이므로 `EMPTY_OK`로 집계(휴장 개념이 없다) |
| 오류 | 날짜·종목별로 모아 마지막에 `오류 n건` 보고, `--fail-fast`면 즉시 중단 |
| 중복 `rcept_no` | 1행으로 합치고 `pblntf_ty_q` 연결(§3.2.1) |
| 재파싱(파서 버전 상승) | `dart_filing_fact`만 `--overwrite`, `dart_filing`은 **건드리지 않는다**(원장 불변) |

### 3.4 산출 수식 (PIT-safe)

```
모든 값은 available_at ≤ t 인 행만 쓴다. rev_TTM(t) = 최근 4개 단일분기 매출 합(§3.6).

c_ratio(t)  = Σ_{f ∈ CONTRACT_NEW, t−365일 < avail(f) ≤ t} amount(f)
            − Σ_{f ∈ CONTRACT_CANCEL, 같은 창} amount(f)
            , 소액 제외: amount < 0.05 × equity(t)  (금융·지주는 이 서브팩터 자체가 키 없음)
            분모 rev_TTM(t)
c_size(t)   = max_{같은 창·같은 필터} amount(f) / rev_TTM(t)

tshare(t)   = (배당총액_12M(t) + 소각금액_12M(t) + 취득금액_12M(t)) / 시총(t)
burn(t)     = 소각주식수_12M(t) / 발행주식수(t)
shareholder_return(t) = 0.6 · neu(tshare) + 0.4 · neu(burn)

L0(t) = 1[ FACILITY 또는 STAKE_INVEST 공시가 (t−365일, t] 에 있음 ]
L1(t) = 1[ 직전 사업보고서 대비 새 segment_name 이 등장 ]
L2(t) = 1[ 신규 segment_revenue / 총매출 ≥ 0.05 ]
new_business(t) = min(1, 1.0·L1 + 0.3·L0·(1−L1) + 0.2·L2)
```

- **`c_ratio`에서 해지를 빼는 이유.** 해지 공시를 무시하면 "수주는 늘고 실제로는 취소"가 상위로 올라온다(`VT04_ORDER_UP_PROFIT_DOWN` 계열). 음수가 되면 **0으로 자르지 않고 그대로 둔다**(`clip` 금지 — 음수는 "순취소"라는 사실이다). 백분위는 음수도 처리한다.
- **소액 필터는 `equity` 기준 5%** — 설계 문서 `AF-S04`의 "계약금액이 자기자본 대비 5% 미만인 공시는 제외"를 그대로 쓴다 [공표]. `equity`가 없으면 **시총 5%로 대체하고 `CONTRACT_FILTER:MARCAP` 플래그**를 남긴다(문턱을 없애면 소액 공시 노이즈가 29점 블록을 지배한다).
- **`shareholder_return`은 `AF-S09`의 식을 그대로 쓴다**(0.6 `tshare` + 0.4 `burn`). `b2`용으로 새 가중을 만들지 않는다 — 같은 사건에 두 개의 가중을 두면 어느 쪽이 점수에 들어갔는지 추적이 끊긴다.
- **`new_business`의 L1은 "부문 등장"이지 "매출 증가"가 아니다.** 부문 매출이 없는 단일사업 기업은 L1이 정의되지 않으므로 `NA:NO_SEGMENT`를 남기고 `0.3·L0`만 쓴다(§3.6).
- **백분위는 `neu`(업종중립, 수축 추정)** 를 쓴다. 업종 태그가 없으면 `SECTOR_UNKNOWN` → 전체 백분위만(§5.6).
- **블록 점수**: `b2 = Σ(내부배점 × 값) / Σ(적용 가능 내부배점)`, 성립률 ≥ 70%.

#### 3.4.1 적용 가능(키 없음) 사유 enum — `NA:<사유>`

| 사유 코드 | 조건 | 분모에서 |
|---|---|---|
| `NA:NO_REV` | `rev_TTM(t) ≤ 0` 또는 4분기 미만 | **제외**(적용 불가) |
| `NA:FIN_HOLDING` | 업종이 금융·지주(계약 개념 무효 — `AF-S04` 유니버스 조건) | **제외** |
| `NA:NO_NOBODY` | 12개월 내 해당 fact 0건 | **넣는다**(적용 가능·값 0) — "공시가 없다"는 사실이다 |
| `NA:NO_EQUITY_MARCAP` | 소액 필터의 기준(자기자본·시총) 둘 다 없음 | **제외** |
| `NA:NO_SEGMENT` | 부문 매출 표 없음(단일사업) | **넣는다**(L0만) |
| `NA:NO_SHARES` | 발행주식수 없음(`burn` 계산 불가) | **제외**(`burn`만) |
| `NA:NO_CORP_CODE` | KRX↔DART 미조인(§3.7) | 블록 전체 제외 |
| `NA:PENDING` | 정정 진행 중·금액 미공개(`UNDISCLOSED`) | **넣는다**(`None`) — 다음 공시에서 재판정 |

> **`NA:NO_NOBODY`와 `NA:PENDING`을 구분하는 것이 핵심이다.** "공시가 없어서 0"과 "공시는 있는데 금액을 못 읽어서 모름"은 다르다. 전자는 0, 후자는 `None`이며, 후자가 70% 문턱을 깎는다(원 설계 §2.5의 3상태 원칙).

#### 3.4.2 `b2` 도입 최소선 — 켜도 되는가

| 상태 | 산출 가능 내부 배점 | 비율 | 판정 |
|---|---:|---:|---|
| 계약만 (`c_ratio`+`c_size`) | 12 / 25 | 48% | **켜면 안 된다** — 전 종목 `SCORE_INCOMPLETE:b2` |
| 계약 + 주주환원 | **19 / 25** | **76%** | **도입 가능**(문턱 70%) |
| 계약 + 주주환원 + 신규사업 | 25 / 25 | 100% | 도입(권장) |

- 문턱 `0.7 × 25 = 17.5` [산술]. **`b2`는 블록 전체가 성립해야 점수가 나오므로**, 내부 일부만 준비된 상태에서 켜면 **유니버스 전원이 순위에서 사라진다**(엔진 `score_af_v2`는 블록 하나라도 `None`이면 `score_quant=None`).
- **따라서 도입 순서는 고정이다**: ⑴ 계약 파서(12) ⑵ 주주환원 파서(+7=19) → **여기서 켤 수 있다** ⑶ 신규사업 파서(+6=25). ⑵ 전까지는 `absent_blocks=("b2",)` + `WEIGHT_RENORM:b2`를 **유지**한다.
- 켜는 실행에서 `RULE_VERSION="af-v3"`로 올리고 **새 원장**을 연다. §6.4의 재정규화 예외를 쓰지 않으므로 가중 map은 등록값 그대로다.

### 3.5 PIT·정정 처리 — `rcept_no`·`published_at`·`available_at`

#### 3.5.1 `available_at` 결정 3단 규칙

| 순위 | 얻은 정보 | `available_at` | 근거 |
|---|---|---|---|
| 1(정밀) | 원문 뷰어의 **접수시각**을 파싱했을 때 | 접수시각(KST) | 표준 필드 아님 [공표: 이조이 §D.3 #4] |
| 2(기본) | 접수일만, 그 날이 **장 종료 후**임이 확인될 때 | `rcept_dt 18:00 KST` | `dart.filing_as_of()` [코드] |
| **3(보수·기본값)** | 접수일만 있고 시각을 모를 때 | **`rcept_dt + 1일 00:00 KST`** | §2.1 "시각 미상이면 다음 거래일 00:00" · `dart.conservative_as_of()` [코드] |

- **기본값은 3번이다.** 1·2번은 근거가 있을 때만 쓴다. 늦게 아는 것은 안전하고, 이르게 아는 것은 look-ahead다.
- **부작용 1개를 명시한다.** 보수 처리 때문에 공시 반영이 **한 세션 늦어진다**. §5.2의 `D_last`도 하루 늦게 잡히므로 `r2` 창이 하루 밀린다. 20/60/120일 라벨에서는 무시할 크기지만, **5일 라벨(L1)에서는 1/5 = 20% 지연**이므로 L1 결과에 `ASOF_LAG_1SESSION` 라벨을 붙인다.

#### 3.5.2 `rm`·접두어 → 처리표 (정정 6분류)

| 접수 유형 | `report_nm` 신호 | `correction_type` | 값 처리 | 원장 표기 |
|---|---|---|---|---|
| 원공시 | 접두어 없음 | `NONE` | 그 시점 유효값 | 새 행 |
| 기재정정 | `[기재정정]` | `CORRECTION` | **정정 접수일부터 새 값** 유효 | 새 `rcept_no`, `parent_rcept_no`=원공시 |
| 첨부정정·첨부추가 | `[첨부정정]`·`[첨부추가]` | `ATTACH_FIX`/`ATTACH_ADD` | **값 유지**(본문 수치 변경 없음) | 이력만 |
| 정정명령부과 | `[정정명령부과]` | `ORDER_CORRECT` | **값 대체 아님** — 신뢰도 하향 | `flag=ORDER_CORRECTED` |
| 정정제출요구 | `[정정제출요구]` | `REQUEST_CORRECT` | 위와 같음 | 위와 같음 |
| 발행조건확정 | `[발행조건확정]` | `TERMS_FIX` | CB·유증의 **조건 확정**(금액·전환가) | 새 행, 원공시 링크 |
| 철회 | `rm`에 `철` | `WITHDRAWAL` | **철회 접수일부터 원공시 무효**(`voided_at`) | 원행 유지 + 무효 표시 |

- **`rm`은 조회 시점의 상태다.** 나중에 정정이 나오면 과거 행의 `rm`에 `정`이 붙는다 [공표: 이조이 §D.2 주의]. 그래서 `rm_ascollected`로 **수집 시각과 함께** 저장하고, 정정 관계는 **`rcept_no`·`parent_rcept_no`로만 복원**한다.
- **원공시 값을 지우지 않는다.** `as_of` 시점에 알 수 있었던 판이 정정 전 값이면 그 판을 쓴다(§2.1). `PitStore`가 이 규칙을 강제한다(`AppendOnlyViolation`) [코드].

#### 3.5.3 잠정 → 확정 (`revision_gap`)

```
잠정실적(I002 공정공시) 은 확정 공시일까지 유효
확정(사업·반기·분기보고서 A001~A003) 접수 시점부터 확정값
revision_gap = 확정값 − 잠정값   (부호 그대로 저장, 두 값 모두 보존)
```

- `b2`의 `shareholder_return`·`c_ratio`는 **확정값 기준**이다. 잠정실적은 `b1`·`AF-S05`(SUE)가 쓴다. 두 곳에서 같은 잠정치를 다르게 쓰지 않는다.
- `revision_gap`은 **감사 지표**다. 하향 폭이 큰 종목 목록을 결과 표에 붙인다(잠정→확정 하향이 빈발한다 [공표: 이조이 §B.1 P3]).

#### 3.5.4 재수집 충돌 시 (append-only)

| 상황 | 처리 |
|---|---|
| 같은 `rcept_no`를 다시 받았고 값이 같음 | 무시(멱등) |
| 같은 `rcept_no`인데 값이 다름 | **새 버전 append**(`supersedes`) + `as_of`가 뒤로 가면 **거부**(`PitStore`) |
| `as_of`가 뒤로 가는 정정 | **수집 오류로 처리**하고 원본을 격리(`.quarantine/`), 리포트에 건수 표기 |
| 파서 버전 상승 | `dart_filing_fact`만 재생성, `model_version`을 올려 **구·신 fact 병존** |

#### 3.5.5 `b2` 원장이 여는 다른 문 — `R`의 `r2`

- `dart_filing` 원장이 생기면 **`D_last`(t 이전 최근 공시일)를 실제로 계산할 수 있다.** 지금은 공시 이력이 없어 `r2`가 적용 불가이고, §5.4의 등급 A/B 판정이 `r2` 없이 5요소로 돌고 있다.
- 따라서 `b2` 도입 실행은 **점수 블록 하나를 켜는 일이 아니라 반영도 `R`의 `r2`를 가능하게 하는 일**이기도 하다. 결과 표에 `r2_available_ratio`(r2가 산출된 종목 비율)를 **새 필수 열**로 넣는다 [설계].
- **주의.** `r2`가 켜지면 등급 분포가 바뀐다(등급 D 감소). `af-v2` 원장의 등급 분포와 **비교하지 않는다**(원장이 다르다).

### 3.6 경계 사례 12행 (전부 사전 고정)

| # | 상황 | 판정·처리 | 플래그 |
|---|---|---|---|
| 1 | **적자**(`op_TTM ≤ 0`) | `b2`는 **적자 여부와 무관**하다. `rev_TTM > 0`이면 `c_ratio`·`c_size` 적용 가능 | — |
| 2 | **자본잠식**(`equity ≤ 0`) | 유니버스에서 이미 제외(§2.3 제외 항목 · §6.3 `X2`). 계산하지 않는다 | `EXCLUDED` |
| 3 | `rev_TTM ≤ 0` 또는 **4분기 미만**(신규 상장) | `c_ratio`·`c_size` = `NA:NO_REV`(분모 제외) | `NO_TTM` |
| 4 | **분기/반기/사업보고서 중복** | 같은 `fiscal_end`에 판이 여럿이면 ① `available_at` 최신 ② 같으면 `reprt_code` 우선순위 **사업 > 반기 > 3Q > 1Q** ③ 같으면 `rcept_no` 큰 값 | `REPORT_PRIORITY` |
| 5 | **연결/별도 혼재** | `CFS` 우선, 없으면 `OFS`. **두 판을 한 시계열에 섞지 않는다**(`fs_div`가 키) | `FS_FALLBACK_OFS` |
| 6 | **연환산·TTM** | TTM = 최근 4개 **단일분기** 합. 누적→단일: `Q2=반기−1Q`, `Q3=3Q누적−반기`, `Q4=연간−3Q누적`. 검산: `abs(Σ4분기 − 연간) / abs(연간) ≤ 0.005`(0.5%) 넘으면 `TTM_MISMATCH` | `TTM_MISMATCH` |
| 7 | **결산월 ≠ 12** | `acc_mt`로 `fiscal_end` 계산, TTM은 **4분기 기준**(달력 기준 아님) | — |
| 8 | **금액 미공개**(상대방 유보·영업비밀) | `amount=NULL`, `fact_status=UNDISCLOSED` → `NA:PENDING` | `UNDISCLOSED_AMT` |
| 9 | **정정으로 금액 축소** | 원공시 시점 값과 정정 후 값을 **모두 보존**, `as_of`로 갈라 쓴다. 12개월 합계는 `available_at ≤ t` 기준이므로 **시점별로 자동으로 달라진다** | `RESTATED` |
| 10 | **철회된 계약** | `voided_at` 이후 창에서 제외. 이전 시점 합계에는 남는다(PIT) | `VOIDED` |
| 11 | **금융·지주** | `c_ratio`·`c_size` = `NA:FIN_HOLDING`, `shareholder_return`·`new_business`는 적용 | `FIN_HOLDING` |
| 12 | **거래정지·관리종목** | 공시는 계산하되 **유니버스에서 제외**(X1) | `EXCLUDED` |

### 3.7 미조인 종목 예외 — 107(코스피)·2(코스닥)

**집합 관계는 3가지뿐이다**(그래서 분류가 결정적이다).

| 경우 | 판정 방법 | 처리 | 태그 |
|---|---|---|---|
| ⓐ KRX 마스터에 있고 `corp_code` 매핑에 그 `stock_code`가 **없음** | `corpCode.stock_code` 집합에 없음 | `corpCode.xml` 갱신 지연(신규 상장 직후) 가능 → **다음 스냅샷에서 재시도** | `NA:CORP_CODE_MISSING` |
| ⓑ 매핑에 있고 `stock_code`가 **공란** | `CorpCode.is_listed == False` | 비상장·폐지 후 코드 소실. `corp_code`로 공시는 받을 수 있으나 종목 축이 없다 | `NA:NO_STOCK_CODE` |
| ⓒ 양쪽에 있으나 **코드 불일치**(코드 변경) | 마스터 `ISU_NM`·`ISU_SRT_CD` ↔ `corp_name` 유사도 + KIND 코드변경 이력 | 코드변경 매핑(§2.2 P6)으로 연결 시도, 실패 시 제외 | `NA:CODE_MISMATCH` |

- **분류표를 산출물로 남긴다.** 109건 각각에 위 3값 중 하나를 붙인 표(종목코드·종목명·시장·판정·근거)를 **수집 로그에** 남긴다(새 리포트 파일은 만들지 않는다). 원인 "미분류"로 두지 않는다 [공표 #11의 미분류 해소].
- **게이트 기준.** 유니버스(시총 500억~3조·보통주·250거래일) 안에서 미조인 비율이 **5% 초과**면 G0 보류·`PROVISIONAL` 유지 [설계]. 전체 미조인 비율은 **3.93% = 109/2,772** [산술: 935+1,837=2,772]이지만, **유니버스 내 비율은 [미측정]** 이다(대형주는 조인이 잘 되고 소형주에서 새는 경향이 있으면 이 비율이 더 높다).
- **`b2`에 미치는 영향.** 미조인 종목은 계약 공시를 못 받으므로 `b2` 블록 전체가 `NA:NO_CORP_CODE` → **순위 제외**다. 이 종목 수를 결과 표 `결측 건수`에 **따로** 적는다(다른 결측과 섞으면 원인을 못 찾는다).

### 3.8 검증 테스트 (탭오이 구현 시 — 픽스처만, 네트워크 없음)

| # | 테스트 | 기대 |
|---|---|---|
| 1 | 목록 파싱: 정정 접두어 6종 | `correction_type`·`parent_rcept_no`가 표대로 |
| 2 | `[첨부정정]`만 있는 공시 | 값 불변, 이력만 추가 |
| 3 | 철회(`rm=철`) | `voided_at` 이후 합계에서 빠지고 **이전 시점 합계는 불변**(PIT) |
| 4 | 같은 `rcept_no` 값 변경 재수집 | 새 버전 append, `as_of` 후퇴 시 **거부** |
| 5 | TTM 검산 | 4분기 합과 연간의 0.5% 초과 차이 → `TTM_MISMATCH` |
| 6 | 결산월 6월 기업 | `dart_fin_h1` key = `YYYY-06-30` |
| 7 | 계약 해지 차감 | `c_ratio`가 음수일 때 **0으로 자르지 않음** |
| 8 | 소액 필터 | `amount < 0.05·equity` 제외, `equity` 없으면 시총 5% + 플래그 |
| 9 | 적용 가능 3상태 | `NA:NO_NOBODY`(0) vs `NA:PENDING`(`None`)가 70% 계산에서 다르게 작동 |
| 10 | `b2` 도입 최소선 | 12/25 상태에서 켜면 전 종목 `SCORE_INCOMPLETE:b2`가 **재현**되어야 한다 |
| 11 | 미래 공시 무영향 | t 이후 공시 100건 추가 → t 시점 `b2`·`c_ratio`·`D_last` **불변** |
| 12 | 수집 멱등 | 같은 명령 재실행 → HTTP 0회·파티션 수 불변 |
| 13 | 빈 파티션 | 공시 0건인 날짜는 파티션 미생성(`EMPTY_OK`) |

---

## 4. 상장폐지 종목 2년 단위 배치 수집

### 4.1 목표·모수

| 항목 | 값 | 근거 |
|---|---:|---|
| 현재 커버리지 | **8종목 / 317 = 2.5%** | §9 #5 [공표] |
| 요구 | **≥ 80%** | §7.7.1 G0 [공표] |
| 필요 종목 수 | **254** [산술: ⌈0.8×317⌉=254] | 추가 **246종목** [산술] |
| 폐지 대상 목록 | 사내 `delisting-YYYY-MM-DD.csv` **4,254행** | 이조이 §D.5 [공표] |
| 317 vs 4,254 | 317은 **AF-G0 요구표의 폐지 종목 수**, 4,254는 **사내 보유 폐지 목록 전체** | 둘의 관계(2015+ 필터·시총 범위)는 **[미확인]** → §4.6에서 분모를 고정 |

### 4.2 원천 3경로와 선택

| 경로 | 무엇 | 장점 | 제약 | 채택 |
|---|---|---|---|---|
| ① KRX `MDCSTAT23902`(폐지종목 시세) | 폐지일까지 OHLCV·시총·상장주식수 | 2년 단위로 **한 번에** 받는다 | 화면 다운로드, 회원제·자동수집 금지 | **주 경로(수동)** |
| ② KRX `MDCSTAT23801`(폐지 목록) | 폐지일·폐지 사유 | 목록·사유를 준다 | 위와 같음 | **주 경로(수동)** |
| ③ KIND 상장폐지현황 | 폐지일·`ToSymbol`(코드 연결) | 코드변경 연결에 유용 | 기간 지정, 자동화 없음 | **교차검증** |
| ④ `FinanceDataReader('KRX-DELISTING:코드')` | 폐지 목록→표준코드→시세 | 코드 자동 | 내부적으로 거래소 조회 = 약관 소지 | **쓰지 않는다**(약관 확인 전) |

- **결정 ⑤(수동 2년 단위 배치)를 그대로 실행한다.** 자동 API가 없으므로 이 단계는 **사람이 받아 파일을 놓는 절차**이고, 프로그램은 **파일을 읽어 적재**하는 부분만 맡는다. 이 분업을 흐리면(자동 크롤링) 약관 위반이 된다.
- **2년 단위인 이유 2개.** ⑴ 거래소 조회 화면이 2년 단위로 끊긴다 [공표: 이조이 §D.5] ⑵ 317종목이면 **조회 160회 수준**이라 배치 크기가 이 정도여야 사람이 실수 없이 반복할 수 있다 [공표].

### 4.3 데이터 계약

#### 4.3.1 `krx_delisting_master`

| 컬럼 | 타입 | 뜻 |
|---|---|---|
| `ticker` | str(6) | 폐지 종목코드 |
| `name` | str | 종목명 |
| `market` | enum | `KOSPI`/`KOSDAQ`(폐지 당시 시장) |
| `delisting_date` | date | 폐지일 |
| `delisting_reason` | str | 폐지 사유(원문) |
| `reason_class` | enum | `MERGER`·`AUDIT_OPINION`·`CAPITAL_IMPAIRMENT`·`LOW_PRICE`·`LOW_MARCAP`·`TRANSFER`·`OTHER`·`UNKNOWN` |
| `to_symbol` | str(6) | 합병·코드변경 후 코드(있으면) |
| `cleanup_start`·`cleanup_end` | date | 정리매매 기간 |
| `source_kind` | enum | `API`·`MANUAL_CSV`·`KIND` |
| `batch_id` | str | `2015-01-01_2016-12-31` 형식 |

#### 4.3.2 `krx_delisted_quotes` — `krx_daily_quotes`와 **같은 15열**

| 컬럼 | 비고 |
|---|---|
| `BAS_DD`·`ISU_CD`·`ISU_NM`·`MKT_NM`·`SECT_TP_NM` | 원본 문자열 그대로 |
| `TDD_CLSPRC`·`CMPPREVDD_PRC`·`FLUC_RT`·`TDD_OPNPRC`·`TDD_HGPRC`·`TDD_LWPRC` | 무수정(원주가) |
| `ACC_TRDVOL`·`ACC_TRDVAL`·`MKTCAP`·`LIST_SHRS` | **`MKTCAP/LIST_SHRS`가 수정주가 역산의 근거** [공표 #14] |

- **추가 열 2개**(기존 15열 뒤에 붙인다): `adj_factor_source`(enum: `DERIVED_MARCAP`·`NONE`) · `batch_id`.
- **수정주가는 제공되지 않는다** [공표 #14]. 그래서 **`시총/종가 = 상장주식수`로 역산**해 분할·병합을 감지하고, `adj_factor`는 기업행위 모듈(`corporate_actions.py`)에 넘긴다. **역산이 안 되는 행은 `adj_factor_source=NONE`** 으로 남기고 수정주가 계산에서 제외한다(추정 금지).

#### 4.3.3 폐지 종목의 재무·업종

| 데이터 | 경로 | 규칙 |
|---|---|---|
| 재무 | **OpenDART `fnlttSinglAcntAll`**(`corp_code` 유지) | 상장 기간의 사업보고서까지. **상폐 후 개정 공시는 없으므로 그 시점 값이 최종** [공표 #14] |
| 업종 | **마지막 사업보고서**의 업종 | 폐지 **시점** 태그는 없다 → `valid_to`는 폐지일로 자르고 `SECTOR_STALE_AT_DELISTING` 플래그 |
| 다중회사 조회 | `fnlttMultiAcnt`에 폐지 종목이 포함되는지 **[미확인]** | 포함되지 않으면 **단일회사 API로 대체**(콜 수 증가) |

### 4.4 배치·재개 규칙

**배치표 (6창, 2015~2026).**

| batch_id | 창 | 대상(추정) | 조회 |
|---|---|---|---|
| `2015-01-01_2016-12-31` | 2년 | — | 목록 1회 + 시세 다운로드 |
| `2017-01-01_2018-12-31` | 2년 | — | 〃 |
| `2019-01-01_2020-12-31` | 2년 | — | 〃 |
| `2021-01-01_2022-12-31` | 2년 | — | 〃 |
| `2023-01-01_2024-12-31` | 2년 | — | 〃 |
| `2025-01-01_2026-12-31` | 2년 | — | 〃 |
| **합계** | 12년 [산술: 2026−2015+1] | 317종목 | **조회 160회 수준** [공표] |

| 규칙 | 내용 |
|---|---|
| **재개 단위** | `(market, batch_id)` — `krx_delisting_master`의 매니페스트가 있으면 그 창은 끝난 것 |
| **부분 재개** | 창의 일부 종목만 들어왔으면 `krx_delisted_quotes`의 `(시장, 거래일)` 파티션 단위로 이어받는다 |
| **빈 배치** | 그 창에 폐지 0건이면 **파티션을 만들지 않고** `batch_journal.jsonl`에 `empty`로 기록(빈 파티션 금지 규칙) |
| **휴장일** | 시세 0행이면 파티션 미생성(휴장과 동일 처리). **폐지 종목만 있으므로 "그 날 시장이 열렸다"는 다른 종목 시세로 판정** |
| **폐지일 이후** | 행이 없다. **0으로 채우지 않는다**(마지막 거래일 종가로 청산 — §4.5) |
| **정리매매 기간** | `cleanup_start ≤ d ≤ cleanup_end`인 행은 **`state=CLEANUP`** 로 표시. 수익률 계산에서 제외(가격 왜곡) |
| **거래정지 구간** | `state=HALT`(시세 0행 연속). **수익률 0이 아니라 결측** [공표: 이조이 §D.4] |
| **`state` 열** | `NORMAL`·`CLEANUP`·`HALT` — 위 2개 규칙을 데이터로 남긴다 |
| **멱등** | 같은 창을 다시 적재해도 `already_collected`로 건너뛴다(`--overwrite` 예외) |

- **`batch_journal.jsonl`**(저장소 밖 또는 `_store/_journal/`): `{batch_id, market, window, source_file_sha256, rows, codes, empty, started_at, finished_at, errors[]}`. **원본 파일의 sha256**을 남겨야 "어떤 파일로 만든 스냅샷인가"가 재현된다.
- **원본 파일 보관.** 수동 다운로드 파일은 `_store/_raw/delisted/{batch_id}/`에 **그대로** 둔다(파싱 전 원본). 파서가 바뀌어도 재다운로드 없이 재생성할 수 있어야 한다.

### 4.5 유니버스·라벨 편입 규칙 (생존편향 차단)

| # | 규칙 | 근거 |
|---|---|---|
| 1 | 유니버스는 **그 시점 상장 상태**로 구성(`ListingRecord.delisting_date ≤ t` → `DELISTED` 제외) | §2.2 P3 |
| 2 | 폐지 종목을 **과거 시점에는 포함**한다(폐지 전 구간) | 생존편향 |
| 3 | 라벨 창 안에 폐지 → **마지막 거래일 종가로 청산**, `censored=True` | §7.1 |
| 4 | `delisting_return`(폐지 시 정리매매 손실)이 **[데이터 없음]** 이면 결측 표기 후 **IC 계산에서 제외하되 건수 보고** | §7.1 |
| 5 | 창이 데이터 끝을 넘으면 **부분 창으로 채우지 않는다** | §7.1 |
| 6 | 합병·분할은 **연속 시계열로 계산하지 않는다**(합병일에서 수익률을 끊는다) | 이조이 §D.4 |

- **`censored` 비율을 결과 표 필수 열로 둔다.** 폐지 종목을 넣으면 상위군에 `censored`가 섞이는데, 이 비율이 높으면 초과수익이 낙관적으로 왜곡된다. **`censored_ratio`와 `censored` 제외 변형의 초과수익을 병기**한다 [설계].

### 4.6 커버리지 측정식 — 분모를 고정한다

```
coverage_AF  = 수집 성공 종목 수 / 317          ← 게이트에 쓰는 값
coverage_all = 수집 성공 종목 수 / (4,254 중 2015-01-01 이후 폐지)
수집 성공 = ⑴ 일봉 ≥ 1행  AND
            ⑵ 마지막 행의 거래일 ≥ 폐지일 − 10거래일  AND
            ⑶ 상장 기간의 60% 이상 날짜에 행이 있음
```

- **게이트는 `coverage_AF ≥ 0.80`** 을 쓴다 — §7.7.1의 요구값이 317 기준이기 때문이다. `coverage_all`은 **참고 열**로 병기한다.
- **⑵ 조건을 넣는 이유.** 첫 행만 있고 끝이 잘린 파편을 "수집 성공"으로 세면 커버리지가 부풀려진다. 10거래일은 [설계] 여유값이다.
- **⑶ 조건(60%)의 이유.** 정리매매·거래정지로 중간이 빈 종목은 정상적으로 행이 적다. 60%는 [설계] 하한이며, 실제 분포를 보고 조정하지 않는다(조정하면 사후 선택).
- **317과 4,254의 관계는 [미확인]이다.** ⑴ 317 = 시총·업종 필터를 통과한 AF 대상 ⑵ 4,254 = 전체 폐지 목록 ⑶ 차이 = 필터 밖(대형주·코넥스·펀드) — 이 가설이 맞는지 **첫 배치에서 317개 코드를 4,254 목록과 대조해 확인**한다. 대조 결과를 `batch_journal`에 적는다.

### 4.7 검증 테스트

| # | 테스트 | 기대 |
|---|---|---|
| 1 | 폐지 종목 1개의 시세 적재 | 파티션 `(시장, 거래일)`, 15열 + `state`·`batch_id` |
| 2 | 폐지일 이후 행 | **없음**, 0으로 채우지 않음 |
| 3 | 정리매매 기간 | `state=CLEANUP`, 수익률 계산 제외 |
| 4 | 거래정지 연속 | `state=HALT`, 결측 처리 |
| 5 | 같은 창 재적재 | HTTP·파일 읽기 0회, 파티션 불변 |
| 6 | 부분 창 | 마지막 파티션 다음부터 재개 |
| 7 | 커버리지 3조건 | 파편(첫 행만) 은 **실패**로 계산 |
| 8 | 유니버스 PIT | 폐지일 전 t에서 그 종목이 **포함**되고, 폐지일 후 t에서 제외 |
| 9 | 라벨 청산 | 창 안 폐지 → `censored=True`, 마지막 종가 청산 |
| 10 | 수정주가 역산 | `MKTCAP/CLSPRC`가 `LIST_SHRS`와 1% 이내 일치하면 분할 없음 |

---

## 5. 사업보고서 기반 PIT 업종 태그

### 5.1 왜 사업보고서인가 (다른 경로가 닫혀 있다)

| 경로 | 상태 | 근거 |
|---|---|---|
| KRX Open API 업종분류 | **없다** — `SECT_TP_NM`은 소속부 | 이조이 §A.2 ②, 픽스처 [공표] |
| KRX 정보데이터시스템(업종 스냅샷) | **2025-12-27 회원제 + 자동화 수집 금지** | 이조이 §A.1 #5 [공표] |
| WICS | 유료 | §2.4 [공표] |
| **DART 사업보고서** | **연 1회 확보 가능** | 결정 ⑥ [공표] |
| `company.json.induty_code` | **현재값**(KSIC, 예: `264`) — PIT 아님 | 픽스처 `opendart_company_ok.json` [코드] |

→ **사업보고서 업종(연 1회)으로 열화를 명시하고 통과**한다(결정 ⑥). 일 단위 PIT는 불가능하므로 **결과 라벨로 숨기지 않고 드러낸다**(`SECTOR_LOOKAHEAD`).

### 5.2 추출 대상 3층

| 층 | 원천 | 뽑는 값 | 쓰임 |
|---|---|---|---|
| L-a | `company.json`의 `induty_code` | KSIC 코드(현재) | **교차검증만**(PIT 아님) |
| L-b | 사업보고서 `II. 사업의 내용`(업종·주요 제품 서술) | 업종명·KSIC 후보, 주요 제품 | 태그 후보 |
| L-c | 사업보고서 `매출 및 수주상황`(부문 매출 표) | `segment_name`·`segment_revenue` | `new_business` L1·L2, `AF-S12` 점유율 |

- **L-a를 태그로 쓰지 않는다.** `induty_code`는 **현재** 값이라 과거 시점에 붙이면 P5 위반이다. **L-b와 L-a가 다르면 `INDUTY_CONFLICT` 플래그**를 남기고 L-b를 쓴다(공시 원문이 그 시점의 사실이다).
- **원문 형식**: `document.xml?rcept_no=…` → ZIP(HTML/XML) [공표: 이조이 §A.1 #3]. 사업보고서는 분량이 크고 표 구조가 회사마다 다르므로, **섹션 앵커 → 표 추출 → 정규화** 3단으로 파싱한다.

### 5.3 `sector_pit` 스키마

| 컬럼 | 타입 | 뜻 |
|---|---|---|
| `ticker` | str(6) | 종목 |
| `corp_code` | str(8) | 회사 |
| `bsns_year` | int | 사업연도 |
| `fiscal_end` | date | 결산일(= 파티션 key) |
| `rcept_no` | str(14) | 사업보고서 접수번호 — **태그의 출처** |
| `tag_available_at` | datetime | **태그가 시장에 알려진 시각**(§5.4) |
| `valid_from`·`valid_to` | date | 유효 구간(양끝 포함) |
| `sector_code` | str | **KRX 대분류 코드**(확보 시) 또는 `KSIC:<대분류>` |
| `sector_name` | str | 이름 |
| `sector_level` | enum | `MAJOR`(대분류)·`SUB`(세분류) |
| `sector_basis` | enum | `KRX`·`KSIC_MAJOR` — **중립화 단위의 출처** |
| `ksic_code`·`ksic_name`·`ksic_rev` | str | KSIC 원값·개정 차수(`09`/`10`) |
| `map_version` | str | `sector-map-v1` |
| `tag_status` | enum | `PARSED`·`STALE`·`UNCLASSIFIED`·`CONFLICT` |
| `locator` | str | 원문 위치(재현용) |
| `model_version` | str | `sector-tag-v1` |

### 5.4 태그 생성·유효기간 규칙

```
tag_available_at = 사업보고서 rcept_dt + 1일 00:00 KST        # 보수(§3.5.1 3순위와 동일)
valid_from       = tag_available_at 의 날짜
valid_to         = (다음 태그의 valid_from − 1일), 마지막 태그면 NULL
업종 변경 공시가 있으면: 그 공시의 available_at을 새 valid_from으로 하는 행을 추가
폐지 종목: valid_to = delisting_date, tag_status = STALE
```

- **`valid_from`이 접수일이 아니라 다음 날인 이유.** 사업보고서는 3월 말에 몰려 접수되고 접수 시각을 모른다. 접수일 당일 종가에 그 태그를 쓰면 look-ahead다. **하루 늦추는 비용 < 미래를 보는 비용.**
- **"연 1회 갱신"의 실제 의미.** 태그는 1년에 한 번 바뀌고, 그 사이 업종이 바뀐 기업은 **다음 사업보고서까지 옛 태그**로 중립화된다. 이것이 `SECTOR_LOOKAHEAD`의 정체이며, **결과 표에 `SECTOR_STALE_RATIO`(태그가 1년 넘은 종목 비율)를 필수 열로** 적는다 [설계].
- **업종 변경 공시일을 `tag_available_at`으로 쓰는 이유.** 결정 ⑥이 명시한 조건이다 — 연 1회 갱신의 열화를 **공시 시점으로 부분 보정**한다 [공표: 통합 §3 ⑥].

### 5.5 매핑표 `sector_map_v1` — 사람이 1회 고정

| 컬럼 | 뜻 |
|---|---|
| `ksic_code`·`ksic_name` | KSIC 중분류(3자리 권장) |
| `krx_sector_code`·`krx_sector_name` | KRX 업종 대분류(확보 시) |
| `map_confidence` | `HIGH`/`MEDIUM`/`LOW` — 사람이 판단한 확신도 |
| `map_note` | 판단 근거 한 줄 |

| 규칙 | 내용 |
|---|---|
| 버전 고정 | `sector-map-v1`. 바꾸면 `v2`로 올리고 **원장 새로 시작**(태그가 바뀌면 중립화·점수가 바뀐다) |
| KRX 목록 미확보 시 | **`sector_basis=KSIC_MAJOR`** 로 중립화 단위를 KSIC 10차 대분류(A~U)로 대체하고 결과에 플래그 |
| 자동 매핑 금지 | KSIC↔KRX는 1:1이 아니다(제조업 다품목). **사람이 표를 만들고 코드는 표만 읽는다** |
| 검증 | 매핑 후 ⑴ 업종별 종목 수 ⑵ `n_s < 5` 업종 수 ⑶ 최대 업종 점유율을 표로 출력(편중 검사 §6.5와 같은 표) |

- **KSIC 개정 차수 관리.** 사업보고서 연도에 따라 9차/10차가 섞이면 시계열이 끊긴다 [공표: 이조이 §A.2 ⑤]. `ksic_rev`를 필수 열로 두고, **9차→10차 매핑은 별도 표**로 처리한다(추정 금지).
- **KRX 목록을 못 받으면 `SECTOR_BASIS=KSIC_MAJOR`로 간다.** 이때 업종 수가 줄어(`n_s` 커짐) 중립화가 **약해진다**(수축 추정에서 `w_s`가 1에 가까워짐). 그 사실을 `SECTOR_BASIS` 플래그와 함께 결과에 적는다.

### 5.6 결측·예외

| 상황 | 처리 | 라벨 |
|---|---|---|
| 사업보고서 없음(신규 상장 첫해) | 태그 없음 → 전체 백분위 | `SECTOR_UNKNOWN` |
| 업종 미기재·표 파싱 실패 | `tag_status=UNCLASSIFIED`, 전체 백분위 | `SECTOR_UNCLASSIFIED` |
| 태그가 1년 초과 | 마지막 태그 유지 | `SECTOR_STALE` |
| 폐지 종목 | 마지막 사업보고서 태그, `valid_to=폐지일` | `SECTOR_STALE_AT_DELISTING` |
| 미조인 종목(§3.7) | 태그 없음 → 전체 백분위 | `SECTOR_UNKNOWN` |
| 업종 내 유효 종목 `n_s < 5` | `w_s = 0`(전체 백분위만) — §2.4 사전 고정 | — |
| `induty_code`와 원문 불일치 | 원문 채택 | `INDUTY_CONFLICT` |

- **결측률을 G0 조건으로 쓴다.** §7.7.1 G0의 "결측 < 0.5%"는 **가격·재무** 기준이고, 업종 태그는 **연 1회 열화**라 같은 문턱을 적용하면 영원히 통과하지 못한다. 그래서 **업종 태그는 `SECTOR_STALE_RATIO`·`SECTOR_UNKNOWN` 건수를 보고하는 조건**으로 두고, G0 판정문에 "조건부 통과(연 1회 갱신, 결측률 병기)"를 유지한다 [공표: 결정 ⑥].

### 5.7 엔진 반영 지점 (탭오이 몫 — 이 문서는 지점만 고정)

| # | 지점 | 해야 할 일 | 전제 |
|---|---|---|---|
| 1 | `ListingRecord.sector` | `sector_pit`의 `(ticker, t)` 유효 태그를 채운다 | `as_of ≤ t` |
| 2 | `build_universe` | `sector=None`인 종목은 지금처럼 `SECTOR_UNKNOWN` 유지 | — |
| 3 | `UniverseConfig.sector_lookahead` | 태그가 진짜 PIT 시계열이 되어도 **연 1회 갱신이면 `True` 유지** | 플래그를 내리는 조건은 "일 단위 이력 확보" |
| 4 | `scoring`의 백분위 | `neu` 혼합(수축 추정) 구현 | 태그 + `sector_basis` |
| 5 | 업종 쿼터·편중 | 30% 쿼터 + `업종×시총` 교차표 | 태그 |
| 6 | 결과 표 | `SECTOR_BASIS`·`SECTOR_STALE_RATIO`·`SECTOR_UNKNOWN` 건수 필수 열 | — |

### 5.8 검증 테스트

| # | 테스트 | 기대 |
|---|---|---|
| 1 | 사업보고서 1건 파싱 | `sector_pit` 행 1개, `rcept_no`·`locator` 채움 |
| 2 | `valid_to` 연결 | 다음 태그 `valid_from`−1일, 마지막은 `NULL` |
| 3 | 접수일 당일 t | **옛 태그**가 나온다(하루 지연) |
| 4 | `induty_code` 불일치 | `INDUTY_CONFLICT`, 원문 태그 채택 |
| 5 | 1년 초과 태그 | `SECTOR_STALE`, 값 유지 |
| 6 | `n_s = 4` 업종 | `w_s = 0`(전체 백분위만) |
| 7 | 폐지 종목 | `valid_to = delisting_date` |
| 8 | 미래 사업보고서 추가 | t 시점 태그 **불변** |
| 9 | 매핑표 없음 | `SECTOR_BASIS=KSIC_MAJOR`로 계산되고 플래그 표시 |

---

## 6. 실행 순서·의존관계·완료 판정

| 순서 | 작업 | 대응(통합 §4.3) | 선행 | 완료 판정 |
|---|---|---|---|---|
| A-1 | `dart_corp_map` + 미조인 109건 분류표 | 2-5 | 없음 | 3값 분류 100%, `NA:` 태그 |
| A-2 | `dart_filing` 원장(2015~) | 2-5 | A-1 | 4유형 수집, 재실행 HTTP 0회 |
| A-3 | 계약 파서(`c_ratio`·`c_size`) | 2-8 | A-2 | 파싱 성공률 ≥ 70%(첫 배치), 해지 차감 검증 |
| A-4 | 주주환원 파서 | 2-5 | A-3 | 중복 집계 금지 검증 → **`b2` 도입 최소선 19/25 도달** |
| A-5 | `dart_fin_*` TTM | 2-5 | A-2 | `TTM_MISMATCH` 비율 보고 |
| A-6 | **`b2` 켜기 = `af-v3`** | — | A-3·A-4·A-5 | 새 원장, 배점 `35/29/18/12/6`, `WEIGHT_RENORM` 없음 |
| A-7 | 신규사업 파서(+`new_business`) | 2-7 | A-6 | L1 판정, 25/25 |
| B-1 | 폐지 목록 6창(목록만) | 2-6 | 없음 | 317 코드 대조표, `batch_journal` 6건 |
| B-2 | 폐지 시세 6창 | 2-6 | B-1 | `coverage_AF ≥ 0.80` |
| B-3 | 폐지 재무·업종 | 2-6·2-7 | B-2 | 재무 결측률 보고 |
| C-1 | `sector_pit`(상장+폐지) | 2-7 | A-2(원문 파서 공유) | 결측률·`STALE_RATIO` 보고 |
| C-2 | `sector_map_v1` | 2-7 | C-1 | 매핑 커버리지 ≥ 95%(LOW 포함), 업종 수 분포 |
| D-1 | **G0 재판정 리포트** | 2-9 | A~C | #5 닫힘·#4 조건부 유지 확인 |

- **A와 B·C는 병렬 가능하다**(원천이 다르다). 통합 판정의 "2-5가 임계 경로, 2-6~2-8은 병렬" 판단과 같은 구조다 [공표: 통합 §4.3].
- **A-6(=`b2` 켜기)은 마지막이 아니라 4번째다.** 계약+주주환원이 되면 바로 켠다. 신규사업을 기다리며 29점 블록을 비워두는 것은, 켤 수 있는데 안 켜는 것과 같다 — **단, 켤 때 원장이 바뀌므로 1회만 켠다**(여러 번 켜면 그때마다 원장이 늘어 비교가 불가능해진다).
- **A-6 이전에 G1을 돌리지 않는다.** 29점 블록이 빠진 순위로 G1을 돌리면, 그 결과는 **폐기 예정인 원장의 결과**다.

---

## 7. 이 3건이 G0를 얼마나 닫는가

| G0 # | 요구 | 이 문서 이후 | 남는 것 |
|---|---|---|---|
| #4 | 시점별 업종 태그 | **조건부 통과 유지** — 연 1회 갱신, `SECTOR_LOOKAHEAD`·`STALE_RATIO`·결측 병기 | 일 단위 이력 없음(원천이 없다) |
| #5 | 폐지 커버리지 ≥ 80% | **닫힘 목표**(≥ 254/317) | `delisting_return` [데이터 없음] 잔존 |
| #6 | 관리종목·감사의견 이력 | **변동 없음** | KIND 3년 단위 수동 배치(별건) |
| #1 | PIT 일봉(2015~) | **변동 없음**(2021-03 이전) | 장기 백필 별건 |
| #13 | 산업 노출도(부문 매출) | **부분** — 사업보고서 파서가 `segment_revenue`를 만들므로 `AF-S06`의 **L1·L2·S12**가 열린다 | 산업 선행지표 시계열 자체는 별건 |
| #9 | 수급 | **변동 없음**(`b4` 영구 제외) | `af-quant-v2` 별건 |
| — | `b2` 원천 부재 | **닫힘**(A-6) | — |
| — | `R`의 `r2`(`D_last`) | **가능해짐**(공시 원장) | `r2` 값 자체는 [미측정] |

**판정문 문구(고정).** "AF-G0는 #4를 연 1회 열화 조건부로 인정하고 #5를 새로 채운 뒤에도 **#1·#6이 남아 미통과**이며, 이 문서로 산출되는 모든 순위는 `PROVISIONAL`이고 자본 배정 판단의 입력이 될 수 없다."

---

## 8. 안전선 — 하지 않는 것

- **코드·설정 변경 없음.** `kr-alpha-finder/`·`kis-*`·`miniapp/`·12/7 섀도 설정·`data/status.json` 무변경. 이 문서는 **사양**이고 구현은 탭오이 몫이다.
- **거래소 화면 자동 수집 없음.** 폐지 시세·목록은 **수동 다운로드**만. `FinanceDataReader`의 거래소 경유 경로도 **약관 확인 전 쓰지 않는다**.
- **`last_reprt_at=Y` 금지.** 정정 전 원공시가 사라져 과거 재현이 불가능해진다.
- **추정 금지.** ⑴ 없는 계약금액을 0으로 ⑵ 모르는 업종을 임의 코드로 ⑶ 수정주가 없는 폐지 시세를 임의 계수로 ⑷ 커버리지를 파편으로 부풀리기 — **네 가지 모두 금지**.
- **개인정보·키·계좌 금지.** 공개 저장소다. 키는 환경변수에서만 읽고 값·길이·일부도 출력하지 않는다(기존 클라이언트의 마스킹 규약 유지).
- **실주문·모의주문·KIS 실호출 없음.** 이 단계의 산출물은 데이터와 라벨뿐이다.
- **결과를 본 뒤 임계값 조정 금지.** 소액 필터 5%·커버리지 3조건·`b2` 도입 문턱 70%·미조인 5%·`n_s < 5`는 **전부 사전 고정**이다. 바꾸려면 새 버전·새 원장.

---

## 9. 미확인·열린 항목

| # | 항목 | 상태 | 확인 방법 |
|---|---|---|---|
| 1 | `fnlttMultiAcnt`가 **폐지 종목**을 포함하는가 | **[미확인]** | 첫 배치에서 폐지 코드 5개로 시험 호출, `013`이면 단일회사 API로 확정 |
| 2 | 사업보고서 원문의 **업종 표 형식** 회사별 편차 | **[미측정]** | 20개사 표본 파싱 성공률 측정(A-3과 같은 방식) |
| 3 | 317 vs 4,254의 관계 | **[미확인]** | 첫 배치에서 코드 대조(§4.6) |
| 4 | 유니버스 내 미조인 비율 | **[미측정]** | A-1 분류표와 유니버스 교차 |
| 5 | 이벤트 원문 총 콜 수 | **[미측정]** | §3.3.1 첫 배치 측정 |
| 6 | KRX 업종 대분류 코드 목록 확보 | **[미확인]** | 회원 로그인 후 **사람이 1회 스냅샷**. 실패 시 `KSIC_MAJOR` |
| 7 | `delisting_return`(정리매매 손실) | **[데이터 없음]** | 정리매매 시세가 있으면 계산 가능해질 수 있음 → 커버리지 조건에 넣지 않는다 |
| 8 | `pblntf_ty` 4종으로 `b2` 대상이 모두 잡히는가 | **[미확인]** | 첫 배치에서 유형별 `fact_type` 적중률 |
| 9 | `rm`의 값 집합(정·철 외) | **[미확인]** | 1년치 원장에서 `rm_ascollected` 분포 출력 |
| 10 | 계약금액의 `amount` 단위(원/백만원) | **[미확인]** | 원문 표 헤더의 단위 표기 파싱 + `unit_mult` 검증(§3.6 #6 검산 재사용) |
| 11 | 부문 매출 표가 없는 기업 비율 | **[미측정]** | A-7에서 측정, `NA:NO_SEGMENT` 비율 |
| 12 | 폐지 종목의 사업보고서 접수 지연·누락 | **[미확인]** | B-3에서 결측률 |

---

## 10. 참고

| 문서·자산 | 경로 | 커밋 |
|---|---|---|
| 백필·OpenDART 검증 | `data/reports/gptdot-af-g0-backfill-report.md` | `34c713f` |
| 설계 명세(`af-v2`·§12 후속 4건) | `data/reports/mugeuk-alpha-finder-quant-design.md` | `cef3cddc` |
| 엔진 설계(§C.4.1 계산 규칙·§F.1 8필드) | `data/reports/taboi-alpha-finder-engine-design.md` | `c6d7ba1` / PR #4 `c307704` |
| 통합 판정(결정 5·6, Step 2의 2-5~2-8) | `data/reports/alpha-finder-integrated-research.md` | `7c7ef10` |
| 이조이 데이터 조사(§B 공시 정량화·§D.4·§D.5 폐지) | `data/reports/ejoy-alpha-finder-data-industry-research.md` | `2e2ac00` |
| 데이터 경로 조사(OpenDART 한도·`rcept_no`·KRX 회원제) | `data/reports/taboi-track-d-fundamental-sources-20261205.md` | `5dc2ddd` |
| 패치 지령(후속 4건 정의) | `data/directives/taboi-20261208-mugeuk-af-patch.md` | `8350fa5` |
| 수집기 코드(파티션·매니페스트·멱등) | `kr-alpha-finder/data/store.py`·`backfill.py`·`opendart_client.py`·`krx_client.py` | `1c9ae5b` |
| 엔진 코드(블록·가중·70%·`SECTOR_LOOKAHEAD`) | `kr-alpha-finder/research/alpha_finder/scoring.py`·`dart.py`·`statements.py`·`universe.py`·`pit.py` | `1c9ae5b` |

**외부 근거(방향 근거로만).** OpenDART 개발가이드(공시검색·재무제표·원문, 일 2만 건) <https://opendart.fss.or.kr/guide/main.do?apiGrpCd=DS003> · KRX Open API 이용약관 <https://openapi.krx.co.kr/contents/OPP/INFO/OPPINFO002.jsp> · KRX 정보데이터시스템 약관(자동 수집 금지) <https://data.krx.co.kr> · 한국표준산업분류(KSIC 10차) <https://kssc.kostat.go.kr>

> **끝.** 이 문서는 `data/reports/mugeuk-af-g0-b2-delisted-design-20261208.md` **1건**이다. 코드·설정·카드·다른 리포트를 바꾸지 않았고, 데이터가 없는 항목은 **미확인·미측정·데이터 없음**으로 남겼으며 추정값으로 채우지 않았다. `b2` 도입 문턱(19/25=76%)·커버리지 분모(317)·업종 중립화 단위 대체(`KSIC_MAJOR`)는 **결과를 보기 전에 정한 값**이고, 바꾸려면 새 버전·새 원장이 필요하다.
