"""상태 파일 — 원자적 당일 락, 주문 장부(JSONL), 포지션 저장.

왜 파일인가
  * 창 두 개·스케줄러+수동 실행이 겹쳐도 **같은 날 같은 주문이 두 번 나가지 않게** 하려면
    프로세스 밖의 표식이 필요하다.
  * 락은 `os.open(..., O_CREAT|O_EXCL)` 로 **원자적으로** 점유한다. 검사와 점유 사이에
    틈이 없다.
  * 전송 도중 죽어도 락 파일이 남아 다음 실행을 막는다(모르는 채 다시 보내는 것보다 낫다).
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Iterator

from .guards import DuplicateBlocked
from .risk import Position


SENT_STATES = ("accepted", "sent", "filled")


@dataclass
class DailyTotals:
    amount_krw: float = 0.0
    count: int = 0
    labels: list[str] | None = None


class Store:
    def __init__(self, state_dir: str | os.PathLike):
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------ 락
    def lock_path(self, day: str, key: str = "send") -> Path:
        return self.dir / f"{day}-{key}.lock"

    def acquire_lock(self, day: str, key: str = "send", *, note: str = "") -> Path:
        path = self.lock_path(day, key)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError as exc:
            raise DuplicateBlocked(
                f"당일 락이 이미 있습니다: {path.name} — 오늘 같은 경로의 주문은 이미 시작됐습니다"
                "(종료코드 12). 내용을 확인한 뒤 필요하면 사람이 지우세요."
            ) from exc
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"day": day, "key": key, "pid": os.getpid(),
                                     "state": "sending", "note": note}, ensure_ascii=False))
            handle.flush()
            os.fsync(handle.fileno())
        return path

    def mark_lock(self, path: Path, state: str, note: str = "") -> None:
        try:
            path.write_text(json.dumps({"day": path.name.split("-")[0], "state": state,
                                        "pid": os.getpid(), "note": note}, ensure_ascii=False),
                            encoding="utf-8")
        except OSError:
            pass

    def release_lock(self, path: Path) -> None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass

    # ------------------------------------------------------------ 장부
    def journal_path(self, day: str) -> Path:
        return self.dir / f"orders-{day}.jsonl"

    def record_order(self, day: str, record: dict) -> None:
        path = self.journal_path(day)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def read_orders(self, day: str) -> list[dict]:
        path = self.journal_path(day)
        if not path.exists():
            return []
        rows = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                rows.append(json.loads(line))
        return rows

    def daily_totals(self, day: str) -> DailyTotals:
        """그날 **실제로 나간** 주문만 센다(dry-run·차단 기록은 상한을 잡아먹지 않는다)."""
        rows = [r for r in self.read_orders(day) if r.get("state") in SENT_STATES]
        return DailyTotals(amount_krw=float(sum(r.get("amount_krw", 0) for r in rows)),
                           count=len(rows), labels=[str(r.get("label", "")) for r in rows])

    def has_order_key(self, day: str, key: str) -> bool:
        return any(str(r.get("key")) == key and r.get("state") in SENT_STATES
                   for r in self.read_orders(day))

    def symbol_totals(self, day: str, symbol: str) -> DailyTotals:
        """그날 그 종목으로 실제 나간 주문만."""
        rows = [r for r in self.read_orders(day)
                if r.get("state") in SENT_STATES and str(r.get("symbol")) == str(symbol)]
        return DailyTotals(amount_krw=float(sum(r.get("amount_krw", 0) for r in rows)),
                           count=len(rows), labels=[str(r.get("label", "")) for r in rows])

    # ------------------------------------------------------------ 포지션(종목별 독립)
    def position_path(self, symbol: str) -> Path:
        return self.dir / f"position-{symbol}.json"

    def load_position(self, symbol: str) -> Position | None:
        path = self.position_path(symbol)
        if not path.exists():
            return None
        position = Position.from_dict(json.loads(path.read_text(encoding="utf-8")))
        if str(position.symbol) != str(symbol):
            raise ValueError(f"포지션 파일의 종목이 다릅니다: {path.name} ≠ {symbol}")
        return position

    def load_positions(self, symbols: list[str] | tuple[str, ...] | None = None) -> dict[str, Position]:
        codes = list(symbols) if symbols else sorted(
            p.stem.replace("position-", "") for p in self.dir.glob("position-*.json"))
        out: dict[str, Position] = {}
        for code in codes:
            position = self.load_position(code)
            if position is not None:
                out[code] = position
        return out

    def save_position(self, position: Position) -> None:
        _atomic_write_json(self.position_path(position.symbol), position.to_dict())

    def clear_position(self, symbol: str) -> None:
        try:
            self.position_path(symbol).unlink()
        except FileNotFoundError:
            pass


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def today_kst() -> str:
    """KST 기준 오늘 날짜(YYYY-MM-DD). 서버 시간대와 무관하게 한국장 날짜를 쓴다."""
    from datetime import datetime, timedelta, timezone
    return datetime.now(timezone(timedelta(hours=9))).date().isoformat()


def walk_forward(store: Store, day: str) -> Iterator[str]:
    """장부에 남은 날짜 목록(오름차순) — 보고용."""
    for path in sorted(store.dir.glob("orders-*.jsonl")):
        yield path.stem.replace("orders-", "")


_ = date  # 타입 힌트용 이름 유지
