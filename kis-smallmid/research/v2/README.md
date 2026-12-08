# smallmid v2 — 오프라인 연구 엔진

`kis-smallmid/research/replay.py`(v1)를 대체하는 **독립 연구 엔진**입니다.
기존 운영 코드(`kis-trader-v3/`, `kis-smallmid/shadow.py` 등)를 import하지 않고,
**주문 API를 호출하는 코드가 존재하지 않습니다**. 과거 데이터와 합성 데이터만 씁니다.

- 감사·아키텍처: `data/reports/taboi-smallmid-v2-engine-audit.md`
- 테스트·실험 결과: `data/reports/taboi-smallmid-v2-engine-test.md`

## 실행

```bash
cd kis-smallmid/research/v2

# 합성 스모크 (외부 데이터 불필요, 14단계, 약 90초)
python3 run.py --mode synthetic --out runs/synth

# 실데이터 (marcap-YYYY.parquet, kq-YYYY.csv, desc-2026-11-30.csv,
#           delisting-2026-11-30.csv 를 한 폴더에)
python3 run.py --mode real --data-dir /path/to/marcap \
               --start 2021-12-01 --end 2026-11-30 --strategy baseline_v1 --out runs/real5y

python3 -m pytest tests/ -q                    # 251 tests
python3 benchmarks/perf_data_loader.py --data-dir /path/to/marcap --years 2024 2025 2026
```

## 규칙 (이 엔진이 지키는 것)

| 규칙 | 구현 |
|---|---|
| 값은 알 수 있게 된 뒤에만 쓴다 | PIT 21필드, `available_at`(15:30 KST), `tag_available_at`, `verify_schema` |
| 없는 데이터는 만들지 않는다 | 1분봉·호가 없으면 `DataUnavailable`; 합성 사용 시 `provenance=SYNTHETIC` |
| 호가·1분봉·09:15 정보를 생성해 쓰지 않는다 | `min_1`/`min_5`/`book_shadow`는 실측 입력 필수 |
| 부분체결은 실제 주문 금액으로 판정 | `E_PARTICIPATION × ADV20` vs 주문 금액 |
| 같은 봉 손절·익절은 손절 먼저 | `ExecutionEngine.stop_and_target` |
| 운영과 연구를 섞지 않는다 | `ledger/operational.py` vs `ledger/signals.py` (상호 import 금지) |
| 같은 입력 → 같은 출력 | 시드·해시 매니페스트, `result_digest`, 결정론 테스트 |
| 범위 밖 파라미터는 기동 실패 | `config` 레지스트리(조용한 클램프 없음) |
| 킬스위치는 신규 진입만 막는다 | `RiskManager.gate` / `Portfolio.evaluate_exits`는 게이트 인자 없음 |

## 모듈

| 모듈 | 역할 |
|---|---|
| `data_loader` | PIT 프레임 빌드, 해시, 결측률·G0, 연도별 스트리밍, 벤치마크 |
| `synthetic` | 시드 고정 합성 시장(1분봉·호가 fixture 포함, 전부 SYNTHETIC) |
| `pit_universe` | PIT 유니버스, 태그 PIT 검사, v3·프로티나 집합 차집합 |
| `corporate_actions` | 분할·기준가 단절 탐지, 조정계수, 포지션 이벤트 |
| `features` | MA/ATR/RSI/ADV/HH/vol (후방 참조만) |
| `regime` | 코스닥 MA60 게이트 + 히스테리시스 |
| `strategy_base`, `strategies/` | 플러그인 레지스트리, P1/P2/vsum_breakout/baseline_v1 |
| `execution` | 5모드, 13시나리오, ADV 참여율, 호가 provenance |
| `costs` | 수수료·시장별 연도 세율·슬리피지·충격·틱·제한가 |
| `risk` | 사이징 5상한, 진입 게이트, 킬스위치 6종 |
| `ledger/` | 운영 원장(현금·정수주·슬롯·불변식) / 연구 신호 원장(전 신호·MFE/MAE) |
| `portfolio`, `engine` | 평가·청산 규칙, 세션 루프, `MarketPanel` |
| `diagnostics`, `metrics` | 거부 사유·경로 통계, 26지표 |
| `validation` | S0/S1/S2·G0~G5, 민감도 27조합, 워크포워드, 결정론 |
| `experiment`, `report` | 14단계 러너·매니페스트, CSV/JSON/MD |
| `run` | CLI |

## 전략 추가

```python
@register("my_pattern")
class MyPattern(_PatternBase):
    def prepare(self, frame, cfg=None):
        f = super().prepare(frame, cfg)
        mask = (f["adj_close"] > f["hh20"]) & (f["amount"] >= 2 * f["adv20"])
        f["sig_pattern"] = np.where(mask, "P2", "")
        f["sig_ok"] = mask
        f["sig_reject"] = np.where(mask, "", "F_PATTERN")
        return f
```

`prepare`는 후방 참조만, `generate`는 `ctx.session` 행만 봅니다. 실행·원장은 만지지 않습니다.
`tests/test_future_reference.py`가 새 전략에도 같은 불변을 요구합니다.

### E-16 and daily NAV (research only)

`python -m v2.run --mode real --data-dir DATA --size-mode fixed_pct --nav-csv OUT.csv`
writes the shared 2023-12-05 to 2026-05-29 window by default. The prior
risk/stop-width sizing remains the default. E-16 uses fixed 12% target
weight with liquidity, cash and position-notional caps per preregistration.
NAV is indexed to opening simulated capital = 100; cash/exposure are
ratios to that day's NAV, and realized (net of cash costs) and unrealized
P&L are fractions of opening simulated capital. Missing known sessions
have an explanatory flag and blank numeric fields. This baseline exporter
does not imply the SM2 candidates passed S1 or were portfolio-tested.
