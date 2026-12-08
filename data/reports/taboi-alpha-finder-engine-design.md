# KR Alpha Finder — 연구 엔진 데이터 구조·인터페이스 설계

> 작성: **탭오이(taboi)** · 2026-12-08(화) KST · **공개 문서**
> 지위: **설계 문서 + 오프라인 골격 코드**. 매매 시스템이 아니고, 주문 경로가 없고, 실데이터를 호출하지 않는다. 어떤 수익도 보장하지 않는다.
> 대응 지령: [`data/directives/taboi-20261208-taboi-alpha-finder.md`](../directives/taboi-20261208-taboi-alpha-finder.md) (탭오이 발행, 기한 2026-12-11 18:00 KST) · 카드 `taboi-alpha-finder-engine-20261208`
> 코드: [`kr-alpha-finder/research/`](../../kr-alpha-finder/research/) — `alpha_finder` 패키지, **pytest 112건 통과**
> 대상 독자: **무극이**(정량 설계) · **이조이**(데이터 조사) · **조이**(반증) · **점점**(백테스트 실행) · 그리고 다음에 이 엔진을 이어받는 실행자
> 선행(읽기만, 병합하지 않음): 탭오이 엔진 감사·테스트 [PR #3](https://github.com/ymj1019-crypto/ai-workshop/pull/3) `2b1c942`·`fcbf2cb`의 PIT 계약·비용 모델 구조. `kis-smallmid/research/replay.py`(`bca3aeb`)는 데이터 준비 블록만 참고했고 코드를 복사하지 않았다(별도 프로젝트).
> 동료 산출물: 무극이 정량 설계 [`mugeuk-alpha-finder-quant-design.md`](mugeuk-alpha-finder-quant-design.md) `cb7eeea` — §F.1에서 8필드·규칙을 대조하고 3건을 코드에 반영했다.

> **공개 저장소 보안 고지**
> 실명·연락처·계좌번호·앱키·보유 종목·개인 계좌 금액은 이 문서에 없다. 금액 표기는 ① 시장 공개 데이터 임계값(시가총액·거래대금), ② 비율·배수, ③ 합성 픽스처의 가상 값뿐이다.
> 실주문·모의주문 API 호출 없음. KIS OpenAPI·DART·KRX 실호출 없음(스텁만). `kis-trader-v3/`·`kis-trader-upgrade/`·`kis-us-dual-mom/`·`kis-smallmid/`·`miniapp/`, 12/7 국장 섀도 설정은 **무변경**이다.

### 수치 태그 (이 문서 전체에 적용)

| 태그 | 뜻 |
|---|---|
| **[코드]** | `kr-alpha-finder/research/`에 실제로 구현되어 테스트로 확인된 동작 |
| **[설계]** | 데이터·측정 없이 이 문서에서 **실행 전에** 정한 규칙·값 |
| **[가설]** | 최적화된 상수가 아니라 **검증 대상**. 민감도로 흔들어 볼 값 |
| **[실행]** | 이 문서 작성 시점에 실제로 돌린 결과(해시·건수) |
| **[미적용]** | 다른 AI 산출물이 아직 없어 비워 둔 자리 |
| **[데이터 없음]** | 데이터가 없어 채울 수 없음. 추정값으로 대체하지 않는다 |

---

## 0. 한 화면 결론

1. **"그릇"을 먼저 고정했다.** 무극이·이조이·조이가 도착하기 전에 14개 모듈의 입출력, 8필드 레코드 계약, `as_of(t)` 조회, 순위 스냅샷 해시, 주간·일간 리포트 규격을 정하고 **112개 테스트로 고정**했다. [코드]
2. **가장 중요한 성질은 "과거 순위가 나중에 바뀌지 않는다"이고, 그것을 양방향으로 시험했다.** 미래 레코드 124건을 추가해도 2026-11-30 순위 해시는 `27ded3f…9238`로 동일했고, 반대로 **t 이전에 알 수 있던 정정**을 넣으면 해시가 달라지고 `누출 의심 컬럼: accounts x1`처럼 **필드를 지목**한다. 통과만 하는 테스트는 테스트가 아니다. [실행]
3. **점수는 세 칸으로 나눠 저장하고, 식은 하나만 쓴다.** `score_quant`·`score_ai`·`score_total`. 정량 점수는 **무극이 §6.1 6블록 단일식**(`RULE_VERSION = af-v2`)이고, AI는 **G3 전 가중 0%**라 `score_total == score_quant`다. AI 점수는 **근거 공시 id와 `as_of`가 없으면 저장이 거부**되고, 결측은 미평가로 남는다. (2026-12-08 사용자 확정 ①~②·D13·D15) [코드]
4. **유니버스 값은 결론이 아니라 가설이다.** 시총 **500억~3조 원**, ADV20 **30억 원**은 `HYPOTHESIS_V0`로 이름 붙였고, 민감도 9조합(시총 하한 300/500/1,000억 × ADV 10/30/50억)을 코드에 함께 넣었다. 이 값을 "최적값"으로 인용하지 않는다. [가설]
5. **데이터가 없으면 유니버스가 줄어든다.** 관리·경고 이력 미확보(G0 #1)는 기본 정책이 **제외**이고, 섹터 태그 결측(G0 #2)은 플래그 + `SECTOR_LOOKAHEAD` 고정, 폐지 커버리지 2.5%(G0 #3)는 생존편향 경고, 코스피 지수 결측(G0 #4)은 초과수익 `None`(0 아님)이다. **없는 것을 0도 중립 50도 채우지 않는다.** [설계]
6. **리포트는 0종목을 정상 출력한다.** 기준 미달 종목은 세지 않고 **버린 뒤 건수만 적는다**. 상한은 신규 10종목·집중 5종목. [코드]
7. **아직 데이터가 없다.** 합성 기업 16개(제외 사유별 1개)로만 돌았다. 실제 DART·KRX를 붙이는 순간 이 문서의 수치는 전부 다시 재야 하고, 순위 해시도 새로 시작해야 한다. [실행]
8. **다른 AI 접점 — 무극이 문서는 도착해 반영했다.** `mugeuk-alpha-finder-quant-design.md`(`cb7eeea`)의 8필드 이름(`code`·`data_asof`·`disclosed_at`·`available_at`…)을 §F.1 대조표로 매핑하고, 시각 미상 보수 처리·유효봉·유니버스 하한 100 **세 규칙을 코드에 반영**했다. 남은 차이는 2건(업종 중립 0.7/0.3 혼합, 전략 12개·반영도 모델)으로 §F.1.2에 적었다. 이조이·조이·점점은 **미도착**이라 뼈대만 있다.

---

## A. 프로젝트 구조 — `kr-alpha-finder/` 14개 모듈

### A.1 분리 원칙

| 원칙 | 실행 방법 |
|---|---|
| 기존 자동매매와 **코드·설정·앱키·로그 비공유** | 별도 디렉터리, 별도 패키지, `kis-*` import 없음. 테스트도 `kis-*`를 읽지 않는다 |
| **주문 경로 없음** | broker/KIS 클라이언트 자체가 없다. 계좌·앱키 설정 파일을 만들지 않는다 |
| **실데이터 없이 실행** | 수집 모듈은 `NetworkDisabled`를 던지는 스텁. 테스트는 `fixtures.py`만 쓴다 |
| `main` 직접 커밋 금지 | 이 디렉터리 전체가 독립 브랜치/PR로만 들어간다 |
| 재현 가능한 산출 | 스냅샷 해시·config 지문·규칙 버전을 결과 머리에 적는다 |

### A.2 실제 파일 트리

```
kr-alpha-finder/
├─ README.md
└─ research/
   ├─ README.md
   ├─ pyproject.toml                  # pytest: pythonpath=["."], testpaths=["tests"]
   ├─ alpha_finder/
   │  ├─ __init__.py                  # 버전·공개 심볼
   │  ├─ schema.py                    # 8필드 계약, 레코드 8종(반증 검토 포함), 검증, 정규 JSON/해시
   │  ├─ pit.py                       # PitStore.as_of(t), append-only, 누출 진단
   │  ├─ corporate_actions.py         # 코드 변경·분할·합병·상장폐지
   │  ├─ universe.py                  # ① 기업 유니버스
   │  ├─ dart.py                      # ② DART 수집(스텁) + 레코드 변환
   │  ├─ statements.py                # ③ 재무제표 정규화
   │  ├─ disclosures.py               # ④ 공시 분류
   │  ├─ catalysts.py                 # ⑤ 상승 촉매 탐지
   │  ├─ industry.py                  # ⑥ 산업 데이터 연계
   │  ├─ valuation.py                 # ⑦ 밸류에이션
   │  ├─ flows.py                     # ⑧ 수급
   │  ├─ scoring.py                   # ⑨ 평가·순위·스냅샷·원장
   │  ├─ evidence.py                  # ⑩ AI 근거 관리
   │  ├─ recommendations.py           # ⑪ 과거 추천 기록
   │  ├─ tracking.py                  # ⑫ 미래 수익률 추적
   │  ├─ backtest.py                  # ⑬ 백테스트 연결·불변성 검증·감사
   │  ├─ report.py                    # ⑭ 리포트 생성
   │  ├─ fixtures.py                  # 합성 픽스처 16개 기업
   │  └─ cli.py                       # demo / invariance
   └─ tests/                          # 9개 파일, 112 tests
      ├─ conftest.py
      ├─ test_schema.py               # 8필드·정정 이력
      ├─ test_pit.py                  # as_of·append-only·누출 진단
      ├─ test_ranking_invariance.py   # 순위 불변성(양방향)
      ├─ test_universe.py             # 제외 사유·결측 정책·민감도
      ├─ test_corporate_actions.py    # 분할·코드 변경
      ├─ test_scores_ablation.py      # 3칸 분리·결정성
      ├─ test_reports.py              # 0종목·패딩 금지
      ├─ test_evidence_tracking.py    # AI 근거·추천 원장·추적
      └─ test_backtest_pipeline.py    # 파이프라인·CSV·원장·감사
```

런타임 산출물(저장소에 커밋하지 않음):

```
kr-alpha-finder/data/
├─ raw/dart/{YYYY}/{rcept_no}.json          # 원문 공시(불변)
├─ raw/krx/bars/{YYYY}/{code}.jsonl         # 일별 시세(원주가)
├─ raw/krx/flows/{YYYY}/{code}.jsonl        # 투자자별 순매수
├─ norm/fundamentals/{code}/{end}_{basis}_r{rev}.json
├─ universe/{as_of}.json                    # 유니버스 스냅샷
├─ snapshots/{as_of}_{mode}.jsonl           # 순위 원장(append-only)
├─ recommendations/{YYYY}.jsonl             # 추천 원장(append-only)
└─ reports/{weekly|daily}/{YYYY}/…          # 생성된 Markdown
```

### A.3 14개 모듈 — 책임·입출력·실행 단위·실패 시 동작·캐시

| # | 모듈 | 책임 | 입력 스키마 | 출력 스키마 | 실행 단위 | 실패 시 동작 | 캐시 정책 |
|---|---|---|---|---|---|---|---|
| ① | `universe.py` | 상장 마스터+시세로 t 시점 투자 가능 모집단 확정 | `ListingRecord`, `PriceBar`, `FundamentalRecord(shares)` | `UniverseSnapshot(members[], excluded[], notes[])` | 배치(일 1회)·온디맨드 | 결측은 **제외 사유로 기록**하고 계속. 상장 마스터 없으면 빈 유니버스(예외 아님) | 일별 listing/price 캐시 키 = (date, source hash). config 지문을 파일명에 포함 |
| ② | `dart.py` | 공시·재무 원문 수집, 8필드 레코드로 변환 | `(ticker, start, end)`, `RawFiling` | `DisclosureRecord`, `FundamentalRecord` | 배치(일 18:00 이후)·온디맨드 | `NetworkDisabled`(설계 단계). 스키마 위반은 `SchemaError`, **부분 저장 없음** | 원문은 `rcept_no` 기준 영구 불변. 조회 실패는 1일 네거티브 캐시 |
| ③ | `statements.py` | 계정 정규화(단위·부호·별칭), 연결/별도 선택, 성장률 | `FundamentalRecord.accounts` | `StatementView`+`growth` | 온디맨드(수집 후 파생) | 기준(basis) 없으면 `AccountMappingError` → 상위에서 DATA_MISSING | (ticker, fiscal_end, basis, revision) 키로 정규화 결과 캐시 |
| ④ | `disclosures.py` | 공시 키워드 분류(긍정 9/부정 9), 중요도 | `DisclosureRecord.title/body` | `category`, `polarity`, `materiality` | 배치(수집 직후) | 미분류는 `UNCLASSIFIED`·polarity 0으로 **남기고 집계** | (doc_id, rule_version) 키. 규칙 바뀌면 전량 재분류 |
| ⑤ | `catalysts.py` | 근거 있는 상승 가설 생성 | 공시·재무·산업·수급·밸류 | `Catalyst(kind, strength, evidence[], hypothesis)` | 온디맨드(랭킹 실행 내) | 근거 없는 촉매는 **생성 거부**(`ValueError`) | 캐시 없음(랭킹 실행마다 계산, 결정적) |
| ⑥ | `industry.py` | 섹터 선행지표 → 테일윈드 신호 | `IndustryRecord`(IND:/SEC:) | `IndustrySignal(value, trend, unavailable, flags)` | 배치(월 1회)·온디맨드 | 결측은 `unavailable=True`, 테일윈드 0.5(중립) + 플래그 | 지표·월 키로 캐시. 결측도 캐시(재시도 폭주 방지) |
| ⑦ | `valuation.py` | PER·PBR·PSR·EV/EBITDA·수익률 계산 | 시총, `StatementView` | `Valuation(multiples, missing[])` | 온디맨드 | 입력 결측은 `None`+`missing` 사유. **0으로 채우지 않음** | 파생값, 캐시 없음 |
| ⑧ | `flows.py` | ADV20, 외국인·기관 순매수, 급변 플래그 | `PriceBar`, `FlowRecord` | `FlowSummary(adv20, net_buy_20d, net_buy_ratio, spike)` | 배치(일 1회) | 유량 레코드 <5이면 `FLOW_MISSING`, 점수 중립 | 일별 시세·수급 캐시, 창 통계는 재계산 |
| ⑨ | `scoring.py` | 정량 점수·순위·스냅샷·원장 | 유니버스·재무·촉매·수급·AI점수 | `QuantScore`, `RankingSnapshot(rows, sha256)` | 배치(일/주) | 구성요소 결측은 중립 50+플래그. 모드 오류는 `ValueError` | 스냅샷은 **불변 append-only**. 덮어쓰기 금지 |
| ⑩ | `evidence.py` | AI 점수의 근거·버전 관리 | `doc_ids`, 점수, 모델 버전 | `AiAssessment` | 온디맨드(AI 실행) | 미래·미존재 근거 인용은 `EvidenceError`. 근거 0건은 스키마 거부 | (prompt_version, evidence digest) 키로 재호출 방지 |
| ⑪ | `recommendations.py` | 추천 이력 append-only, 상태 전이 | 스냅샷 행, 가설, 상태 | `Recommendation` JSONL | 배치(주간)·온디맨드 | 중복 `rec_id`·사유 없는 DROPPED는 `LedgerError` | 파일 자체가 원장. 수정 없음 |
| ⑫ | `tracking.py` | 추천 이후 수익률 라벨(5/20/60세션) | 시세(미래 포함), 벤치마크 | `TrackingResult(horizons, excess, MAE/MFE)` | 배치(일/주) | 이력 부족은 `None`+`INSUFFICIENT_HISTORY`. **0 아님** | (as_of, horizon) 키. 라벨은 재계산 가능 |
| ⑬ | `backtest.py` | as_of 루프, 불변성 검증, 점검, CSV 규격 | `PitStore`, 리밸런스 날짜 | `RankingSnapshot[]`, `audit_run()`, CSV | 배치(백테스트 실행) | 해시 불일치 시 `verify_invariance`가 False+진단 문자열 | 원장 JSONL. 최초 해시가 기준 |
| ⑭ | `report.py` | JSON → 주간·일간 Markdown | 리포트 payload(§E) | Markdown 파일 | 배치(일/주)·온디맨드 | 필수 필드 없으면 `ReportError`. 기준 미달은 **버리고 집계** | 같은 payload → 바이트 동일 출력(재생성 비교 가능) |

### A.4 함수·클래스 인터페이스 (요약 시그니처)

| 모듈 | 공개 인터페이스 |
|---|---|
| `schema` | `PitRecord(ticker, data_date, published_at, as_of, source, first_collected_at, revisions, model_version)` · `ListingRecord`·`PriceBar`·`FundamentalRecord`·`DisclosureRecord`·`FlowRecord`·`IndustryRecord`·`AiAssessment` · `record.corrected(published_at, as_of, source, reason, changes, **updates)` · `validate(rec) -> list[Violation]` · `require_valid(rec)` · `canonical_json(obj)` · `sha256_hex(obj)` |
| `pit` | `PitStore.append(rec) -> record_id` · `.extend(recs)` · `.as_of(t, table=None, strict=True) -> tuple[PitRecord,...]` · `.audit(t)` · `.fingerprint(t)` · `.leak_report(other, t, changed_rows)` · `.clone()` · `assert_pit(records, t)` · `future_records(recs,t)` · `split_at(recs,t)` · `dump_jsonl(store,path,t)` |
| `corporate_actions` | `CodeChange(old,new,effective_date)` · `TickerMap.changes/add/current(ticker,as_of)/alias_chain` · `CorporateAction(kind,ticker,effective_date,ratio,counterpart)` · `price_factor` · `share_factor` · `adjust_bars(bars,actions)` · `adjust_shares(shares,actions,before)` · `join_on_code_change(old,new,change)` |
| `universe` | `UniverseConfig(...).fingerprint()/sensitivity_variants()` · `build_universe(store,t,config) -> UniverseSnapshot` · `.tickers/.funnel()/.payload()` |
| `dart` | `DartCollector.fetch_filings/fetch_statements/fetch_corp_codes`(전부 `NetworkDisabled`) · `filing_as_of(published_at, at=18:00)` · `filing_to_record(raw, as_of, model_version, marcap)` · `statements_to_record(...)` |
| `statements` | `normalize_accounts(raw, scale, strict)` · `choose_statement_basis(sector, available) -> (basis, reason)` · `view_of(record, reason)` · `growth(cur, prev)` · `pick_latest(records,t)` · `quality_flags(accounts)` |
| `disclosures` | `classify(title, body="") -> Classification` · `materiality(amount, marcap)` · `apply_classification(record, body, contract_amount, marcap)` · `summarize(records)` |
| `catalysts` | `detect(ticker,t,disclosures,view,industry_signal,flow,valuation, sector_per=, sector_pbr=, growth=) -> tuple[Catalyst,...]` · `aggregate_strength(catalysts)` |
| `industry` | `SECTOR_INDICATORS` · `load_signal(store,t,sector)` · `tailwind(store,t,sector) -> (float, IndustrySignal)` |
| `valuation` | `compute_valuation(ticker,as_of,marcap,view)` · `sector_median(values)` · `relative_to_sector(value,median)` |
| `flows` | `adv20(bars,window=20)` · `summarize(ticker,as_of,bars,flows,window=20)` · `collect_summaries(t,bars_by,flows)` |
| `scoring` | `score_quant(tickers, valuations, views, catalysts, flows, growths, weights)` · `rank(names, quant, ai, as_of=, mode=, universe_label=, universe_fingerprint=, ai_blend=) -> RankingSnapshot` · `ablation_table(snapshots)` · `SnapshotLedger.append/first_hash/entries` |
| `evidence` | `build_assessment(store,t,ticker,score_ai,doc_ids,rationale,model_version,human_reviewed)` · `latest_assessments(store,t)` · `coverage(tickers,assessments)` |
| `recommendations` | `Recommendation(...)` · `RecommendationLedger.append/rows/open_positions/status_of/rank_changes` · `make_rec_id(as_of,ticker,status)` |
| `tracking` | `track(store,ticker,as_of,horizons=(5,20,60), benchmark="IND:KOSPI")` · `track_snapshot(store,snapshot)` · `hypothesis_status(result,horizon,threshold)` |
| `backtest` | `PipelineConfig(universe, mode, ai_blend, bench_horizons)` · `run_pipeline(store,t,config) -> PipelineResult` · `verify_invariance(before,after,t,config) -> (ok, diagnosis, snap, snap)` · `run_backtest(store,days,config,ledger)` · `verify_ledger(...)` · `export_snapshot_csv(snapshot,path)` · `export_spec()` · `audit_run(store,result)` |
| `report` | `build_weekly(payload)` · `build_daily(payload)` · `validate_weekly/validate_daily` · `write_report(payload,kind,root)` · `weekly_path(root,week)` · `daily_path(root,day)` |

### A.5 실행 단위와 스케줄

| 실행 | 시각(KST) | 하는 일 | 산출물 |
|---|---|---|---|
| 일간 배치 | 18:30 | DART 저녁 공시 수집 → 정규화·분류 → 시세·수급 갱신 → 유니버스 → 점수·스냅샷 → 일간 리포트 → 추적 라벨 갱신 | `snapshots/{as_of}.jsonl`, `reports/daily/…` |
| 주간 배치 | 금 19:00 | 주간 스냅샷 확정 → 신규 후보·집중 후보 선정 → 추천 원장 기록 | `recommendations/{YYYY}.jsonl`, `reports/weekly/…` |
| 월간 배치 |매월 첫 거래일 | 재무제표 전량 재정규화, 상장 마스터 재구성, 폐지 커버리지 집계 | `norm/…`, `universe/…` |
| 온디맨드 | 수시 | AI 심층 분석(⑦), 반증 검토(⑧), 백테스트 재실행, 리포트 재생성, 민감도 실행 | `ai_assessment`, `redteam`, 스냅샷 원장 |

⑦·⑧은 **사람/AI 개입 단계**이고, ①~⑥·⑫·⑭은 개입이 없어도 돈다. 개입이 없으면 `score_ai` 칸이 비고 `AI_MISSING` 플래그가 붙을 뿐, 순위와 리포트는 정상 생성된다. [코드]

### A.6 골격 실행 결과 [실행]

```bash
cd kr-alpha-finder/research
python3 -m pytest                      # 112 passed
python3 -m alpha_finder.cli demo --out /tmp/af-demo
python3 -m alpha_finder.cli invariance --out /tmp/af-demo
```

```
universe: 6종목 / 제외 10건
top: ['100005', '100002', '100001', '100003', '100004']
snapshot sha256: e3a62856791c21676d306743b7bc55aa5f34c45f3175be9485059fe90e7183fb

future records added: 124
hash before: e3a62856791c21676d306743b7bc55aa5f34c45f3175be9485059fe90e7183fb
hash after : e3a62856791c21676d306743b7bc55aa5f34c45f3175be9485059fe90e7183fb
invariant: True
PIT 불변성 통과: t 시점 순위 해시 동일
```

합성 유니버스 6종목(2026-11-30 18:00 KST):

| 순위 | 종목코드 | 이름 | score_quant | score_ai | score_total | 플래그 |
|---|---|---|---|---|---|---|
| 1 | 100005 | 합성반도체 | 65.22 | 70.0 | 67.13 | — |
| 2 | 100002 | 합성전기 | 54.88 | 82.0 | 65.73 | — |
| 3 | 100001 | 합성소재 | 52.64 | 78.0 | 62.79 | — |
| 4 | 100003 | 합성바이오 | 65.95 | — | 59.57 | `AI_MISSING` |
| 5 | 100004 | 합성기계 | 44.43 | 45.0 | 44.66 | — |
| 6 | 100006 | 합성화학 | 41.06 | — | 44.64 | `NO_CATALYST`, `AI_MISSING` |

> 합성 값이다. 이 순위에는 어떤 의미도 없다. "파이프라인이 끝까지 돈다"는 증거일 뿐이다.

---

## B. 데이터 무결성 — 8필드 + 기업행위 + PIT

### B.1 8필드 정의 [코드]

| # | 이름 | 필드 | 타입 | 규칙 |
|---|---|---|---|---|
| 1 | 종목코드 | `ticker` | `str` | `^\d{6}$` 또는 네임스페이스 id(`SEC:`, `IND:`, `MKT:`) |
| 2 | 데이터 기준일 | `data_date` | `date` | 값이 기술하는 기간의 끝(결산일·세션일). `datetime` 불가 |
| 3 | 실제 공시일 | `published_at` | `date` | DART 접수일·공표일. 추정일 금지 |
| 4 | 정보 이용 가능 시각 | `as_of` | tz-aware `datetime` | 그 순간 의사결정이 정당하게 쓸 수 있었던 시각. **KST 필수** |
| 5 | 원본 출처 | `source` | `str` | `PREFIX:payload`. prefix는 `DART/KRX/KIND/FSS/BOK/KOSIS/CUSTOMS/BROKER/IR/MANUAL/DERIVED/FIXTURE/AI`만 허용 |
| 6 | 최초 수집일 | `first_collected_at` | tz-aware `datetime` | 이 버전을 처음 저장한 시각. `as_of` 이상 |
| 7 | 정정·수정 이력 | `revisions` | `tuple[Revision,...]` | seq 1..n 연속, `changes=(필드,이전,이후)` |
| 8 | 분석 모델 버전 | `model_version` | `str` | 빈 값·`unknown`·`n/a`·`tbd`·`0` 거부 |

`as_of`를 `published_at`과 분리한 이유: 금요일 18:00에 접수된 공시는 그날 15:30 종가 기준 실행에서 쓸 수 없고, 나중에 나온 정정 공시가 과거에 쓴 값을 소급해 바꾸면 백테스트가 미래를 본 것이 된다. 두 값을 한 칸으로 합치면 이 구분이 사라진다.

### B.2 검증 규칙 [코드]

| # | 규칙 | 위반 코드 | 거부 지점 |
|---|---|---|---|
| R1 | 8필드 모두 존재 | (dataclass 필수 인자) | 생성 시 |
| R2 | `ticker` 형식 | `BAD_TICKER` | `validate`/`append` |
| R3 | 날짜 필드는 `date`(≠`datetime`), 시각 필드는 tz-aware | `BAD_TYPE`, `NAIVE_DATETIME` | 동일 |
| R4 | `data_date ≤ published_at ≤ as_of.date()` | `ORDER` | 동일 |
| R5 | `first_collected_at ≥ as_of` | `ORDER` | 동일 |
| R6 | `source` prefix 등록 | `BAD_SOURCE`, `UNKNOWN_SOURCE` | 동일 |
| R7 | `revisions` seq 연속(1..n), 공시일 비감소, `as_of` 비감소 | `SEQ_GAP`, `ORDER` | 동일 |
| R8 | `model_version` 필수(가짜 버전 금지) | `MISSING_MODEL_VERSION` | 동일 |
| R9 | AI 점수는 근거 공시 id 필수 | `MISSING_EVIDENCE` | `AiAssessment` |
| R10 | 산업 레코드는 `unavailable=True ⇔ value=None` | `CONFLICT`, `MISSING` | `IndustryRecord` |
| R11 | 같은 레코드의 같은 버전 중복 저장 금지 | `DuplicateRecord` | `PitStore.append` |
| R12 | 정정은 **새 버전**으로만. seq 건너뛰기·`as_of` 역행 금지 | `AppendOnlyViolation` | `PitStore.append` |

`SchemaError`는 위반 목록을 전부 모아 한 번에 던진다(첫 위반에서 멈추지 않는다). 저장 전에 검증하므로 **부분 저장이 생기지 않는다**.

### B.3 기업행위 처리 — "어느 테이블에서 어떤 키로"

| 사건 | 테이블 | 키 / 필드 | 처리 | 코드 |
|---|---|---|---|---|
| 종목코드 변경 | `ticker_alias` | `(old, effective_date) → new` | `TickerMap.current(code, as_of)`로 정규화, `alias_chain`으로 전체 이력 | `CodeChange`, `TickerMap` |
| 합병 | `corporate_action` | `kind="MERGER"`, `counterpart` | 피합병 종목은 `delisting_date`, 합병 전 시세는 `join_on_code_change`로 연결 | `CorporateAction` |
| 분할(인적분할) | `corporate_action` | `kind="SPINOFF"`, `counterpart` | 신설 종목은 `listing_date`로 유니버스 최소 이력에 걸림 | 동일 |
| 신규 상장 | `listing` | `listing_date` | `listing_date > t` → `NOT_YET_LISTED`; 상장 250세션 미만 → `SHORT_HISTORY` | `build_universe` |
| 상장폐지 | `listing` | `delisting_date` | `≤ t`면 유니버스 제외. **과거 t에서는 포함**(폐지 종목을 과거에 지우지 않는다) | 동일 |
| 감자·증자·액면분할 | `corporate_action` | `ratio`(신주/구주) | 가격 `adj_factor` 누적, 주식수 `share_factor` 누적. 원주가·수정주가 분리 보존 | `adjust_bars`, `adjust_shares` |
| 연결 vs 별도 | `fundamental` | key = `(ticker, fiscal_end, basis)` | basis를 **키에 넣어** 두 계열이 섞이지 않게 함 | `choose_statement_basis` |
| 수정주가 vs 원주가 | `price` | `close`(원), `adj_factor` | `adj_close = close × adj_factor`. 수익률은 `adj_close`만 사용 | `PriceBar.adj_close` |

> 위 표의 테이블 이름은 **논리 스키마다**. 연구 단계에서는 `PitStore`(메모리)와 JSONL로 구현되어 있고, 실제 DB 테이블은 데이터 파이프라인이 붙을 때 같은 키로 만든다. 키 구성(예: `fundamental = (ticker, fiscal_end, basis)`, `price = (ticker, session_date)`)은 그대로 쓴다.

### B.4 연결 vs 별도 — 선택 규칙 [설계·코드]

| 순위 | 조건 | 선택 | 이유 |
|---|---|---|---|
| 1 | 섹터가 `HOLDING`/`FINANCE`이고 별도 있음 | **별도(SEPARATE)** | 지주·금융은 모회사 자체 현금흐름·배당 여력이 평가 대상. 연결은 참고 컬럼 |
| 2 | 연결 있음 | **연결(CONSOLIDATED)** | 기본 규칙. 종속회사 실적이 상승 가설의 원천 |
| 3 | 연결 없음, 별도만 | 별도 + 사유 기록 | 결측을 숨기지 않음 |
| 4 | 둘 다 없음 | `AccountMappingError` → 상위에서 `DATA_MISSING` | 추정 대체 금지 |

### B.5 PIT 계약 [코드]

```python
PitStore.as_of(t, table=None, strict=True) -> tuple[PitRecord, ...]
```

- `t`는 **tz-aware**여야 한다. naive면 `PITViolation`.
- 논리 레코드(테이블+키)마다 `as_of ≤ t`인 버전 중 **최신 revision** 하나만 반환한다.
- 같은 seq 버전이 둘 이상 잡히면 `PITViolation`(데이터 오류를 덮지 않는다).
- `strict=True`면 반환 직전에 `assert_pit`으로 **미래 레코드 혼입을 재검사**한다.
- 감사: `audit(t)` → 레코드 수·테이블별 수·최신 `as_of`. 지문: `fingerprint(t)` → 내용 해시.
- 조합 데이터(조인 결과)를 별도로 받는 경로에는 `assert_pit(records, t)`를 직접 건다.

`PitStore`는 append-only다. 정정은 `record.corrected(...)`가 만든 **새 버전**을 append하고, 이전 버전은 그대로 남는다. 그래서 "그때 무엇을 알고 있었나"를 언제든 다시 물을 수 있다.

### B.6 결측·불가 상태 규약 — "0으로 채우지 않는다" [코드]

| 상황 | 표현 | 점수 영향 | 리포트 표기 |
|---|---|---|---|
| 산업 지표 없음 | `IndustrySignal(unavailable=True, value=None)` | 그 서브팩터는 **적용 가능 집합에 남고 미측정** → 블록 30% 초과 결측이면 `SCORE_INCOMPLETE` | "산업 지표 결측" |
| 수급 없음 | `FlowSummary(net_buy_20d=None)` + `FLOW_MISSING` | 수급 블록(b4)은 **영구 제외**(가중 0) — 50으로 채우지 않는다 | "b4 제외" |
| 밸류에이션 입력 없음 | `Valuation(per=None, missing=(...))` | PER·PEG는 **적용 불가**(키 없음), PBR·EV/EBITDA만으로 70% 미달이면 `SCORE_INCOMPLETE` | "밸류에이션 결측" |
| 상장주식수 없음 | 유니버스 `DATA_MISSING` 제외 | 순위에서 빠짐 | 제외 사유 집계 |
| 미래 수익률 이력 부족 | `horizons[h]=None` + `INSUFFICIENT_HISTORY:h` | 해당 없음 | "미확정" |
| AI 미평가 | `score_ai=None` + `AI_MISSING` | **미평가**(50 블렌드 금지) — `score_total`은 정량과 같다(가중 0%) | "AI 미평가" |
| 종목이 점수 미산출 | `QuantScore.score_quant=None` + `SCORE_INCOMPLETE` | **순위 행이 아니라 `snapshot.incomplete`에 남는다**(조용히 사라지지 않음) | "미산출: <블록>" |

> **D15 패치 (2026-12-08).** 이 표의 두 행이 이전 버전과 반대다. 코드는 결측 성분을 `NEUTRAL = 50.0`으로 채웠고(`scoring.py`), 그것이 순위를 인위적으로 중앙으로 밀었다. 지금은 **중립 상수 자체가 코드에 없다**.

---

## C. 종목 선별 파이프라인 10단계 + 유니버스 가설

### C.1 10단계 표

| 단계 | 이름 | 입력 | 출력 | 산출물 경로 | 중단 조건 |
|---|---|---|---|---|---|
| ① | 코스피·코스닥 중소형주 전체 수집 | 상장 마스터, 일별 시세 | `UniverseSnapshot`(전 종목 후보) | `data/universe/{as_of}.json` | 상장 마스터 결측 → 빈 유니버스 + 경고(중단 아님) |
| ② | 유동성·기본 위험 조건 | ① + 시총·ADV20·관리/정지/폐지 | 멤버·제외 목록 | 동일 파일의 `members[]`/`excluded[]` | 멤버 0이면 ⑥까지 진행해 **0종목 스냅샷** 생성 |
| ③ | 재무제표 정량 분석 | `FundamentalRecord` 2개년 | `StatementView`, `growth` | `norm/fundamentals/…` | 재무 결측 → `DATA_MISSING`·중립(중단 아님) |
| ④ | 주요 상승 촉매 분석 | 공시·재무·산업·수급·밸류 | `Catalyst[]`(근거 필수) | 스냅샷과 함께 저장 | 근거 없는 촉매 생성 시 `ValueError` |
| ⑤ | 기업가치 대비 주가 평가 | 시총·재무 | `Valuation`(배수·결측 사유) | 스냅샷 | 결측 다수여도 중립+플래그로 진행 |
| ⑥ | 종합 점수·순위 | ③~⑤ | `RankingSnapshot` + SHA-256 | `data/snapshots/{as_of}_{mode}.jsonl` | 규칙 버전이나 유니버스 config 지문이 다르면 해시가 달라져 **비교 불가**(같은 것으로 인용 금지) |
| ⑦ | 상위 종목 AI 심층 분석 **(AI·사람 개입)** | 상위 N + 근거 공시 | `AiAssessment` | `ai_assessment` | 근거 `as_of` 위반 시 `EvidenceError` |
| ⑧ | 조이 반증 검토 **(사람 개입)** | ⑦ 결과 + 가치함정 기준 | `redteam_review`(§F.3) | `redteam/{as_of}.json` | 반증 실패 시 `DROPPED` 사유 필수 |
| ⑨ | 최종 관심종목 목록 | ⑥~⑧ | `Recommendation` 원장 | `recommendations/{YYYY}.jsonl` | 기준 미달이면 0종목 |
| ⑩ | 향후 주가·기업가치 변화 추적 | 추천 + 미래 시세 | `TrackingResult`, 가설 상태 | `tracking/{as_of}.json` | 이력 부족 → `None`(0 아님) |

**⑦·⑧이 없어도 ①~⑥·⑩은 돈다.** 코드에서 `PipelineConfig(mode="quant_only")`가 그 경로이고, 테스트 `test_quant_only_mode_hides_ai`가 확인한다. AI 칸은 `None`+`AI_MISSING`으로 남는다.

### C.2 유니버스 연구 가설 [가설]

| 항목 | 값 | 지위 |
|---|---|---|
| 시가총액 | **500억 ~ 3조 원** | `HYPOTHESIS_V0`. 사전 확정 최적값 아님 |
| ADV20 | **30억 원 이상** | 동일 |
| 최소 상장 이력 | 250세션 | 상장 직후 왜곡 제거 |
| ADV 창 | 20세션 | 표준 |
| 관리 이력 미확보 | 기본 **제외** (`missing_policy="exclude"`) | 보수적. `"flag"`는 민감도용 |
| 우선주·리츠·스팩·ETF | 기본 제외 | 각각 `include_*` 스위치로만 포함 |

**민감도 9조합** (`UniverseConfig.sensitivity_variants()` [코드]):

| 시총 하한 | ADV 10억 | ADV 30억 | ADV 50억 |
|---|---|---|---|
| 300억 | sens-300억-10억 | sens-300억-30억 | sens-300억-50억 |
| 500억 | sens-500억-10억 | sens-500억-30억 (**값은 hypothesis-v0과 동일**) | sens-500억-50억 |
| 1,000억 | sens-1000억-10억 | sens-1000억-30억 | sens-1000억-50억 |

격자는 **민감도·PBO 계산에만** 쓴다. 여기서 최고 조합을 골라 기본값으로 옮기지 않는다(옮기면 사후 선택). [설계]

**유동성 캡·슬리피지 가정** [가설, 실행 전 고정]:

| 항목 | 값 | 비고 |
|---|---|---|
| 주문 1건 상한 | `min(ADV20 × 0.5%, 당일 거래대금 × 1%)` | 회전·충격 비용 완화 |
| 슬리피지(편도) | 0.10% / 스트레스 0.30% | 소형주 호가 스프레드 가정 |
| 왕복 비용(참고) | 0.53% / 스트레스 0.96% | 기존 smallmid 사전 등록과 같은 정의. **이 엔진은 비용을 적용해 순위를 내지 않는다** — 비용은 백테스트(⑬, 점점) 입력 |

### C.3 제외 규칙 [코드]

| 대상 | 판정 | 사유 코드 |
|---|---|---|
| 우선주(`security_type=PREFERRED`) | 제외(`include_preferred=False`) | `SECURITY_TYPE` |
| 리츠 | 제외 | `SECURITY_TYPE` |
| 스팩 | 제외 | `SECURITY_TYPE` |
| ETF·ETN | 제외 | `SECURITY_TYPE` |
| 관리종목 | 제외 | `ADMIN_ISSUE` |
| 관리·경고 이력 미확보 | 제외(기본)/플래그(민감도) | `ADMIN_UNKNOWN` |
| 거래정지 | 제외 | `TRADING_HALT` |
| 상장폐지(`delisting_date ≤ t`) | 제외 | `DELISTED` |
| 상장 전(`listing_date > t`) | 제외 | `NOT_YET_LISTED` |
| 시총 미달·초과 | 제외 | `MARCAP_LOW`, `MARCAP_HIGH` |
| ADV 미달 | 제외 | `ADV_LOW` |
| 상장 이력 부족 | 제외 | `SHORT_HISTORY` |
| 상장주식수 등 필수 결측 | 제외 | `DATA_MISSING` |
| 섹터 태그 결측 | **제외 아님** — 플래그 | `SECTOR_UNKNOWN` |

### C.4 점수식 — 무극이 §6.1 6블록 단일식 (결정 ①, 2026-12-08) [코드]

```
S_block = 100 × (0.35·b1 + 0.29·b2 + 0.18·b3 + 0.12·b5 + 0.06·b6)   # b4 영구 제외
score_quant = score_af_v2 = S_block
score_total = 0.60… → (1 − 0.0)·score_quant + 0.0·score_ai = score_quant   # G3 전 AI 0%
```

| 블록 | 등록 배점 | 서브팩터(내부 배점) | 이번 반복 입력 |
|---|---|---|---|
| `b1` 실적 | 35 | `rev_yoy`10 · `g_accel`8 · `opm_d`7 · `op_yoy`5 | 전년 동기 재무에서 3개(가속은 3개년 필요 → **키 없음**) |
| `b2` 수주·공시 | 29 | `c_ratio`8 · 주주환원7 · `new_business`6 · `c_size`4 | **원천 [미착수]** → 원천 부재 블록으로 선언(§C.4.1) |
| `b3` 저평가 | 18 | EV/EBITDA역5 · PER역4 · PBR역3 · PEG역3 | 밸류에이션 배수 역수(적자 기업은 PER·PEG **적용 불가**) |
| `b4` 수급 | **0** | `flow20`7 · `persist`4 · 외국인4 | **영구 제외**(결정 ①·D5). 도입은 `af-quant-v2` 별도 버전 |
| `b5` 산업 | 12 | 업종 선행지표 가속6 · 업종지수 120일 모멘텀4 | 선행지표만(지수 시계열 **G0 #4 부재** → 키 없음) |
| `b6` 기술 | 6 | 20일 변동성역2 · MA20 이격1 · 60일 추세1 · 거래대금 급증 회피1 | 가격 300세션에서 4개 계산 |

#### C.4.1 계산 규칙 [코드]

1. **백분위**: 각 서브팩터를 시점별 횡단면 백분위(0~1)로 바꾼다. 관측 1개면 백분위가 없으므로 **`None`**(50 아님).
2. **적용 가능 기준(D1의 훅)**: 그 종목에 적용되는 서브팩터만 분모에 넣는다(키 없음 = 적용 불가, `None` = 적용 가능하나 미측정).
3. **블록 성립**: 적용 가능 배점의 **70% 이상**이 실제 값이면 성립, 아니면 `SCORE_INCOMPLETE:<블록>`. 블록 점수는 내부 배점 **가중평균**이다.
4. **블록 부재 재정규화**: 원천이 전 기간 없는 블록은 **실행 한 번에 한 번** 빼고 남은 가중을 100으로 재산정한다(시점별·종목별 재정규화 금지 — 무극이 §6.4). 적용한 가중 map과 `WEIGHT_RENORM:<블록>` 플래그가 **스냅샷 해시에 들어간다**.
5. **미산출은 순위 제외**: `score_quant=None`인 종목은 `snapshot.incomplete`에 사유와 함께 남는다. 0종목도 정상이다.

> 이번 반복에서 실제로 적용한 가중은 `b1 0.49296 · b3 0.25352 · b5 0.16901 · b6 0.08451`이다. b4는 영구 제외, **b2는 원천 부재로 이번 실행에서 제외**했기 때문이다(합 1.0). b2 파싱이 붙으면 가중은 등록값 `35/29/18/12/6`으로 돌아가고, 그 순간 `RULE_VERSION`을 올려 **새 원장**으로 시작한다.

동점 정렬은 `(총점 desc, 정량 desc, 종목코드 asc)`로 결정적이다. `AF_rank`는 **순위 점수**이며 확률·기대수익률이 아니다.

### C.5 G0 4건 — "없으면 어떻게 동작하는가" [설계·코드]

| # | 없는 데이터 | 동작 | 코드/표기 |
|---|---|---|---|
| 1 | 날짜별 관리·경고 이력 | `ListingRecord.admin_known=False` → 기본 제외, `missing_policy="flag"`면 포함+`ADMIN_UNKNOWN` 플래그. **"이력 없음"을 "관리 아님"으로 읽지 않는다** | `build_universe` |
| 2 | 시점별 섹터 태그 | `sector=None` → `SECTOR_UNKNOWN`. **결정 ⑥(조건부 통과)**: 업종 태그는 사업보고서 연 1회 갱신을 전제로 하고, `UniverseConfig.sector_lookahead=True`일 때 결과 라벨에 `SECTOR_LOOKAHEAD` + 수축 추정·업종 쿼터 검사를 고정 표기한다. 태그가 진짜 PIT 시계열이 되면 플래그를 내린다 | `_sector_medians`, `build_universe` |
| 3 | 폐지 종목 커버리지 2.5% | 생존편향 경고를 결과 머리에 고정. `audit_run()`의 `delisted_in_universe`와 함께 "폐지 커버리지"를 리포트에 적고, **게이트 통과 판정에는 쓰지 않는다** | `audit_run` |
| 4 | 코스피 지수 일별 | `TrackingResult.excess[h]=None` + 벤치마크 미적용 표기. **0으로 채우지 않는다** | `tracking.track` |

---

## D. 자동 검증 구조

### D.1 순위 스냅샷 구조와 해시 [코드]

```json
{
  "schema": "kr-alpha-finder/ranking-v1",
  "as_of": "2026-11-30T18:00:00+09:00",
  "mode": "total",
  "rule_version": "af-rank-v1",
  "universe_label": "hypothesis-v0",
  "universe_fingerprint": "3e0c7d08268e",
  "rows": [
    {"rank": 1, "ticker": "100005", "name": "합성반도체",
     "score_quant": 65.215497, "score_ai": 70.0, "score_total": 67.129298,
     "flags": [], "evidence": ["FIX-2026-1103"]}
  ]
}
```

- `sha256` = 정규 JSON(키 정렬, 공백 없음, float 8자리 반올림)의 SHA-256. 실행 환경·딕셔너리 순서·부동소수 잔차에 흔들리지 않게 하려는 것.
- 해시 입력에 **유니버스 config 지문**과 **규칙 버전**이 들어간다. 유니버스를 넓히거나 가중치를 바꾸면 해시가 달라지는 것이 정상이고, 그래서 서로 다른 조건의 순위를 같은 것으로 착각하지 않는다.
- 원장(`SnapshotLedger`)은 JSONL append-only. 같은 날짜를 다시 계산하면 **새 줄**이 붙고, 검증은 **최초 줄의 해시**와 비교한다.

### D.2 불변성 테스트 — 양방향 [코드]

| 테스트 | 하는 일 | 기대 |
|---|---|---|
| `test_snapshot_hash_is_stable_across_runs` | 같은 스토어로 두 번 계산 | 해시 동일 |
| `test_future_data_does_not_change_past_ranking` | 미래 레코드 124건 추가 후 `as_of(t)` 재계산 | 해시 동일 |
| `test_future_data_does_not_change_quant_only_ranking` | AI 제외 모드에서도 | 해시 동일 |
| `test_knowable_correction_does_change_the_ranking` | **t 이전**에 알 수 있던 정정을 추가 | 해시 **달라짐** + `accounts` 지목 |
| `test_future_price_bars_only_move_labels` | 미래 바 추가 | 진입가는 같고 5세션 수익률 라벨은 생김 |
| `test_ranking_at_earlier_t_is_also_invariant` | 다른 t(10/30)에서도 | 해시 동일 |
| `test_snapshot_hash_covers_universe_config` | 시총 상한 확대 | 해시 달라짐 |
| `test_snapshot_hash_covers_rule_version` | 규칙 버전 변조 | 해시 달라짐 |

두 번째가 핵심이다. **통과만 가능한 테스트는 아무것도 증명하지 않는다.** 그래서 "알 수 있던 정정은 반드시 순위를 바꾼다"를 함께 넣어, 하네스가 실제로 누출을 감지할 수 있음을 보였다.

미래 데이터에 포함한 것 [실행]:

| 종류 | 건수 |
|---|---|
| 미래 일별 시세(10세션 × 15종목) | 120 |
| 100001 매출액 정정(정정 공시일 12/04, `as_of` 12/04 18:00) | 1 |
| 신규 수주 공시(12/03) | 1 |
| 산업 지표 추가(12/05) | 1 |
| AI 재평가(12/05, score 95) | 1 |
| **합계** | **124** |

### D.3 누출 진단 출력 [실행]

불변성이 깨졌을 때, 어느 **컬럼**이 움직였는지 지목한다. 아래는 t 이전에 알 수 있던 정정을 일부러 넣어 실패시킨 예시다.

```
PIT 불변성 실패 @ 2026-11-30T18:00:00+09:00
  누출 의심 컬럼: accounts x1
  t 시점에 선택되는 레코드 버전이 바뀐 건수: 1
  영향 종목: 100001
  순위가 바뀐 종목: 100001, 100002, 100003, 100004, 100005, 100006
```

`verify_invariance(before, after, t)`가 `(False, 진단문자열, 스냅샷, 스냅샷)`을 돌려주므로, 백테스트 실행 로그에 그대로 남길 수 있다. `as_of`·`source` 같은 메타데이터는 "버전이 바뀌었다"로 따로 세고, 내용 컬럼(`accounts`, `close` 등)만 누출 후보로 올린다.

### D.4 추가 검사 5종 [코드]

`audit_run(store, result)`가 실행마다 남긴다.

| 검사 | 필드 | 기대값 |
|---|---|---|
| 미래 레코드 혼입 | `future_records` | 저장된 미래 레코드 수(랭킹에 안 들어갔다는 증거는 해시로) |
| 상장폐지 종목 포함 | `delisted_in_universe` | **0** (아니면 상장 마스터를 잘못 읽은 것) |
| 유니버스 재구성 | `universe_reconstruction.same_tickers/same_config` | 둘 다 true |
| 결측률 | `missing_rate.universe_flags`, `missing_rate.score_flags` | 유니버스·점수별 결측 비율 |
| 저장 규모 | `stored_records` | 레코드 수(성능·캐시 점검) |

실제 출력 예(합성 6종목):

```
future_records: 0, delisted_in_universe: 0
universe_reconstruction: {same_tickers: true, same_config: true}
missing_rate.score_flags: {NO_CATALYST: 0.1667}
```

### D.5 정량 vs AI 정성 분리 [코드]

| 칸 | 저장 위치 | 성과 계산 |
|---|---|---|
| `score_quant` | `RankingSnapshot.rows[].score_quant` | 정량만의 IC·상위/하위 스프레드 |
| `score_af_v2` | 같은 행 (병렬 칸) | 같은 식의 명시적 사본 — 과거 `af-rank-v1` 스냅샷과 섞이지 않게 한다 |
| `score_ai` | 같은 행 + `AiAssessment.evidence_doc_ids`, `model_version` | AI만의 IC, 커버리지, 인간 검토 반려율 |
| `score_total` | 같은 행 | 합산 성과. G3 전에는 **`score_total == score_quant`**(AI 가중 0%) |

- `mode="quant_only" | "total" | "ai_only"` 세 실험이 같은 코드로 돈다. `ablation_table()`이 종목별 세 순위를 나란히 놓는다.
- **AI 가중치는 `AI_BLEND = 0.0`이 등록값**이다(결정 ②, 2026-12-08). 0이 아닌 값으로 돌리면 스냅샷에 `AI_BLEND_NONZERO` 플래그가 붙어 등록 설정과 구분된다. G3 통과 후에만 재심한다.
- AI 점수는 **근거 공시 id + `as_of` + 모델 버전**이 없으면 저장되지 않는다(`MISSING_EVIDENCE`).
- 미래 공시를 인용한 평가는 `EvidenceError`로 거부한다(테스트 `test_ai_assessment_with_future_evidence_is_refused`).
- 조이 반증에서 뒤집힌 AI 점수는 삭제하지 않고 `human_reviewed`/상태로 남겨 **반려율**을 센다.

### D.6 한계 — 아직 증명되지 않은 것

- 불변성은 **합성 데이터**에서만 확인했다. 실데이터에서 결측·정정·코드 변경이 섞이면 새로 돌려야 한다.
- `as_of` 값 자체가 틀리면(예: 모든 공시를 자정으로 기록) 불변성 테스트는 통과한다. **입력 시각의 정확성은 테스트가 아니라 수집 규약이 지켜야 한다** — 그래서 `filing_as_of`가 기본 18:00을 쓰고, 호출자가 시각을 넘기게 했다.
- AI 계층은 스키마·근거 검증까지만. 프롬프트·모델·비용·환각 검증은 별도 과제다.
- 성과(수익률·IC·게이트)는 **아직 하나도 측정되지 않았다**. 이 문서 어디에도 수익 추정치가 없다.

---

## E. 주간·일간 리포트 규격

### E.1 주간 리포트

파일: `kr-alpha-finder/data/reports/weekly/{YYYY}/{YYYY-Www}.md`

| 필드 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `week` | `str` | ✔ | `2026-W49` |
| `as_of` | ISO datetime | ✔ | 기준 시점 |
| `snapshot_sha256` | `str` | ✔ | 순위 스냅샷 해시 |
| `rule_version` | `str` | | 규칙 버전 |
| `universe` | object | | `members`, `excluded`, `label`, `config_fingerprint` |
| `new_candidates` | array | ✔ | **최대 10**, 기준 `score_total ≥ 60` |
| `new_candidates[].ticker/name` | str | ✔ | |
| `new_candidates[].hypothesis` | str | ✔ | 상승 가설 1문장 |
| `new_candidates[].earnings_or_orders` | str | ✔ | 실적·수주 변화 |
| `new_candidates[].valuation_vs_price` | str | ✔ | 기업가치 대비 현재 가격 |
| `new_candidates[].risks` | str | ✔ | 위험 요인 |
| `new_candidates[].score_total` | float | ✔ | 게이트 판정에 사용 |
| `new_candidates[].rank_change` | str/int | | 전주 대비 순위 변화 |
| `new_candidates[].evidence` | array | | 공시 id |
| `new_candidates[].include_reason` | str | | 게이트 미달인데 넣을 때 **사유 필수** |
| `focus` | array | ✔ | 집중 추적 **최대 5**, 3~5 권장 |
| `rank_changes` | array | | 전주 대비 표 |
| `data_gaps` | array | | 결측·주의 |

**패딩 금지 규칙** [코드]:
- `score_total < 60`이고 `include_reason`이 없으면 **본문에서 빼고** "기준 미달로 제외: N건"만 적는다.
- 상한 초과분(11번째 이후)은 자르고 생성 경고에 남긴다.
- 집중 후보가 3건 미만이면 채우지 않고 "기준 통과 종목이 3건 미만" 경고를 붙인다.
- 신규 0종목이면 `## 1. 신규 상승 후보 (0종목)` + "미달 종목을 채워 넣지 않습니다." — **정상 출력**이다.

### E.2 일간 리포트

파일: `kr-alpha-finder/data/reports/daily/{YYYY}/{YYYY-MM-DD}.md`

| 섹션 키 | 제목 | 내용 |
|---|---|---|
| `new_disclosures` | 신규 공시 | 제목·종목·요지·링크 |
| `earnings_changes` | 실적 변경 | 잠정→확정, 추정 상향/하향 |
| `hypothesis_breaks` | 상승 가설 훼손 | 어떤 가설이 어떤 근거로 깨졌는지, `DROPPED` 사유 |
| `industry_news` | 주요 산업 뉴스 | 선행지표·정책 |
| `flow_spikes` | 수급 급변 | 외국인·기관 순매수 급변 |
| `performance` | 기존 추천 종목 성과 | 5/20/60세션 수익률, 벤치마크 초과, 가설 상태 |

각 섹션 0건이면 "해당 없음."으로 출력하고 헤더에 `(0건)`을 적는다. 없는 뉴스를 만들어 넣지 않는다.

### E.3 생성 스크립트 인터페이스 [코드]

```python
from alpha_finder.report import write_report

result = write_report(payload_dict, "weekly", root="kr-alpha-finder/data/reports")
# -> ReportResult(kind, path, text, warnings)
```

- 입력은 **JSON 직렬화 가능한 dict**. 파일에서 읽어도 되고(`load_payload`), 파이프라인 결과에서 만들어도 된다.
- 같은 payload면 같은 바이트가 나온다(테스트 `test_weekly_report_is_byte_deterministic`).
- 필수 필드 누락은 `ReportError`. 조용히 빈칸으로 두지 않는다.

실제 생성 예(합성 데이터, 2026-W49) — 후보 3종목, 집중 3종목:

```markdown
## 1. 신규 상승 후보 (3종목)

### 1. 합성반도체 (100005) — 종합 67.1

- **상승 가설**: 증설 투자가 가동되면 매출 상한이 확대될 것
- **실적·수주 변화**: 공시 기반 근거는 일간 리포트에서 확인
- **기업가치 대비 현재 가격**: PER 5.5, PBR 1.21
- **위험 요인**: 플래그 없음
- **전주 대비 순위 변화**: 신규
```

### E.4 리포트에서 금지하는 것

- 기준 미달 종목을 수를 맞추려 넣는 것.
- `score_total`을 "상승 확률"로 표기하는 것. 점수는 순위용 상대값이고 확률이 아니다(조이 UI 초안 규칙과 동일).
- 검증되지 않은 AI 서술을 근거 없이 사실처럼 쓰는 것. 근거가 없으면 "근거 없음"으로 적는다.
- 결측을 0이나 "해당 없음"으로 숨기는 것. 결측은 결측으로 적는다.

---

## F. 다른 AI 산출물과의 접점

> 무극이 문서는 **도착했다**(`data/reports/mugeuk-alpha-finder-quant-design.md`, 1,105줄, `cb7eeea`, 2026-12-08 09:20 KST). 아래 F.1은 도착분을 **실제로 읽고** 이름·규칙 차이를 채운 것이다. 이조이·조이·점점 문서는 **아직 미도착**이라 F.2~F.4는 뼈대이며 **[미적용]**으로 표시한다.

### F.1 무극이 — 8필드 이름·규칙 대조 (도착분 반영)

무극이 §2.1은 같은 8필드를 **다른 이름**으로 쓴다. 값·의미는 같고 이름만 다르므로, 저장소에서는 이 엔진 이름을 쓰고 수집·교환 시 아래 표로 변환한다.

| # | 무극이 필드 | 이 엔진 필드 | 타입 차이 | 처리 |
|---|---|---|---|---|
| 1 | `code` | `ticker` | 동일(6자리) | 변환만 |
| 2 | `data_asof` | `data_date` | 동일(`date`) | 변환만 |
| 3 | `disclosed_at` | `published_at` | 동일(`date`) | 변환만. 시장 데이터는 `data_date`와 같음 |
| 4 | `available_at` | `as_of` | 동일(tz-aware) | 변환만. **시각 미상 규칙은 아래 차이 2** |
| 5 | `source` | `source` | 동일(`PREFIX:payload`) | 무극이의 `CALC:<rule_id>`는 이 엔진 `DERIVED:` 계열로 매핑 |
| 6 | `first_collected_at` | `first_collected_at` | 동일 | — |
| 7 | `revision_of` (이전 `rcept_no` 또는 null) | `revisions[]` + `supersedes` | **표현 차이** | 이 엔진이 상위집합. `revision_of`는 `supersedes`가 가리키는 버전의 `source`에서 복원 |
| 8 | `model_version` (`af-<semver>`) | `model_version` | 동일(필수) | 무극이 규칙 `af-v2` 형태 허용. 빈 값 거부는 양쪽 동일 |

#### F.1.1 무극이 규칙 중 이번에 **수용해 코드에 반영한 것** [코드]

| 무극이 규칙 | 반영 위치 | 테스트 |
|---|---|---|
| 시각 미상이면 `disclosed_at` **다음 날 00:00 KST**로 보수 처리(§2.1) | `dart.conservative_as_of(published_at)` | `test_conservative_as_of_is_next_midnight` |
| 유효봉(`valid_bar`)만 사용 — 무거래·OHLC 이상 제외(§2.3) | `PriceBar.valid_bar`, 유니버스 시세 수집에서 제외 | `test_invalid_bars_do_not_count_toward_history_or_adv` |
| 그날 유효 종목 < 100 → **신규 선정 중단**(§2.3) | `UniverseConfig.min_members`(합성 테스트 기본 0, 실데이터 운용 100), `UniverseSnapshot.selection_halted` | `test_selection_halt_below_min_members` |
| 재무값은 공시일 **다음 거래 세션**부터(§2.2 P1) | 수집기가 `as_of`를 다음 세션 09:00 이후로 기록하는 규약(§B.1). 엔진은 `as_of`만 신뢰 | `test_order_data_date_le_published_at_le_as_of` 외 |
| 정정 전 값을 지우지 않음(§2.1) | `PitStore` append-only + `supersedes` | `test_correction_is_invisible_until_its_own_as_of` |

#### F.1.2 남은 차이 2건 (합의 필요)

| # | 무극이 | 이 엔진 | 상태 |
|---|---|---|---|
| 1 | 업종 중립화 `neu(x) = 0.7 × Pct_업종 + 0.3 × Pct_전체`(§2.4) | 현재 **전체 백분위만**(시장중립). 시점별 섹터 태그는 연 1회 사업보고서 기준이라 `SECTOR_LOOKAHEAD` 라벨로 고정했다(결정 ⑥) | **혼합 미구현** — 태그 파싱 후 `scoring`의 백분위 단계에 혼합 + 수축 추정 `w_s = n_s/(n_s+10)` 를 넣는다 |
| 2 | 점수 `V2` 배점·전략 12개(AF-S01~S12)·반영도 R 모델(§3~§6) | **배점·블록 계산은 구현됨**(`scoring.score_af_v2`, `RULE_VERSION=af-v2`, `score_af_v2` 병렬 칸). 전략 12개 신호와 R 모델은 **미구현** | **부분 해소** — 6블록 식은 들어갔다. S01~S12 신호 주입과 R 감점은 무극이 패치본(`mugeuk-af-design-patch-20261208`) 이후에 |

> 두 번째가 핵심이다. 무극이 12전략·23지표·반영도 모델은 이 PR 범위(그릇) 밖이고, 들어올 때 **기존 스냅샷을 덮지 않고 병렬 칸으로** 넣어야 정량/AI 분리와 과거 스냅샷 비교가 깨지지 않는다. 2026-12-08 결정 ①로 **식은 무극이 §6.1, 그릇은 이 엔진**으로 확정됐다.

#### F.1.3 전략 신호 컬럼이 들어올 자리 (예약)

| 무극이 산출물 | 이 엔진 자리 | 규칙 |
|---|---|---|
| `AF-S01`~`AF-S12` 신호(0/1 및 강도) | `QuantScore.components["af_s01"]…` | 기존 4성분과 별도 저장. 가중 합산은 `RULE_VERSION="af-v2"`로 새로 시작 |
| 반영도 지수 `R`(§5.2) | `Valuation` 확장 또는 별도 `reflection` 테이블 | `as_of` 규칙 동일(§5.3 look-ahead 차단) |
| 실적·수주 지표 23개(§4) | `StatementView.accounts` + `FlowRecord` + 공시 파생 | 새 계정 키는 `ACCOUNT_ALIASES`에 추가(이름 충돌 시 문서에 1줄) |
| 폐기·게이트 기준(§7) | `audit_run()`·백테스트 게이트 입력 | 사전 고정값. 결과 보고 바꾸지 않음 |

### F.2 이조이 — 자료원 → 수집 모듈 매핑 [미적용]

| 자료원 | 읽는 모듈 | 레코드 | 확보 불가 시 |
|---|---|---|---|
| OpenDART 공시 | ② `dart.py` | `DisclosureRecord` | 수집 실패 → 그 종목 촉매 없음(`NO_CATALYST`) |
| OpenDART 재무제표 | ② → ③ | `FundamentalRecord` | `DATA_MISSING`/중립 |
| KRX 정보데이터시스템(시세·시총) | ① `universe.py` | `PriceBar` | `NO_PRICE` 제외 |
| KRX 투자자별 매매동향 | ⑧ `flows.py` | `FlowRecord` | `FLOW_MISSING` → 수급 중립 |
| KIND 상장·공시 | ①, `corporate_actions` | `ListingRecord`, `CodeChange` | 상장 마스터 없으면 빈 유니버스 |
| 산업통상자원부·관세청·ECOS·협회 | ⑥ `industry.py` | `IndustryRecord` | `unavailable=True`, 테일윈드 0.5 |
| 증권사 공개 리서치·기업 IR | ⑩ `evidence.py` (수동 입력) | `AiAssessment` 근거 | 근거 없으면 AI 점수 저장 불가 |

**unavailable 규약**: 확보 불가 항목은 **레코드를 만들되 `unavailable=True, value=None`**로 흘려보낸다. 빈 리스트로 없애면 "원래 없던 지표"와 "있는데 못 받은 지표"가 구분되지 않는다.

### F.3 조이 — 반증·가치함정 테이블 스키마 [미적용]

```sql
-- redteam_review: 종목별 반증 검토 1건
review_id        TEXT PRIMARY KEY
as_of            TIMESTAMP      -- 검토 시점(정보 이용 가능 시각)
ticker           TEXT
rec_id           TEXT           -- recommendations.rec_id
pattern_code     TEXT           -- 가치함정 코드 ENUM: VT01…VT11 (+ VT_UNCLASSIFIED만 예외)
verdict          TEXT           -- PASS | WATCH | BREAK
counter_evidence TEXT           -- 반증 근거(공시 id·지표). PASS 외에는 비어 있을 수 없다
reviewer         TEXT           -- joy | human
model_version    TEXT           -- 프롬프트/규칙 버전
created_at       TIMESTAMP
```

```sql
-- hypothesis_break: 가설 훼손 기록(일간 리포트 §E.2의 원천)
break_id         TEXT PRIMARY KEY
as_of            TIMESTAMP
ticker           TEXT
rec_id           TEXT
hypothesis       TEXT
broken_by        TEXT           -- 근거 공시 id 또는 지표
severity         INTEGER        -- 1..3
action           TEXT           -- DROPPED | SCORE_CUT | NONE
note             TEXT
```

**가치함정 코드표 고정 (결정 ③, 2026-12-08).** `pattern_code`는 자유 문자열이 아니라 **enum 11개**다 — `VT01_LOW_PER_PERSIST` · `VT02_ONE_OFF_OP` · `VT03_REV_UP_CF_DOWN` · `VT04_ORDER_UP_PROFIT_DOWN` · `VT05_RELATED_PARTY` · `VT06_DEBT_FUELED_GROWTH` · `VT07_DILUTION` · `VT08_NEWBIZ_REPEAT` · `VT09_PRICE_ALREADY_REFLECTED` · `VT10_ACCOUNTING_RED_FLAG` · `VT11_POLICY_THEME_ONLY`. 코드가 없으면 `VT_UNCLASSIFIED`만 남길 수 있고, 그 외 값은 **레코드 저장이 거부**된다(`schema.VtPattern`, `RedteamReview`, `validate_pattern_code`). 판정이 `WATCH`/`BREAK`인데 `counter_evidence`가 비어 있으면 `MISSING_EVIDENCE`다 — 근거 없는 판정은 저장하지 않는다.

### F.4 점점 — 백테스트 입력 규격 [코드]

`export_snapshot_csv()`가 쓰는 파일이 곧 규격이다.

| 컬럼 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `as_of` | ISO datetime | ✔ | 기준 시점(18:00 KST) |
| `mode` | str | ✔ | `total`/`quant_only`/`ai_only` |
| `rule_version` | str | ✔ | 규칙 버전 |
| `universe_fingerprint` | str | ✔ | 유니버스 config 지문 |
| `snapshot_sha256` | str | ✔ | 행 전체 해시(재현 확인용) |
| `rank` | int | ✔ | 1..N |
| `ticker` | str | ✔ | 6자리 |
| `name` | str | ✔ | |
| `score_quant` | float | ✔ | 0..100 |
| `score_ai` | float/blank | | **blank = 미평가(0 아님)** |
| `score_total` | float | ✔ | 0..100 |
| `flags` | str | | 플래그를 파이프 문자로 이어 붙임 |

기간 정의: `as_of`는 **KRX 종가 15:30 + 저녁 공시 창**을 지나 18:00. 리밸런스는 `as_of`의 다음 거래일 종가 진입을 기본으로 하고, 다른 진입 규칙을 쓰려면 **별도 실험으로 등록**한다(같은 파일에 섞지 않는다). 수익률 계산은 `adj_close`만 쓴다.

### F.5 도착 시 갱신 절차

1. 문서를 `data/reports/`에 커밋(`작성자` 명시).
2. 이 문서 §F의 **[미적용]** 칸을 채우고, 차이(컬럼명·값·전제)를 "차이" 열에 적는다.
3. 코드에 영향이 있으면 **테스트를 먼저** 추가하고(예: 무극이 신호 컬럼 파싱), 골격을 수정한다.
4. `RULE_VERSION`이 바뀌면 과거 스냅샷과 비교하지 않는다. 새 원장으로 시작한다.

---

## G. 검증·재현

### G.1 실행 명령

```bash
cd kr-alpha-finder/research
python3 -m pytest                 # 112 passed
python3 -m alpha_finder.cli demo --out /tmp/af-demo
python3 -m alpha_finder.cli invariance --out /tmp/af-demo   # exit 0 = 불변성 통과
```

### G.2 테스트 결과 [실행]

```
$ python3 -m pytest
112 passed in 6.11s

$ python3 -m alpha_finder.cli demo --out /tmp/af-demo
universe: 6종목 / 제외 10건
top: ['100005', '100002', '100003', '100001', '100004']
snapshot sha256: 27ded3fb21b2a48a4c929e79de4b0bcf6c650774c7f62adf8f59e98187279238

$ python3 -m alpha_finder.cli invariance --out /tmp/af-demo
future records added: 124
hash before: 27ded3fb21b2a48a4c929e79de4b0bcf6c650774c7f62adf8f59e98187279238
hash after : 27ded3fb21b2a48a4c929e79de4b0bcf6c650774c7f62adf8f59e98187279238
invariant: True
```

| 테스트 파일 | 건수 | 고정하는 것 |
|---|---|---|
| `test_schema.py` | 21 | 8필드 필수·타입·순서·정정 이력·AI 근거·보수적 `as_of`·**VT01~VT11 enum** |
| `test_pit.py` | 13 | `as_of(t)`·append-only·중복·누출 진단 |
| `test_ranking_invariance.py` | 8 | 불변성 양방향·config/규칙 버전 해시 |
| `test_universe.py` | 14 | 제외 사유 8종·결측 정책·민감도 9조합·유효봉·선정 중단·**`SECTOR_LOOKAHEAD`** |
| `test_corporate_actions.py` | 7 | 분할·역분할·코드 변경·중복 세션 |
| `test_scores_ablation.py` | 20 | **af-v2 6블록·가중치 등록·재정규화·결측 미채움·3칸 분리·결정성** |
| `test_reports.py` | 11 | 0종목·패딩 금지·상한·바이트 결정성 |
| `test_evidence_tracking.py` | 9 | AI 근거 거부·추천 원장·라벨 |
| `test_backtest_pipeline.py` | 9 | 파이프라인·CSV 규격·원장 변조·감사·**미산출 목록** |
| **합계** | **112** | |

> 건수는 `pytest --collect-only`로 확인했고, 실패 0건이다. 실행 환경: Python 3.12, pytest 9.2.0. 2026-12-08 패치 전에는 96건이었고, 결정 ①~④·⑥을 고정하는 테스트 16건을 **먼저 추가**한 뒤 코드를 고쳤다.

### G.3 이 문서 ↔ 코드 대응

| 문서 절 | 코드 | 테스트 |
|---|---|---|
| §A 모듈 구조 | `alpha_finder/*.py` | 각 모듈 테스트 |
| §B 8필드 | `schema.py` | `test_schema.py` |
| §B.3 기업행위 | `corporate_actions.py` | `test_corporate_actions.py` |
| §B.5 PIT | `pit.py` | `test_pit.py` |
| §C 파이프라인·유니버스 | `universe.py`, `backtest.py` | `test_universe.py`, `test_backtest_pipeline.py` |
| §C.4 점수식 | `scoring.py` | `test_scores_ablation.py` |
| §C.4.1 가중 등록·재정규화 | `scoring.active_block_weights` | `test_scores_ablation.py` |
| §B.6 결측 미채움(D15) | `scoring.score_af_v2`, `rank` | `test_scores_ablation.py` |
| §F.3 가치함정 enum | `schema.VtPattern`, `RedteamReview` | `test_schema.py` |
| §D 불변성 | `scoring.py`, `backtest.py` | `test_ranking_invariance.py` |
| §D.4 감사 | `backtest.audit_run` | `test_backtest_pipeline.py` |
| §E 리포트 | `report.py` | `test_reports.py` |
| §F.4 입력 규격 | `backtest.EXPORT_COLUMNS` | `test_backtest_pipeline.py` |

### G.4 이번에 하지 않은 것 / 미확인

| 항목 | 상태 | 이유 |
|---|---|---|
| 실데이터 수집 | **안 함** | 지령 §③: 설계 단계는 스텁만. DART·KRX 대량 호출 금지 |
| KIS OpenAPI | **안 함** | 실주문·모의주문 금지, 계좌·앱키 없음 |
| 성과 측정(IC·수익률·게이트) | **없음** | 데이터 없음. 수익 추정치를 쓰지 않았다 |
| 프롬프트·AI 모델 | **없음** | `AiAssessment` 스키마와 근거 검증까지만 |
| 미니앱 화면 | **없음** | 조이 초안 후 별도 지령. `miniapp/` 무수정 |
| 무극이 문서 | **도착·반영** | §F.1 대조표 + 3규칙 코드 반영(보수적 `as_of`·`valid_bar`·유니버스 하한). 차이 2건은 미구현 |
| 이조이·조이·점점 문서 | **미도착** | §F.2~F.4 뼈대만 |
| 폐지 종목 커버리지 | **데이터 없음** | 기존 조사 8/317=2.5%. 이 엔진은 "없으면 경고"로 처리 |
| 섹터 시점 태그 | **데이터 없음** | `SECTOR_UNKNOWN` 플래그 + 시장중립 대체 |
| 코스피 지수 일별 | **데이터 없음** | 초과수익 `None` |

---

## 부록 A. 픽스처 기업 16개 (전부 합성)

| 코드 | 이름 | 시총(가상) | ADV20(가상) | 섹터 | 유형/상태 | 기대 판정 |
|---|---|---|---|---|---|---|
| 100001 | 합성소재 | 8,000억 | 120억 | SEMI | 보통주 | **포함** |
| 100002 | 합성전기 | 1조 2,000억 | 60억 | PWR | 보통주 | **포함** |
| 100003 | 합성바이오 | 3,000억 | 50억 | BIO | 보통주 | **포함** |
| 100004 | 합성기계 | 4,500억 | 40억 | ROBOT | 보통주 | **포함** |
| 100005 | 합성반도체 | 2조 4,000억 | 90억 | SEMI | 보통주 | **포함** |
| 100006 | 합성화학 | 7,000억 | 35억 | BATTERY | 보통주 | **포함** |
| 100007 | 합성리츠 | 6,000억 | 50억 | — | 리츠 | 제외 `SECURITY_TYPE` |
| 100008 | 합성스팩 | 2,000억 | 20억 | — | 스팩 | 제외 `SECURITY_TYPE` |
| 100009 | 합성우 | 3,500억 | 30억 | SEMI | 우선주 | 제외 `SECURITY_TYPE` |
| 100010 | 합성저유동 | 3,000억 | 5억 | SEMI | 보통주 | 제외 `ADV_LOW` |
| 100011 | 합성대형 | 5조 | 300억 | SEMI | 보통주 | 제외 `MARCAP_HIGH` |
| 100012 | 합성소형 | 200억 | 20억 | SEMI | 보통주 | 제외 `MARCAP_LOW` |
| 100013 | 합성관리 | 4,000억 | 40억 | SEMI | 관리종목 | 제외 `ADMIN_ISSUE` |
| 100014 | 합성정지 | 4,000억 | 40억 | SEMI | 거래정지 | 제외 `TRADING_HALT` |
| 100015 | 합성폐지 | 4,000억 | 40억 | SEMI | 2026-11-20 폐지 | t 이후 제외 `DELISTED`, 10월엔 포함 |
| 100016 | 합성결측 | 4,000억 | 40억 | SEMI | 관리 이력 미확보 | 제외 `ADMIN_UNKNOWN`(`flag` 정책이면 포함+플래그) |

- 기준 시점 `2026-11-30 18:00 KST`, 일별 시세 300세션(2025-09~2026-11), 재무 3기(FY2025·2025Q3·2026Q3), 월말 상장 마스터 15개 스냅샷, 공시 5건, 산업 시리즈 5개, AI 평가 4건.
- 같은 픽스처를 두 번 만들면 `fingerprint(t)`가 같다(`test_fixture_is_deterministic`).

## 부록 B. 규모

| 구분 | 파일 | 줄 수 |
|---|---|---|
| 계약·저장소 | `schema.py`, `pit.py`, `corporate_actions.py` | 684 + 288 + 237 = 1,209 |
| 14개 모듈 | `universe.py` … `report.py` | 2,805 |
| 픽스처·CLI·패키지 | `fixtures.py`, `cli.py`, `__init__.py` | 582 |
| 테스트 | `tests/*.py` | 1,340 |
| **합계** | | **5,936줄** |

## 부록 C. 변경 이력

| 날짜 | 내용 | 커밋 |
|---|---|---|
| 2026-12-08 | 지령 `taboi-20261208-taboi-alpha-finder` 등록, 프로젝트 카드 5건 | `61ad074` |
| 2026-12-08 | 이 문서 + `kr-alpha-finder/research/` 골격(96 tests), 독립 브랜치/PR | (이 PR의 커밋) |
| 2026-12-08 | **결정 ①~④·⑥ 패치** — D13 점수식 단일화(`af-v2` 6블록) · AI 가중 0% · D15 중립 50 제거 · `score_af_v2` 병렬 칸 · `VT01`~`VT11` enum · `SECTOR_LOOKAHEAD` (96 → **112 tests**) | (이 PR의 커밋) |
