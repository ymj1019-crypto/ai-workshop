# KR Alpha Finder

기업의 **실적 · 수주 · 산업 성장성 · 기업가치 변화**로 중소형주 상승 후보를 고르는 연구 프로젝트입니다.
기존 자동매매(`kis-trader-v3/`, `kis-smallmid/`, `kis-us-dual-mom/`, `kis-trader-upgrade/`)와
**코드·설정·앱키·로그를 공유하지 않습니다.** 주문 API를 호출하지 않습니다.

| 항목 | 값 |
|---|---|
| 단계 | 설계 + 오프라인 골격 (2026-12-08) |
| 엔진 코드 | [`research/`](research/) — `alpha_finder` 패키지, pytest 112건 |
| 설계 문서 | [`data/reports/taboi-alpha-finder-engine-design.md`](../data/reports/taboi-alpha-finder-engine-design.md) |
| 지령 | [`data/directives/taboi-20261208-taboi-alpha-finder.md`](../data/directives/taboi-20261208-taboi-alpha-finder.md) |
| 상태 카드 | `status.json` → `taboi-alpha-finder-engine-20261208` |
| 데이터 | 아직 없음. 합성 픽스처 16개 기업으로만 돈다 |

## 무엇이 들어 있나

- **14개 모듈**의 책임·입출력·실행 단위·실패 시 동작·캐시 정책 (설계 문서 §A)
- **8필드 데이터 무결성 계약**과 `as_of(t)` PIT 조회, 기업행위(코드 변경·분할·합병·상장폐지) 처리 (§B)
- **10단계 선별 파이프라인**과 유니버스 연구 가설(시총 500억~3조 원, ADV20 30억 원) (§C)
- **점수식은 하나** — 무극이 §6.1 6블록(`RULE_VERSION=af-v2`, b4 영구 제외 35/29/18/12/6), AI 가중 G3 전 0% (2026-12-08 결정 ①~④·⑥)
- **과거 순위 불변성 자동 검증**: 스냅샷 SHA-256 + 미래 데이터 변이 테스트 + 누출 컬럼 지목 (§D)
- **주간·일간 리포트 규격**: 기준 미달 종목 패딩 금지, "0종목"도 정상 출력 (§E)
- 무극이·이조이·조이·점점 산출물이 도착했을 때 꽂는 자리 (§F)

## 실행

```bash
cd kr-alpha-finder/research
python3 -m pytest
python3 -m alpha_finder.cli demo --out /tmp/af-demo
```

## 하지 않는 것

실주문·모의주문, KIS OpenAPI 실호출, DART·KRX 대량 호출, `kis-*` 디렉터리 수정,
`miniapp/` 수정, `main` 브랜치 직접 커밋(`kr-alpha-finder/`는 독립 브랜치/PR).
