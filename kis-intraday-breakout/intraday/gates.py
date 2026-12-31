"""그날의 게이트 상태·표본 분류 — **코스닥 60일선 필터**, **이벤트 블랙아웃**, **전일 종가 소스**.

레드팀 지적(2026-12-14) 4번의 구현이다. 이 트랙은 설계 §1.2 에서 시장 필터를 **진입 필수
조건으로 두지 않기로** 했다(종목 단위 당일 강도가 게이트). 그래서 필터를 진입 게이트로 쓰지
않고, 대신 **그날이 어떤 게이트 상태였는지를 사건마다 명시적 필드로 남긴다**. 목적은 하나다:
*"정상 통과 기간에서 낸 성과"* 와 *"필터 OFF·블랙아웃 기간에 낸 성과"* 를 섞어 읽지 않게 하는 것.

세 가지 상태

* `market_filter` — 코스닥 종가 vs 60거래일 이동평균. `ON`/`OFF`/`UNKNOWN`.
  `UNKNOWN` 은 **모른다**는 뜻이고, 모르는 표본은 정상 통과로 세지 않는다(보수).
* `blackout` — 이벤트 블랙아웃 창(기본: AET 2026 D−5~D+2, `config.blackouts`). 창 안이면 `True`.
* `prev_close_agreement` — 전일 종가를 **KIS 실값**으로 쓰고 다른 소스(네이버)와 대조한 결과.
  `ok`(허용 오차 안) / `mismatch`(불일치 → 보수 판정·진입 차단) / `single_source` / `missing`.

표본 분류(`sample_bucket`)

| 값 | 뜻 |
|---|---|
| `normal` | 필터 ON·블랙아웃 아님·전일 종가 확정 — 성과로 읽어도 되는 표본 |
| `restricted` | 필터 OFF 또는 블랙아웃 창 — 규칙이 열려 있어도 **정상 조건이 아닌 날** |
| `unverified` | 필터 상태를 계산할 수 없음(지수 일봉 없음) — 정상 통과로 세지 않는다 |

무효 표본

* `INVALID_SAMPLE_DATES` — 표본 자체를 성과 집계에서 빼야 하는 날. 2026-12-14 리허설 진입은
  전일 종가가 네이버 68,900 vs 실제/Yahoo 67,500 으로 갈려 **등락률·+10% 상한 판정이 뒤집히는**
  표본이다(네이버 기준 +9.58%, 실제 기준 +11.85% → F1 이었어야 한다). 규칙 동작 확인용으로만
  남기고 성과 집계에서는 뺀다.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable, Mapping, Sequence

MARKET_FILTER_WINDOW = 60          # 코스닥 60거래일 이동평균
MARKET_FILTER_ON = "ON"
MARKET_FILTER_OFF = "OFF"
MARKET_FILTER_UNKNOWN = "UNKNOWN"
# 코스닥 60일선 필터를 적용하지 않는 시장(예: 코스피 034020 두산에너빌리티)의 태그.
# 코스닥 지수 ON/OFF 를 코스피 종목에 오적용하지 않기 위해 지수 값 없이 이 태그만 남긴다.
MARKET_FILTER_NOT_APPLICABLE = "NOT_APPLICABLE"

BUCKET_NORMAL = "normal"
BUCKET_RESTRICTED = "restricted"
BUCKET_UNVERIFIED = "unverified"
SAMPLE_BUCKETS = (BUCKET_NORMAL, BUCKET_RESTRICTED, BUCKET_UNVERIFIED)

# 전일 종가 소스 보수 판정 — 두 소스가 이 폭을 넘게 갈리면 그날 그 종목은 진입하지 않는다.
DEFAULT_PREV_CLOSE_TOLERANCE_PCT = 0.3

# 성과 집계에서 빼는 무효 표본(사유는 아래 표에 그대로 남긴다).
INVALID_SAMPLE_DATES: dict[str, str] = {
    "2026-12-14": (
        "전일(12/11) 종가 소스 불일치 — 네이버 일봉 68,900 vs 실제/Yahoo 67,500. "
        "네이버 기준 등락 +9.58%(상한 안)이나 실제 기준 +11.85%(F1 초과)로 판정이 뒤집힌다. "
        "무효 표본(성과 집계 제외, 규칙 동작 확인용으로만 유지)"
    ),
}


def invalid_sample_reason(date: str) -> str:
    """무효 표본이면 사유, 아니면 빈 문자열."""
    return INVALID_SAMPLE_DATES.get(str(date), "")


def as_date(value: object) -> str:
    """'20261211' / '2026-12-11' → '2026-12-11'. 해석 불가면 빈 문자열."""
    text = str(value or "").strip()
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    return text


def _close_of(row: Mapping[str, object]) -> float:
    for key in ("close", "stck_clpr"):
        if key in row:
            try:
                return float(str(row[key]).replace(",", "") or 0)
            except (TypeError, ValueError):
                return 0.0
    return 0.0


def normalized_rows(rows: Iterable[Mapping[str, object]]) -> list[dict]:
    """일봉 행 목록을 `{date, close}` 로 정규화하고 날짜 오름차순으로 정렬한다.

    두 피드(KIS `stck_bsop_date`/`stck_clpr`, 네이버 `date`/`close`)를 같은 모양으로 만든다.
    종가가 0 이하인 행은 버린다(지수 결측·자리표시자).
    """
    out: dict[str, float] = {}
    for row in rows or []:
        if not isinstance(row, Mapping):
            continue
        date = as_date(row.get("date", row.get("stck_bsop_date", "")))
        close = _close_of(row)
        if not date or close <= 0:
            continue
        out[date] = close
    return [{"date": date, "close": out[date]} for date in sorted(out)]


# ---------------------------------------------------------------- 시장 필터
@dataclass(frozen=True)
class MarketState:
    """코스닥 60일선 필터 상태 — 그날 **직전 확정 일봉**까지만 쓴다(룩어헤드 없음)."""

    state: str = MARKET_FILTER_UNKNOWN
    close: float = 0.0
    ma60: float = 0.0
    sessions: int = 0
    window: int = MARKET_FILTER_WINDOW
    date: str = ""

    @property
    def closed(self) -> bool:
        return self.state == MARKET_FILTER_OFF

    @property
    def known(self) -> bool:
        return self.state in (MARKET_FILTER_ON, MARKET_FILTER_OFF)

    def to_dict(self) -> dict:
        return {"state": self.state, "close": self.close, "ma60": round(self.ma60, 2),
                "sessions": self.sessions, "window": self.window, "date": self.date}


def market_filter_state(rows: Iterable[Mapping[str, object]], date: str, *,
                        window: int = MARKET_FILTER_WINDOW) -> MarketState:
    """`date` 이전(확정) 지수 일봉만으로 60일선 필터 상태를 낸다.

    * 창을 채우지 못하면 `UNKNOWN` — **모르는 것을 ON 으로 읽지 않는다**.
    * 종가가 0 이하인 행이 섞여 있으면 `UNKNOWN`(이상치를 평균에 넣지 않는다).
    """
    window = max(1, int(window))
    day = as_date(date)
    history = [row for row in normalized_rows(rows) if row["date"] < day]
    if len(history) < window:
        return MarketState(state=MARKET_FILTER_UNKNOWN, sessions=len(history),
                           window=window, date=day)
    values = [row["close"] for row in history[-window:]]
    if any(value <= 0 for value in values):
        return MarketState(state=MARKET_FILTER_UNKNOWN, sessions=len(history),
                           window=window, date=day)
    close = float(history[-1]["close"])
    ma60 = sum(values) / float(window)
    state = MARKET_FILTER_ON if close > ma60 else MARKET_FILTER_OFF
    return MarketState(state=state, close=close, ma60=ma60, sessions=len(history),
                       window=window, date=day)


# ---------------------------------------------------------------- 이벤트 블랙아웃
@dataclass(frozen=True)
class BlackoutWindow:
    """이벤트 블랙아웃 창 — 시작·끝 **포함**. 날짜는 `YYYY-MM-DD`."""

    name: str
    start: str
    end: str
    note: str = ""

    def covers(self, date: str) -> bool:
        day = as_date(date)
        return bool(day) and str(self.start) <= day <= str(self.end)

    def to_dict(self) -> dict:
        return {"name": self.name, "start": self.start, "end": self.end, "note": self.note}


@dataclass(frozen=True)
class BlackoutState:
    active: bool = False
    name: str = ""
    start: str = ""
    end: str = ""
    note: str = ""

    @property
    def window(self) -> str:
        return f"{self.start}~{self.end}" if self.start and self.end else ""

    def to_dict(self) -> dict:
        return {"active": self.active, "name": self.name, "window": self.window,
                "note": self.note}


def blackout_state(date: str, windows: Sequence[BlackoutWindow] | None = None) -> BlackoutState:
    """`date` 가 블랙아웃 창 안인가. 창이 여러 개면 첫 번째로 걸린 것을 남긴다."""
    for window in windows or []:
        if isinstance(window, BlackoutWindow) and window.covers(date):
            return BlackoutState(active=True, name=window.name, start=window.start,
                                 end=window.end, note=window.note)
    return BlackoutState()


# ---------------------------------------------------------------- 전일 종가 소스
@dataclass(frozen=True)
class PrevCloseCheck:
    """전일 종가 확정 결과 — 주 소스(KIS) 값과 대조 결과."""

    date: str = ""
    prev_close: float = 0.0
    source: str = ""
    agreement: str = "missing"    # ok | mismatch | single_source | missing
    primary_close: float = 0.0
    primary_source: str = ""
    secondary_close: float = 0.0
    secondary_source: str = ""
    tolerance_pct: float = DEFAULT_PREV_CLOSE_TOLERANCE_PCT
    diff_pct: float = 0.0
    cross_check: str = "NOT_APPLICABLE"
    secondary_date: str = ""

    @property
    def conflict(self) -> bool:
        """소스가 허용 오차를 넘게 갈렸는가 — True 면 그날 그 종목 진입 차단."""
        return self.agreement == "mismatch"

    @property
    def conservative(self) -> bool:
        """불일치 시 더 **낮은** 전일 종가를 썼는가(등락률을 크게 봐 상한을 엄격히)."""
        return self.conflict and self.prev_close > 0 and self.prev_close <= min(
            self.primary_close or self.prev_close, self.secondary_close or self.prev_close) + 1e-9

    def to_dict(self) -> dict:
        return {"date": self.date, "prev_close": self.prev_close, "source": self.source,
                "agreement": self.agreement, "primary_close": self.primary_close,
                "primary_source": self.primary_source,
                "cross_check": self.cross_check, "secondary_date": self.secondary_date,
                "secondary_close": self.secondary_close,
                "secondary_source": self.secondary_source,
                "tolerance_pct": self.tolerance_pct, "diff_pct": round(self.diff_pct, 3),
                "conservative": self.conservative}


def _prev_close_from(rows: Iterable[Mapping[str, object]], day: str) -> tuple[str, float]:
    history = [row for row in normalized_rows(rows) if row["date"] < day]
    if not history:
        return "", 0.0
    last = history[-1]
    return last["date"], float(last["close"])


def resolve_prev_close(primary_rows: Iterable[Mapping[str, object]],
                       secondary_rows: Iterable[Mapping[str, object]] | None,
                       date: str, *, tolerance_pct: float = DEFAULT_PREV_CLOSE_TOLERANCE_PCT,
                       primary_source: str = "kis",
                       secondary_source: str = "naver") -> PrevCloseCheck:
    """전일 종가를 **주 소스(KIS 실값)** 로 확정하고, 부 소스와 대조해 보수 판정한다.

    | 상황 | 판정 | 전일 종가 |
    |---|---|---|
    | 두 소스가 오차 안 | `ok` | KIS 값 |
    | 두 소스가 오차 밖 | `mismatch` (진입 차단) | **둘 중 낮은 값**(등락률을 크게 봐 상한을 엄격히) |
    | 한 소스만 있거나 부 소스의 마지막 확정일이 더 오래됨 | `single_source` | 확인된 값(둘 다 있으면 주 소스) |
    | 없음 | `missing` | 0 (등락률 계산 불가 → 진입 차단) |

    부 소스가 없는 단일 소스 경로는 None 을 전달한다. 대조 예정이지만 조회값이 없으면 빈 목록을 전달한다.
    """
    day = as_date(date)
    primary_day, primary = _prev_close_from(primary_rows or [], day)
    secondary_day, secondary = _prev_close_from(secondary_rows or [], day)
    stale = secondary > 0 and secondary_day < primary_day
    tolerance = max(0.0, float(tolerance_pct))
    if primary > 0 and secondary > 0 and not stale:
        base = min(primary, secondary)
        diff = abs(primary - secondary) / base * 100.0 if base > 0 else 0.0
        if diff <= tolerance + 1e-9:
            return PrevCloseCheck(date=day, prev_close=primary, source=primary_source,
                                  agreement="ok", primary_close=primary,
                                  primary_source=primary_source,
                                  secondary_close=secondary, secondary_source=secondary_source,
                                  tolerance_pct=tolerance, diff_pct=diff,
                                  cross_check="PRIMARY_STALE" if secondary_day > primary_day else "OK",
                                  secondary_date=secondary_day)
        return PrevCloseCheck(date=day, prev_close=min(primary, secondary),
                              source=f"{primary_source}|min", agreement="mismatch",
                              primary_close=primary, primary_source=primary_source,
                              secondary_close=secondary, secondary_source=secondary_source,
                              tolerance_pct=tolerance, diff_pct=diff,
                              cross_check="MISMATCH", secondary_date=secondary_day)
    cross_check = "NOT_APPLICABLE"
    if secondary_rows is not None:
        if primary <= 0:
            cross_check = "PRIMARY_MISSING"
        else:
            cross_check = "SKIPPED_STALE" if stale else "SKIPPED_MISSING"
    if primary > 0:
        return PrevCloseCheck(date=day, prev_close=primary, source=primary_source,
                              agreement="single_source", primary_close=primary,
                              primary_source=primary_source, tolerance_pct=tolerance,
                              cross_check=cross_check, secondary_date=secondary_day,
                              secondary_close=secondary,
                              secondary_source=secondary_source if secondary_day else "")
    if secondary > 0:
        return PrevCloseCheck(date=day, prev_close=secondary, source=secondary_source,
                              agreement="single_source", secondary_close=secondary,
                              secondary_source=secondary_source, tolerance_pct=tolerance,
                              cross_check=cross_check, secondary_date=secondary_day)
    return PrevCloseCheck(date=day, agreement="missing", tolerance_pct=tolerance,
                          cross_check=cross_check)


# ---------------------------------------------------------------- 그날의 게이트 묶음
@dataclass(frozen=True)
class DayGates:
    """그날의 게이트 상태 묶음 — 사건마다 이 태그를 붙인다(집계 분리의 근거)."""

    date: str = ""
    market: MarketState = MarketState()
    blackout: BlackoutState = BlackoutState()
    index_source: str = ""
    invalid_reason: str = ""       # 무효 표본 사유(성과 집계에서 뺄 날)

    @property
    def invalid(self) -> bool:
        return bool(self.invalid_reason)

    @property
    def sample_bucket(self) -> str:
        """표본 분류 — 블랙아웃/필터 OFF 는 `restricted`, 모르면 `unverified`."""
        if self.blackout.active or self.market.closed:
            return BUCKET_RESTRICTED
        if not self.market.known:
            return BUCKET_UNVERIFIED
        return BUCKET_NORMAL

    @property
    def restricted(self) -> bool:
        return self.sample_bucket == BUCKET_RESTRICTED

    def tags(self) -> dict:
        """사건에 그대로 펼쳐 넣는 **명시적 필드**(중첩 dict 아님)."""
        return {"market_filter": self.market.state,
                "market_close": round(self.market.close, 2) if self.market.close else 0.0,
                "market_ma60": round(self.market.ma60, 2) if self.market.ma60 else 0.0,
                "market_sessions": self.market.sessions,
                "market_source": self.index_source,
                "blackout": bool(self.blackout.active),
                "blackout_name": self.blackout.name,
                "blackout_window": self.blackout.window,
                "invalid_sample": bool(self.invalid_reason),
                "sample_bucket": self.sample_bucket}

    def to_dict(self) -> dict:
        return {"date": self.date, "market": self.market.to_dict(),
                "blackout": self.blackout.to_dict(), "index_source": self.index_source,
                "sample_bucket": self.sample_bucket, "invalid_reason": self.invalid_reason}


def build_day_gates(date: str, index_rows: Iterable[Mapping[str, object]] | None = None, *,
                    windows: Sequence[BlackoutWindow] | None = None,
                    window: int = MARKET_FILTER_WINDOW,
                    index_source: str = "") -> DayGates:
    """지수 일봉 + 블랙아웃 달력 → `DayGates`. 지수 일봉이 없으면 필터는 `UNKNOWN`."""
    day = as_date(date)
    return DayGates(date=day,
                    market=market_filter_state(index_rows or [], date, window=window),
                    blackout=blackout_state(date, windows), index_source=index_source,
                    invalid_reason=invalid_sample_reason(day))


def gates_for_market(gates: DayGates, market: str) -> DayGates:
    """종목 시장에 맞춘 게이트 태그.

    시장이 KOSDAQ 이 아니면(예: 코스피 034020) 코스닥 60일선 필터를 적용하지 않고
    `market_filter="NOT_APPLICABLE"`, 지수 값(0)으로 태그한다. 블랙아웃·무효 표본 판정은 그대로 둔다.
    sample_bucket 은 `known` 이 아니므로 `unverified` 가 된다(KOSDAQ 필터 정상 통과로 세지 않는다).
    """
    if str(market).upper() == "KOSDAQ":
        return gates
    return replace(gates, market=MarketState(state=MARKET_FILTER_NOT_APPLICABLE,
                                             window=gates.market.window, date=gates.market.date))
