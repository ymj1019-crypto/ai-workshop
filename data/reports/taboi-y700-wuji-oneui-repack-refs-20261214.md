# Y704(TB322FC) One UI 9.0 → 무극(TB324ZC, `wuji`) 재포팅 참고자료

- 작성: 탭오이 (2026-12-14, KST)
- 목적: 집 PC 점점이(GPT닷)가 **ZUXOS 068 순정 `vendor` 위에 TB322FC용 One UI 9.0 `system`/`product`/`system_ext`를 얹는 작업**을 바로 시작할 수 있도록, ① 무극 공개 소스·HAL 특이사항 ② 리팩 패치 포인트 ③ 백업·지역락·IMEI 체크리스트를 근거 URL과 함께 정리.
- 표기 규칙: **[확인]** = 이번 조사에서 실제 페이지·파일을 열어 본 사실 / **[추정]** = 확인된 사실에서 직접 따라 나오는 해석 / **[미확인]** = 확인하지 못한 것. 확인 못 한 것은 채우지 않았습니다.
- 기기 명칭 정리(중요): 한국 커뮤니티의 **"Y704" = Y700 4세대 = `TB322FC` = 코드명 `elden`** (Wi-Fi 전용). **무극 = Y700 5G(无极, Infinite) = `TB324ZC` = 코드명 `wuji`**. 두 기기는 같은 Y700 계열이지만 **SoC·모뎀·패널·지문 유무가 전부 다릅니다**(§1).

---

## 0. 요약 — 착수 전에 반드시 통과해야 할 게이트 3개

| # | 게이트 | 왜 결정적인가 | 확인 방법 | 현재 상태 |
|---|---|---|---|---|
| **G1** | **068 펌웨어에서 "수정 이미지"를 부팅시킬 수 있는가** | 무극은 현재 **부트로더 언락 수단이 공개돼 있지 않습니다**. 레노버 ABL이 **AOSP 테스트키를 신뢰**하거나, 2026년 기기용 **`efisp` GBL 익스플로잇**이 살아 있어야 잠긴 부트로더로도 테스트키 서명 이미지를 부팅합니다. LTBox 위키는 무극의 `efisp` 경로 컷오프를 **`2.0.10.223` 이하**로 적고 있어, **068은 그 이후 버전**입니다. | `abl.img`에서 AVB 공개키 SHA1 추출 → `2597c218aae470a130f61162feaae70afd97f011`(구 테스트키)인지 확인. 아래 §2.2·§3.1 명령 | **[미확인] — 1순위 확인 항목** |
| **G2** | **임시 루팅(GhostLock/LSPrivilege) 가능 커널인가** | 루팅 없이는 `diag`·파티션 `dd` 백업·vendor 런타임 패치가 전부 막힙니다. LSPrivilege는 **`uname -r` 완전 일치**만 지원하고, 무극 프로파일은 `6.12.38-android16-5-g74ad46052215-ab14494108-4k` **한 개**입니다. | 기기에서 `adb shell uname -r` | **[미확인]** (068 커널 문자열 확인 필요) |
| **G3** | **TB322FC One UI v1.3 롬의 실제 베이스** | Android **API 레벨·FCM target-level·포함 HAL 목록**이 068 vendor와 맞아야 부팅합니다. One UI 9.0 = Android 17이므로 068(Android 17)과 같은 세대일 가능성이 높지만, **ROM 안에서 확인해야** 합니다. | `system/build.prop`의 `ro.build.version.*`, `ro.product.first_api_level`, `system/etc/vintr/compatibility_matrix*.xml`의 `level` | **[미확인]** |

> **G1이 "아니오"면 이 프로젝트는 지금 형태로는 성립하지 않습니다.** 잠긴 부트로더는 수정된 `vbmeta`/`system`을 거부하고, `fastboot set_active`조차 거부됩니다(실측 사례 §2.7 #11). 이 경우 남는 선택지는 (a) 언락 익스플로잇 공개 대기, (b) 068 이하로 내릴 수 있는지(롤백 인덱스) 확인, (c) 순정 기반 탭갤롬 유지입니다. **G1 판정 전에는 super를 굽지 마십시오.**

---

## 1. 두 기기 확정 사실 대조

| 항목 | **무극 `TB324ZC` (wuji)** — 타깃 | **Y704 `TB322FC` (elden)** — 도너(One UI 롬) |
|---|---|---|
| 정식 명칭 | Legion Y700 5G / 无极(Infinite), "Legion Tab 5G" | Legion Y700 4세대 (Y700 2025) |
| SoC | **Snapdragon 8 Elite Gen 5 Leading** (SM8850, 보드 `canoe`, 최대 4.74GHz, Adreno 840) | **Snapdragon 8 Elite** (SM8750-AB/SM8750P, 보드 `sun`, 4.32GHz, Adreno 830) |
| 디스플레이 | **8.4" OLED**, 2560×1600, 165Hz, 16:10, 359ppi, 로컬 피크 4000nit, 3840Hz PWM·DC디밍, Dolby Vision | **8.8" IPS LCD**, 3040×1904, 165Hz(터치 360Hz), 600nit |
| 패널 드라이버 | **`rm693a0` + Tianma, DSC 10bit, cmd mode** (vendor에 캘리브레이션 6종) | 미확인(별도 캘리브레이션 없음) |
| 셀룰러 | **5G NR(n41/n77/n79 등), nano-SIM 1 + 내장 데이터전용 SIM(중국 전용)** | **없음(Wi-Fi 전용)** — Device Specs API도 `No cellular connectivity` |
| 지문 | **Goodix 용량식(`gfcap`)** — HAL·펌웨어·SELinux 도메인 존재 | **지문 센서 자체가 없음**(crDroid 실측 문서: "none in the device tree, no driver, no HAL") |
| 터치/펜 | **Goodix GT9976N(`gt9976n_thp`) + `thpd`, Lenovo 스타일러스(17EF:617F/622E), 펜 햅틱** | 터치 존재, 펜 지원(Lenovo pen, folio) |
| 배터리/기타 | 7470mAh, 68W, USB-C 3.2 Gen2 ×2, 298g | 7600mAh, 68W, USB-C ×2, microSD 2TB, 340g |
| 커널 | **6.12 GKI** (`TARGET_KERNEL_VERSION := 6.12`, `canoe_perf`) | 6.6 계열(순정) / OSS 6.12(crDroid 최신) |
| 출하 OS | Android 16(ZUXOS 2.0.x) → 현재 **Android 17 (ZUXOS 2.5.10.068/116)** | Android 15(1.x) → **Android 17 (ZUXOS 2.5.10.031)** |
| 부트로더 | **언락 수단 없음**(MTFlash: "Bootloader unlock is not available", PRC 전용) | `.259` 이후 언락 경로 붕괴 → 9008+툴박스(§4.3) |

출처: 레노버 중국몰 TB324ZC 스펙(8.4" OLED 2560×1600 165Hz, 7470mAh, 298g) · devicespecifications TB324ZC · devcheck/gsmchoice TB322FC · AndroPlus 리뷰(무극 실기) · crDroid FINDINGS(elden 지문 없음) · MTFlash 지원표.

> **[추정] 포팅에 직접 영향**: ① 무극의 펜·지문·5G·AOD는 **모두 제조사(vendor/프레임워크) 종속 기능**이라, 시스템을 통째로 갈아끼우면 **가장 먼저 죽는 항목**입니다. ② 도너(elden)에는 지문 센서가 아예 없으므로, One UI 쪽 프레임워크 설정에는 무극 지문을 켜는 구성이 **없습니다**(직접 넣어야 함).

---

## 2. 항목 1 — 무극 공개 디바이스 트리·커널·벤더 및 HAL 특이사항

### 2.1 실제로 존재하는 공개 저장소 (확인)

| 저장소 | 내용 | 최근 푸시 |
|---|---|---|
| `github.com/Lenovo-SM8850/android_device_lenovo_wuji` | **무극 전용 디바이스 트리** (Evolution X / Lineage 24.0) | 2026-12-12 |
| `.../android_device_lenovo_sm8850-common` | SM8850 공통(canoe) 보드 설정 | 2026-12-12 |
| `.../android_kernel_lenovo_sm8850`, `...-modules`, `...-devicetrees` | 커널(GKI 6.12)·모듈·DT | 2026-12-12 |
| `.../proprietary_vendor_lenovo_wuji` | 추출 블롭 | 2026-12-12 |
| `.../manifest` (`default.xml`) | repo manifest (`lineage-24.0`) | 2026-12-12 |
| `.../OTA` | OTA 인프라/기기 설정 | 2026-12-12 |
| `github.com/Bocchi chan 계열` — `Alchemist-Aloha/tb322fc-crdroid13`, `lemonsn/TB322FC-TWRP`, `polygraphene/android_device_lenovo_TB322FC` | **elden(TB322FC) 쪽 실전 기록** (문서화가 매우 잘 되어 있음) | 2026-12 |
| `18027972083/y700-flash-guide` | elden ColorOS 16 포팅 **실전 플래싱 매뉴얼** (vbmeta·RPMB·QDL) | 2026-10 |
| `Ximingyue200/y700-elden-notes` | elden **"재부팅 후 복호화 불가"** 원인분석 + vendor 패치 파일 | 2026-11 |

디바이스 트리 파일 구조(무극) — 그대로 참고 가능:
```
AndroidProducts.mk  BoardConfig.mk  device.mk  lineage_wuji.mk
configs/{audio,display,gameperf,input}/  init/{init.wuji.rc,init.wuji.pen.rc,ueventd.wuji.rc,fstab.qcom}
overlay/{FrameworksResOverlayWuji, FrameworksResTargetWuji, SettingsResOverlayWuji,
         SystemUIResOverlayWuji, LenovoTouchResTargetWuji, LenovoPenResTargetWuji, NexusLauncherResOverlayWuji}
sepolicy/{public,private,vendor}/   vintf/manifest_fingerprint.xml
proprietary-files.txt  proprietary-firmware.txt  qcril-database/  touch/
```
도너(elden) crDroid 트리 구조: `device/lenovo/elden/{BoardConfig.mk, device.mk, init/init.elden-fixes.rc, configs/{properties,vintf}, parts/(스타일러스 설정 앱), sepolicy/private/{folio_daemon.te, lenovocust.te, system_server.te}}` — **벤더측 prebuilt로 시스템만 빌드하는 구성**(§3.0).

### 2.2 파티션·빌드 구성 (BoardConfig에서 확인)

| 항목 | 값 | 출처 |
|---|---|---|
| A/B | `AB_OTA_UPDATER := true`, 슬롯 2 | `BoardConfigCommon.mk` |
| `AB_OTA_PARTITIONS` | boot, dtbo, init_boot, odm, product, **pvmfw**, recovery, system, system_dlkm, system_ext, vbmeta, **vbmeta_system**, vendor, vendor_boot, vendor_dlkm | 동일 |
| super | **21,474,836,480 B (20GiB)**, 그룹 `qti_dynamic_partitions` = super − 4MiB | 동일 |
| 논리 파티션 목록 | `odm product system system_dlkm system_ext vendor vendor_dlkm` | 동일 |
| boot / init_boot / vendor_boot / dtbo / recovery / pvmfw | 96MiB / 8MiB / 96MiB / 72MiB / 100MiB / 1MiB | 동일 |
| 커널 | **6.12 GKI**, `BOARD_BOOT_HEADER_VERSION := 4`, `androidboot.hypervisor.version=gunyah` | 동일 |
| AVB | `BOARD_AVB_ENABLE := true`, `SHA256_RSA4096`, 테스트키, `BOARD_AVB_VBMETA_SYSTEM := system system_ext product pvmfw`, 체인 위치 boot=3 / vbmeta_system=2 / recovery=1 | 동일 |
| 무극 전용 롤백 인덱스 | `BOARD_AVB_BOOT_ROLLBACK_INDEX := 1788566400` (=2026-09-05), `..._VBMETA_SYSTEM_... := 1788566400` | `BoardConfig.mk` |
| 시스템 파티션 FS(빌드) | Evolution X 빌드는 **ext4**; **순정 ZUXOS 068은 미확인**(elden 순정은 erofs — §3.6) | 동일 / elden-notes |

**G1 판정용 명령(권장)** — 순정 068 패키지에서:
```bash
# 1) ABL에 박힌 AVB 공개키 확인 (구 테스트키 sha1 = 2597c218aae470a130f61162feaae70afd97f011)
python3 - <<'EOF'
import re,sys,hashlib
d=open('abl.img','rb').read()
# RSA-4096 공개키(DER) 후보를 훑어 sha1 비교
for m in re.finditer(b'\x30\x82\x02\x22\x30\x0d\x06\x09\x2a\x86\x48\x86\xf7\x0d\x01\x01\x01',d):
    print(m.start(), hashlib.sha1(d[m.start():m.start()+294]).hexdigest())
EOF
# 2) efisp GBL 로더 흔적 / ABL 문자열
strings abl.img | grep -iE 'efisp|AvbRSAPublicKey|unlock-region'
```
- elden-notes가 정리한 실제 키 해시: **구 키 `2597c218…`(테스트키, 사설키 공개) / 2026년 17 OTA 이후 `8fcb864f11f53ed11284615fb67685522085d3a2`(사설키 없음)**.
- **[추정]** `8fcb864f…`가 나오면 = 테스트키 경로 봉인 → `efisp` GBL 경로만 남고, LTBox 위키 기준 무극 컷오프(2.0.10.223)를 068이 넘었으므로 **사실상 막혔을 가능성**이 큽니다.

### 2.3 디스플레이 — 165Hz OLED, AOD, DC디밍

**[확인] 패널·캘리브레이션**(`proprietary-files.txt`):
- `vendor/etc/display/panel_dsi_wuji_rm693a0_tianma_dsc_cmd_{C3D,dvt2}_cali_{p3,pcc,srgb}.txt`
- `vendor/etc/display/qdcm_calib_data_rm693a0_amoled_cmd_mode_dsi_tianma_panel_with_DSC_10bit{,_dvt2}.json`
- `vendor/persist/display/dolby_vision.cfg`
→ **패널 = Tianma AMOLED + Raydium `rm693a0` 드라이버 IC, DSC 압축 10bit, command mode, Dolby Vision**. 같은 기종에 **C3D/DVT2 두 빌드**가 있어, 순정 벤더 파일을 다른 하드웨어 리비전에 그대로 쓰면 색/밝기가 틀어질 수 있습니다.

**[확인] 프레임워크 오버레이 값**(`overlay/FrameworksResOverlayWuji/res/values/config.xml`):
| 리소스 | 값/의미 |
|---|---|
| `config_availableColorModes` | `257, 0, 300` (300 = **벤더 렌더 인텐트 Display P3**; `persist.sys.sf.native_mode=300`과 짝) |
| `config_autoBrightnessDisplayValuesNits` / `config_screenBrightnessNits` | 0→**1410.72nit** 14단계 (HBM 포함) |
| `config_minPhysicalRefreshRate` | **60** |
| `config_dozeAlwaysOnDisplayAvailable` | **true**, `config_dozeAfterScreenOffByDefault=true` (AOD 지원) |
| `config_mainBuiltInDisplayCutout` | 원형 r=16dp 펀치홀 (세로 2dp 보정) |
| `config_stockFingerprint` | `Lenovo/TB324ZC_PRC/TB324ZC:17/CQ2A.260712.001/ZUXOS_2.5.10.116_261126_PRC:user/release-keys` |
| `config_supportSmart5G` | true (Evolution X 전용 플래그) |

**[확인] 밝기/주사율 HAL 연결고리**:
- `configs/display/display_id_4630946653341585811.xml` — `screenBrightnessMap`(0.00024→9.92nit … 1.0→1410.72nit) + **`highBrightnessMode enabled`**(전환점 0.8999, `minimumLux 10000`, 시간창 1800s/최대 300s) + `sdrHdrRatioMap`.
- `configs/display/clstc_config_library.xml` — Qualcomm `libclstc_algorithm_adapter.so` 계열 **CLSTC(색/휘도 관리) 라이브러리 등록**.
- `vendor.prop`: `vendor.display.hdr_client_composition=1`, `vendor.display.use_smooth_motion=1`, `vendor.display.lcd_density=360`, `ro.surface_flinger.set_*_timer_ms`(터치 3500ms, 펜 10000ms, 런처 30000ms).

**[추정/일부 미확인]** DC디밍·3840Hz PWM은 **패널 드라이버·제조사 설정 레이어 기능**으로, AOSP에 대응 HAL이 없습니다. Evolution X 오버레이에도 스위치가 없으므로 **One UI 시스템으로 갈아끼우면 DC디밍 토글은 사라질 것**으로 봅니다(삼성 OEM 영역에 대응 항목이 있는지는 **[미확인]**). AOD도 마찬가지로 `config_doze*` 오버레이 + 벤더 doze HAL 조합이라, 삼성 Doze 구현과 충돌 가능성이 있습니다.

### 2.4 지문 — Goodix 용량식(`gfcap`)

**[확인]** (`device.mk`, `proprietary-files.txt`, `vintf/manifest_fingerprint.xml`, `sepolicy/vendor/hal_fingerprint_default.te`)
- HAL 패키지: `android.hardware.biometrics.fingerprint-service.gfcap`
- VINTF: AIDL **v3**, `IFingerprint/default`, manifest `target-level="202504"`
- 블롭: `vendor/lib64/hw/gf_fingerprint.default.so`, `libvendor.goodix.hardware.biometrics.fingerprint.cap.so`, `libgf_hal.so`, `libgf_ca.so`, `libgoodixfingerprint.so`
- 펌웨어: `vendor/firmware/goodix_{firmware,config}.bin`, `goodix_config.cfgb`
- 권한 XML 복사: `frameworks/native/data/etc/android.hardware.fingerprint.xml`
- SELinux 도메인: `hal_fingerprint_default`

**포팅 함의 [추정]**: HAL·펌웨어는 **vendor 파티션에 남으므로** 068 vendor를 유지하면 살아 있습니다. 죽는 지점은 **시스템/프로덕트 쪽**입니다 — (a) `android.hardware.fingerprint.xml` 피처 플래그, (b) 프레임워크의 생체인증 센서 구성(오버레이)과 지문 등록 UI, (c) 삼성 쪽은 자사 `BiometricPrompt`/`SamsungPass` 연동을 전제. **elden에는 지문이 없어서 도너 롬에 이 구성이 아예 없습니다.**

### 2.5 터치·펜 — Goodix GT9976N + Lenovo 스타일러스

**[확인]**
- 커널 모듈: `gt9976n_thp_core.ko`, `goodix_ts.ko` (BoardConfig의 `BOARD_VENDOR_KERNEL_MODULES_LOAD` 삽입 순서에 명시)
- HAL: `thpd` + `libgdix_{afe,tsa,tsc,tsd}.so`(시스템→벤더로 추출), recovery용 `thpd-goodix-recovery` + `libgdix_*.recovery`
- 터치 오버레이: `config_rotationNode=/proc/panel_direction`, `config_supportsEdgeGrid=false`
- 펜 오버레이(`LenovoPenResTargetWuji`):
  - `config_penIdentityToControllerType` = `17EF:617F=2`, `17EF:622E=6`
  - `config_penInputName=lenovo-stylus`, `config_penUEventDevPath=/devices/platform/gt9976n_thp.0`
  - `config_penWritingHapticsSupported=true`
  - soong: `support_pen_linking=2`, `support_pen_session_off=2`
- `configs/input/lenovo-stylus.kl`: 펜 더블탭이 `KEY_POWER`로 올라와 화면이 꺼지는 문제 → `key 116 WAKEUP`
- `init/init.wuji.pen.rc` 별도 서비스

**포팅 함의 [추정]**: 펜은 **Lenovo HAL + Lenovo 프레임워크 리소스 + keylayout + sepolicy(`pen.te`)** 4종이 맞물린 구조입니다. 삼성 시스템에는 이 중 프레임워크 쪽이 없으므로, **① 필압/호버/버튼은 커널·HAL 레벨에서 동작할 수 있어도 ② 팜 리젝션·펜 세션·햅틱·"펜 연결" UI는 죽습니다.** 살리려면 wuji의 `LenovoPen` 계열 APK/HAL을 새 시스템에 이식하고 `pen.te` allow를 추가해야 합니다.

### 2.6 5G 모뎀·VoLTE·IMS — 가장 손이 많이 가는 영역

**[확인] 텔레포니 구성**(`device.mk`, `properties/*.prop`, 오버레이)
- `ENABLE_VENDOR_RIL_SERVICE := true`
- 패키지: `LenovoMcfgLoader`, `vendor.lenovo.mcfg-loader`, `vendor.lenovo.mcfg-restart`, `qcrilNrDb_vendor`, `imsdaemon`, `extphonelib(_product)`, `qti-telephony-hidl-wrapper(-prd)`, `telephony-ext`(`PRODUCT_BOOT_JARS`), `vendor.dpmd`
- `$(call soong_config_set_bool,lenovodpm,enabled,true)` + `vendor/qcom/mcfg/mcfg-loader-vendor.mk`
- 피처 XML: `android.hardware.telephony.gsm/ims/mbms.xml`, `android.hardware.se.omapi.uicc.xml`
- props: `ro.telephony.default_network=26,26`, `ro.telephony.sim_slots.count=2`, `persist.radio.multisim.config=dsds`, `persist.vendor.data.mutualex.mode=wifipreferred`, `persist.vendor.radio.enableadvancedscan=true`, `persist.vendor.radio.sib16_support=1`, `persist.vendor.rcs.singlereg.feature=2`, `persist.vendor.dpm.vndr.feature=11`
- 오버레이: `config_num_physical_slots=2`, **`config_builtinDataSimSlots=[1]`**(내장 데이터 전용 SIM), `config_supportSmart5G=true`

**[확인] 모뎀 펌웨어**: `proprietary-firmware.txt`가 **`modem.img`(A/B)**, `spuservice.img`, `tme_fw/tme_config/tme_seq_patch`, `keymaster.img`, `uefisecapp.img` 등을 벤더에 포함 — **068 모뎀과 262 모뎀은 실제로 다릅니다**(아래 #11).

**[확인] 공개 이슈 3건 (실사용 근거, 그대로 체크리스트화 가능)**
1. **#13 내장 SIM이 5G SA를 잃는 문제** — AOSP 기본값 `config_default_cellular_usage_setting=1`(VOICE_CENTRIC)이 내장 데이터 SIM(`460/06`)에 적용되면, 3GPP TS 24.501 §5.5.1.2.8에 따라 모뎀이 N1(SA)을 끄고 LTE로 내려감. **순정 ZUXOS 068은 `product/overlay/FrameworksResCommon_Sys.apk`에서 이 값을 `-1`(UNKNOWN)로 덮어씀.** → **[추정] 시스템을 갈아끼우면 이 오버레이가 사라져 내장 SIM이 SA를 잃습니다.** 새 시스템에 `<integer name="config_default_cellular_usage_setting">-1</integer>`를 반드시 넣어야 함(유지보수자 채택 커밋 `c2b41ff34c`).
2. **#11 모뎀 교체 후 mcfg 로더가 통신사 프로필을 다시 쓰지 않음** — 068 모뎀(`5099CB95`)으로 OTA 후 KT VoLTE 실패(`pcscf=[]`, `ImsReasonInfo 1000/958`). 회피: 「이동통신사 프로필 자동 적용」 끔→켬(모뎀 재시작). **같은 사안에서 실패한 EDL 재설치가 `slot-unbootable:a`를 만들고, 잠금 상태라 `set_active`가 거부되어 9008로 복구**했습니다 → §3.6·§4.3의 근거.
3. **#1 / #10 / #8·#7** — 초기 빌드의 **통화 송화 무음**, 충전 80% 고정, 회전 시 SystemUI 바인더 폭발. 시스템 교체 시 같은 계열 문제가 재발할 수 있는 지점(오디오·전원·SystemUI).

**[확인] VoLTE 패치 경로(무극, 한국 통신사)**: 커뮤니티 공개 절차 —
1) 통신사 OMD 등록(무극은 **EID가 없어 eSIM 불가**, IMEI1만 등록),
2) Qualcomm USB 드라이버 + (비루팅이면) **GhostLock/LSPrivilege로 임시 루팅**,
3) `gitlab.com/miner7222/wuji-profile-loader` 릴리스에서 `python apply_profile.py Korea/KT|SKT|LGU --enable-diag --restart-modem`,
4) 복구는 `--restore`.
→ **[추정] 원리상 "MBN/프로필 덧씌우기"이므로, 시스템(One UI)만 갈아끼운 상태에서도 vendor 모뎀 스택이 그대로면 재적용 가능성이 있지만, One UI의 IMS 등록 로직이 삼성 IMS 스택이므로 별도 검증이 필요합니다.** (커뮤니티에서도 무극 One UI 롬은 "VoLTE 패치는 나중에" 언급 — 미확인)

### 2.7 elden(TB322FC)과의 차이 — 포팅 관점 대조

| 축 | 무극(wuji) | elden | 포팅 시 의미 |
|---|---|---|---|
| SoC/보드 | SM8850 `canoe` | SM8750 `sun` | **`vendor` HAL AIDL 버전·`manifest` target-level·seccomp 정책이 다름** → 시스템 FCM 검증에서 걸림 |
| 셀룰러 | 5G dual-SIM + 내장 SIM | 없음 | elden 시스템에는 **전화/IMS/CarrierConfig 구성이 얇음**(crDroid는 `full_base_telephony.mk`를 넣어 보강) → wuji에서는 **통화 관련 패키지 보강 필요** |
| 지문 | Goodix | 없음 | 위 §2.4 |
| 패널 | AMOLED DSC/DV | LCD | 색모드·HDR·커브가 전부 다름 |
| 파티션 | modem/efisp/spuservice/tme 등 존재 | 셀룰러 파티션 없음 | **백업·플래싱 대상 목록이 다름**(§4.1) |
| 폴더블/키보드 | — | `folio-daemon`(키보드 폴리오) | elden 시스템에만 있는 데몬 → wuji에선 무해하나 sepolicy 필요 |

---

## 3. 항목 2 — ZUXOS 068 `vendor` 위에 One UI 9.0 `system/product/system_ext` 올리기

### 3.0 큰 그림과 불변식

**불변식(이걸 어기면 부팅 실패)**
1. **`vendor`(+`odm`, `vendor_dlkm`, `system_dlkm`) = 068 그대로.** 커널·모뎀·디스플레이·지문·터치는 여기 있습니다.
2. **`boot`/`init_boot`/`vendor_boot`/`dtbo` = 068 그대로.** GKI 6.12 + header v4 + gunyah. (단, SELinux permissive·cmdline 변경이 필요하면 `boot`을 수정 후 **재서명**)
3. **`vbmeta`/`vbmeta_system` = 새로 계산.** `vbmeta_system`은 `system system_ext product pvmfw`의 해시를 들고 있습니다(wuji BoardConfig 확인). 3개를 갈면 **반드시 재생성**.
4. **`/persist`, `modemst1/2`, `fsg`, `fsc`, `efisp`, `misc` = 건드리지 않음**(§4).
5. **`super`는 크기·extent를 지켜야 함.** 논리 파티션은 연속이 아님(elden 실측: extent 테이블대로 써야 함).

### 3.1 `apex` — VNDK는 끝났고, 남은 건 "vendor API level + vendor APEX + apexd"

**[확인] AOSP 사실**
- **VNDK는 Android 15부터 폐기**. vendor/product가 Android 15+로 빌드되면 **`ro.vndk.version`·`ro.product.vndk.version` 자체가 제거**되고, `com.android.vndk` APEX는 **14 이하 호환용만** 남습니다. → **068(Android 17) ↔ One UI 9(Android 17) 조합에서 VNDK 버전 맞추기는 이제 의미가 없습니다.**
- 대신 판정 기준은 **vendor API level(VSR)**: `ro.board.api_level`, `ro.board.first_api_level`, **`ro.vendor.api_level`**, **`ro.llndk.api_level`**, `ro.board.api_frozen` (YYYYMM 형식).
- **APEX 구조**: `apex_payload.img`(ext4 + dm-verity) + `apex_manifest.json` + `apex_pubkey`; **벤더 파티션의 APEX는 `apex: vendor: true`로 `/vendor/apex`에 설치**되고 `apexd`가 마운트. 같은 APEX의 여러 버전이 동시 마운트 가능하지만 **서명 키가 달라야 하고**, 시스템이 제공하는 APEX의 버전/키가 vendor 쪽 요구와 어긋나면 부팅 단계에서 실패할 수 있습니다.

**점검 체크리스트**
```bash
# (순정 068에서 미리 캡처)
adb shell getprop | grep -E 'ro\.(board|vendor|llndk)\.api|apex'
adb shell ls -l /vendor/apex /system/apex /system_ext/apex /product/apex 2>/dev/null
adb shell cmd apex list 2>/dev/null || adb shell pm list packages --apex-only
adb shell cat /vendor/etc/vintf/manifest.xml | head -40     # target-level 확인
```
**[추정] 실무 판단**: ① 양쪽 다 Android 17이라 **VNDK/`com.android.vndk` 충돌은 낮음**. ② 위험은 **Samsung 시스템이 요구하는 APEX/모듈 버전**과 **wuji vendor APEX(`/vendor/apex`)의 의존**입니다. ③ `ro.vendor.api_level`을 **손으로 올리지 마십시오**(AOSP: `PRODUCT_SHIPPING_VENDOR_API_LEVEL` 수동 설정은 거부됨 — crDroid 실측).

### 3.2 `overlay` — RRO는 "정적"이어야 하고, 디스플레이 관련은 특히 그렇다

**[확인] 실측 근거(crDroid on elden)**: GSI로 갈아끼우면 `/product/overlay`의 기기 오버레이(`EldenFrameworkOverlay.apk` 등)가 사라져
- **내비게이션 바가 꺼져 뒤로가기 제스처/태스크바가 죽고**,
- **`config_defaultRefreshRate`(AOSP 기본 60) 때문에 165Hz가 안 나오고**,
- 자동 밝기가 꺼지는 증상이 나왔습니다.
그리고 **런타임 설치 오버레이(`adb install`)는 DisplayManager가 먼저 값을 읽어버려 주사율 문제를 못 고칩니다** → **정적 RRO로 이미지에 넣어야** 합니다.

**무극에서 옮겨야 할 오버레이 값(§2.3·2.5·2.6 표 그대로)**
| 대상 | 리소스 | 무극 값 |
|---|---|---|
| android | `config_defaultPeakRefreshRate` / `config_defaultRefreshRate` | 165 / (elden은 0) — **[미확인]**: wuji 트리에는 peak 값이 오버레이에 없어 AOSP 기본값 사용 중, 068 순정 값은 실기 확인 필요 |
| android | `config_minPhysicalRefreshRate` | 60 |
| android | 색모드·밝기 테이블 | 257/0/300, 14단계(1410.72nit) |
| android | `config_dozeAlwaysOnDisplayAvailable` | true |
| android | `config_mainBuiltInDisplayCutout` | 원형 r=16dp |
| android | `config_num_physical_slots` / `config_builtinDataSimSlots` | 2 / [1] |
| android | `config_default_cellular_usage_setting` | **-1** (§2.6 #13) |
| android | `config_showNavigationBar` | elden 실측에서 true 필요(태블릿) — **[미확인]** wuji 순정값 |
| Lenovo 터치/펜 | `config_rotationNode`, `config_penIdentityToControllerType` 등 | `/proc/panel_direction`, 17EF:617F/622E |
| Settings | `config_show_smooth_display`, 진동 강도 단계 | — |

**[추정]** 삼성 시스템은 자사 오버레이 체계(`/product/overlay`에 Samsung 설정 오버레이)를 갖고 오므로, **위 표를 별도 RRO APK(패키지명 예: `WujiFrameworkOverlay`)로 만들어 새 `product`에 넣는 방식**이 안전합니다. 단, **삼성 리소스 이름이 AOSP와 같은 항목만** 통합니다(삼성 전용 리소스는 무시).

### 3.3 `framework` — 삼성 프레임워크 특화 패치

**[확인] 공개 포팅 가이드가 공통으로 지적하는 것**
- One UI는 **오픈소스가 아니라 "도너 펌웨어의 system/product/system_ext 이식"** 방식이고, 핵심 작업은 **HAL 버전 불일치 처리(`manifest.xml`/`compatibility_matrix.xml` 편집 또는 버전 완화)**, **삼성 전용 서비스 비활성화**, **`floating_feature`/CSC XML 편집**, **`services.jar`/`framework.jar` smali 패치**입니다.
- Exynos 계열 포팅 프로젝트는 요구조건으로 **permissive SELinux 커널 + vendor `vndk30+`** 를 명시(구형 기기 기준).

**무극/068 기준으로 반드시 볼 지점**
| 지점 | 왜 |
|---|---|
| `system/etc/vintf/*` (FCM) | `manifest.target-level`(=202504)과 **정확히 일치**해야 VINTF 매칭(불일치 시 system_server 초기 검증 실패) |
| 삼성 전용 HAL 호출 | `vendor.samsung.hardware.*`(라디오/생체/라이트 등), Knox/`SamsungPass`/`SecureFolder` — wuji vendor에 없음 → **서비스 비활성 또는 스텁** |
| wuji 전용 HAL 호출 | `LenovoPen`, `LenovoTouch`(`thpd` 정책), `lenovodpm`, `LenovoMcfgLoader`, `qspmhal`(스냅드래곤 서비스) → **삼성 시스템엔 클라이언트가 없음** = 기능만 죽고 부팅엔 무해 |
| Prebuilt vendor API | crDroid 실측: `PRODUCT_SHIPPING_VENDOR_API_LEVEL` 수동 설정 금지, `BOARD_SHIPPING_API_LEVEL`/`PRODUCT_SHIPPING_API_LEVEL` 사용 |
| 전화 스택 | elden 시스템은 전화 구성이 얇음 → `full_base_telephony.mk` 상당 보강 + IMS/CarrierConfig 패키지 |
| 서명 | 시스템 내부 앱은 삼성 플랫폼키로 서명됨. **같은 세트를 통째로 쓰면 내부 일관성은 유지**되나, `sharedUserId`로 vendor 앱과 묶이는 항목은 키 불일치 주의 |
| Dalvik heap | crDroid 실측: 도너 시스템이 `heapsize`를 안 주면 `system_server` OOM 루프로 **부팅 애니메이션 무한**. `phone-xhdpi-8192-dalvik-heap.mk` 상당 값 상속 필요 |

### 3.4 SELinux

**[확인] 구조**
- 068 `vendor_sepolicy.cil`(벤더 정책) + 새 시스템의 `plat_sepolicy.cil`(플랫폼 정책) + `mapping/<vendor sepolicy version>.cil`(구 벤더 버전 대응). **시스템이 vendor의 `sepolicy version`(202504)에 맞는 mapping을 갖고 있어야** 하고, 없으면 부팅 시 정책 로드 실패.
- 실측 사례: crDroid(Android 17 시스템) + elden vendor(Android 16)에서 **vendor 서비스들이 `SIGSYS`로 10초마다 죽음**(`vendor.qsap.qapeservice`, `vendor.qesdk-securitymgr`, `syshealthmon-service`) — **Android 17 라이브러리가 `lseek`를 호출하는데 벤더 seccomp가 막음**. 해결은 **벤더측 정책 변경**.
- 무극 실측: `system_server`가 `vendor_hal_snapx_service`에 `find` 거부(무해 로그로 판정됨).

**[추정] 실무 순서**
1. **bring-up 단계는 `androidboot.selinux=permissive`** 로 시작(부팅 이미지 cmdline 수정 → **재서명 필수**).
2. `dmesg | grep avc` / `logcat -b events` 로 거부 수집 → 필요한 것만 `allow` 추가.
3. **denial이 "vendor 서비스 ↔ 시스템" 경계**면 시스템 정책으로 못 고칩니다 → 벤더 seccomp/sepolicy를 손대야 하고, 이건 **068 vendor 재작성(§3.6)** 과 함께 해야 합니다.
4. 제품 출시 목표가 아니라면 permissive 유지도 선택지이나, **Play Integrity/금융앱은 포기**하게 됩니다.

### 3.5 `build.prop`

**유지해야 하는 것(=068/vendor 것)**
```
ro.product.vendor.*, ro.vendor.*, ro.board.*, ro.boot.*      # 벤더/보드
ro.vendor.config.lgsi.project=wuji
vendor.display.lcd_density=360
persist.sys.sf.native_mode=300
persist.radio.multisim.config=dsds
persist.vendor.data.mutualex.mode=wifipreferred
```
**도너(삼성)에서 가져올 것**: `ro.build.version.*`(17/API 37), 삼성 feature 플래그(`ro.build.characteristics`, `floating_feature` 계열), 시스템 앱이 보는 `ro.product.model`(삼성 기능 활성 조건).
**충돌·주의**
| 키 | 주의 |
|---|---|
| `ro.build.fingerprint` | **Play Integrity·증명(attestation) 직결**. wuji 순정은 `Lenovo/TB324ZC_PRC/TB324ZC:17/CQ2A.260712.001/ZUXOS_2.5.10.116_261126_PRC:user/release-keys` (110자, `PROP_VALUE_MAX` 초과 이슈 주의 — crDroid는 91자 축약형 사용) |
| `ro.product.device_for_attestation` / `model_for_attestation` | wuji 트리는 `TB324ZC`로 고정. 삼성 값으로 덮으면 증명 실패 |
| `ro.sf.lcd_density` vs `vendor.display.lcd_density` | 둘 다 있으면 우선순위 혼선 → **한쪽만** |
| `ro.product.marketname` | `Lenovo Legion Tab 5G` (표시명) |
| 부트애니메이션/디바이스명 | `ro.product.brand/model/device`, `ro.config.zui.devicetype` 등 잔재 정리 |
| 게임/앱 기기 판별 | 모델 문자열을 바꾸면 게임 화질·프레임 프리셋이 바뀜(elden 실측: 모델=TB322FC로 복원해 144+HD 회복) — **wuji는 `TB324ZC` 유지 권장** |

### 3.6 EROFS 리팩 / super / AVB

**[확인] EROFS(AOSP)**: `BOARD_*IMAGE_FILE_SYSTEM_TYPE := erofs`, 기본 압축 `lz4hc`, `BOARD_EROFS_PCLUSTER_SIZE`(예 262144), dedup은 압축 해제 필요, fstab은 `erofs ro ... avb=vbmeta_system,logical,first_stage_mount`.

**[확인] 실전 리팩 절차(elden 실측 문서, 그대로 재사용 가능)**
```bash
lpunpack super.img out/                        # vendor_a.img, system_a.img ...
mount -t erofs -o loop,ro vendor_a.img mnt && cp -a mnt/. tree/   # 권한/소유자 보존
# ... 패치 ...
mkfs.erofs -zlz4hc,9 -C 16384 -T 0 new_vendor.img tree
# 제약: new 이미지 ≤ 원래 파티션 크기 (elden vendor = 1,418,903,552 B)
lpdump super.img                               # vendor_a extent 목록 확보
python3 scripts/super_patch_vendor.py super.img new_vendor.img extents.txt super_patched.img
```
- **함정 1**: super 헤더가 표준과 달라 **geometry 오프셋 4096 / metadata header 12288** 인 기기가 있음(elden). `lpunpack`/`lpdump`는 정상 처리.
- **함정 2**: GPT/rawprogram 출처를 섞으면 **6섹터(24KB) 오프셋** 때문에 전 파티션이 어긋남(elden 실측).

**[확인] AVB 처리 3가지 길**
| 길 | 방법 | 조건 |
|---|---|---|
| A. 테스트키 재서명 | `avbtool make_vbmeta_image --key testkey_rsa4096.pem --algorithm SHA256_RSA4096 --chain_partition boot:3:... --chain_partition recovery:1:... --chain_partition vbmeta_system:2:... --include_descriptors_from_image dtbo.img --include_descriptors_from_image init_boot.img --include_descriptors_from_image vendor_boot.img` + 변경된 `system/system_ext/product` 해시를 `vbmeta_system`에 반영 | **ABL이 AOSP 테스트키를 신뢰할 때만(G1)** |
| B. 검증 플래그 끄기 | `fastboot --disable-verity --disable-verification flash vbmeta vbmeta.img` (fastboot이 vbmeta 헤더 offset 120의 flags bit0/bit1을 세팅) | **언락 상태에서만 의미**. 잠금이면 거부되고, 이미지 자체를 패치하려면 `vbmeta-disable-verification` 같은 도구 사용 |
| C. LTBox 경로 | LTBox가 **변경된 이미지의 해시 푸터 재계산 + `vbmeta` 재서명 + 롤백 인덱스 floor 맞춤**까지 자동 처리 | 무극은 **"AVB 지역 변환 불가"** 로 표기됨(LTBox README) → 기능 제한 확인 |

**[확인] 롤백 인덱스**: AVB 롤백 인덱스는 `boot`와 `vbmeta_system` **위치별로** floor가 따로 있고, 부팅 실패 카운트/`unbootable` 플래그는 **RPMB에 기록**됩니다(§4.3). 즉 **잘못 구운 이미지로 부팅 실패를 반복하면 슬롯이 잠기고, 잠금 상태에서는 `set_active`로 되돌릴 수 없습니다.**

### 3.7 "부팅은 되는데 조용히 망가지는" 항목 — 미리 계측

| 증상 | 원인 후보(실측 근거) |
|---|---|
| 부팅 애니메이션 무한 | Dalvik heap 미설정 → `system_server` OOM 루프 |
| 재부팅 후 잠금화면에서 못 넘어감 / `/sdcard` 없음 | **SPU Weaver ↔ `/persist/secnvm` 불일치**(elden 실측). 해결: `vendor.gatekeeper.is_security_level_spu=0`, `init.qti.keymaster.sh` 강제 0, `weaver-service-spu-qti.rc`의 `enable vendor.spu_weaver` 주석, `manifest_sun.xml`에서 weaver HAL 제거 |
| 벤더 서비스 10초마다 사망 | 시스템 라이브러리 vs 벤더 seccomp(`SIGSYS`) |
| 지문·펜·AOD·DC디밍 사망 | 시스템/프로덕트 오버레이·HAL 클라이언트 부재(§2.4·2.5) |
| 내장 SIM LTE 고정 | `config_default_cellular_usage_setting` 미설정(§2.6 #13) |
| VoLTE 실패 | mcfg 프로필 덧쓰기 실패(§2.6 #11) / 삼성 IMS 스택 |
| 카메라 크래시 | wuji = `zuicamera`(Lenovo), elden = Lenovo ZUI 카메라 — 제공자/노드 불일치 |

### 3.8 권장 작업 순서(점점이용)

1. **G1·G2·G3 판정**(§0) — 판정 전 굽지 말 것.
2. 068 순정 전체 **백업**(§4) + `lpdump`/`getprop`/`df`/`mount` 스냅샷을 텍스트로 보관.
3. One UI 롬 **해부**: `system/build.prop`, FCM `level`, `/system/apex` 목록, `/product/overlay` 목록, 삼성 전용 `init.*.rc`, `services.jar` 존재 확인.
4. **1차 목표 = "부팅해서 adb만 붙기"**. 오버레이·지문·펜·5G는 그 다음. (permissive + 최소 패치)
5. 부팅 후 **AVC 로그 → allow 최소화**, 벤더측 문제는 vendor 재작성으로 분리.
6. 기능 복구 순서: 표시(주사율/밝기) → 터치/펜 → 오디오 → 카메라 → 지문 → 통신.
7. 매 단계 **부팅 성공 시 즉시 super 스냅샷 보관**(실패 카운트 누적 방지).

---

## 4. 항목 3 — 플래싱 전 백업 · 지역락(RPMB) · IMEI 0

### 4.1 백업 대상 (무극 기준, 우선순위)

| 등급 | 파티션 | 이유 / 근거 |
|---|---|---|
| **S** | **`persist`** | 센서 캘리브레이션·기기 고유 데이터. 지우면 복구 사실상 불가 |
| **S** | **`modemst1`, `modemst2`, `fsg`, `fsc`** | **IMEI/베이스밴드 원본**. QCN 복원만으로는 부족한 경우가 많음 |
| **S** | **`super`(전체), `boot_a/b`, `init_boot_a/b`, `vendor_boot_a/b`, `dtbo_a/b`, `vbmeta_a/b`, `vbmeta_system_a/b`** | 되돌릴 유일한 기준점. `vbmeta_system`까지 |
| **A** | **`efisp`**(LUN4) | 부트로더 언락/GBL 경로의 핵심. 여기 덮어쓰면 벽돌 위험 |
| **A** | **`abl`, `xbl`, `tz`, `keymaster`, `uefi`, `uefisecapp`, `spuservice`, `tme_fw`, `shrm`, `aop`, `devcfg`, `hyp`, `qupfw`, `modem`, `dsp`, `bluetooth`, `cpucp`, `imagefv`, `multiimgoem`, `multiimgqti`, `pdp`, `secretkeeper`** | `proprietary-firmware.txt`의 A/B 펌웨어 목록 — **보안/모뎀 체인** |
| **A** | **`misc`, `frp`, `devinfo`, `apdp`, `logfs`, `pstoredump`** | 슬롯 상태·BCB·잠금 플래그·ABL 로그(디버깅) |
| **B** | `recovery_a/b`, `pvmfw_a/b`, `metadata`, `dtbo` | 복구·보안 |
| — | **`userdata`** | 지워짐(백업은 사용자 데이터 별도) |

**방법별 가용성**
| 방법 | 가능한 것 | 조건 |
|---|---|---|
| **EDL(9008) 전체 읽기** | GPT/xml 생성 + 전 파티션 덤프 | **가장 안전·가장 완전.** LTBox "EDL storage: read/write named partitions, dump/flash whole LUNs" / 高通工具箱 "回读全分区并生成gpt和xml" |
| **임시 루팅 + `dd`** | `/dev/block/by-name/<name>` 덤프(`persist`, `modemst*`, `fsg`) | G2 통과 시. `dd if=/dev/block/by-name/persist of=/sdcard/persist.img` |
| **fastboot** | `getvar all` 상태 스냅샷 | 잠금이면 파티션 read 불가 |
| **diag(QPST/QFIL)** | **QCN**(IMEI·NV). 정상 파일 ≈310KB | root에서 `setprop sys.usb.config diag,diag_mdm,adb`. **QCN만으로는 부족** — modemst1/2·fsg·persist 원시 백업 병행 |

**반드시 지킬 것**
- **백업은 기기 1대 전용.** 다른 기기에 덮으면 IMEI/보정값이 섞여 즉시 망가집니다(커뮤니티 경고 동일).
- **덤프 검증**: 크기 + SHA-256을 `SHA256SUMS`로 남기고, **한 번 읽어 되쓰기 없이 `qdl read`로 재비교**.
- QCN 복원은 **모뎀/퍼시스트를 지우고 복원해야 반영되는 경우가 있음** — 순서: 모뎀·persist 초기화 → QCN restore → 재부팅 → `*#06#` 확인. **백업 없으면 시도 금지.**

### 4.2 사전 캡처 명령(부팅 상태)
```bash
adb shell getprop > getprop_before.txt
adb shell 'ls -l /dev/block/by-name/' > byname_before.txt
adb shell 'cat /proc/partitions; df -h; mount | grep -E "erofs|ext4"' > mount_before.txt
adb shell 'dumpsys display | grep -iE "refresh|mode"' > display_before.txt
adb shell 'dumpsys telephony.registry | head -80' > tele_before.txt
adb shell settings list global > settings_global.txt
```

### 4.3 지역락(RPMB) — 정확히 무엇이 걸려 있나

**[확인]**
- **RPMB(Replay Protected Memory Block)** 는 UFS/eMMC의 별도 보안 영역으로, **OS에서 보이지 않습니다.** 레노버 ABL은 **QSEECOM→QSEE**를 통해 RPMB에 ① **펌웨어 롤백 인덱스**, ② **지역 코드(PRC/ROW)** 를 기록합니다.
- 지역 코드는 **한 번 쓰이면 고정**. ABL은 부팅 시 **`vendor_boot` 안의 지역 마커(`.PRC`/`.ROW`, `IPRC`/`IROW`)와 RPMB 값을 비교**하고, 다르면 부팅 거부. 그래서 커뮤니티 우회는 **`vendor_boot`의 마커를 바꿔치기**(=수정 이미지 → **언락 필요**).
- 정식 지역 변경 명령 `fastboot oem unlock-region`은 **레노버 서명 챌린지**가 필요(사설키 없음 → 사실상 불가).
- **무극(TB324ZC)**: LTBox의 "Region and country" 기능이 있으나, README 표에서 **TB323FU/TB324ZC는 "AVB region conversion 불가"** 로 명시. MTFlash도 **PRC 변형만 지원 + 언락 불가**.
- **부팅 슬롯 상태도 RPMB**: elden 실측 — `slot-unbootable:a`, `slot-retry-count:a`는 **RPMB(`VB: RWDeviceState ... rpmb`)에 저장**되며, `misc`/UEFI 변수/전체 0으로 초기화해도 안 지워집니다. **유일한 리셋 = 완전 언락 후 `fastboot --set-active=a`.**
- **롤백 인덱스**: 새 이미지의 롤백 인덱스가 기기 floor보다 낮으면 부팅 거부. LTBox는 `boot`/`vbmeta_system` 위치별 floor를 읽어 **이미지 인덱스를 floor에 맞춰 재서명**하는 방식으로 우회합니다.
- **Widevine/무결성**: 부트로더가 `green`(잠금)이어야 L1/Play Integrity 유지. 잠갔다 풀었다 하면 L1이 깨질 수 있음.

**무극 지역락 실무 판단 [추정]**
1. **PRC 그대로 유지**하는 게 정답입니다(ROW 변환 시도 금지). 탭갤롬 배포문도 "Region: PRC 유지, ROW 변환 금지"를 명시.
2. **RPMB는 백업 대상이 아닙니다**(읽기/쓰기 자체가 QSEE 경유 서명). 대신 **`vendor_boot` 원본을 반드시 보관**해 마커를 되돌릴 수 있게 합니다.
3. **부팅 실패를 반복하지 않는 것**이 최선의 방어입니다(§3.6).

### 4.4 IMEI 0 / 베이스밴드 소실 — 원인·예방·복구

| 구분 | 내용 |
|---|---|
| **원인** | ① `persist`/`modemst1`/`modemst2`/`fsg`/`fsc` **삭제·포맷·타 기기 이미지 덮어쓰기**, ② **다른 기기 QCN 복원**, ③ 모뎀 펌웨어와 NV 불일치(다른 세대/지역 모뎀 혼용), ④ 보안 파티션(`keymaster`/`spuservice`) 불일치로 모뎀 초기화 실패, ⑤ `efisp`/`abl` 잘못 기록 |
| **증상** | IMEI 공란/0, 신호 없음, `*#06#` 빈값, 기지국 등록 실패, `RIL` 무한 재시작 |
| **예방** | §4.1 S등급 백업 **원시 이미지**로 확보 + **QCN 별도** + **모뎀·지역 세대 유지**(068↔068), `vendor`/모뎀 파티션 교체 금지, `fastboot erase`/`qdl erase`에 `modemst*`·`persist` 이름 절대 넣지 않기 |
| **복구 순서** | ① 원시 이미지 복원(`modemst1/2`, `fsg`, `fsc`, `persist`) → ② 재부팅 → ③ 그래도 안 되면 QCN restore(같은 기기 백업) → ④ `*#06#`, `dumpsys telephony.registry` 확인 → ⑤ 백업이 없으면 **제조사 서비스만 가능**(불법 IMEI 변경 금지) |
| **주의** | QCN restore 전 **모뎀·persist를 지우고 복원**해야 반영되는 사례가 다수 보고됨. 단, **이 순서를 틀리면 더 망가집니다** → 원시 백업이 있은 뒤에만 시도 |

### 4.5 통신(무극 한국 사용) 사전 준비 — 백업과 별개로 먼저 확인
- **OMD 등록**: 무극은 통신사에 **태블릿이 아니라 핸드셋으로 등록**되어야 5G 데이터가 터지는 사례가 있음(태블릿용 유심은 데이터 불통).
- **eSIM 불가**: 무극은 **EID가 없음** → 내장 SIM은 중국 전용, 한국 사용 불가.
- **VoLTE 패치**: §2.6의 `wuji-profile-loader` 경로. **펌웨어 업데이트 시 패치가 풀릴 수 있음**(모뎀 교체 시 mcfg가 프로필을 덮어씀 — #11).

---

## 5. 미확인·한계 (반드시 로컬에서 확인할 것)

1. **[미확인] 068 ABL의 테스트키 신뢰 여부 / `efisp` GBL 로드 여부** — 이 보고서의 최대 변수. §2.2 명령으로 판정.
2. **[미확인] 무극 순정 068의 파티션 FS·이미지 크기·super metadata** — `file`, `lpdump`, `lpunpack --info`로 확인. elden은 vendor=erofs(1,418,903,552B)였지만 wuji 순정은 확인 못 함.
3. **[미확인] 무극 068 커널 문자열** — G2 판정.
4. **[미확인] TB322FC One UI v1.3 롬의 실제 베이스/API/FCM/HAL 목록** — ROM 해부 필요. 커뮤니티상 "무극 One UI 9.0"은 12월 초 별도 프로젝트로 존재하고, **VoLTE 패치는 후속 예정**이라는 언급만 확인.
5. **[미확인] 삼성 One UI 9이 요구하는 `vendor.samsung.hardware.*` HAL 전체 목록** — ROM의 `manifest`/`compatibility_matrix`에서 추출해야 함(공개 문서로는 목록을 얻지 못함).
6. **[미확인] XDA 스레드 본문** — `[TB324ZC] Lenovo Y700 Infinite 5G - No VoLTE / Voice Calls in Europe & Bootloader Unlock Email Issue`(2026-09)는 **포럼 목록에서 제목·URL만 확인**했고, 본문 접근은 실패(다른 스레드로 리다이렉트). 유럽 VoLTE/언락 이슈의 상세는 직접 열어 확인 권장.
7. **DC디밍/3840Hz PWM의 HAL 구현 위치**, AOD의 삼성측 대응 — 미확인.
8. 이번 조사는 **공개 페이지·공개 소스 조회**이며, ROM 바이너리 다운로드·실기 플래싱은 하지 않았습니다.

---

## 6. 출처

**무극(wuji) 공개 소스 · 이슈**
- 디바이스 트리: https://github.com/Lenovo-SM8850/android_device_lenovo_wuji
- 공통 보드: https://github.com/Lenovo-SM8850/android_device_lenovo_sm8850-common (`BoardConfigCommon.mk`)
- 커널: https://github.com/Lenovo-SM8850/android_kernel_lenovo_sm8850
- 벤더 블롭: https://github.com/Lenovo-SM8850/proprietary_vendor_lenovo_wuji
- manifest: https://github.com/Lenovo-SM8850/manifest (`default.xml`)
- 이슈 #11(mcfg/VoLTE·slot-unbootable): https://github.com/Lenovo-SM8850/android_device_lenovo_wuji/issues/11
- 이슈 #13(내장 SIM·SA·`config_default_cellular_usage_setting`): https://github.com/Lenovo-SM8850/android_device_lenovo_wuji/issues/13
- 이슈 #12(SELinux snapdragonServices): https://github.com/Lenovo-SM8850/android_device_lenovo_wuji/issues/12

**elden(TB322FC) 실전 기록**
- crDroid GSI 브링업 문서(FINDINGS): https://github.com/Alchemist-Aloha/tb322fc-crdroid13/blob/main/docs/FINDINGS.md
- elden "재부팅 후 복호화 불가" 원인·수정: https://github.com/Ximingyue200/y700-elden-notes
- elden ColorOS 포팅 플래싱 매뉴얼: https://github.com/18027972083/y700-flash-guide/blob/main/docs/flash-guide.md
- TWRP 트리: https://github.com/lemonsn/TB322FC-TWRP · https://github.com/polygraphene/android_device_lenovo_TB322FC

**LTBox / 플래싱·AVB**
- LTBox: https://github.com/miner7222/LTBox · 위키: https://miner7222.github.io/ltbox/en/index.html
- How It Works(AVB 재서명·롤백·EDL): https://miner7222.github.io/ltbox/en/how-it-works.html
- MTFlash 지원표(무극: PRC 전용·언락 불가): https://mtflash.com/tools/mtflash-pro/models

**임시 루팅 / VoLTE**
- LSPrivilege(=GhostLock) + 지원 커널 목록: https://github.com/YuKongA/ghostlock-app (`docs/kernel_profiles/SUPPORTED_DEVICES.md`)
- 무극 VoLTE 패치(한국 3사): https://gall.dcinside.com/mgallery/board/view/?id=andtabcus&no=21178 · 순서 도식: `...&no=25272`
- 프로필 로더: https://gitlab.com/miner7222/wuji-profile-loader/-/releases

**AOSP 문서**
- VNDK 폐기: https://source.android.com/docs/core/architecture/vndk
- Vendor API level: https://source.android.com/docs/core/architecture/api-flags
- VINTF 매칭 규칙: https://source.android.com/docs/core/architecture/vintf/match-rules
- APEX: https://source.android.com/docs/core/ota/apex · Vendor APEX: https://source.android.com/docs/core/ota/vendor-apex
- 동적 파티션: https://source.android.com/docs/core/ota/dynamic_partitions
- EROFS: https://source.android.com/docs/core/architecture/kernel/erofs
- Verified Boot: https://source.android.com/docs/security/features/verifiedboot/verified-boot
- AVB README(롤백): https://android.googlesource.com/platform/external/avb/+/refs/heads/main/README.md

**One UI 포팅 일반**
- XDA: OneUI Port Guide — https://xdaforums.com/t/oneui-port-guide.4778257/
- XDA: One UI 7 → M32 포팅 가이드 — https://xdaforums.com/t/guide-porting-how-to-port-one-ui-7-android-15-to-the-galaxy-m32-sm-m325f.4743757/
- SealRom(vendor vndk30+, permissive 커널 요구): https://github.com/ravindu644/SealRom
- OneUI7Porting/porter(`services.jar` 패치): https://github.com/OneUI7Porting/porter

**지역락(RPMB)**
- XDA: "Y700 Will NEVER Be Region-Unlockable" (RPMB·ABL·QSEECOM 구조) — https://xdaforums.com/t/lenovo-legion-tab-y700-will-never-be-region-unlockable-unless-you-are-insane.4689007/
- XDA: Y700 2023 지역 ROM 플래싱 가이드(지역코드·롤백 인덱스) — https://xdaforums.com/t/y700-2023-gen_2-regional-rom-flashing-guide.4685115/

**QCN/IMEI**
- XDA: MDM diag 모드 + QCN 백업/복원 — https://xdaforums.com/t/guide-how-to-enable-qualcomm-mdm-diagnostic-mode-backup-restore-qcn.4760023/
- XDA: QCN 백업·편집·복원(IMEI 복구) — https://xdaforums.com/t/guide-backup-edit-and-restore-qcn-fixing-lost-imei.4101611/

**기기 사양**
- 레노버 중국몰 TB324ZC: https://item.lenovo.com.cn/product/1056714.html
- devicespecifications TB324ZC: https://www.devicespecifications.com/en/model/0d3568b1
- AndroPlus 무극 리뷰: https://androplus.jp/entry/lenovo-ai-tab-legion-y700-wuji-review/
- TB322FC(GSMchoice): https://www.gsmchoice.com/en/catalogue/lenovo/legion-y700-gen-4/ · Device Specs API: https://ds.gtgroup.dev/specs/lenovo/legion-y700-gen-4

**커뮤니티 동향**
- 시보드(무극 One UI 9.0 반응, VoLTE 후속 언급): https://cboard.net/c/y700%EB%AC%B4%EA%B7%B9%EC%97%90-%EC%82%BC%EC%84%B1-oneui-9-0-%EC%98%AC%EB%9D%BC%EA%B0%80%EB%84%A4-%E3%85%8B%E3%85%8B%E3%85%8B%E3%85%8B
- 디시 andtabcus 목록(Y704 탭갤롬 rev5 등): https://gall.dcinside.com/mgallery/board/lists/?id=andtabcus
- 순정 펌웨어 미러: https://mirrors.lolinet.com/firmware/lenowow/2026/Legion_Y700_5G/
