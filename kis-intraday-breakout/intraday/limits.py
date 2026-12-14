"""서킷브레이커 S1~S5 (설계 §3.4) — 신규 진입만 멈추고 **청산은 계속한다**.

| ID | 규칙 |
|---|---|
| S1 | 일일 진입 3회 · 종목당 2회 |
| S2 | 연속 손절 2회 → 당일 신규 중단 |
| S3 | 일일 손실 −2.0%(80만 원 기준 16,000원) → 신규 중단 |
| S4 | 15:15 이후 신규 금지(E7과 같은 시각) |
| S5 | 데이터 장애(무수신·조회 3회 연속 실패) → 당일 신규 중단 |

카운터는 `state/circuit-{day}.json` 에 남겨 재시작해도 이어진다(재시작이 서킷을 되돌리면 안 된다).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .clock import to_hhmm
from .config import Config

STOP_KINDS = ("E1", "E2", "E3", "E6")          # 손절로 세는 청산(E4·E5·E7 은 익절·정리)


@dataclass
class CircuitBreaker:
    day: str
    entries: int = 0
    entries_by_symbol: dict[str, int] = field(default_factory=dict)
    consecutive_stops: int = 0
    stops: int = 0
    exits: int = 0
    realized_krw: float = 0.0
    data_stalled: bool = False
    quote_failures: int = 0
    lock_blocks: int = 0
    halt_reason: str | None = None

    # ------------------------------------------------------------ 조회
    def day_pnl_pct(self, equity_krw: float) -> float:
        if equity_krw <= 0:
            return 0.0
        return self.realized_krw / equity_krw * 100.0

    def symbol_entries(self, symbol: str) -> int:
        return int(self.entries_by_symbol.get(str(symbol), 0))

    def check_new_entry(self, symbol: str, hhmm: int, cfg: Config) -> tuple[bool, str]:
        """신규 진입 가능 여부 (가능, 사유코드). 사유코드는 'OK' 또는 S1~S5."""
        if int(hhmm) >= to_hhmm(cfg.exit.flat_start):
            return False, "S4"
        if self.data_stalled or self.quote_failures >= int(cfg.limits.quote_fail_limit):
            return False, "S5"
        if self.entries >= int(cfg.limits.max_entries_per_day):
            return False, "S1"
        if self.symbol_entries(symbol) >= int(cfg.limits.max_per_symbol):
            return False, "S1"
        if self.consecutive_stops >= int(cfg.limits.max_consecutive_stops):
            return False, "S2"
        if self.realized_krw <= -abs(cfg.daily_loss_limit_krw) + 1e-9:
            return False, "S3"
        return True, "OK"

    # ------------------------------------------------------------ 기록
    def record_entry(self, symbol: str) -> None:
        self.entries += 1
        key = str(symbol)
        self.entries_by_symbol[key] = self.symbol_entries(key) + 1

    def record_exit(self, kind: str, pnl_krw: float) -> None:
        self.exits += 1
        self.realized_krw += float(pnl_krw)
        if kind in STOP_KINDS:
            self.stops += 1
            self.consecutive_stops += 1
        elif float(pnl_krw) > 0:
            self.consecutive_stops = 0
        if self.consecutive_stops >= 2:
            self.halt_reason = self.halt_reason or "S2"

    def record_quote_failure(self, cfg: Config | None = None) -> None:
        self.quote_failures += 1
        limit = int(cfg.limits.quote_fail_limit) if cfg else 3
        if self.quote_failures >= limit:
            self.data_stalled = True
            self.halt_reason = "S5"

    def record_quote_success(self) -> None:
        self.quote_failures = 0

    def record_lock_block(self) -> None:
        """공유 락이 이미 점유되어 진입하지 못한 횟수(주문은 안 나갔다 — 상한을 먹지 않음)."""
        self.lock_blocks += 1

    def mark_stall(self, reason: str = "S5") -> None:
        self.data_stalled = True
        self.halt_reason = reason

    @property
    def halted(self) -> bool:
        return bool(self.halt_reason)

    # ------------------------------------------------------------ 저장
    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "CircuitBreaker":
        return cls(day=str(data.get("day", "")), entries=int(data.get("entries", 0)),
                   entries_by_symbol={str(k): int(v) for k, v in
                                      (data.get("entries_by_symbol") or {}).items()},
                   consecutive_stops=int(data.get("consecutive_stops", 0)),
                   stops=int(data.get("stops", 0)), exits=int(data.get("exits", 0)),
                   realized_krw=float(data.get("realized_krw", 0.0)),
                   data_stalled=bool(data.get("data_stalled", False)),
                   quote_failures=int(data.get("quote_failures", 0)),
                   lock_blocks=int(data.get("lock_blocks", 0)),
                   halt_reason=data.get("halt_reason"))

    def summary(self, cfg: Config) -> dict:
        return {"day": self.day, "entries": self.entries,
                "entries_by_symbol": dict(self.entries_by_symbol),
                "stops": self.stops, "consecutive_stops": self.consecutive_stops,
                "realized_krw": round(self.realized_krw),
                "day_pnl_pct": round(self.day_pnl_pct(cfg.effective_total_cap), 3),
                "halt_reason": self.halt_reason,
                "lock_blocks": self.lock_blocks,
                "flat_at": cfg.exit.flat_start}
