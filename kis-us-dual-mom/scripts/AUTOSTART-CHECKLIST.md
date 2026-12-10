# 집 PC 자동 시작 체크리스트 — kis-us-dual-mom

컴퓨터를 켜면 실행기가 뜨고, 밤 11시 40분 실행이 되고, 실수·정전·업데이트로 꺼져도 다음 날 아침에
확인할 수 있게 만드는 순서다. 설계 근거는 `data/reports/muse-auto-start-20261211.md`.

**스크립트가 하는 일 / 사람이 직접 해야 하는 일을 나눠 두었다.** BIOS·UPS·Windows 업데이트처럼
관리자 권한으로도 안 되는 항목은 3절에 모았다.

> 안전선: 이 패키지는 `.env` 를 바꾸지 않는다. `ALLOW_LIVE=true` 가 없으면 `run_daily.ps1` 이
> `--plan` 으로 내려간다. 감시자는 `run_loop.ps1` 만 다시 띄우고 주문을 내지 않는다.

---

## 1. 준비 (5분)

- [ ] PowerShell 을 **관리자로 실행**한다.
- [ ] `cd <저장소>\kis-us-dual-mom` 뒤 `git pull` 로 최신 스크립트를 받는다.
- [ ] `python --version` 이 된다. 안 되면 `-Python "C:\...\python.exe"` 절대 경로를 적어 둔다.
- [ ] `.env` 에 `KIS_ENV` · `DRY_RUN` · `ALLOW_LIVE` · `USD_NAV` 가 있는지 본다. **아직 `ALLOW_LIVE` 는 켜지 않는다.**

## 2. 스크립트 적용 (관리자, 10분)

| 순서 | 명령 | 하는 일 |
|---|---|---|
| 1 | `.\scripts\register_autostart.ps1 -Preview` | 등록될 작업 A(상주 루프)·C(감시자)를 미리 본다. 아무것도 바꾸지 않는다. |
| 2 | `.\scripts\register_autostart.ps1 -Python "C:\Python312\python.exe"` | 작업 A·C 등록. 로그온해 있어야 실행(Interactive). |
| 2-1 | (선택) `.\scripts\register_autostart.ps1 -RunWhenLoggedOff -IncludeDaily` | 로그온 여부와 관계없이 실행(S4U). 일일 작업(23:40)까지 함께 등록. |
| 3 | `.\scripts\enable_keep_awake.ps1 -DryRun` | 바꿀 전원 설정을 미리 본다. |
| 4 | `.\scripts\enable_keep_awake.ps1` | AC 절전·최대절전·디스크 끄기, 화면 10분, wake timer 허용. 현재 옵션은 `state\power-scheme-backup-*.pow` 로 백업. |
| 5 | `.\scripts\check_autostart.ps1` | 작업·전원·잠금·파이썬을 한 화면에서 점검. 경고가 0이 될 때까지 고친다. |
| 6 | `Start-ScheduledTask -TaskName "kis-us-dual-mom-loop"` | 지금 한 번 띄워 본다(주문은 23:40 이 지나야·조건이 맞아야 나간다). 상태 창 또는 로그로 확인. |

- [ ] 1~6을 마쳤다.
- [ ] `check_autostart.ps1` 결과가 **경고 0**이다.
- [ ] `state\power-scheme-backup-*.pow` 파일이 생겼다(되돌리기용).

### 작업 A·C·B 의 역할

- **작업 A `<접두사>-loop`** — 컴퓨터 시작 시 + 로그온 시 `run_loop.ps1`. 평일 23:40 KST 에 1일 1회 판단.
- **작업 C `<접두사>-watchdog`** — 시작 시 + 5분마다 `run_watchdog.ps1`. 실행기가 없으면 다시 띄운다. **주문 없음.**
- **작업 B `<접두사>-daily`** — 평일 23:40 `run_daily.ps1` 직접 호출(이중화). `register_task.ps1` 이 단독 소유하며
  `-IncludeDaily` 로만 함께 등록한다.

## 3. 사람이 직접 해야 하는 수동 설정

### 3-1. BIOS — 전원 복구 시 자동 켜기 (필수)

정전으로 꺼졌다가 전기가 다시 들어오면 PC 가 스스로 켜져야 한다. 부팅 중 `Del`/`F2` 로 BIOS 에 들어간다.

- [ ] `Restore on AC Power Loss` / `Power On After Power Failure` / `AC Recovery` 항목을 **Power On** 으로.
      (제조사마다 이름이 다르다. `Last State`·`Stay Off` 는 안 된다.)
- [ ] 저장하고 나온다. **테스트: PC 를 켠 채 멀티탭 전원을 끄고 10초 뒤 다시 켠다 → PC 가 스스로 켜지는지 확인.**

### 3-2. Windows 업데이트 — 밤에 재시작하지 않게 (필수)

- [ ] 설정 > Windows 업데이트 > 고급 옵션 > **활성 시간**을 **23:00 ~ 01:00** 으로 바꾼다.
      (업데이트 재시작이 이 시간대를 피한다. 23:30 개장~00:00 실행 구간을 보호하는 목적이다.)
- [ ] 같은 화면에서 **"업데이트를 완료하려면 다시 시작해야 합니다" 알림**이 자동 재시작을 하지 않게,
      재시작이 필요하면 **아침에 수동으로** 한다.
- [ ] `작업 스케줄러 > Microsoft > Windows > UpdateOrchestrator > Reboot` 작업이 있으면 사용 안 함으로 둔다.
      (Windows 판에 따라 없거나 권한이 필요하다. 강제로 바꾸지 말고 있는 경우만.)

### 3-3. UPS — 정전 대비 (권장)

- [ ] 컴퓨터 실측 소비전력을 확인하고 **1.5배 이상 용량**의 UPS 를 고른다(10분 이상 버티기).
- [ ] UPS 에 **본체 + 모니터 + 공유기**를 연결한다(공유기가 꺼지면 주문이 나가지 못한다).
- [ ] UPS 테스트 버튼으로 정전 상황을 한 번 재현한다. 배터리 교체 시기를 달력에 적는다.
- [ ] (선택) UPS 제조사 종료 프로그램을 쓰면 **배터리 5분 남았을 때만** 종료하게 설정한다.
      **전송 중(`state=partial`, 마지막 실행 `pending`)에는 종료하지 않도록** 하고 경고만 남긴다.

### 3-4. 로그온·계정

- [ ] 작업 A·C 를 **로그온 여부와 관계없이** 돌릴지 정한다.
      - `-RunWhenLoggedOff`(S4U)를 쓰면 로그인 화면에서도 실행되지만 **창이 보이지 않는다**(로그로 확인).
      - 쓰지 않으면 로그온해 있어야 한다. 재부팅 뒤 자동 로그인이 필요하면 그 선택은 보안과 편의의 문제다
        — 자동 로그인을 켜면 PC 앞에 앉은 사람이 계좌 설정 파일을 볼 수 있다.
- [ ] 작업 스케줄러 계정의 **비밀번호 만료일**을 확인한다(만료되면 작업이 멈춘다).
- [ ] 전원 버튼 동작: 실수를 막으려면 `enable_keep_awake.ps1 -PowerButtonDoNothing`.
- [ ] 노트북이면 **뚜껑을 닫아도 절전으로 가지 않게** 전원 옵션에서 따로 설정한다(이 스크립트는 뚜껑 설정을 바꾸지 않는다).

### 3-5. 네트워크·시각

- [ ] 유선 연결을 권장한다(무선은 절전 시 끊길 수 있다). 공유기 절전 기능이 있으면 끈다.
- [ ] Windows 시각 동기화가 켜져 있는지 확인한다(`설정 > 시간 및 언어 > 시간 자동 설정`).
      실행 시각은 KST 로 계산하지만, 신호 날짜 계산은 PC 시계를 믿는다.

## 4. 검증 테스트 (실전 잠금 전, 모두 통과해야 한다)

모의 계좌(`KIS_ENV=paper`)에서 한다. 표의 "확인 방법"은 실제로 눈으로 본 것만 통과로 친다.

- [ ] **1. 계획 점검** — `.\scripts\run_daily.ps1 -Plan` → 전송 없이 계획만, 종료코드 0.
- [ ] **2. 재부팅** — 재부팅 뒤 5분 안에 실행기 창(또는 프로세스)이 다시 뜬다.
- [ ] **3. 창 닫기** — 상주 루프 창을 닫고 5분 뒤 `logs\watchdog-YYYY-MM-DD.log` 에 `RESTART` 줄이 생기고 다시 뜬다.
- [ ] **4. 절전** — 15분 두고 와도 PC 가 절전으로 들어가지 않는다(화면만 꺼짐).
- [ ] **5. 로그아웃** — 로그아웃 상태에서도 작업 B(또는 A)가 시각에 돈다(시각을 5분 뒤로 바꿔 시험).
- [ ] **6. `-Plan` 오인 없음** — 저녁에 `-Plan` 을 돌린 뒤, 같은 날 23:40 실전 실행이 **건너뛰어지지 않는다**
      (`state\loop-last-run.txt` 의 모드가 `auto` 인 줄이 새로 생긴다).
- [ ] **7. 전송 중 종료** — 실행 도중 창을 닫으면 `loop-last-run.txt` 가 `pending` 으로 남고,
      감시자는 **재기동하지 않고** `state\watchdog-alert.txt` 에 `--reconcile` 안내를 남긴다.
- [ ] **8. 네트워크 끊김** — 네트워크를 끊으면 종료코드 16, 자동 재전송 없음, 락이 `partial`.
- [ ] **9. 놓친 실행** — 23:40 을 놓치면 다음 날 아침에 자동 전송하지 않는다(이월 금지).
- [ ] **10. 모의 전송** — 모의 계좌에서 전송 1회, 전송 락과 `orders.jsonl` 기록이 남는다.

## 5. 매일 아침 1분 점검

- [ ] `.\scripts\check_autostart.ps1` 를 돌려 **경고 0**.
- [ ] 어제 밤 실행이 있었나 — `state\loop-last-run.txt` 의 날짜·종료코드.
- [ ] 종료코드가 0 인가. 0 이 아니면 `logs\YYYY-MM-DD.log` 에서 이유를 본다.
- [ ] `orders.jsonl` 과 오늘 락 파일이 의도한 대로인가.

종료코드 뜻: 0 정상 · 3 드라이런 · 9 실전 잠금 · 10 원화 상한 · 11 주문가능 부족 · 12 당일 중복 ·
13 미체결 조회 실패 · 14 주문가능 조회 실패 · 15 NAV 불일치 · 16 전송 중 네트워크 오류(접수 미확인).

## 6. 문제가 생겼을 때

| 증상 | 확인 | 대응 |
|---|---|---|
| 아침에 실행 기록이 없다 | `check_autostart.ps1`, 작업 A 상태·마지막 결과 | 창을 직접 띄우고 `-Plan` 으로 점검. 원인을 고친 뒤 다음 정기 실행을 기다린다 |
| `pending` 이 남아 있다 | `state\loop-last-run.txt` 3번째 칸 | `python runner.py --reconcile` → 접수·미체결 확인 → 수동으로 실행기 기동 |
| 락이 `partial` | 락 파일 내용 | `python runner.py --reconcile`. **다시 보내지 않는다**(중복 위험) |
| 감시자가 계속 재기동한다 | `logs\watchdog-*.log` | 파이썬 경로·`runner.py` 존재·KST 시간대 확인. 원인 없이 재기동만 반복되면 작업 C 를 잠시 사용 안 함 |
| 실행기를 일부러 멈췄는데 다시 뜬다 | 작업 C(감시자)가 5분마다 재기동한다 | 멈추기 전에 `Disable-ScheduledTask -TaskName kis-us-dual-mom-watchdog` (다시 켜기 `Enable-ScheduledTask`) |
| 작업 A 가 `Disabled` | `Get-ScheduledTask <이름>` | `Enable-ScheduledTask -TaskName <이름>` |
| 전원이 계속 절전으로 | `enable_keep_awake.ps1 -Show` | 4절 값을 다시 적용. 노트북 뚜껑 설정도 확인 |

## 7. 되돌리기

- 전원 설정: `.\scripts\enable_keep_awake.ps1 -Restore` (가장 최근 `.pow` 백업을 가져오고 최대절전을 다시 켠다)
- 작업 해제: `.\scripts\register_autostart.ps1 -Remove` (일일 작업까지: `-Remove -IncludeDaily`)
- BIOS·Windows 업데이트·UPS 설정은 각 화면에서 직접 되돌린다.

## 8. 이 환경에서 확인하지 못한 것

이 패키지의 스크립트는 리눅스 작업 환경에서 작성되어 **문법·구조만** 검증했다. 아래는 집 PC 에서
실제로 실행해 봐야 확인된다.

- `Register-ScheduledTask` / `New-ScheduledTaskTrigger` 의 실제 등록 결과와 트리거 시각
- `powercfg` 명령의 실제 반영 여부(Windows 판·전원 옵션에 따라 이름·결과가 다르다)
- `Start-ScheduledTask` 로 다시 띄운 실행기가 같은 사용자 세션에서 창을 갖는지
- `Get-CimInstance Win32_Process` 의 `CommandLine` 이 권한 없이도 보이는지
