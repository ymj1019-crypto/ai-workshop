# 주식 시세·가상추적 — 백엔드

가상 포트폴리오를 기록하고, **공개 시세**를 조회하고, 세 트랙(미국 A 65/35 · 한국장 v3 섀도 · 프로티나 8종목)의 현재 상태를 계산해 돌려주는 Flask 백엔드입니다.

- 실제 계좌·주문 API와 연결되어 있지 않습니다. 모든 숫자는 **가상 기록**입니다.
- 이 앱이 아는 것은 `data/portfolio.json` 과 Google Drive `kis-bridge` 의 읽기 전용 로그뿐입니다. 매매 코드·실계좌를 읽지 않습니다.
- 화면(`index.html`)은 조이 PR #2로 병합됐습니다. Flask를 띄우면 `/` 가 이 화면을 서빙하고, 화면은 `api/portfolio`(기록)와 `api/quote`(공개 시세)를 함께 읽습니다. 시세를 못 받으면 `portfolio.json`의 기록가로 표시합니다. `index.html`이 없으면 `/` 가 API 안내 화면을 띄웁니다.

## 실행

```bash
cd miniapp/stock-tracker
pip install -r requirements.txt
python app.py                     # http://127.0.0.1:5000
PORT=8080 python app.py           # 포트 변경
HOST=0.0.0.0 python app.py        # 같은 네트워크의 휴대폰에서 접속
```

포트폴리오 파일은 기본 **현재 작업 디렉터리의 `data/portfolio.json`** 이고(`STOCK_TRACKER_DATA_DIR`로 바꿀 수 있음), 없으면 12/7 KST 시드로 화면을 채운 뒤 파일로 저장하지 않습니다. 피클 미니앱 백엔드는 요청마다 새로 시작되고 작업 디렉터리가 곧 이 앱의 데이터 폴더라 `__file__` 옆이 아니라 `os.getcwd()/data`를 씁니다. 개인 가상 기록이므로 `.gitignore` 에 넣었습니다. 빈 템플릿을 복사해 쓰면 됩니다.

```bash
mkdir -p data && cp example/portfolio.example.json data/portfolio.json
```

> 시드(`SEED_PORTFOLIO`)는 12/7(월) 실제 상태입니다: 미국 A 65/35는 모의계좌·앱키 발급 전이라 보유 0($7,500 가상금), 국장 v3 섀도는 `DRY_RUN=true` 75회 스캔·실주문 0건, 프로티나 8종목은 모의·섀도 전용 관심종목. 시드는 저장하지 않고, `POST /api/portfolio`로 기록이 생기면 그 파일이 우선합니다.

> GitHub Pages(`https://ymj1019-crypto.github.io/ai-workshop/`)는 정적 호스팅이라 이 Flask 앱을 실행하지 못합니다. 페이지에는 코드·README만 공개되고, 실제 API는 이 앱을 실행한 곳(집 PC, 서버, 피클 미니앱 백엔드)에서 돕니다.

## 엔드포인트

| 메서드 | 경로 | 설명 |
| --- | --- | --- |
| GET | `/api/load` | 미니앱 첫 화면용 초기 데이터(`window.initialData`) — `/api/portfolio`와 같은 내용 + Drive 동기화 요약(`bridge`), 매번 바뀌는 시각 필드 없음 |
| GET | `/api/portfolio` | 가상 포트폴리오 + 세 트랙 상태(`tracks`) |
| POST | `/api/portfolio` | 가상 포트폴리오 저장(전체 교체, JSON 본문) |
| GET | `/api/quote?codes=005930,SPYM` | 공개 시세 조회(콤마 구분, 최대 30개) |
| GET | `/api/health` | 앱 상태·시세 소스 설정 여부 |
| GET | `/healthz` | 아주 가벼운 생존 확인 |
| GET | `/` | `index.html` 있으면 그 화면, 없으면 API 안내 |

모든 `/api/*` 응답은 `Access-Control-Allow-Origin: *` 를 돌려주므로 다른 오리진(로컬 미리보기 등)에서 `fetch` 할 수 있습니다. `flask-cors` 없이 `after_request` 한 줄로 처리합니다.

### `GET /api/portfolio`

```json
{
  "ok": true,
  "exists": true,
  "portfolio": { "currency": "KRW", "cash": 132000, "positions": [...], "tracks": {...}, "updated_at": "..." },
  "tracks": {
    "us_a_65_35": { "...": "..." },
    "kr_v3_shadow": { "...": "..." },
    "protina_8": { "...": "..." },
    "account": { "currency": "KRW", "cash": 132000, "positions_value": { "KRW": 4823840 }, "unpriced_codes": [], "source": "computed" },
    "updated_at": "..."
  }
}
```

`portfolio` 는 파일에 저장된 원본(다시 POST 할 수 있는 형태)이고, `tracks` 는 그 값에서 계산한 결과입니다.

### `POST /api/portfolio`

본문은 전체 포트폴리오입니다. 성공하면 `{ "ok": true, "portfolio": ..., "tracks": ... }`, 형식이 틀리면 `400` 과 `errors` 배열을 돌려줍니다.

```json
{
  "currency": "KRW",
  "cash": 132000,
  "positions": [
    { "code": "005930", "name": "삼성전자", "qty": 10, "avg_price": 71000,
      "last_price": 71500, "track": "kr_v3_shadow", "opened_at": "2026-12-07" },
    { "code": "SPYM", "qty": 56, "avg_price": 86.14, "last_price": 85.71, "track": "us_a_65_35" }
  ],
  "tracks": { "us_a_65_35": { "status": "paper", "selected_asset": "SPYM", "cash": 7500, "currency": "USD" } }
}
```

#### `positions[]` 필드

| 필드 | 필수 | 설명 |
| --- | --- | --- |
| `code` | ✔ | 종목코드(영숫자 1~12자). 6자리 숫자는 국내, 그 외는 미국 티커 |
| `qty` | ✔ | 수량(0보다 큰 숫자) |
| `avg_price` | ✔ | 평균단가(0 이상) |
| `name` | | 표시 이름 |
| `last_price` | | 마지막으로 기록한 가격. 비중·손익 계산에 씀 |
| `track` | | `us_a_65_35` / `kr_v3_shadow` / `protina_8` |
| `opened_at` | | 진입일 `YYYY-MM-DD` (경과일 계산) |
| `stop_price` | | 프로티나 R 배수 계산용 초기 손절가 |

`last_price` 가 없는 종목이 하나라도 있으면 계좌 평가액을 알 수 없으므로 비중은 `null` + `source: "unset"` 이 됩니다(0으로 채우지 않습니다).

#### 트랙 비중의 계산 범위

비중은 **트랙별 범위**로 계산합니다: `track` 이 그 트랙인 보유 종목 + 그 트랙의 `cash`. 두 트랙이 계좌 현금 하나를 나눠 쓰면 이중 계산이 되므로, 트랙 블록에 `cash`·`currency`를 적기를 권장합니다.

- `tracks.<id>.cash` 가 있으면 그 값을 씁니다(`cash_source: "recorded"`).
- 없으면 최상위 `cash` 를 쓰되(`cash_source: "account-fallback"`), **통화가 트랙과 다르면 비중을 계산하지 않고 `null`** 로 둡니다.
- 그 트랙에 대한 기록(보유 종목·현금·상태·선택 자산 등)이 하나도 없으면 0%를 만들지 않고 `null` + `reason: "이 트랙에 대한 기록이 없습니다"` 를 돌려줍니다.
- 6자리 코드는 원화, 그 외 티커는 달러로 봅니다. 한 트랙 안에 두 통화가 섞이면 비중은 `null` 입니다.
- 계좌 요약(`account`)은 통화별 평가액만 내고, 서로 다른 통화를 더한 총액은 만들지 않습니다.

## 트랙 상태 계산 규칙

응답의 `tracks` 는 **기록된 값 + 순수 계산**만 씁니다. 실제 매매 상태(킬스위치 통과, 당일 신호 등)는 파일에 적힌 값을 그대로 전달하고, 없으면 `null` + `sources` 의 해당 경로가 `"unset"` 입니다. 각 트랙의 `unset` 배열에도 같은 경로가 나열됩니다. `sources` 값은 `recorded`(파일에 기록됨) / `computed`(순수 계산) / `rule`(전략 고정값) / `unset`(데이터 없음) 중 하나입니다. 기록이 없는 트랙은 비중을 0으로 채우지 않고 `null` 로 둡니다.

### `us_a_65_35` — 미국 A 65/35

| 필드 | 계산 |
| --- | --- |
| `selected_asset` | 기록값(예: `SPYM`). 월말 M12 선택 결과를 적는 자리 |
| `target` | 위험 0.65 : 안전 0.35, 밴드 5%p (기록이 있으면 그 값) |
| `current.risky_weight` | 트랙 안에서 `safe_asset` 이 아닌 종목의 평가액 ÷ 트랙 평가액 |
| `current.safe_weight` | 트랙 안에서 `safe_asset`(기본 `SGOV`) 평가액 ÷ 트랙 평가액 |
| `current.cash_weight` | 트랙 현금 ÷ 트랙 평가액 |
| `drift_pp` | `(현재 위험비중 − 목표 0.65) × 100` |
| `band_exceeded` | `|drift_pp| > band_pp` (기본 5%p 초과 여부) |
| `next_decision_date` | 기록값이 없으면 이번 달 마지막 평일을 계산(공휴일 미반영) |
| `status` / `status_label` | 기록값(`ready`/`paper`/`shadow`/`paused`/`done`)과 한국어 표기 |

### `kr_v3_shadow` — 한국장 v3 섀도

| 필드 | 계산 |
| --- | --- |
| `dry_run` / `badge` | 기록값. `true` 면 `DRY_RUN` 배지 |
| `kill_switch_passed` | **기록값만** 전달(계산하지 않음) |
| `holdings[]` | `track` 이 `kr_v3_shadow` 인 보유 종목 |
| `stop_price` | `avg_price × 0.93` (−7% 규칙) |
| `take_profit_price` | `avg_price × 1.20` (+20% 규칙) |
| `pnl_pct` | `(last_price − avg_price) ÷ avg_price × 100` |
| `held_business_days` | `opened_at` 부터 오늘까지 평일 수 |
| `exit_remaining_days` | `60 − held_business_days` (최소 0), `exit_due` 는 60일 도달 여부 |
| `signals.A/B/C` | 기록값(`signal`, `no_entry_reason`) 그대로. 없으면 `source: "unset"` |

### `protina_8` — 프로티나 8종목

| 필드 | 계산 |
| --- | --- |
| `badge` | `모의·섀도 전용` 고정 |
| `filters.market.kosdaq_above_ma60` | `kosdaq_close > kosdaq_ma60` (둘 다 기록됐을 때만) |
| `filters.stock_alignment_passed` / `overheat_passed` | **기록값만** 전달 |
| `holdings[].r_multiple` | `(last_price − avg_price) ÷ (avg_price − stop_price)` |
| `breakeven_at_1r` / `half_profit_at_2r` | R 배수 1.0 / 2.0 도달 여부(도달만 계산, 적용 여부는 기록값) |
| `exit_remaining_days` | `exit_days`(기본 20) − 평일 경과일 |

경과일은 **평일(월~금) 기준**이며 한국장 공휴일은 반영하지 않습니다(`day_count_basis: "business-days-weekday-only"`). 휴장일 보정이 필요하면 기록 단계에서 별도 값을 넣어야 합니다.

## 시세 조회

### 소스

| 구분 | 소스 | 쓰는 필드 |
| --- | --- | --- |
| 국내 6자리 코드 | 네이버 polling API `https://polling.finance.naver.com/api/realtime/domestic/stock/{코드},{코드}` | `datas[]` 의 `itemCode`·`stockName`·`closePriceRaw`·`compareToPreviousClosePriceRaw`·`fluctuationsRatioRaw`·`marketStatus` |
| 그 외 티커(SPYM, QQQM, SGOV 등) | Yahoo chart API `https://query1.finance.yahoo.com/v8/finance/chart/{티커}?interval=1d&range=1d` (`User-Agent` 필수) | `chart.result[0].meta` 의 `regularMarketPrice`·`chartPreviousClose`·`regularMarketChangePercent` |

- 6자리 숫자 코드는 네이버, 나머지는 Yahoo로 자동 라우팅합니다(`CompositeProvider`).
- Yahoo는 `query1` 이 429 등으로 막히면 `query2` 로 한 번 더 시도합니다.
- 네이버 응답의 `closePrice` 같은 표시용 문자열 대신 `*Raw` 숫자 필드를 우선 씁니다. **소스가 준 값을 그대로 쓰고 임의 보정하지 않습니다.**
- 캐시는 **종목별 20초 TTL**(`STOCK_TRACKER_QUOTE_TTL`), 요청 타임아웃은 기본 4초(`STOCK_TRACKER_QUOTE_TIMEOUT`)입니다.

### `GET /api/quote` 응답

```json
{
  "ok": true,
  "source": "naver+yahoo",
  "configured": true,
  "ttl_seconds": 20,
  "fetched_at": "2026-12-07T18:10:00+09:00",
  "quotes": [
    { "code": "005930", "name": "삼성전자", "price": 186500, "change": -2300, "change_pct": -1.22,
      "currency": "KRW", "exchange": "코스피", "market_status": "OPEN",
      "as_of": "2026-12-07T18:01:00.132259+09:00", "source": "naver", "cached": false },
    { "code": "SPYM", "price": 85.71, "change": -1.29, "change_pct": -1.483,
      "currency": "USD", "exchange": "NYSEArca", "source": "yahoo", "cached": false }
  ],
  "errors": []
}
```

- 일부 종목만 실패하면 성공한 시세와 함께 `errors` 에 사유가 들어갑니다.
- 전부 실패하면 `502 { "ok": false, "error": "...", "source": "naver+yahoo" }`.
- `change` 는 네이버는 제공값, Yahoo는 `regularMarketPrice − chartPreviousClose` 로 계산하며 `change_source` 로 구분합니다.
- 시세 소스를 끄면(`STOCK_TRACKER_QUOTE_PROVIDER=unconfigured`) `503 { "ok": false, "source": "unconfigured" }` 를 돌려줍니다.
- `STOCK_TRACKER_QUOTE_PROVIDER=sample` 은 **실제 시세가 아닌** UI 개발용 가짜 값이며, 응답 `source` 가 `sample` 로 나갑니다.

### 실제 호출 확인 (2026-12-07 18:01~18:04 KST, 이 저장소 작업 환경)

| 요청 | 결과 |
| --- | --- |
| 네이버 `005930,000660` | HTTP 200. `005930` 삼성전자 186,500원, 전일 대비 −2,300, −1.22%, `marketStatus: OPEN` |
| Yahoo `query1` SPYM (18:01 첫 시도) | HTTP **429 Too Many Requests** (일시적 레이트 리밋) |
| Yahoo `query2` SPYM / QQQM / SGOV | HTTP 200. SPYM 85.71 USD(−1.483%), QQQM 269.52, SGOV 100.47 |
| **앱 경유** `GET /api/quote?codes=005930,000660,SPYM,QQQM,SGOV` (18:04) | **HTTP 200, 0.68초, 5종목 모두 반환, `errors: []`** — 네이버 2건(삼성전자 186,500 / SK하이닉스 1,236,000) + Yahoo 3건(SPYM 85.71 / QQQM 269.52 / SGOV 100.47) |

`query1` 이 429를 내면 `query2` 로 한 번 더 시도하도록 되어 있어, 위처럼 한쪽이 막혀도 같은 응답을 받았습니다. Yahoo `as_of` 는 마지막 정규장 시각(주말·개장 전에는 직전 금요일 값)입니다.

## Google Drive kis-bridge 동기화

집 PC의 한국장 섀도·미국 모의 기록을 Google Drive 에서 읽어 트랙 상태에 자동 반영합니다. 실제 계좌·주문과는 무관한 **읽기 전용** 경로입니다.

| 폴더 | Drive ID | 읽는 파일 |
| --- | --- | --- |
| `kis-bridge/kr-shadow` | `1CTQ_QuUCk-MrGdd_khy7EGQlNJzVfcgB` | 최신 `kr-shadow-YYYY-MM-DD.jsonl` 1개 |
| `kis-bridge/us-paper` | `1-FtJQm4_pnid5ZvO4qS5l-FAtuldbjnb` | 최신 `*.jsonl` / `*.json` 1개(있을 때만) |

- 읽기는 `gog --readonly drive ls|download` 로 한다. 한 번 동기화에 gog 호출은 최대 4회(폴더별 `ls` 1 + `download` 1)이고, 한 요청에 8회까지 허용된 백엔드 한도 안이다.

### 백엔드는 파일을 내려받을 수 없다 → 사본(staging)

피클 미니앱 백엔드는 런타임 규칙상 `gog ... --out`(파일 쓰기)이 거부된다(`backend_origin_readonly`). 그래서 역할을 나눈다.

- **백엔드(`app.py`)**: `gog drive ls` 로 최신 파일을 확인하고, 데이터 폴더의 사본(`data/kis-bridge/<파일명>`, `manifest.json` 에 파일 id·수정시각)을 읽어 파싱한다. 사본이 Drive 파일과 같으면 내려받기를 시도하지 않는다. 내려받기가 거부되어도 사본이 있으면 `stale` 로 표시하고 계속 응답한다.
- **`sync_bridge.py`(백엔드 밖에서 실행)**: `gog drive ls` + `gog drive download` + 파싱·캐시 쓰기를 한 번에 한다. 미니앱 데이터 폴더는 기본 `--data-dir /workspace/.mini-apps/aec2823a-56f1-4277-b59a-98904f054425/data` 이고, `--print-json` 으로 결과를 JSON 한 줄로 낸다. 성공 0, 실패 1.

```bash
cd miniapp/stock-tracker
python3 sync_bridge.py --print-json        # 기본 미니앱 데이터 폴더로 동기화
python3 sync_bridge.py --data-dir ../data  # 다른 폴더(개발용)
```

사본을 새로 받아 주는 주기 실행은 예약 작업 `🔄 미니앱 kis-bridge 동기화`(평일 09:40·12:30·15:50, 집 PC가 Drive 로 내보내는 09:15·12:10·15:35 직후)가 맞는다. 그 실행이 없으면 새 날짜 로그가 와도 앱은 마지막 사본을 `stale` 로 보여 준다.
- 결과는 `data/kis_bridge_cache.json` 에 남겨 **TTL 300초**(`STOCK_TRACKER_KIS_SYNC_TTL`) 동안 재사용한다. 같은 파일(`file_id` + `modifiedTime`)이면 다시 내려받지 않는다. 내려받은 원본은 `data/kis-bridge/` 에 둔다.
- `kr-shadow` 로그에서 마지막 `scan`(순위 행·매핑 종목·이력 통과 수)과 `paper_compare`(A·B·C 가상 진입/청산/보유/차단 수, `dry_run`)를 뽑아 `kr_v3_shadow` 의 `signals`·`as_of`·`dry_run` 에 반영하고, 자세한 집계는 트랙의 `bridge` 필드에 남긴다. 로그에 없는 값(킬스위치·현금)은 파일·시드 기록을 그대로 둔다.
- `us-paper` 에 파일이 있으면 `us_a_65_35` 의 현금·통화·상태·선택 자산·목표 비중 등 요약 필드만 반영하고, 없거나 읽지 못하면 시드를 유지한다.
- gog 실패·시간 초과에도 **`/api/load` 는 항상 200** 이다. 직전 캐시 → 시드 순으로 응답하며, 실패 직후 60초(`STOCK_TRACKER_KIS_SYNC_RETRY`)는 재시도하지 않는다.
- 사본이 Drive 최신 파일보다 낡으면(`stale: true`) 마지막 사본으로 응답하고 `/api/health` 의 `bridge.errors` 에 사유를 남긴다.
- `load` 응답의 `bridge` 에는 Drive 내용에서 나온 값만 넣는다(동기화 시각·오류 같은 매번 바뀌는 값 없음). 그래야 `window.initialData` 비교가 불필요한 새로고침을 요청하지 않는다. 동기화 상태·오류는 `/api/health` 의 `bridge` 에서 본다.

## 환경변수

| 이름 | 기본값 | 설명 |
| --- | --- | --- |
| `PORT` | `5000` | 실행 포트 |
| `HOST` | `127.0.0.1` | 바인드 주소 |
| `STOCK_TRACKER_DATA_DIR` | `./data` | 포트폴리오 JSON 폴더 |
| `STOCK_TRACKER_QUOTE_PROVIDER` | `auto` | `auto`(네이버+Yahoo) / `unconfigured` / `sample` / `naver` / `yahoo` |
| `STOCK_TRACKER_QUOTE_TTL` | `20` | 종목별 캐시 TTL(초) |
| `STOCK_TRACKER_QUOTE_TIMEOUT` | `4` | 시세 요청 타임아웃(초) |
| `STOCK_TRACKER_YAHOO_HOST` | (없음) | Yahoo 호스트 override |
| `STOCK_TRACKER_KIS_BRIDGE` | `1` | kis-bridge 동기화 on/off (`0` 이면 끔) |
| `STOCK_TRACKER_KIS_SYNC_TTL` | `300` | kis-bridge 캐시 TTL(초) |
| `STOCK_TRACKER_KIS_SYNC_RETRY` | `60` | 동기화 실패 뒤 재시도 최소 간격(초) |
| `STOCK_TRACKER_KIS_SYNC_BUDGET` | `7.5` | 한 요청에서 동기화에 쓸 최대 시간(초) |
| `STOCK_TRACKER_KIS_LS_TIMEOUT` | `4` | `gog drive ls` 타임아웃(초) |
| `STOCK_TRACKER_KIS_DL_TIMEOUT` | `6` | `gog drive download` 타임아웃(초) |
| `STOCK_TRACKER_GOG_BIN` | `gog` | gog 실행 파일 경로 |

키·토큰·계좌 정보는 **저장소에 커밋하지 않습니다.** 현재 두 소스는 키가 필요 없고, 다른 소스로 바꿀 때만 환경변수로 값을 넣습니다(이름 예시: `STOCK_TRACKER_QUOTE_API_KEY`).

## 테스트

```bash
cd miniapp/stock-tracker
python -m unittest discover -s tests -v
```

네트워크 없이 도는 테스트입니다(파싱·저장·계산·에러 경로, Drive 동기화는 gog 를 가짜로 바꿔 검증). 실제 시세·Drive 호출은 위 표처럼 수동으로 확인했습니다.

## 안전선

- 실제 주문·모의주문 API 호출, 실계좌 접근, 키 발급 없음.
- `kis-trader-v3/`, `kis-us-dual-mom/`, `kis-trader-upgrade/`, `data/handoff.md`, 12/7 한국장 섀도 설정은 건드리지 않습니다.
- 이 앱의 숫자는 모두 가상 기록이며 투자 판단 근거가 아닙니다.
