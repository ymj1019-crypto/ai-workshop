# 주도섹터 모닝 브리핑 — 독립 웹 버전 (GitHub Pages)

피클 미니앱 없이 **일반 브라우저·모바일 웹에서 그대로 동작하는** 주도섹터 모닝 브리핑 + 가상매수/가상잔고 화면입니다.

- 공개 주소: **https://ymj1019-crypto.github.io/ai-workshop/sector-briefing/**
- 원본 미니앱(`miniapp/sector-briefing/`)은 **한 줄도 수정하지 않았습니다.** 이 폴더는 웹 호스팅용 사본·확장입니다.
- 실제 주문은 하지 않습니다. 가상매수는 기록용이며 모든 잔고는 방문자 브라우저 안에만 저장됩니다.

---

## 1. 폴더 구조

```
sector-briefing/
├── index.html                 # 화면 (진입점)
├── assets/
│   ├── styles.css             # 미니앱과 동일한 디자인 토큰·컴포넌트 + 웹 버전 추가분
│   ├── core.js                # 순수 로직(호가단위·잔고계산·주문·백업·프록시 URL) — 의존성 없음
│   └── app.js                 # 화면 렌더·이벤트·localStorage·프록시 연결
├── data/
│   ├── briefing.json          # ★ 매일 갱신하는 원본 데이터
│   └── briefing.js            # briefing.json 에서 자동 생성되는 오프라인 fallback
├── worker/
│   ├── cloudflare-worker.js   # 시세·검색 CORS 프록시 (Cloudflare Worker)
│   └── wrangler.toml          # 배포 설정(허용 오리진·캐시 TTL)
├── tools/
│   └── build-data.js          # briefing.json → briefing.js 생성/검증
└── tests/
    └── run-tests.js           # 문법·로직·데이터·Worker 단위테스트 (의존성 없음)
```

배포는 별도 빌드가 필요 없습니다. `main` 브랜치에 올라가면 GitHub Pages(저장소 루트, `/` 서빙)가
`/ai-workshop/sector-briefing/` 경로로 그대로 서비스합니다.

---

## 2. 매일 브리핑 갱신 (07:50 스케줄에 맞추기 좋은 형태)

화면 데이터는 전부 `data/briefing.json` 한 파일에서 나옵니다.

```jsonc
{
  "version": 1,
  "updatedAt": "2026-12-11T08:05:00+09:00",
  "defaultDate": "2026-12-11",
  "briefings": [
    {
      "date": "2026-12-11",
      "label": "2026-12-11 (금)",
      "cutoff": "12.11(금) 장중·장전 반영 · TOP 7",
      "mood": "경계 · 하락 출발 예상",
      "moodClass": "badge-neg",              // badge-pos | badge-neg | badge-neu | badge-warn
      "overview": "간밤 뉴욕증시는 ...",
      "indices": [{ "name": "나스닥", "val": "23,334.34", "chg": "-3.03%", "cls": "neg" }],
      "sectors": [
        {
          "rank": 1,
          "name": "AI 반도체 · 브로드컴 밸류체인",
          "sentiment": "변동성 주의",
          "sentimentCls": "badge-neg",
          "thesis": "섹터 논리 2~3문장",
          "lead": {
            "code": "005930", "name": "삼성전자",
            "price": "180,300원", "numPrice": 180300,     // numPrice 는 프록시 미연결 시 기준가
            "chg": "-3.53% (프리)", "chgCls": "neg",
            "note": "수급·근거 한 줄"
          },
          "peers": [ { "code": "000660", "name": "SK하이닉스", "price": "1,206,000원", "numPrice": 1206000, "chg": "-4.89% (프리)", "chgCls": "neg", "note": "..." } ],
          "links": [ { "label": "트레이더AI 장전 시황", "url": "https://..." } ]
        }
      ],
      "news": [ { "title": "헤드라인", "meta": "미국 마감 · 12/11 오전", "url": "https://..." } ]
    }
  ]
}
```

**갱신 절차**

1. `data/briefing.json` 의 `briefings` 배열에 오늘 날짜 항목을 추가(또는 교체)합니다. 과거 날짜를 남기면 상단 날짜 탭에서 다시 볼 수 있습니다.
2. fallback 사본을 다시 만듭니다.
   ```bash
   cd sector-briefing
   node tools/build-data.js          # data/briefing.js 재생성 + 스키마 검증
   node tools/build-data.js --check   # 두 파일이 어긋나면 exit 1 (검증용)
   ```
3. 커밋·푸시. (Pages 반영까지 보통 30초~1분)

`briefing.js` 는 `briefing.json` 을 fetch 하지 못하는 상황(오프라인·정적 캐시 문제)에서도
화면이 비지 않도록 같은 데이터를 내장한 파일입니다. **직접 수정하지 말고 항상 `build-data.js` 로 생성**하세요.
JSON 만 고치고 `briefing.js` 를 안 고쳐도 화면은 최신 JSON 을 먼저 읽으므로 동작하지만,
`--check` 가 어긋남을 알려줍니다.

---

## 3. 실시간 시세 — Cloudflare Worker 프록시

### 왜 필요한가

GitHub Pages 는 정적 호스팅이라 네이버 금융 API(`polling.finance.naver.com`, `ac.stock.naver.com`)를
브라우저에서 직접 부르면 **CORS 로 차단**됩니다. Worker 가 대신 호출하고 허용한 사이트에만
CORS 헤더를 붙여 돌려줍니다. 서버·DB·토큰은 필요 없고 무료 플랜(1일 10만 요청)으로 충분합니다.

### 배포 (CLI)

```bash
cd sector-briefing/worker
npx wrangler login
npx wrangler deploy
# → https://sector-briefing-quote-proxy.<계정>.workers.dev
```

### 배포 (대시보드)

1. Cloudflare 대시보드 → **Workers & Pages → Create → Worker**
2. `cloudflare-worker.js` 내용을 붙여넣고 Deploy
3. **Settings → Variables** 에서 필요하면 `ALLOWED_ORIGINS` 수정

### 환경 변수

| 변수 | 기본값 | 설명 |
| --- | --- | --- |
| `ALLOWED_ORIGINS` | `https://ymj1019-crypto.github.io` 외 localhost 4종 | CORS 를 허용할 오리진(쉼표 구분). `*` 는 전체 허용(권장하지 않음) |
| `QUOTE_TTL` | `15` | 시세 캐시 초 (초당 요청 폭주 방지) |
| `SEARCH_TTL` | `300` | 종목 검색 캐시 초 |

자기 도메인으로 Pages 를 쓰거나 로컬에서 열어 볼 때는 `ALLOWED_ORIGINS` 에 그 주소를 추가하세요.
(예: `http://localhost:8080` 은 기본 포함)

### 엔드포인트

| 경로 | 응답 |
| --- | --- |
| `GET /health` | `{ ok, service, time, upstream, allowedOrigins }` |
| `GET /quotes?codes=005930,000660` | `{ ok, quotes: { "005930": { code, name, price, diff, ratio, ratioNum, open, high, low, marketStatus, tradedAt } }, cached }` |
| `GET /search?q=삼성전자` | `{ ok, items: [{ code, name, market }] }` |
| `OPTIONS *` | CORS preflight (204) |

- 허용되지 않은 `Origin` 은 **403 `origin_not_allowed`** 로 거절합니다.
- 종목 코드는 `^\d{6}$` 만 통과, 요청당 최대 60종목(25종목씩 청크 호출).
- 캐시는 Cache API + 메모리 이중화이며, 캐시가 실패해도 응답에는 영향이 없습니다.

### 웹 화면에서 연결

1. 화면 우측 상단 **설정** → **고급 연결 설정**(접기/펼치기) → 시세 주소 입력 → **저장** (저장 시 자동으로 연결 테스트)
2. 또는 URL 로 바로 지정: `https://ymj1019-crypto.github.io/ai-workshop/sector-briefing/?proxy=https://sector-briefing-quote-proxy.계정.workers.dev`
3. 연결 해제는 같은 화면의 **연결 해제**

프록시 주소는 `localStorage` 의 `sbw.settings.v2` 에만 저장되며 외부로 전송되지 않습니다.
Worker 를 거치지 않고 다른 서버로 시세를 보내는 경로는 없습니다.

### 프록시 미연결 fallback

프록시가 없거나 응답이 실패해도 화면은 **깨지지 않습니다.**

| 상태 | 배지 | 가격 표시 |
| --- | --- | --- |
| 프록시 미연결 | `실시간 시세 연결 안 됨 · 기준가 표시` | 오늘 브리핑의 `numPrice` 기준가, 없으면 `price` 문구 |
| 연결됐지만 실패 | `시세 연결 실패 · 기준가 표시` | 위와 동일 + 실패 사유 표시 |
| 한 번이라도 성공 | `마지막 저장 시세 (시각)` | 마지막으로 받은 시세(7일 보관) |
| 정상 | `실시간 시세` | 실시간 시세 + 시·고·저 |

각 종목 옆 태그(`실시간` / `저장 시세` / `수동` / `기준가`)로 어떤 가격인지 바로 구분됩니다.
시세가 없는 종목은 매수 모달에서 **지정가를 직접 입력**할 수 있고, 보유 종목은 `현재가 저장` 버튼으로
직접 가격을 넣어 평가액을 갱신할 수 있습니다. 검색도 프록시가 없으면 **6자리 코드 직접 입력**으로 대체됩니다.

---

## 4. 다중 사용자 가상잔고 (localStorage)

방문자마다 **자기 브라우저에만** 잔고가 저장됩니다. 서버·계정·로그인이 없습니다.

- 저장 위치: `localStorage["sbw.store.v2"]` (계좌 전체) / `sbw.settings.v2` (프록시·마지막 탭) / `sbw.quotes.v1` (마지막 시세)
- **계좌 분리·전환**: 같은 브라우저에서도 `설정 → 새 계좌 추가` 로 계좌를 나눌 수 있습니다.
  (예: 내 계좌 / 배우자 계좌 / 모의 계좌) 상단 `가상계좌` 셀렉트와 **가상잔고 탭 맨 위의 계좌 전환 칩**으로 즉시 전환합니다.
  계좌마다 고유 포인트 색·배지가 자동 배정되어, 전환하면 계좌명·배지 색·시드·보유 종목 수·평가손익이 한 번에 바뀝니다.
- **내역 보관**: `내역 파일로 저장` 으로 파일을 받고, `내역 파일 불러오기` 로 다른 기기에서 그대로 복원합니다.
  저장한 파일에는 모든 계좌와 보유·청산 내역이 들어 있습니다.
- **초기 시드/기본 매수금**: 가상잔고 탭에서 기초 시드 1,000만/3,000만/5,000만/1억 원, 기본 매수금 100만/300만/500만/1,000만 원 중 선택.
  기초 시드는 `직접 입력`으로 `20,000,000`처럼 천자리 쉼표를 넣어 원하는 금액으로 바꿀 수 있습니다(10만 원~100억 원).
  가상매수 모달의 금액 버튼도 같은 100만/300만/500만/1,000만 원 + 가용 전액으로 맞춰져 있습니다.
- **오류 방어**
  - 저장값이 깨졌으면 파싱 실패 시 원본을 `sbw.store.v2.broken.<시각>` 으로 보관하고 새 계좌로 복구 + 상단 배너 안내
  - 구버전 형식(`{config, positions}`)은 자동으로 새 스키마로 마이그레이션
  - 저장 공간 부족·시크릿 모드에서는 배너로 알리고 내역 파일 저장을 안내
  - 잔고보다 큰 주문, 0원/0주, 잘못된 코드, 호가단위 불일치 경고를 모두 화면에서 처리

> 브라우저 저장값은 사이트 데이터 삭제·기기 변경 시 사라집니다. 중요한 기록은 내역 파일로 백업하세요.

---

## 5. 검증

```bash
cd sector-briefing
node tests/run-tests.js
```

- 호가단위·금액 포맷·잔고 계산·매수/병합/청산·프로필 분리·백업/복원·프록시 URL 생성 등 **로직 단위테스트**
- `index.html` / `assets/*.js` / `tools/*.js` **문법 검사**(`node --check`), Worker ESM 문법 검사
- 브리핑 JSON 스키마 + `briefing.js` 동기화 검사
- 정적 검사: `prompt:` 브리지·`api/` 호출·`X-User` 헤더가 남아 있지 않은지, `app.js` 가 참조하는 DOM id 가 `index.html` 에 모두 있는지
- Worker 동작 테스트(fetch 스텁): 시세 정규화, 캐시 적중 시 업스트림 재호출 없음, 오리진 허용/거부(403), preflight(204), POST 거부(405)

---

## 6. 안전선

- `kis-trader-v3/`, `kis-us-dual-mom/`, `us-swing-backtest/`, `kis-protina-curiox/`, `miniapp/sector-briefing/` 및 섀도 설정은 **수정하지 않습니다.**
- 이 폴더는 정적 파일만 담습니다. API 키·계좌·토큰 등 비밀값을 넣지 마세요. (저장소는 public 입니다)
- Worker 프록시는 인증이 없는 공개 주소입니다. 허용 오리진 제한 + 캐시 TTL 로 오남용을 줄이지만,
  필요하면 Cloudflare Rate Limiting 규칙이나 Worker 의 `ALLOWED_ORIGINS` 축소로 조이세요.
