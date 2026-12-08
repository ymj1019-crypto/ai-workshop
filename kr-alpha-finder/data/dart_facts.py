"""DART 원문(``document.xml``) → ``dart_filing_fact`` 정량 fact.

AF-G0 2순위 구현(무극이 설계 §3.2.2·§3.6). 정량은 **원문 파싱**이어야 한다.
OpenDART가 필드로 주는 것은 재무제표·공시목록·원문 ZIP뿐이고, 계약금액·상대방·
기간은 원문 안에만 있다. 제목만으로 호재·악재를 단정하지 않는다.

이 모듈이 고정하는 계약

* ``fact_type`` **enum 11행(값 12개 — ``CB``·``BW``가 한 행)**. 자유 문자열 금지.
* **파싱 실패도 저장한다**(``fact_status=UNPARSED``). 지우면 "공시가 없었다"와
  "못 읽었다"가 같아진다.
* **``NA:PENDING``과 ``NA:NO_NOBODY``를 구분한다** — 전자는 금액 미공개,
  후자는 공시 0건(값 0)이다.
* **중복 집계 금지** — ``BUYBACK_DECIDE``와 ``BUYBACK_RESULT``는 같은 사건이다.
  창 안에 둘 다 있으면 결과를 쓰고 결정을 버린다. 결정만 있으면
  ``BUYBACK_UNFILLED``를 남긴다.
* **``locator``를 남긴다** — 표 번호·행 번호. 파서가 바뀌어도 같은 값을 다시
  찾을 수 있어야 한다.

HTML은 표준 라이브러리 ``html.parser``로만 읽는다(외부 의존성 없음).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time
from html.parser import HTMLParser
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .dart_fin import amount_with_mult, parse_amount

try:  # 패키지로 쓸 때
    from .dart_ledger import KST
except ImportError:  # pragma: no cover - 직접 실행
    from dart_ledger import KST  # type: ignore[no-redef]

__all__ = [
    "FACT_TYPES",
    "FACT_TYPE_RULES",
    "FACT_REQUIRED_FIELDS",
    "NA_REASONS",
    "DART_FACT_COLUMNS",
    "FactRow",
    "Table",
    "extract_tables",
    "plain_text",
    "detect_fact_type",
    "parse_document_facts",
    "facts_of",
    "sum_contracts",
    "dedupe_buybacks",
    "segment_history",
]

#: ``fact_type`` enum — 11행, 값은 12개(``CB``·``BW``가 한 행).
FACT_TYPES: Tuple[str, ...] = (
    "CONTRACT_NEW", "CONTRACT_CANCEL", "BUYBACK_DECIDE", "BUYBACK_RESULT",
    "SHARE_CANCEL", "DIVIDEND", "CB", "BW", "RIGHTS_OFFERING", "FACILITY",
    "STAKE_INVEST", "SEGMENT_REV",
)

#: 제목 정규식 → fact_type. **순서 고정**(해지가 체결보다 먼저 걸러져야 한다).
FACT_TYPE_RULES: Tuple[Tuple[str, str], ...] = (
    ("CONTRACT_CANCEL", r"단일판매\s*[ㆍ·.]?\s*공급계약\s*해지"),
    ("CONTRACT_NEW", r"단일판매\s*[ㆍ·.]?\s*공급계약\s*체결"),
    ("BUYBACK_DECIDE", r"자기주식\s*취득\s*결정"),
    ("BUYBACK_RESULT", r"자기주식\s*취득\s*결과\s*보고서"),
    ("SHARE_CANCEL", r"주식\s*소각"),
    ("DIVIDEND", r"현금\s*[ㆍ·.]?\s*현물\s*배당\s*결정"),
    ("CB", r"전환사채권?\s*발행\s*결정"),
    ("BW", r"신주인수권부사채권?\s*발행\s*결정"),
    ("RIGHTS_OFFERING", r"유상증자\s*결정"),
    ("FACILITY", r"신규\s*시설\s*투자"),
    ("STAKE_INVEST", r"타법인\s*주식\s*및\s*출자\s*증권\s*취득\s*결정"),
    ("SEGMENT_REV", r"사업보고서"),
)

#: fact가 성립하려면 있어야 하는 필드(값이 ``None``이면 그 fact는 ``PARTIAL``).
FACT_REQUIRED_FIELDS: Mapping[str, Tuple[str, ...]] = {
    "CONTRACT_NEW": ("amount", "period_end", "counterparty_rel"),
    "CONTRACT_CANCEL": ("amount",),
    "BUYBACK_DECIDE": ("amount_or_shares",),
    "BUYBACK_RESULT": ("shares",),
    "SHARE_CANCEL": ("shares",),
    "DIVIDEND": ("amount",),
    "CB": ("amount", "conversion_price", "maturity"),
    "BW": ("amount", "conversion_price", "maturity"),
    "RIGHTS_OFFERING": ("amount_or_shares",),
    "FACILITY": ("amount", "purpose", "period_end"),
    "STAKE_INVEST": ("amount",),
    "SEGMENT_REV": ("segment_name", "segment_revenue"),
}

#: 적용 가능 사유 enum. ``NA:NO_NOBODY``(값 0)와 ``NA:PENDING``(None)이 핵심이다.
NA_REASONS: Tuple[str, ...] = (
    "NA:NO_REV", "NA:FIN_HOLDING", "NA:NO_NOBODY", "NA:NO_EQUITY_MARCAP",
    "NA:NO_SEGMENT", "NA:NO_SHARES", "NA:NO_CORP_CODE", "NA:PENDING",
)

DART_FACT_COLUMNS: Tuple[str, ...] = (
    "rcept_no", "ticker", "fact_type", "amount", "amount_ratio_ref", "shares",
    "period_start", "period_end", "counterparty_rel", "conversion_price",
    "maturity", "purpose", "segment_name", "segment_revenue", "locator",
    "parse_confidence", "fact_status", "model_version",
)

_AMOUNT_RATIO_REF: Mapping[str, str] = {
    "CONTRACT_NEW": "REVENUE",
    "CONTRACT_CANCEL": "REVENUE",
    "DIVIDEND": "MARCAP",
    "BUYBACK_DECIDE": "MARCAP",
    "BUYBACK_RESULT": "MARCAP",
    "SHARE_CANCEL": "SHARES",
    "CB": "MARCAP",
    "BW": "MARCAP",
    "RIGHTS_OFFERING": "SHARES",
    "FACILITY": "NONE",
    "STAKE_INVEST": "NONE",
    "SEGMENT_REV": "REVENUE",
}

PURPOSES: Tuple[str, ...] = ("FACILITY", "OPERATION", "DEBT", "MNA", "OTHER", "UNDISCLOSED")
COUNTERPARTY_RELS: Tuple[str, ...] = ("RELATED", "UNRELATED", "UNDISCLOSED")

_PURPOSE_WORDS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("FACILITY", ("시설", "공장", "설비", "생산능력")),
    ("OPERATION", ("운영", "영업", "운전")),
    ("DEBT", ("채무", "차입", "상환")),
    ("MNA", ("인수", "합병", "지분")),
)

_DATE_RE = re.compile(r"(\d{4})[.\-/년]\s*(\d{1,2})[.\-/월]\s*(\d{1,2})")
_RELATED_WORDS = ("계열회사", "관계회사", "특수관계", "최대주주", "임원", "친족")


class DartFactError(ValueError):
    """fact 행이 계약을 어겼다."""


# ---------------------------------------------------------------------------
# HTML → 표
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Table:
    """표 하나. ``rows``는 셀 문자열의 2차원 배열이고 ``caption``은 앞선 제목."""

    index: int
    caption: str
    rows: Tuple[Tuple[str, ...], ...]

    def flat(self) -> str:
        return " ".join(" ".join(row) for row in self.rows)


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: List[Table] = []
        self._rows: List[List[str]] = []
        self._row: Optional[List[str]] = None
        self._cell: Optional[List[str]] = None
        self._caption: List[str] = []
        self._current_caption = ""
        self.text_parts: List[str] = []

    # -- html.parser ----------------------------------------------------
    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag == "table":
            self._rows = []
            self._current_caption = " ".join(self._caption[-3:]).strip()
        elif tag == "tr":
            self._row = []
        elif tag in ("td", "th"):
            self._cell = []
        elif tag in ("p", "div", "br", "h1", "h2", "h3", "h4", "li"):
            self.text_parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in ("td", "th") and self._cell is not None:
            text = re.sub(r"\s+", " ", "".join(self._cell)).strip()
            if self._row is not None:
                self._row.append(text)
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if any(cell for cell in self._row):
                self._rows.append(self._row)
            self._row = None
        elif tag == "table":
            if self._rows:
                self.tables.append(
                    Table(
                        index=len(self.tables),
                        caption=self._current_caption,
                        rows=tuple(tuple(r) for r in self._rows),
                    )
                )
            self._rows = []

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)
        else:
            text = re.sub(r"\s+", " ", data).strip()
            if text:
                self._caption.append(text)
                self.text_parts.append(text)


def extract_tables(html: str) -> List[Table]:
    parser = _TableParser()
    parser.feed(html)
    parser.close()
    return parser.tables


def plain_text(html: str) -> str:
    parser = _TableParser()
    parser.feed(html)
    parser.close()
    return re.sub(r"\s+", " ", " ".join(parser.text_parts)).strip()


# ---------------------------------------------------------------------------
# 셀 값 찾기
# ---------------------------------------------------------------------------

def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def _find_label_value(
    table: Table,
    labels: Sequence[str],
) -> Optional[Tuple[int, int, str, str]]:
    """표에서 ``(행, 열, 라벨 셀, 값 셀)``. 라벨 오른쪽 첫 비어있지 않은 셀."""

    wanted = [_norm(label) for label in labels]
    for r_i, row in enumerate(table.rows):
        for c_i, cell in enumerate(row):
            flat = _norm(cell)
            for label in wanted:
                if label and label in flat:
                    # 같은 셀에 "라벨 값"이 같이 있을 수 있다.
                    tail = flat.split(label, 1)[1].lstrip(":：")
                    if tail and re.search(r"\d", tail):
                        return r_i, c_i, cell, tail
                    for nxt in row[c_i + 1:]:
                        if nxt.strip():
                            return r_i, c_i, cell, nxt
    return None


def _find_all_label_values(table: Table, labels: Sequence[str]) -> List[Tuple[int, str, str]]:
    found: List[Tuple[int, str, str]] = []
    wanted = [_norm(label) for label in labels]
    for r_i, row in enumerate(table.rows):
        for c_i, cell in enumerate(row):
            flat = _norm(cell)
            if any(label and label in flat for label in wanted):
                for nxt in row[c_i + 1:]:
                    if nxt.strip():
                        found.append((r_i, cell, nxt))
                        break
    return found


def _parse_date(text: str) -> Optional[date]:
    match = _DATE_RE.search(str(text or ""))
    if not match:
        return None
    year, month, day = (int(g) for g in match.groups())
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _parse_period(text: str) -> Tuple[Optional[date], Optional[date]]:
    dates = [_parse_date(m.group(0)) for m in _DATE_RE.finditer(str(text or ""))]
    dates = [d for d in dates if d]
    if not dates:
        return None, None
    if len(dates) == 1:
        return dates[0], dates[0]
    return dates[0], dates[-1]


def _counterparty_rel(text: str) -> str:
    raw = str(text or "").strip()
    if not raw or raw in ("-", "—", "미공개", "해당없음"):
        return "UNDISCLOSED"
    if any(word in raw for word in _RELATED_WORDS):
        return "RELATED"
    return "UNRELATED"


def _purpose(text: str) -> str:
    raw = str(text or "")
    for purpose, words in _PURPOSE_WORDS:
        if any(word in raw for word in words):
            return purpose
    return "UNDISCLOSED" if not raw.strip() or raw.strip() == "-" else "OTHER"


_UNDISCLOSED_WORDS = ("유보", "미공개", "영업비밀", "비공개", "공개하지 않")


def _looks_undisclosed(text: str) -> bool:
    return any(word in str(text or "") for word in _UNDISCLOSED_WORDS)


# ---------------------------------------------------------------------------
# fact row
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FactRow:
    rcept_no: str
    ticker: str
    fact_type: str
    amount: Optional[float] = None
    shares: Optional[int] = None
    period_start: Optional[date] = None
    period_end: Optional[date] = None
    counterparty_rel: str = ""
    conversion_price: Optional[float] = None
    maturity: Optional[date] = None
    purpose: str = ""
    segment_name: str = ""
    segment_revenue: Optional[float] = None
    locator: str = ""
    parse_confidence: float = 0.0
    fact_status: str = "UNPARSED"
    model_version: str = "dart-fact-v1"
    flags: Tuple[str, ...] = field(default=(), compare=False)

    @property
    def amount_ratio_ref(self) -> str:
        return _AMOUNT_RATIO_REF.get(self.fact_type, "NONE")

    def row(self) -> Dict[str, str]:
        if self.fact_type not in FACT_TYPES:
            raise DartFactError(f"fact_type이 enum 밖이다: {self.fact_type!r}")
        if self.fact_status not in ("PARSED", "PARTIAL", "UNDISCLOSED", "UNPARSED"):
            raise DartFactError(f"fact_status 오류: {self.fact_status!r}")
        if self.counterparty_rel and self.counterparty_rel not in COUNTERPARTY_RELS:
            raise DartFactError(f"counterparty_rel 오류: {self.counterparty_rel!r}")
        if self.purpose and self.purpose not in PURPOSES:
            raise DartFactError(f"purpose 오류: {self.purpose!r}")

        def num(value: Optional[float]) -> str:
            return "" if value is None else repr(float(value))

        return {
            "rcept_no": self.rcept_no,
            "ticker": self.ticker,
            "fact_type": self.fact_type,
            "amount": num(self.amount),
            "amount_ratio_ref": self.amount_ratio_ref,
            "shares": "" if self.shares is None else str(int(self.shares)),
            "period_start": "" if self.period_start is None else self.period_start.isoformat(),
            "period_end": "" if self.period_end is None else self.period_end.isoformat(),
            "counterparty_rel": self.counterparty_rel,
            "conversion_price": num(self.conversion_price),
            "maturity": "" if self.maturity is None else self.maturity.isoformat(),
            "purpose": self.purpose,
            "segment_name": self.segment_name,
            "segment_revenue": num(self.segment_revenue),
            "locator": self.locator,
            "parse_confidence": repr(float(self.parse_confidence)),
            "fact_status": self.fact_status,
            "model_version": self.model_version,
        }

    def payload(self) -> Dict[str, object]:
        return {
            "rcept_no": self.rcept_no,
            "ticker": self.ticker,
            "fact_type": self.fact_type,
            "amount": self.amount,
            "shares": self.shares,
            "period_end": None if self.period_end is None else self.period_end.isoformat(),
            "fact_status": self.fact_status,
            "flags": list(self.flags),
        }


def detect_fact_type(report_nm: str) -> Optional[str]:
    """제목 → ``fact_type``. 모르는 제목은 ``None``(억지 분류 금지)."""

    text = str(report_nm or "")
    for fact_type, pattern in FACT_TYPE_RULES:
        if re.search(pattern, text):
            return fact_type
    return None


def _status_and_confidence(fact_type: str, values: Mapping[str, object], table_found: bool) -> Tuple[str, float]:
    required = FACT_REQUIRED_FIELDS.get(fact_type, ())
    present = 0
    for name in required:
        if name == "amount_or_shares":
            ok = values.get("amount") is not None or values.get("shares") is not None
        else:
            ok = values.get(name) not in (None, "", 0)
        present += 1 if ok else 0
    confidence = (present / len(required)) if required else 0.0
    if not table_found:
        return "UNPARSED", 0.0
    if present == len(required):
        return "PARSED", 1.0
    if present:
        return "PARTIAL", confidence
    return "UNPARSED", confidence


def _amount_or_undisclosed(table: Table, labels: Sequence[str]) -> Tuple[Optional[float], bool, str]:
    found = _find_label_value(table, labels)
    if found is None:
        return None, _looks_undisclosed(table.flat()), ""
    r_i, c_i, _, value = found
    amount, _mult = amount_with_mult(value)
    if amount is None and _looks_undisclosed(value):
        return None, True, f"table:{table.index}/row:{r_i}/col:{c_i}"
    return amount, False, f"table:{table.index}/row:{r_i}/col:{c_i}"


def parse_document_facts(
    html: str,
    *,
    rcept_no: str,
    ticker: str,
    fact_type: str,
    model_version: str = "dart-fact-v1",
) -> List[FactRow]:
    """원문 HTML에서 ``fact_type`` 하나의 fact 행을 만든다(``SEGMENT_REV``는 N행)."""

    if fact_type not in FACT_TYPES:
        raise DartFactError(f"fact_type이 enum 밖이다: {fact_type!r}")
    tables = extract_tables(html)
    resolver = _RESOLVERS.get(fact_type)
    if resolver is None:  # pragma: no cover - enum 전수
        raise DartFactError(f"파서가 없는 fact_type: {fact_type}")
    rows = resolver(tables, rcept_no, ticker, model_version)
    if not rows:
        rows = [
            FactRow(
                rcept_no=rcept_no,
                ticker=ticker,
                fact_type=fact_type,
                fact_status="UNPARSED",
                locator="no_table",
                model_version=model_version,
            )
        ]
    return rows


def _base(rcept_no: str, ticker: str, fact_type: str, model_version: str) -> Dict[str, object]:
    return {
        "rcept_no": rcept_no,
        "ticker": ticker,
        "fact_type": fact_type,
        "model_version": model_version,
    }


# -- 개별 파서 ---------------------------------------------------------------

def _parse_contract(tables, rcept_no, ticker, model_version, *, cancel: bool) -> List[FactRow]:
    fact_type = "CONTRACT_CANCEL" if cancel else "CONTRACT_NEW"
    out: List[FactRow] = []
    for table in tables:
        flat = _norm(table.flat())
        if "계약" not in flat:
            continue
        amount, undisclosed, locator = _amount_or_undisclosed(
            table, ("계약금액", "공급금액", "매출액대비")
        )
        period = _find_label_value(table, ("계약기간", "공급기간", "계약의기간"))
        start = end = None
        if period is not None:
            start, end = _parse_period(period[3])
        rel_cell = _find_label_value(table, ("회사와의관계", "회사와의관계", "관계"))
        rel = _counterparty_rel(rel_cell[3]) if rel_cell else "UNDISCLOSED"
        values = {"amount": amount, "period_end": end, "counterparty_rel": rel}
        status, confidence = _status_and_confidence(fact_type, values, True)
        flags: List[str] = []
        if undisclosed:
            flags.append("UNDISCLOSED_AMT")
            status, confidence = "UNDISCLOSED", 0.0
        out.append(
            FactRow(
                rcept_no=rcept_no, ticker=ticker, fact_type=fact_type,
                amount=amount, period_start=start, period_end=end,
                counterparty_rel=rel, locator=locator or f"table:{table.index}",
                parse_confidence=confidence, fact_status=status,
                model_version=model_version, flags=tuple(flags),
            )
        )
        break
    return out


def _parse_buyback(tables, rcept_no, ticker, model_version, *, result: bool) -> List[FactRow]:
    fact_type = "BUYBACK_RESULT" if result else "BUYBACK_DECIDE"
    amount_labels = ("취득금액", "취득예정금액", "매입금액")
    share_labels = ("취득주식수", "취득예정주식수", "주식수")
    for table in tables:
        if "자기주식" not in _norm(table.flat()) and "취득" not in _norm(table.flat()):
            continue
        amount, undisclosed, locator = _amount_or_undisclosed(table, amount_labels)
        share_cell = _find_label_value(table, share_labels)
        shares = None
        if share_cell is not None:
            parsed = parse_amount(share_cell[3])
            shares = int(parsed) if parsed is not None else None
        values = {"amount": amount, "shares": shares}
        status, confidence = _status_and_confidence(fact_type, values, True)
        flags = ("UNDISCLOSED_AMT",) if undisclosed else ()
        if undisclosed:
            status, confidence = "UNDISCLOSED", 0.0
        return [
            FactRow(
                rcept_no=rcept_no, ticker=ticker, fact_type=fact_type,
                amount=amount, shares=shares, locator=locator or f"table:{table.index}",
                parse_confidence=confidence, fact_status=status,
                model_version=model_version, flags=flags,
            )
        ]
    return []


def _parse_share_cancel(tables, rcept_no, ticker, model_version) -> List[FactRow]:
    for table in tables:
        flat = _norm(table.flat())
        if "소각" not in flat:
            continue
        share_cell = _find_label_value(table, ("소각주식수", "소각할주식수", "주식수"))
        shares = None
        if share_cell is not None:
            parsed = parse_amount(share_cell[3])
            shares = int(parsed) if parsed is not None else None
        amount, _, locator = _amount_or_undisclosed(table, ("소각금액", "소각예정금액"))
        values = {"shares": shares}
        status, confidence = _status_and_confidence("SHARE_CANCEL", values, True)
        return [
            FactRow(
                rcept_no=rcept_no, ticker=ticker, fact_type="SHARE_CANCEL",
                shares=shares, amount=amount, locator=locator or f"table:{table.index}",
                parse_confidence=confidence, fact_status=status,
                model_version=model_version,
            )
        ]
    return []


def _parse_dividend(tables, rcept_no, ticker, model_version) -> List[FactRow]:
    for table in tables:
        flat = _norm(table.flat())
        if "배당" not in flat:
            continue
        amount, undisclosed, locator = _amount_or_undisclosed(
            table, ("배당금총액", "현금배당총액", "배당총액")
        )
        dps_cell = _find_label_value(table, ("주당배당금", "주당현금배당금"))
        dps = parse_amount(dps_cell[3]) if dps_cell else None
        values = {"amount": amount}
        status, confidence = _status_and_confidence("DIVIDEND", values, True)
        flags = ("UNDISCLOSED_AMT",) if undisclosed else ()
        if undisclosed:
            status, confidence = "UNDISCLOSED", 0.0
        return [
            FactRow(
                rcept_no=rcept_no, ticker=ticker, fact_type="DIVIDEND",
                amount=amount,
                # ``shares`` 필드는 DPS(주당 배당금)를 담는다 — 원 스펙의 재사용.
                shares=int(dps) if dps is not None else None,
                locator=locator or f"table:{table.index}",
                parse_confidence=confidence, fact_status=status,
                model_version=model_version, flags=flags,
            )
        ]
    return []


def _parse_bond(tables, rcept_no, ticker, model_version, *, bw: bool) -> List[FactRow]:
    fact_type = "BW" if bw else "CB"
    for table in tables:
        flat = _norm(table.flat())
        if "사채" not in flat:
            continue
        amount, undisclosed, locator = _amount_or_undisclosed(
            table, ("권면총액", "사채의권면총액", "발행총액")
        )
        price_cell = _find_label_value(table, ("전환가액", "행사가액"))
        price = parse_amount(price_cell[3]) if price_cell else None
        maturity_cell = _find_label_value(table, ("사채만기일", "만기일"))
        maturity = _parse_date(maturity_cell[3]) if maturity_cell else None
        values = {"amount": amount, "conversion_price": price, "maturity": maturity}
        status, confidence = _status_and_confidence(fact_type, values, True)
        flags = ("UNDISCLOSED_AMT",) if undisclosed else ()
        if undisclosed:
            status, confidence = "UNDISCLOSED", 0.0
        return [
            FactRow(
                rcept_no=rcept_no, ticker=ticker, fact_type=fact_type,
                amount=amount, conversion_price=price, maturity=maturity,
                locator=locator or f"table:{table.index}",
                parse_confidence=confidence, fact_status=status,
                model_version=model_version, flags=flags,
            )
        ]
    return []


def _parse_rights(tables, rcept_no, ticker, model_version) -> List[FactRow]:
    for table in tables:
        flat = _norm(table.flat())
        if "신주" not in flat and "유상증자" not in flat:
            continue
        amount, undisclosed, locator = _amount_or_undisclosed(
            table, ("모집총액", "발행총액", "납입금액")
        )
        share_cell = _find_label_value(table, ("신주발행주식수", "발행주식수", "주식수"))
        shares = None
        if share_cell is not None:
            parsed = parse_amount(share_cell[3])
            shares = int(parsed) if parsed is not None else None
        values = {"amount": amount, "shares": shares}
        status, confidence = _status_and_confidence("RIGHTS_OFFERING", values, True)
        flags = ("UNDISCLOSED_AMT",) if undisclosed else ()
        return [
            FactRow(
                rcept_no=rcept_no, ticker=ticker, fact_type="RIGHTS_OFFERING",
                amount=amount, shares=shares, locator=locator or f"table:{table.index}",
                parse_confidence=confidence, fact_status=status,
                model_version=model_version, flags=flags,
            )
        ]
    return []


def _parse_facility(tables, rcept_no, ticker, model_version) -> List[FactRow]:
    for table in tables:
        flat = _norm(table.flat())
        if "투자" not in flat:
            continue
        amount, undisclosed, locator = _amount_or_undisclosed(
            table, ("투자금액", "투자예정금액", "시설투자금액")
        )
        purpose_cell = _find_label_value(table, ("투자목적", "투자목적및내용"))
        purpose = _purpose(purpose_cell[3]) if purpose_cell else "UNDISCLOSED"
        period = _find_label_value(table, ("투자기간", "투자기간및일정"))
        start, end = _parse_period(period[3]) if period else (None, None)
        values = {"amount": amount, "purpose": purpose, "period_end": end}
        status, confidence = _status_and_confidence("FACILITY", values, True)
        flags = ("UNDISCLOSED_AMT",) if undisclosed else ()
        return [
            FactRow(
                rcept_no=rcept_no, ticker=ticker, fact_type="FACILITY",
                amount=amount, purpose=purpose, period_start=start, period_end=end,
                locator=locator or f"table:{table.index}",
                parse_confidence=confidence, fact_status=status,
                model_version=model_version, flags=flags,
            )
        ]
    return []


def _parse_stake(tables, rcept_no, ticker, model_version) -> List[FactRow]:
    for table in tables:
        flat = _norm(table.flat())
        if "출자" not in flat and "취득" not in flat:
            continue
        amount, undisclosed, locator = _amount_or_undisclosed(
            table, ("취득금액", "출자금액", "취득예정금액")
        )
        share_cell = _find_label_value(table, ("취득주식수", "주식수"))
        shares = None
        if share_cell is not None:
            parsed = parse_amount(share_cell[3])
            shares = int(parsed) if parsed is not None else None
        values = {"amount": amount}
        status, confidence = _status_and_confidence("STAKE_INVEST", values, True)
        flags = ("UNDISCLOSED_AMT",) if undisclosed else ()
        return [
            FactRow(
                rcept_no=rcept_no, ticker=ticker, fact_type="STAKE_INVEST",
                amount=amount, shares=shares, purpose="MNA",
                locator=locator or f"table:{table.index}",
                parse_confidence=confidence, fact_status=status,
                model_version=model_version, flags=flags,
            )
        ]
    return []


def _parse_segments(tables, rcept_no, ticker, model_version) -> List[FactRow]:
    """부문 매출 표 → 부문별 ``SEGMENT_REV`` 행.

    표 머리글에 ``부문``과 ``매출``이 함께 있는 표만 받는다(오탐 방지).
    """

    out: List[FactRow] = []
    for table in tables:
        head = _norm(" ".join(table.rows[0])) if table.rows else ""
        if "부문" not in head or "매출" not in head:
            continue
        for r_i, row in enumerate(table.rows[1:], start=1):
            if len(row) < 2:
                continue
            name = row[0].strip()
            if not name or _norm(name) in ("합계", "계", "총계", "소계"):
                continue
            value = parse_amount(row[1])
            if value is None:
                continue
            value, _mult = amount_with_mult(row[1])
            out.append(
                FactRow(
                    rcept_no=rcept_no, ticker=ticker, fact_type="SEGMENT_REV",
                    segment_name=name, segment_revenue=value,
                    locator=f"table:{table.index}/row:{r_i}",
                    parse_confidence=1.0, fact_status="PARSED",
                    model_version=model_version,
                )
            )
        if out:
            break
    return out


_RESOLVERS = {
    "CONTRACT_NEW": lambda t, r, k, m: _parse_contract(t, r, k, m, cancel=False),
    "CONTRACT_CANCEL": lambda t, r, k, m: _parse_contract(t, r, k, m, cancel=True),
    "BUYBACK_DECIDE": lambda t, r, k, m: _parse_buyback(t, r, k, m, result=False),
    "BUYBACK_RESULT": lambda t, r, k, m: _parse_buyback(t, r, k, m, result=True),
    "SHARE_CANCEL": _parse_share_cancel,
    "DIVIDEND": _parse_dividend,
    "CB": lambda t, r, k, m: _parse_bond(t, r, k, m, bw=False),
    "BW": lambda t, r, k, m: _parse_bond(t, r, k, m, bw=True),
    "RIGHTS_OFFERING": _parse_rights,
    "FACILITY": _parse_facility,
    "STAKE_INVEST": _parse_stake,
    "SEGMENT_REV": _parse_segments,
}


# ---------------------------------------------------------------------------
# fact 집계 (PIT 창)
# ---------------------------------------------------------------------------

def facts_of(facts: Iterable[Mapping[str, str]], fact_type: str) -> List[Dict[str, str]]:
    return [dict(f) for f in facts if str(f.get("fact_type", "")) == fact_type]


def _float(value: object) -> Optional[float]:
    if value is None or str(value).strip() == "":
        return None
    try:
        return float(str(value))
    except ValueError:
        return None


def sum_contracts(
    facts: Sequence[Mapping[str, str]],
    *,
    start_exclusive: date,
    end_inclusive: date,
    available_by_rcept: Mapping[str, datetime],
    equity_by_ticker: Optional[Mapping[str, Optional[float]]] = None,
    marcap_by_ticker: Optional[Mapping[str, Optional[float]]] = None,
    small_filter_ratio: float = 0.05,
) -> Tuple[float, Dict[str, object]]:
    """계약 합계(신규 − 해지)와 감사 정보.

    - 창은 **``(start_exclusive, end_inclusive]``** — 양끝 표기를 고정한다.
    - 소액 필터: ``amount < 0.05 × equity``. ``equity``가 없으면 **시총 5%**로
      대체하고 ``CONTRACT_FILTER:MARCAP`` 플래그를 남긴다. 둘 다 없으면
      ``NA:NO_EQUITY_MARCAP``.
    - **음수를 0으로 자르지 않는다** — 음수는 "순취소"라는 사실이다.
    - ``fact_status``가 ``UNPARSED``인 행은 합계에 넣지 않고 건수를 보고한다.
    """

    total = 0.0
    used = 0
    excluded_small = 0
    unparsed = 0
    pending = 0
    flags: List[str] = []
    window_lo = datetime.combine(start_exclusive, datetime.min.time(), tzinfo=KST)
    window_hi = datetime.combine(end_inclusive, datetime.max.time(), tzinfo=KST)
    for fact in facts:
        fact_type = str(fact.get("fact_type", ""))
        if fact_type not in ("CONTRACT_NEW", "CONTRACT_CANCEL"):
            continue
        rcept_no = str(fact.get("rcept_no", ""))
        moment = available_by_rcept.get(rcept_no)
        if moment is None:
            continue
        if not (window_lo < moment <= window_hi):
            continue
        status = str(fact.get("fact_status", "PARSED"))
        if status == "UNPARSED":
            unparsed += 1
            continue
        if status == "UNDISCLOSED":
            pending += 1
            continue
        amount = _float(fact.get("amount"))
        if amount is None:
            pending += 1
            continue
        ticker = str(fact.get("ticker", ""))
        threshold = None
        basis = ""
        equity = (equity_by_ticker or {}).get(ticker)
        if equity is not None and equity > 0:
            threshold, basis = small_filter_ratio * equity, "EQUITY"
        else:
            marcap = (marcap_by_ticker or {}).get(ticker)
            if marcap is not None and marcap > 0:
                threshold, basis = small_filter_ratio * marcap, "MARCAP"
                if "CONTRACT_FILTER:MARCAP" not in flags:
                    flags.append("CONTRACT_FILTER:MARCAP")
        if threshold is None:
            if "NA:NO_EQUITY_MARCAP" not in flags:
                flags.append("NA:NO_EQUITY_MARCAP")
            continue
        if abs(amount) < threshold:
            excluded_small += 1
            continue
        total += amount if fact_type == "CONTRACT_NEW" else -amount
        used += 1
    audit = {
        "used": used,
        "excluded_small": excluded_small,
        "unparsed": unparsed,
        "pending": pending,
        "filter_basis": basis if used else "",
        "flags": tuple(flags),
    }
    return total, audit


def dedupe_buybacks(facts: Sequence[Mapping[str, str]]) -> Tuple[List[Dict[str, str]], Tuple[str, ...]]:
    """``BUYBACK_DECIDE``와 ``BUYBACK_RESULT``의 중복 집계 금지.

    같은 종목·같은 연도(``rcept_no`` 앞 4자리)에 결과가 있으면 결정을 버린다.
    결정만 있으면 ``BUYBACK_UNFILLED``를 남긴다.
    """

    results = {(str(f.get("ticker", "")), str(f.get("rcept_no", ""))[:4])
               for f in facts if str(f.get("fact_type", "")) == "BUYBACK_RESULT"}
    kept: List[Dict[str, str]] = []
    flags: List[str] = []
    for fact in facts:
        fact_type = str(fact.get("fact_type", ""))
        if fact_type == "BUYBACK_DECIDE":
            key = (str(fact.get("ticker", "")), str(fact.get("rcept_no", ""))[:4])
            if key in results:
                flags.append("BUYBACK_DECIDE_DROPPED")
                continue
            flags.append("BUYBACK_UNFILLED")
        kept.append(dict(fact))
    return kept, tuple(dict.fromkeys(flags))


def segment_history(
    facts: Sequence[Mapping[str, str]],
) -> Dict[str, Dict[str, Dict[str, float]]]:
    """``ticker → rcept_no → {부문명: 매출}`` — L1·L2 판정용."""

    out: Dict[str, Dict[str, Dict[str, float]]] = {}
    for fact in facts:
        if str(fact.get("fact_type", "")) != "SEGMENT_REV":
            continue
        ticker = str(fact.get("ticker", ""))
        rcept_no = str(fact.get("rcept_no", ""))
        name = str(fact.get("segment_name", "")).strip()
        value = _float(fact.get("segment_revenue"))
        if not name or value is None:
            continue
        out.setdefault(ticker, {}).setdefault(rcept_no, {})[name] = value
    return out
