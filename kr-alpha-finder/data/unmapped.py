"""KRX ↔ OpenDART **미조인 자동 분류** — 이조이 파이프라인의 코드 구현.

왜 미조인이 생기나
------------------
KRX 종목 마스터는 **거래 증권 단위**(``ISU_SRT_CD`` = 6자리 단축코드 — 우선주·종류주도
각각 한 행)로 목록을 만들고, OpenDART ``corpCode.xml``은 **법인당 보통주 1개**
(``corp_code`` = 법인)로 ``stock_code``를 준다. 두 집합은 1:1이 될 수 없다.
그래서 "미조인 109건"은 **원인 미분류가 아니라 설계상 유니버스 밖**이다 — 경보는
"보통주인데 미조인"만 올린다(이조이 회신, 통합 보고서 §1.3).

파이프라인 (순서를 바꾸지 않는다)
--------------------------------
1. **6자리 문자열 고정** — ``^[0-9A-Z]{6}$``로 타입을 강제한다. ISIN·7자리·공백은
   조인하기 전에 걸러낸다(``TICKER_FORMAT``).
2. **``주권 & 보통주`` 1차 필터** — ``SECUGRP_NM != "주권"``(리츠·선박·인프라)과
   ``KIND_STKCERT_TP_NM != "보통주"``(우선주·종류주)는 유니버스 밖이다.
3. **``corpCode`` exact match** — 6자리 코드가 그대로 ``stock_code``인 법인만 연결한다.
4. **나머지 6유형 자동 태깅** — 우선주·종류주 / 리츠·선박·인프라 / 외국법인·KDR /
   스팩·영숫자 티커 / 신규상장 7영업일 시차 / ETF·ETN·신주인수권.
5. **경보는 ``unmapped_unknown``만** — 보통주인데 조인도 안 되고 원인도 없을 때.

처리 상태는 **3값**(``RETRY`` / ``EXCLUDE`` / ``RELINK``)이다. 무극이 §3.7의 3값
분류를 **원인이 아니라 처리**로 쓰라는 판정(C1)을 그대로 따른다.

    RETRY    다음 스냅샷에서 재시도(신규상장 시차·미상) — 데이터가 늦게 올 수 있다
    EXCLUDE  설계상 유니버스 밖(우선주·리츠·외국법인·스팩·ETF·형식 오류)
    RELINK   이름으로 보아 **코드가 바뀐 법인** — 후보 ``corp_code``를 붙여 사람이 확인

함께 구현한 것
--------------
- ``ticker ↔ ISIN`` **유효기간 매핑**: ``(ticker, isin, valid_from, valid_to)``.
  단축코드는 재사용될 수 있으므로 날짜 구간으로 자른다(조이 C4).
- **quotes↔master 2단 조인**: ``시세.ISU_CD → 마스터.ISU_SRT_CD → 마스터.ISU_CD``.
  실패율을 계산해 문턱(기본 0.5%)과 비교한다(조이 F4·L5).
- **CLI**: 오프라인 fixture로 분류표(CSV/JSON)를 낸다.
  ``python3 -m data.unmapped --master … --corp … --quotes … --as-of …``

**아직 하지 않은 것.** 실제 미조인 109건의 코드 목록은 저장소에 없다(집 PC 결과에만
있다). 그래서 이 모듈은 **합성 fixture**로만 검증됐고 **실데이터 분류는 미실행**이다.
실제 목록이 들어오면 ``--master``(실제 마스터 파티션)로 같은 CLI를 돌리면 된다.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

try:  # 패키지로 쓸 때
    from .krx_calendar import KrxCalendar, default_calendar
    from .opendart_client import parse_corp_codes
except ImportError:  # pragma: no cover - 직접 실행
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from data.krx_calendar import KrxCalendar, default_calendar  # type: ignore[no-redef]
    from data.opendart_client import parse_corp_codes  # type: ignore[no-redef]

__all__ = [
    "CAUSES",
    "HANDLINGS",
    "TICKER_RE",
    "Classification",
    "ClassificationTable",
    "CorpEntry",
    "JoinResult",
    "MasterRow",
    "TickerIsin",
    "classify_master_row",
    "classify_unmapped",
    "is_common_stock",
    "join_quotes_to_master",
    "main",
    "normalize_ticker",
    "ticker_isin_map",
]

TICKER_RE = re.compile(r"^[0-9A-Z]{6}$")

#: 원인 — 우선주·종류주 / 리츠·선박·인프라 / 외국법인·KDR / 스팩·영숫자 /
#: 신규상장 7영업일 시차 / ETF·ETN·신주인수권 + (형식 오류·미상)
PREFERRED_OR_CLASS = "PREFERRED_OR_CLASS"
NON_EQUITY_GROUP = "NON_EQUITY_GROUP"
FOREIGN_OR_KDR = "FOREIGN_OR_KDR"
SPAC_OR_ALPHANUMERIC = "SPAC_OR_ALPHANUMERIC"
ETF_ETN_RIGHTS = "ETF_ETN_RIGHTS"
NEW_LISTING_LAG = "NEW_LISTING_LAG"
TICKER_FORMAT = "TICKER_FORMAT"
UNMAPPED_UNKNOWN = "UNMAPPED_UNKNOWN"
MAPPED = "MAPPED"

CAUSES: Tuple[str, ...] = (
    MAPPED,
    PREFERRED_OR_CLASS,
    NON_EQUITY_GROUP,
    FOREIGN_OR_KDR,
    SPAC_OR_ALPHANUMERIC,
    ETF_ETN_RIGHTS,
    NEW_LISTING_LAG,
    TICKER_FORMAT,
    UNMAPPED_UNKNOWN,
)

#: 처리 상태. 앞의 세 값이 요구된 **3값**이고, ``MAPPED``는 조인된 행에만 붙는다.
RETRY = "RETRY"
EXCLUDE = "EXCLUDE"
RELINK = "RELINK"
HANDLINGS: Tuple[str, ...] = (MAPPED, RETRY, EXCLUDE, RELINK)

_CAUSE_HANDLING: Mapping[str, str] = {
    MAPPED: MAPPED,
    PREFERRED_OR_CLASS: EXCLUDE,
    NON_EQUITY_GROUP: EXCLUDE,
    FOREIGN_OR_KDR: EXCLUDE,
    SPAC_OR_ALPHANUMERIC: EXCLUDE,
    ETF_ETN_RIGHTS: EXCLUDE,
    NEW_LISTING_LAG: RETRY,
    TICKER_FORMAT: EXCLUDE,
    UNMAPPED_UNKNOWN: RETRY,    # RELINK 후보가 있으면 RELINK로 바뀐다
}

#: 이름으로 원인을 알아보는 표시(사전순으로 검사하지 않는다 — 아래 순서 고정).
_SPAC_MARKERS = ("스팩", "SPAC", "기업인수목적")
_FUND_MARKERS = (
    "ETF", "ETN", "레버리지", "인버스", "신주인수권", "ELW", "ETN",
)
_NON_EQUITY_GROUPS = ("리츠", "선박", "인프라", "부동산투자회사")

#: 우선주 이름에서 떼어낼 꼬리표(이름 비교용).
_NAME_SUFFIXES = ("보통주", "우선주", "종류주", "2우B", "3우B", "1우B", "우B", "2우C", "3우C", "1우", "2우", "3우", "우")


# ---------------------------------------------------------------------------
# 값 객체
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MasterRow:
    """KRX 종목 마스터 한 행(문자열 그대로)."""

    isu_cd: str          # 표준코드(ISIN) — 마스터에만 있다
    isu_srt_cd: str      # 6자리 단축코드
    isu_nm: str
    list_dd: str = ""    # YYYYMMDD
    secugrp_nm: str = ""  # 주권 / 리츠 / 선박 …
    kind_stkcert_tp_nm: str = ""  # 보통주 / 우선주 …
    mkt_tp_nm: str = ""

    @classmethod
    def from_row(cls, row: Mapping[str, str]) -> "MasterRow":
        def text(key: str) -> str:
            value = row.get(key, "")
            return "" if value is None else str(value).strip()

        return cls(
            isu_cd=text("ISU_CD"),
            isu_srt_cd=text("ISU_SRT_CD"),
            isu_nm=text("ISU_NM"),
            list_dd=text("LIST_DD"),
            secugrp_nm=text("SECUGRP_NM"),
            kind_stkcert_tp_nm=text("KIND_STKCERT_TP_NM"),
            mkt_tp_nm=text("MKT_TP_NM"),
        )

    @property
    def listed_on(self) -> Optional[date]:
        text = self.list_dd.replace("-", "").strip()
        if len(text) != 8 or not text.isdigit():
            return None
        return date(int(text[:4]), int(text[4:6]), int(text[6:]))


@dataclass(frozen=True)
class CorpEntry:
    """``corpCode.xml`` 한 행."""

    corp_code: str
    corp_name: str
    stock_code: str
    modify_date: str = ""

    @classmethod
    def from_dict(cls, payload: Mapping[str, object]) -> "CorpEntry":
        return cls(
            corp_code=str(payload.get("corp_code", "")).strip(),
            corp_name=str(payload.get("corp_name", "")).strip(),
            stock_code=str(payload.get("stock_code", "")).strip(),
            modify_date=str(payload.get("modify_date", "")).strip(),
        )

    @property
    def is_listed(self) -> bool:
        return bool(self.stock_code)


@dataclass(frozen=True)
class Classification:
    """한 종목의 분류 결과."""

    ticker: str
    name: str
    market: str
    cause: str
    handling: str
    corp_code: str = ""
    isin: str = ""
    detail: str = ""

    @property
    def is_alarm(self) -> bool:
        """경보 대상 = **보통주인데 원인도 코드 변경 후보도 없는** 미조인."""

        return self.cause == UNMAPPED_UNKNOWN and self.handling == RETRY

    def as_row(self) -> Dict[str, str]:
        return {
            "ticker": self.ticker,
            "name": self.name,
            "market": self.market,
            "cause": self.cause,
            "handling": self.handling,
            "corp_code": self.corp_code,
            "isin": self.isin,
            "detail": self.detail,
            "alarm": "Y" if self.is_alarm else "",
        }


@dataclass(frozen=True)
class TickerIsin:
    """``ticker ↔ ISIN`` 유효구간. ``valid_to=None``이면 현재 유효."""

    ticker: str
    isin: str
    valid_from: date
    valid_to: Optional[date] = None

    def covers(self, day: date) -> bool:
        return self.valid_from <= day and (self.valid_to is None or day <= self.valid_to)


@dataclass
class JoinResult:
    """quotes↔master 2단 조인 결과."""

    total: int = 0
    joined: int = 0
    unmatched: int = 0
    reasons: Dict[str, int] = field(default_factory=dict)
    threshold: float = 0.005
    samples: List[str] = field(default_factory=list)

    @property
    def failure_rate(self) -> float:
        return (self.unmatched / self.total) if self.total else 0.0

    @property
    def meets_threshold(self) -> bool:
        return self.failure_rate <= self.threshold

    def as_dict(self) -> Dict[str, object]:
        return {
            "total": self.total,
            "joined": self.joined,
            "unmatched": self.unmatched,
            "failure_rate": round(self.failure_rate, 6),
            "threshold": self.threshold,
            "meets_threshold": self.meets_threshold,
            "reasons": dict(self.reasons),
        }


@dataclass
class ClassificationTable:
    """분류표. ``rows``에는 마스터 행 전부(조인된 행 포함)가 들어간다."""

    as_of: date
    rows: List[Classification]
    universe_total: int = 0
    universe_common: int = 0
    synthetic: bool = False
    join: Optional[JoinResult] = None

    # -- 집계 ------------------------------------------------------------
    @property
    def unmapped(self) -> List[Classification]:
        return [row for row in self.rows if row.handling != MAPPED]

    @property
    def alarms(self) -> List[Classification]:
        return [row for row in self.rows if row.is_alarm]

    def count(self, attribute: str) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for row in self.rows:
            key = getattr(row, attribute)
            counts[key] = counts.get(key, 0) + 1
        return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))

    @property
    def by_cause(self) -> Dict[str, int]:
        return self.count("cause")

    @property
    def by_handling(self) -> Dict[str, int]:
        return self.count("handling")

    @property
    def alarm_ratio(self) -> Optional[float]:
        if self.universe_common:
            return len(self.alarms) / self.universe_common
        return None

    def to_rows(self) -> List[Dict[str, str]]:
        return [row.as_row() for row in self.rows]

    def summary_lines(self, *, alarm_limit: int = 10) -> List[str]:
        lines = [
            f"[분류] as_of={self.as_of.isoformat()} · 마스터 {len(self.rows)}건 "
            f"(미조인 {len(self.unmapped)}건)"
            + (" · **합성 fixture — 실데이터 아님**" if self.synthetic else ""),
            "  처리 상태: " + " · ".join(f"{key} {value}" for key, value in self.by_handling.items()),
            "  원인: " + " · ".join(f"{key} {value}" for key, value in self.by_cause.items()),
        ]
        alarms = self.alarms
        ratio = self.alarm_ratio
        ratio_text = f" (유니버스 {self.universe_common:,} 보통주 중 {ratio:.2%})" if ratio is not None else ""
        lines.append(f"  경보(보통주 미조인): {len(alarms)}건{ratio_text}")
        for row in alarms[:alarm_limit]:
            lines.append(f"    ! {row.ticker} {row.name} ({row.market}) — {row.detail or row.cause}")
        if len(alarms) > alarm_limit:
            lines.append(f"    … 외 {len(alarms) - alarm_limit}건")
        if self.join is not None:
            payload = self.join.as_dict()
            verdict = "이내" if self.join.meets_threshold else "초과 — 조인 규칙을 고쳐야 한다"
            lines.append(
                f"  2단 조인(quotes↔master): {payload['total']}건 중 {payload['unmatched']}건 실패 = "
                f"{self.join.failure_rate:.2%} (문턱 {self.join.threshold:.2%} {verdict})"
            )
            if self.join.reasons:
                lines.append("    사유: " + " · ".join(f"{k} {v}" for k, v in self.join.reasons.items()))
        return lines


# ---------------------------------------------------------------------------
# 1단계 — 6자리 문자열 고정
# ---------------------------------------------------------------------------


def normalize_ticker(value: object) -> Tuple[Optional[str], str]:
    """``^[0-9A-Z]{6}$``로 고정한다. ``(ticker, '')`` 또는 ``(None, 사유)``."""

    if value is None:
        return None, "값 없음"
    text = str(value).strip().upper()
    if not text:
        return None, "빈 값"
    if TICKER_RE.match(text):
        return text, ""
    if text.startswith("KR") and len(text) >= 12:
        return None, f"ISIN(표준코드) 형식 — 단축코드가 아니다: {text}"
    if len(text) != 6:
        return None, f"6자리가 아니다({len(text)}자리): {text}"
    return None, f"허용되지 않는 문자: {text}"


def is_common_stock(row: MasterRow) -> bool:
    """``주권 & 보통주`` 1차 필터."""

    return row.secugrp_nm == "주권" and row.kind_stkcert_tp_nm == "보통주"


def _name_key(name: str) -> str:
    key = re.sub(r"\(.*?\)", "", name).replace(" ", "").upper()
    changed = True
    while changed:
        changed = False
        for suffix in _NAME_SUFFIXES:
            if key.endswith(suffix) and len(key) > len(suffix):
                key = key[: -len(suffix)]
                changed = True
    return key


def _business_days_between(start: date, end: date, calendar: Optional[KrxCalendar]) -> int:
    """``start``(포함)부터 ``end``(포함)까지의 거래일 수. 달력 미보장이면 평일로 센다."""

    if end < start:
        return 0
    if calendar is not None:
        known = calendar.trading_days(start, end)
        unknown = calendar.unknown_days(start, end)
        if not unknown:
            return len(known)
        # 일부라도 미보장이면 평일 계산으로 떨어진다(보수적).
    count = 0
    cursor = start
    while cursor <= end:
        if cursor.weekday() < 5:
            count += 1
        cursor += timedelta(days=1)
    return count


# ---------------------------------------------------------------------------
# 2~5단계 — 한 행 분류
# ---------------------------------------------------------------------------


def classify_master_row(
    row: MasterRow | Mapping[str, str],
    corp_index: Mapping[str, CorpEntry],
    *,
    as_of: date,
    calendar: Optional[KrxCalendar] = None,
    name_index: Optional[Mapping[str, Sequence[CorpEntry]]] = None,
    new_listing_business_days: int = 7,
) -> Classification:
    """마스터 한 행을 분류한다. 파이프라인 순서를 그대로 지킨다."""

    master = row if isinstance(row, MasterRow) else MasterRow.from_row(row)
    calendar = calendar or default_calendar()

    # 1) 6자리 문자열 고정 — 마스터에 6자리가 아니면 그 자체가 원인이다.
    if not TICKER_RE.match(master.isu_srt_cd):
        ticker, reason = normalize_ticker(master.isu_srt_cd)
        return Classification(
            ticker=ticker or master.isu_srt_cd,
            name=master.isu_nm,
            market=master.mkt_tp_nm,
            cause=TICKER_FORMAT,
            handling=EXCLUDE,
            isin=master.isu_cd,
            detail=reason,
        )
    ticker = master.isu_srt_cd

    # 3) corpCode exact match (파이프라인 3단계 — 필터보다 먼저 확인해도 결과는 같다)
    corp = corp_index.get(ticker)
    if corp is not None and corp.stock_code:
        return Classification(
            ticker=ticker,
            name=master.isu_nm,
            market=master.mkt_tp_nm,
            cause=MAPPED,
            handling=MAPPED,
            corp_code=corp.corp_code,
            isin=master.isu_cd,
            detail=corp.corp_name,
        )

    # 2) 주권 & 보통주 1차 필터
    if master.secugrp_nm and master.secugrp_nm not in ("주권",):
        return Classification(
            ticker=ticker,
            name=master.isu_nm,
            market=master.mkt_tp_nm,
            cause=NON_EQUITY_GROUP,
            handling=EXCLUDE,
            isin=master.isu_cd,
            detail=f"SECUGRP_NM={master.secugrp_nm} — 주권이 아니다",
        )
    if any(marker in (master.secugrp_nm or "") for marker in _NON_EQUITY_GROUPS):
        return Classification(
            ticker=ticker,
            name=master.isu_nm,
            market=master.mkt_tp_nm,
            cause=NON_EQUITY_GROUP,
            handling=EXCLUDE,
            isin=master.isu_cd,
            detail=f"SECUGRP_NM={master.secugrp_nm}",
        )

    # 4) 나머지 6유형 태깅 — 순서 고정: 외국법인·KDR → 우선주 → 스팩 → ETF → 신규상장
    if ticker.startswith("9"):
        return Classification(
            ticker=ticker,
            name=master.isu_nm,
            market=master.mkt_tp_nm,
            cause=FOREIGN_OR_KDR,
            handling=EXCLUDE,
            isin=master.isu_cd,
            detail="9로 시작하는 코드 — 외국법인·KDR(원주와 1:1이 아니다)",
        )
    if master.kind_stkcert_tp_nm and master.kind_stkcert_tp_nm != "보통주":
        return Classification(
            ticker=ticker,
            name=master.isu_nm,
            market=master.mkt_tp_nm,
            cause=PREFERRED_OR_CLASS,
            handling=EXCLUDE,
            isin=master.isu_cd,
            detail=f"KIND_STKCERT_TP_NM={master.kind_stkcert_tp_nm} — 법인당 1개(corp_code)와 대응하지 않는다",
        )
    upper_name = master.isu_nm.upper()
    if any(marker in upper_name for marker in _SPAC_MARKERS) or re.search(r"[A-Z]", ticker):
        return Classification(
            ticker=ticker,
            name=master.isu_nm,
            market=master.mkt_tp_nm,
            cause=SPAC_OR_ALPHANUMERIC,
            handling=EXCLUDE,
            isin=master.isu_cd,
            detail="스팩/영숫자 티커 — corpCode 반영이 늦고 유니버스 밖이다",
        )
    if any(marker.upper() in upper_name for marker in _FUND_MARKERS):
        return Classification(
            ticker=ticker,
            name=master.isu_nm,
            market=master.mkt_tp_nm,
            cause=ETF_ETN_RIGHTS,
            handling=EXCLUDE,
            isin=master.isu_cd,
            detail="ETF·ETN·신주인수권 등 — corp_code가 없다",
        )

    listed_on = master.listed_on
    if listed_on is not None and _business_days_between(listed_on, as_of, calendar) <= new_listing_business_days:
        return Classification(
            ticker=ticker,
            name=master.isu_nm,
            market=master.mkt_tp_nm,
            cause=NEW_LISTING_LAG,
            handling=RETRY,
            isin=master.isu_cd,
            detail=f"상장 {listed_on.isoformat()} — corpCode.xml 반영 전(다음 스냅샷에서 재시도)",
        )

    # 코드 변경 후보: 이름이 같은 법인이 다른 stock_code로 있으면 RELINK.
    if name_index:
        candidates = [entry for entry in name_index.get(_name_key(master.isu_nm), ()) if entry.stock_code]
        if candidates:
            candidate = candidates[0]
            return Classification(
                ticker=ticker,
                name=master.isu_nm,
                market=master.mkt_tp_nm,
                cause=UNMAPPED_UNKNOWN,
                handling=RELINK,
                corp_code=candidate.corp_code,
                isin=master.isu_cd,
                detail=(
                    f"이름 일치 법인 {candidate.corp_name}({candidate.corp_code})의 stock_code="
                    f"{candidate.stock_code} ≠ {ticker} — 코드 변경 여부 확인"
                ),
            )

    return Classification(
        ticker=ticker,
        name=master.isu_nm,
        market=master.mkt_tp_nm,
        cause=UNMAPPED_UNKNOWN,
        handling=RETRY,
        isin=master.isu_cd,
        detail="주권·보통주인데 corpCode에 없고 원인도 없다 — **경보**",
    )


def build_indices(entries: Iterable[CorpEntry]) -> Tuple[Dict[str, CorpEntry], Dict[str, List[CorpEntry]]]:
    """``stock_code → entry`` 와 ``이름키 → entry 목록``."""

    by_stock: Dict[str, CorpEntry] = {}
    by_name: Dict[str, List[CorpEntry]] = {}
    for entry in entries:
        if entry.stock_code:
            by_stock.setdefault(entry.stock_code, entry)
        if entry.corp_name:
            by_name.setdefault(_name_key(entry.corp_name), []).append(entry)
    return by_stock, by_name


def classify_unmapped(
    master_rows: Sequence[MasterRow | Mapping[str, str]],
    corp_entries: Iterable[CorpEntry | Mapping[str, object]],
    *,
    as_of: "date | str",
    calendar: Optional[KrxCalendar] = None,
    universe_total: Optional[int] = None,
    universe_common: Optional[int] = None,
    synthetic: bool = False,
    new_listing_business_days: int = 7,
) -> ClassificationTable:
    """마스터 행 묶음을 분류표로 만든다(조인된 행 포함)."""

    day = as_of if isinstance(as_of, date) else date.fromisoformat(str(as_of)[:10])
    entries = [
        entry if isinstance(entry, CorpEntry) else CorpEntry.from_dict(entry)  # type: ignore[arg-type]
        for entry in corp_entries
    ]
    by_stock, by_name = build_indices(entries)
    calendar = calendar or default_calendar()

    rows = [
        classify_master_row(
            row,
            by_stock,
            as_of=day,
            calendar=calendar,
            name_index=by_name,
            new_listing_business_days=new_listing_business_days,
        )
        for row in master_rows
    ]
    masters = [row if isinstance(row, MasterRow) else MasterRow.from_row(row) for row in master_rows]
    common_in_master = sum(1 for row in masters if is_common_stock(row))
    return ClassificationTable(
        as_of=day,
        rows=rows,
        universe_total=universe_total if universe_total is not None else len(masters),
        universe_common=universe_common if universe_common is not None else common_in_master,
        synthetic=synthetic,
    )


# ---------------------------------------------------------------------------
# ticker ↔ ISIN 유효기간 매핑
# ---------------------------------------------------------------------------


def ticker_isin_map(
    snapshots: Sequence[Tuple["date | str", Sequence[MasterRow | Mapping[str, str]]]],
) -> List[TickerIsin]:
    """날짜별 마스터 스냅샷에서 ``(ticker, isin, valid_from, valid_to)`` 구간을 만든다.

    단축코드는 재사용될 수 있으므로(11년 표본에서 재검사 대상) **날짜 구간**으로
    자른다. 같은 ticker의 ISIN이 바뀌면 구간을 나누고, 바뀌지 않으면 이어 붙인다.
    """

    ordered = sorted(
        ((day if isinstance(day, date) else date.fromisoformat(str(day)[:10])), rows)
        for day, rows in snapshots
    )
    current: Dict[str, TickerIsin] = {}
    result: List[TickerIsin] = []
    for day, rows in ordered:
        seen: Dict[str, str] = {}
        for row in rows:
            master = row if isinstance(row, MasterRow) else MasterRow.from_row(row)
            ticker, _ = normalize_ticker(master.isu_srt_cd)
            if ticker is None or not master.isu_cd:
                continue
            seen.setdefault(ticker, master.isu_cd)
        for ticker, isin in seen.items():
            existing = current.get(ticker)
            if existing is None:
                current[ticker] = TickerIsin(ticker=ticker, isin=isin, valid_from=day)
            elif existing.isin != isin:
                result.append(
                    TickerIsin(
                        ticker=ticker,
                        isin=existing.isin,
                        valid_from=existing.valid_from,
                        valid_to=day - timedelta(days=1),
                    )
                )
                current[ticker] = TickerIsin(ticker=ticker, isin=isin, valid_from=day)
    result.extend(current.values())
    return sorted(result, key=lambda item: (item.ticker, item.valid_from))


# ---------------------------------------------------------------------------
# quotes ↔ master 2단 조인
# ---------------------------------------------------------------------------


def join_quotes_to_master(
    quotes_rows: Sequence[Mapping[str, str]],
    master_rows: Sequence[MasterRow | Mapping[str, str]],
    *,
    as_of: "date | str",
    threshold: float = 0.005,
    sample_limit: int = 10,
) -> JoinResult:
    """시세의 6자리 코드를 마스터의 ``ISU_SRT_CD``로 받아 ``ISU_CD``(ISIN)를 붙인다.

    ``시세.ISU_CD → 마스터.ISU_SRT_CD → 마스터.ISU_CD`` — 열 이름이 같아도 코드
    체계가 다르므로 한 번에 조인하면 전부 실패한다(조이 F4).
    """

    day = as_of if isinstance(as_of, date) else date.fromisoformat(str(as_of)[:10])
    masters = [row if isinstance(row, MasterRow) else MasterRow.from_row(row) for row in master_rows]
    intervals = ticker_isin_map([(day, masters)])
    isin_by_ticker: Dict[str, str] = {}
    for interval in intervals:
        if interval.covers(day):
            isin_by_ticker[interval.ticker] = interval.isin

    result = JoinResult(threshold=threshold)
    for row in quotes_rows:
        result.total += 1
        ticker, reason = normalize_ticker(row.get("ISU_CD"))
        if ticker is None:
            result.unmatched += 1
            result.reasons["형식 오류"] = result.reasons.get("형식 오류", 0) + 1
            if len(result.samples) < sample_limit:
                result.samples.append(f"{row.get('ISU_CD')!r} — {reason}")
            continue
        if ticker in isin_by_ticker:
            result.joined += 1
        else:
            result.unmatched += 1
            result.reasons["마스터에 없음"] = result.reasons.get("마스터에 없음", 0) + 1
            if len(result.samples) < sample_limit:
                result.samples.append(f"{ticker} — 마스터에 단축코드 없음")
    return result


# ---------------------------------------------------------------------------
# 입력/출력
# ---------------------------------------------------------------------------


def load_master_json(path: "str | Path") -> Tuple[List[MasterRow], Dict[str, object]]:
    """``{"rows": [...], "universe": {...}, "synthetic": true}`` 또는 평범한 배열."""

    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(payload, list):
        return [MasterRow.from_row(row) for row in payload], {}
    rows = [MasterRow.from_row(row) for row in payload.get("rows", [])]
    meta = {key: value for key, value in payload.items() if key != "rows"}
    return rows, meta


def load_corp_json(path: "str | Path") -> List[CorpEntry]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    items = payload.get("corp_codes", payload) if isinstance(payload, dict) else payload
    return [CorpEntry.from_dict(item) for item in items]


def load_quotes_json(path: "str | Path") -> List[Dict[str, str]]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = payload.get("rows", payload) if isinstance(payload, dict) else payload
    return [{str(k): "" if v is None else str(v) for k, v in row.items()} for row in rows]


def write_table(table: ClassificationTable, path: "str | Path") -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    rows = table.to_rows()
    fields = ["ticker", "name", "market", "cause", "handling", "corp_code", "isin", "detail", "alarm"]
    with target.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return target


def read_store_rows(root: "str | Path", dataset: str, market: str, day: "str | date") -> List[Dict[str, str]]:
    """저장소 파티션에서 행을 읽는다(없으면 빈 목록 — 실데이터 모드용)."""

    try:
        from .store import SnapshotStore
    except ImportError:  # pragma: no cover
        from data.store import SnapshotStore  # type: ignore[no-redef]
    store = SnapshotStore(root)
    key = str(day)[:10]
    try:
        return store.read(dataset, market, key)
    except Exception:
        return []


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m data.unmapped",
        description="KRX↔OpenDART 미조인 자동 분류(이조이 파이프라인) — 오프라인 fixture/저장소 입력.",
    )
    parser.add_argument("--master", help="마스터 JSON(rows/universe/synthetic) 또는 KRX 응답 JSON")
    parser.add_argument("--corp", help="corpCode 항목 JSON({'corp_codes': [...]}) 또는 corpCode.xml(ZIP)")
    parser.add_argument("--quotes", help="시세 JSON(rows) — 2단 조인 실패율 계산")
    parser.add_argument("--as-of", dest="as_of", default=date.today().isoformat(), help="기준일 YYYY-MM-DD")
    parser.add_argument("--out", help="분류표 CSV 경로")
    parser.add_argument("--json-out", dest="json_out", help="분류표 JSON 경로(요약 포함)")
    parser.add_argument("--only-unmapped", action="store_true", help="미조인 행만 출력")
    parser.add_argument("--fail-on-alarm", action="store_true", help="경보가 있으면 종료 코드 3")
    parser.add_argument("--new-listing-days", type=int, default=7, help="신규상장 시차 기준 영업일(기본 7)")
    return parser


def _load_corp_entries(path: str) -> List[CorpEntry]:
    target = Path(path)
    if target.suffix.lower() == ".xml" or target.name.lower().startswith("corpcode"):
        mapping = parse_corp_codes(target.read_bytes())
        return [
            CorpEntry(corp_code=item.corp_code, corp_name=item.corp_name, stock_code=item.stock_code, modify_date=item.modify_date)
            for item in mapping.values()
        ]
    return load_corp_json(target)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.master or not args.corp:
        parser.error("--master 와 --corp 는 필수다(실데이터 모드도 같은 입력을 쓴다)")
        return 2

    try:
        masters, meta = load_master_json(args.master)
        corp_entries = _load_corp_entries(args.corp)
        as_of = date.fromisoformat(args.as_of)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"입력 오류: {exc}", file=sys.stderr)
        return 2

    table = classify_unmapped(
        masters,
        corp_entries,
        as_of=as_of,
        universe_total=int(meta.get("universe", {}).get("total", len(masters))),
        universe_common=int(meta.get("universe", {}).get("common", 0)) or None,
        synthetic=bool(meta.get("synthetic", False)),
        new_listing_business_days=args.new_listing_days,
    )
    if args.quotes:
        try:
            quotes = load_quotes_json(args.quotes)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(f"시세 입력 오류: {exc}", file=sys.stderr)
            return 2
        table.join = join_quotes_to_master(quotes, masters, as_of=as_of)

    if table.synthetic:
        print("⚠ 합성 fixture다 — 실제 미조인 109건 분류는 아직 미실행(집 PC 코드 목록 필요)")
    for line in table.summary_lines():
        print(line)

    if args.only_unmapped:
        table = ClassificationTable(
            as_of=table.as_of,
            rows=table.unmapped,
            universe_total=table.universe_total,
            universe_common=table.universe_common,
            synthetic=table.synthetic,
            join=table.join,
        )
    if args.out:
        print(f"분류표 CSV: {write_table(table, args.out)}")
    if args.json_out:
        payload = {
            "as_of": table.as_of.isoformat(),
            "synthetic": table.synthetic,
            "universe": {"total": table.universe_total, "common": table.universe_common},
            "summary": {"by_cause": table.by_cause, "by_handling": table.by_handling, "alarms": len(table.alarms)},
            "join": table.join.as_dict() if table.join else None,
            "rows": table.to_rows(),
        }
        target = Path(args.json_out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"분류표 JSON: {target}")

    if args.fail_on_alarm and table.alarms:
        print(f"경보 {len(table.alarms)}건 — 종료 코드 3", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
