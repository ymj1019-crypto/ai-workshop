"""Module 16 — 상장폐지의 유니버스·라벨 편입 (생존편향 차단).

AF-G0 2순위 구현(무극이 설계 §4.5). 이 모듈이 정하는 것은 넷이다.

1. **그 시점 상장 상태로 유니버스를 만든다** — ``delisting_date ≤ t``면 제외,
   그 이전에는 포함한다. 폐지 종목을 과거에서 빼면 생존편향이다.
2. **창 안 폐지 → 마지막 거래일 종가로 청산**, ``censored=True``. 폐지일 이후
   가격을 0으로 채우지 않고, 창을 이어 붙이지도 않는다.
3. **정리매매·거래정지 행은 수익률에서 제외(결측)** — ``state``가 ``CLEANUP``·
   ``HALT``인 행은 가격이 있어도 쓰지 않는다.
4. **합병·분할은 연속 시계열로 계산하지 않는다** — 합병일에서 수익률을 끊는다.

``censored_ratio``는 결과 표의 **필수 열**이다. 이 비율이 높으면 초과수익이
낙관적으로 왜곡되므로, ``censored`` 제외 변형의 초과수익을 병기한다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Iterable, List, Mapping, Optional, Sequence, Tuple

__all__ = [
    "EXCLUDED_STATES",
    "Exit",
    "is_member_at",
    "usable_price_rows",
    "resolve_exit",
    "realised_return",
    "censored_ratio",
    "break_at_merger",
]

#: 수익률 계산에서 빼는 시세 상태(가격 왜곡·결측).
EXCLUDED_STATES: Tuple[str, ...] = ("CLEANUP", "HALT")


def _day(value: object) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


@dataclass(frozen=True)
class Exit:
    """한 종목·한 창의 청산 결과."""

    ticker: str
    exit_day: Optional[date]
    exit_price: Optional[float]
    censored: bool = False
    flags: Tuple[str, ...] = field(default=())

    @property
    def is_exit(self) -> bool:
        return self.exit_day is not None and self.exit_price is not None

    def payload(self) -> dict:
        return {
            "ticker": self.ticker,
            "exit_day": None if self.exit_day is None else self.exit_day.isoformat(),
            "exit_price": self.exit_price,
            "censored": self.censored,
            "flags": list(self.flags),
        }


def is_member_at(
    *,
    t: datetime,
    listing_date: Optional[date],
    delisting_date: Optional[date],
) -> bool:
    """그 시점에 유니버스 후보인가 — 상장 전은 아니고, 폐지일 **당일부터** 아니다."""

    day = t.date()
    if listing_date is not None and day < listing_date:
        return False
    if delisting_date is not None and day >= delisting_date:
        return False
    return True


def usable_price_rows(
    rows: Sequence[Mapping[str, object]],
    *,
    start: date,
    end: date,
) -> List[Mapping[str, object]]:
    """``(start, end]`` 구간에서 수익률에 쓸 수 있는 행만(정리매매·거래정지 제외).

    행에 ``state``가 없으면 ``NORMAL``로 본다(폐지 시세가 아닌 데이터).
    """

    out: List[Mapping[str, object]] = []
    for row in rows:
        day = _day(row.get("data_date") or row.get("BAS_DD") or row.get("day"))
        if day is None or not (start < day <= end):
            continue
        if str(row.get("state", "NORMAL")).upper() in EXCLUDED_STATES:
            continue
        price = row.get("close", row.get("TDD_CLSPRC"))
        if price is None or str(price).strip() == "":
            continue
        out.append(row)
    out.sort(key=lambda r: _day(r.get("data_date") or r.get("BAS_DD") or r.get("day")) or date.min)
    return out


def resolve_exit(
    rows: Sequence[Mapping[str, object]],
    *,
    ticker: str,
    start: date,
    horizon_end: date,
    delisting_date: Optional[date] = None,
) -> Exit:
    """창의 청산일·청산가. 창 안 폐지면 ``censored=True`` + 마지막 종가.

    폐지일 이후 행은 보지 않는다. 유효 행이 없으면 ``exit_day=None`` +
    ``NO_PRICE`` — 0으로 채우지 않는다.
    """

    cutoff = horizon_end
    if delisting_date is not None:
        cutoff = min(cutoff, delisting_date.replace() if isinstance(delisting_date, date) else cutoff)
    usable = usable_price_rows(rows, start=start, end=cutoff)
    if not usable:
        return Exit(ticker=ticker, exit_day=None, exit_price=None, censored=False, flags=("NO_PRICE",))
    last = usable[-1]
    day = _day(last.get("data_date") or last.get("BAS_DD") or last.get("day"))
    price = last.get("close", last.get("TDD_CLSPRC"))
    censored = delisting_date is not None and delisting_date <= horizon_end
    flags: Tuple[str, ...] = ("DELISTED_IN_WINDOW",) if censored else ()
    return Exit(
        ticker=ticker,
        exit_day=day,
        exit_price=float(price),  # type: ignore[arg-type]
        censored=censored,
        flags=flags,
    )


def realised_return(entry_price: Optional[float], exit: Exit) -> Optional[float]:
    """``exit/entry − 1``. 값이 없으면 ``None``(0으로 채우지 않는다)."""

    if entry_price is None or entry_price <= 0 or not exit.is_exit:
        return None
    return float(exit.exit_price) / float(entry_price) - 1.0  # type: ignore[arg-type]


def censored_ratio(exits: Iterable[Exit]) -> Tuple[float, int, int]:
    """``(censored_ratio, censored 수, 청산 있는 표본 수)``."""

    resolved = [e for e in exits if e.is_exit]
    if not resolved:
        return 0.0, 0, 0
    censored = sum(1 for e in resolved if e.censored)
    return censored / len(resolved), censored, len(resolved)


def break_at_merger(
    rows: Sequence[Mapping[str, object]],
    *,
    merger_date: Optional[date],
) -> List[Mapping[str, object]]:
    """합병일 **이전** 행만 남긴다 — 합병 뒤 시계열을 이어 붙이지 않는다.

    ``merger_date``가 없으면 그대로 돌려준다(끊을 지점이 없다).
    """

    if merger_date is None:
        return list(rows)
    out = []
    for row in rows:
        day = _day(row.get("data_date") or row.get("BAS_DD") or row.get("day"))
        if day is None or day < merger_date:
            out.append(row)
    return out
