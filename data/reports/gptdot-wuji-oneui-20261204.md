# 레노버 Y700 무극 TB324ZC One UI 9 포팅롬 조사 | 점점 | 2026-12-04 KST

**결론: TB324ZC(Wuji)용 One UI 9 v1.3.1 또는 v1.3의 살아 있는 공개 다운로드는 확인하지 못했다.** 설치 후기, 다른 Y700 모델의 One UI, 무극용 Evolution X 또는 ZUXOS 파일을 One UI 미러로 세지 않았다. 아래에서 파일 공개 여부와 실기 호환성 검증을 분리한다. 이번 조사는 공개 페이지와 배포 메타데이터 확인으로, 롬 바이너리 전체 다운로드·무결성 검사·실기 설치는 하지 않았다.

## 1. 기기와 대상 파일

- 대상: Lenovo Legion Y700 无极 / Wuji / **TB324ZC**. [레노버 공식 모델 가이드](https://iknow.lenovo.com.cn/detail/442112)
- 검색 키: `Wuji_OneUI9_v1.3.1_clean.zip`, `Wuji_OneUI9_v1.3_clean.zip`, `v1.3_clean.zip`, `05616e841215316a641b9d186c2415f8`, `TB324ZC`, `Wuji`, `拯救者Y700无极`, `无极 OneUI 移植`.
- v1.3.1의 **8.9 GB·MD5**와 GoFile 삭제·폐기 일자는 요청에서 제공된 참조값이다. 원본 파일이 없어서 독립 대조하지 못했다. 공개 게시글에서는 12월 2일부터 링크나 게시글이 사라졌다는 반응이 보인다. 정확히 언제 파일이 폐기됐는지는 확정하지 않는다. [12/2 설치 실패·원복 후기](https://gall.dcinside.com/mgallery/board/view/?id=andtabcus&no=25659&page=1) · [12/2 배포글 사라짐 논의](https://gall.dcinside.com/mgallery/board/view/?id=andtabcus&no=25706&page=1)

## 2. 공개 검색·접근 결과

| 경로 | 확인 결과 |
|---|---|
| 디시 안드로이드 태블릿 자료 갤러리 | 무극 One UI 언급과 설치 후기 제목은 남아 있지만, 일치하는 파일을 제공하는 살아 있는 공개 링크는 확보하지 못했다. 12월 2일 성공 후기의 제목은 목록에서 확인했으나 본문은 열리지 않아 지원 기능이나 파일 출처의 증거로 삼지 않았다. |
| 네이버 미스토리 | [회원 글 후보](https://cafe.naver.com/xst/779227)는 공개 상태에서 본문·첨부를 확인할 수 없었다. 모바일 주소도 확인되지 않았다. 회원이라면 본문에서 제조 모델·파일명·게시자 원본 여부·링크 접근 가능·해시를 직접 대조할 가치가 있지만, 지금 이 글을 다운로드 확정 경로로 볼 수 없다. |
| 국내 아카라이브·뽐뿌·클리앙·에펨코리아·유튜브 | 공개 색인 결과에서는 일치하는 재업로드를 확인하지 못했다. 뽐뿌·에펨코리아에 포팅 기대나 논의는 있었지만 확인 가능한 원본 미러는 아니었다. 비공개 글과 검색에 안 잡히는 댓글은 조사 범위 밖이다. |
| GoFile·Pixeldrain·Drive·Mega | 파일명·모델명·MD5를 조합해 검색했으나 재업로드를 확정할 URL이 나오지 않았다. 원본 GoFile 공유 ID가 제공되지 않아 동일 URL의 서버 응답을 직접 재확인하지는 못했다. 다른 모델의 Drive 파일은 제외했다. |
| XDA·GitHub·Telegram | 공개 검색에서 정확한 One UI 릴리스나 파일 해시를 찾지 못했다. [공개 Y700 채널](https://t.me/s/Y700_updates)은 무극의 순정 펌웨어·Evolution X 게시물로 연결되지만 검색에서 찾은 것은 One UI가 아니다. [LTBox](https://github.com/miner7222/LTBox)는 TB324ZC 지원 도구이지 One UI 파일 배포처가 아니다. |
| CoolAPK·Bilibili·Baidu Pan·Quark Pan | 중국어 모델·코드명·포팅 검색어의 공개 색인에서 해당 One UI 파일을 제공하는 검증 가능한 공유를 찾지 못했다. 비공개 채널이나 로그인 전용 공유에 파일이 없다는 뜻은 아니다. |

## 3. 실제 구할 수 있는 대안

| 선택지 | 확인된 경로 | 유심·5G와 제한 |
|---|---|---|
| **레노버 순정 ZUXOS** | 기기 설정의 공식 OTA 우선. [레노버 공식 기기 안내](https://iknow.lenovo.com.cn/detail/442112) | 통신·펜·기존 앱을 현재 상태로 유지하는 게 우선이면 가장 안전. One UI는 아님. 공식 업데이트도 중요한 데이터 백업 후 진행. |
| **무극용 탭갤 에디션 ZUXOS 2.5.10.068** | [무극용 제작자 배포글](https://gall.dcinside.com/mgallery/board/view/?id=andtabcus&no=24138)에서 EDL/업데이트 링크와 주의사항 확인 가능. | 레노버 기반 커스텀 롬이고 한국어 개선이 목적이면 대안. 배포글은 내장 데이터 SIM 제거 및 펌웨어 업데이트 후 별도 VoLTE 패치가 풀릴 수 있음을 명시한다. 물리 유심·국내 통신사별 동작은 이 조사에서 직접 검증하지 않았다. |
| **Evolution X 12.4 / Android 17, 비공식** | [제작자 SourceForge의 wuji 폴더](https://sourceforge.net/projects/lenovo-sm8850/files/wuji/Evolution%20X/)에 11/30자 `EvolutionX-17.0-20261130-wuji-12.4-Unofficial.zip`(3.8 GB) 및 `...-EDL.7z`(3.3 GB) 등록 확인. [ZIP 개별 다운로드 페이지](https://sourceforge.net/projects/lenovo-sm8850/files/wuji/Evolution%20X/EvolutionX-17.0-20261130-wuji-12.4-Unofficial.zip/download)도 열렸다. | One UI가 아닌 AOSP 계열. [제작자 무극용 초기 릴리스 글](https://gall.dcinside.com/mgallery/board/view/?id=andtabcus&no=22517&page=1)은 자동 5G·VoLTE 패치를 명시하지만, 해당 글은 12.3을 설명한다. **11/30자 12.4의 국내 통신사별 물리 SIM·5G·VoLTE 성공은 별도 확인되지 않았다.** [모뎀 복구 사례 논의](https://github.com/miner7222/LTBox/discussions/100)도 있으나 개별 사례를 12.4 결함으로 일반화할 수 없다. |

**주의:** SourceForge 상단의 범용 **Download Latest Version** 버튼은 확인 당시 `baldur`를 가리켰다. 하위 목록에서 **`wuji`**가 들어간 정확한 파일만 식별해야 한다. Y704/TB322FC나 TB375FC 등 다른 모델의 One UI 파일도 무극용이 아니다. 구버전 글의 LTBox 요구 버전과 ZIP/EDL 절차를 다른 버전에 그대로 적용하지 말고, 실제 적용 전 해당 버전 제작자 지침과 초기화·복구 조건을 확인한다.

## 4. 파일이 다시 올라왔을 때 검증할 것

1. 제작자가 공개적으로 게시한 링크인지, 파일/공지에 **TB324ZC와 Wuji**가 함께 적혔는지 확인한다.
2. 정확한 파일명·크기 및 제작자 원문 SHA-256과 대조한다. 요청에 적힌 MD5는 같은 옛 파일인지 가늠하는 참고값일 뿐 출처나 안전을 보증하지 않으며 v1.3에 그대로 적용하지 않는다. 검증되지 않은 첨부 실행 파일은 실행하지 않는다.
3. 설치하기 전에 데이터 백업과 **동일 모델용 순정 복구 경로**를 먼저 확보한다. 같은 빌드·같은 통신사에서 물리 유심, 5G/LTE 데이터, 필요한 경우 VoLTE, 그리고 삼성노트 로그인·동기화까지 확인한 후기를 구분해서 본다. One UI가 부팅됐다는 후기만으로 해당 기능이 모두 동작한다고 볼 수 없다.

**추천:** One UI 자체가 목적이고 5G가 중요하다면 순정을 유지하며 원 제작자의 재배포를 기다린다. 한국어가 주된 불편이면 순정 기반 탭갤 에디션을 먼저 검토하고, AOSP 실험을 원할 때만 무극용 Evolution X 12.4를 후보로 둔다.
