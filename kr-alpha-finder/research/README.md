# KR Alpha Finder — research engine (design stage)

기업의 실적·수주·산업 성장성·기업가치 변화로 **중소형주 상승 후보를 고르는 연구 프로젝트**의
엔진 골격입니다. 매매 시스템이 아니고, 주문 경로가 없으며, 이 단계에서는 **네트워크를 쓰지 않습니다.**

- 설계 문서: [`../data/reports/taboi-alpha-finder-engine-design.md`](../../data/reports/taboi-alpha-finder-engine-design.md)
- 지령: `data/directives/taboi-20261208-taboi-alpha-finder.md` (탭오이 발행)
- 상태 카드: `taboi-alpha-finder-engine-20261208`

## 이 디렉터리가 지키는 선

| 선 | 내용 |
|---|---|
| 코드·설정·앱키·로그 분리 | `kis-trader-v3/`·`kis-smallmid/`·`kis-us-dual-mom/`·`kis-trader-upgrade/`와 아무것도 공유하지 않는다 |
| 실호출 금지 | DART·KRX·KIS 호출 없음. 수집 모듈은 `NetworkDisabled`를 던지는 스텁이다 |
| 실데이터 없이 실행 | 모든 테스트는 `fixtures.py`가 만든 합성 기업 16개로 돈다 |
| 개인정보 없음 | 실명·연락처·계좌·앱키·보유 종목 없음 |

## 빠른 실행

```bash
cd kr-alpha-finder/research
python3 -m pytest                       # 112 tests
python3 -m alpha_finder.cli demo --out /tmp/af-demo
python3 -m alpha_finder.cli invariance --out /tmp/af-demo
```

`demo` 출력(합성 데이터, 2026-11-30 18:00 KST 기준):

```
universe: 6종목 / 제외 10건
top: ['100005', '100002', '100003', '100001', '100004']
snapshot sha256: 27ded3fb21b2a48a4c929e79de4b0bcf6c650774c7f62adf8f59e98187279238
```

`invariance`는 같은 이력에 **미래 레코드 124건**(가격 10세션, 정정 1, 공시 1, 산업 1, AI 1 …)을
추가한 뒤 다시 계산합니다. 해시가 같아야 통과합니다.

```
future records added: 124
hash before: 27ded3f…9238
hash after : 27ded3f…9238
invariant: True
```

## 구조

```
kr-alpha-finder/
├─ README.md
└─ research/
   ├─ alpha_finder/
   │  ├─ schema.py            8필드 계약 + 레코드 타입 + 검증
   │  ├─ pit.py               as_of(t) 저장소, append-only, 누출 진단
   │  ├─ corporate_actions.py 코드 변경·분할·합병·상장폐지 키
   │  ├─ universe.py          ① 기업 유니버스
   │  ├─ dart.py              ② DART 수집 (스텁)
   │  ├─ statements.py        ③ 재무제표 정규화 (연결/별도)
   │  ├─ disclosures.py       ④ 공시 분류 (긍정 9 / 부정 9)
   │  ├─ catalysts.py         ⑤ 상승 촉매 탐지
   │  ├─ industry.py          ⑥ 산업 데이터 연계
   │  ├─ valuation.py         ⑦ 밸류에이션
   │  ├─ flows.py             ⑧ 수급
   │  ├─ scoring.py           ⑨ 평가·순위 (af-v2 6블록, score_quant / score_af_v2 / score_ai / score_total)
   │  ├─ evidence.py          ⑩ AI 근거 관리
   │  ├─ recommendations.py   ⑪ 과거 추천 기록 (append-only)
   │  ├─ tracking.py          ⑫ 미래 수익률 추적 (라벨 전용)
   │  ├─ backtest.py          ⑬ 백테스트 연결·불변성 검증·CSV 규격
   │  ├─ report.py            ⑭ 주간·일간 리포트 (JSON → Markdown)
   │  ├─ fixtures.py          합성 픽스처 (네트워크 없음)
   │  └─ cli.py               demo / invariance
   ├─ tests/                  112 tests
   └─ pyproject.toml          pytest 설정 (pythonpath=.)
```

## 핵심 계약 세 가지

1. **8필드**: 종목코드 · 데이터 기준일 · 실제 공시일 · 정보 이용 가능 시각(`as_of`) · 원본 출처 ·
   최초 수집일 · 정정 이력 · 분석 모델 버전. 하나라도 없으면 저장이 거부된다
   (`SchemaError`). "unknown" 모델 버전도 거부한다.
2. **`as_of(t)`**: 백테스트는 원본 테이블을 읽지 않는다. `PitStore.as_of(t)`만 읽고,
   t 이후에 알 수 있었던 레코드가 결과에 섞이면 `PITViolation`이 난다.
3. **순위 불변성**: `RankingSnapshot.sha256()`은 행 + 유니버스 config + 규칙 버전을 덮는다.
   미래 데이터를 추가해도 같은 t의 해시는 같아야 하고, 과거에 알 수 있던 정정을 넣으면
   **반드시 달라져야** 한다(테스트에 양방향이 다 있다).

## 아직 스텁인 것

| 모듈 | 지금 | 다음 |
|---|---|---|
| `dart.py` | `NetworkDisabled` | OpenDART 클라이언트, 호출 한도·캐시 |
| 가격·수급 로더 | `fixtures.py`만 | KRX 일별·투자자별 매매동향 어댑터 |
| `industry.py` | 지표 매핑 6섹터 | 이조이 자료원 조사 반영 |
| AI 계층 | `AiAssessment` 레코드 스키마 | 프롬프트·검증·인간 검토 워크플로 |
| 리포트 | Markdown 생성 | 미니앱 화면(조이 초안 후 별도 지령) |

## 규칙

- 값을 바꾸기 전에 **설계 문서 §C.3의 가설값**임을 확인한다. `UniverseConfig`의 기본값은
  최적화된 상수가 아니라 검증 대상 가설이다.
- 점수 가중치(`QUANT_WEIGHTS`)와 `AI_BLEND`도 가설이다. 바꾸면 `RULE_VERSION`을 올리고
  과거 스냅샷과 비교하지 않는다.
- `tracking.py`만 미래 데이터를 읽는다. 다른 모듈에서 미래 바를 import 하지 않는다.
- 후보 수를 채우기 위해 기준 미달 종목을 넣지 않는다. `report.build_weekly`는 0종목을 정상 출력한다.
