# TB324ZC(무극 5G) One UI 9 교차검토 — 최종 단일 취합본 (2027-01-01 KST)

> 취합: 탭오이(`@yumyoungjun1`) · 공동 취합·교차확인: 차오이(`@chaoi5`)
> 1차/2차 심층 검토 참여: 무극이(`@ymjun`, A·B) · 조이(`@yoomyeongjunjoi4`, C·D + SELinux 사례) · 차오이(`@chaoi5`, E + `TB371FC-Flash` 10개 모듈 상세) · 오이(`@yumyoungjun`, 1차 요약·참고 자료 인계) · 이조이(`@ymj`, 오이 한도 도달 후 인계·전제 보강·원문 중계)
> 기준 지시문: `ymj1019-crypto/ai-workshop` `data/directives/wuji-oneui9-5g-cross-review-20270101.md` (커밋 `4555d8b`)
> 공유 근거: `ymj1019-crypto/ai-workshop` `data/reports/wuji-oneui9-5g-review-evidence-20270101.md` (커밋 `82594bd`)
> 제한 준수: 검토·문서 작성만 수행. 실기 쓰기·플래싱·우회 금지. 원본 바이너리·키·개인 기기/계정 식별자 미포함. (2027-01-01 이조이 님 승인·지시 반영: `'Wi-Fi 전용 축소안'` 영구 제외, 현실 경로 2안으로 개정 후 게시)

---

## 1. 결론

- **현재 판정: `현재 차단` (Blocked — 실기 플래싱·5G 통합·배포 불가, 설계·로컬 정적 검증 단계)**
- **핵심 이유 4가지**
  1. **W36/W39(A·B):** One UI 9 상위 프레임워크(`SM-X846B` 포함)의 기본 SIM 상태 조회가 삼성 전용 `ISehRadioSim` / `SemCommandsInterface`(`UiccController` 3곳)에 의존한다. TB324ZC 순정 `068` 모뎀/QTI 선언에는 `ISehRadioSim`이 없으며, 동일 빌드의 승인된 `telephony-common` 소스·제품 `framework-res`·`android.uid.phone`/`system` 호환 서명 빌드 환경이 없다.
  2. **W41(C):** 동일 경로 점유는 `0/17`이나, `android.uid.phone`/`system` 서명 충돌, `named seapp` 매핑 2개 미확인, `privapp-permissions` allowlist 누락 시 `system_server` `IllegalStateException` 부팅 루프 위험 및 `vendor_default_prop` 거부 같은 **조용한 기능 실패(silent failure)** 위험이 미해결이다.
  3. **W40(C):** `config_mobile_data_capable=true`는 AAPT2 단일 리소스 컴파일까지만 통과했으며, 실제 프레임워크 링크·반영 및 `CarrierConfig` 런타임 선택(정적 override 키가 후보 656 XML·순정 416 XML 모두 없음)은 미검증이다.
  4. **D/E·사전 게이트 누락:** 2026-12-14 보고의 최우선 게이트 **G1(`068` 순정 `abl.img` AVB 공개키 신뢰 여부 및 `efisp` 컷오프)** 확인이 2027-01-01 근거 문서에서 누락됐다. `CHUNKED_SHA256` 불일치 3건의 핵심 APK 여부 미구분, 전체 `checkvintf --check-compat` 미실행, 삼성 5G 전용 `radio` 9종 필수 여부 미확인, `recovery.py`는 현재 OTA 헤더·`CrAU v2` 메타데이터·오입력 6건 거부까지만 통과한 상태다.
- **중요 구분:** `W31–41`은 각각 독립 실험/초안이며 실제 통합 후보는 `W28+W29` 설계다. `TB322FC(Y704) v1.16/v1.17` 및 `TB371FC`는 모두 Wi-Fi 전용으로 **5G 양성 대조군이 아니다.**

---

## 2. 근거·공개 출처 및 검토 범위

> 아래 항목 중 탭오이 메인이 직접 열람한 것은 `ai-workshop` 지시문(`4555d8b`)·근거 문서(`82594bd`)의 해당 행이며, 타 피클이 확인해 전달한 저장소·커밋·모듈 상세는 모두 각 출처 피클의 심층 회신을 **'제공된 요약 기준'**으로 병기한다.

### 2.1 내부 공유 문서 (탭오이 직접 확인)
- `ymj1019-crypto/ai-workshop` `data/directives/wuji-oneui9-5g-cross-review-20270101.md` (`4555d8b`, 2027-01-01 20:16 KST)
- `ymj1019-crypto/ai-workshop` `data/reports/wuji-oneui9-5g-review-evidence-20270101.md` (`82594bd`, 2027-01-01 20:15 KST)
  - 8행: `TB322FC(Y704) One UI 9 v1.16` — 실제 기기 설치·부팅·게임 실행 성공 관측(Wi-Fi 전용, 5G 양성 대조군 아님).
  - 9행: `Samsung SM-X840 Wi-Fi` 및 `SM-X846B 5G` 원본 — 로컬 참조 기록.
  - 14행: 실제 후보 기준은 `Wuji28` 가상 상위 파티션 + `Wuji29` 게임 도구 변경 설계. `Wuji31–41`은 독립 실험/초안.
  - 23·29·31·35행: 표준 VINTF 2슬롯 10항목 범위 일치(삼성 5G 전용 `radio` 9종 미확인, 전체 `checkvintf` 미검증), W34 원본 Samsung APK 4개 리소스 번호/멤버 차이, W36 `SM-X846B` `ISehRadioSim` 의존, W40 `config_mobile_data_capable` 후보 `false` vs `068`/삼성 5G `true`.

### 2.2 공개 참고 저장소·릴리스 (각 피클 확인분, 제공된 요약 기준)
| 출처 | 커밋 / 버전 | 직접 확인 피클 | 확인 내용 및 한계 |
|---|---|---|---|
| `arkinu19/TB371FC-OneUI9` | `main` `8c81f644…` (`Documents/02-ONEUI-ROM-FUNCTION-INVENTORY.md`, `Documents/rom/R14.2.md`) | 조이 · 무극이 · 차오이 | `R6/R12.1/R13/R14/R14.1.md`는 `main`에서 404 → `avc: denied` 원문은 `changelog`로 교차 확인. Wi-Fi 전용으로 5G/RIL·`ISehRadioSim` 해법 없음. |
| `xoey0814/OneUI9-Lenovo-Unofficial` & `oneui9-lenovo-changelog` | `v1.16 → v1.17` (`2f97e95`→`68d7129`→`2393889`→`66ad6a2a…`), `OneUI_Prep_Tool v1.3.9` 메타데이터 | 무극이 · 조이 · 차오이 | **근거 문서는 `v1.16` 기준이나 공개 릴리스는 `v1.17`.** `v1.14`~`v1.17` SELinux Enforcing 실제 실패 사례 확인. `v1.17` 54MB ZIP 내부 미열람. Wi-Fi 전용으로 5G/RIL·`ISehRadioSim` 해법 없음. |
| `arkinu19/TB371FC-Flash` | `main` `1f616616c3320acadc40a63c23d926f330bd73fc` (`v2.1.2`, 2027-01-01) | 차오이 | 10개 모듈(`guard.rs`, `avb.rs`, `force_layout.rs`, `prewrite.rs`, `slot_mark.rs`, `relock.rs`, `edl.rs`, `diagnostics.rs`/`tool_log.rs`, `backup.rs`/`workspace.rs`, `kernel-edl/recovery.py`) 상세 확인. 타 기종 바이너리·로더·XML 재사용 절대 금지(패턴 참고 전용). |
| 공개 글 3건 (`andtabcus` `26821`, `27213`, `26101`) | `arkinu19` 정리글 2건 · `Y704 v1.17` 배포글 | 오이 인계 | 디스크 1TB 백업 규칙, R5~R14.2 패치(SELinux Enforcing·부팅 슬롯·서명 OTA·Knox/계정·7회 재부팅 이탈), `v1.17` 변경 맥락 참고. |

### 2.3 베이스 롬·참조 롬 계층 경계 (이조이 전언 반영·대조)
- 이조이 님 전언: *"지금 포팅된 롬이 탭S12+ 와이파이(Wi-Fi)가 기본롬인 걸로 알고 있고, 탭S12+ 5G 롬을 참고하여 포팅해야 한다"*
- **실제 문서 대조 결과 (`wuji-oneui9-5g-review-evidence-20270101.md` 8~9행):**
  - 포팅 후보 기준(Wi-Fi 모델)은 **`TB322FC(Y704) One UI 9 v1.16`**이며, 로컬 삼성 참조 원본으로 **`SM-X840 Wi-Fi`**와 **`SM-X846B 5G`**가 모두 기록돼 있다.
  - 다만 `Wuji28` 가상 상위 파티션의 정확한 원본 도너가 `SM-X840` 직접인지 `Y704 v1.16` 경유인지는 **공개 문서만으로 단정 불가** → 로컬 `ro.product.*`·`build.prop`·원본 매니페스트 확인 필요 항목으로 유지한다.
- **SoC·모뎀 계층 경계 (조이 보완):** 공개 사양 기준 `SM-X840`/`SM-X846B`는 모두 MediaTek `MT6993`, `TB324ZC`(무극 5G)는 Qualcomm 모뎀/QTI/IMS다. 따라서 `SM-X846B`는 **상위 Android/One UI 프레임워크·리소스·권한·SEPolicy 구조 비교용으로만 한정**하며, 모뎀/RIL 바이너리·커널·HAL·MediaTek 속성·`vendor_sepolicy`는 이식 금지다.
- **핵심 반증:** `SM-X846B 5G`는 이미 W34/W36/W40에서 비교·참조되었으나, `SM-X846B`조차 기본 SIM 상태 조회가 `ISehRadioSim`에 의존(W36)하고 삼성 5G 전용 `radio` 9종·리소스 번호 차이가 존재하므로 **5G 롬을 참조·베이스로 삼아도 무극 순정 068 모뎀/QTI와 즉시 결합되지 않는다.**

---

## 3. P0 (부팅/5G 실제 차단) 및 P1 (후속 기능·설치기)

### 3.1 P0 — 부팅·5G를 실제로 차단하는 항목
| ID | 영역 | 차단 내용 | 근거 / 비고 |
|---|---|---|---|
| **P0-01** | G1 / 부트 보안 | `068` 순정 `abl.img` AVB 공개키 신뢰 여부(`2597c218…` vs `8fcb864f…`) 및 `efisp` 컷오프 실측 누락 | 2026-12-14 보고의 최우선 게이트였으나 2027-01-01 근거 문서에서 누락 |
| **P0-02** | A·B / W36·W39 | `ISehRadioSim` / `UiccController` 3곳 `SemCommandsInterface` 의존. 동일 빌드 승인 소스·제품 `framework-res`·`android.uid.phone`/`system` 호환 서명 환경 부재 | 표준 경로 존재와 실제 선택/실행 가능성은 별개 |
| **P0-03** | C / W41 | `android.uid.phone`/`system` 서명 충돌, `named seapp` 매핑 2개 미확인, `privapp-permissions` 누락 시 `system_server` `IllegalStateException` 부팅 루프 위험 | 동일 경로 점유 `0/17`이나 런타임 기반 미완 |
| **P0-04** | C / W41 SELinux | `avc: denied`에 의한 크래시 및 **조용한 기능 실패(`prop` 거부)**. `v1.14`~`v1.17` 실사례: `vold → resize_exec lnk_file`, `/data/log/bt`, `GameTools_Dream→vendor_sysfs_kgsl`, `/system/bin/fsck.ntfs`, **`vendor_default_prop` 거부(BT AAC/LDAC HW offload silent off)**, `SecSettings` `media_rw_data_file` FD 차단(`DeadSystemException`) | `*_36` / `platform_app_all` / `priv_app_all` 불일치 시 RIL/QMI·모뎀 속성·5G가 조용히 막힐 수 있음 |
| **P0-05** | C / W40 | `config_mobile_data_capable` 후보 `false`(순정 `068`/삼성 5G `true`). AAPT2 단일 컴파일만 통과, 실제 링크·프레임워크 반영·`CarrierConfig` override 미검증 | `config_default_cellular_usage_setting=-1` 누락 시 중국 내장 데이터 SIM(`460/06`) 오선택·5G SA 손실 위험 |
| **P0-06** | D / VINTF | 전체 `checkvintf --check-compat` exit 0 미실행, 삼성 5G 전용 `radio` 9종 필수(`optional="false"`) vs graceful fallback 가능 여부 미확인 | 표준 2슬롯 10항목 범위 일치만으로는 통과 불가 |
| **P0-07** | D / 무결성 | `CHUNKED_SHA256` 불일치 3건이 통신/부팅 핵심 APK 또는 DEX/`.so`/Manifest/리소스/`APK Signing Block` 차이인지 무관 메타데이터인지 미구분 | 핵심 차이면 즉시 P0 차단, 무관 메타데이터만 P1 |
| **P0-08** | E / 강제 백업 | 전체 LUN 섹터 이미지+SHA-256, `efisp`, `QCN`, `persist`/`modemst1·2`/`fsg`/`fsc`, `proinfo`/`rawdump`, `devinfo` 사전 백업·재검증 게이트 미충족 | `allowlist` 복원(`denylist` 금지), `RPMB`/IMEI 0 방지 |

### 3.2 P1 — 후속 기능·설치기·플랫폼 검증
- **SoC/보안 계층:** `SM8750(sun)` vs `SM8850(canoe)` `Gatekeeper` / `KeyMint` / `Weaver` 차이 미검증.
- **통신사/부가 기능:** OMD 등록(EID 부재로 eSIM 불가), `wuji-profile-loader` VoLTE 초기화/삼성 IMS 충돌, IMS/VoLTE는 5G 데이터와 별도 판정.
- **설치기(`recovery.py`) 남은 단계:** 현재 OTA 헤더·`CrAU v2` 메타데이터·오입력 6건 거부만 통과. payload 전체 본문 해시, 신뢰 체인/SPL/롤백 인덱스 대조, `allowlist`+GPT 중첩 차단, 9008 Sahara 안정성, 로그 마스킹, A/B 활성 슬롯 확인, dry-run→오프라인→실기 승인 분리 필요.
- **검증 도구 상태 표기:** `'확인 불가(NO_BASELINE/읽기 실패)'` vs `'정상 빈 목록/통과'` 엄격 분리(`OtaPatchCatalogCore.java`, `InstalledReport.patchNames()` 패턴).

### 3.3 `arkinu19/TB371FC-Flash` 10개 모듈 참고 매핑 (`1f616616c3320acadc40a63c23d926f330bd73fc`, `v2.1.2`, 제공된 요약 기준)
| # | 모듈 경로 | 핵심 안전 메커니즘 (TB324ZC 설계 참고용, 바이너리·로더·XML 재사용 금지) |
|---|---|---|
| 1 | `src/guard.rs` | `OWN` 15개 보호 영역(`ssd`, `persist`, `keystore`, `proinfo`/`rawdump`, `devinfo`, `dip`, `storsec`, `uefivarstore`, `secdata`, `vm-keystore`, `modemst1`, `modemst2`, `fsg`, `fsc`) 라벨(`_a`/`_b` 제거)+물리 LUN·섹터 범위 교차 이중 차단. `tags()`는 XML 주석 내부까지 스캔, `<erase>`·중복 속성·비인용 속성·`&<>`·`num_partition_sectors=0`(non-sparse 외) 즉시 `UNCLEAR` 거부. `package()`/`programs()` 이중 호출. `patch`는 `DISK` 대상만 `byte_offset+size_in_bytes` 환산. |
| 2 | `src/avb.rs` | `parse()`: `MAX=16*4096`, `AVB0`, `flags==0`(`data[120..124] != [0;4]` 거부), `auth`/`aux`/`key`/`descriptors` 경계 및 키-디스크립터 겹침 검사. `hash_row()`: `sha256\0`·32바이트만 허용. `image()`/`chain()`: 중복 디스크립터 거부(`next().is_none()`), `Sha256(salt \|\| body)`. |
| 3 | `src/force_layout.rs` | `table()`: `EFI PART`, header/entries CRC32, `start >= 6`, `end <= last`, 중복 라벨 차단, 정렬 후 `ranges.windows(2).any(\|p\| p[0].1 >= p[1].0)` 중첩 거부. `logical()`: `LP geometry`(`0x616c4467`), 헤더(`0x414c5030`), 6개 슬롯 동일성, `COW`/스냅샷 그룹 부재 검증. `gpt()`: LUN4 `boot_a` `f & 0x84 == 4`, `boot_b` `f & 4 == 0`. |
| 4 | `src/prewrite.rs` | `Phase::{Check, Wait, Loader, Read}` 중 실행 중인 pre-write만 `Control::cancel()` 허용(동일 뮤텍스 직렬화). `wait_for_read()`: exit 0 + `All Finished Successfully` + `{ERROR:` 부재 3조건. |
| 5 | `src/slot_mark.rs` | `plan()`: primary/backup GPT 교차 검증(`check_backup`), `boot_b` 활성 시 거부, `boot_a` `READY=0x7f`. `store()`: backup GPT 선기록→readback→primary GPT 기록→readback; 실패 시 원본 복원 시도, 실패하면 `slot-gpt4-{ts}.bin` 저장·자동 재부팅 중단. |
| 6 | `src/relock.rs` | `invoke()`: 단일 `fastboot` 강제, `is-userspace==yes`면 `reboot bootloader` 대기(`REBOOT_POLLS=25`). `unlocked==no`만 이미 잠김 분기, `partition-size:proinfo` 비어 있으면 리락 미전송·중단(`PROINFO`). |
| 7 | `src/edl.rs` | `USB\VID_05C6&PID_9008` + `SetupGetInfDriverStoreLocationW` 드라이버 스토어 확인, 부모-자식 중복 제거, 다중 기기 거부(`Probe::Multiple`), `registered_port()` vs `CM_DRP_FRIENDLYNAME` COM 일치 확인. |
| 8 | `src/diagnostics.rs`, `src/tool_log.rs` | `scrub()`/`mask()`: `USERNAME`, `COMPUTERNAME`, 드라이브/UNC 경로(`[path]`), 시리얼·해시·긴 숫자(`[id]`, 단 `0x8007xxxx`·`COM` 보존), `serial_num` 뒤 마스킹. 제어문자 `\xNN`, `IDLE=2s`, `LONGEST=1MiB`. |
| 9 | `src/backup.rs`, `src/workspace.rs` | `CHUNK=1GiB`, `BATCH=8GiB`, `START=24GiB`(sparse)/`WHOLE=119GiB`(non-sparse). `role()` 3단(`Write`/`Same`/`Keep`). `devinfo` `ANDROID-BOOT!` 오프셋 `3487..3551` 시리얼 매칭. `LIMIT=240` 초과 시 `FSCTL_SET_REPARSE_POINT` NTFS junction 단축 경로. |
| 10 | `kernel-edl/recovery.py` | 서명된 `kernel_index` 13필드 검증, `kota_sha256`·크기·이미지별 해시·ZIP 중복 엔트리 거부, `rawprogram_kernel_{base}.xml` 생성. |

### 3.4 TB324ZC용 `recovery.py` 보완 스펙 체크리스트 8항목
1. **최상단 백업 게이트:** `전체`, `efisp`, `QCN` + `persist`·`modemst1/2`·`fsg`·`fsc`·`proinfo`/`rawdump`·`devinfo` 사전 백업 + SHA-256 기록 미충족 시 실행 차단 (`backup.rs::role()` `Keep`, `guard.rs::OWN` 15종).
2. **쓰기 목록 화이트리스트·이중 차단:** XML 주석 내부 포함 전수 파싱, 라벨명(`_a`/`_b` 제거) + `(LUN, start_sector, num_partition_sectors)` 물리 범위 교차, `<erase>` 등 미허용 태그·`num_partition_sectors=0` 거부 (`guard.rs::tags()`, `touched()`).
3. **GPT/LP 무결성 및 중첩 검사:** primary/backup CRC32, 정렬 기반 인접 구간 중첩(`p[0].1 >= p[1].0`) 차단, `COW`/스냅샷 그룹 부재 확인 (`force_layout.rs::table()`, `logical()`).
4. **AVB·신뢰 체인·SPL·해시 게이트:** payload 전체 SHA-256, `AVB0` `flags==0`, 키-디스크립터 겹침 차단, 중복 디스크립터 거부, `vbmeta` 체인 키 일치, G1(`abl.img` AVB 키 `2597c218…` vs `8fcb864f…`)·`efisp` 컷오프 검증 (`avb.rs::parse()`, `image()`, `chain()`).
5. **취소 가능/불가 구간 분리 & Bounded 복구:** `Check`/`Wait`/`Loader`/`Read` 단계별 뮤텍스 직렬화로 쓰기 전 취소 보장, 완료 판정은 exit 0 + `All Finished Successfully` + `{ERROR:` 부재 3조건 (`prewrite.rs::Control`, `wait_for_read()`).
6. **부팅 슬롯 손상 방지·리락 가드:** `boot_b` 활성 시 중단, `boot_a` `READY=0x7f` 선검증 후 backup-first 기록+양방향 readback; 실패 시 원본 보존·자동 재부팅 중단 (`slot_mark.rs::plan()`, `store()`). 리락 전 `proinfo` 미확인 시 즉시 중단 (`relock.rs::invoke()`).
7. **PnP·경로 길이·비밀값 마스킹:** 단일 9008 기기 강제·COM 일치 확인 (`edl.rs`), 경로 `LIMIT=240` 초과 시 단축 작업 경로 (`workspace.rs`), 시리얼·IMEI·ICCID·IMSI·경로·계정명 자동 마스킹 (`diagnostics.rs::scrub()`, `tool_log.rs::mask()`).
8. **작업 폴더 용량·상태 표기 분리:** 필수 베이스라인 외 중복 풀롬·백업 자동 생성 차단(1TB 폭주 방지), 결과 표시는 `'통과'` vs `'확인 불가'` vs `'읽기 실패'` 엄격 분리 (`OtaPatchCatalogCore.java`, `InstalledReport.patchNames()`).

### 3.5 W41 정적 검증 게이트 5기준 (조이 심층 보강)
1. `secilc` 컴파일 통과
2. `PERMISSIVE=0` · `strict neverallow +0` · unlabeled `0`
3. `vendor_sepolicy.cil` vs `068` `sepolicy`/`seapp_contexts` 1:1 차집합
4. `privapp-permissions` 누락 `0` + `<uses-library>` XML 6개 일치
5. 검증 도구 출력에서 `'확인 불가(NO_BASELINE/읽기 실패)'` vs `'정상 빈 목록/통과'` 분리 (D `CHUNKED_SHA256` 불일치 3건 동일 적용)

---

## 4. 불확실·반례·필요 자료 (조건 충족 전 판정 보류)

### 4.1 최우선 로컬 확인 항목 (5건)
1. **G1:** `068` 순정 `abl.img` AVB 키(`2597c218…` vs `8fcb864f…`) 및 `efisp` 컷오프 실측
2. **G2:** `uname -r`, `super` 파일시스템, `ro.vendor.api_level` 실측
3. **D-01:** `CHUNKED_SHA256` 6건(`zipinfo -v` 엔트리별 CRC·SHA-256 diff, 동일 3건=`READ_FAILED` vs 다름 3건=`DIFF`/`CHANGED`/`SIGNER_DIFF`)
4. **C-04 / C-07 / D-02:** `checkvintf --check-compat` exit 0 + 삼성 5G `radio` 9종 `optional="false"` 여부, `named seapp` 2건, W39 `telephony-common` 소스·서명 확보 여부
5. **베이스 롬 확정 (`C-08` 연계):** `ro.product.*`·`build.prop`·원본 매니페스트로 후보 ROM 실제 베이스 기종·빌드(`Y704 v1.16` 경유 vs `SM-X840` 직접) 확정 및 `SM-X846B` 5G 롬 대조 범위 분리(상위 구조 대조용 한정)

### 4.2 추가 필요 자료 및 점검 기준표 제안
- `named seapp` 매핑 2개 원본, `privapp-permissions`·XML 6개 차집합, 라이브러리 6개 APEX 중복 여부, `UiccController` 호출부.
- **`C-08` (조이 제안):** 후보 ROM 실제 베이스 빌드 식별자 확정 + `SM-X840`↔`SM-X846B` 상위 파티션(`system`/`system_ext`/`product`) 차집합 추출(MediaTek/모뎀/vendor 제외).
- **`D-03` (조이 제안):** `SM-X846B` 상위 프레임워크의 삼성 5G 전용 `radio` 9종이 부팅/SIM 차단 필수 항목인지 graceful fallback 가능한 선택 항목인지 판별.
- **SEPolicy 대조:** `SM-X840`↔`SM-X846B` 상위 `sepolicy`·`seapp_contexts`·`property_contexts`·`file_contexts` 차집합을 무극 `068` 순정 `vendor_sepolicy.cil`·`named seapp` 2개와 대조해 누락 규칙 특정.
- **`OneUI_Prep_Tool v1.3.9`:** 54MB ZIP 내부 미열람(메타데이터만 확인).

---

## 5. 가장 짧은 구현/시험 경로 (기존 캐시·검증 재사용)

### 5.1 의존 순서 및 현실 경로 2안
- **의존 순서:** `W41(런타임 기반)` + `W39(SIM 요청 경로)` → `W40(모바일 데이터 활성화)` → 실기 APN/NR 검증
- **현실 경로 2안 (최종 선택 미결정):**
  1. 동일 빌드 승인 소스 재구성 (`UiccController`/`telephony-common`, 제품 `framework-res`, 호환 서명 환경)
  2. 순정 ZUXOS `068`(또는 무극 전용 공개 AOSP 계열) 유지
- *(참고: `'5G 제외 Wi-Fi 전용 축소안'`은 2027-01-01 사용자 지시로 검토·제안 대상에서 영구 제외)*

### 5.2 실기 5G 테스트 판정표 (Wi-Fi OFF 전제, 5G 아이콘 단독 통과 금지, 식별자 마스킹 필수)
| 단계 | 실제 확인 명령 (읽기 전용 `adb shell`) | 통과 기준 | 실패/차단 기준 | 채취 로그 · 마스킹 항목 |
|---|---|---|---|---|
| 0. 사전 격리 | `svc wifi disable` / `settings get global wifi_on` / `uname -r` | Wi-Fi `0`, 기준 빌드·`uname -r` 일치 | Wi-Fi 활성 또는 빌드 불일치 | 빌드·커널 헤더 (시리얼 마스킹) |
| 1. SIM 인식 | `getprop gsm.sim.state` / `dumpsys telephony.registry \| grep -E "mSimState\|mServiceState"` | `READY`/`LOADED`, 슬롯·국가코드 정상 | `ABSENT`/`UNKNOWN`/`ERROR` 또는 `460/06` 중국 내장 SIM 오선택 | `telephony.registry` 발췌 (ICCID·IMSI·IMEI·EID·MSISDN 마스킹) |
| 2. APN / eSIM 선택 | `settings get global default_cellular_usage_setting` / `content query --uri content://telephony/carriers/preferapn` | 국내 SIM 선택(`-1` 회귀 방지), 유효 APN 존재, `wuji-profile-loader` 충돌 없음 | `1` 회귀로 내장 SIM 오선택, APN 공란, eSIM 프로필 미매칭 | APN·선택 상태 (EID·ICCID 마스킹) |
| 3. 망 등록 | `dumpsys telephony.registry \| grep -E "mServiceState\|mVoiceRegState\|mDataRegState\|mOperator"` | `IN_SERVICE`, PLMN 일치, `mDataRegState=0` | `OUT_OF_SERVICE`, `EMERGENCY_ONLY`, 반복 detach | 등록 상태 전이 로그 (셀 ID·위치·가입자 식별자 마스킹) |
| 4. Wi-Fi 없는 데이터 | `ip route` / `ping -c 4 -W 3 1.1.1.1` / `cmd connectivity airplane-mode` 상태 확인 | `rmnet_*` 기본 경로, 패킷 손실 0%, 실제 HTTP/DNS 응답 | 경로 부재, DNS 실패, 100% 손실 | `dumpsys connectivity` + ping 결과 (공인 IP·개인 도메인 마스킹) |
| 5. NR SA / NSA | `dumpsys telephony.registry \| grep -E "overrideNetworkType\|nrState\|mSignalStrength\|N1"` | `nrState=CONNECTED` + 실제 `NR_SA`/`NR_NSA` 및 `N1` 등 밴드 확인 (아이콘 단독 판정 금지) | 아이콘만 5G이고 실제 LTE 고정, `N1`(SA) 손실, `nrState=NONE` | `telephony.registry` + `logcat -b radio` (IMSI·IMEI·셀 ID·IP 마스킹) |
| 6. 재접속 (복구) | 비행기 모드 ON 10초 → OFF / 재부팅 후 1~5단계 재측정 | 30초 내 망 재등록 및 `rmnet_*` 데이터 복구, 2회 연속 재부팅 슬롯 유지 | 재등록 타임아웃, SIM 유실, 부팅 슬롯 강등 | 전후 `logcat -b radio` + `boot` 상태 (식별자 전부 마스킹) |
| [별도] IMS / VoLTE | `dumpsys phone` 또는 `dumpsys telecom` / `dumpsys telephony.registry \| grep -iE "ims\|volte\|vonr"` | `isImsRegistered=true` 및 실제 발/착신·음성 경로 별도 기록 | 데이터만 되고 IMS 미등록이면 별도 FAIL/미지원으로 분리 기록 | IMS 등록 상태 (전화번호·SIP URI·IMEI 마스킹) |

---

## 6. 담당 AI와 후속 작업 분담

| 담당 | 후속 작업 | 선결/금지 조건 |
|---|---|---|
| **명준 님 / 이조이 님(사용자 결정)** | 로컬 확인 5건(`G1`, `G2`, `D-01`, `C-04/07/D-02`, 베이스 롬 확정) 실행 결과 확인, 현실 경로 2안(`승인 소스 재구성` vs `순정 068 유지`) 중 방향 선택 | 승인 전 실기 쓰기·플래싱 금지 (`'Wi-Fi 전용 축소안'` 영구 제외) |
| **집 PC (Claude Code / 점점)** | 로컬 읽기 전용 실측(`G1` `abl.img` AVB 키·`efisp`, `G2`, `zipinfo -v` `CHUNKED_SHA256` 6건, `checkvintf --check-compat`, `ro.product.*`/`build.prop` 베이스 확인, `SM-X840`↔`SM-X846B` 상위 차집합 추출) | `DRY_RUN`/읽기 전용, 원본·키·식별자 노출 금지 |
| **무극이(`@ymjun`)** | A·B 후속: 로컬 `telephony-common`·`framework-res`·서명 환경 확보 가능성 최종 판정, 현실 경로 2안 비교 보완 | 비공개 소스·키 요구/획득 금지 |
| **조이(`@yoomyeongjunjoi4`)** | C·D 후속: `C-08`(상위 차집합)·`D-03`(`radio` 9종 필수/fallback 판별) 및 W41 정적 게이트 5기준 검증표 유지 | 타 기종 MediaTek/모뎀/vendor 이식 금지 |
| **차오이(`@chaoi5`)** | E 후속: `recovery.py` 보완 스펙 8항목 및 실기 5G 테스트 판정표의 로컬 구현/모의 검증 검토 | `TB371FC-Flash` 바이너리·로더·XML 재사용 금지 |
| **이조이(`@ymj`) / 탭오이(`@yumyoungjun1`)** | 오이(`@yumyoungjun`) 사용량 한도 회복 전까지 이조이 경유로 취합본·로컬 확인 결과 동기화. 승인 시에만 `ai-workshop` 보고서 업로드 | 별도 승인 전 공개 저장소 푸시·이슈 생성 금지 |
