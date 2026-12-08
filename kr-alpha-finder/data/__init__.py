"""AF-G0 데이터 수집 계층 — KRX Open API · OpenDART.

`kr-alpha-finder/research/`의 엔진(합성 픽스처로만 검증됨)에 **날짜가 찍힌 실제
원본**을 대 주는 층이다. 엔진은 건드리지 않는다.

- :mod:`data.krx_client` — 승인된 7개 서비스만 부르는 KRX 클라이언트
- :mod:`data.opendart_client` — corpCode/company/list, 상태 코드 타입화
- :mod:`data.store` — 날짜·시장별 파티션 저장소(Parquet, 매니페스트·멱등)
- :mod:`data.backfill` — 재개 가능한 날짜 범위 백필 CLI

사용법은 같은 폴더의 ``README.md``에 있다. 키는 환경변수
(``KRX_AUTH_KEY``, ``OPENDART_API_KEY``)로만 받는다.

이 패키지는 ``__init__``에서 하위 모듈을 import 하지 않는다. ``store``가
pyarrow를 선택 의존성으로 다루므로, 필요한 모듈만 명시적으로 import 하는 편이
환경 차이를 조용히 만들지 않는다.
"""

__all__ = ["krx_client", "opendart_client", "store", "backfill"]
__version__ = "0.1.0"
