# kis-us-dual-mom — 미국 듀얼모멘텀 A 65/35 모의투자 실행기 (초안)

미국 대형주 듀얼모멘텀(원안 ①)에 **단기국채 완충 35%**를 붙인 A 65/35를 **한국투자증권 모의투자(VTS)**
계좌에서 1개월 돌려 보기 위한 최소 실행기입니다. 백테스트로 확정한 규칙은
`data/reports/gptdot-us-dual-mom-a-final-20261206.md`(최종 검증), 설계는
`data/reports/mugeuk-us-dual-mom-dd-fix-20261206.md` §7, KIS 제약은
`data/reports/taboi-us-kis-api-spec-20261205.md`를 근거로 합니다.

> **이 폴더는 한국장 자동매매(`kis-trader-v3/`)와 완전히 분리되어 있습니다.** 코드·설정·앱키·로그·
> 스케줄을 공유하지 않습니다. 한국장 코드와 12/7(월) 09:06 KST 섀도 설정은 이 작업에서 건드리지 않았습니다.

## 안전선

| 항목 | 동작 |
|---|---|
| 실전 주문 | **코드에서 차단** — `KIS_ENV=live` 에서 `--send` 는 `LiveTradingBlocked` 로 즉시 중단. 이 초안에 실전 전송 경로는 없습니다. |
| 드라이런 | 기본값 `dry_run=true`. `--plan` 은 주문을 보내지 않고 계획만 계산·로그합니다. |
| `--send` | `DRY_RUN=false` + `KIS_ENV=paper` 일 때만. 접수(`rt_cd=0`)는 체결이 아니며 `--reconcile` 로 확인합니다. |
| 주문구분 | 지정가(`00`) 고정 — 모의투자는 지정가만 가능합니다. |
| 수량 | 1주 정수만. 소수점 주문은 OpenAPI에 없습니다(미니스탁 별도 서비스). |
| 순서 | **매도 먼저 → 매수**. 매수 예산은 매도 정산대금 + 현금 범위 안에서만. |
| 비밀값 | `KIS_APP_KEY`·`KIS_APP_SECRET`·`KIS_CANO` 는 환경변수/.env 에서만 읽습니다. `config.json`·`logs/` 는 커밋하지 않습니다(.gitignore). |

## 구성

```
kis-us-dual-mom/
├── runner.py              # CLI: 계획(기본) · --send(모의) · --reconcile(대사)
├── usdm/
│   ├── config.py          # 설정·환경변수, 기본값(A65/35·밴드 5%p·수수료)
│   ├── strategy.py        # 월말 신호(M12 252거래일)·위험자산 선택·목표비중·5%p 밴드
│   ├── plan.py            # 정수주 주문계획(매도→매수, $700 티켓, 지정가, 비용)
│   └── kis.py             # KIS 해외주식 OpenAPI 래퍼(모의/실전 TR·유량·재시도)
├── tests/test_strategy.py # 로직 단위 테스트 22건(네트워크 없음)
├── sample/prices_20261204.json  # 드라이런 재현용 일봉(야후 adjclose, 2026-12-04까지)
├── config.example.json
└── README.md
```

## 실행

```bash
cd kis-us-dual-mom
python3 -m unittest discover -s tests -v          # 1) 로직 검증 (22건)

cp config.example.json config.json                 # 2) 설정 복사(커밋 금지)
python3 runner.py --plan --prices sample/prices_20261204.json --nav 7500   # 오프라인 드라이런

# 3) 모의계좌 실조회(주문 없음) — .env 에 모의투자용 앱키·계좌번호 필요
python3 runner.py --plan --fetch

# 4) 모의 주문 전송
DRY_RUN=false python3 runner.py --send --fetch

# 5) 체결 대사(주문 다음 영업일)
python3 runner.py --reconcile 20261208
```

`.env` 예시(모의투자 전용, 실전 앱키를 넣지 마세요):

```
KIS_ENV=paper
KIS_APP_KEY=...
KIS_APP_SECRET=...
KIS_CANO=12345678
KIS_ACNT_PRDT_CD=01
DRY_RUN=true
```

## 규칙 (설계 §7 그대로)

- 신호: 각 월 마지막 SPY 거래일 종가에서 `M12(x)=P_t/P_{t-252}-1`. `argmax(M12(QQQ),M12(SPY))>0` 이면 그 자산, 아니면 `M12(IEF)>0` 이면 IEF, 아니면 현금.
- 목표: 위험 65% / 완충(SGOV) 35%. 위험 다리는 **SPY 대신 SPYM**(같은 S&P500, 1주 $85.71이라 정수주 오차가 작다).
- 밴드 5%p: 다리별 `|목표-현재| ≤ 5%p` 면 거래하지 않고 현재 비중을 목표로 쓴다. 신호 자산이 바뀌면 양쪽 다리 모두 자동 거래.
- 체결: 신호일 종가로 계산 → **다음 SPY 거래일 지정가**. 매수 +0.5%, 매도 −0.5% 여유폭(설정값).
- 비용: 위탁 0.25%(매수·매도), SEC 0.00206%(매도만), TAF 0(2026-12-31까지 한시 면제, 2027-01-01 재개).
- 1회 티켓 $700: 설계 §7.6의 분할 가정을 그대로 옮겨 1회 주문이 $700을 넘지 않게 쪼갭니다(`split_tickets`). KIS 자체에는 이런 제한이 없으므로 `false` 로 두면 다리당 1건으로 보냅니다.

## 모의투자에서 안 되는 것 (KIS 문서 확인)

- **모의 미지원**: 현재가상세(호가단위·PER), 분봉, 미체결내역, 기간손익, 일별거래내역, 해외증거금, 복수종목시세, 미국 주간거래, 실시간 시세. → 미체결 확인은 주문체결내역(`ccnl`)의 `nccs_qty`로 대신합니다.
- **모의 지원**: 현재체결가, 기간별시세(일봉), 해외주식 잔고, 매수가능금액, 주문(지정가), 주문체결내역.
- 모의 REST 유량 **초당 1건** — 이 실행기는 호출 사이 1.1초를 둡니다.
- 모의 매도 TR은 문서 안에서 `VTTT1001U`(규격서 표)와 `VTTT1006U`(본문 주석)가 어긋나 있어, 실패 시 한 번 교차 시도합니다.
- 일부 종목만 매매 가능하다는 문구만 있고 목록은 없습니다 → **SPYM·SGOV 주문 접수 여부를 첫 주에 확인**해야 합니다.

## 1개월 테스트 운영 절차

1. **매월 첫 거래일 개장 전(KST 23:00 무렵)**: `python3 runner.py --plan --fetch` 로 신호·계획·잔고 확인. 로그는 `logs/YYYY-MM-DD-plan.jsonl`.
2. **개장 직후**: 계획이 맞으면 `DRY_RUN=false python3 runner.py --send --fetch`. (매도 → 매수 순서, 지정가)
3. **다음 영업일**: `python3 runner.py --reconcile YYYYMMDD` 로 체결·미체결·거부 사유 확인. 미체결은 취소 후 재판단(자동 재주문 없음).
4. **월 1회만** 판단합니다. 밴드 5%p 안이면 주문이 0건인 달이 정상입니다.
5. 4주 뒤: 신호일·주문·체결·비중 로그를 모아 백테스트 가정(다음날 종가 체결, 슬리피지 0.05%)과 비교.

## 미확인(첫 실행에서 확인할 것)

- 모의계좌의 **달러 예수금/총자산 필드**: `CTRP6504R`(모의 `VTRP6504R`) output3의 `tot_asst_amt` 를 읽도록 했지만 모의에서 값이 비면 `--nav` 로 직접 지정해야 합니다.
- **NYSE Arca 상장 종목(SPY·SPYM)의 주문 거래소 코드**: KIS 주문 코드는 `NASD/NYSE/AMEX` 세 개뿐이라 Arca를 어디로 보내야 하는지 문서에 없습니다. `config.json` 의 `orders.exchange` 에서 바꿀 수 있고, 첫 주문 거부 시 `msg1` 을 보고 정합니다.
- 모의계좌의 **해외증권 거래신청** 여부, 통합증거금 적용 여부(모의), 모의 초기 예수금.
- 모의에서 SPYM·SGOV·QQM 등 ETF 주문 가능 여부.
- 실제 위탁 요율(협의·이벤트), 환전 우대율 — 모의에는 수수료가 붙지 않으므로 실전 전환 때 별도 확인.
