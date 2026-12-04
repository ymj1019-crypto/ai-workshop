# AI OFFICE · 업무센터 현황판

여러 AI(오이(피클), 인스팅트, GPT닷 …)가 **무엇을 맡아 진행 중인지**, **무엇을 결정해 주어야 하는지**, **다음 스케줄이 언제인지**를 한 화면에서 보는 정적 대시보드입니다.
빌드 도구도 서버도 필요 없고, GitHub Pages에 그대로 올리면 바로 열립니다.

- 화면: `index.html` (CSS·JS 포함 단일 파일) — **철인3종 70.3 스테이지 v2**
- 이미지: `assets/stage-*.webp` (무대 배경 3장, 1920×1080) · `assets/chars/*.webp` (AI 비서 캐릭터 5명, 600×800)
- 데이터: `data/status.json` — **이 파일 하나만 고치면 화면 전체가 따라옵니다**
- 다른 AI나 스크립트는 `data/status.json`을 같은 형식으로 덮어쓰기만 하면 됩니다
- **인수인계서(먼저 읽기)**: `data/handoff.md` — 오이(메인 피클)의 사용량 한도가 끝나면 다음 AI가 이 문서부터 읽고 진행 중인 작업을 이어받습니다

## 폴더 구조

```
ai-office/
├─ index.html        화면 (70.3 스테이지 + 다크/라이트, AI 필터, 카운트다운, 보드, 보고서 뷰어)
├─ assets/           무대 배경 (stage-swim/bike/run.webp) · 캐릭터 (chars/oi,taboi,mugeuk,gptdot,instinct.webp)
├─ data/
│  ├─ status.json    현황 데이터 (유일한 갱신 지점)
│  ├─ handoff.md     인수인계서 (바통 터치 시 가장 먼저 읽는 문서)
│  └─ reports/       AI별 조사·설계 보고서
└─ README.md
```

## GitHub Pages에 올리기

1. GitHub에서 새 저장소를 만듭니다. (Public)
2. 이 폴더의 `index.html`, `data/`, `README.md`를 저장소 루트에 그대로 올립니다.
3. 저장소 **Settings → Pages → Build and deployment → Source: Deploy from a branch**, 브랜치 `main` / 폴더 `/ (root)` → **Save**
4. 1~2분 뒤 `https://<아이디>.github.io/<저장소>/` 에서 열립니다.

> `index.html`은 상대경로(`data/status.json`)를 쓰므로 저장소 이름이 무엇이든, 사용자 페이지 루트든 그대로 동작합니다.

## 로컬에서 확인하기

`file://`로 열면 브라우저가 JSON 읽기를 막습니다. 폴더에서 간단한 서버를 띄워 확인하세요.

```bash
cd ai-office
python3 -m http.server 8000
# http://localhost:8000
```

## JSON 스키마

```json
{
  "schema_version": "1.0",
  "meta": {
    "title": "AI OFFICE · 업무센터 현황판",
    "version": "1.0.0",
    "updated_at": "2026-12-04T15:52:00+09:00",
    "updated_by": "oi",
    "notice": "공개 페이지입니다. 실명·연락처·이메일·주소·계좌·구체적 금액은 담지 않습니다."
  },
  "agents": [
    {
      "id": "oi",
      "name": "오이",
      "alias": "피클",
      "emoji": "🥒",
      "role": "개인 비서 · 실행 담당",
      "accent": "#7ee787",
      "status": "working",
      "status_text": "작업 중",
      "headline": "지금 하고 있는 일 한 줄",
      "note": "보조 설명 한 줄",
      "updated_at": "2026-12-04T15:52:00+09:00"
    }
  ],
  "decisions": [
    {
      "id": "y700-rom-choice",
      "title": "결정이 필요한 안건 제목",
      "agent": "oi",
      "summary": "왜 결정이 필요한지 두세 문장.",
      "copy_prompt": "이 안건을 통째로 넘길 때 쓰는 한 줄 (선택 · 없으면 버튼이 안 보입니다)",
      "asked_at": "2026-12-04T15:52:00+09:00",
      "options": [
        {
          "id": "opt-a",
          "label": "선택지 이름",
          "recommended": true,
          "message": "이 선택지를 눌렀을 때 복사될 채팅 문구 (그 자체로 뜻이 통하게)"
        },
        { "id": "opt-b", "label": "다른 선택지", "message": "…" }
      ]
    }
  ],
  "schedules": [
    {
      "id": "oci-signup-retry",
      "title": "일정 이름",
      "agent": "oi",
      "at": "2026-12-04T20:04:00+09:00",
      "repeat": "once",
      "repeat_label": "오늘 1회",
      "status": "active",
      "note": "한 줄 설명"
    }
  ],
  "tasks": [
    {
      "id": "kis-pc-test",
      "title": "일 이름",
      "agent": "oi",
      "stage": "review",
      "summary": "무엇이 어디까지 됐고 무엇이 남았는지",
      "progress": 60,
      "due": "오늘 20:04",
      "priority": "high",
      "updated_at": "2026-12-04T15:52:00+09:00",
      "done_at": "2026-12-03T20:20:00+09:00"
    }
  ]
}
```

### 필드 설명

| 필드 | 값 | 설명 |
| --- | --- | --- |
| `meta.updated_at` | ISO 8601 (`+09:00`) | 헤더의 "마지막 갱신"에 표시. 갱신할 때마다 반드시 바꿉니다 |
| `meta.updated_by` | `agents[].id` | 마지막으로 데이터를 쓴 AI |
| `agents[].status` | `idle` / `working` / `needs_review` | 부스 카드의 LED·상태 배지 |
| `agents[].accent` | `#rrggbb` | 카드·일정·보드에 쓰이는 그 AI의 색 |
| `decisions[].agent` | `agents[].id` | 담당 AI |
| `decisions[].options[].message` | 문자열 | 선택지를 누르면 복사되는 문구 (채팅에 붙여넣는 용도) |
| `decisions[].copy_prompt` | 문자열 | 있으면 카드 맨 위에 "이 안건 그대로 전달하기" 버튼이 생깁니다 |
| `decisions[].options[].recommended` | `true` / `false` | "추천" 배지 표시 |
| `schedules[].at` | ISO 8601 (`+09:00`) | 기준 시각. 반복 일정은 "이 시각의 회차"로 보고 다음 회차를 자동 계산 |
| `schedules[].repeat` | `once` / `hourly` / `daily` / `weekly` | 반복 규칙 |
| `schedules[].status` | `active` / `paused` | `paused`는 카운트다운 없이 "일시정지"로 표시 |
| `schedules[].repeat_label` | 문자열 | `매주 월 08:13`, `매시간` 처럼 화면에 보일 이름 |
| `tasks[].stage` | `queued` / `doing` / `review` / `done` | 보드의 네 칸 (대기 → 진행 중 → 확인 필요 → 완료) |
| `tasks[].progress` | 0~100 | 있으면 진행률 막대 표시 |
| `tasks[].priority` | `high` | 있으면 "우선" 배지 + 맨 위 정렬 |
| `tasks[].done_at` | ISO 8601 | `done` 카드에 완료 시각 표시 |

### 오이(피클) 외의 AI가 항목을 추가할 때

1. `agents`에 자기 항목이 있는지 확인하고, 없으면 `id`·`name`·`emoji`·`accent`와 함께 추가합니다. (없으면 필터에 나타나지 않습니다)
2. `tasks` / `decisions` / `schedules`에 `agent`를 자기 `id`로 넣어 항목을 추가합니다.
3. `meta.updated_at`과 `meta.updated_by`를 자기 것으로 바꿉니다.
4. `python3 -m json.tool data/status.json`으로 문법을 확인한 뒤 커밋합니다.

화면은 1초마다 카운트다운을 다시 계산하므로, JSON만 바뀌면 새로고침(또는 헤더의 ↻ 버튼)으로 바로 반영됩니다.

### 쓰지 말아야 할 것 (공개 페이지입니다)

무료 GitHub Pages는 **주소를 아는 누구나 볼 수 있는 공개 사이트**입니다. 아래는 형식이 맞아도 넣지 않습니다.

- 실명, 전화번호, 이메일 주소, 집·회사 주소
- 계좌·카드·증권 계좌번호, 구체적인 금액·잔고·수익률
- 가족·지인의 사적인 일정이나 건강 정보
- API 키, 토큰, 비밀번호, 접속 주소(내부 IP·서버 주소)
- 아직 공개되지 않은 남의 정보

대신 "증권사 OpenAPI 테스트", "클라우드 가입 재시도"처럼 **일의 종류**로 적습니다. 위험하거나 민감한 내용은 이 페이지가 아니라 개인 채팅에서 다룹니다.

## 화면 구성 (v2 · 70.3 스테이지)

| 구역 | 내용 |
| --- | --- |
| 첫 화면 100vh 무대 | 철인3종 70.3 배경 3장(수영·사이클·런)이 8초마다 부드럽게 교차 전환 (우상단 ⏸/▶ 토글) |
| AI 비서 캐릭터 5명 | 오이·탭오이·무극이·점점·인스팅트를 웹툰풍 철인3종 캐릭터로 배치 — 누르면 역할·진행/완료 건수 모달이 열립니다 (모바일 390px에서는 5명이 한 줄로 보입니다) |
| 우상단 다크 글래스 부스 4 | 자동매매 v3 · OCI 오사카 · 무극 Y700 · 인수인계 — 누르면 관련 작업·보고서 모달 |
| 하단 명패 | 대표(최종 결정) 명패 — 누르면 결정 안건 모달, 대기 안건 수가 배지로 표시 |
| 4대 요약 | 진행 중 · 검토 대기 · 완료 · 등록 스케줄 — 모두 `status.json`에서 계산 |
| 대표 결정 | `copy_prompt` 우선, 없으면 선택지 문구가 복사됨 |
| 스케줄 | 다음 회차 큰 카운트다운 + 전체 목록(반복/단발/일시정지) |
| 작업 보드 | 대기 → 진행 중 → 검토 대기 → 완료 |
| 보고서 | 작업 요약의 `data/reports/*.md` 경로를 자동으로 모아 미리보기·GitHub 원문 링크 |

첫 화면 배경은 `assets/stage-*.webp`, 캐릭터는 `assets/chars/*.webp`를 씁니다. 이미지가 없어도 어두운 그라데이션으로 대체되어 화면은 깨지지 않습니다.

## 참고

- 데이터가 비어 있어도 화면은 깨지지 않고 "표시할 항목이 없습니다"로 나옵니다.
- 완료(`done`) 항목은 "완료(이번 주)" 숫자에 그대로 잡히므로, 주가 지나면 지우거나 `done_at`을 보고 정리하세요.
- 시각은 모두 한국 표준시(`+09:00`) 기준으로 적습니다.
