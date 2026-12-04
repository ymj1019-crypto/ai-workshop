# 탭오이 보고서 | 2026-12-04 ai-workshop 모바일 결정 모달 UI 수정 · 사이트맵(IA) 개선 제안

`repos/ai-workshop`의 현황판(`index.html`, 70.3 스테이지 v2)을 **모바일 우선**으로 점검했습니다. ① `대표 · 최종 결정` 모달에서 선택지 번호 배지가 뭉개지던 문제를 고치고, ② 지금 화면 구조를 그대로 읽어 실제 코드에 걸맞은 IA/UX 개선안 5건을 정리했습니다.

- 작성: 탭오이 (개인 비서 · 일정/정리)
- 점검 기준: 2026-12-04 23:00 KST, `origin/main` 최신 (`index.html` 1,950줄)
- 검증 뷰포트: 390×844 (iPhone 14/15 계열), 360×800 (갤럭시 소형)
- 이 문서는 공개 저장소 문서이므로 이름·연락처·이메일·주소·계좌·키 등 개인정보는 담지 않았습니다.

## 0. 결론 요약

| 항목 | 결과 |
|---|---|
| 모바일 선택지 번호 배지 잘림 | **수정 완료.** 18×18px 고정 박스 + 글자 10px이 좁은 화면에서 눌려 `)` 처럼 보이던 것을, 22×22px 고정·`flex:0 0 22px`·`inline-flex` 중앙 정렬·`white-space:nowrap`으로 바꿔 숫자(1·2·3)가 항상 온전히 보이게 했습니다. |
| 모달 안 마커 불일치 | **수정 완료.** 같은 안건인데 섹션 카드는 `1·2·3`, 모달은 `›`(화살표)로 달랐습니다. 모달도 섹션과 같은 번호 배지로 통일했습니다. |
| `이 안건 그대로 전달하기` vs 선택지 위계 | **수정 완료.** 모달·섹션 모두 `① 안건 전체를 그대로 지시하기` / `② 아래 선택지 중 하나를 골라 지시하기` 라벨과 설명을 붙여 두 버튼의 역할을 구분했습니다. |
| IA 개선안 | **5건 제안**(섹션 점프 내비, 결정 카드 공용화·딥링크, 보고서 해시 라우팅·뒤로가기, 보드 모바일 탭, 보고서 목록 더 보기). 전부 현재 HTML 구조에 바로 얹을 수 있는 범위입니다. |
| 남은 판단 | 개선안은 **제안 단계**입니다. 실제 적용은 대표 결정(우선순위) 후 진행하는 것이 맞습니다. |

## 1. 모바일 결정 모달 수정

### 1-1. 증상

390px 폭에서 `대표 · 최종 결정` 명패를 열면, 선택지 왼쪽의 작은 사각 배지가 **폭이 눌린 세로 캡슐**로 그려져 숫자가 보이지 않고 `)` 처럼 읽혔습니다. 같은 안건을 페이지의 `대표 결정이 필요한 안건` 섹션에서 보면 `1·2·3`이 정상으로 보이므로, **같은 내용이 화면에 따라 다르게 보이는 상태**였습니다.

### 1-2. 원인

- 배지 스타일이 `.opt .k{ width:18px; height:18px; font-size:10px; display:grid; place-items:center }`로 **작은 고정 크기**였고, `min-width`·`flex-basis`·`white-space` 지정이 없었습니다.
- 모달 쪽 마크업은 `1·2·3` 대신 `›` 문자를 넣고 있었습니다(`openLead()`). 섹션 카드(`renderDecisions()`)와 **렌더링 코드가 따로** 있어 한쪽만 고쳐지고 한쪽은 예전 모양으로 남았습니다.
- 좁은 폭에서 선택지 한 줄에 `배지 + 제목 + 추천 칩 + "문구 복사"`가 모두 들어가려다 제목이 두 줄로 접히고, 배지는 시각적으로 가장 먼저 뭉개졌습니다(폰트 확대·텍스트 자동 조정이 켜진 기기에서 특히 두드러짐).

### 1-3. 수정 내용

배지를 "고정 크기 + 절대 줄어들지 않음 + 가운데 정렬"로 못 박았습니다.

```css
.opt .k{
  flex:0 0 22px; width:22px; min-width:22px; height:22px; padding:0; box-sizing:border-box;
  display:inline-flex; align-items:center; justify-content:center;
  border-radius:7px; font-family:var(--mono); font-size:11px; font-weight:700; line-height:1;
  font-variant-numeric:tabular-nums; text-align:center; white-space:nowrap; overflow:visible;
  -webkit-text-size-adjust:100%; text-size-adjust:100%;
}
```

- 모달 선택지도 섹션과 **같은 번호 배지(1·2·3)** 로 통일하고, `aria-label`을 붙였습니다.
- 좁은 화면(≤430px)에서는 선택지의 `문구 복사` 라벨을 숨겨(`.opt .copy{display:none}`) 한 줄에 제목이 들어가게 했습니다. 복사 동작은 그대로이고, 목록 아래 안내문(`누르면 전달 문구가 복사됩니다`)이 역할을 대신합니다.
- 모달 안 안건은 `mini-row`(배지=AI 이름 + 본문에 버튼 여러 개) 대신 **카드형 `.lead-dec`** 로 바꿔, 안건 제목·요약·선택지를 세로로 읽기 좋게 정리했습니다.

### 1-4. 위계 정리(① / ②)

| 위치 | 이전 | 이후 |
|---|---|---|
| 모달 | `↗ 이 안건 그대로 전달하기` 아래 `› 선택지` 3개가 같은 크기로 나열 | `① 안건 전체를 그대로 지시하기` + 안내문 → 버튼 / `② 아래 선택지 중 하나를 골라 지시하기` → 번호 버튼 3개 |
| 섹션 카드 | `이 안건 그대로 전달하기` → `또는 답을 고르기` | `① 안건 전체를 그대로 지시하기` → `② 또는 아래 선택지 중 하나 고르기` |

두 곳 모두 **"전체를 그대로 지시"가 먼저, "선택지로 지시"가 다음**이라는 같은 순서를 쓰게 했습니다.

## 2. 현재 사이트 구조 (2026-12-04 기준 실제 DOM)

```
/ (index.html)
├─ 히어로 스테이지  #stage          100svh · 배경 3구간 자동 전환
│  ├─ 상단 바        .stage-top     로고 · KST 시계 · 테마 · 새로고침 · 배경정지
│  ├─ 부스 4개       #booths        자동매매 v3 / OCI 오사카 / 무극 Y700 / 인수인계
│  ├─ 캐릭터 5명     #roster        오이·탭오이·무극이·점점·인스팅트 → AI 상세 모달
│  ├─ 요약 4칩       #heroStats     진행 중 · 결정 대기 · 완료 · 예약 일정
│  └─ 독             #dock          👑 대표 · 최종 결정 명패(1개) → 결정 모달
├─ 대시보드         #main
│  ├─ 서브내비        .subnav       sticky · AI 필터 칩(전체/5명) · 갱신 시각 · 테마 · 새로고침
│  ├─ 4대 요약       #overview      지표 카드 4장 → data-scroll로 보드/스케줄 이동
│  ├─ 결정 대기      #decisions     안건 카드(데스크톱 2열)
│  ├─ 스케줄         #schedules     다음 실행 큰 카드 + 목록(일시정지 포함)
│  ├─ 작업 보드      #board         대기 → 진행 중 → 검토 대기 → 완료(최근 8건)
│  └─ 보고서         #reports       보고서 카드 전체 렌더 → 미리보기 모달
└─ 모달 1개         #modal          ① AI 상세 ② 대표 결정 ③ 부스 상세 ④ 보고서 뷰어(md fetch)
```

구조 자체는 "히어로에서 오늘을 보고 → 대시보드에서 상세를 본다"는 의도가 분명합니다. 문제는 **모바일에서 그 사이를 잇는 장치가 서브내비의 AI 필터뿐**이라는 점입니다.

## 3. 모바일 관점 진단

| # | 관찰 | 근거(코드) |
|---|---|---|
| A | 섹션 간 이동 수단이 없다 | `.subnav`의 칩은 전부 `data-filter`(AI 필터)이고, `data-scroll`은 상단 지표 카드 4장과 결정 모달 CTA에만 쓰입니다. 히어로에서 보고서까지 가려면 5개 섹션을 그대로 지나쳐야 합니다. |
| B | 같은 내용이 두 곳에서 따로 그려진다 | `renderDecisions()`(섹션)와 `openLead()`(모달)가 거의 같은 카드를 각자 문자열로 만듭니다. 이번 배지 불일치도 여기서 나왔습니다. |
| C | 모달 → 같은 내용 섹션으로 가는 데 2단계 | 모달 하단 `결정 섹션으로 이동`은 `data-close="1" data-scroll="#decisions"` — 모달을 닫고 40ms 뒤 스크롤합니다. 이미 화면에 있는 내용을 보려고 모달을 한 번 더 여는 셈입니다. |
| D | 보고서는 URL로 가리킬 수 없고, 뒤로가기가 모달을 닫지 않는다 | `openReport()`는 모달을 열고 `fetch`로 md를 읽습니다. `closeModal()`은 `hidden`만 토글하며 `history`를 건드리지 않습니다. 안드로이드 뒤로가기를 누르면 모달이 아니라 **사이트를 벗어납니다.** |
| E | 모바일에서 세로가 길다 | 보고서 카드는 15장을 전부 렌더(≤640px 1열), 보드는 4개 컬럼이 세로로 쌓이고 완료는 "최근 8건만 표시 · 그 외 19건"이라는 **누를 수 없는 안내문**으로 끝납니다. |
| F | 히어로가 첫 화면을 거의 다 쓴다 | `.stage{height:100svh; min-height:660px}` + 부스 2×2 + 캐릭터 5명 + 독. 390×844에서 `NEXT` 필과 `대시보드 열기` 버튼이 화면 맨 아래 경계에 걸립니다(≤480px에서 부제를 숨긴 것도 이 때문). |

## 4. IA/UX 개선안 5건

우선순위는 **적은 수정으로 스크롤·모달 왕복을 가장 많이 줄이는 순서**입니다.

### 개선안 1 — 서브내비에 "섹션 점프" 줄 추가 (우선순위 ★★★)

**문제**: A. 모바일에서 특정 섹션으로 가는 방법이 손가락 스크롤뿐입니다.
**제안**: sticky 서브내비 안에 두 번째 줄(또는 AI 칩 줄과 토글)로 `요약 · 결정 · 스케줄 · 보드 · 보고서` 칩을 두고, 스크롤 위치에 따라 `aria-pressed`를 갱신합니다.

```html
<div class="chips sec-chips" role="group" aria-label="섹션 이동">
  <button type="button" class="chip" data-jump="#overview">요약</button>
  <button type="button" class="chip" data-jump="#decisions">결정 <b>2</b></button>
  <button type="button" class="chip" data-jump="#schedules">스케줄</button>
  <button type="button" class="chip" data-jump="#board">보드</button>
  <button type="button" class="chip" data-jump="#reports">보고서</button>
</div>
```

```js
document.querySelectorAll('[data-jump]').forEach(function(b){
  b.addEventListener('click', function(){
    document.querySelector(b.getAttribute('data-jump')).scrollIntoView({behavior:'smooth', block:'start'});
  });
});
/* 현재 섹션 표시 */
var io = new IntersectionObserver(function(es){
  es.forEach(function(e){ if (e.isIntersecting) setActiveChip(e.target.id); });
}, { rootMargin:'-45% 0px -45% 0px' });
['overview','decisions','schedules','board','reports'].forEach(function(id){
  var el = document.getElementById(id); if (el) io.observe(el);
});
```

**기대 효과**: 1회 탭으로 5개 섹션 이동. 결정 대기 건수를 칩에 함께 표시하면 "결정하러 가는 길"이 최단 경로가 됩니다.
**주의**: 서브내비가 두 줄이 되면 모바일에서 sticky 높이가 약 40px 늘어납니다. AI 칩은 가로 스크롤(`overflow-x:auto`)로 두고 한 줄을 유지하는 편이 안전합니다.

### 개선안 2 — 결정 카드 렌더러를 하나로, 모달은 "섹션 딥링크"로 (우선순위 ★★★)

**문제**: B·C. 같은 카드를 두 함수가 따로 그려서 표기가 어긋나고(이번 배지 사고), 모달→섹션 이동이 2단계입니다.
**제안**: `decisionCard(d)` 하나를 만들어 섹션과 모달이 함께 쓰고, `대표 · 최종 결정` 명패는 모달을 열지 않고 `#decisions`로 바로 이동합니다. 특정 안건을 가리키려면 `#decisions/y700-rom-choice` 같은 해시를 씁니다.

```js
function decisionCard(d, compact){ /* 섹션·모달 공용. compact면 요약 2줄 */ }
/* 명패 클릭 */
if (pid === '__lead'){ location.hash = '#decisions'; scrollToDecisions(); return; }
```

**기대 효과**: 표기 불일치가 구조적으로 재발하지 않고, 모달 왕복 1회가 사라집니다. 딥링크를 쓰면 "이 안건 보라고" 링크를 그대로 보낼 수 있습니다.
**비용**: `renderDecisions()`·`openLead()` 정리 + 해시 파싱. 반나절 규모.

### 개선안 3 — 보고서 해시 라우팅 + 뒤로가기로 모달 닫기 (우선순위 ★★☆)

**문제**: D. 15장의 보고서 중 하나를 보고 있는 상태를 URL로 공유할 수 없고, 안드로이드 뒤로가기가 사이트를 벗어납니다.
**제안**: `openModal`/`closeModal`에 `history.pushState`·`popstate`를 붙이고, `#report=<경로>` 해시로 바로 열리게 합니다.

```js
function openReport(path, title, emoji){
  history.pushState({ report:path }, '', '#report=' + encodeURIComponent(path));
  /* … 기존 모달 렌더 … */
}
window.addEventListener('popstate', function(){ closeModal(true); });
window.addEventListener('hashchange', function(){
  var m = location.hash.match(/^#report=(.+)$/);
  if (m) openReport(decodeURIComponent(m[1]));
});
```

**기대 효과**: 채팅으로 "이 보고서" 링크를 바로 보낼 수 있고, 뒤로가기가 자연스러워집니다. 새로고침·즐겨찾기에도 강합니다.
**주의**: `openModal`이 이미 `body.style.overflow`를 잠그므로 닫기 경로를 한 곳으로 모아야 스크롤 잠금이 풀립니다.

### 개선안 4 — 작업 보드를 모바일에서 "탭"으로 (우선순위 ★★☆)

**문제**: E. ≤640px에서 4개 컬럼이 세로로 쌓여 완료 컬럼까지 스크롤이 깁니다. "그 외 19건"은 눌러도 아무 일이 없습니다.
**제안**: 모바일에서만 컬럼 헤드를 탭으로 바꿔 한 번에 한 컬럼만 보여주고, 완료 탭에는 `더 보기`(8 → 16 → 전체)를 붙입니다.

```js
/* ≤640px: .board[data-view="doing"] 처럼 한 컬럼만 표시 */
@media (max-width:640px){
  .board{grid-template-columns:1fr}
  .board[data-mobile-tab="queued"] .col:not([data-stage="queued"]){display:none}
  /* … */
}
```

**기대 효과**: 보드 영역 길이가 약 1/4로 줄고, "완료 27건" 속에 묻혀 있던 과거 기록에 실제로 닿을 수 있습니다.
**주의**: 데스크톱 레이아웃(4열)은 그대로 두고 ≤640px에서만 전환해야 합니다.

### 개선안 5 — 보고서 목록 "더 보기"와 필터 연동 (우선순위 ★☆☆)

**문제**: E. 보고서 15장이 전부 렌더되어 모바일에서만 약 2,000px를 차지합니다.
**제안**: 기본 6장 + `전체 15건 보기` 버튼. `renderReports()`는 이미 `passes(r.agent)`로 AI 필터를 적용하므로, **필터 칩을 누르면 보고서도 함께 좁혀진다**는 점을 화면에 드러내면(예: 섹션 부제 "표시 6 / 15 · 탭오이 8건") 탐색이 쉬워집니다.

```js
var REPORT_LIMIT = 6;
var list = STATE.reports.filter(function(r){ return passes(r.agent); });
var shown = STATE.expandReports ? list : list.slice(0, REPORT_LIMIT);
/* … 카드 렌더 … */
+ (list.length > shown.length
    ? '<button type="button" class="mini-btn" id="moreReports">전체 ' + list.length + '건 보기</button>' : '')
```

**기대 효과**: 첫 화면에서 보고서 섹션까지 도달하는 거리가 절반 이하로 줄고, 필터와 목록이 같은 언어를 씁니다.

### 추가로 고려할 것 (이번 범위 밖)

- **히어로 높이**: ≤480px에서 `.stage{min-height:100svh}`를 `92svh`로 낮추거나 `NEXT` 필을 서브내비로 올리면 `대시보드 열기`가 첫 화면 안에 들어옵니다.
- **모달 포커스 트랩**: `Tab` 키를 그냥 통과시키고 있어(`bindUI`의 keydown) 모달 밖으로 포커스가 나갑니다. `inert` 또는 순환 포커스가 필요합니다.
- **`더 보기`·`그 외 19건`**: 지금은 텍스트라 눌러도 반응이 없습니다. 위 개선안 4·5에서 버튼으로 바꾸는 것이 좋습니다.

## 5. 적용 순서 제안

| 순서 | 항목 | 예상 규모 | 효과 |
|---|---|---|---|
| 1 | 개선안 1 (섹션 점프) | CSS 20줄 + JS 15줄 | 스크롤 이동 비용 대폭 감소 |
| 2 | 개선안 2 (결정 카드 공용화 + 딥링크) | JS 60줄 정리 | 표기 불일치 재발 방지, 모달 왕복 제거 |
| 3 | 개선안 3 (보고서 해시·뒤로가기) | JS 25줄 | 공유·뒤로가기 품질 |
| 4 | 개선안 4 (보드 모바일 탭) | CSS 15줄 + JS 20줄 | 보드 세로 길이 1/4 |
| 5 | 개선안 5 (보고서 더 보기) | JS 10줄 | 보고서 섹션 진입 거리 절반 |

## 6. 검증

| 항목 | 방법 | 결과 |
|---|---|---|
| 390×844 모바일 렌더 | 공개 페이지를 390px 폭 뷰포트에 띄워 `대표 · 최종 결정` 모달 확인 | 번호 배지 1·2·3이 온전히 보이고, 제목이 배지와 겹치지 않음 |
| 360×800 소형 폰 | 같은 방법으로 좁은 폭 확인 | 배지 축소·잘림 없음, 선택지 한 줄 유지 |
| 섹션 카드 | `대표 결정이 필요한 안건` 카드 확인 | ① 라벨 + ② 구분선이 모달과 같은 순서로 표시 |
| 문서·데이터 | `data/reports/taboi-sitemap-review-20261204.md`, `data/status.json` | HTTP 200 |

수정 전 화면(문제 재현)과 수정 후 화면은 작업 기록의 스크린샷으로 남겼습니다.

## 7. 변경 파일

- `index.html` — `.opt .k` 배지 스타일, `.opt-label`/`.lead-dec` 신규, ≤430px 규칙, `openLead()` 카드형 재작성, `renderDecisions()` 라벨 문구
- `data/status.json` — 이 작업 카드(`taboi-sitemap-review-20261204`)와 탭오이 헤드라인 갱신
- `data/reports/taboi-sitemap-review-20261204.md` — 이 문서
