# OCI 오사카 가입 오류 조사 | 점점 | 2026-12-04

**결론:** 결제 화면의 녹색 체크나 소액 가승인은 카드 확인 단계의 결과일 뿐, OCI 계정 생성 성공이나 오류 원인을 증명하지 않는다. 대한민국 청구 정보와 일본 오사카 홈 리전은 별개다. **오사카에서 Always Free ARM이 필수라면, 오사카를 홈 리전으로 유지하고 가입 지원 채팅에 먼저 문의**하는 편이 낫다. 도쿄·춘천에서 가입한 뒤 PAYG로 전환하는 것은 오사카 Always Free의 대안이 아니다.

## 1. 영문명·청구 주소와 오류 원인

- 가입 정보에는 실명과 실제 주소·전화번호를 사용한다. 카드 명의란에는 카드사에 등록된 영문명 표기, 청구 주소란에는 카드사에 등록된 영문 청구지와 우편번호를 사용한다. 한국 발급 카드의 실제 청구 국가가 대한민국이면 그대로 두고, 일본 주소나 우편번호를 대신 입력하지 않는다. 현대카드는 일부 해외 온라인 가맹점이 등록 영문 주소를 대조한다고 안내한다. 카드사에 **영문 청구 주소가 실제로 등록돼 있는지**, 영문 이름 표기, 해외 온라인 거래의 가승인 또는 거절 기록을 확인한다. 브라우저 자동완성 대신 직접 입력하는 편이 입력 오류를 찾기 쉽다. [Oracle 가입 안내](https://docs.oracle.com/en-us/iaas/Content/GSG/Tasks/signingup_topic-Sign_Up_for_Free_Oracle_Cloud_Promotion.htm) · [현대카드 해외이용 안내](https://www.hyundaicard.com/cpu/ug/CPUUG0401_01.hc)
- 주소 검증(AVS)은 카드사·카드 네트워크 등에서 지원하는 범위가 다르다. 인증 성공만으로 주소 검증까지 통과했다고 볼 수 없고, 반대로 최종 오류만으로 이름 순서·띄어쓰기·주소 불일치를 확정할 수도 없다. 화면에서 제시하는 불완전한 정보, 위치·신원 가림, 중복 가입은 가능한 원인이지 개별 실패의 판정이 아니다. 가승인만 있고 계정 활성화 안내가 없다면 카드 확인 이후 단계의 문제로 문의한다. [CyberSource AVS 안내](https://developer.cybersource.com/library/documentation/sbc/SB_UG/html/appC_avs_factor_codes.10.2.html) · [동일 오류 화면이 보고된 사례](https://community.oracle.com/customerconnect/discussion/987021/oci-free-tier-sign-up-fails-after-successful-card-verification-incident-261119-001144)

## 2. IP·기기·브라우저

- **한국에서 직접 접속**하고, VPN·프록시·위치가 달라 보일 수 있는 중계 기능은 끈다. 원격 에이전트의 클라우드 브라우저나 회사 공유망보다 본인 기기의 일반 브라우저와 가정용 Wi-Fi를 우선 사용한다. 통신사 모바일 데이터는 Wi-Fi에서 오류가 났을 때 비교해 볼 수 있는 정상 연결일 뿐, 가입 필수 조건이나 성공 보장은 아니다. 일본 IP는 필요하지 않다.
- 결제 창에 문제가 있으면 최신 브라우저에서 자동완성을 피하고, Oracle 결제 창을 막는 확장이나 팝업 차단만 확인한다. 성공 이력을 만들기 위해 여러 IP·기기·신원을 바꿔가며 반복하지 않는다. 데스크톱과 모바일에서 모두 카드 확인은 성공했지만 계정 생성에서 실패한 직접 사례가 있다. [Oracle 가입 안내](https://docs.oracle.com/en-us/iaas/Content/GSG/Tasks/signingup_topic-Sign_Up_for_Free_Oracle_Cloud_Promotion.htm) · [두 환경에서 같은 오류가 난 사례](https://community.oracle.com/CustomerConnect/discussion/980755/oci-free-tier-signup-fails-after-successful-card-verification-on-both-desktop-and-mobile)

## 3. 재시도·카드 차이·지원 효과

- **공식 24시간·48시간·7일 쿨타임은 확인되지 않았다.** 한국 발급 아멕스와 비자가 모두 카드 확인까지 갔다면 카드를 또 바꾸기 전에 Oracle에 문의하는 쪽이 정보가 많다. 12월 2일 공개 사례에서는 VPN 없는 가정망과 일치하는 청구 주소로 11월 25일과 12월 2일에 시도했으나 같은 오류가 반복됐다. 11월에는 Mastercard OTP와 녹색 체크 뒤 실패한 보고도 있다. 최근 한국 발급 카드로 동일 오류를 해결하고 오사카에서 완료했다는 재현 가능한 공개 사례는 확인하지 못했다. 해외 사례는 자기보고이며, 한국에서의 성공률이나 지원 결과로 일반화할 수 없다. [12월 2일 사례](https://community.oracle.com/CustomerConnect/discussion/988044/unable-to-create-oracle-cloud-free-tier-account-generic-error-at-final-step) · [11월 Mastercard 사례](https://community.oracle.com/CustomerConnect/discussion/985716/oracle-free-tier-account-creation-failed-after-successful-mastercard-verification-request-for-help)
- Oracle은 신용카드와 지원되는 비PIN 직불카드를 안내한다. 가상·일회용·선불·PIN 필요 직불카드는 제외된다. Visa·Mastercard·Amex 중 하나가 최종 계정 생성을 더 잘 통과한다는 근거는 없다. Free Trial/Always Free는 1인 1계정이므로, 실패 후 다른 이메일로 새 계정을 계속 시도하기 전에 기존에 열린 테넌시나 미완료 신청이 있는지 확인한다. [Oracle 한국 FAQ](https://www.oracle.com/kr/cloud/free/faq/) · [Oracle 글로벌 FAQ](https://www.oracle.com/cloud/free/faq/)
- **추천 순서:** ① 카드사 표기와 가승인 내역 확인 → ② [Oracle 공식 가입 지원](https://docs.oracle.com/en-us/iaas/Content/GSG/Tasks/signinginIdentityDomain.htm)이 안내하는 라이브 채팅에서, 카드 확인 뒤 발생한 오류인지 설명하고 신청 상태·재시도 가능 여부·케이스 번호 요청 → ③ 원인이 확인되거나 입력 오류를 바로잡았을 때 같은 신청 정보로 한 번 재시도. 지원에 오류 시각(시간대 포함), 오류 문구, 대한민국 청구, 오사카 홈 리전, 개인·결제정보를 가린 캡처를 전달하면 된다. 카드 전체번호·CVV·OTP·비밀번호는 보내지 않는다. 지원은 케이스를 확인할 창구이지만 승인이나 응답 시간을 보장하지 않는다. 본 조사에서 지원 문의는 발송하지 않았다.

## 4. 도쿄·춘천 홈 리전 → PAYG → 오사카

| 질문 | 답 |
|---|---|
| 도쿄에서 가입 뒤 홈 리전을 오사카로 변경? | 일반 가입의 홈 리전은 가입 후 변경할 수 없다. 리전 추가 구독은 홈 변경이 아니다. |
| PAYG면 오사카에서 인스턴스를 생성할 수 있나? | PAYG도 기본 구독 리전은 1개다. 리전 한도 증액을 요청하고 오사카를 추가 구독하면, 가용 용량과 한도 범위에서 생성할 수 있다. |
| 도쿄·춘천이 홈이어도 오사카 Always Free ARM 보장? | **아니다.** 공식 사용 문서상 Always Free Compute는 홈 리전 전용이다. 춘천은 A1 제공 예외이기도 하다. 타 리전 오사카의 A1은 서면으로 무료 적용을 확인하지 못했다면 과금 가능으로 판단한다. |
| 오사카 홈이면 4코어·24GB가 항상 0원? | **보장 못 한다.** 사용 문서는 A1 월 1,500 OCPU시간·9,000 GB시간(약 2 OCPU·12GB), 별도 가격표는 유료 테넌시에 월 3,000 OCPU시간·18,000 GB시간(약 4 OCPU·24GB)을 표기한다. 적용 조건·리전을 Oracle 또는 실제 사용량 및 청구 정보로 확인하기 전 높은 한도를 가정하지 않는다. 디스크·네트워크 등 다른 과금도 별도다. |

[홈 리전 안내](https://docs.oracle.com/en-us/iaas/Content/GSG/Tasks/signingup_topic-Sign_Up_for_Free_Oracle_Cloud_Promotion.htm) · [리전·PAYG 리전 한도](https://docs.oracle.com/en-us/iaas/Content/General/Concepts/regions.htm) · [Always Free 리소스 및 춘천 예외](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm) · [OCI 가격표](https://www.oracle.com/cloud/price-list/)

계정 생성 오류와 계정 생성 후의 **호스트 용량 부족**은 다른 문제다. PAYG로 선택 가능한 유형이 늘 수는 있지만, 오사카 A1 자리가 생기거나 휴면 회수가 면제된다고 단정할 수 없다.
