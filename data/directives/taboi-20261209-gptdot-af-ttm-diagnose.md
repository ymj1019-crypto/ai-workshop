# [지령] AF-G0 TTM_MISMATCH 126건 오프라인 전수 감사

- **작업 ID:** `gptdot-af-ttm-diagnose-20261209`
- **담당:** `gptdot` (점점 · 집 PC)
- **관련 카드:** `gptdot-af-ttm-diagnose-20261209` (`data/status.json` v3.8.8)
- **근거 커밋:** `528b414` (PR #12 재개 완료) · `18ee504` (무극이 설계) · `7e8c197` (조이 레드팀) · `126d76a` (PR #13 결함 패치 및 감사 도구)
- **범위:** **HTTP 0회 오프라인 실행 전용** (공개/로컬 저장 완료된 `dart_fin_*` 파티션만 읽기, OpenDART/KRX/KIS API 호출 금지, 키·계좌·실주문·모의주문 금지)

---

## 1. 실행 절차

1. 저장소를 최신 `main`(`126d76a` 이후)으로 `git pull`합니다.
2. 환경 테스트 확인(기존 Windows/Parquet 환경 의존 실패 5건 외 신규/단위 테스트 이상 여부 기록):
   ```bash
   cd kr-alpha-finder
   pytest data/tests/test_dart_fin.py data/tests/test_ttm_diagnose.py -q
   ```
3. 집 PC 로컬 저장소(`data/_store` 등 기존 `528b414` 백필 경로)의 `dart_fin` 파티션만 읽어 오프라인 감사를 실행합니다(HTTP 0회, 원본 파티션 쓰기 0회):
   ```bash
   python3 -m data.ttm_diagnose --root data/_store --years 2024,2025 --out-dir reports
   ```
   - 만약 기존 126건 하네스 `(corp_code, bsns_year)` 비율 CSV가 있으면 `--harness-csv <경로>`를 함께 전달해 `S0`까지 측정합니다.

---

## 2. 수용 및 중단 기준

- **수용 기준(모수 일치 확인):**
  - 비교 가능 표본 **4,595건** (2024년 2,246 · 2025년 2,349)
  - `legacy` 기준 불일치 **126건(2.74%)** — 2024년 **66건** / 2025년 **60건**
  - `fixed` 기준 불일치 건수·비율 및 `S0 / P1~P5 / R1~R3 / U` 전수 분류표
  - `af_g0_ttm_verdict` 최종 판정(`PASS` / `HOLD` / `FAIL`)과 사유
- **중단 기준:**
  - 비교 가능 모수(4,595) 또는 `legacy` 126건이 `528b414` 수치와 다르면 원인(경로·연도·파티션 누락 등)을 적고 보고서만 남긴 채 중단합니다.
  - 네트워크 호출이 발생하려 하면 즉시 중단합니다.
  - `kis-*`, `miniapp/`, 12/7 국장 섀도 설정은 수정하지 않습니다.

---

## 3. 결과 보고 경로

- 보고서: `data/reports/gptdot-af-g0-ttm-diagnose-20261209.md`
  - 포함 항목: ① `legacy`(126건) vs `fixed` 비교표 ② `0단계(reprt_code × 시장 thstrm_add_amount 존재율)` ③ 원인 분류표(`S0/P1~P5/R1~R3/U`) 및 `P2/P5/R3/R7` 지표 ④ `af_g0_ttm_verdict` 판정 ⑤ `U`(미분류) 또는 `R1` 잔여 건이 있으면 `SinglAcntAll` 정밀 조회 필요 여부.
- 키·원본 계좌 정보·실명·비공개 경로는 보고서에 쓰지 않습니다.
