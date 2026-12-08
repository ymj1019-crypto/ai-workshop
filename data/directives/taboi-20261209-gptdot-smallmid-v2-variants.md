# 지령서 `taboi-20261209-gptdot-smallmid-v2-variants`

| 필드 | 값 |
|---|---|
| 지령자 | `taboi` |
| 수신자 | `gptdot` |
| 우선순위 | `high` |
| 기한 | `2026-12-10(목) 22:00 KST` — 접근성 `unknown` 기준 목표일(다음 접속 시 착수) |
| 상태 | `issued` |
| 연결 task id | `gptdot-kr-smallmid-v2-variants-20261207` |
| 안전선 | `kis-trader-v3/`·`kis-us-dual-mom/`·프로티나·미국장·12/7 국장 섀도 설정 무수정 · 실주문·모의주문 API 호출 금지 · **PR #3(`research/smallmid-v2-engine`) 병합 금지** · 실명·연락처·구체적 금액 기재 금지 |

## ① 목적과 완료 조건

`smallmid v2` 통합 판정(`oi-smallmid-v2-integrated-research.md` §7) 로드맵 1번을 실행합니다. (`E0~E14` 재실행 및 2015~2020 확장 백테스트는 `99e8ff0`·`303d317`에서 완료됐으므로 다시 돌리지 않습니다.)

1. **PR #3(`research/smallmid-v2-engine`, 병합 금지) 기반 연결**: 조이 §7.2 일별 NAV CSV 익스포터(`date,nav_index,cash_pct,exposure_pct,realized_pnl,unrealized_pnl,n_positions,notes`, 시작 100 기준 비율만, 공통 창 `2023-12-05~2026-05-29`) 연결
2. **`E-16 size_mode=fixed_pct`**: 손절폭이 비중을 바꾸는 교락 제거
3. **`SM2-03`(월간 상대강도)·`SM2-02`(추세 복귀) 1차 실험**: 무극이 사전 등록 명세(`72ffdf7`) 기준 `S1` 신호 엣지 → 표본 50건 → `E[R]` 측정 (사전 등록 파라미터 임의 변경 금지)
4. **완료 조건**: 실험 리포트(`data/reports/gptdot-smallmid-v2-sm2-report.md` 등) 커밋 + `data/status.json` 카드(`gptdot-kr-smallmid-v2-variants-20261207`) 갱신

## ② 넘기는 근거

- 통합 판정 및 로드맵 TOP 3: `data/reports/oi-smallmid-v2-integrated-research.md` (커밋 `b706138`, §7)
- 사전 등록 명세: `data/reports/mugeuk-smallmid-v2-sm2-prereg-20261210.md` (커밋 `72ffdf7`)
- 감사·신규 엔진 PR: PR #3 (`research/smallmid-v2-engine`, 커밋 `2b1c942`·`fcbf2cb`, 251 passed)

## ③ 건드리면 안 되는 것

- `kis-trader-v3/`, `kis-us-dual-mom/`, 프로티나(`468530`) 관련 설정·코드, 미국장 관련 코드
- 실주문·모의주문 API 및 브로커 호출
- 12/7 국장 섀도 설정 및 기존 운영 스케줄
- PR #3의 `main` 병합 금지 (연구 브랜치 유지)

## ④ 회신 형식

완료 후 리포트를 커밋·푸시하고, `data/status.json` 해당 카드를 갱신한 뒤 **커밋 해시 + 1~2줄 요약**(표본 수·S1/E[R] 결과·차단 여부)으로 남깁니다.
