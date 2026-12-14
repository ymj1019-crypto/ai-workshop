"""장중 트랙의 상태 파일 — 당일 락, 주문 장부(JSONL), 포지션, 서킷 카운터, 당일 금지.

스윙 트랙(`kis-protina-curiox/protina_curiox/state.py`)과 **같은 규약**을 쓴다.

* 락: `{day}-{key}.lock` 을 `os.open(..., O_CREAT|O_EXCL)` 로 원자 점유한다.
  장중 트랙은 스윙과 **같은 이름**(`{day}-send-{종목}.lock`)을 쓰므로, 같은 파일이 이미 있으면
  `DuplicateBlocked`(종료코드 12)로 그 종목 진입이 막힌다 → 같은 종목 동시 보유가 구조적으로 불가능.
* 장부: `orders-{day}.jsonl` (한 줄 = 한 사건). `state in ("accepted","sent","filled")` 인 줄만
  "실제로 나간 주문"으로 센다(차단·계획 기록은 상한을 잡아먹지 않는다).
* 포지션: `position-{symbol}.json` (원자적 교체). 키 이름은 스윙 포맷과 맞췄다.
* 당일 금지: `bans-{day}.json` — F1(+10% 초과)로 그날 영구 금지된 종목과 그 시점·등락률.
  재시작해도 이어지게 파일로 남긴다(레드팀 지적 2번).

v0 는 섀도이므로 여기서 만드는 `state="sent"` 는 **모의 체결**이다. 실주문 전송 코드는 없다.
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .errors import DuplicateBlocked
from .exit_rules import Position
from .limits import CircuitBreaker

SENT_STATES = ("accepted", "sent", "filled")


@dataclass
class DailyTotals:
    amount_krw: float = 0.0
    count: int = 0
    labels: list[str] | None = None


class Store:
    def __init__(self, state_dir: str | os.PathLike):
        self.dir = Path(state_dir)

    def ensure(self) -> "Store":
        self.dir.mkdir(parents=True, exist_ok=True)
        return self

    # ------------------------------------------------------------ 락
    def lock_path(self, day: str, key: str = "send") -> Path:
        return self.dir / f"{day}-{key}.lock"

    def acquire_lock(self, day: str, key: str = "send", *, note: str = "",
                     state: str = "sent") -> Path:
        path = self.lock_path(day, key)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError as exc:
            raise DuplicateBlocked(
                f"당일 락이 이미 있습니다: {path.name} — 오늘 같은 경로의 주문은 이미 시작됐습니다"
                "(종료코드 12). 내용을 확인한 뒤 필요하면 사람이 지우세요."
            ) from exc
        except OSError as exc:  # 디렉터리 권한 등 — 모르는 채 진행하지 않는다
            raise DuplicateBlocked(f"락을 만들 수 없습니다: {path} ({exc})") from exc
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"day": day, "key": key, "pid": os.getpid(),
                                     "state": state, "note": note}, ensure_ascii=False))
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

    def lock_exists(self, day: str, key: str) -> bool:
        return self.lock_path(day, key).exists()

    # ------------------------------------------------------------ 장부
    def journal_path(self, day: str) -> Path:
        return self.dir / f"orders-{day}.jsonl"

    def record_order(self, day: str, record: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.journal_path(day)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def read_orders(self, day: str) -> list[dict]:
        path = self.journal_path(day)
        if not path.exists():
            return []
        rows: list[dict] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                rows.append(json.loads(line))
        return rows

    def daily_totals(self, day: str) -> DailyTotals:
        rows = [r for r in self.read_orders(day) if r.get("state") in SENT_STATES]
        return DailyTotals(amount_krw=float(sum(float(r.get("amount_krw", 0) or 0) for r in rows)),
                           count=len(rows), labels=[str(r.get("label", "")) for r in rows])

    def symbol_totals(self, day: str, symbol: str) -> DailyTotals:
        rows = [r for r in self.read_orders(day)
                if r.get("state") in SENT_STATES and str(r.get("symbol")) == str(symbol)]
        return DailyTotals(amount_krw=float(sum(float(r.get("amount_krw", 0) or 0) for r in rows)),
                           count=len(rows), labels=[str(r.get("label", "")) for r in rows])

    # ------------------------------------------------------------ 포지션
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
        atomic_write_json(self.position_path(position.symbol), position.to_dict())

    def clear_position(self, symbol: str) -> None:
        try:
            self.position_path(symbol).unlink()
        except FileNotFoundError:
            pass

    # ------------------------------------------------------------ 서킷
    def circuit_path(self, day: str) -> Path:
        return self.dir / f"circuit-{day}.json"
    def load_circuit(self, day: str) -> CircuitBreaker:
        path = self.circuit_path(day)
        if not path.exists():
            return CircuitBreaker(day=day)
        return CircuitBreaker.from_dict(json.loads(path.read_text(encoding="utf-8")))

    def save_circuit(self, circuit: CircuitBreaker) -> None:
        atomic_write_json(self.circuit_path(circuit.day), circuit.to_dict())

    # ------------------------------------------------------------ 당일 영구 금지(F1)
    def ban_path(self, day: str) -> Path:
        return self.dir / f"bans-{day}.json"

    def load_bans(self, day: str) -> dict[str, dict]:
        """그날 F1(+10% 초과)로 영구 금지된 종목 기록 — 재시작해도 이어진다.

        레드팀 지적 2번: 예전에는 `SymbolRuntime.permanent_ban` 만 세우고 **아무도 읽지 않아**
        고점 이탈 후 재진입이 열렸다. 기록을 파일로 남겨 `Engine.start_day` 가 다시 읽는다.
        """
        path = self.ban_path(day)
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(symbol): dict(value) for symbol, value in data.items()
                if isinstance(value, dict)}

    def save_bans(self, day: str, bans: dict[str, dict]) -> None:
        atomic_write_json(self.ban_path(day), {str(k): dict(v) for k, v in bans.items()})


    # ------------------------------------------------------------ 진행
    def progress_path(self, day: str) -> Path:
        return self.dir / f"progress-{day}.json"

    def load_progress(self, day: str) -> dict:
        path = self.progress_path(day)
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return {str(k): int(v) for k, v in (data or {}).items()}

    def save_progress(self, day: str, progress: dict) -> None:
        atomic_write_json(self.progress_path(day),
                          {str(k): int(v) for k, v in progress.items()})

    # ------------------------------------------------------------ 요약
    def write_summary(self, day: str, payload: dict) -> Path:
        path = self.dir / f"summary-{day}.json"
        atomic_write_json(path, payload)
        return path

    def read_summary(self, day: str) -> dict | None:
        path = self.dir / f"summary-{day}.json"
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))


def atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2, default=str)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
