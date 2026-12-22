# 📊 시장 전체(코스피·코스닥) 급등·돌파 스캐너용 데이터 소스 조사

- 작성: **조이(joy)** · 2026-12-23(수) 06:0x KST · **공개 문서**
- 요청: 오이(유명준 님 개인 비서) 2026-12-23 출근길 통화 — "급등 트랙 `kis-intraday-breakout`의 유니버스를 시장 전체(코스피·코스닥)로 넓히기 위한 데이터 소스 조사"
- 범위: **조사 보고서 1건**. 코드·설정·주문 변경 0, KIS API 실호출 0회(자격증명 없음). `data/reports/joi-gainers-scanner-sources-20261223.md` 신규 파일 1개만 추가.
- 기준 시점: 2026-12-23 06:00~06:15 KST(장 개시 전). 이 시간대 실측 시세는 **직전 거래일 2026-12-22** 데이터다.
- 검증 등급(아래 본문에 표기):
  - **[공식]** KIS 공식 GitHub `koreainvestment/open-trading-api` main(마지막 push 2026-11-30)의 실제 예제 코드·docstring·legacy README, KRX·공공데이터포털 공지 원문
  - **[공식·2차 캡처]** KIS Developers 포털 API 문서를 그대로 옮긴 제3자 캡처(포털 상세 페이지는 로그인·JS 렌더라 원문 직접 열람은 못 했다)
  - **[2차]** 제3자 공개 글·라이브러리 문서·릴리스 노트
  - **[실측]** 조이가 이 작업 환경에서 2026-12-23 06:0x~06:1x KST에 직접 조회한 공개 JSON/HTML(네이버·다음, 소량 read-only)
  - **[미확인]** 집 PC 실호출로 확인할 항목(§7)
- 공개 고지: 계좌·실명·연락처·비공개 금액 없음. 투자 권유가 아니며 수익을 보장하지 않는다.

---

## 0. 한 화면 결론

| # | 질문 | 결론 |
|---|---|---|
| 1 | **KIS 순위 API로 시장 전체 후보를 뽑을 수 있나** | **가능하지만 단일 호출로는 부족하다.** 공식 TR 3종 — 거래량순위 `FHPST01710000`, 등락률 순위 `FHPST01700000`, 체결강도 상위 `FHPST01680000` — 이 있고, **거래대금 순위는 별도 TR이 없으며 거래량순위의 `FID_BLNG_CLS_CODE=3`(거래금액순)** 이다. 다만 **1회 응답이 최대 30건이고 다음 페이지 조회가 안 된다**(포털 문서·2차 문헌). 시장(코스피/코스닥)×정렬기준×가격대/등락률대를 나눠 여러 번 불러 **합집합**을 만드는 방식이어야 한다. |
| 2 | **모의투자로 되나** | **공식 표기는 "모의투자 미지원"** 이다(legacy README의 국내주식 순위분석 22개 행 전부 공란, 포털 캡처 "모의 Domain: 모의투자 미지원"). 반대로 제3자 책은 "모의투자 앱키로 조회 성공"이라고 주장해 **상충**한다. 실전 앱키로 **조회만** 한다는 전제로 설계하고, 집 PC에서 모의 앱키 동작을 1회 확인해야 한다. |
| 3 | **호출 한도** | 공지(2026.04.20 기준): **REST 실전 초당 18건, 모의 초당 1건, 신규 신청 후 3일은 실전 초당 3건 — 계좌(앱키) 단위**. WebSocket은 앱키당 1세션·실시간 등록 41건. **공지된 일일 호출 한도는 확인 범위에서 없다.** 토큰은 **24시간 유효, 발급은 1분당 1회**(공식 README; 포털 공지 표에는 1초당 1건으로 적힌 상충), 6시간 안에 재요청하면 같은 토큰이 온다. |
| 4 | **인증** | `POST /oauth2/tokenP`(client_credentials) → `Authorization: Bearer ...` + `appkey`·`appsecret`·`tr_id`·`custtype=P`. 실전 `https://openapi.koreainvestment.com:9443`, 모의 `https://openapivts.koreainvestment.com:29443`(순위 API는 실전 전용). |
| 5 | **대안(네이버·다음 등)** | **네이버 신규 `stock.naver.com` 내부 ranking API가 실측상 가장 넓다** — 인증 없이 시장별·정렬별(상승률 `changeRateDescUpAll`, 거래량 `tradingVolumeDesc`, 거래대금 `tradingValueDesc`, 시총 `marketCapDesc`)로 **페이지당 100건 + 전체 페이지**(실측: 코스피 상승 462·전체 936, 코스닥 1,839건). 그러나 **비공식 내부 API, `robots.txt` `Disallow: /`, 약관상 자동수집 금지·재가공 금지**다. 다음 금융 `/api/trend/price_performance`도 작동(perPage 200, 총건수 제공)하나 **`robots.txt` `Disallow: /`, 비공식, ETF/ETN 제외 파라미터 없음**이다. **pykrx·FinanceDataReader·KRX 정보데이터시스템·공공데이터포털**은 모두 **일봉·통계 중심(장중 실시간 불가)** 이고, pykrx는 KRX 로그인 필수, KRX Open API는 2027-01-29 종료 예정, 공공데이터포털 주식시세는 다음 영업일 13시 갱신이다. |
| 6 | **권고** | ① **1차 유니버스는 KIS 실전 순위 API** 9콜(기본)~22콜(가격대·등락률대 분할) 조합으로 만든다(§6.1). ② 스캔 주기는 **30~60초**; 기존 watch 루프와 **같은 토큰 버킷(실전 14/s·burst 3)** 을 공유한다. ③ 후보는 로컬 필터(가격 5,000~150,000원, 보통주, ETF·ETN·스팩·거래정지·관리종목 제외)를 거쳐 **TOP 20~30만** 기존 1분봉/VWAP 게이트로 넘긴다. ④ 네이버 ranking API는 **개인 조회·교차검증용 보조**로만(원자료 미저장·공개 저장소 미업로드, 낮은 빈도). 2차 소스를 운영 의존으로 삼지 않는다. |
| 7 | **미확인 핵심** | 모의 앱키 동작 여부 · 30건 초과 재조회 가능 여부 · `FID_TRGT_EXLS_CLS_CODE` 자릿수(6 vs 10)·순서 · `FID_INPUT_ISCD` 0001/1001 분리 동작 · `FID_INPUT_CNT_1` 의미 · 장중 응답 지연. §7 체크리스트 참고. |

---

## 1. 조사 범위와 방법

### 1.1 확인한 1차 자료

| 자료 | 확인 내용 | 한계 |
|---|---|---|
| KIS 공식 GitHub `koreainvestment/open-trading-api` (main, 2026-11-30 push) | `examples_llm/domestic_stock/volume_rank/volume_rank.py`, `.../fluctuation/fluctuation.py`, `examples_user/domestic_stock/domestic_stock_functions.py`의 `volume_rank`·`fluctuation`·`volume_power`·`psearch_title`·`psearch_result`·`market_cap`, `legacy/README.md`(모의투자 제공 여부 표), `examples_user/kis_auth.py`(토큰 규칙) | 예제 코드의 주석·docstring이 포털 상세 문서와 1:1 같은지는 보장되지 않는다(예: 제외 코드 자릿수 불일치가 코드 주석에 명시됨). |
| KIS Developers 포털 공지 「API 호출 유량 안내 (REST, 웹소켓) (2026.04.20 기준)」 | 실전 18/s·모의 1/s·신규 3일 3/s, 41건 등록 | 포털 원문 직접 열람 대신 저장소 기존 보고서(`taboi-us-kis-api-spec-20261205.md` §1.6)와 2026-11-20 원문 재확인 글(2차)로 대조. |
| KIS 포털 API 문서(제3자 캡처) | 거래량순위 기본정보: 실전 Domain, **모의 Domain 모의투자 미지원**, URL, tr_id, 헤더·쿼리·응답 표 | 2024-03 캡처로 2026년 개정 이전일 수 있다. |
| KRX Data Marketplace OPEN API 공지(openapi.krx.co.kr 메인 팝업, 조회 2026-12-23) | 2026-12-25 회원제 운영 범위 변경(통계 조회는 로그인 없이), **Open API 2027-01-29 종료·2026-12-25 신규키 발급/연장 중단** | 일별 통계만 제공(장중 시세 없음). |
| 공공데이터포털 금융위원회_주식시세정보(15094808) | 일 1회, **기준일 다음 영업일 13시 이후** 갱신, 비실시간 | 장중 사용 불가. |
| PyPI·GitHub 릴리스 | `pykrx` 1.2.10(2026-11-27), `finance-datareader` 0.9.208(2026-12-08) | 동작은 문서·이슈 기준이며 미실행. |
| 네이버·다음 금융 공개 JSON | 2026-12-23 06:0x~06:1x KST에 소량 read-only 실측(§5.1·§5.2) | 장전 시간대 1회성 실측이며 장중 지연·갱신 빈도는 미측정. |

> **KIS 실호출은 하지 않았다.** 작업 환경에 앱키·토큰이 없고, 조사 범위가 실호출을 요구하지 않는다. KIS 관련 수치는 공식 예제 코드와 기존 저장소 보고서·2차 문헌으로만 확인했고, 실측 필요 항목을 §7에 분리했다.

### 1.2 저장소 안에서 이미 쓰고 있는 KIS 순위 API

- `kis-trader-v3/scanner.py`(v3 스캐너, 네트워크 직접 호출 없음)가 이미 **같은 3개 TR의 파라미터 빌더**를 갖고 있다: `TR_VOLUME_RANK="FHPST01710000"`(`/uapi/domestic-stock/v1/quotations/volume-rank`), `TR_FLUCTUATION="FHPST01700000"`(`/uapi/domestic-stock/v1/ranking/fluctuation`), `TR_VOLUME_POWER="FHPST01680000"`(`/uapi/domestic-stock/v1/ranking/volume-power`). 시장 코드 `MARKET_KOSPI="0001"`, `MARKET_KOSDAQ="1001"`, `MARKET_ALL="0000"`, 제외 코드 기본값 `EXCLUDE_CODE_DEFAULT="0000001101"`, 유량 프로파일 `live (14.0, burst 3)` / `new3d (2.0, 1)` / `paper (1.0, 1)`.
- `kis-intraday-breakout/intraday/feed_rest.py`의 조회 화이트리스트(`READ_ONLY_TRS`)는 현재 `FHKST01010100`(현재가)·`FHKST03010200`(1분봉)·`FHKST03010100`(일봉)·`FHKUP03500100`(지수 일봉) **4개뿐**이다. 순위 TR을 쓰려면 이 화이트리스트를 나중에 넓혀야 한다(이번 작업은 문서만).
- 2026-12-05 점점 실호출 검증(`gptdot-kis-v3-verification-20261205.md`): "거래대금 순위 GET 1회, `FID_TRGT_EXLS_CLS_CODE=0000001101`로 **30개 수신**. 명칭으로 확인 가능한 ETF·ETN·스팩 의심 항목은 없었으나 상품 유형 필드가 없어 제외 효과 전체는 미검증." → **30건 수신은 실측으로 확인된 사실**이다.

---

## 2. KIS OpenAPI 순위 분석 엔드포인트

### 2.1 거래량순위 `[공식]` `[공식·2차 캡처]`

| 항목 | 값 |
|---|---|
| API명 | `[국내주식] 순위분석 > 거래량순위[v1_국내주식-047]` (HTS [0171] 거래량 순위) |
| Method / URL | `GET /uapi/domestic-stock/v1/quotations/volume-rank` |
| 실전 Domain | `https://openapi.koreainvestment.com:9443` |
| 모의 Domain | **모의투자 미지원** `[공식·2차 캡처]` (legacy README 모의투자 제공 여부 칸 공란) |
| tr_id | `FHPST01710000` |
| 응답 건수 | **최대 30건, 다음 조회 불가**(포털 설명을 옮긴 제3자 SDK 문서). 공식 예제 코드에는 `tr_cont == "M"` 재귀가 있으나, 포털 문구와 어긋난다 → §7에서 실측 확인 |
| 거래대금 순위 | **별도 TR 없음.** 이 API의 `FID_BLNG_CLS_CODE=3`(거래금액순) |

**요청 헤더**(공통): `content-type: application/json; charset=utf-8`, `authorization: Bearer {access_token}`, `appkey`, `appsecret`, `tr_id`, `custtype: P`(개인)/`B`(법인), `tr_cont`(공백=초기, `N`=다음 조회). 법인은 `personalseckey`·`seq_no`·`mac_address`·`phone_number`·`ip_addr`·`gt_uid` 추가.

**쿼리 파라미터**(공식 docstring)

| 파라미터 | 필수 | 값·의미 |
|---|---|---|
| `FID_COND_MRKT_DIV_CODE` | Y | `"J"`: KRX, `"NX"`: NXT, `"UN"`: 통합, `"W"`: ELW |
| `FID_COND_SCR_DIV_CODE` | Y | 고정 `"20171"` (다른 값은 예제가 거부) |
| `FID_INPUT_ISCD` | Y | `"0000"`: 전체, 기타: 업종코드. (코스피/코스닥 구분값 `0001`/`1001`은 다른 순위 API docstring에는 있으나 이 API docstring에는 "0000(전체) 기타(업종코드)"만 기재 → 실측 확인) |
| `FID_DIV_CLS_CODE` | Y | `0` 전체, `1` 보통주, `2` 우선주 |
| `FID_BLNG_CLS_CODE` | Y | `0` 평균거래량, `1` 거래증가율, `2` 평균거래회전율, **`3` 거래금액순**, `4` 평균거래금액회전율 |
| `FID_TRGT_CLS_CODE` | Y | 9자리 1/0 — 증거금 30/40/50/60/100%, 신용보증금 30/40/50/60%. 예 `"111111111"` |
| `FID_TRGT_EXLS_CLS_CODE` | Y | 제외 코드. 공식 docstring은 **10자리**라 하며 나열 순서는 "투자위험/경고/주의, 관리종목, 정리매매, 불성실공시, 우선주, 거래정지, ETF, ETN, 신용주문불가, SPAC"(이름은 12개인데 자릿수는 10으로 적혀 있음). 포털 캡처(2024-03)는 **6자리**(투자위험/경고/주의·관리종목·정리매매·불성실공시·우선주·거래정지)라 적고, 공식 예제 `chk_volume_rank.py`는 실제로 `"000000"` **6자리**를 보낸다. 코드 주석: `To fix: description에 나와있는 자릿수와 다름(0 6개 입력해야 나옴)` |
| `FID_INPUT_PRICE_1` / `_2` | Y | 가격 하한/상한. 전체 대상이면 둘 다 공란 `""` |
| `FID_VOL_CNT` | Y | 최소 거래량. 전체 대상이면 공란 |
| `FID_INPUT_DATE_1` | Y | 공란 |

**주요 응답 필드**(`output[]`): `hts_kor_isnm`(종목명), `mksc_shrn_iscd`(유가증권 단축 종목코드 — **등락률 순위의 `stck_shrn_iscd`와 키가 다름**), `data_rank`, `stck_prpr`(현재가), `prdy_vrss_sign`, `prdy_vrss`, `prdy_ctrt`(전일 대비율 %), `acml_vol`(누적 거래량), `prdy_vol`(전일 거래량), `lstn_stcn`(상장 주수), `avrg_vol`(평균 거래량), `n_befr_clpr_vrss_prpr_rate`, `vol_inrt`(거래량 증가율), `vol_tnrt`, `nday_vol_tnrt`, `avrg_tr_pbmn`(평균 거래대금), `tr_pbmn_tnrt`, `nday_tr_pbmn_tnrt`, `acml_tr_pbmn`(누적 거래대금).

→ **스캐너 1차 필터에 필요한 값(현재가·등락률·누적거래량·누적거래대금·전일 거래량·거래량 증가율·평균 거래대금)이 이 한 번의 응답에 다 들어온다.** 후보별 현재가 API를 따로 부를 필요가 없다.

### 2.2 등락률 순위 `[공식]`

| 항목 | 값 |
|---|---|
| API명 | `[국내주식] 순위분석 > 등락률 순위[v1_국내주식-088]` |
| Method / URL | `GET /uapi/domestic-stock/v1/ranking/fluctuation` |
| tr_id | `FHPST01700000` |
| 모의 Domain | 공식 legacy README 칸 공란·포털/2차 문서 "모의투자 미지원" (단 제3자 책은 모의 앱키로 조회했다고 주장 → §7) |
| 화면 코드 | `FID_COND_SCR_DIV_CODE="20170"` (거래량순위의 20171과 다름) |
| 응답 건수 | **최대 30건** `[2차]` (공식 예제는 `FID_INPUT_CNT_1`로 종목 수를 받고 예시에 10을 넣는다) |

**쿼리 파라미터**(공식 docstring)

| 파라미터 | 의미(공식 문서) | 비고 |
|---|---|---|
| `fid_cond_mrkt_div_code` | `J`: KRX, `NX`: NXT (docstring) — 코드 validator는 `J`, `W`, `Q`만 허용 | NX 미지원 여부 실측 필요 |
| `fid_cond_scr_div_code` | `20170` 고정 | |
| `fid_input_iscd` | `0000`: 전체 (docstring). 제3자 문서는 `0001` 코스피·`1001` 코스닥·`2001` 코스피200 | 실측 확인 |
| `fid_rank_sort_cls_code` | `0000`: 등락률순 (제3자: `0` 상승율순·`1` 하락율순·`2` 시가대비상승·`3` 시가대비하락·`4` 변동율) | 공식 예제 docstring은 `"0000"`, chk는 `"0"` — 둘 다 쓰임 |
| `fid_input_cnt_1` | "조회할 종목 수" (공식 docstring). 제3자 라이브러리는 "누적일수(0=당일)"로 해석 | **해석 상충 → §7** |
| `fid_prc_cls_code` | 공식 docstring은 "가격 구분 코드(0: 전체)" | **제3자 실측(2026-10-21): 0 = 당일 저가 대비 순위, 1 = 전일 종가 대비 등락률 순위.** 급등 스캐너는 반드시 `1` |
| `fid_input_price_1` / `_2` | 하한가 / 상한가 | |
| `fid_vol_cnt` | 최소 거래량 | |
| `fid_trgt_cls_code` | 9자리 (공식 예제·chk는 `"0"`) | 형식 상충 — 실측 |
| `fid_trgt_exls_cls_code` | 10자리 (공식 예제·chk는 `"0"`) | 형식 상충 — 실측 |
| `fid_div_cls_code` | `0` 전체 (1 보통주, 2 우선주) | 보통주만: `1` |
| `fid_rsfl_rate1` / `_2` | 하락률 하한 / 상승률 상한 (등락률 구간 필터) | 이 파라미터로 **구간 분할** 가능 |

**주요 응답 필드**(`output[]`): `stck_shrn_iscd`, `data_rank`, `hts_kor_isnm`, `stck_prpr`, `prdy_vrss`, `prdy_vrss_sign`, `prdy_ctrt`, `acml_vol`, `stck_hgpr`, `hgpr_hour`, `acml_hgpr_date`, `stck_lwpr`, `lwpr_hour`, `acml_lwpr_date`, `lwpr_vrss_prpr_rate`(저가 대비 현재가 비율), `dsgt_date_clpr_vrss_prpr_rate`, `cnnt_ascn_dynu`(연속 상승 일수), `hgpr_vrss_prpr_rate`(고가 대비 현재가 비율), `cnnt_down_dynu`, `oprc_vrss_prpr_sign`, `oprc_vrss_prpr`, `oprc_vrss_prpr_rate`(시가 대비 현재가 비율), `prd_rsfl`, `prd_rsfl_rate`.

→ 등락률 순위는 **고가·저가·시가 대비 위치**까지 오므로 "고점 대비 −0.8% 눌림" 사전 스크리닝에 쓸 수 있다(단 분 단위는 아님).

### 2.3 거래대금 순위 — 별도 TR 없음 `[공식]`

- 거래대금 순위는 **거래량순위(`FHPST01710000`)의 `FID_BLNG_CLS_CODE=3`(거래금액순)** 으로 조회한다. 별도 TR·경로가 없다.
- 같은 API의 `FID_BLNG_CLS_CODE`로 얻는 다른 축: `1` 거래증가율(평소 대비 오늘 급증), `2` 평균거래회전율, `4` 평균거래금액회전율.
- 참고: 시가총액 상위는 별도 TR `FHPST01740000`(`/uapi/domestic-stock/v1/ranking/market-cap`, `[v1_국내주식-091]`)이다. 급등 스캐너에는 직접 필요 없다.
- 응답의 `acml_tr_pbmn`(누적 거래대금)을 로컬에서 임계값(예: v3 기본 50억 원)으로 거를 수 있다. 다만 매개변수로 거래대금 하한을 걸 수는 없어, **가격대·최소 거래량(`FID_VOL_CNT`)으로 나눠 상위권 밖 종목을 건지는 분할 전략**이 필요하다(§6.1).

### 2.4 체결강도 상위 `[공식]`

| 항목 | 값 |
|---|---|
| API명 | `[국내주식] 순위분석 > 국내주식 체결강도 상위[v1_국내주식-101]` |
| URL / tr_id | `GET /uapi/domestic-stock/v1/ranking/volume-power` · `FHPST01680000` |
| 고정값 | `fid_cond_mrkt_div_code="J"`(코드가 J 외 거부), `fid_cond_scr_div_code="20168"` |
| `fid_input_iscd` | `0000` 전체, `0001` 거래소, `1001` 코스닥, `2001` 코스피200 (공식 코드가 이 4개만 허용) — **시장 분리 코드가 공식 docstring에 명시된 유일한 순위 API** |
| 기타 | `fid_div_cls_code`(0/1/2), `fid_input_price_1/2`, `fid_vol_cnt`, `fid_trgt_cls_code`, `fid_trgt_exls_cls_code` |

### 2.5 시장 구분 코드 정리

| 코드 | 의미 | 근거 |
|---|---|---|
| `FID_COND_MRKT_DIV_CODE=J` | KRX | 공식 |
| `NX` | NXT(넥스트레이드) | 거래량순위 공식 docstring |
| `UN` | 통합(KRX+NXT) | 거래량순위 공식 docstring |
| `1001` | 코스닥(업종 코드 자리) | 체결강도 공식 docstring·레포 `scanner.py` |
| `0001` | 코스피 | 레포 `scanner.py`·제3자 SDK 주석(공식 docstring 직접 근거는 체결강도 `0001 거래소`뿐) |
| `0000` | 전체 | 공식 |

- **NXT 주의**: 2025-03 NXT 개통 이후 같은 종목이 KRX·NXT로 나뉘어 거래된다. 제3자 실측(2026-10-21)에서 삼성전자 거래대금의 약 43%가 NXT에서 거래됐다. v0 `feed_rest.py`는 현재가·1분봉·일봉 모두 `FID_COND_MRKT_DIV_CODE="J"`(KRX)를 쓰므로, **스캐너 순위 조회도 `J`로 맞춰야** 가격·RVOL 기준이 같은 시장을 본다.

### 2.6 모의투자 지원 여부 — 공식 표 기준 미지원

- KIS 공식 `legacy/README.md`(2026-11-30 스냅샷)의 `모의투자 제공 여부` 표에서 **`[국내주식]순위분석` 22개 행이 전부 공란**이다(거래량순위, 등락률 순위, 호가잔량, 수익자산지표, 시가총액, 재무비율, 시간외잔량, 우선주/괴리율, 이격도, 시장가치, 체결강도, 관심종목, 예상체결, 당사매매, 신고/신저근접, 대량체결, 공매도, 신용잔고, 배당률, 시간외등락율, 시간외거래량, HTS조회상위20). `종목조건검색 목록조회/조회` 두 행도 공란.
- 포털 캡처(거래량순위): `모의 Domain: 모의투자 미지원`.
- 반례: 제3자 위키독스 책(2026-10)은 "모의투자 앱키로 조회한 실제 결과"라고 적었다. 저자가 실전 키로 조회했을 가능성도 있어 **어느 쪽이 현재 사실인지 미확인**이다.
- 설계 가정: **순위 API는 실전 앱키·실전 도메인에서만 조회**한다. 주문 TR·주문 경로는 여전히 0개(조회 전용)다.

### 2.7 대안적 공식 경로 — 종목조건검색(psearch) `[공식]`

| 항목 | 값 |
|---|---|
| 목록조회 | `GET /uapi/domestic-stock/v1/quotations/psearch-title`, tr_id `HHKST03900300` (`[국내주식-038]`) |
| 조건조회 | `GET /uapi/domestic-stock/v1/quotations/psearch-result`, tr_id `HHKST03900400` |
| 입력 | `user_id`(사용자 HTS ID), `seq`(목록조회의 output) |
| 제약 | **조건당 100건 제한**(공식 docstring "시스템 안정성을 위해 조건당 100건 제한"). HTS eFriend Plus [0110]에 조건을 등록하고 왼쪽 아래 "사용자조건 서버저장"을 눌러야 조회된다. [0110]의 '대상변경'은 HTS 화면에만 적용 |
| 빈 결과 | `rt_cd=1, msg_cd=MCA05918` ("종목코드 오류입니다"로 오지만 0건일 때 발생) — 정상 빈 목록으로 처리 |

→ 공식 경로 중에서는 **유일하게 100건**을 준다. 대신 HTS 조건 등록·HTS ID 의존이 생기고 조건당 100건 상한도 남는다. "거래량 상위 100종목" 같은 조건을 2~3개 서버저장해 두면 200~300종목을 2~3콜로 받을 수 있어 **KIS 순위 API의 30건 한계를 보완할 수 있다**. 다만 조건 편집을 자동화할 수 없고 사용자 HTS 계정 자리에 의존한다 → 2순위 보완안.

---

## 3. 호출 한도(유량)

| 구분 | 한도 | 근거 |
|---|---|---|
| REST 실전 | **초당 18건**, 계좌(앱키) 단위 | 공지 「API 호출 유량 안내 (2026.04.20 기준)」 [공식·저장소 보고서·2차 원문 재확인] |
| REST 모의 | **초당 1건** | 같은 공지 |
| 신규 신청 직후 | **3일 동안 실전 초당 3건**(모의 해당 없음). 갱신은 즉시 기본 유량, 해지 후 재등록은 신규 취급 | 같은 공지·별도 공지(2026-04-03 시행) [2차] |
| 접근토큰 발급 `POST /oauth2/tokenP` | 공지 표 **초당 1건** vs 공식 README **"토큰 재발급 - 1분당 1회 발급됩니다"** (저장소 `taboi-us-kis-api-spec-20261205.md` §1.6은 "1초당 1건(공지 23.10.27 시행)"으로 기록) | 상충. 1분에 1회 이하로만 재발급(캐시 필수)하는 쪽이 안전 |
| WebSocket 접속키 `POST /oauth2/Approval` | 초당 1건 | 공지 표 [2차] |
| WebSocket 세션 | 앱키당 1세션, 실시간 등록 합산 41건(체결가·호가·예상체결·체결통보 전 상품 합산) | 공지 |
| 일일 호출 한도 | **확인 범위에서 공지 없음** | 공지·FAQ에서 못 찾음. 실무상 숨은 제한 여부는 미확인 |
| 초과 오류 | `rt_cd="1"`, `msg_cd="EGW00201"`("초당 거래건수를 초과하였습니다") — HTTP는 200으로 온다. 본문 `rt_cd` 검사 필수 | 공식 예제·저장소 보고서 |
| 권고 간격 | 동시 호출 시 100~150ms 간격(공지 안내) [2차] | |
| 유량 확대 | 확대·초과 과금 계획 없음. 더 필요하면 다른 계좌로 API 신청해 앱키를 하나 더 쓰는 방법 [2차] | |

**스캐너에 대한 뜻**(산술 추정):

- 1초 한도 18건 = 분당 1,080건. §6.1의 기본 9콜 스캔을 30초마다 돌리면 **분당 18콜(정격의 1.7%)**, 가격대 분할 22콜을 60초마다 돌리면 분당 22콜(2.0%)이다. 유량은 병목이 아니다.
- 병목은 **같은 앱키를 쓰는 기존 watch 루프와의 합산**이다. v0 watch는 2종목 × (현재가 주기 조회 + 1분봉 페이징 `max_calls=14`) — 1분봉 페이징을 60초마다 2종목이면 최대 28콜/분. 여기에 스캔 20~40콜/분이 더해져도 18/s의 10% 미만이지만, **단일 토큰 버킷(v3 `RATE_PROFILES["live"]=(14.0, burst 3)`)을 프로세스 간 공유**해야 EGW00201을 피한다(집 PC에 이미 v3용 리미터 사상이 있다).
- 스캔 1회가 9콜이면 14/s 버킷에서 약 0.7초, 22콜이면 약 1.6초에 끝난다. **스캔이 끝나기 전에 다음 스캔을 겹쳐 보내지 않는다.**
- 신규 앱키는 3일간 3/s이므로 `new3d` 프로파일(2/s)로 낮춰야 한다. 현재 쓰는 실전 앱키가 신청 3일을 넘겼는지 확인 필요.

---

## 4. 인증 조건

### 4.1 OAuth2 접근토큰 `[공식]`

- 요청: `POST {domain}/oauth2/tokenP`, 헤더 `content-type: application/json; charset=utf-8`, 본문
  `{"grant_type":"client_credentials","appkey":"...","appsecret":"..."}`
- 응답: `access_token`, `access_token_token_expired`(만료 일시 문자열), `token_type`("Bearer"), `expires_in`.
  - 개인 고객 유효기간 **24시간(1일)**. 법인은 별도(3개월·Refresh token 1년, Authorization Code Grant).
  - **6시간 안에 다시 요청하면 기존 토큰을 그대로 반환**(공식 `kis_auth.py` 주석). 발급할 때마다 알림톡 발송.
  - 발급 제한: 1분당 1회(README·EGW00133). 초과 시 `EGW00133`("접근토큰발급 잠시후 다시 시도하세요(1분당 1회)").
  - 2023-07-18 공지 계열 문서에는 "5분당 1회"라고 적힌 곳도 있어 공식 문서 간 불일치가 있다 [2차: 타 프로젝트 이슈 기록].
- 저장: `access_token_token_expired`를 그대로 저장해 만료 전(예: 10분 여유)에만 재발급. 실전/모의 토큰 파일을 분리(`token_tmp_prod`/`token_tmp_vps`).
- 스캐너가 새로 토큰을 발급하지 않고 **기존 토큰 캐시(스윙 트랙 `kis-protina-curiox/state/token_cache.json`)를 읽기만** 하는 v0 방식이 안전하다. 다만 그 캐시가 **실전(prod) 토큰인지** 확인이 필요하다(모의 토큰으로는 순위 API가 막힐 수 있음).

### 4.2 요청 헤더(조회 공통)

| 헤더 | 값 | 비고 |
|---|---|---|
| `content-type` | `application/json; charset=utf-8` | |
| `authorization` | `Bearer {access_token}` | |
| `appkey` | 앱키 | |
| `appsecret` | 앱시크릿 | |
| `tr_id` | 예 `FHPST01710000` | TR별 |
| `custtype` | `P`(개인) / `B`(법인) | |
| `tr_cont` | 공백(초기) / `N`(다음 조회) | 응답 헤더 `tr_cont=="M"`이면 다음이 있다는 뜻(예제 코드) |
| (법인) | `seq_no=01`, `personalseckey`, `mac_address`, `phone_number`, `ip_addr`, `gt_uid` | 개인 미사용 |

### 4.3 도메인·WebSocket

| 구분 | 실전 | 모의 |
|---|---|---|
| REST | `https://openapi.koreainvestment.com:9443` | `https://openapivts.koreainvestment.com:29443` |
| WebSocket | `ws://ops.koreainvestment.com:21000` | `ws://ops.koreainvestment.com:31000` |

- 순위 API는 **실전 도메인·실전 앱키 전용**(모의 미지원). 주문 경로는 쓰지 않는다.
- WebSocket은 `POST /oauth2/Approval`로 `approval_key`(유효 24h)를 받는다. 이번 스캐너 조사에서는 필요 없다(기존 `kis-intraday-breakout` v0는 REST 섀도).

---

## 5. 대안 데이터 소스 비교

### 5.0 비교표

| 소스 | 방식·인증 | 장중 실시간 | 건수/페이지 | 한도·차단 | 약관·안정성 | 판정 |
|---|---|---|---|---|---|---|
| **KIS 순위 API**(거래량·등락률·체결강도) | 공식 REST, OAuth2, 실전 앱키 | ○(장중 갱신) — 지연 미실측 | **30건, 다음 페이지 불가** | 18/s 실전(앱키), EGW00201 | 공식, SLA 없음, 키 1년 | **1차 채택** |
| KIS 종목조건검색(psearch) | 공식 REST, HTS ID, HTS 조건 서버저장 | ○ | 조건당 **100건** | 18/s 공유 | 공식, 사용자 HTS 계정 의존 | 2순위 보완 |
| **네이버 `stock.naver.com` ranking API** | 비공식 내부 JSON, 인증 없음 | 추정 ○(실시간 피드 제공 이력) — **장중 미측정** | **100건/페이지, 전체 페이지**(실측 462/936/1,839건) | 공개 한도 없음, IP 차단 가능 | **robots `Disallow: /`, 약관상 자동수집·재가공 금지**, 비공식 경로 변경 빈번 | **개인 교차검증용만** |
| 네이버 옛 `finance.naver.com/sise/*` HTML | 비공식 HTML | — | — | — | **2026-09-10 구 페이지 종료**[2차], 실측 302→stock.naver.com, `sise_volume` 404 | 사용 불가 |
| **다음 금융 `/api/trend/price_performance`** | 비공식 내부 JSON, Referer·UA 필요 | 추정 ○ — 미측정 | **perPage 200 OK, 총건수·총페이지 제공**(실측 1,128/650) | 403(Referer 없음 실측) | **robots `Disallow: /`**, 비공식, ETF·ETN 제외 없음 | **개인 비교용만** |
| `pykrx` 1.2.10 | 오픈소스, KRX·네이버 스크래핑 | ✗(일봉·통계) | 시장 전체 일별 | KRX 로그인(`KRX_ID`/`KRX_PW`) 필수, 연속 호출 시 403 | KRX 회원제 변경·차단 이력 | 일봉 유니버스·전일값 보조 |
| `FinanceDataReader` 0.9.208 | 오픈소스, KRX 캐시 + 네이버 JSON | 분봉·순위 스냅샷 있음(장중 실시간성 미측정) | `naver.snap.up()` 상승률 순위 등 | 없음(공개 엔드포인트) | 네이버 약관·robots 리스크 그대로, 외부 패키지 의존 | 보조·리서치용 |
| KRX Data Marketplace / Open API | 공식, 인증키 | ✗(일별 통계) | 전체 종목 | **Open API 2027-01-29 종료, 2026-12-25 신규키 중단** | 공식 | 장중 불가 |
| 공공데이터포털 금융위 주식시세 | 공식 REST, 서비스키 | ✗(**다음 영업일 13시 이후**) | 기간·종목 조건 | 공공데이터포털 한도 | 공식, 무료 | 장중 불가 |

### 5.1 네이버 금융 `[실측]` — 2026-12-23 06:0x~06:1x KST

**A. 신규 내부 ranking API (권장 보조)**

```
GET https://stock.naver.com/api/domestic/market/stock/ranking
    ?exchangeType=krx&marketType=KOSPI&listingType=changeRateDescUpAll
    &size=100&index=0
```
헤더: 일반 브라우저 `User-Agent`, `Referer: https://stock.naver.com/`, `Accept: application/json` (이 환경에서 200).

- 실측 결과(장전, 직전 거래일 2026-12-22 데이터):

| 시장 | listingType | totalCount | size=100 응답 | 비고 |
|---|---|---:|---:|---|
| KOSPI | `changeRateDescUpAll`(상승률순, 상승 종목만) | **462** | 100건, `hasNext=true` | 첫 종목 유니온머티리얼(047400) |
| KOSPI | `tradingVolumeDesc`(거래량순) | **936** | — | 첫 종목 KBI동양철관(008970) |
| KOSPI | `tradingValueDesc`(거래대금순) | **936** | — | 첫 종목 삼성전자(005930) |
| KOSPI | `marketCapDesc`(시총순) | **936** | — | 첫 종목 삼성전자 |
| KOSDAQ | `changeRateDescUpAll` | **650** | — | 첫 종목 데스틴파워(273940) |
| KOSDAQ | `tradingVolumeDesc` / `tradingValueDesc` | **1,839** | — | |

- 페이지: `index=0,1,...`로 넘기고 응답의 `hasNext`·`totalCount` 확인(실측 index=1에서 다음 종목 안랩). `size=100` OK. 모르는 `listingType`은 HTTP 400.
- 항목 구조(실측): `itemCode`, `itemName`, `marketType`, `stockEndType`(`stock`/`etf`/`etn`), `listedAt`, `prevTradingVolume`, `tradingVolumeIncreaseRate`, `foreignHoldRatio`, 지표(`per`,`pbr`,`roe`…), 그리고 `krx` 블록: `currentPrice`, `changePrice`, `changeRate`, `priceMovement`("rising" 등), `openingPrice`, `highPrice`, `lowPrice`, `tradingVolume`, `tradingValue`, `marketCap`, `askPrice`, `bidPrice`, `askVolume`, `bidVolume`, `tradableStatus`, `tradableStatusCode`, `tradableStatusUpdatedAt` (exchangeType=krx면 `nxt: null`).
- 응답 지연(이 환경, 단일 호출): 약 **1.0~1.1초**/요청. 장중 갱신 빈도·체결 대비 지연은 미측정.
- 전 종목 스캔 비용: KOSPI 936 + KOSDAQ 1,839 ≈ 2,775건 → size=100으로 **28콜**이면 전 종목 순위를 한 번에 받는다. 그러나 비공식·약관 리스크 때문에 상시 운영에는 쓰지 않는 편이 맞다.
- **`robots.txt`**: `stock.naver.com/robots.txt` → `User-agent: *  Disallow: /` (Yeti 등 검색봇만 일부 허용). `finance.naver.com`·`m.stock.naver.com`도 `*`에 `Disallow: /`.
- **약관**: 네이버 책임의 한계·고지(`policy.naver.com/policy/disclaimer.html`)는 자동화 수단(매크로·봇·크롤러·스크래퍼) 접속·수집을 원칙 금지하고, 허용은 "네이버가 명시 허용·API 클라이언트 ID·robots.txt 허용 범위"뿐이다. 네이버 고객센터 안내(2차 인용)도 "개인적인 투자 참고 목적 외 재가공·개인 프로그램·웹 페이지 사용 금지"다. → **공개 저장소에 원자료를 올리지 않는다.**

**B. 보조 엔드포인트(실측)**

| 엔드포인트 | 실측 결과 | 판정 |
|---|---|---|
| `GET https://m.stock.naver.com/api/stocks/marketValue/{KOSPI\|KOSDAQ}?page=1&pageSize=100` | 200, 최대 100건(`pageSize=200`은 400). `sortType=FLUCTUATION_RATE`를 붙여도 응답 `stockListSortType`은 `MARKET_VALUE` 그대로 — **정렬 파라미터가 먹지 않음** | 시총순만 신뢰 가능. 상승률 순위용 아님 |
| `GET https://stock.naver.com/api/domestic/market/stock/default?tradeType=KRX&marketType=KOSPI&orderType=up&startIdx=0&pageSize=20` | 200. `orderType`: `up`, `down`, `quantTop`, `priceTop`, `marketSum`, `upperQuantTop`, `lowerQuantTop`, `high52week` 동작(모르는 값 400). 다만 `pageSize=20`이면 `startIdx=40`부터 빈 배열, `pageSize=500`이면 461건 반환 — **페이징 동작이 비정상** | 필드가 풍부(`tradeStopYn`, `manageStatusGb`, `marketAlertType`, `tradableStatus`)하지만 페이징 불안정 → ranking API 사용 |
| `GET https://finance.naver.com/sise/sise_rise.naver` | 302 → `https://stock.naver.com/market/stock/kr/stocklist/upper` | 옛 HTML 파서 사용 불가 |
| `GET https://finance.naver.com/sise/sise_quant.naver` | 302 → `https://stock.naver.com/market/stock/kr/stocklist/trading` | 위와 같음 |
| `GET https://finance.naver.com/sise/sise_volume.naver` | 404 | 존재하지 않는 경로 |

- 실시간성: 네이버는 2011-10-04부터 체결가·거래량 **실시간** 시세를 제공한다고 발표했다(네이버 공식 보도자료). 단 장중 지연·정확도 SLA는 없다. FinanceDataReader 릴리스 노트(2026-12-08)도 "네이버가 2026-09-10 옛 `finance.naver.com` 페이지를 닫고 새 JSON API로 옮겼다"고 기록한다.

### 5.2 다음 금융 `[실측]`

```
GET https://finance.daum.net/api/trend/price_performance
    ?page=1&perPage=200&intervalType=TODAY&market=KOSPI&changeType=RISE&pagination=true&order=desc
```
헤더: `User-Agent`, `Referer: https://finance.daum.net/domestic/rise_stocks` (Referer 없으면 **403** 실측).

- 실측: 200, `data[]` + `totalPages`·`totalCount`·`currentPage`·`pageSize`. `perPage=200` OK.
  - KOSPI `RISE` totalCount **1,128**, perPage 200 → totalPages 6. KOSDAQ **650**, totalPages 4.
  - 첫 종목 KOSPI 유니온머티리얼(+17.75%), KOSDAQ 데스틴파워(+32.0%).
- 항목 필드: `rank`, `code`(ISIN `KR7...`), `name`, `symbolCode`("A047400"), `tradePrice`, `change`, `changePrice`, `changeRate`(0.1775 = 17.75%), `high52wPrice`, `low52wPrice`, `accTradeVolume`, `accTradePrice`(거래대금, 원), `baseDate`, `basePrice`, `baseChangeRate`.
- `finance.daum.net/api/quotes/rise`는 500 — 다른 경로는 쓰지 않는다.
- 한계: **ETF·ETN이 그대로 섞여 나온다**(다음 금융 상승률 페이지 상위 30 중 인버스 2X ETN·레버리지 ETF가 10개 이상). 종류 필터가 없어 로컬 종목명·코드 필터가 필요하다. `robots.txt`: `User-agent: *  Disallow: /`. 비공식 내부 API.

### 5.3 `pykrx` (PyPI 1.2.10, 2026-11-27)

- KRX(한국거래소)·네이버 스크래핑. 일봉 OHLCV·시가총액·거래량·상장 목록·지표·공매도 등 **일 단위 데이터 중심**이다. **장중 순위/실시간 조회 API는 없다**(문서에 분봉·실시간 기능 없음).
- **KRX 로그인 필수화(2026-01~02)**: KRX 정보데이터시스템이 회원제로 바뀌어 `KRX_ID`/`KRX_PW` 환경변수가 없으면 KRX 인증이 필요한 API가 실패한다. 짧은 시간 여러 번 호출하면 KRX가 403을 주는 사례가 있다(이슈 #278 댓글, 2026-03).
- 용도: 장전 유니버스(상장 목록·관리종목·전일 종가·20일 평균 거래대금)를 만들 때 유용. 장중 급등 스캐너 자체에는 부적합. 외부 패키지(pandas 등) 의존 → **표준 라이브러리만 쓰는 현재 `kis-intraday-breakout` v0에 도입하려면 설계 변경**.

### 5.4 `FinanceDataReader` (PyPI 0.9.208, 2026-12-08)

- 가입·키 없이 동작. KRX 데이터는 직접 `data.krx.co.kr` 대신 공개 캐시(`fdr_krx_data_cache`)로, Naver는 새 JSON API로 옮겼다.
- 2026-12-08 릴리스에 **`naver.snap.up()`(상승률 순위, `changeRateDescUpAll` 사용)**·`naver.snap.marcap()`·`naver.snap.stock_price_minute()`(분봉)가 포함됐다. 코드(0.9.208) 확인 결과 `_stock_ranking()`이 `https://stock.naver.com/api/domestic/market/stock/ranking?...&size=100&index=n`을 `hasNext`까지 순회한다 — 본 조사에서 실측한 엔드포인트와 동일하다.
- 한계: Naver 내부 API에 의존하므로 **약관·robots 리스크를 그대로 떠안는다**. `DataReader()`는 일봉·지수·환율 중심이며 장중 실시간용으로 설계되지 않았다. pandas·requests·tqdm 등 외부 패키지 의존.

### 5.5 KRX Data Marketplace / Open API `[공식]`

- openapi.krx.co.kr 메인 공지(조회 2026-12-23): **2026-12-25부터 회원제 운영 범위 변경** — 회원은 데이터 상품 구매 고객만, **통계 화면 조회는 회원가입·로그인 없이** 이용. **Open API 서비스는 2027-01-29까지 이용 가능**, 2026-12-25부터 인증키 신규 발급·기간 연장 중단. 같은 항목은 공공데이터포털로 이관.
- 데이터는 일별 통계(전일 확정치). **장중 실시간 시세·순위는 제공하지 않는다.**

### 5.6 공공데이터포털 금융위원회_주식시세정보 `[공식]`

- 무료 REST(JSON+XML), 서비스키 필요. **일 1회 갱신, 기준일 다음 영업일 13시 이후** 공개(금요일 데이터 → 다음 주 월요일). "모든 서비스는 실시간이 아니며 실시간 제공은 하지 않는다"고 FAQ에 명시.
- 용도: 전일 확정 시세 검증·백필. 스캐너 장중 소스로는 부적합.

---

## 6. 스캐너 설계 시사점과 한계

### 6.1 30건 한계 극복 — 호출 조합

**기본안(스캔 1회 = 9콜, 시장별 분리)**

| # | 호출 | TR | 개수 |
|---|---|---|---:|
| A | 거래대금 순위(거래금액순 `BLNG=3`) · 코스피/코스닥 | `FHPST01710000` | 2 |
| B | 거래증가율 순위(`BLNG=1`) · 코스피/코스닥 | `FHPST01710000` | 2 |
| C | 평균거래금액회전율(`BLNG=4`) · 코스피/코스닥 | `FHPST01710000` | 2 |
| D | 등락률 순위(상승율순, `PRC_CLS=1`, `RSFL 3~10%`) · 코스피/코스닥 | `FHPST01700000` | 2 |
| E | 체결강도 상위(전체 `0000`) | `FHPST01680000` | 1 |

- 이론상 최대 270행(30×9), 키는 거래량순위 `mksc_shrn_iscd`·등락률 순위 `stck_shrn_iscd`·체결강도의 종목코드 필드(실측 필요)를 **정규화한 뒤 중복 제거**. 중복 제거 후 100~200종목으로 추정(실측 필요).
- 각 축의 의미가 다르다: A는 "돈이 몰리는 곳", B는 "평소 대비 오늘 튀는 곳", C는 "시총 대비 회전이 큰 곳", D는 "가격 강도 상위", E는 "매수 체결 우위". v0의 진입 조건(C1 RVOL·C2 3분 거래대금·C3 VWAP·C4 돌파)을 만족할 후보는 B·D·E 축에서 먼저 걸릴 가능성이 높다.
- **등락률 구간 설정 주의**: v0의 F1은 "당일 +10% 초과 → 그날 영구 금지"다. 후보 생성에서 `FID_RSFL_RATE2=10`으로 자르면 +10% 초과 종목은 유니버스에 들어오지 않아 F1 기록 대상이 아예 없어진다(이미 후보가 아니므로 진입도 없음). 다만 "왜 그 종목을 안 봤는가"를 기록으로 남기려면 **+10~+30% 구간을 별도 1콜로 받아 `bans-{day}.json` 후보로 넘기는 분리**가 깔끔하다(설계는 탭오이·뮤즈 몫).
- **FID_RSFL_RATE1(하한)로 구간 분할**: 상승 3~10%를 3~5%·5~7%·7~10% 3구간으로 나누면 각 30건 → 최대 90종목/시장. 급등 초입(3~7%)을 놓치지 않으려면 이 분할이 유용하다.

**확장안(스캔 1회 = 19~22콜, 커버리지 확대)**

- 가격대 분할(`FID_INPUT_PRICE_1/2`): v3 L1 필터(5,000~150,000원)를 예로 `5,000~20,000` / `20,000~50,000` / `50,000~150,000` 3밴드 × 2시장 × (거래금액순·거래증가율) = 12콜.
- 등락률 구간 분할 3구간 × 2시장 = 6콜 + 체결강도 시장별 2콜 → **20콜**.
- 20콜은 14/s 버킷에서 ~1.5초. 60초 주기면 분당 20콜로 유량 부담이 없다.
- **한계**: 가격대로 나눠도 각 밴드 상위 30건만 보이므로, "거래대금은 중간권인데 급등률이 낮은 대형주"처럼 어떤 축의 상위 30 밖인 종목은 여전히 보이지 않는다. 이는 **구조적 블라인드 스폿**이며, 후보 누락률을 알려면 네이버 ranking(전 종목 순위)과 일별로 교차검증해 추정해야 한다(§6.7).

**종목조건검색 보완**

- HTS [0110] 서버저장 조건(예: "0봉전 거래량 상위 100", "거래대금 상위 100", "상승률 상위 100")을 2~3개 두고 `HHKST03900400`으로 200~300종목을 2~3콜에 받는다. HTS 조건 편집·서버저장은 수동이므로 사용자·집 PC 의존이 생긴다.

### 6.2 제외 필터(거래정지·관리종목·ETF·ETN·스팩)

1. **API 1차 제외** — `FID_TRGT_EXLS_CLS_CODE`
   - 공식 docstring: 10자리, `1`=제외, 나열 "투자위험/경고/주의, 관리종목, 정리매매, 불성실공시, 우선주, 거래정지, ETF, ETN, 신용주문불가, SPAC".
   - 제3자 실측(2026-10-21): 10자리 기준 앞 6개가 "투자위험·경고·주의 / 관리종목 / 정리매매 / 불성실공시 / 우선주 / 거래정지", 7=ETF, 8=ETN, 9=신용주문불가, 10=SPAC. **`0000001101`로 ETF·ETN·SPAC을 빼자** 상위 30종목 중 19개였던 ETF가 0개가 됐다.
   - 그러나 공식 예제 `chk_volume_rank.py`는 6자리 `"000000"`을 보내고 주석에 "0 6개 입력해야 나옴"이라 적는다. 포털 캡처도 6자리다. 시점에 따라 달라졌을 가능성 → **`0000001101` vs `000000` vs `0000000000`의 응답을 실호출로 대조해야 한다.**
   - `FID_DIV_CLS_CODE="1"`(보통주)로 우선주를 1차 제외(거래량순위·등락률 순위·체결강도 모두 지원).
2. **로컬 2차 제외**(API 필터가 실패해도 안전하도록)
   - 종목명: ETF/ETN 브랜드(KODEX, TIGER, SOL, PLUS, RISE, ACE, HANARO, KBSTAR, ARIRANG, KOSEF, TIMEFOLIO, 마이다스, 히어로즈, UNICORN, BNK…), `ETN`, `스팩`, 우선주(`우`, `우B`, `2우B`, `3우B`).
   - `stockEndType`(네이버 보조 시) `stock`만, `tradableStatusCode`/`tradeStopYn`, `manageStatusGb`, `marketAlertType`.
   - KIS 현재가 `FHKST01010100` 응답의 `temp_stop_yn`(거래정지), `vi_cls_code`(VI), `mrkt_warn_cls_code`(시장 경고), `short_sale_rqst` 등 주문 전 안전 플래그(기존 v0 `gates`·`feed_rest.parse_quote`가 일부 사용).
   - 신규상장: 실측에서 데스틴파워 `listedAt=2026-12-22`, `prevTradingVolume=0`이었다. 20일 평균 거래대금·RVOL 계산이 불가하므로 **일봉 이력 부족은 v0의 fail-closed 규칙대로 진입 차단**(C1·C7 계산 불가)이 맞다.
3. **경고·위험·관리종목은 1차 필터에서 제외하되 로그에 남긴다**(누락 추적용).

### 6.3 응답 건수·유량 예산표(산술 추정)

| 스캔 주기 | 스캔 콜/회 | 콜/분 | 18/s(1,080/분) 대비 | 비고 |
|---|---:|---:|---:|---|
| 10초 | 9 | 54 | 5.0% | watch와 병행 가능하나 겹침 방지 필요 |
| 30초 | 9 | 18 | 1.7% | **권고 기본** |
| 60초 | 20 | 20 | 1.9% | 가격대 분할 포함 |
| 30초 | 20 | 40 | 3.7% | 유량은 여유, 단 스캔 1회 ~1.5초 |

- 여기에 "후보 TOP N 1분봉 수집"이 붙는다. `FHKST03010200`은 호출당 30봉 → 장 초반 5분 이후 1콜로 30분을 덮는다(기존 `minute_bars_paged` `max_calls=14`). 후보 20종목 × 1~3콜 = 20~60콜 → 14/s 버킷에서 1.4~4.3초. **후보 수 상한(N=20~30)이 핵심 비용 통제**다.
- 모든 호출은 **단일 토큰 버킷**(v3 `RATE_PROFILES["live"]=(14.0,3)`)에 들어가야 하며, 스캐너·watch·대사가 같은 앱키를 쓰면 합산이다.
- **앱키 신청 3일 이내**라면 `new3d`(2.0, 1)로 낮춘다. 현재 실전 앱키가 12-05에 교체된 뒤 3주 가까이 지났으므로 해당 없을 가능성이 크지만, 새 키를 만들면 다시 3일 제한이다.

### 6.4 시장 코드·데이터 기준 정합성

- v0 `feed_rest.py`는 `FID_COND_MRKT_DIV_CODE="J"`(KRX)로 현재가·1분봉·일봉을 조회한다. 순위 API도 `J`로 맞춘다. `UN`(통합)이나 `NX`를 쓰면 같은 종목의 등락률·거래대금이 KRX 기준과 달라져 C1 RVOL·C6 +10% 판정이 흔들린다.
- 이슈: 거래량순위 공식 validator는 `J/NX/UN/W`, 등락률 순위 validator는 `J/W/Q`만 허용한다. 등락률 순위는 `NX`를 받지 않는다(공식 예제 코드 기준).
- 전일 종가 정합성: v0는 KIS 실값을 쓰고 네이버 일봉과 ±0.3% 대조(불일치 시 낮은 값·D1 차단). 순위 API의 `prdy_ctrt`는 KIS 기준 전일 종가로 계산되므로 **전일 종가 소스는 계속 KIS 일봉이 기준**이다.

### 6.5 현재 코드와의 접점(변경 없는 설계 메모)

- **재사용 가능(개념)**: `kis-trader-v3/scanner.py`의 `volume_rank_params`·`fluctuation_params`·`volume_power_params`, `TokenBucket`, 오류 분류(`EGW00201`/`EGW00123`/`MCA05918`). 단 v3는 "네트워크를 직접 호출하지 않는 계산 모듈"이고 스캐너 v0는 `kis-intraday-breakout`의 표준 라이브러리 제약을 따른다 → 파라미터 빌더 수준의 사상만 가져오고, 새 코드는 나중에 별도 모듈로.
- **변경이 필요한 곳(후속 작업)**:
  1. `intraday/feed_rest.py`의 `READ_ONLY_TRS`/`READ_ONLY_PATHS`에 순위 TR 3개 추가(조회 전용 원칙 유지).
  2. `config.require_symbol`(468530·445680 화이트리스트) → **동적 유니버스**와 기존 화이트리스트의 공존 설계. v0 안전선은 "화이트리스트 밖 조회·계획 거부"이므로, 스캐너 산출 후보를 별도 admission 파일(예: `state/universe-{day}.json`, gitignore)로 고정하고 그 밖은 여전히 거부하는 구조가 안전하다.
  3. 후보→진입 판단(C1~C9·F1~F7)은 기존 규칙 그대로. 새 데이터 소스는 **유니버스 공급자일 뿐**이며 진입 조건을 바꾸지 않는다.
  4. 유니버스 스냅샷·스캔 로그는 `state/`·`logs/`(gitignore)에만 저장. **공개 저장소에 후보 목록·네이버 원자료를 올리지 않는다**(공개 저장소 규칙·네이버 약관).

### 6.6 리스크 목록

| 리스크 | 영향 | 대응 |
|---|---|---|
| 순위 API 30건·페이지 불가 | 유니버스 누락(특히 중간권 급등주) | 다축 합집합·가격대/등락률 구간 분할, 누락률 교차검증 |
| 모의투자 미지원 | 섀도 환경에서 실전 앱키 필요 | 실전 앱키 **조회 전용**만 사용. 주문 TR·경로는 코드에 없음(기존 v0 `guard`) |
| 실전·모의 토큰 혼용 | 401/EGW00123 등 | prod/vps 토큰 파일 분리, 만료·도메인 확인 |
| 토큰 재발급 폭주 | EGW00133·알림톡 도배 | 토큰 캐시 재사용, 1분 1회 이하 |
| 같은 앱키 유량 경합 | EGW00201 | 단일 토큰 버킷 공유, 스캔 겹침 금지 |
| 제외 코드 사양 불일치 | ETF·스팩이 후보로 오염 | 로컬 종목명·유형 필터 이중화 + 실호출 대조 |
| 신규상장 데이터 이상 | RVOL 분모 0·거래대금 왜곡 | 일봉 이력 부족은 fail-closed(기존 D1/C1) |
| 네이버·다음 약관/robots | 차단·법적 리스크 | 운영 의존 금지, 개인 교차검증만, 저장·게시 금지 |
| NXT·UN 시세 혼재 | 거래대금 누락/불일치 | `J` 고정, 주문 라우팅과 일치 |
| 장전·동시호가 응답 | 전일 값·호가 기준 혼선 | 09:05 이전 스캔 결과는 후보 기록만, 진입은 C9(09:05~14:30) |

### 6.7 권고 아키텍처(3단계, 조사 결론)

1. **스캐너(신규, v0 안 수정)** — 09:00~14:30, 30초 간격. KIS 순위 3종 9콜(기본) → 로컬 필터(가격·보통주·제외) → `state/universe-{day}.json`에 후보와 근거 축(`axes`: `value`, `growth`, `turnover`, `fluct`, `strength`)·순위·값 기록. 후보 TOP 20~30을 `watch`에 공급.
2. **검증** — 매 스캔 후보 수·축별 신규 종목·중복률·필터 탈락 사유를 집계. 주 1회(또는 며칠 1회) 네이버 ranking 전 종목 순위로 **누락률(스캐너 후보 vs 네이버 상위 N 교집합)** 을 점검(수동·개인 조회, 원자료 미보존).
3. **확장** — 누락률이 크면 가격대 분할 20콜(60초 주기) 또는 HTS 조건검색 100건 보완. 두 방법 모두 실측으로 유량·후보 품질을 비교한 뒤 탭오이 설계 보고서·뮤즈 레드팀을 거쳐 확정.

---

## 7. 미확인·실측 필요 항목(집 PC, 실전 앱키로 각 1회)

> 모두 **조회 전용(GET)**, 주문 없음. 각 항목은 응답의 `rt_cd`·`msg_cd`·`output` 길이·첫 행을 로그로 남긴다.

| # | 확인 항목 | 방법 | 통과 기준 |
|---|---|---|---|
| 1 | **모의투자 앱키로 순위 API 동작 여부** | 모의 도메인(`openapivts...:29443`) + 모의 토큰으로 `FHPST01710000` 1회 | 공식 표기대로면 미지원 오류. 성공하면 "공식 미지원"이 현재와 다르다는 뜻 |
| 2 | **실전 앱키 호출 성공** | 실전 도메인 + 실전 토큰으로 거래량순위 1회 | `rt_cd=0`, `output` 30건 내외 |
| 3 | **30건 초과/다음 페이지** | 응답 헤더 `tr_cont` 확인, `"M"`이면 `tr_cont="N"` 재호출 | 페이지가 있으면 30건 한계 완화 |
| 4 | `FID_INPUT_ISCD` 0001/1001 동작 | 거래량순위·등락률순위를 0001, 1001, 0000으로 각 1회 | 0001=코스피, 1001=코스닥만 반환되는지 |
| 5 | `FID_TRGT_EXLS_CLS_CODE` 자릿수·순서 | `000000`, `0000000000`, `0000001101` 3회 비교 | 10자리로 ETF·ETN·SPAC이 빠지는지, 6자리와 차이 |
| 6 | `FID_INPUT_CNT_1` 의미 | 등락률 순위에서 `0`, `10`, `30`, `100` 비교 | 개수인지 누적일수인지, 최대 30인지 |
| 7 | `FID_PRC_CLS_CODE=1` | 등락률 순위 `0`과 `1` 각 1회 | `1`이 전일 종가 대비 `prdy_ctrt` 내림차순인지 |
| 8 | `FID_RANK_SORT_CLS_CODE` `"0"` vs `"0000"` | 각 1회 | 동일 결과인지 |
| 9 | 등락률 순위 `FID_COND_MRKT_DIV_CODE` `NX`/`UN` | 각 1회 | 공식 예제 validator대로 거부되는지 |
| 10 | 응답 지연·장중 갱신 | 장중 09:05~09:10에 거래대금순위 30초 간격 3회 | 응답 시간, `acml_tr_pbmn` 증가 여부 |
| 11 | 장전(08:30~08:50)·동시호가 응답 | 1회 | 전일 값인지 당일 호가인지 |
| 12 | 유량·오류 | 14/s 버킷으로 30콜 연속 | EGW00201 0건, `rt_cd` 검사 |
| 13 | 토큰 발급 제한 | 60초 내 tokenP 재요청 1회 | EGW00133 여부(1분 1회 vs 1초 1건) |
| 14 | 실전 토큰 캐시 도메인 | `kis-protina-curiox/state/token_cache.json`의 토큰이 prod인지 | prod면 그대로 재사용 가능 |
| 15 | 신규상장·거래정지·ETF 포함 여부 | 순위 응답 30건의 종류 분포 | 제외 코드 효과 확인 |
| 16 | 네이버·다음 장중 실시간성(참고) | 장중 1회만 비교(자동 수집 금지) | 지연 체감만 기록 |

---

## 8. 참고 URL·파일

**KIS 공식**
- 공식 예제 저장소: <https://github.com/koreainvestment/open-trading-api> (main, 확인 2026-12-23, 마지막 push 2026-11-30)
  - 거래량순위 예제: `examples_llm/domestic_stock/volume_rank/volume_rank.py`, `chk_volume_rank.py`
  - 등락률 순위 예제: `examples_llm/domestic_stock/fluctuation/fluctuation.py`, `chk_fluctuation.py`
  - 체결강도 상위: `examples_user/domestic_stock/domestic_stock_functions.py` `volume_power` (`FHPST01680000`)
  - 종목조건검색: 같은 파일 `psearch_title`(`HHKST03900300`)·`psearch_result`(`HHKST03900400`), `examples_llm/domestic_stock/psearch_title`, `psearch_result`
  - 모의투자 제공 표: `legacy/README.md`
  - 인증 규칙: `examples_user/kis_auth.py`, `README.md`("토큰 재발급 - 1분당 1회")
- KIS Developers 포털: <https://apiportal.koreainvestment.com/apiservice> (순위분석 카테고리 `apiservice-domestic-stock-ranking`; 상세는 로그인·JS 렌더)
- 유량 공지: 「API 호출 유량 안내 (REST, 웹소켓) (2026.04.20 기준)」 — 저장소 `data/reports/taboi-us-kis-api-spec-20261205.md` §1.6에 URL·수치 기록됨

**저장소 내부 근거**
- `kis-trader-v3/scanner.py` — TR 상수·파라미터 빌더·`RATE_PROFILES`·오류 분류
- `kis-intraday-breakout/intraday/feed_rest.py` — `READ_ONLY_TRS`(4개), 현재가·1분봉 파라미터
- `kis-intraday-breakout/config.example.json` — C1~C9/F1~F7/E1~E7, 가격·상한 설정
- `kis-intraday-breakout/README.md` — v0 안전선·화이트리스트·표준 라이브러리 제약
- `data/reports/taboi-intraday-breakout-track-20261214.md` — 트랙 설계(호출 비용·VWAP·1분봉 30건 한계)
- `data/reports/gptdot-kis-v3-verification-20261205.md` — 거래대금 순위 1회 실호출 30건 수신
- `data/reports/taboi-us-kis-api-spec-20261205.md` §1.6 — 유량·토큰 제한
- `data/reports/taboi-sector-miniapp-ux-20261211.md` — KIS 유량 2차 자료(실전 18/초·모의 1/초) 언급(포털 재확인 필요 메모)

**대안 소스**
- 네이버 신규 내부 ranking API(실측 2026-12-23): `https://stock.naver.com/api/domestic/market/stock/ranking`
- 네이버 robots: <https://stock.naver.com/robots.txt>, <https://finance.naver.com/robots.txt>, <https://m.stock.naver.com/robots.txt>
- 네이버 책임의 한계·고지: <https://policy.naver.com/policy/disclaimer.html>
- 네이버 실시간 시세 보도자료(2011-09-21): <https://navercorp.com/media/pressReleasesDetail?seq=28338>
- 다음 금융(실측): `https://finance.daum.net/api/trend/price_performance` · robots <https://finance.daum.net/robots.txt>
- KRX Data Marketplace OPEN API: <https://openapi.krx.co.kr/contents/OPP/MAIN/main/index.cmd> (공지: 회원제 운영 범위 변경·Open API 서비스 종료 2027-01-29)
- 공공데이터포털 금융위원회_주식시세정보: <https://www.data.go.kr/data/15094808/openapi.do>
- pykrx: <https://github.com/sharebook-kr/pykrx> (PyPI 1.2.10, 2026-11-27; 이슈 #244·#265·#278·#282 — KRX 로그인·차단)
- FinanceDataReader: <https://github.com/FinanceData/FinanceDataReader/wiki/Release-Note-0.9.208> (0.9.208, 2026-12-08; 네이버 리뉴얼 대응·`naver.snap.up()`)
- KIS 제외필터 실측 글(2차): <https://wikidocs.net/457728> (2026-10 실측, `fid_prc_cls_code`·`0000001101`)
- KIS 등락률·거래량 순위 스펙 글(2차): <https://algolab.co.kr/blog/stock-screener-volume-rank-fluctuation-kis-api-2026>
- KIS 포털 거래량순위 문서 캡처(2차, 2024-03): <https://seodeveloper.tistory.com/entry/Spring-Boot-Spring-Boot-%ED%95%9C%EA%B5%AD%ED%88%AC%EC%9E%90%EC%A6%9D%EA%B6%8C-Open-API-KIS-Developers-%ED%99%9C%EC%9A%A9%ED%95%98%EA%B8%B0-1-%EA%B1%B0%EB%9E%98%EB%9F%89%EC%88%9C%EC%9C%84v1%EA%B5%AD%EB%82%B4%EC%A3%BC%EC%8B%9D-047>
- 유량·토큰 2차 재확인: <https://algolab.co.kr/blog/kis-egw00201-rate-limit-fix-2026>, <https://anchorforest.com/posts/kis-api-rate-limit-paper-trading/>

---

### 작성자 메모

- 확정: **KIS 공식 순위 TR 3종·파라미터·모의 미지원 표기·30건 한계(포털 문구)·유량 18/s(실전)·토큰 24h·1분 1회 발급**. **네이버 신규 ranking API·다음 price_performance의 응답 구조와 건수**는 2026-12-23 06시대 1회 실측이다.
- 추정(명시): 스캔 1회 9콜·20콜 조합의 행 수·중복 제거 후 후보 수(100~200), 콜/분 비율표. 실측으로 확정해야 한다.
- 미확인: §7의 16개. 특히 **#1(모의 앱키)·#3(30건 초과)·#5(제외 코드 자릿수)·#6(`FID_INPUT_CNT_1`)** 이 스캐너 설계를 바꿀 수 있다.
- 이 보고서는 **데이터 소스 조사**이며, 스캐너 코드·설정·주문·기존 트랙은 건드리지 않았다.
