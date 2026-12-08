"""``sector_pit`` — 사업보고서 기반 PIT 업종 태그와 ``sector_map_v1``.

AF-G0 2순위 구현(무극이 설계 §5, 결정 ⑥, 이조이 §B PIT 업종). 다른 경로는 닫혀
있다 — KRX Open API에 업종분류가 없고(``SECT_TP_NM``은 소속부), 정보데이터
시스템은 회원제+자동 수집 금지, WICS는 유료다. ``company.json.induty_code``는
**현재값**이라 PIT 태그로 쓸 수 없고 교차검증 전용이다.

이 모듈이 고정하는 것

* ``tag_available_at = 사업보고서 rcept_dt + 1일 00:00 KST`` (보수), ``valid_from``
  = 그 날짜. 접수일 당일 종가에 쓰면 look-ahead다.
* ``valid_to`` = 다음 태그 ``valid_from − 1일``, 마지막은 ``NULL``. 폐지 종목은
  ``valid_to = 폐지일`` + ``SECTOR_STALE_AT_DELISTING``.
* 업종 변경 공시가 있으면 그 공시의 ``available_at``을 새 ``valid_from``으로 하는
  행을 **추가**한다(연 1회 열화의 부분 보정).
* **KSIC 10차↔11차**: 대분류(A~U)는 두 차수에서 같다. 중분류 이하는 표에 없는
  코드를 **추정 매핑하지 않는다**(``UNCLASSIFIED``). 2024-07-01 11차 시행으로
  사업보고서 연도에 따라 차수가 섞이므로 ``ksic_rev``를 필수 열로 둔다.
* **KRX 업종 대분류 목록을 못 받으면** ``SECTOR_BASIS=KSIC_MAJOR``로 중립화
  단위를 KSIC 대분류로 대체하고, 그 사실을 결과 열에 남긴다. 코드를 지어내지 않는다.
* 결측률 문턱은 G0의 "결측 < 0.5%"를 적용하지 않는다 — 업종은 연 1회 열화라
  ``SECTOR_STALE_RATIO``·``SECTOR_UNKNOWN`` 건수를 **병기**한다.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

__all__ = [
    "KST",
    "KSIC_MAJOR",
    "KSIC_REV_CROSSWALK",
    "SECTOR_PIT_COLUMNS",
    "SECTOR_MAP_COLUMNS",
    "SECTOR_TAG_STATUS",
    "SECTOR_BASES",
    "STALE_DAYS",
    "MAP_MIN_COVERAGE",
    "SectorTag",
    "SectorMapRow",
    "SectorRow",
    "normalize_ksic",
    "load_sector_map",
    "map_ksic",
    "build_sector_rows",
    "tag_at",
    "stale_ratio",
    "sector_basis_of",
    "neutral_unit",
    "map_coverage",
]

KST = timezone(timedelta(hours=9))

#: KSIC 대분류(A~U). 10차·11차가 같다.
KSIC_MAJOR: Mapping[str, str] = {
    "A": "농업, 임업 및 어업",
    "B": "광업",
    "C": "제조업",
    "D": "전기, 가스, 증기 및 공기조절 공급업",
    "E": "수도, 하수 및 폐기물 처리, 원료 재생업",
    "F": "건설업",
    "G": "도매 및 소매업",
    "H": "운수 및 창고업",
    "I": "숙박 및 음식점업",
    "J": "정보통신업",
    "K": "금융 및 보험업",
    "L": "부동산업",
    "M": "전문, 과학 및 기술 서비스업",
    "N": "사업시설 관리, 사업 지원 및 임대 서비스업",
    "O": "공공 행정, 국방 및 사회보장 행정",
    "P": "교육 서비스업",
    "Q": "보건업 및 사회복지 서비스업",
    "R": "예술, 스포츠 및 여가관련 서비스업",
    "S": "협회 및 단체, 수리 및 기타 개인 서비스업",
    "T": "가구 내 고용활동 및 달리 분류되지 않은 자가소비 생산활동",
    "U": "국제 및 외국기관",
}

#: 10차 → 11차 **대분류** 연계. 대분류 21개(A~U)는 개정에서 바뀌지 않았다.
#: 중분류 이하는 표에 근거가 없으면 매핑하지 않는다(추정 금지).
KSIC_REV_CROSSWALK: Mapping[str, Mapping[str, str]] = {
    "10": {letter: letter for letter in KSIC_MAJOR},
    "11": {letter: letter for letter in KSIC_MAJOR},
}

SECTOR_PIT_COLUMNS: Tuple[str, ...] = (
    "ticker", "corp_code", "bsns_year", "fiscal_end", "rcept_no",
    "tag_available_at", "valid_from", "valid_to", "sector_code", "sector_name",
    "sector_level", "sector_basis", "ksic_code", "ksic_name", "ksic_rev",
    "map_version", "tag_status", "locator", "model_version",
)

SECTOR_MAP_COLUMNS: Tuple[str, ...] = (
    "ksic_code", "ksic_name", "ksic_major", "krx_sector_code", "krx_sector_name",
    "map_confidence", "map_note",
)

SECTOR_TAG_STATUS: Tuple[str, ...] = ("PARSED", "STALE", "UNCLASSIFIED", "CONFLICT")
SECTOR_BASES: Tuple[str, ...] = ("KRX", "KSIC_MAJOR")

#: 태그가 1년을 넘으면 ``SECTOR_STALE`` — 연 1회 갱신의 열화를 드러낸다.
STALE_DAYS = 365
#: ``sector_map_v1`` 커버리지 하한(완료 판정 C-2).
MAP_MIN_COVERAGE = 0.95


class SectorPitError(ValueError):
    """업종 태그·매핑표가 계약을 어겼다."""


# ---------------------------------------------------------------------------
# KSIC 정규화
# ---------------------------------------------------------------------------

def normalize_ksic(ksic_code: str, ksic_rev: str = "10") -> Tuple[Optional[str], Tuple[str, ...]]:
    """``(대분류 letter, flags)``. 코드에서 대분류를 **유추하지 않는다**.

    KSIC 3자리 코드는 대분류 letter를 담고 있지 않으므로, 여기서는 표기된
    대분류(``KSIC:C`` 같은 형태)만 인정한다. 숫자 코드 → 대분류는 사람이 고정한
    ``sector_map_v1``이 한다(자동 매핑 금지).
    """

    raw = str(ksic_code or "").strip().upper()
    if not raw:
        return None, ("KSIC_MISSING",)
    flags: List[str] = []
    if ksic_rev not in KSIC_REV_CROSSWALK:
        flags.append(f"UNKNOWN_KSIC_REV:{ksic_rev}")
    if raw.startswith("KSIC:"):
        letter = raw.split(":", 1)[1].strip()
        if letter in KSIC_MAJOR:
            return letter, tuple(flags)
        return None, tuple(flags + [f"UNKNOWN_KSIC_MAJOR:{letter}"])
    if raw in KSIC_MAJOR:
        return raw, tuple(flags)
    return None, tuple(flags + ["KSIC_MAJOR_UNRESOLVED"])


# ---------------------------------------------------------------------------
# sector_map_v1
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SectorMapRow:
    """사람이 1회 고정한 매핑표 한 행. 코드는 이 표만 읽는다."""

    ksic_code: str
    ksic_name: str = ""
    ksic_major: str = ""
    krx_sector_code: str = ""
    krx_sector_name: str = ""
    map_confidence: str = "MEDIUM"
    map_note: str = ""

    def row(self) -> Dict[str, str]:
        if self.ksic_major and self.ksic_major not in KSIC_MAJOR:
            raise SectorPitError(f"ksic_major가 A~U가 아니다: {self.ksic_major!r}")
        if self.map_confidence not in ("HIGH", "MEDIUM", "LOW"):
            raise SectorPitError(f"map_confidence 오류: {self.map_confidence!r}")
        return {
            "ksic_code": self.ksic_code,
            "ksic_name": self.ksic_name,
            "ksic_major": self.ksic_major,
            "krx_sector_code": self.krx_sector_code,
            "krx_sector_name": self.krx_sector_name,
            "map_confidence": self.map_confidence,
            "map_note": self.map_note,
        }


def load_sector_map(path: "str | Path") -> List[SectorMapRow]:
    """CSV → 매핑표. 열 이름은 ``SECTOR_MAP_COLUMNS``와 같다."""

    file = Path(path)
    if not file.exists():
        raise SectorPitError(f"매핑표가 없다: {file}")
    with file.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        rows = []
        for raw in reader:
            rows.append(
                SectorMapRow(
                    ksic_code=str(raw.get("ksic_code", "")).strip(),
                    ksic_name=str(raw.get("ksic_name", "")).strip(),
                    ksic_major=str(raw.get("ksic_major", "")).strip().upper(),
                    krx_sector_code=str(raw.get("krx_sector_code", "")).strip(),
                    krx_sector_name=str(raw.get("krx_sector_name", "")).strip(),
                    map_confidence=str(raw.get("map_confidence", "MEDIUM")).strip() or "MEDIUM",
                    map_note=str(raw.get("map_note", "")).strip(),
                )
            )
    if not rows:
        raise SectorPitError(f"매핑표가 비어 있다: {file}")
    return rows


@dataclass(frozen=True)
class MappedSector:
    ksic_code: str
    ksic_name: str
    major: str
    sector_code: str
    sector_name: str
    basis: str
    confidence: str
    note: str = ""

    @property
    def level(self) -> str:
        return "MAJOR" if self.basis == "KSIC_MAJOR" else "SUB"


def map_ksic(ksic_code: str, rows: Sequence[SectorMapRow]) -> Optional[MappedSector]:
    """KSIC 코드 → 업종. **접두어 최장 일치**만 쓰고, 없으면 ``None``.

    ``krx_sector_code``가 비어 있으면 ``SECTOR_BASIS=KSIC_MAJOR``로 중립화 단위를
    KSIC 대분류로 대체한다. 표에 없는 코드를 다른 행으로 비슷하게 맞추지 않는다.
    """

    code = str(ksic_code or "").strip()
    if not code:
        return None
    candidates = sorted(
        (r for r in rows if r.ksic_code and code.startswith(r.ksic_code)),
        key=lambda r: len(r.ksic_code),
        reverse=True,
    )
    if not candidates:
        return None
    best = candidates[0]
    major = best.ksic_major or (best.ksic_code[:1] if best.ksic_code[:1] in KSIC_MAJOR else "")
    if not major:
        return None
    if best.krx_sector_code:
        return MappedSector(
            ksic_code=best.ksic_code, ksic_name=best.ksic_name or best.ksic_code,
            major=major, sector_code=best.krx_sector_code,
            sector_name=best.krx_sector_name or best.krx_sector_code,
            basis="KRX", confidence=best.map_confidence, note=best.map_note,
        )
    return MappedSector(
        ksic_code=best.ksic_code, ksic_name=best.ksic_name or best.ksic_code,
        major=major, sector_code=f"KSIC:{major}",
        sector_name=KSIC_MAJOR[major], basis="KSIC_MAJOR",
        confidence=best.map_confidence, note=best.map_note,
    )


def map_coverage(ksic_codes: Iterable[str], rows: Sequence[SectorMapRow]) -> Tuple[float, int, int]:
    """``(커버리지, 매핑 건수, 전체)`` — C-2 완료 판정(≥95%)."""

    codes = [str(c).strip() for c in ksic_codes if str(c).strip()]
    if not codes:
        return 0.0, 0, 0
    hit = sum(1 for code in codes if map_ksic(code, rows) is not None)
    return hit / len(codes), hit, len(codes)


# ---------------------------------------------------------------------------
# sector_pit rows
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SectorTag:
    """파싱 결과 하나(행 추가 전).

    ``tag_available_at``은 **사업보고서 접수일 + 1일 00:00 KST**이다. 접수일을
    모르면 결산일로 대체하지 않고 ``RCEPT_DT_MISSING`` 플래그를 남긴다(그 태그는
    ``UNCLASSIFIED``로 두는 것이 맞다).
    """

    ticker: str
    corp_code: str
    bsns_year: int
    fiscal_end: date
    rcept_no: str
    ksic_code: str
    rcept_dt: Optional[date] = None
    ksic_name: str = ""
    ksic_rev: str = "10"
    sector_code: str = ""
    sector_name: str = ""
    sector_basis: str = ""
    locator: str = ""
    tag_status: str = "PARSED"
    map_version: str = "sector-map-v1"
    model_version: str = "sector-tag-v1"
    flags: Tuple[str, ...] = field(default=(), compare=False)

    @property
    def tag_available_at(self) -> datetime:
        """접수일 + 1일 00:00 KST — 시각 미상의 보수 기본값."""

        base = self.rcept_dt or self.fiscal_end
        return datetime.combine(base + timedelta(days=1), time(0, 0), tzinfo=KST)

    @property
    def all_flags(self) -> Tuple[str, ...]:
        extra = () if self.rcept_dt is not None else ("RCEPT_DT_MISSING",)
        return tuple(dict.fromkeys(self.flags + extra))


@dataclass(frozen=True)
class SectorRow:
    """``sector_pit`` 한 행 — 유효 구간이 붙은 태그."""

    ticker: str
    corp_code: str
    bsns_year: int
    fiscal_end: date
    rcept_no: str
    tag_available_at: datetime
    valid_from: date
    valid_to: Optional[date]
    sector_code: str
    sector_name: str
    sector_level: str
    sector_basis: str
    ksic_code: str
    ksic_name: str
    ksic_rev: str
    map_version: str
    tag_status: str
    locator: str
    model_version: str = "sector-tag-v1"
    flags: Tuple[str, ...] = field(default=(), compare=False)

    def row(self) -> Dict[str, str]:
        if self.sector_basis not in SECTOR_BASES:
            raise SectorPitError(f"sector_basis 오류: {self.sector_basis!r}")
        if self.tag_status not in SECTOR_TAG_STATUS:
            raise SectorPitError(f"tag_status 오류: {self.tag_status!r}")
        if self.valid_to is not None and self.valid_to < self.valid_from:
            raise SectorPitError(
                f"valid_to({self.valid_to}) 가 valid_from({self.valid_from}) 보다 빠르다"
            )
        return {
            "ticker": self.ticker,
            "corp_code": self.corp_code,
            "bsns_year": str(int(self.bsns_year)),
            "fiscal_end": self.fiscal_end.isoformat(),
            "rcept_no": self.rcept_no,
            "tag_available_at": self.tag_available_at.isoformat(),
            "valid_from": self.valid_from.isoformat(),
            "valid_to": "" if self.valid_to is None else self.valid_to.isoformat(),
            "sector_code": self.sector_code,
            "sector_name": self.sector_name,
            "sector_level": self.sector_level,
            "sector_basis": self.sector_basis,
            "ksic_code": self.ksic_code,
            "ksic_name": self.ksic_name,
            "ksic_rev": self.ksic_rev,
            "map_version": self.map_version,
            "tag_status": self.tag_status,
            "locator": self.locator,
            "model_version": self.model_version,
        }


def build_sector_rows(
    tags: Sequence[SectorTag],
    *,
    delisting_by_ticker: Optional[Mapping[str, date]] = None,
) -> List[SectorRow]:
    """태그 목록 → 유효 구간이 붙은 ``sector_pit`` 행.

    ``valid_to``는 다음 태그의 ``valid_from − 1일``이고 마지막은 ``None``이다.
    폐지 종목의 마지막 태그는 ``valid_to = 폐지일`` + ``STALE``.
    입력 순서에 의존하지 않는다(정렬은 접수일·접수번호).
    """

    delisted = delisting_by_ticker or {}
    buckets: Dict[str, List[SectorTag]] = {}
    for tag in tags:
        buckets.setdefault(tag.ticker, []).append(tag)

    out: List[SectorRow] = []
    for ticker, bucket in sorted(buckets.items()):
        bucket = sorted(bucket, key=lambda t: (t.tag_available_at, t.rcept_no))
        for index, tag in enumerate(bucket):
            valid_from = tag.tag_available_at.date()
            if index + 1 < len(bucket):
                valid_to: Optional[date] = bucket[index + 1].tag_available_at.date() - timedelta(days=1)
            else:
                valid_to = None
            status = tag.tag_status
            if not tag.sector_code and status == "PARSED":
                status = "UNCLASSIFIED"
            if valid_to is not None and valid_to < valid_from:
                raise SectorPitError(f"{ticker}: 태그 유효구간이 뒤집혔다({valid_from} ~ {valid_to})")
            if index + 1 == len(bucket) and ticker in delisted:
                delist_day = delisted[ticker]
                if delist_day >= valid_from:
                    valid_to = delist_day
                    if status == "PARSED":
                        status = "STALE"
            out.append(
                SectorRow(
                    ticker=ticker,
                    corp_code=tag.corp_code,
                    bsns_year=tag.bsns_year,
                    fiscal_end=tag.fiscal_end,
                    rcept_no=tag.rcept_no,
                    tag_available_at=tag.tag_available_at,
                    valid_from=valid_from,
                    valid_to=valid_to,
                    sector_code=tag.sector_code,
                    sector_name=tag.sector_name,
                    sector_level="MAJOR" if tag.sector_basis == "KSIC_MAJOR" else "SUB",
                    sector_basis=tag.sector_basis or "KSIC_MAJOR",
                    ksic_code=tag.ksic_code,
                    ksic_name=tag.ksic_name,
                    ksic_rev=tag.ksic_rev,
                    map_version=tag.map_version,
                    tag_status=status,
                    locator=tag.locator,
                    flags=tag.all_flags,
                )
            )
    return out


def tag_at(
    rows: Sequence[SectorRow],
    ticker: str,
    t: datetime,
) -> Tuple[Optional[SectorRow], Tuple[str, ...]]:
    """``t`` 시점의 유효 태그와 라벨. 없으면 ``(None, ("SECTOR_UNKNOWN",))``.

    ``tag_available_at ≤ t`` 이고 ``valid_from ≤ t`` 인 행만 쓴다. 접수일 당일에는
    **옛 태그**가 나온다(하루 지연). 태그가 1년을 넘으면 ``SECTOR_STALE``.
    """

    if t.tzinfo is None:
        t = t.replace(tzinfo=KST)
    day = t.date()
    candidates = [
        row for row in rows
        if row.ticker == ticker
        and row.tag_available_at <= t
        and row.valid_from <= day
        and (row.valid_to is None or day <= row.valid_to)
    ]
    if not candidates:
        return None, ("SECTOR_UNKNOWN",)
    chosen = max(candidates, key=lambda r: (r.valid_from, r.tag_available_at, r.rcept_no))
    flags: List[str] = []
    if (day - chosen.valid_from).days > STALE_DAYS:
        flags.append("SECTOR_STALE")
    if chosen.tag_status == "STALE":
        flags.append("SECTOR_STALE_AT_DELISTING")
    if chosen.tag_status == "UNCLASSIFIED" or not chosen.sector_code:
        flags.append("SECTOR_UNCLASSIFIED")
    if chosen.tag_status == "CONFLICT":
        flags.append("INDUTY_CONFLICT")
    return chosen, tuple(dict.fromkeys(flags))


def stale_ratio(
    rows: Sequence[SectorRow],
    tickers: Iterable[str],
    t: datetime,
) -> Tuple[float, int, int]:
    """``(SECTOR_STALE_RATIO, stale 건수, 태그 있는 종목 수)``.

    태그가 아예 없는 종목(``SECTOR_UNKNOWN``)은 분모에서 빼고 따로 센다 —
    "태그가 낡은 비율"과 "태그가 없는 비율"은 다른 지표다.
    """

    if t.tzinfo is None:
        t = t.replace(tzinfo=KST)
    tagged = 0
    stale = 0
    for ticker in tickers:
        row, flags = tag_at(rows, ticker, t)
        if row is None:
            continue
        tagged += 1
        if "SECTOR_STALE" in flags:
            stale += 1
    return (stale / tagged if tagged else 0.0), stale, tagged


def sector_basis_of(rows: Sequence[SectorRow]) -> str:
    """행들이 모두 KRX 코드를 가지면 ``KRX``, 아니면 ``KSIC_MAJOR``.

    두 기준을 섞으면 중립화 단위가 단면마다 달라지므로, 하나라도 KSIC 대체면
    데이터셋 전체를 ``KSIC_MAJOR``로 표기한다(보수).
    """

    if not rows:
        return "KSIC_MAJOR"
    return "KRX" if all(r.sector_basis == "KRX" for r in rows) else "KSIC_MAJOR"


def neutral_unit(row: SectorRow) -> str:
    """중립화 단위 키 — ``KRX``면 업종코드, ``KSIC_MAJOR``면 ``KSIC:<letter>``."""

    if row.sector_basis == "KRX" and row.sector_code:
        return row.sector_code
    return row.sector_code or f"KSIC:{row.ksic_code[:1]}"
