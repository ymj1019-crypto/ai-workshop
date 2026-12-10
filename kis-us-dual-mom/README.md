# kis-us-dual-mom — 미국 듀얼모멘텀 A 65/35 실행기 (모의 기본 · 실전 2중 잠금 + 100만 원 상한)

미국 대형주 듀얼모멘텀(원안 ①)에 **단기국채 완충 35%**를 붙인 A 65/35를 **한국투자증권 모의투자(VTS)**
계좌에서 1개월 돌려 보는 것이 기본입니다. **실전 본계좌**는 `ALLOW_LIVE=true` 2중 잠금과
1회 실행 **매수 소요 100만 원 상한**을 함께 통과할 때만 주문이 나갑니다(2026-12-09 추가).
백테스트로 확정한 규칙은
`data/reports/gptdot-us-dual-mom-a-final-20261206.md`(최종 검증), 설계는
`data/reports/mugeuk-us-dual-mom-dd-fix-20261206.md` §7, KIS 제약은
`data/reports/taboi-us-kis-api-spec-20261205.md`를 근거로 합니다.

> **2026-12-09 패치** — 집 PC 실전 조회에서 확인한 두 버그를 고쳤습니다. ⑴ 일봉이 100건에서
> 끊기던 문제(KEYB가 비어 와도 `BYMD`를 과거로 밀어 300거래일을 모음), ⑵ 통합증거금 계좌의
> 주문가능금액을 읽지 못하던 문제(외화 $0 / 통합 $2,498.76 → 적용 $2,498.76). 여기에 전송 전
> **주문가능금액(11)** · **당일 중복(12)** 검사와 Windows 무인 자동실행 스크립트를 더했습니다.
>
> **2026-12-10 패치** — 무인 실행(`run_daily.ps1` 의 실전 `--send` 경로)에서 미체결 주문 조회(`ccnl`)가
> 네트워크·API 오류로 실패하면 경고만 남기고 발송을 계속하던 경로를 **fail-closed(종료코드 13)** 로 바꿉니다.
> 조회가 실패한 채 보내면 미체결 주문이 잔고 0주로 보이는 상태에서 같은 종목을 또 살 수 있습니다.
>
> **2026-12-10 패치 2 (실전 안전 보완 2건)** — ⑴ `--force-resend` 하나가 당일 락과 미체결 조회·확인을
> 함께 건너뛰던 우회 범위를 나누었습니다. 이제 `--force-resend` 는 **당일 락만** 우회하고 미체결 확인은
> 그대로 하며(조회 실패는 13), 미체결 검사만 건너뛰려면 **`--skip-open-order-check`** 를 명시해야 합니다.
> ⑵ `--send` 에서 주문가능금액(`psamount`) 조회가 예외로 실패하면 경고만 남기고 주문을 보내던 경로를
> **fail-closed(종료코드 14)** 로 바꿉니다(`--plan` 은 기존처럼 경고 후 `--nav` 기준으로 계속).
>
> **2026-12-10 패치 3 (레드팀 치명 2건 F-01·F-02 + 즉시 보완)** — 조이 레드팀 보고서
> (`data/reports/joy-live-readiness-redteam-20261210.md` §2.2·§2.3)의 치명 2건을 고칩니다.
> ⑴ **F-01 당일 락을 뮤텍스로**: 락을 **전송 전에 `open(...,"x")`(O_EXCL)로 원자적으로 점유**하고
> (`state="sending"`), 전송·기록을 `try/finally` 로 감싸 접수·거부 내역을 `orders.jsonl` 에 먼저 남긴 뒤
> 락을 `done`/`partial` 로 갱신합니다. 창을 두 개 띄우거나 스케줄러와 루프가 겹쳐도 한 실행만 보냅니다.
> 네트워크 예외(`requests.RequestException`)는 `KISError(transport)` 로 변환해, 결과를 모르는 주문 위에
> 다음 주문을 겹쳐 보내지 않고 멈춥니다(**종료코드 16**). Windows 잠김 대비 `replace` 재시도(3회)도 넣었습니다.
> ⑵ **F-02 `--nav` ↔ 계좌 보유 불일치 차단**: 전략 외 종목 보유 또는 보유 평가액 > NAV×1.05 이면
> `--send` 는 주문을 한 건도 보내지 않고 **종료코드 15** 로 멈춥니다(`--plan` 은 경고만). 실전에서는
> **총 매도 대금**에도 상한(원화 상한×2 또는 NAV×1.2 중 큰 쪽, 종료코드 10)을 둡니다.
> ⑶ 즉시 보완: `run_daily.ps1` 호출부의 `NativeCommandError` 가드(W-02), `.env` 인라인 주석 절단(W-01),
> 순수 매도 계획이 주문가능 조회 실패(14)로 막히지 않게 조정(W-07).
>
> **2026-12-11 패키지 (집 PC 자동 시작·꺼짐 방지)** — `run_loop.ps1` 의 `ranToday` 오인 버그는 PR #24 로
> 먼저 병합됐고, 이번에는 **자동 시작 패키지**만 더합니다: `register_autostart.ps1`(시작·로그온 시 상주 루프 +
> 5분마다 감시자 등록), `run_watchdog.ps1`(죽으면 재기동, **주문 없음**), `enable_keep_awake.ps1`(AC 절전·
> 최대절전 해제 + 백업/복원), `check_autostart.ps1`(읽기 전용 점검), `AUTOSTART-CHECKLIST.md`(BIOS·업데이트·UPS).
> `.env` 잠금·`runner.py` 가드는 그대로이고, 감시자는 `run_loop.ps1` 만 다시 띄웁니다.

> **이 폴더는 한국장 자동매매(`kis-trader-v3/`)와 완전히 분리되어 있습니다.** 코드·설정·앱키·로그·
> 스케줄을 공유하지 않습니다. 한국장 코드와 12/7(월) 09:06 KST 섀도 설정은 이 작업에서 건드리지 않았습니다.

## 안전선

| 항목 | 동작 |
|---|---|
| 실전 주문 (2중 잠금) | `KIS_ENV=live` + `DRY_RUN=false` + `--send` 에 **`ALLOW_LIVE=true`** 가 함께 켜져야만 전송합니다. `ALLOW_LIVE` 가 없거나 `true`/`1`/`yes` 가 아니면 `LiveTradingBlocked` 로 즉시 중단(**종료코드 9**). `ALLOW_LIVE` 는 **환경변수로만** 켜지고 `config.json` 값은 무시합니다(파일 복사로 열리지 않게). |
| 실전 금액 상한 | 1회 실행의 **총 매수 소요(매수 주문대금 + 매수 수수료)를 원화로 환산해 1,000,000원을 넘으면 주문을 한 건도 보내지 않고 중단**(**종료코드 10**). 검사는 매도 주문까지 포함한 계획 전체를 대상으로 하므로, 걸리면 매도도 나가지 않습니다. 상한은 `MAX_LIVE_ORDER_KRW`(또는 `config.json`의 `max_live_order_krw`)로 **낮출 수만 있고**, 코드 상한 1,000,000원을 넘길 수 없습니다. |
| 실전 매도 대금 상한 | 실전에서는 **총 매도 대금**도 상한(원화 상한×2 또는 `NAV×1.2` 중 큰 쪽)을 넘을 수 없습니다(**종료코드 10**). 매도는 현금을 쓰지 않지만, `--nav` 와 계좌가 어긋난 계획에서 매도가 계좌 규모를 넘어서는 폭주를 막습니다. 계획 단계에서 `실전 매도 상한: ... 통과/초과`로 보여 줍니다. |
| `--nav` ↔ 계좌 보유 일치 | 계획의 분모(`--nav`)와 **계좌 실제 보유**가 맞지 않으면 `--send` 는 주문을 한 건도 보내지 않습니다(**종료코드 15**). ⑴ 전략 종목 밖 보유가 있거나 ⑵ 보유 평가액이 `NAV×1.05` 를 넘으면 불일치로 봅니다(보유가 비어 있으면 통과). 이 상태로 계획하면 `목표−현재` 음수가 커져 **상한 밖 매도**가 나가기 때문입니다. `--plan` 은 경고만 남깁니다. |
| 실전 상한 이중 검사 | 계획 단위(runner)와 주문 1건 단위(`KISClient.order`, 매수만)에서 같은 상한을 봅니다. runner 를 거치지 않고 클라이언트를 직접 쓰는 호출부도 상한을 우회하지 못합니다. |
| 주문가능금액(통합증거금) | `--fetch` 는 `inquire-psamount` 를 한 번 읽어 `주문가능: 외화 $0.00 / 통합 $2,498.76 → 적용 $2,498.76 (frcr_ord_psbl_amt1 · 통합증거금 기준)` 처럼 보여 줍니다. 읽는 순서는 `echm_af_ord_psbl_amt`(통합증거금 기준 주문가능 외화금액) → `frcr_ord_psbl_amt1` → `ord_psbl_frcr_amt` → `ovrs_ord_psbl_amt`(외화 전용)이고, **처음 값이 있는 필드**를 적용값으로 씁니다. 어느 필드에서 읽었는지와 응답 필드 원문은 `logs/*-plan.jsonl` 의 `buying_power` 에 남습니다. |
| 전송 전 주문가능 확인 | `--send` 에서 계획의 **총 매수 소요(수수료 포함, USD)**가 적용 가능금액을 넘으면 **한 건도 보내지 않고 중단**(**종료코드 11**). 조회는 됐는데 전부 0/빈값(외화 $0은 통합증거금 계좌에서 정상)은 **막지 않고 경고만** 합니다. 이 검사는 `ALLOW_LIVE`·원화 상한을 **대체하지 않으며**, 그 둘을 통과한 뒤 마지막에 봅니다. 계획의 기준 자본은 여전히 `--nav`(또는 잔고)입니다. |
| 주문가능 조회 실패 (fail-closed) | `--send` 에서 주문가능금액 조회(`psamount`)가 **네트워크·API 오류로 실패하면 한 건도 보내지 않고 즉시 중단**합니다(**종료코드 14**). "확인하지 못한 상태에서는 보내지 않는다" — 예전에는 경고만 남기고 그대로 주문을 보냈습니다. `--plan` 은 기존처럼 경고 한 줄만 남기고 `--nav` 기준 미리보기를 이어갑니다. 조회 대상 자체가 없는 경우와 보낼 주문이 0건인 경우는 막지 않습니다. |
| 당일 중복 전송 차단 | 같은 날 두 번 보내지 않습니다(**종료코드 12**). `state/live-send-YYYY-MM-DD.lock` 이 있거나, 오늘 주문체결내역(`ccnl`)에 미체결(`nccs_qty>0`)이 있으면 중단합니다. 무인 스케줄러가 미체결 주문을 잔고 0주로 오인해 같은 종목을 또 사는 사고를 막습니다. **당일 락만** `--force-resend` 로 우회합니다. |
| 락 원자적 점유 (F-01) | 락은 **전송 전에 `open(...,"x")`(O_EXCL)로 점유**하고(`state="sending"`), 그 파일을 잡은 실행만 주문을 보냅니다. 검사와 기록 사이에 틈이 없어 **창 두 개·스케줄러+루프 동시 실행**에서도 한 번만 나갑니다(다른 실행은 12). 전송이 끝나면 같은 파일을 `state="done"`/`"partial"` 로 갱신하고, 접수·거부 내역은 `finally` 에서 `orders.jsonl` 에 먼저 씁니다. 전송 도중 창을 닫거나 네트워크가 끊기면 `sending`/`partial` 락이 남아 다음 실행을 막습니다(`state="sending"` 은 pid 생존과 무관하게 12). 락은 **접수 1건 이상 또는 결과 미확인**일 때만 남기고, 전부 거부되면 남기지 않습니다. |
| 전송 중 중단 (종료코드 16) | 전송 도중 **결과를 모르는 네트워크 오류**(타임아웃·연결 끊김·DNS)가 나면 남은 주문을 보내지 않고 멈춥니다(**종료코드 16**). 그 주문은 `orders.jsonl` 에 `transport: true`(미확인)로 남고 락은 `partial` 이 됩니다. 접수됐을 수도 있는 주문 위에 다음 주문을 겹쳐 보내지 않기 위해서입니다 — `--reconcile` 로 확인하세요. |
| 미체결 조회 실패 (fail-closed) | `--send` 에서 미체결 주문 조회(`unfilled_orders`/`ccnl`)가 **네트워크·API 오류로 실패하면 보내지 않고 즉시 중단**합니다(**종료코드 13**). "확인하지 못한 상태에서는 보내지 않는다" — 조회 실패를 경고로 넘기면 미체결 주문이 잔고 0주로 보이는 상태에서 같은 종목을 또 사는 사고가 그대로 열립니다. 오류 메시지에 원인·주문이 나가지 않았음·재확인 방법(`--reconcile`,`--skip-open-order-check`)·종료코드를 함께 출력합니다. **`--force-resend`(재전송)에서도 이 조회·확인은 그대로 하며**, 미체결이 확인되면 보내지 않습니다. 사람이 `--reconcile` 로 확인한 뒤 **`--skip-open-order-check`** 를 명시해야만 이 검사만 건너뜁니다. |
| 우회 범위 | `--force-resend` = **당일 전송 락만** · `--skip-open-order-check` = **미체결 확인만**(락은 그대로). 둘을 섞지 않습니다. 미체결이 확인된 상태(12)에서는 `--skip-open-order-check` 없이는 어떤 조합으로도 보내지 않습니다. |
| 원화 환율 | `USD_KRW_RATE`(또는 `usd_krw_rate`). 없거나 500~5,000원/달러 밖이면 **보수적 기본 1,450원/달러**로 계산합니다(환율을 작게 잡아 상한이 느슨해지는 것을 막음). |
| 드라이런 | 기본값 `dry_run=true`. `--plan` 은 주문을 보내지 않고 계획만 계산·로그합니다(실전이면 상한 통과/초과도 함께 표시). |
| `--send` | `DRY_RUN=false` 필요(**종료코드 3**). 접수(`rt_cd=0`)는 체결이 아니며 `--reconcile` 로 확인합니다. |
| 주문구분 | 지정가(`00`) 고정 — 모의투자는 지정가만 가능합니다. |
| 수량 | 1주 정수만. 소수점 주문은 OpenAPI에 없습니다(미니스탁 별도 서비스). |
| 순서 | **매도 먼저 → 매수**. 매수 예산은 매도 정산대금 + 현금 범위 안에서만. |
| 매도 실패 | 매도 주문이 1건이라도 거부되면 **남은 매수 주문을 보내지 않는다**(로그에 `skipped`로 남기고 **종료코드 4**). 매도 대금을 전제로 잡힌 예산이 없어진 채 매수를 보내면 현금을 넘는 주문이 나간다. |
| 잔고 | `NASD`·`NYSE`·`AMEX` **세 거래소를 모두 조회해 합산**한다. 한 곳만 보면 다른 거래소 상장 ETF(SGOV 등)가 빠져 비중이 0으로 계산된다. 한 거래소라도 조회에 실패하면 주문을 계획하지 않고 예외로 멈춘다. |
| 비밀값 | `KIS_APP_KEY`·`KIS_APP_SECRET`·`KIS_CANO` 는 환경변수/.env 에서만 읽습니다. `config.json`·`logs/`·`state/` 는 커밋하지 않습니다(.gitignore). |

### 전송 전 검사 순서 (`--send`)

| 순서 | 검사 | 실패 시 |
|---|---|---|
| 1 | `ALLOW_LIVE` 2중 잠금 (`KIS_ENV=live`) | **종료코드 9** |
| 2 | `DRY_RUN=false` 확인 | **종료코드 3** |
| 3 | `--nav` ↔ 계좌 보유 일치 (전략 외 종목·`NAV×1.05` 초과) | **종료코드 15** |
| 4 | 원화 상한 `MAX_LIVE_ORDER_KRW` (매수 소요) · 매도 대금 상한 | **종료코드 10** |
| 5 | 당일 전송 락 (`state/live-send-YYYY-MM-DD.lock` 있음) | **종료코드 12** (락 있음) |
| 6 | 미체결 주문 확인 (`ccnl`) | **종료코드 12** (미체결 있음) / **종료코드 13** (조회 실패 — fail-closed) |
| 7 | 주문가능금액 조회 실패 (`psamount` 예외, **매수 주문이 있을 때만**) | **종료코드 14** (fail-closed) |
| 8 | 주문가능금액 — 계획 매수 소요 > 적용 가능금액 | **종료코드 11** |
| 9 | 당일 락 **원자적 점유** (`open(...,"x")`, 다른 실행이 먼저 잡으면) | **종료코드 12** |
| 10 | 전송 (매도 → 매수) — 결과 미확인 네트워크 오류 | **종료코드 4**(매도 거부) / **16**(전송 중 중단) |

1·4번은 실전(`KIS_ENV=live`)에만 적용되지만 **3·5~9번은 모의에서도 그대로 봅니다**(가상 자금으로도 중복 전송·과소 주문·확인 없는 전송은 막습니다).
6번의 미체결 조회가 **실패하면 12가 아니라 13**, 7번의 주문가능 조회가 **실패하면 14** 로 멈춥니다 — “확인하지 못한 상태에서는 보내지 않는다”(fail-closed).
7번은 **매수 주문이 있을 때만** 봅니다 — 순수 매도 계획(디리스킹)을 주문가능 조회 실패로 막지 않습니다(W-07). 8번(주문가능 부족)도 매수에만 걸립니다.
`--plan` 은 이 검사들과 무관하게 항상 돌고 **항상 exit 0** 입니다(주문가능 줄과 초과 시 경고만, 주문가능 조회가 실패해도 경고 한 줄).

> ⚠ **실전 테스트 기간에는 `--nav`(또는 `USD_NAV`)를 반드시 지정하세요.** 미지정 상태로 `--fetch` 를 돌리면
> 잔고의 `tot_asst_amt`(계좌 전체 총자산)가 예산이 되어, 다른 자산까지 주문에 쓰입니다.
> 테스트 자본은 `config.json` 의 `nav_usd_override`(예: 680 USD)나 `--nav 680` 으로 고정합니다.
> `--nav` 가 있으면 CLI 값이 항상 우선합니다. `scripts/run_daily.ps1` 은 `USD_NAV`(기본 680)를 읽어 `--nav` 로 항상 넘깁니다.
>
> ⚠ **반대 방향도 위험합니다 — `--nav` 는 계좌 실제 보유와 맞아야 합니다.** 계획의 분모는 `--nav` 인데
> 분자(보유)는 **계좌의 실제 평가액**이라, 테스트 자본 680 USD 를 **다른 자산이 있는 계좌**에서 쓰면
> `목표−현재` 음수가 커져 그대로 **매도**가 됩니다(레드팀 F-02: 매도 20건·$12,623 이 매수 상한
> "통과"로 출력됨). 그래서 ⑴ 전략 5종(SPYM·QQQM·IEF·SGOV·BIL) 외 종목이 있거나 ⑵ 보유 평가액이
> `NAV×1.05` 를 넘으면 `--send` 를 **종료코드 15** 로 멈춥니다. `--nav` 는 **전용 계좌**(전략 종목만
> 있는 계좌)에서만 쓰고, 아니면 실제 평가액을 `--nav` 로 주세요.

## 구성

```
kis-us-dual-mom/
├── runner.py              # CLI: 계획(기본) · --send(모의/실전) · --reconcile(대사)
├── usdm/
│   ├── config.py          # 설정·환경변수, 기본값(A65/35·밴드 5%p·수수료), ALLOW_LIVE·상한·환율 해석
│   ├── guard.py           # 실전 원화 상한 가드(계획 단위·주문 1건 단위) — 네트워크 없음
│   ├── strategy.py        # 월말 신호(M12 252거래일)·위험자산 선택·목표비중·5%p 밴드
│   ├── plan.py            # 정수주 주문계획(매도→매수, $700 티켓, 지정가, 비용)
│   └── kis.py             # KIS 해외주식 OpenAPI 래퍼(모의/실전 TR·유량) + 일봉 BYMD 페이지네이션
│                          # + 매수가능금액 정규화 + 실전 주문 직전 잠금
├── scripts/
│   ├── run_daily.ps1      # 무인 1회 실행(.env 로드·NAV 고정·ALLOW_LIVE 없으면 계획만·로그 append)
│   ├── run_loop.ps1       # 상시 실행 루프 — 평일 23:40 KST 1일 1회 호출 + 30초 상태 표시 (UTF-8 BOM)
│   ├── start_us_etf_live.cmd  # 바탕화면 더블클릭 진입점(ASCII) — run_loop.ps1 호출
│   ├── register_task.ps1  # 평일 23:40 일일 실행 작업 등록(관리자 1회, 작업 B 단독 소유)
│   ├── register_autostart.ps1 # 시작·로그온 시 상주 루프(작업 A) + 5분마다 감시자(작업 C) 등록(관리자 1회)
│   ├── run_watchdog.ps1   # 감시자 — run_loop.ps1 생존 확인·죽으면 재기동, 주문 없음 (UTF-8 BOM)
│   ├── enable_keep_awake.ps1  # AC 절전·최대절전·디스크 끄기, 화면 10분, 전원 옵션 백업/복원
│   ├── check_autostart.ps1    # 자동 시작 점검(읽기 전용) — 작업·전원·락·잠금·파이썬
│   └── AUTOSTART-CHECKLIST.md # BIOS 전원 복구·Windows 업데이트 활성시간·UPS·검증 10항목·되돌리기
├── state/                 # 당일 전송 락 live-send-YYYY-MM-DD.lock (.gitignore)
├── tests/test_strategy.py # 로직 단위 테스트(신호·밴드·주문계획)
├── tests/test_kis_safety.py # KIS 래퍼·전송 가드 테스트
├── tests/test_live_guard.py # ALLOW_LIVE 2중 잠금·100만 원 상한 테스트
├── tests/test_kis_paging_psamount.py # 일봉 BYMD 페이지네이션·주문가능금액·중복 전송 테스트
├── tests/test_send_safety_guards.py # 우회 범위 분리·주문가능 조회 실패 fail-closed 테스트
├── tests/test_loop_scripts.py  # .cmd·run_loop.ps1 정적 테스트(BOM·파라미터·KST 계산·종료코드 매핑)
├── tests/test_f01_atomic_send_lock.py # 락 원자적 점유·전송 중 예외 기록·requests→KISError 테스트
├── tests/test_f02_nav_holdings.py # --nav·보유 불일치(15)·실전 매도 상한·W-07 테스트
├── tests/test_run_daily_safety.py # W-01(.env 주석)·W-02(EAP 가드)·종료코드 15·16 정적 테스트
├── tests/test_autostart_scripts.py # 자동 시작 패키지 정적 테스트(작업 A·C 트리거·감시자 보류·powercfg·읽기 전용 점검)
│                            # — 합계 318건, 네트워크 없음
├── sample/prices_20261204.json  # 드라이런 재현용 일봉 7종(야후 adjclose, 2026-12-04까지)
├── config.example.json
└── README.md
```

## 실행

```bash
cd kis-us-dual-mom
python3 -m unittest discover -s tests -v          # 1) 로직 검증 (318건)

cp config.example.json config.json                 # 2) 설정 복사(커밋 금지)
python3 runner.py --plan --prices sample/prices_20261204.json --nav 7500   # 오프라인 드라이런

# 3) 계좌 실조회(주문 없음) — .env 에 앱키·계좌번호 필요. NAV 는 반드시 고정한다
python3 runner.py --plan --fetch --nav 680

# 4) 모의 주문 전송 (KIS_ENV=paper)
DRY_RUN=false python3 runner.py --send --fetch --nav 680

# 5) 실전 주문 전송 (2중 잠금 + 100만 원 상한 + 중복·주문가능 확인) — 먼저 계획을 눈으로 확인한다
python3 runner.py --plan --fetch --nav 680
DRY_RUN=false ALLOW_LIVE=true python3 runner.py --send --fetch --nav 680

# 6) 당일 재전송이 정말 필요할 때(당일 락만 무시 — 미체결 확인은 그대로) — 기본은 차단
DRY_RUN=false ALLOW_LIVE=true python3 runner.py --send --fetch --nav 680 --force-resend

# 7) 체결 대사(주문 다음 영업일)
python3 runner.py --reconcile 20261208
```

`--plan --fetch` 출력 예 (주문가능 줄까지):

```
  NAV $680.00 · 현금 $245.10
  ...
  주문가능: 외화 $0.00 / 통합 $2,498.76 → 적용 $2,498.76 (echm_af_ord_psbl_amt · 통합증거금 기준)
  실전 상한: 매수 소요 $655.20 × 1,450.00원/달러 = 950,040원 / 상한 1,000,000원 — 통과 (매수 2건 / 전체 2건)
```

계획 매수 소요가 주문가능을 넘으면 `--plan` 은 경고만 남기고 exit 0, `--send` 는 **종료코드 11** 로 한 건도 보내지 않습니다.

`.env` 예시 — 모의투자:

```
KIS_ENV=paper
KIS_APP_KEY=...
KIS_APP_SECRET=...
KIS_CANO=12345678
KIS_ACNT_PRDT_CD=01
DRY_RUN=true
```

`.env` 예시 — 실전 본계좌(실전 앱키는 이 파일 밖으로 내보내지 않는다):

```
KIS_ENV=live
KIS_APP_KEY=...                 # 실전 앱키(모의 키와 다름)
KIS_APP_SECRET=...
KIS_CANO=...
KIS_ACNT_PRDT_CD=01
DRY_RUN=false
ALLOW_LIVE=true                # 주문을 보낼 때만 켠다. 다 쓴 뒤 지우면 다시 잠긴다.
USD_KRW_RATE=1450              # 선택. 없으면 보수적 기본 1,450원/달러
MAX_LIVE_ORDER_KRW=1000000     # 선택. 낮추기만 가능(최대 100만 원)
USD_NAV=680                    # 테스트 자본(USD). scripts/run_daily.ps1 이 --nav 로 넘긴다(없으면 680)
```

> `.env` 의 `#` 주석은 **따옴표 밖에서만** 주석으로 잘립니다(W-01). 위처럼 값 뒤에 붙인 주석은
> 값에 섞이지 않습니다(예전에는 `ALLOW_LIVE` 가 `'true  # ...'` 가 되어 조용히 잠겼습니다).
> 따옴표 안의 `#`(예: 비밀번호)은 값의 일부로 남습니다.

> **100만 원 상한과 `ticket_usd` 주의** — 기본 티켓 `$700` 은 1,450원/달러로 환산하면
> 1,015,000원이라 그 자체로 상한을 넘습니다. 실전에서는 ① `orders.ticket_usd` 를 $600
> 이하로 낮추거나 ② NAV 를 100만 원 안쪽(수수료 여유 포함, 예: $680 ≈ 986,000원)으로 두세요.
> 계획 단계에서 `실전 상한: 매수 소요 ... 통과/초과`가 출력되므로 보내기 전에 확인할 수 있습니다.

종료코드: `0` 정상 · `2` 가격·NAV·신호일 없음 · `3` `--send` 인데 `DRY_RUN=true` ·
`4` 매도 거부로 매수 중단 · `9` 실전 잠금(`ALLOW_LIVE` 미설정/거짓) ·
`10` 실전 주문 대금(매수 소요 또는 매도 대금)이 원화 상한 초과 ·
`11` 주문가능금액보다 매수 소요가 큼 · `12` 당일 이미 전송했거나 미체결 주문이 있음(다른 실행이 점유 중 포함) ·
`13` 미체결 주문 조회 실패(fail-closed, 주문 나가지 않음) ·
`14` 주문가능금액 조회 실패(fail-closed, 주문 나가지 않음) ·
`15` `--nav` 와 계좌 실제 보유 불일치(주문 나가지 않음) ·
`16` 전송 중 네트워크 오류 — 일부 주문의 접수 여부 미확인(락은 `partial`, `--reconcile` 필요).

## Windows 무인 자동실행 (집 PC)

평일 **23:40 KST**(미국장 개장 23:30 직후)에 한 번 돌리는 방법이 두 가지 있습니다.
**실행·등록은 집 PC 몫**입니다(저장소 작업에서는 실행·등록하지 않았습니다).

| 방식 | 언제 | 파일 |
|---|---|---|
| **상시 실행 창** | 창을 켜 두고 그 안에서 자동 실행 (등록 불필요) | `scripts\start_us_etf_live.cmd` → `run_loop.ps1` |
| 작업 스케줄러 | PC 가 켜져 있으면 23:40 에 1회 (관리자 등록) | `scripts\register_task.ps1` → `run_daily.ps1` |

### 상시 실행 — 바탕화면 더블클릭 (`start_us_etf_live.cmd`)

`start_us_etf_live.cmd` 바로가기를 더블클릭해 **창을 켜 두면** 평일 23:40 KST 에 `run_daily.ps1` 을
**1일 1회** 자동으로 부릅니다. **창을 닫으면 멈춥니다**(백그라운드로 남지 않음).

| 파일 | 역할 |
|---|---|
| `scripts/start_us_etf_live.cmd` | 진입점. `chcp 65001`·창 제목·`run_loop.ps1` 호출·끝나면 `pause`(오류로 끝나도 창이 바로 닫히지 않게). 본문은 **ASCII 만** 써서 cmd 에서 깨지지 않습니다. |
| `scripts/run_loop.ps1` | 상시 루프. KST 시각 계산·1일 1회 실행·30초 상태 표시. **UTF-8 BOM + CRLF**(Windows PowerShell 5.1 한글). |

동작 규칙

1. **평일(월~금) KST 23:40** 이후 1일 1회 실행. 23:40 이 지나서 창을 켜도 그날 아직 실행하지 않았으면 곧바로 1회 돕니다.
2. 실행한 날짜는 `state\loop-last-run.txt` 에 남기고 **KST 날짜가 바뀔 때까지 다시 실행하지 않습니다**.
   실행 직전에 `pending` 을 먼저 적으므로 실행 도중 창이 죽어도 같은 날 두 번 나가지 않습니다.
3. 오늘 자 전송 락(`state\live-send-YYYY-MM-DD.lock`)이 이미 있으면 **오늘은 건너뜁니다**(중복 전송 방지).
4. Windows 표준시간대가 서울이 아니어도 `Korea Standard Time` 으로 변환해 KST 요일·시각을 셉니다(문자열 날짜 파싱 없음).
5. 전송 여부와 안전 검사는 `run_daily.ps1`·`runner.py` 가 그대로 합니다. `ALLOW_LIVE` 가 없으면 계획만 돌고,
   원화 상한(10)·주문가능(11)·당일 중복(12)·미체결 조회 실패(13)·주문가능 조회 실패(14) 가드도 그대로 겁니다. 루프는 **시각만** 봅니다.

30초마다 갱신되는 화면 — 현재 시각(KST) · 다음 실행 예정 · 오늘 실행 여부 · `.env` 의
`KIS_ENV`/`DRY_RUN`/`ALLOW_LIVE`/`USD_NAV` 와 실행 모드(실전 전송 가능 / 모의 / 드라이런 / 잠금) ·
당일 락 유무 · 마지막 실행 시각과 종료코드(0/2/3/4/9/10/11/12/13/14 **한글 설명**):

```
======================================================================
  kis-us-dual-mom 상시 실행 — 미국 듀얼모멘텀 A 65/35
  현재 시각 (KST) : 2026-12-10 (목) 05:37:46
  다음 실행 예정  : 2026-12-10 (목) 23:40:00  · 18시간 2분 뒤
  오늘 실행       : 대기 — 오늘 23:40 KST 에 실행합니다
----------------------------------------------------------------------
  [.env 설정]
    KIS_ENV    : live
    DRY_RUN    : false
    ALLOW_LIVE : true
    USD_NAV    : 680
  [실행 모드] [실전] 실전 전송 가능 — 2중 잠금 해제 (KIS_ENV=live · DRY_RUN=false · ALLOW_LIVE=true)
              ※ 원화 상한 100만 원 · 당일 중복 · 주문가능 · 미체결 검사는 실행할 때마다 다시 봅니다.
----------------------------------------------------------------------
  당일 전송 락   : 없음
  마지막 실행    : 2026-12-09 (수) 23:40:12 KST · 종료코드 12 · auto
                   → 당일 중복 차단 — 오늘 이미 전송했거나 미체결 주문이 있어 보내지 않았습니다
======================================================================
```

#### 바탕화면 바로가기 (집 PC, `git pull` 후 1회)

`.cmd` 파일만 바탕화면에 **복사하면 안 됩니다** — `%~dp0`(파일이 있는 폴더) 기준으로 `run_loop.ps1` 과
저장소 경로를 찾기 때문에, 파일을 옮기면 상대경로가 깨집니다. 저장소는 그대로 두고 **바로가기**를 만드세요.

```powershell
$r = "$env:USERPROFILE\ai-workshop"; $s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'kis-us-dual-mom 상시실행.lnk')); $s.TargetPath = "$r\kis-us-dual-mom\scripts\start_us_etf_live.cmd"; $s.WorkingDirectory = "$r\kis-us-dual-mom\scripts"; $s.WindowStyle = 1; $s.Description = 'kis-us-dual-mom 평일 23:40 KST 상시 실행'; $s.Save()
```

- 저장소가 `C:\Users\<이름>\ai-workshop` 이 아니면 **`$r` 한 줄만** 고쳐 다시 실행합니다.
- 바탕화면에 `kis-us-dual-mom 상시실행.lnk` 가 생깁니다. 더블클릭 → 창이 뜨고 30초마다 상태가 갱신됩니다.
- 점검만: `start_us_etf_live.cmd -Plan` — 전송 없이 `--plan` 으로만 돕니다(대화형 창에서 `Ctrl+C` 로 종료).
- 파이썬이 PATH 에 없으면 `-Python "C:\Python312\python.exe"` 를 붙여 실행하거나, 바로가기의 **대상** 끝에 같은 인자를 붙입니다.
- 끄기: 창을 닫거나 `Ctrl+C`. 자동 실행은 **창이 떠 있는 동안만** 돕니다.

루프가 남기는 파일 — 루프 로그 `logs\loop-YYYY-MM-DD.log`(시작·끝·종료코드),
마지막 실행 기록 `state\loop-last-run.txt` (`날짜|시각|종료코드|모드|auto`). 실행 본문 로그는 그대로 `logs\YYYY-MM-DD.log` 입니다.

### 수동 1회

```powershell
# 계획만(전송 없음)
powershell -ExecutionPolicy Bypass -File .\scripts\run_daily.ps1 -Plan

# 실제 실행 — .env 에 ALLOW_LIVE=true 가 없으면 자동으로 --plan 으로 내려간다
powershell -ExecutionPolicy Bypass -File .\scripts\run_daily.ps1
```

`run_daily.ps1` 이 하는 일

1. 저장소 루트 → `kis-us-dual-mom` 으로 이동, `.env` 를 환경변수로 올림
2. `USD_NAV`(없으면 680)를 읽어 **항상 `--nav` 로 전달** — 계좌 총자산이 예산이 되는 것을 막음
3. `ALLOW_LIVE=true` 가 없으면 `--plan --fetch` 로 내려가고 로그에 `잠금 상태 — 계획만 실행` 을 남김
4. 표준출력·표준에러를 `logs\YYYY-MM-DD.log` 에 append, 로그 머리에 `KIS_ENV · DRY_RUN · ALLOW_LIVE · NAV` 기록
5. runner 종료코드를 그대로 반환(스케줄러가 실패를 볼 수 있게)

### 등록 / 해제

```powershell
# PowerShell 을 "관리자로 실행"한 뒤
powershell -ExecutionPolicy Bypass -File .\scripts\register_task.ps1

# 시각·로그 폴더·절전 해제 옵션
powershell -ExecutionPolicy Bypass -File .\scripts\register_task.ps1 -Time "23:45" -LogDir "D:\logs\usdm" -Wake
```

- 작업 이름 `kis-us-dual-mom-daily`, 매주 **월~금 23:40**, 작업 디렉터리 `kis-us-dual-mom`
- **컴퓨터가 켜져 있고 사용자가 로그온해 있을 때만** 실행합니다(LogonType Interactive — 화면 잠금은 무관).
  기본은 절전 상태를 깨우지 않습니다. 깨우려면 `-Wake` 로 다시 등록하세요.
- 놓친 실행은 **나중에 따라잡지 않습니다**(StartWhenAvailable 미사용). 23:40 에 PC 가 꺼져·절전이었으면
  그날 실행은 건너뜁니다 — 그날은 수동으로 `run_daily.ps1` 을 돌리세요.
- 파이썬 경로 고정: `-Python "C:\Python312\python.exe"` (기본 `python`)
- 상태 확인 / 즉시 실행 / 해제:

```powershell
Get-ScheduledTask -TaskName "kis-us-dual-mom-daily" | Format-List
Start-ScheduledTask -TaskName "kis-us-dual-mom-daily"
Unregister-ScheduledTask -TaskName "kis-us-dual-mom-daily" -Confirm:$false
```

### 컴퓨터를 켜면 자동 시작 — 작업 A·C (2026-12-11 패키지)

지금까지는 창을 직접 켜 두거나 작업 B 하나에만 기대야 했습니다. 이 패키지는 **켜면 실행기가 뜨고,
죽으면 감시자가 다시 띄우는** 층을 더합니다. 설계 근거: `data/reports/muse-auto-start-20261211.md`.

| 층 | 작업 이름 | 트리거 | 동작 |
|---|---|---|---|
| A 상주 루프 | `kis-us-dual-mom-loop` | 컴퓨터 시작 + 로그온 | `run_loop.ps1` — 제한 시간 없음 · 중복 인스턴스 무시 · 실패 시 10분 간격 3회 |
| C 감시자 | `kis-us-dual-mom-watchdog` | 시작 + 5분마다 | `run_watchdog.ps1` — 실행기가 없으면 재기동, **주문 없음** |
| B 일일 실행 | `kis-us-dual-mom-daily` | 평일 23:40 | `register_task.ps1` 이 단독 소유. `-IncludeDaily` 로만 함께 등록 |

적용 순서 (관리자 PowerShell, `kis-us-dual-mom` 폴더):

```powershell
git pull
.\scripts\register_autostart.ps1 -Preview    # 등록될 작업 A·C 미리보기(권한 불필요, 아무것도 바꾸지 않음)
.\scripts\register_autostart.ps1 -Python "C:\Python312\python.exe"
.\scripts\enable_keep_awake.ps1 -DryRun      # 바꿀 powercfg 명령 미리보기
.\scripts\enable_keep_awake.ps1              # AC 절전·최대절전·디스크 끄기, 화면 10분, wake timer 허용
.\scripts\check_autostart.ps1                # 작업·전원·락·잠금·파이썬 점검 — 경고 0 이면 완료
```

| 옵션 | 뜻 |
|---|---|
| `register_autostart.ps1 -RunWhenLoggedOff` | S4U 로 등록 — 로그온 여부와 관계없이 실행(창은 보이지 않음, 비밀번호 저장 안 함). 기본은 Interactive |
| `register_autostart.ps1 -IncludeDaily` | `register_task.ps1` 을 불러 작업 B 까지 함께 등록 |
| `register_autostart.ps1 -Remove` | 작업 A·C 해제(`-IncludeDaily` 면 B 도). 실행 중인 창은 직접 닫아야 함 |
| `enable_keep_awake.ps1 -Show` / `-Restore` | 현재 값 보기 / 가장 최근 `state\power-scheme-backup-*.pow` 로 되돌리기 |
| `enable_keep_awake.ps1 -AllowSleepOnBattery` | 배터리(DC) 설정은 그대로 두기(노트북) |

감시자 규칙 — 주문을 늘리지 않기 위한 것

1. `run_loop.ps1` 프로세스가 있으면 아무것도 하지 않습니다(정상, 종료코드 0).
2. 없을 때 `state\loop-last-run.txt` 가 **오늘 `pending`** 이거나 오늘 락이 **`sending`/`partial`** 이면
   **재기동하지 않고** `state\watchdog-alert.txt` 에 `--reconcile` 안내만 남깁니다(종료코드 3).
   전송 도중 중단된 실행을 자동으로 다시 돌리면 중복 주문 위험이 있기 때문입니다.
3. 그 밖에는 작업 A 를 `Start-ScheduledTask` 로 띄우고, 그래도 프로세스가 없으면 `run_loop.ps1` 을 직접 시작합니다.
4. 로그: `logs\watchdog-YYYY-MM-DD.log` (KST 날짜). 정상 확인은 `-Verbose` 일 때만 남깁니다.
5. 실행기를 **일부러 멈추려면 감시자(작업 C)를 먼저 멈춥니다** — `Disable-ScheduledTask -TaskName kis-us-dual-mom-watchdog`.
   그대로 두면 5분 안에 다시 떠서 “멈췄는데 왜 돌아?”가 됩니다(다시 켜기: `Enable-ScheduledTask`).

> 하트비트(`state\heartbeat.txt`) 방식은 설계 문서의 제안이지만 `run_loop.ps1` 수정이 필요해 이번 범위에서
> 제외했습니다(PR #24 와 충돌 방지). 그래서 감시자는 **프로세스 존재**로 생존을 판단합니다.

남은 수동 설정 — BIOS 전원 복구(Power On), Windows 업데이트 활성시간 **23:00~01:00**, UPS, 작업 계정 비밀번호
만료, 노트북 뚜껑 닫기, 네트워크·시각 — 과 실전 전 검증 10항목은 **`scripts/AUTOSTART-CHECKLIST.md`** 에 있습니다.

이 패키지의 `.ps1` 은 리눅스 작업 환경에서 **문법·구조만** 검증했습니다. 작업 스케줄러 등록과 `powercfg`
반영은 집 PC 에서 `check_autostart.ps1` 로 확인해야 합니다.

### 로그·락

- 실행 로그: `kis-us-dual-mom\logs\YYYY-MM-DD.log` (계획·주문 jsonl 과 같은 폴더)
- 당일 전송 락: `kis-us-dual-mom\state\live-send-YYYY-MM-DD.lock` (커밋 금지, `.gitignore`)
- 무인 실행이 멈추면 로그 마지막 줄의 종료코드를 보세요. `9/10/11/12/13/14/15` 는 **주문이 나가지 않은** 상태이고,
  `4` 는 매도 거부로 매수가 중단된 상태, `16` 은 **일부 주문의 접수 여부를 모르는** 상태(락 `partial`)입니다.
  다음 실행 전에 `--reconcile` 로 체결을 확인하세요.
  `13` 은 **미체결 조회 자체가 실패**한 경우, `14` 는 **주문가능금액 조회가 실패**한 경우입니다(네트워크·API).
  `15` 는 `--nav` 와 계좌 보유가 어긋난 경우 — `--nav` 를 실제 평가액으로 바꾸거나 전용 계좌에서 실행하세요.
  조회가 되는 상태에서 다시 돌리고, 사람이 `--reconcile` 로 확인한 뒤 정말 보내야 할 때만
  `--skip-open-order-check`(미체결 확인만) / `--force-resend`(당일 락만)를 씁니다.

## 규칙 (설계 §7 그대로)

- 신호: 각 월 마지막 거래일 종가에서 `M12(x)=P_t/P_{t-252}-1`. **기본 신호 티커는 실행 티커와 같은 `SPYM`/`QQQM`**(점점 5년 백테스트 기준)이고, `config.json`의 `strategy.signal_universe`를 `["QQQ","SPY"]`로 바꾸면 지수 ETF 가격으로 판단한다(주문은 alias가 SPYM/QQQM으로 바꿔 준다). `argmax(M12)>0` 이면 그 자산, 아니면 `M12(IEF)>0` 이면 IEF, 아니면 현금.
- 월말 거래일 달력은 신호 유니버스 **첫 종목**(기본 QQQM)의 일봉에서 세고, 그게 없으면 방어·완충·남은 종목 순서로 넘어간다.
- 목표: 위험 65% / 완충(SGOV) 35%. 위험 다리는 **SPYM**(같은 S&P500, 1주 $85.71이라 정수주 오차가 작다).
- 밴드 5%p: 다리별 `|목표-현재| ≤ 5%p` 면 거래하지 않고 현재 비중을 목표로 쓴다. 신호 자산이 바뀌면 양쪽 다리 모두 자동 거래.
- 체결: 신호일 종가로 계산 → **다음 거래일 지정가**. 매수 +0.5%, 매도 −0.5% 여유폭(설정값).
- 비용: 위탁 0.25%(매수·매도), SEC 0.00206%(매도만), TAF 0(2026-12-31까지 한시 면제, 2027-01-01 재개).
- 1회 티켓 $700: 설계 §7.6의 분할 가정을 그대로 옮겨 1회 주문이 $700을 넘지 않게 쪼갭니다(`split_tickets`). KIS 자체에는 이런 제한이 없으므로 `false` 로 두면 다리당 1건으로 보냅니다.

## 모의투자에서 안 되는 것 (KIS 문서 확인)

- **모의 미지원**: 현재가상세(호가단위·PER), 분봉, 미체결내역, 기간손익, 일별거래내역, 해외증거금, 복수종목시세, 미국 주간거래, 실시간 시세. → 미체결 확인은 주문체결내역(`ccnl`)의 `nccs_qty`로 대신합니다.
- **모의 지원**: 현재체결가, 기간별시세(일봉), 해외주식 잔고, 매수가능금액, 주문(지정가), 주문체결내역.
- 모의 REST 유량 **초당 1건** — 이 실행기는 호출 사이 1.1초를 둡니다.
- 모의 매도 TR은 문서 안에서 `VTTT1001U`(규격서 표)와 `VTTT1006U`(본문 주석)가 어긋나 있다. 실행기는 **TR 미지원/부재 성격의 오류**(문구에 TR 언급 + 미지원·없음·not found)에서만 한 번 교차 시도하고, 잔고 부족·호가 오류·장시간 외 같은 일반 거부에서는 재전송하지 않는다(같은 주문이 두 번 나가지 않도록).
- 일봉 `xymd`는 `YYYYMMDD`로 오므로 `daily()`에서 **`YYYY-MM-DD`로 정규화**해 돌려준다. 전략의 월 판정(`d[:7]`)과 형식을 맞추기 위해서다.
- 일봉(`HHDFS76240000`)은 1회 **최대 100건**이고 `ctx_area_fk100`/`nk100`(KEYB) 연속키가 **비어 오는 경우가 있다**.
  `daily()`는 KEYB가 있으면 같은 `BYMD`+KEYB로, 없으면 그 페이지의 가장 오래된 날짜 **하루 전**을 `BYMD`로 삼아
  최대 20회까지 이어 받아 300거래일을 모은다. 새 날짜가 안 늘면 중단하고, **첫 페이지 실패만 예외**로 올리며
  이후 페이지 실패는 모은 만큼 돌려준다(짧으면 전략이 '모멘텀 계산 불가'로 멈춘다). 초당 1건 유량은 기존 `_throttle()` 경로 그대로다.
- 일부 종목만 매매 가능하다는 문구만 있고 목록은 없습니다 → **SPYM·SGOV 주문 접수 여부를 첫 주에 확인**해야 합니다.

## 1개월 테스트 운영 절차

1. **매월 첫 거래일 개장 전(KST 23:00 무렵)**: `python3 runner.py --plan --fetch --nav 680` 로 신호·계획·잔고·주문가능 확인. 로그는 `logs/YYYY-MM-DD-plan.jsonl`. 실전이면 같은 출력에 `실전 상한: 매수 소요 ... 통과/초과`와 `주문가능: 외화 … / 통합 … → 적용 …`가 나온다.
2. **개장 직후**: 계획이 맞으면 **모의**는 `DRY_RUN=false python3 runner.py --send --fetch --nav 680`, **실전**은 `DRY_RUN=false ALLOW_LIVE=true python3 runner.py --send --fetch --nav 680`. (매도 → 매수 순서, 지정가) 같은 날 두 번째 전송은 종료코드 12로 막힌다.
3. **다음 영업일**: `python3 runner.py --reconcile YYYYMMDD` 로 체결·미체결·거부 사유 확인. 미체결은 취소 후 재판단(자동 재주문 없음). 매도가 거부돼 매수가 중단됐다면(종료코드 4) 매도 상태를 먼저 확인하고 `--plan`으로 다시 계산합니다.
4. **월 1회만** 판단합니다. 밴드 5%p 안이면 주문이 0건인 달이 정상입니다.
5. 4주 뒤: 신호일·주문·체결·비중 로그를 모아 백테스트 가정(다음날 종가 체결, 슬리피지 0.05%)과 비교.

### 실전 첫 실행 체크리스트

- `ALLOW_LIVE` 는 **주문을 보낼 때만** 켜고, 끝나면 지운다(기본은 잠김).
- `--plan` 출력의 실전 상한이 **통과**인지 확인한다. 초과면 `ticket_usd`·NAV를 조정해 다시 계획한다.
- `--plan` 출력의 `주문가능:` 줄과 `NAV` 를 함께 본다. **NAV 는 `--nav`(테스트 자본)로 고정**하고, 주문가능은 표시·전송 전 확인용이다.
- 같은 날 두 번째 `--send` 는 **종료코드 12** 로 막힌다. 정말 다시 보내야 할 때만 `--force-resend`(당일 락만)를 쓰고, 그 전에 `--reconcile` 로 미체결을 확인한다. 미체결 조회가 실패해 확인이 안 되면 `--skip-open-order-check` 없이는 보내지 않는다.
- 상한은 **1회 실행의 매수 소요** 기준이다. 같은 날 두 번 `--send` 하면 각각 100만 원까지 나갈 수 있으므로, 하루 한 번만 보낸다(중복 전송은 락으로 막지만 `--force-resend` 는 예외다).
- `--send` 는 **주문가능금액 조회가 실패하면(종료코드 14) 한 건도 보내지 않는다.** 이때는 네트워크·API 상태를 확인하고 `--plan --fetch` 로 조회가 되는지 먼저 본다.
- 매도 대금으로 상계하지 않는다(보수적). 위험자산을 바꾸는 달은 매도·매수 합계가 NAV를 넘어 보일 수 있다.
- `--reconcile` 로 체결을 확인하기 전에 다시 `--send` 하지 않는다.

## 미확인(첫 실행에서 확인할 것)

- **매수가능금액(psamount) 응답 필드**: 문서 기준 `echm_af_ord_psbl_amt`(통합증거금 기준 주문가능 외화금액) → `frcr_ord_psbl_amt1` → `ord_psbl_frcr_amt` → `ovrs_ord_psbl_amt`(외화 전용) 순으로 읽습니다. 집 PC 실응답에서는 `ovrs_ord_psbl_amt`가 $0, `frcr_ord_psbl_amt1`이 $2,498.76 이었습니다. `logs/*-plan.jsonl` 의 `buying_power.fields` 에 응답 원문이 남으므로 실제 필드명·값과 대조해 주세요(모르는 필드는 무시).
- 모의계좌의 **달러 예수금/총자산 필드**: `CTRP6504R`(모의 `VTRP6504R`) output3의 `tot_asst_amt` 를 읽도록 했지만 모의에서 값이 비면 `--nav` 로 직접 지정해야 합니다.
- **NYSE Arca 상장 종목(SPY·SPYM)의 주문 거래소 코드**: KIS 주문 코드는 `NASD/NYSE/AMEX` 세 개뿐이라 Arca를 어디로 보내야 하는지 문서에 없습니다. `config.json` 의 `orders.exchange` 에서 바꿀 수 있고, 첫 주문 거부 시 `msg1` 을 보고 정합니다.
- 모의계좌의 **해외증권 거래신청** 여부, 통합증거금 적용 여부(모의), 모의 초기 예수금.
- 모의에서 SPYM·SGOV·QQM 등 ETF 주문 가능 여부.
- 실제 위탁 요율(협의·이벤트), 환전 우대율 — 모의에는 수수료가 붙지 않으므로 실전 전환 때 별도 확인.
- **실전 환전**: 이 실행기는 달러 계좌에 달러가 있다고 가정합니다. 원화만 있는 계좌라면 환전(또는 통합증거금)을 먼저 처리해야 주문이 접수됩니다.
- **실전 앱키**: 모의 키와 별개입니다(도메인도 다름). 실전 키는 `KIS_ENV=live` 로만 쓰고, 모의 작업으로 되돌릴 때는 반대로 바꿔야 합니다.
- **100만 원 상한의 적용 범위**: 1회 실행(`--send`)당 매수 소요 기준입니다. 일중 누적·계좌 전체 노출·환전 수수료는 포함하지 않습니다.
- **첫 실전 주문의 거래소 코드·최소 주문 단위**: 모의에서 확인하지 못한 Arca 매핑과 SPYM·SGOV 주문 가능 여부가 실전에서도 같은지 확인해야 합니다.
