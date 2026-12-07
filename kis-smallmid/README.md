# smallmid 섀도 진입 경로 초안 (격리 리플레이 전용)

기존 v3/프로티나 코드·원장·스케줄러와 연결하지 않는다. 장중 수집기를 실행하거나 KIS에 연결하지 않는다. 주문·계좌·인증 코드가 없고 출력의 `orders_sent`는 항상 0이다. 초안은 캡처/합성 입력으로 **장전 마스터 → 확정 일봉 후보 → 조회 응답 → 호가 필터 → 가상 진입 기록** 경로를 검증한다.

```sh
cd kis-smallmid
python -B -m unittest -v
DRY_RUN=true python -B shadow.py fixture.json --kospi kospi_code.mst --kosdaq kosdaq_code.mst
```

PowerShell에서는 `$env:DRY_RUN='true'`로 지정한다. `DRY_RUN`이 정확히 `true`가 아니면 CLI는 코드 9로 종료하며 원장을 열지 않는다. CLI는 지정 입력만 읽고 모듈 폴더의 `smallmid-fixture.sqlite3`에만 가상 진입을 기록한다. 이 파일과 입력 파일은 공유하거나 커밋하지 않는다.

## 입력 계약

- `scan_at`은 +09:00 포함 ISO 시각, `session`, `prev_session`, `master_session`, `v3_session`은 YYYY-MM-DD. 이전 거래일의 정확한 판정은 거래소 달력을 사용하는 수집기 책임이다. 두 CP949 KIS 마스터를 같은 날짜로 명시한다. v3의 당일 상위 60개 종목코드가 없거나 불완전하면 진입을 막는다. 설계의 프로티나 8종목은 기본 제외이며 `protina_additional`로 최신 추가 코드를 넣는다.
- `reviewed_master_share_scales`에는 KOSPI/KOSDAQ별, 실제 응답과 대조한 상장주수 단위 배수(1 또는 1,000)를 명시한다. `rows` 배열에는 `code`, `asof`, `close`(원주가), `shares_normalized`, `adv20`, `listed_sessions`, `sector`(SEC/SFT/PRT/PWR), `p1`, `p2`를 넣는다. 앞선 확정 일봉으로 계산한 P1/P2·코스닥 필터만 입력한다. `kosdaq_above_ma60`이 정확히 true이고 독립 위험 입력 `risk_paused`가 정확히 false일 때만 신규 진입한다. `ledger_base`는 테스트용 가상 기준값이다.
- `snapshots[종목코드]`에 `price_at` (ISO +09:00), `price` (KIS `inquire-price` 응답 봉투), `book` (KIS 호가 응답 봉투)을 제공한다. 호가의 `output2.stck_shrn_iscd`로 종목이 일치해야 한다. 신선도·VI·위험 플래그·호가단위가 불명확하면 거부한다. 현장 호출 확인 없이 예시 정상값을 기본값으로 적용하지 않는다. `reviewed_normal_status_codes`와 `reviewed_inactive_vi_codes` 입력은 수집기 통합 전 정상 샘플과 대조할 항목이다. 테스트 데이터 구성은 `test_shadow.py`에 있다. 응답을 보관할 때 키·헤더·계좌 값은 저장하지 않는다.
- 09:15~14:30 KST만 신규 진입. 시초 +3% 이상, −3% 미만은 건너뛴다. 호가 스프레드는 3틱과 0.4% 둘 다 충족해야 한다. 3배 매도 잔량과 지정값 이하 표시 잔량을 동시에 제한하며, 적용 가능한 수량이 0이면 진입하지 않는다. 후보당 P1 우선, 스캔 4개, 신규 2건/일, 종목 5개/섹터 2개, 가상 기준 현금 25% 및 위험/유동성 상한을 적용한다.

## 검증 범위와 다음 게이트

- 21개 합성 단위테스트. 공식 소스와 고정폭 오프셋·응답 필드명을 확인했다. **실제 KIS 마스터 파일/실호가/정상 코드와의 실측 대조는 하지 않았다.** 명칭·단위 및 거래 상태의 미확인 값을 추측해 승인하지 않는다.
- 이 초안은 분리된 가상 **진입** 원장만 기록한다. 청산·수익률 계산·원장 NAV/킬스위치 산출은 섀도 실행기 연결 전 별도 검증이 필요하다. 이 상태를 장기간 돌아가는 프로그램으로 사용하면 안 된다. 공식 거래일 달력, 상장주수 교차검증, P1/P2 피처 생산기, 종목별 테마 근거 파일·당일 v3 배제 스냅샷 생산기, 실제 호가 읽기 전용 어댑터, 가상 청산·일손실/주손실 상태, 로그/출력/예약은 연결하지 않았다. 실주문 및 모의 증권 주문 전송은 범위 밖이다.
- 공식 KIS 참고: [KOSPI 마스터](https://github.com/koreainvestment/open-trading-api/blob/main/stocks_info/kis_kospi_code_mst.py), [KOSDAQ 마스터](https://github.com/koreainvestment/open-trading-api/blob/main/stocks_info/kis_kosdaq_code_mst.py), [현재가 필드](https://github.com/koreainvestment/open-trading-api/blob/main/examples_llm/domestic_stock/inquire_price/chk_inquire_price.py), [호가 예제](https://github.com/koreainvestment/open-trading-api/blob/main/examples_llm/domestic_stock/inquire_asking_price_exp_ccn/inquire_asking_price_exp_ccn.py).
