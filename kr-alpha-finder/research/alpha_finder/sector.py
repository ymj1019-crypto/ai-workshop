"""Module 15 — 시점별(PIT) 업종 태그와 업종중립 백분위 ``neu``.

AF-G0 2순위 구현(무극이 설계 §2.4·§5.7, 결정 ⑥). 이 모듈이 하는 일은 둘이다.

1. **``sector_pit`` 행에서 ``t`` 시점 태그를 꺼낸다.** 접수일 + 1일 00:00 이전에는
   **옛 태그**가 나온다(하루 지연). 태그가 1년을 넘으면 ``SECTOR_STALE``을 붙이고,
   태그가 없으면 ``SECTOR_UNKNOWN``으로 전체 백분위만 쓴다. 연 1회 갱신이라는
   사실을 숨기지 않는다(``sector_lookahead``는 계속 ``True``).
2. **업종중립 백분위** ``neu(x) = w_s·Pct_업종(x) + (1−w_s)·Pct_전체(x)``,
   ``w_s = n_s/(n_s+10)``, ``n_s < 5``이면 ``w_s = 0``. 사전 고정값이며 결과를
   본 뒤 바꾸지 않는다.

``data.sector_pit``를 import 하지 않는다 — 연구 계층은 CSV/딕셔너리 행만 받는다
(두 패키지의 테스트 스위트가 서로를 필요로 하지 않게).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

__all__ = [
    "SECTOR_STALE_DAYS",
    "NEU_K",
    "NEU_MIN_GROUP",
    "SectorTagView",
    "SectorCoverage",
    "tag_at",
    "sector_map_at",
    "neu_percentiles",
    "percentile_ranks",
    "sector_coverage",
]

#: 태그가 1년을 넘으면 STALE(연 1회 갱신의 열화).
SECTOR_STALE_DAYS = 365
#: ``w_s = n_s / (n_s + k)`` — 수축 추정의 세기.
NEU_K = 10.0
#: 업종 내 유효 종목이 이보다 적으면 업종 백분위를 쓰지 않는다(``w_s = 0``).
NEU_MIN_GROUP = 5

KST = timezone(timedelta(hours=9))


def _moment(value: object) -> datetime:
    """행의 ``tag_available_at`` 문자열 → aware datetime(없으면 KST 가정)."""

    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=KST)
    text = str(value or "").strip()
    if not text:
        raise ValueError("tag_available_at이 비었다")
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=KST)
    return moment


def _day(value: object) -> Optional[date]:
    text = str(value or "").strip()
    if not text:
        return None
    return date.fromisoformat(text[:10])


@dataclass(frozen=True)
class SectorTagView:
    ticker: str
    sector_code: str
    sector_name: str
    sector_basis: str
    valid_from: date
    valid_to: Optional[date]
    tag_status: str
    flags: Tuple[str, ...] = ()

    @property
    def neutral_unit(self) -> str:
        return self.sector_code

    def payload(self) -> dict:
        return {
            "ticker": self.ticker,
            "sector_code": self.sector_code,
            "sector_name": self.sector_name,
            "sector_basis": self.sector_basis,
            "valid_from": self.valid_from.isoformat(),
            "valid_to": None if self.valid_to is None else self.valid_to.isoformat(),
            "tag_status": self.tag_status,
            "flags": list(self.flags),
        }


def tag_at(
    rows: Sequence[Mapping[str, object]],
    ticker: str,
    t: datetime,
) -> Tuple[Optional[SectorTagView], Tuple[str, ...]]:
    """``t`` 시점의 유효 태그. 접수일 당일에는 **옛 태그**가 나온다."""

    day = t.date()
    chosen: Optional[Mapping[str, object]] = None
    for row in rows:
        if str(row.get("ticker", "")) != ticker:
            continue
        moment = _moment(row.get("tag_available_at"))
        if moment > t:
            continue
        valid_from = _day(row.get("valid_from"))
        if valid_from is None or valid_from > day:
            continue
        valid_to = _day(row.get("valid_to"))
        if valid_to is not None and day > valid_to:
            continue
        if chosen is None or (valid_from, moment) >= (
            _day(chosen.get("valid_from")) or date.min, _moment(chosen.get("tag_available_at"))
        ):
            chosen = row
    if chosen is None:
        return None, ("SECTOR_UNKNOWN",)
    valid_from = _day(chosen.get("valid_from")) or day
    flags: List[str] = []
    if (day - valid_from).days > SECTOR_STALE_DAYS:
        flags.append("SECTOR_STALE")
    if str(chosen.get("tag_status", "")) == "STALE":
        flags.append("SECTOR_STALE_AT_DELISTING")
    if str(chosen.get("tag_status", "")) == "UNCLASSIFIED" or not str(chosen.get("sector_code", "")).strip():
        flags.append("SECTOR_UNCLASSIFIED")
    if str(chosen.get("tag_status", "")) == "CONFLICT":
        flags.append("INDUTY_CONFLICT")
    view = SectorTagView(
        ticker=ticker,
        sector_code=str(chosen.get("sector_code", "")),
        sector_name=str(chosen.get("sector_name", "")),
        sector_basis=str(chosen.get("sector_basis", "")) or "KSIC_MAJOR",
        valid_from=valid_from,
        valid_to=_day(chosen.get("valid_to")),
        tag_status=str(chosen.get("tag_status", "")),
        flags=tuple(dict.fromkeys(flags)),
    )
    return view, view.flags


def sector_map_at(
    rows: Sequence[Mapping[str, object]],
    tickers: Iterable[str],
    t: datetime,
) -> Dict[str, Optional[str]]:
    """종목 → 중립화 단위(업종코드). 태그가 없으면 ``None``(전체 백분위)."""

    out: Dict[str, Optional[str]] = {}
    for ticker in tickers:
        view, _flags = tag_at(rows, ticker, t)
        out[ticker] = view.sector_code if view and view.sector_code else None
    return out


# ---------------------------------------------------------------------------
# percentiles
# ---------------------------------------------------------------------------

def percentile_ranks(values: Mapping[str, Optional[float]], *, higher_is_better: bool = True) -> Dict[str, Optional[float]]:
    """0~1 백분위. 한 점뿐이면 ``None``(중립 0.5를 만들지 않는다). 동률은 평균 순위."""

    present = [(k, v) for k, v in values.items() if v is not None and math.isfinite(float(v))]
    out: Dict[str, Optional[float]] = {k: None for k in values}
    n = len(present)
    if n <= 1:
        return out
    present.sort(key=lambda kv: float(kv[1]))  # type: ignore[arg-type]
    i = 0
    while i < n:
        j = i
        while j + 1 < n and present[j + 1][1] == present[i][1]:
            j += 1
        score = ((i + j) / 2.0) / (n - 1)
        for k in range(i, j + 1):
            out[present[k][0]] = score if higher_is_better else 1.0 - score
        i = j + 1
    return out


def neu_percentiles(
    values: Mapping[str, Optional[float]],
    sectors: Mapping[str, Optional[str]],
    *,
    k: float = NEU_K,
    min_group: int = NEU_MIN_GROUP,
    higher_is_better: bool = True,
) -> Dict[str, Optional[float]]:
    """업종중립 백분위 ``neu(x) = w_s·Pct_s(x) + (1−w_s)·Pct_all(x)``.

    ``w_s = n_s/(n_s+k)``. 업종 내 유효 표본이 ``min_group`` 미만이면 ``w_s = 0``
    (전체 백분위만). 업종 태그가 없으면 전체 백분위만 쓴다.

    업종 백분위는 **그 업종 안에서만** 매긴다 — 전체 백분위를 업종별로 다시
    정규화하지 않는다(그러면 업종 수가 점수를 바꾼다).
    """

    global_rank = percentile_ranks(values, higher_is_better=higher_is_better)
    buckets: Dict[str, Dict[str, Optional[float]]] = {}
    for ticker, value in values.items():
        unit = sectors.get(ticker)
        if not unit:
            continue
        buckets.setdefault(unit, {})[ticker] = value
    out: Dict[str, Optional[float]] = {}
    for ticker, value in values.items():
        global_value = global_rank.get(ticker)
        unit = sectors.get(ticker)
        if not unit or unit not in buckets:
            out[ticker] = global_value
            continue
        group = buckets[unit]
        n_s = sum(1 for v in group.values() if v is not None and math.isfinite(float(v)))
        if n_s < min_group:
            out[ticker] = global_value
            continue
        sector_rank = percentile_ranks(group, higher_is_better=higher_is_better).get(ticker)
        if sector_rank is None or global_value is None:
            out[ticker] = global_value
            continue
        w_s = n_s / (n_s + k)
        out[ticker] = w_s * sector_rank + (1.0 - w_s) * global_value
    return out


# ---------------------------------------------------------------------------
# 결측·열화 보고
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SectorCoverage:
    tagged: int
    unknown: int
    stale: int
    stale_ratio: float
    basis: str
    flags: Tuple[str, ...] = field(default=())

    def payload(self) -> dict:
        return {
            "tagged": self.tagged,
            "unknown": self.unknown,
            "stale": self.stale,
            "stale_ratio": round(self.stale_ratio, 6),
            "basis": self.basis,
            "flags": list(self.flags),
        }

    def required_columns(self) -> Dict[str, object]:
        """결과 표에 **필수 열**로 넣는 값(무극이 §5.7 #6)."""

        return {
            "SECTOR_BASIS": self.basis,
            "SECTOR_STALE_RATIO": round(self.stale_ratio, 6),
            "SECTOR_UNKNOWN": self.unknown,
        }


def sector_coverage(
    rows: Sequence[Mapping[str, object]],
    tickers: Iterable[str],
    t: datetime,
) -> SectorCoverage:
    """태그 있음/없음/낡음을 세고 ``SECTOR_BASIS``를 정한다.

    ``SECTOR_STALE_RATIO``의 분모는 **태그가 있는 종목**이다. 태그 없는 종목은
    ``SECTOR_UNKNOWN`` 건수로 따로 보고한다(두 지표를 섞지 않는다).
    """

    tickers = list(tickers)
    tagged = stale = unknown = 0
    bases = set()
    for ticker in tickers:
        view, flags = tag_at(rows, ticker, t)
        if view is None:
            unknown += 1
            continue
        tagged += 1
        bases.add(view.sector_basis or "KSIC_MAJOR")
        if "SECTOR_STALE" in flags:
            stale += 1
    basis = "KRX" if bases == {"KRX"} else "KSIC_MAJOR"
    flags: Tuple[str, ...] = ()
    if basis == "KSIC_MAJOR":
        flags = ("SECTOR_BASIS_KSIC_MAJOR",)
    return SectorCoverage(
        tagged=tagged,
        unknown=unknown,
        stale=stale,
        stale_ratio=(stale / tagged) if tagged else 0.0,
        basis=basis,
        flags=flags,
    )
