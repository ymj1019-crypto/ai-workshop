"""AF-G0 데이터 수집 계층 — KRX Open API · OpenDART.

`kr-alpha-finder/research/`의 엔진(합성 픽스처로만 검증됨)에 **날짜가 찍힌 실제
원본**을 대 주는 층이다. 엔진은 건드리지 않는다.

- :mod:`data.krx_client` — 승인된 7개 서비스만 부르는 KRX 클라이언트
- :mod:`data.opendart_client` — corpCode/company/list, 상태 코드 타입화
- :mod:`data.krx_calendar` — 휴장표 코드 자산 + 빈 응답 3분기(휴장/보류/장애)
- :mod:`data.safety` — 일일 호출 카운터·체크포인트·스로틀·재시도 금지
- :mod:`data.store` — 날짜·시장별 파티션 저장소(Parquet, 매니페스트·멱등·해시)
- :mod:`data.backfill` — 재개 가능한 날짜 범위 백필 CLI(+ dry-run 비용 계획)
- :mod:`data.unmapped` — KRX↔OpenDART 미조인 자동 분류·ticker↔ISIN·2단 조인
- :mod:`data.dart_ledger` — 공시 원장(정정 8값·available_at 3단·PIT 판)
- :mod:`data.dart_facts` — document.xml → 정량 fact(fact_type 12값)
- :mod:`data.dart_fin` — 분기 재무·TTM·TTM_MISMATCH
- :mod:`data.ttm_diagnose` — 저장된 분기 재무만 읽는 TTM 불일치 원인 분해(HTTP 0회)
- :mod:`data.b2` — b2 원값과 도입 최소선(19/25) 게이트
- :mod:`data.sector_pit` — 사업보고서 PIT 업종·sector_map_v1·KSIC_MAJOR 대체
- :mod:`data.delisted` — 상폐 2년 6창 목록·시세·커버리지·batch_journal
- :mod:`data.backfill_dart` · :mod:`data.backfill_delisted` — 단계별/수동 배치 CLI
- :mod:`data.g0_report` — G0 2단계 판정 리포트(미실행 표기)

사용법은 같은 폴더의 ``README.md``에 있다. 키는 환경변수
(``KRX_AUTH_KEY``, ``OPENDART_API_KEY``)로만 받는다.

이 패키지는 ``__init__``에서 하위 모듈을 import 하지 않는다. ``store``가
pyarrow를 선택 의존성으로 다루므로, 필요한 모듈만 명시적으로 import 하는 편이
환경 차이를 조용히 만들지 않는다.
"""

__all__ = [
    "krx_client", "opendart_client", "krx_calendar", "safety", "store", "backfill", "unmapped",
    "dart_ledger", "dart_facts", "dart_fin", "ttm_diagnose", "b2", "sector_pit", "delisted",
    "backfill_dart", "backfill_delisted", "g0_report",
]
__version__ = "0.3.0"
