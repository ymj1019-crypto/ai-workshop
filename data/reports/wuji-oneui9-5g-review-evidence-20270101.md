# TB324ZC 5G One UI 9 포팅 — 교차검토용 근거 (2027-01-01 KST)

## 범위
목표는 Samsung One UI를 운영체제 중심으로 유지하면서 Lenovo TB324ZC(무극 5G) 순정 커널·vendor·ODM·모뎀·터치·펜을 정상 연결하는 것이다. 5G 데이터가 최우선이며 IMS/VoLTE는 별도 판정한다. 이 문서는 로컬 작업 기록의 요약·정적 관측값만 공개한다. ROM·APK/JAR·원본 로그·개인정보·키·기기 식별자·로컬 절대경로는 포함하지 않는다.

## 기준 자료
- TB324ZC stock 068 및 full recovery OTA: 로컬 참조.
- TB322FC(Y704) One UI 9 v1.16: 실제 기기에서 설치, 부팅, 게임 실행 성공 관측. 설치 후 기기 파일을 배포 이미지와 대조한 것은 아니다. Wi-Fi 모델이며 5G 양성 대조군이 아니다.
- Samsung SM-X840 Wi-Fi 및 SM-X846B 5G 원본: 로컬 참조. 원본 삼성 앱 4개에서 Wi-Fi/5G 정상 서명·패키지·공유 UID 비교 기록 있음.
- [Y704 공개 릴리스 참조](https://github.com/xoey0814/OneUI9-Lenovo-Unofficial)
- [TB371FC 포팅 공개 소스](https://github.com/arkinu19/TB371FC-OneUI9), [커널/OTA](https://github.com/arkinu19/TB371FC-OneUI9-Kernel-OTA), [Flash 설치기](https://github.com/arkinu19/TB371FC-Flash): 아키텍처 참고 전용, 대상 기기 바이너리/파티션/로더 재사용 불가.

## 현재 실체
Wuji28 가상 상위 파티션과 Wuji29 게임 도구 변경 설계가 후보 기준이다. Wuji31–41은 각각 독립 실험/소스 초안/사전검사이며 최종 ROM에 통합된 버전 번호가 아니다. 최종 이미지 생성, 정식 Android 빌드, 실제 부팅·5G는 미검증.

| 항목 | Y704 v1.16 기준 | TB324ZC 후보/068 | 해석 |
|---|---|---|---|
| boot/dtbo 등 | Y704 기기용 | 068 유지 계획, 비교 8개 해시 다름 | 기기간 정상 차이, 복사 금지 |
| init 이름 | 상위 134 / 하위 247 | 후보 132/250, 068 133/250 | 조사한 범위에서 무극 전용 필수 start 대상 누락·이름 충돌 없음. 동적 import, ramdisk, APEX, 정책, 실행·ABI는 범위 밖 |
| 디스플레이 | vendor QTI compositor·hal animation | 068 경로/클래스/재시작 선언 일치 | 바이너리 동일·실행 보증 아님 |
| APK 추출 검증 | 6개 CHUNKED_SHA256 오류 | 6개 같은 오류 유형 | 3개 추출 해시 동일, 3개 다름. 원본과 다른 바이트. 원인/오탐 미판정, 안전 검사는 유지 |
| 통신 | Wi-Fi 전용 | stock Qualcomm modem/QTI/IMS 유지 계획 | 5G는 비교 불가, 실제 시험 필요 |
| VINTF | 기존 비교 기록 | 표준 data/modem/network/sim/voice 2슬롯 10항목 정적 범위 일치 | 삼성 5G 전용 radio 9종은 미확인, 전체 checkvintf 미검증 |

## 변경분과 미해결 의존성

| 차수 | 근거/산출물 (로컬 상대 파일명) | 검증/한계 |
|---|---|---|
| W34 | 원본 Samsung APK 4개 서명 일치, 기존 Y704 framework-res와 원본 리소스 번호/직접 멤버 차이 | Samsung 원본 앱 단독 교체 불가. 정식 조합 미통합 |
| W35 | stage.py, compatibility_matrix.wuji.xml, BoardConfigWuji.mk; 무극 터치/IMS/QTI 5종 7인스턴스 선언 초안 | 잘못된 구성/대상 거부 6건, HAL 구현·정책·정식 VINTF 빌드 미확인 |
| W36 | Samsung SM-X846B 기본 SIM 상태 조회는 vendor-specific ISehRadioSim 의존; 무극 stock 선언에 없음 | 표준 경로는 존재하나 기본 선택이 아님. 실제 동작 미확인. ADB 서명·해시 및 읽기 전용 식별기 13 모의 시험 |
| W37 | 양성 대조군 비교, WujiRefreshDefaults.java, 165Hz 기본 모드 제안 | SDK 컴파일/순수 정책 28건, 실제 화면 설정 미연결. 부팅 필수 장애의 근거 아님 |
| W38 | Gatekeeper/KeyMint/Weaver 시작 선언과 SoC/보드 의존 차이, early.py | 모의 15건, 실제 정책/기기 시작 미검증 |
| W39 | 현재 후보 계열 telephony-common의 UiccController SIM 요청 3곳이 SemCommandsInterface 사용, stock은 표준 CommandsInterface. SimResponse→IccCardStatus→UiccSlot 연결 관측. WujiSimStatus.java 소스 초안 | 슬롯 2건/오류 4건 모의 통과. 실제 호출부/숨김 API/정식 빌드 미통합 |
| W40 | config_mobile_data_capable: 후보 false, 068/삼성 5G true. WWAN CellularDataService com.android.phone 등록은 양쪽 존재. CarrierConfig 정적 패키지/클래스 override 키 없음(후보 656/순정 416 XML). wwan.mk/config.xml 초안 | AAPT2 단일 리소스 컴파일/반례 5건. 링크·실제 프레임워크 리소스 반영 미검증. APN은 실측 없이 변경하지 않음 |
| W41 | 068 QTI/IMS 앱 5개(공유 UID 그룹 4+별도 1), extphonelib/qcrilhook/qti-telephony-utils/qti-telephony-utils-prd/qti-telephony-hidl-wrapper/ims-ext-common 라이브러리 6개, XML 6개. routes.py/reuse.json | v1.16 동일 경로 점유 0/17. 다른 경로 중복, APEX/클래스 로더, 권한, 실제 바인딩 미검증. 기존 순정 TeleService·One UI 통째 혼용에는 android.uid.phone/system 서명 충돌. named seapp 매핑 2개 미확인. |
| W41 복구 | stock 068 full OTA 모델/빌드/AB/증분/초기화 표식 및 payload CrAU v2 헤더·메타데이터 검증, recovery.py | 로컬 파일 통과, 잘못된 입력 6건 거부. 전체 본문·현재 신뢰 체인·롤백·실기 복구 보증 아님 |

APN 비교는 통신사별 기본 유형/프로토콜/bearer 분류 차이만 확인했다. 런타임 선택과 가입 회선 미확인이므로 특정 APN을 강제하지 않는다.

## 차단점
동일 빌드의 승인된 UiccController/telephony-common 빌드 소스, 제품 framework-res 리소스 설정, 기존 서명자와 호환되는 제조사 빌드 환경이 확보되지 않았다. 정상 QTI 앱 도메인·권한·라이브러리 등록도 남아 있다. 초안/모의 시험을 설치 가능 판정으로 승격하지 않는다. 양성 대조군 결과는 테스트 개선에 쓰되 검증 우회 근거로 쓰지 않는다.

## 성공 판정
부팅 성공과 별개로 SIM 인식 → 통신사 등록 → Wi-Fi 없는 데이터 송수신 → 실제 NR SA/NSA 연결(가입/지역 지원 조건) 및 재접속. 5G 아이콘만으로 통과시키지 않으며 IMS/VoLTE는 별도. 정식 ROM·복구·Windows 설치기 준비 및 사용자 승인 전 장치 쓰기 없음.
