# 지령서 `taboi-20261208-gptdot-af-backfill`

| 필드 | 값 |
|---|---|
| 지령자 | `taboi` |
| 수신자 | `gptdot` |
| 우선순위 | `high` |
| 기한 | `2026-12-10(목) 22:00 KST` — 1년치 백필 + OpenDART 실호출 검증 회신. **점점 접근성이 `unknown`**이라(README §8.1) 이 기한은 "다음 접속 시 착수" 기준의 목표일입니다. 접속이 늦어 착수하지 못하면 기한을 넘겨 조용히 지나가지 말고 카드를 `blocked`로 내리고 사유 한 줄만 남깁니다 |
| 상태 | `issued` |
| 연결 task id | `gptdot-af-data-backfill-20261208` |
| 안전선 | `kis-trader-v3/`·`kis-us-dual-mom/`·`kis-smallmid/`·`miniapp/`·12/7 국장 섀도 설정 무수정 · 실주문·모의주문 API 호출 금지 · **키 값은 저장소·로그·리포트·회신·화면 어디에도 출력 금지** · `kr-alpha-finder/data/_store/` 커밋 금지 · 기존 점점 대기열 3건 순서 임의 변경 금지 |

## ① 목적과 완료 조건

`KR Alpha Finder`의 **AF-G0 데이터 계층**은 "날짜가 찍힌 실제 시장 데이터"가 없어 막혀 있었습니다. 수집기(`kr-alpha-finder/data/`, PR #6 `e60c7e9`)는 병합됐고 KRX는 샌드박스에서 실호출까지 확인했지만, ⑴ 샌드박스 셸이 `opendart.fss.or.kr`에 닿지 못해 **OpenDART 실호출은 픽스처 검증만** 된 상태이고 ⑵ 키가 샌드박스 `.secrets/`에만 있어 **집 PC에는 키가 없는 상태**였습니다.

2026-12-08 19:30 KST 사용자가 Google Drive `kis-bridge/keys.env`(본인 단독 권한, 112 bytes)에 `KRX_AUTH_KEY`·`OPENDART_API_KEY`를 올렸습니다. 이 지령은 **그 키로 집 PC에서 ⑴ OpenDART 실호출을 처음 검증하고 ⑵ KRX 1년치를 실제로 백필**하는 일입니다. 설계·엔진은 건드리지 않고 **데이터 수집만** 합니다.

완료 조건은 아래 A~E가 모두 충족되고 리포트·카드가 남는 것입니다.

### A. 키 로딩 (값 비노출)

1. Drive 동기화 폴더의 `kis-bridge/keys.env`를 **저장소 밖 로컬 경로**로 복사합니다(예: `%USERPROFILE%\.af-secrets\keys.env`). 저장소 작업 트리 안, `kr-alpha-finder/` 안, `data/` 안에는 두지 않습니다.
2. 파일을 **출력하지 않고** 변수 이름만 확인합니다(`KRX_AUTH_KEY`, `OPENDART_API_KEY` 두 개가 있는지). 값이 다르게 적혀 있으면(예: `KRX_KEY`, `DART_KEY`) 이름만 보고 매핑하고 그 사실을 리포트에 적습니다.
3. 현재 프로세스 환경변수로 올린 뒤 **존재 여부만** 확인합니다. 예:
   ```
   python3 -c "import os;print({k: bool(os.environ.get(k)) for k in ('KRX_AUTH_KEY','OPENDART_API_KEY')})"
   ```
   기대값 `{'KRX_AUTH_KEY': True, 'OPENDART_API_KEY': True}` — `False`가 있으면 4단계로 넘어가지 말고 `blocked`.
4. Drive 사본은 지우지 않습니다(사용자 판단). 로컬 사본은 `.secrets` 성격의 경로에 두고 **커밋 대상이 아님을 `git status`로 확인**합니다.

### B. OpenDART 실호출 첫 검증 — 이 지령의 핵심 미확인 항목

`kr-alpha-finder`에서 다음을 **1회씩** 실행하고 **건수·상태 코드만** 기록합니다(응답 원문·회사명·키 값 출력 금지).

```python
from data.opendart_client import OpenDartClient, stock_code_index

client = OpenDartClient(cache_dir="kr-alpha-finder/data/_store/_dart")
mapping = client.corp_codes()                 # corpCode.xml(ZIP) 파싱·캐시
print("corp_codes:", len(mapping))
by_stock = stock_code_index(mapping)
print("stock_code_index:", len(by_stock))
print("company(00126380):", client.company("00126380").get("status"))
```

- `corp_codes()`는 **매핑 건수 > 0**, `company()`는 `status == "000"`, `by_stock`은 6자리 종목코드 키가 1건 이상이면 통과로 봅니다. 실제 건수만 리포트에 적습니다.
- KRX와의 조인 확인: 백필에서 저장된 `krx_daily_quotes`의 `ISU_CD` 6자리 중 **1~3건**이 `by_stock`에 있는지 확인하고, 일치/불일치 건수만 적습니다.
- `DartNetworkError`면 네트워크 차단, `DartAuthError`(010/011/012/901)면 키 문제, `DartStatusError`(020 등)면 한도·시스템 오류로 **구분해서** 적고, 키 문제면 즉시 `blocked`(재시도로 한도 태우지 않음). `013`(자료 없음)만 나오면 그 자체를 사실대로 적습니다.
- 하루 한도(20,000건)를 아끼기 위해 `corp_codes()` 외 추가 호출은 하지 않습니다. 페이지네이션 `list.json` 수집은 이 지령 범위가 아닙니다.

### C. KRX 1년치 백필 (2025-12-01 ~ 2026-12-07)

```bash
cd kr-alpha-finder
# 1) 계획만 — 호출 0회, 저장 0건
python3 -m data.backfill --from 2025-12-01 --to 2026-12-07 --dry-run
# 2) 실제 수집 (기본 --interval 0.2, 기본 데이터셋 전부: 지수 3·시세 2·종목 마스터 2)
python3 -m data.backfill --from 2025-12-01 --to 2026-12-07
```

- `--dry-run` 출력의 거래일·휴장일·예상 호출 수를 먼저 적고, 실제 실행 결과와 대조합니다(다르면 이유를 적습니다).
- 규모 추정(실측 12/03~12/07 = 거래일 3일·21파티션·17,034행 기준): **약 245거래일 → 1,700여 파티션·140만 행 규모**. 확정치가 아니라 추정이며, 실제 값은 실행 결과로 적습니다.
- 데이터셋별 파티션·행 수를 나눠 적습니다(`krx_index_series`·`krx_daily_quotes`·`krx_stock_master`).
- **재개 확인**: 같은 명령을 한 번 더 실행해 `HTTP 0회`로 전부 `건너뜀`이 되는지 확인합니다(멱등성). 재실행은 데이터를 덮어쓰지 않아야 합니다.
- **429/5xx가 섞이면** `--interval 0.5`~`1.0`으로 올려 재실행합니다(이미 받은 날짜는 건너뛰므로 낭비 없음). 401·`KRXAuthError`면 키 문제이므로 `blocked`.
- 종료 코드 `0` 정상 / `1` 수집 오류 있음 / `2` 설정 오류를 리포트에 그대로 적고, `1`이면 **어느 날짜·어느 데이터셋이 비었는지** 목록으로 남깁니다.
- 저장 형식은 `pyarrow`가 있으면 Parquet, 없으면 CSV로 자동 대체됩니다. 실제 `format`을 적고, CSV로 떨어졌으면 용량도 적습니다. `pyarrow` 설치가 필요하면 설치 여부를 판단해 진행하되, 설치 실패로 백필 자체를 멈추지는 않습니다.
- **2015~2024 장기 백필은 이 지령에 포함하지 않습니다.** 1년치가 오류 0으로 끝나고 호출 한도·소요 시간이 확인된 뒤 별도 지령으로 진행합니다.

### D. 리포트

`data/reports/gptdot-af-g0-backfill-report.md`에 다음 표를 남깁니다.

| 항목 | 적을 내용 |
|---|---|
| 키 로딩 | 변수 이름 일치 여부, `True/False`, 로컬 경로(값 아님) |
| OpenDART | `corp_codes` 건수, `stock_code_index` 건수, `company("00126380")` status, 오류 유형(있으면), KRX 조인 일치 건수 |
| dry-run | 거래일·휴장일·예상 호출 수 |
| 실제 백필 | 기간·거래일·휴장·파티션·행 수(데이터셋별)·오류 건수·HTTP 호출 수·소요 시간·저장 형식 |
| 재개 확인 | 재실행 시 HTTP 호출 수(기대 0), 건너뛴 파티션 수 |
| 남은 일 | 2015~2024 장기 백필 조건, 폐지종목 2년 배치(결정 ⑤), 사업보고서 업종(PIT) 수집 — **착수하지 않고 항목만** |

### E. 카드 갱신

`data/status.json`의 `gptdot-af-data-backfill-20261208`만 `stage: "done"`(실패면 `blocked`), `progress`, `updated_at`, `report`, `summary`(1~3줄, 수치 포함)를 갱신합니다. 다른 카드·`meta`는 건드리지 않습니다.

## ② 넘기는 근거·자료

- **사용자 결정(2026-12-08 19:30 KST)**: Drive 파일로 키를 넘기는 방식 승인 → `kis-bridge/keys.env` 업로드 완료. 이 발행은 그 승인의 후속입니다.
- 키 파일 확인 사실(탭오이, 메타데이터만 조회 — 내용은 열지 않음): 이름 `keys.env`, 위치 `kis-bridge/`, 크기 112 bytes, 수정 2026-12-08 19:30 KST, 권한 **소유자 1명뿐**(공유 없음).
- 수집기 코드·사용법: `kr-alpha-finder/data/README.md` §1(키)·§2(백필)·§5(OpenDART 상태 코드)·§6(테스트), 병합 커밋 `e60c7e9`(PR #6).
- 샌드박스 실측(참고): KRX 2026-12-03~12-07 21파티션 17,034행·오류 0, 재실행 HTTP 0회, 2026-01-01 휴장 처리 확인, 종목 마스터가 날짜별 PIT 상장 유니버스임을 확인. **OpenDART는 네트워크 차단으로 미검증** — 이 지령이 그 첫 검증입니다.
- 상태판: `data/status.json` v3.7.9의 `gptdot-af-data-backfill-20261208`, 인수인계 `data/handoff.md` §0.3 ④(Step 2 진행 상황).
- 사전 결정(2026-12-08 09:20 사용자 승인): ⑥ PIT 업종 태그는 연 1회 사업보고서 갱신으로 G0 **조건부 통과**, ⑤ 폐지종목은 수동 2년 배치 — 둘 다 이 지령의 후속이며, 여기서는 **손대지 않습니다**.

## ③ 하지 않는 것

- **키 값 출력·기록 금지**: 화면·로그·리포트·커밋 메시지·회신·이슈 어디에도 쓰지 않습니다. 필요한 것은 `True/False`와 경로뿐입니다. `kis-bridge/keys.env`를 저장소로 복사하거나 `_store/`·리포트에 넣지 않습니다.
- `kis-trader-v3/`·`kis-us-dual-mom/`·`kis-smallmid/`·`miniapp/` 코드·설정 수정, 12/7 국장 섀도 설정·스케줄 변경 — **전부 금지**. 실주문·모의주문·KIS OpenAPI 호출 없음.
- `kr-alpha-finder/data/_store/`(런타임 산출물) 커밋 금지 — `.gitignore`에 이미 있습니다.
- 기존 점점 대기열(`gptdot-office-redistribution-ack-20261208` → `gptdot-kr-smallmid-v2-variants-20261207` → `gptdot-kr-smallmid-backtest-20261207`) **순서를 임의로 뒤바꾸지 않습니다.** 이 카드는 데이터 수집 단독 작업이라 위 대기열과 병행해도 되지만, 순서를 바꿔야 한다고 판단되면 직접 바꾸지 말고 회신에 적습니다.
- 2015~2024 장기 백필, 폐지종목 배치, 사업보고서 업종 수집, OpenDART `list.json` 대량 수집 — **이번 범위 아님**.
- 수집기 코드를 `main`에 직접 고치지 않습니다. 실행을 막는 버그를 발견하면 **별도 브랜치/PR로 수정안만** 올리고 회신에 적습니다(무단 `main` 변경 금지, PR 병합은 탭오이).
- `data/status.json`의 다른 카드·`meta`·`handoff.md` 수정 금지(현황판 반영은 탭오이가 합니다).

## ④ 회신

`accepted` → `doing` → `done`(또는 `blocked`)으로 갱신하고 **커밋 해시 + 1~2줄**을 남깁니다. 1~2줄에는 ⑴ OpenDART 검증 통과/실패 ⑵ 백필 기간·거래일·파티션·행 수·오류 건수 ⑶ 재개 확인 결과를 숫자로 넣고, 리포트 경로를 함께 적습니다. 키 값은 절대 적지 않습니다.

### 체크포인트

| # | 확인 | 통과 기준 | 실패 시 |
|---|---|---|---|
| 0 | Drive 파일 접근·로컬 복사 | `keys.env` 존재, 저장소 밖 경로 | `blocked`(파일 미확인) |
| 1 | 변수 이름·환경변수 | 두 변수 `True`, 값 비노출 | 이름 불일치면 매핑 후 기록, 값 없으면 `blocked` |
| 2 | OpenDART `corp_codes`·`company` | 건수 > 0, status `000` | 인증/네트워크 구분해 기록, 인증이면 `blocked` |
| 3 | KRX dry-run | 거래일·예상 호출 수 확인 | 인자 오류면 종료 코드 2로 기록 |
| 4 | 1년치 실제 백필 | 오류 0, 종료 코드 0 | 429면 `--interval` 상향 재실행 |
| 5 | 재실행 멱등 | 같은 기간 재실행 시 HTTP 0회 | 덮어쓰기 발생 시 즉시 중단·보고 |
| 6 | 리포트·카드 | `data/reports/gptdot-af-g0-backfill-report.md`, 카드 `done` | 실패 항목은 `blocked`+사유 |
