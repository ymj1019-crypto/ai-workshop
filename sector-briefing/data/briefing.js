/*!
 * 자동 생성 파일 — 직접 수정하지 마세요.
 * 원본: sector-briefing/data/briefing.json
 * 재생성: node tools/build-data.js
 *
 * GitHub Pages 에서 JSON fetch 가 막히거나 실패해도 화면이 비지 않도록
 * 같은 데이터를 스크립트로 내장한 오프라인 fallback 입니다.
 */
window.BRIEFING_DATA = {
  "version": 1,
  "updatedAt": "2026-12-11T08:05:00+09:00",
  "defaultDate": "2026-12-11",
  "briefings": [
    {
      "date": "2026-12-11",
      "label": "2026-12-11 (금)",
      "cutoff": "12.11(금) 장중·장전 반영 · TOP 7",
      "mood": "경계 · 하락 출발 예상",
      "moodClass": "badge-neg",
      "overview": "간밤 뉴욕증시가 엔스케일 데이터센터 자금난과 연준 긴축 경계로 나스닥 -3.03%, 필라델피아 반도체 -4.69% 급락 마감했습니다. 코스피 야간선물(-2.92%) 및 프리마켓 약세로 장 초반 변동성이 크며, 코스피 5,300선 방어와 2차전지·바이오·조선·로봇 등 비반도체 순환매 여부가 핵심입니다.",
      "indices": [
        {
          "name": "나스닥",
          "val": "23,334.34",
          "chg": "-3.03%",
          "cls": "neg"
        },
        {
          "name": "필라반도체",
          "val": "SOX",
          "chg": "-4.69%",
          "cls": "neg"
        },
        {
          "name": "야간선물",
          "val": "795.10",
          "chg": "-2.92%",
          "cls": "neg"
        },
        {
          "name": "원/달러",
          "val": "1,332.0",
          "chg": "+0.95%",
          "cls": "pos"
        }
      ],
      "sectors": [
        {
          "rank": 1,
          "name": "AI 반도체 · 브로드컴 밸류체인",
          "sentiment": "변동성 주의",
          "sentimentCls": "badge-neg",
          "thesis": "엔비디아(-5.02%)·AMAT(-8.64%) 급락 여파로 프리마켓 약세 출발이 예상되나, 브로드컴(+2.0%) 호실적과 전일 기관 순매수(삼성전자 +1,211억·대덕전자 +1,161억)가 하방 지지 테스트를 이끕니다.",
          "lead": {
            "code": "005930",
            "name": "삼성전자",
            "price": "180,300원",
            "numPrice": 180300,
            "chg": "-3.53% (프리)",
            "chgCls": "neg",
            "note": "전일 외인(+1,199억)·기관(+1,211억) 동반 순매수, 장초반 저가 매수 유입 확인"
          },
          "peers": [
            {
              "code": "000660",
              "name": "SK하이닉스",
              "price": "1,206,000원",
              "numPrice": 1206000,
              "chg": "-4.89% (프리)",
              "chgCls": "neg",
              "note": "전일 외인 -3,943억 매도, 장중 반발 강도 체크"
            },
            {
              "code": "353200",
              "name": "대덕전자",
              "price": "90,000원",
              "numPrice": 90000,
              "chg": "+2.97% (12/10)",
              "chgCls": "pos",
              "note": "전일 기관 +1,161억 순매수 유입"
            },
            {
              "code": "009150",
              "name": "삼성전기",
              "price": "프리 -5.64%",
              "numPrice": 0,
              "chg": "-5.64% (프리)",
              "chgCls": "neg",
              "note": "전일 기관 +1,175억 순매수 후 갭하락"
            }
          ],
          "links": [
            {
              "label": "트레이더AI 장전 시황",
              "url": "https://trader.ai.kr/insights/2026-12-11-kr-premarket-nasdaq-drop-kospi-5300-defense"
            },
            {
              "label": "아주경제 마켓프리뷰",
              "url": "https://www.ajunews.com/view/20261211082602784"
            }
          ]
        },
        {
          "rank": 2,
          "name": "2차전지 · 바이오 순환매",
          "sentiment": "수급 유입",
          "sentimentCls": "badge-neu",
          "thesis": "전일 코스피 외국인 5일 연속 순매도 속에서도 2차전지와 바이오·제약 업종으로 자금이 유입됐습니다. 반도체 대형주 변동성 회피 자금이 몰리는지 장중 거래대금 유지 여부가 관건입니다.",
          "lead": {
            "code": "006400",
            "name": "삼성SDI",
            "price": "수급 충돌",
            "numPrice": 0,
            "chg": "외인 +1,839억",
            "chgCls": "neu",
            "note": "전일 외인 +1,839억 순매수 vs 기관 -1,533억 순매도"
          },
          "peers": [
            {
              "code": "373220",
              "name": "LG에너지솔루션",
              "price": "프리 약세",
              "numPrice": 0,
              "chg": "-3.09% (프리)",
              "chgCls": "neg",
              "note": "지수 하락 영향 속 방어력 확인"
            },
            {
              "code": "207940",
              "name": "삼성바이오로직스",
              "price": "프리 약보합",
              "numPrice": 0,
              "chg": "-1.03% (프리)",
              "chgCls": "neg",
              "note": "지수 대비 낙폭 제한적"
            },
            {
              "code": "068270",
              "name": "셀트리온",
              "price": "프리 약보합",
              "numPrice": 0,
              "chg": "-1.36% (프리)",
              "chgCls": "neg",
              "note": "방어적 제약·바이오 수급 체크"
            }
          ],
          "links": [
            {
              "label": "전략지도 12/11 브리핑",
              "url": "https://strategymap.kr/briefing/2026-12-11"
            }
          ]
        },
        {
          "rank": 3,
          "name": "피지컬 AI · 휴머노이드 로봇",
          "sentiment": "긍정 · 단기 변동",
          "sentimentCls": "badge-pos",
          "thesis": "삼성·LG전자 CES 2027 휴머노이드 기대감 및 비중국(Non-China) 감속기·액추에이터 수요 부각. 다만 간밤 미국 물류로봇(SYM -10.2%) 급락 영향으로 추격보다 눌림 확인이 안전합니다.",
          "lead": {
            "code": "058610",
            "name": "에스피지",
            "price": "112,200원",
            "numPrice": 112200,
            "chg": "+2.75% (12/10)",
            "chgCls": "pos",
            "note": "휴머노이드 감속기 대표주, 최근 거래대금 집중"
          },
          "peers": [
            {
              "code": "437730",
              "name": "삼현",
              "price": "53,000원",
              "numPrice": 53000,
              "chg": "-0.38% (12/10)",
              "chgCls": "neg",
              "note": "모션 컨트롤 액추에이터"
            },
            {
              "code": "448900",
              "name": "한국피아이엠",
              "price": "86,900원",
              "numPrice": 86900,
              "chg": "+22.74% (12/10)",
              "chgCls": "pos",
              "note": "초소형 감속기 MIM 공법, 단기 과열 유의"
            },
            {
              "code": "108490",
              "name": "로보티즈",
              "price": "293,500원",
              "numPrice": 293500,
              "chg": "-0.7% (12/10)",
              "chgCls": "neg",
              "note": "액추에이터 양산 확대"
            }
          ],
          "links": [
            {
              "label": "앤트위키 장전 테마",
              "url": "https://www.ant.wiki/blog/briefing/2026-12-11/pre"
            }
          ]
        },
        {
          "rank": 4,
          "name": "고부가 조선 · LNG선 수주",
          "sentiment": "실적 방어",
          "sentimentCls": "badge-pos",
          "thesis": "한화오션의 연속 대규모 LNG선·FSRU 수주(총 3.7조 원)로 조선 업황 수주 모멘텀이 견조합니다. 지수 변동성 장세에서 실적 가시성 기반 방어 섹터로 꼽힙니다.",
          "lead": {
            "code": "042660",
            "name": "한화오션",
            "price": "51,100원",
            "numPrice": 51100,
            "chg": "-2.85% (12/10)",
            "chgCls": "neg",
            "note": "연속 LNGC·FSRU 수주, 올해 누적 113.5억 달러"
          },
          "peers": [
            {
              "code": "009540",
              "name": "HD한국조선해양",
              "price": "255,000원",
              "numPrice": 255000,
              "chg": "-0.68% (12/10)",
              "chgCls": "neg",
              "note": "조선 지주·고부가 수주 모멘텀"
            },
            {
              "code": "010140",
              "name": "삼성중공업",
              "price": "15,670원",
              "numPrice": 15670,
              "chg": "-1.07% (12/10)",
              "chgCls": "neg",
              "note": "FLNG·LNG선 수주 잔고"
            },
            {
              "code": "329180",
              "name": "HD현대중공업",
              "price": "261,000원",
              "numPrice": 261000,
              "chg": "-1.61% (12/10)",
              "chgCls": "neg",
              "note": "대형 조선·특수선 모멘텀"
            }
          ],
          "links": []
        },
        {
          "rank": 5,
          "name": "미디어 · 방송 (미국장 강세 연동)",
          "sentiment": "개별 순환",
          "sentimentCls": "badge-pos",
          "thesis": "간밤 미국 증시 전 섹터 하락 속에서도 미국 방송주(GTN +5.3%, SBGI +2.9%, NXST +1.6%)가 +2.0%로 유일하게 상승 마감해 단기 테마 순환매 후보로 부각됩니다.",
          "lead": {
            "code": "034120",
            "name": "SBS",
            "price": "전일 약보합",
            "numPrice": 0,
            "chg": "-1.1% (12/10)",
            "chgCls": "neg",
            "note": "미국 방송주 훈풍 연동 여부 체크"
          },
          "peers": [
            {
              "code": "053210",
              "name": "스카이라이프",
              "price": "전일 강보합",
              "numPrice": 0,
              "chg": "+0.9% (12/10)",
              "chgCls": "pos",
              "note": "미디어·방송 테마주"
            },
            {
              "code": "310200",
              "name": "애니플러스",
              "price": "전일 급등",
              "numPrice": 0,
              "chg": "+5.5% (12/10)",
              "chgCls": "pos",
              "note": "콘텐츠 개별 모멘텀"
            }
          ],
          "links": [
            {
              "label": "앤트위키 미국장 프록시",
              "url": "https://www.ant.wiki/blog/briefing/2026-12-11/pre"
            }
          ]
        },
        {
          "rank": 6,
          "name": "AI 단백질 · 신약 (관심: 프로티나)",
          "sentiment": "눌림 관찰",
          "sentimentCls": "badge-warn",
          "thesis": "11월 365억 자금조달·글로벌 제약사 계약 및 12/03 AI 바이오파운드리 첫 수주 모멘텀. 다만 3달 +158% 급등 및 12/13~16 AET 학회 전후 단기 변동성 경계가 필요합니다.",
          "lead": {
            "code": "468530",
            "name": "프로티나",
            "price": "71,900원",
            "numPrice": 71900,
            "chg": "+0.28% (12:26)",
            "chgCls": "pos",
            "note": "장중 저가 67,000~고가 74,400원, 12/18 이후 눌림 재검토"
          },
          "peers": [],
          "links": [
            {
              "label": "네이버 증권 시세",
              "url": "https://m.stock.naver.com/domestic/stock/468530/total"
            }
          ]
        },
        {
          "rank": 7,
          "name": "바이오 장비 · CB 수급 (관심: 큐리옥스)",
          "sentiment": "급락 경계",
          "sentimentCls": "badge-neg",
          "thesis": "오늘(12/11) 2회차 사모 CB 229억 납입과 맞물려 장중 -7%대 하락 중입니다. 대차잔고(14.08%)·공매도 비중이 높아 12/15 IR 레터 및 바닥 다지기 확인 전까지 보수적 관찰이 필요합니다.",
          "lead": {
            "code": "445680",
            "name": "큐리옥스바이오시스템즈",
            "price": "41,150원",
            "numPrice": 41150,
            "chg": "-7.74% (12:26)",
            "chgCls": "neg",
            "note": "장중 40,000~43,200원, 2회차 CB 전환가 49,904원"
          },
          "peers": [],
          "links": [
            {
              "label": "네이버 증권 시세",
              "url": "https://m.stock.naver.com/domestic/stock/445680/total"
            },
            {
              "label": "주주 리서치 (oksuni)",
              "url": "https://oksuni.net/"
            }
          ]
        }
      ],
      "news": [
        {
          "title": "나스닥 -3.03% · 엔비디아 -5.02% 급락, 엔스케일 데이터센터 자금난 여파",
          "meta": "미국 마감 · 12/11 오전",
          "url": "https://www.ajunews.com/view/20261211082602784"
        },
        {
          "title": "브로드컴 호실적(+2.0%) 및 11월 미 CPI 예상 부합(전월비 -0.1%)",
          "meta": "매크로 · 12/11 오전",
          "url": "https://strategymap.kr/briefing/2026-12-11"
        },
        {
          "title": "CXMT 과창50지수 편입 12/11 장 마감 후 적용 · D램 현물가 약세",
          "meta": "일정 · 12/11 장마감",
          "url": "https://strategymap.kr/briefing/2026-12-11"
        },
        {
          "title": "원전 공론화 숙의토론회 (12/11~13) · 두산에너빌리티 수급 체크",
          "meta": "국내 일정 · 12/11~13",
          "url": "https://strategymap.kr/briefing/2026-12-11"
        }
      ]
    }
  ]
};
