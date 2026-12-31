"""합산 캡 공유 — 스윙 트랙과 **같은 40만/80만 한도**를 나눠 쓴다(설계 §3.3 A안).

구현은 스윙 코드를 고치지 않고 세 가지로 성립한다.

1. **락 이름 공유**: `{day}-send-{종목}.lock` 을 `O_CREAT|O_EXCL` 로 점유한다. 스윙 트랙은
   같은 이름의 파일이 있으면 `DuplicateBlocked`(종료코드 12)로 그날 그 종목을 못 산다.
2. **노출은 읽기 전용**: `state/position-*.json` 과 `orders-{day}.jsonl` 을 **읽기만** 해
   스윙 사용액을 구한다. 쓰기는 0줄이다.
3. **부분 점유 표시**: 공유 락 파일 내용에 `state: "intraday-sent"` 를 적어 사람이 읽을 때
   구분되게 한다. 스윙 코드는 락의 **존재 여부**만 보므로 형식 추가는 호환된다.

v0(섀도)의 `shared_lock_dir` 기본값은 **자기 `state/`** 다. 섀도 실행이 스윙의 실제 락을
점유하면 스윙 트랙의 실주문을 막아버리기 때문이다. 설계의 "구조적 동시 보유 차단"을 실제로
켜는 것은 실전 단계에서 `shared_lock_dir` 을 스윙 `state/` 로 바꾸는 한 줄이다(README §전환).
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

from .config import SYMBOLS, Config
from .state import SENT_STATES, Store, is_buy_side

SWING_LOCK_STATE = "intraday-sent"

# 그날 그 종목 매수 총액이 종목 한도의 이 비율 이상이면 남은 금액으로 재진입하지 않는다
# (2026-12-28 사용자 결정 — 소액 재진입이 섀도 표본에 섞이는 것을 막는다).
REENTRY_CLOSE_RATIO = 0.9


@dataclass(frozen=True)
class SwingExposure:
    """스윙 트랙이 지금 쓰고 있는 금액(읽기 전용 계산 결과)."""

    by_symbol: dict[str, float] = field(default_factory=dict)
    total: float = 0.0
    files: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        """노출을 확정할 수 있었는가 — 경고(누락·손상·읽기 실패·비정상 값)가 하나라도 있으면 불명."""
        return not self.warnings

    def get(self, symbol: str) -> float:
        return float(self.by_symbol.get(str(symbol), 0.0))

    def to_dict(self) -> dict:
        return {"by_symbol": {k_: round(v) for k_, v in self.by_symbol.items()},
                "total": round(self.total), "files": list(self.files),
                "ok": self.ok, "warnings": list(self.warnings)}


def _nonneg_number(value, *, label: str, warnings: list[str]) -> float | None:
    """0 이상의 유한한 수인지 검사한다. 아니면 경고를 남기고 None."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        warnings.append(f"비정상 값: {label} = {value!r}")
        return None
    if not math.isfinite(number) or number < 0:
        warnings.append(f"비정상 값: {label} = {value!r}")
        return None
    return number


def read_swing_exposure(state_dir: str | Path, symbols: tuple[str, ...] = tuple(SYMBOLS),
                        day: str | None = None) -> SwingExposure:
    """스윙 `state/` 를 **읽기만** 해 종목별·합산 노출을 구한다.

    * 포지션 파일: `qty × avg_price` (이월 보유 포함 — 스윙은 20일 보유한다).
    * 당일 장부: `side` 가 `sell` 이 아니고 `state in SENT_STATES` 인 줄의 `amount_krw`.
    * 종목별로 둘 중 **큰 값**을 쓴다(포지션이 아직 파일에 안 생긴 순간에도 이중 계산이 없다).

    누락·손상·읽기 실패·비정상 값은 `warnings` 에 남고 `ok=False` 가 된다. 이 상태를
    `compute_budget` 이 어떻게 다루는지는 `Config.swing_exposure_strict` 가 정한다
    (True = fail-closed, 예산 0으로 신규 진입 보류 / False = v0 섀도 호환, 사용액 0으로 계산).
    """
    base = Path(state_dir)
    warnings: list[str] = []
    files: list[str] = []
    by_symbol: dict[str, float] = {}

    if not base.exists():
        warnings.append(f"스윙 state 디렉터리가 없습니다: {base} — 스윙 사용액 0으로 계산")
        return SwingExposure(by_symbol={s: 0.0 for s in symbols}, total=0.0, files=(),
                             warnings=tuple(warnings))
    if not base.is_dir():
        warnings.append(f"스윙 state 경로가 디렉터리가 아닙니다: {base} — 스윙 사용액 0으로 계산")
        return SwingExposure(by_symbol={s: 0.0 for s in symbols}, total=0.0, files=(),
                             warnings=tuple(warnings))

    position_amount: dict[str, float] = {}
    for path in sorted(base.glob("position-*.json")):
        code = path.stem.replace("position-", "")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            warnings.append(f"포지션 파일을 읽지 못했습니다: {path.name} ({exc})")
            continue
        if not isinstance(data, dict):
            warnings.append(f"포지션 파일 형식 오류: {path.name}")
            continue
        qty = _nonneg_number(data.get("qty"), label=f"{path.name}.qty", warnings=warnings)
        price_value = data.get("avg_price")
        if price_value is None:
            price_value = data.get("entry_price")
        price = _nonneg_number(price_value, label=f"{path.name}.avg_price", warnings=warnings)
        files.append(path.name)
        if qty is None or price is None:
            continue
        position_amount[code] = max(position_amount.get(code, 0.0), qty * price)

    order_amount: dict[str, float] = {}
    if day:
        journal = base / f"orders-{day}.jsonl"
        if journal.exists():
            files.append(journal.name)
            try:
                text = journal.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                warnings.append(f"장부 파일을 읽지 못했습니다: {journal.name} ({exc})")
                text = ""
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    warnings.append(f"장부 줄을 읽지 못했습니다: {journal.name}")
                    continue
                if not isinstance(row, dict):
                    warnings.append(f"장부 줄 형식 오류: {journal.name}")
                    continue
                if row.get("state") not in SENT_STATES:
                    continue
                if not is_buy_side(row.get("side")):
                    continue
                code = str(row.get("symbol") or "")
                if not code:
                    warnings.append(f"장부 줄에 symbol 이 없습니다: {journal.name}")
                    continue
                amount = _nonneg_number(row.get("amount_krw"),
                                        label=f"{journal.name}.amount_krw", warnings=warnings)
                if amount is None:
                    continue
                order_amount[code] = order_amount.get(code, 0.0) + amount

    for code in set(symbols) | set(position_amount) | set(order_amount):
        by_symbol[code] = max(position_amount.get(code, 0.0), order_amount.get(code, 0.0))
    total = float(sum(by_symbol.values()))
    return SwingExposure(by_symbol=by_symbol, total=total, files=tuple(files),
                         warnings=tuple(warnings))


@dataclass(frozen=True)
class Budget:
    symbol: str
    budget_krw: float = 0.0
    per_symbol_left: float = 0.0
    total_left: float = 0.0
    swing_symbol_krw: float = 0.0
    swing_total_krw: float = 0.0
    own_symbol_krw: float = 0.0
    own_total_krw: float = 0.0
    blocked: bool = False
    blocked_reason: str = ""

    def to_dict(self) -> dict:
        return {"symbol": self.symbol, "budget_krw": round(self.budget_krw),
                "per_symbol_left": round(self.per_symbol_left),
                "total_left": round(self.total_left),
                "swing_symbol_krw": round(self.swing_symbol_krw),
                "swing_total_krw": round(self.swing_total_krw),
                "own_symbol_krw": round(self.own_symbol_krw),
                "own_total_krw": round(self.own_total_krw),
                "blocked": self.blocked, "blocked_reason": self.blocked_reason}


def compute_budget(cfg: Config, symbol: str, day: str, own: Store,
                   swing: SwingExposure | None = None, *,
                   strict: bool | None = None) -> Budget:
    """`min(40만 − 그 종목 사용액, 80만 − 합산 사용액)` (설계 부록 A).

    `strict`(기본은 `cfg.swing_exposure_strict`)가 True 이고 스윙 노출을 확정할 수 없으면
    (`swing.ok is False`) 예산을 0으로 두고 `blocked=True` 로 표시해 신규 진입을 보류한다.
    fail-open 상태에서 80만 합산 상한이 깨지는 경로를 막는 것이 목적이다.

    당일 자기 매수가 종목 한도의 90%(`REENTRY_CLOSE_RATIO`) 이상이면 잔여 금액이 있어도
    그 종목은 `blocked=True`(`symbol_reentry_closed`)로 둔다.
    """
    symbol = str(symbol)
    swing = swing or read_swing_exposure(cfg.swing_state_path, cfg.symbols, day)
    try:
        own_total = own.daily_totals(day).amount_krw
        own_symbol = own.symbol_totals(day, symbol).amount_krw
    except ValueError:
        # 자기 장부를 믿을 수 없으면 신규 진입만 막는다(예외로 멈추면 보유분 청산까지 멈춘다).
        return Budget(symbol=symbol, swing_symbol_krw=swing.get(symbol),
                      swing_total_krw=swing.total, blocked=True,
                      blocked_reason="own_journal_invalid")
    use_strict = bool(getattr(cfg, "swing_exposure_strict", False)) if strict is None else bool(strict)

    if use_strict and not swing.ok:
        return Budget(symbol=symbol, budget_krw=0.0, per_symbol_left=0.0, total_left=0.0,
                      swing_symbol_krw=swing.get(symbol), swing_total_krw=swing.total,
                      own_symbol_krw=own_symbol, own_total_krw=own_total,
                      blocked=True, blocked_reason="swing_exposure_unknown")

    per_symbol_used = swing.get(symbol) + own_symbol
    total_used = swing.total + own_total
    per_left = cfg.effective_per_symbol_cap - per_symbol_used
    total_left = cfg.effective_total_cap - total_used
    closed = own_symbol > 0 and own_symbol >= cfg.effective_per_symbol_cap * REENTRY_CLOSE_RATIO
    return Budget(symbol=symbol, budget_krw=0.0 if closed else max(0.0, min(per_left, total_left)),
                  per_symbol_left=per_left, total_left=total_left,
                  swing_symbol_krw=swing.get(symbol), swing_total_krw=swing.total,
                  own_symbol_krw=own_symbol, own_total_krw=own_total,
                  blocked=closed, blocked_reason="symbol_reentry_closed" if closed else "")


# ---------------------------------------------------------------- 공유 락
def lock_key(symbol: str, attempt: int = 1) -> str:
    """1회차는 스윙과 **같은 이름**, 2회차부터는 `-i2`·`-i3` 로 따로 점유한다."""
    symbol = str(symbol)
    return f"send-{symbol}" if int(attempt) <= 1 else f"send-{symbol}-i{int(attempt)}"


def acquire_shared_lock(lock_dir: str | Path, day: str, symbol: str, *,
                        attempt: int = 1, note: str = "") -> Path:
    """공유 락 점유(원자적). 이미 있으면 `DuplicateBlocked`(종료코드 12)."""
    store = Store(lock_dir).ensure()
    return store.acquire_lock(day, lock_key(symbol, attempt), note=note,
                              state=SWING_LOCK_STATE)


def shared_lock_exists(lock_dir: str | Path, day: str, symbol: str, *, attempt: int = 1) -> bool:
    return (Path(lock_dir) / f"{day}-{lock_key(symbol, attempt)}.lock").exists()


def swing_lock_exists(cfg: Config, day: str, symbol: str) -> bool:
    """스윙 트랙이 그날 그 종목 락을 이미 잡았는가(읽기만)."""
    return (cfg.swing_state_path / f"{day}-send-{symbol}.lock").exists()
