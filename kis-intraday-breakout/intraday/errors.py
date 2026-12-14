"""차단 예외와 종료코드 — 스윙 트랙 표를 그대로 쓰고 2개(20·21)만 더한다.

종료코드
  0  정상
  2  설정 오류(하드캡 초과·형식 오류·파일 잠금 시도)
  3  DRY_RUN 이 켜져 있어 요청한 동작을 할 수 없음
  4  화이트리스트 밖 종목
  10 상한 초과(합산 캡 공유)
  12 당일 락 중복(이미 다른 트랙/회차가 점유)
  13 계획 무효(수량 0·가격 오류)
  14 시세 조회 실패(fail-closed)
  9  **실주문 잠금 — v0 는 실주문 경로가 없어 시작하지 않는다**
  20 장중 신규 진입 중단(서킷·F1 당일 금지)
  21 데이터 무수신(stall)
"""
from __future__ import annotations

EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_DRY_RUN_REQUIRED = 3
EXIT_SYMBOL_GUARD = 4
EXIT_MARKET_FILTER = 5
EXIT_DAILY_COUNT = 6
EXIT_LIVE_BLOCKED = 9
EXIT_CAP_EXCEEDED = 10
EXIT_DUPLICATE = 12
EXIT_PLAN_INVALID = 13
EXIT_QUOTE_FAILED = 14
EXIT_TRANSPORT_UNKNOWN = 16
EXIT_ENTRY_HALTED = 20
EXIT_DATA_STALL = 21


class Blocked(RuntimeError):
    """차단 — 주문 0건. `code` 는 종료코드다."""

    code = EXIT_CONFIG

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class ConfigBlocked(Blocked):
    code = EXIT_CONFIG


class SymbolBlocked(Blocked):
    code = EXIT_SYMBOL_GUARD


class CapBlocked(Blocked):
    code = EXIT_CAP_EXCEEDED


class DuplicateBlocked(Blocked):
    code = EXIT_DUPLICATE


class PlanInvalid(Blocked):
    code = EXIT_PLAN_INVALID


class QuoteFailed(Blocked):
    code = EXIT_QUOTE_FAILED


class LiveBlocked(Blocked):
    """2중 잠금 미충족 또는 **v0 실주문 요청**.

    v0 에는 주문 전송 경로가 없다. `--live` 나 `DRY_RUN=false` 는 "잠금이 열렸다"가 아니라
    "이 실행은 시작할 수 없다"로 처리한다(fail-closed).
    """

    code = EXIT_LIVE_BLOCKED


class Halted(Blocked):
    """서킷브레이커·F1 으로 그날 신규 진입이 멈췄다(청산은 계속한다)."""

    code = EXIT_ENTRY_HALTED


class DataStall(Blocked):
    """시세 무수신·조회 연속 실패 — 신규 진입 금지."""

    code = EXIT_DATA_STALL
