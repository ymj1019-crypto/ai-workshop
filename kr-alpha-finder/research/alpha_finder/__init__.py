"""KR Alpha Finder — research engine skeleton.

Design-stage package: no network calls, no broker APIs, synthetic fixtures only.
See ``data/reports/taboi-alpha-finder-engine-design.md`` for the architecture
and ``README.md`` for how to run the tests.

Module map (number = the module number in the design report):

  1  universe.py          기업 유니버스
  2  dart.py              DART 데이터 수집 (stub)
  3  statements.py        재무제표 정규화
  4  disclosures.py       공시 분류
  5  catalysts.py         상승 촉매 탐지
  6  industry.py          산업 데이터 연계
  7  valuation.py         밸류에이션 계산
  8  flows.py             수급 데이터 분석
  9  scoring.py           종목 평가·순위 산출
 10  evidence.py          AI 분석 근거 관리
 11  recommendations.py   과거 추천 기록
 12  tracking.py          미래 수익률 추적
 13  backtest.py          백테스트 연결
 14  report.py            리포트 생성

Shared contract: schema.py (8 fields), pit.py (as_of store), corporate_actions.py.
"""

from .schema import (  # noqa: F401
    KST,
    AiAssessment,
    DisclosureRecord,
    FlowRecord,
    FundamentalRecord,
    IndustryRecord,
    ListingRecord,
    PitRecord,
    PriceBar,
    Revision,
    SchemaError,
    Violation,
    canonical_json,
    sha256_hex,
    validate,
)

__version__ = "0.1.0"
__all__ = [
    "__version__",
    "KST",
    "PitRecord",
    "ListingRecord",
    "PriceBar",
    "FundamentalRecord",
    "DisclosureRecord",
    "FlowRecord",
    "IndustryRecord",
    "AiAssessment",
    "Revision",
    "Violation",
    "SchemaError",
    "validate",
    "canonical_json",
    "sha256_hex",
]
