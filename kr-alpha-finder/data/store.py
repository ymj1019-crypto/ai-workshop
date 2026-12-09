"""스냅샷 저장소 — AF-G0의 "날짜가 찍힌" 원본을 디스크에 고정한다.

레이아웃은 결정적이다. 같은 입력이면 언제 돌려도 같은 경로, 같은 컬럼 순서,
같은 바이트가 나온다.

    <root>/<dataset>/market=<KOSPI|KOSDAQ|KRX>/key=<YYYY-MM-DD>/
        data.parquet        (pyarrow가 없으면 data.csv)
        _manifest.json      (행 수·컬럼·sha256·수집 시각·출처)

``_manifest.json``이 이 저장소의 핵심이다.

- **멱등성**: 매니페스트와 데이터 파일이 둘 다 있으면 "이미 수집됨"이다.
  백필을 다시 돌려도 같은 날짜를 두 번 쓰지 않는다.
- **무결성**: 매니페스트의 sha256은 파일 바이트 해시다. 읽을 때 대조해서
  중간에 끊긴 파티션(전송 중 사망, 디스크 가득)을 조용히 쓰지 않는다.
- **PIT 감사**: ``collected_at``이 "우리가 이 값을 처음 본 시각"이다.
  나중에 KRX가 값을 고쳐도 이 파티션의 사실은 바뀌지 않는다.

쓰기는 임시 파일 → ``os.replace``로 원자적이다. 그래서 매니페스트가 있는데
데이터가 없는 상태가 생기지 않는다(반대 순서로 쓴다: 데이터 먼저, 매니페스트 나중).
Windows에서 백신·인덱서·동기화가 대상을 잠깐 잡으면 ``os.replace``가
``PermissionError``를 내므로 ``replace_with_retry``가 짧게 기다렸다 다시 시도한다.

값은 **문자열 그대로** 저장한다. KRX가 숫자도 문자열로 주고, 해석(캐스팅)은
분석 계층이 스키마와 함께 명시적으로 해야 "빈 문자열"과 "0"이 섞이지 않는다.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple

try:  # pyarrow는 선택 의존성이다(있으면 Parquet, 없으면 CSV)
    import pyarrow as pa
    import pyarrow.parquet as pq

    HAS_PYARROW = True
    PYARROW_VERSION = getattr(pa, "__version__", "unknown")
except ImportError:  # pragma: no cover - 이 환경에는 설치돼 있다
    pa = None  # type: ignore[assignment]
    pq = None  # type: ignore[assignment]
    HAS_PYARROW = False
    PYARROW_VERSION = ""

__all__ = [
    "DATASET_COLUMNS",
    "AF_DATA_VERSION",
    "Manifest",
    "WriteResult",
    "SnapshotStore",
    "StoreError",
    "EmptyPartitionError",
    "StoreIntegrityError",
    "available_formats",
    "replace_with_retry",
]

KST = timezone(timedelta(hours=9))
AF_DATA_VERSION = "af-data-v1"

# 원천 응답의 열 순서를 고정한다. 응답에 없는 열은 ""로 채워 넣으므로
# 날마다 스키마가 흔들리지 않는다(Parquet 파일끼리 이어 붙이기 쉬움).
#
# AF-G0 2순위에서 10개 데이터셋이 늘었다. 열 이름·순서의 단일 출처는 각 모듈의
# 상수(dart_ledger / dart_facts / dart_fin / sector_pit / delisted)이고, 여기
# 값과 같은지는 ``data/tests/test_store_datasets.py``가 검사한다(store가
# 데이터 모듈을 import 하면 의존이 뒤집히므로 표만 나란히 둔다).
DATASET_COLUMNS: Mapping[str, Tuple[str, ...]] = {
    "krx_daily_quotes": (
        "BAS_DD", "ISU_CD", "ISU_NM", "MKT_NM", "SECT_TP_NM",
        "TDD_CLSPRC", "CMPPREVDD_PRC", "FLUC_RT",
        "TDD_OPNPRC", "TDD_HGPRC", "TDD_LWPRC",
        "ACC_TRDVOL", "ACC_TRDVAL", "MKTCAP", "LIST_SHRS",
    ),
    "krx_index_series": (
        "BAS_DD", "IDX_CLSS", "IDX_NM",
        "CLSPRC_IDX", "CMPPREVDD_IDX", "FLUC_RT",
        "OPNPRC_IDX", "HGPRC_IDX", "LWPRC_IDX",
        "ACC_TRDVOL", "ACC_TRDVAL", "MKTCAP",
    ),
    "krx_stock_master": (
        "ISU_CD", "ISU_SRT_CD", "ISU_NM", "ISU_ABBRV", "ISU_ENG_NM",
        "LIST_DD", "MKT_TP_NM", "SECUGRP_NM", "SECT_TP_NM",
        "KIND_STKCERT_TP_NM", "PARVAL", "LIST_SHRS",
    ),
    # -- DART 원장·fact·재무 (AF-G0 2순위) ------------------------------
    "dart_corp_map": (
        "corp_code", "corp_name", "stock_code", "modify_date", "snapshot_date",
    ),
    "dart_filing": (
        "ticker", "corp_code", "rcept_no", "rcept_dt", "report_nm",
        "correction_type", "parent_rcept_no", "rm_ascollected", "corp_cls",
        "pblntf_ty_q", "stock_code_raw", "flr_nm", "collected_at", "model_version",
        "rcept_no_dt", "asof_dt", "date_status", "date_diff_days", "response_count",
    ),
    # as-of를 정할 수 없어 원장 밖으로 분리한 공시(원 응답 값을 그대로 보존한다).
    "dart_filing_unresolved": (
        "corp_code", "rcept_no_raw", "rcept_dt_raw", "rcept_no_dt", "report_nm",
        "pblntf_ty_q", "reason", "collected_at", "batch_day", "model_version",
    ),
    "dart_filing_fact": (
        "rcept_no", "ticker", "fact_type", "amount", "amount_ratio_ref", "shares",
        "period_start", "period_end", "counterparty_rel", "conversion_price",
        "maturity", "purpose", "segment_name", "segment_revenue", "locator",
        "parse_confidence", "fact_status", "model_version",
    ),
    "dart_fin_q1": (
        "ticker", "corp_code", "fiscal_end", "bsns_year", "reprt_code", "fs_div",
        "rcept_no", "rcept_dt", "rcept_no_dt", "asof_dt", "date_status", "date_diff_days",
        "thstrm_amount", "thstrm_add_amount", "frmtrm_amount",
        "account_id", "account_nm", "sj_div", "unit_mult", "model_version",
    ),
    "dart_fin_h1": (
        "ticker", "corp_code", "fiscal_end", "bsns_year", "reprt_code", "fs_div",
        "rcept_no", "rcept_dt", "rcept_no_dt", "asof_dt", "date_status", "date_diff_days",
        "thstrm_amount", "thstrm_add_amount", "frmtrm_amount",
        "account_id", "account_nm", "sj_div", "unit_mult", "model_version",
    ),
    "dart_fin_q3": (
        "ticker", "corp_code", "fiscal_end", "bsns_year", "reprt_code", "fs_div",
        "rcept_no", "rcept_dt", "rcept_no_dt", "asof_dt", "date_status", "date_diff_days",
        "thstrm_amount", "thstrm_add_amount", "frmtrm_amount",
        "account_id", "account_nm", "sj_div", "unit_mult", "model_version",
    ),
    "dart_fin_annual": (
        "ticker", "corp_code", "fiscal_end", "bsns_year", "reprt_code", "fs_div",
        "rcept_no", "rcept_dt", "rcept_no_dt", "asof_dt", "date_status", "date_diff_days",
        "thstrm_amount", "thstrm_add_amount", "frmtrm_amount",
        "account_id", "account_nm", "sj_div", "unit_mult", "model_version",
    ),
    # -- 상장폐지 수동 배치 -------------------------------------------
    "krx_delisting_master": (
        "ticker", "name", "market", "delisting_date", "delisting_reason", "reason_class",
        "to_symbol", "cleanup_start", "cleanup_end", "source_kind", "batch_id",
    ),
    "krx_delisted_quotes": (
        "BAS_DD", "ISU_CD", "ISU_NM", "MKT_NM", "SECT_TP_NM",
        "TDD_CLSPRC", "CMPPREVDD_PRC", "FLUC_RT",
        "TDD_OPNPRC", "TDD_HGPRC", "TDD_LWPRC",
        "ACC_TRDVOL", "ACC_TRDVAL", "MKTCAP", "LIST_SHRS",
        "adj_factor_source", "state", "batch_id",
    ),
    # -- PIT 업종 --------------------------------------------------
    "sector_pit": (
        "ticker", "corp_code", "bsns_year", "fiscal_end", "rcept_no",
        "tag_available_at", "valid_from", "valid_to", "sector_code", "sector_name",
        "sector_level", "sector_basis", "ksic_code", "ksic_name", "ksic_rev",
        "map_version", "tag_status", "locator", "model_version",
    ),
}

_DATA_FILE_STEM = "data"
_MANIFEST_NAME = "_manifest.json"
_KEY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MARKET_RE = re.compile(r"^[A-Z]{2,8}$")
_DATASET_RE = re.compile(r"^[a-z][a-z0-9_]{2,40}$")


class StoreError(RuntimeError):
    """저장소 계층 오류의 뿌리."""


class EmptyPartitionError(StoreError):
    """빈 파티션은 쓰지 않는다 — 휴장일과 "수집 실패"를 구분하기 위해서."""


class StoreIntegrityError(StoreError):
    """매니페스트와 데이터 파일이 어긋났다(중단된 쓰기·손상)."""


def available_formats() -> Tuple[str, ...]:
    return ("parquet", "csv") if HAS_PYARROW else ("csv",)


#: ``os.replace`` 재시도 기본값 — 50ms부터 두 배씩, 상한 250ms.
#: 8회면 총 대기 약 1.3초로, 백신·인덱서·동기화가 파일을 잡는 창을 넘긴다.
REPLACE_ATTEMPTS = 8
REPLACE_BASE_DELAY = 0.05
REPLACE_MAX_DELAY = 0.25


def replace_with_retry(
    src: "str | os.PathLike[str]",
    dst: "str | os.PathLike[str]",
    *,
    attempts: int = REPLACE_ATTEMPTS,
    base_delay: float = REPLACE_BASE_DELAY,
    max_delay: float = REPLACE_MAX_DELAY,
    sleep: Optional[Callable[[float], None]] = None,
) -> None:
    """``os.replace``를 ``PermissionError``일 때만 짧은 백오프로 다시 시도한다.

    Windows에서는 대상·원본 파일을 다른 프로세스(백신 검사, 검색 인덱서,
    클라우드 동기화)가 잠깐 잡고 있으면 ``os.replace``가 곧바로
    ``PermissionError``를 낸다. 그 잠금은 대개 수십 ms 안에 풀리므로 잠시
    기다렸다 다시 시도하면 지나간다. 기다리지 않고 죽으면 백필 전체가
    멈추므로(2026-12-09 실측) 여기서 흡수한다.

    재시도하는 예외는 ``PermissionError``뿐이다. 디스크 가득·경로 없음 같은
    다른 ``OSError``는 다시 해도 결과가 같으므로 첫 실패를 그대로 올린다.
    ``attempts``회를 모두 실패하면 마지막 ``PermissionError``를 올린다.

    ``sleep``을 주입할 수 있어 테스트는 실제로 기다리지 않는다.
    """

    if attempts < 1:
        raise ValueError(f"attempts는 1 이상이다: {attempts}")
    sleeper = sleep if sleep is not None else time.sleep
    delay = base_delay
    for attempt in range(1, attempts + 1):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt >= attempts:
                raise
            sleeper(delay)
            delay = min(delay * 2, max_delay)


def _utcnow_iso() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _ordered_columns(dataset: str, rows: Sequence[Mapping[str, str]]) -> Tuple[str, ...]:
    """데이터셋 고정 열 + 응답에만 있는 열(가나다순)."""

    base = list(DATASET_COLUMNS.get(dataset, ()))
    extra = sorted({str(k) for row in rows for k in row} - set(base))
    return tuple(base + extra)


def _normalize_rows(rows: Sequence[Mapping[str, str]], columns: Sequence[str]) -> List[Dict[str, str]]:
    normalized: List[Dict[str, str]] = []
    for row in rows:
        normalized.append({col: "" if row.get(col) is None else str(row.get(col, "")) for col in columns})
    return normalized


@dataclass(frozen=True)
class Manifest:
    """파티션 하나의 신분증."""

    dataset: str
    market: str
    partition_key: str
    rows: int
    columns: Tuple[str, ...]
    format: str
    sha256: str
    bytes: int
    collected_at: str
    source: str = ""
    af_schema_version: str = AF_DATA_VERSION
    extra: Mapping[str, str] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, object]:
        payload: Dict[str, object] = {
            "dataset": self.dataset,
            "market": self.market,
            "partition_key": self.partition_key,
            "rows": self.rows,
            "columns": list(self.columns),
            "format": self.format,
            "sha256": self.sha256,
            "bytes": self.bytes,
            "collected_at": self.collected_at,
            "source": self.source,
            "af_schema_version": self.af_schema_version,
        }
        if self.extra:
            payload["extra"] = dict(self.extra)
        return payload

    @classmethod
    def from_dict(cls, payload: Mapping[str, object]) -> "Manifest":
        return cls(
            dataset=str(payload["dataset"]),
            market=str(payload["market"]),
            partition_key=str(payload["partition_key"]),
            rows=int(payload["rows"]),  # type: ignore[arg-type]
            columns=tuple(str(c) for c in payload.get("columns", ())),  # type: ignore[union-attr]
            format=str(payload["format"]),
            sha256=str(payload["sha256"]),
            bytes=int(payload["bytes"]),  # type: ignore[arg-type]
            collected_at=str(payload["collected_at"]),
            source=str(payload.get("source", "")),
            af_schema_version=str(payload.get("af_schema_version", AF_DATA_VERSION)),
            extra=dict(payload.get("extra", {})),  # type: ignore[arg-type]
        )


@dataclass(frozen=True)
class WriteResult:
    """쓰기 결과. ``written=False``면 이미 있던 파티션을 건드리지 않았다."""

    written: bool
    partition: Optional[Path]
    rows: int
    reason: str
    manifest: Optional[Manifest] = None


class SnapshotStore:
    """날짜·시장별 파티션 저장소.

    ``root``는 리포지토리 밖이어도 되고 안이어도 된다(기본 ``data/_store``는
    ``.gitignore`` 대상). ``format``을 생략하면 pyarrow가 있을 때 Parquet.
    """

    def __init__(
        self,
        root: "str | Path",
        *,
        format: Optional[str] = None,
        compression: str = "snappy",
    ) -> None:
        self.root = Path(root)
        if format is None:
            format = "parquet" if HAS_PYARROW else "csv"
        format = format.lower()
        if format not in ("parquet", "csv"):
            raise ValueError(f"지원하지 않는 형식: {format!r}")
        if format == "parquet" and not HAS_PYARROW:
            raise StoreError("Parquet을 쓰려면 pyarrow가 필요하다(pip install pyarrow) — 또는 format='csv'")
        self.format = format
        self.compression = compression

    # -- 경로 ------------------------------------------------------------
    def partition_dir(self, dataset: str, market: str, partition_key: str) -> Path:
        for value, pattern, label in (
            (dataset, _DATASET_RE, "dataset"),
            (market, _MARKET_RE, "market"),
            (partition_key, _KEY_RE, "partition_key(YYYY-MM-DD)"),
        ):
            if not pattern.match(str(value)):
                raise ValueError(f"{label} 값이 부적절하다: {value!r}")
        return self.root / dataset / f"market={market}" / f"key={partition_key}"

    def data_path(self, dataset: str, market: str, partition_key: str) -> Path:
        ext = "parquet" if self.format == "parquet" else "csv"
        return self.partition_dir(dataset, market, partition_key) / f"{_DATA_FILE_STEM}.{ext}"

    def manifest_path(self, dataset: str, market: str, partition_key: str) -> Path:
        return self.partition_dir(dataset, market, partition_key) / _MANIFEST_NAME

    # -- 조회 ------------------------------------------------------------
    def is_collected(
        self,
        dataset: str,
        market: str,
        partition_key: str,
        *,
        verify: bool = False,
    ) -> Optional[Manifest]:
        """이미 수집된 파티션이면 매니페스트를, 아니면 ``None``.

        ``verify=True``면 **바이트 해시까지 대조**한다(F5). 해시가 어긋나면
        ``StoreIntegrityError`` — 존재만 보고 "이미 수집됨"으로 건너뛰면 잘린
        파티션이 영구히 구멍으로 남는다.
        """

        manifest_file = self.manifest_path(dataset, market, partition_key)
        if not manifest_file.exists():
            return None
        try:
            manifest = Manifest.from_dict(json.loads(manifest_file.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            return None
        data_file = self.partition_dir(dataset, market, partition_key) / f"{_DATA_FILE_STEM}.{manifest.format}"
        if not data_file.exists():
            return None
        if verify:
            payload = data_file.read_bytes()
            if len(payload) != manifest.bytes or _sha256(payload) != manifest.sha256:
                raise StoreIntegrityError(
                    f"파일이 매니페스트와 다르다: {data_file} "
                    f"(예상 {manifest.bytes}B/{manifest.sha256[:12]}, "
                    f"실제 {len(payload)}B/{_sha256(payload)[:12]})"
                )
        return manifest

    def verify(self, dataset: str, market: str, partition_key: str) -> Manifest:
        """매니페스트·파일·해시를 대조한다. 어긋나면 ``StoreIntegrityError``."""

        manifest = self.is_collected(dataset, market, partition_key)
        if manifest is None:
            raise StoreIntegrityError(f"수집된 파티션이 아니다: {dataset}/{market}/{partition_key}")
        data_file = self.partition_dir(dataset, market, partition_key) / f"{_DATA_FILE_STEM}.{manifest.format}"
        payload = data_file.read_bytes()
        if len(payload) != manifest.bytes or _sha256(payload) != manifest.sha256:
            raise StoreIntegrityError(
                f"파일이 매니페스트와 다르다: {data_file} "
                f"(예상 {manifest.bytes}B/{manifest.sha256[:12]}, 실제 {len(payload)}B/{_sha256(payload)[:12]})"
            )
        return manifest

    def list_partitions(self, dataset: str, market: Optional[str] = None) -> List[str]:
        """``key=YYYY-MM-DD`` 값을 정렬해 돌려준다."""

        base = self.root / dataset
        if not base.exists():
            return []
        if market is not None:
            return self._keys_under(base / f"market={market}")
        keys: List[str] = []
        for market_dir in sorted(p for p in base.iterdir() if p.is_dir() and p.name.startswith("market=")):
            keys.extend(self._keys_under(market_dir))
        return sorted(keys)

    @staticmethod
    def _keys_under(market_dir: Path) -> List[str]:
        if not market_dir.exists():
            return []
        return sorted(
            p.name.split("=", 1)[1]
            for p in market_dir.iterdir()
            if p.is_dir() and p.name.startswith("key=") and _KEY_RE.match(p.name.split("=", 1)[1])
        )

    def read(self, dataset: str, market: str, partition_key: str) -> List[Dict[str, str]]:
        """파티션을 행 리스트로 읽는다(해시 검증 포함)."""

        manifest = self.verify(dataset, market, partition_key)
        data_file = self.partition_dir(dataset, market, partition_key) / f"{_DATA_FILE_STEM}.{manifest.format}"
        if manifest.format == "parquet":
            table = pq.read_table(data_file)
            return [{k: "" if v is None else str(v) for k, v in row.items()} for row in table.to_pylist()]
        with data_file.open("r", encoding="utf-8", newline="") as handle:
            return [dict(row) for row in csv.DictReader(handle)]

    # -- 쓰기 ------------------------------------------------------------
    def write(
        self,
        dataset: str,
        market: str,
        partition_key: str,
        rows: Sequence[Mapping[str, str]],
        *,
        source: str = "",
        overwrite: bool = False,
        extra: Optional[Mapping[str, str]] = None,
    ) -> WriteResult:
        """행을 원자적으로 쓴다. 이미 있으면 ``overwrite=False``에서 건드리지 않는다."""

        partition = self.partition_dir(dataset, market, partition_key)
        if not rows:
            raise EmptyPartitionError(
                f"빈 파티션은 저장하지 않는다: {dataset}/{market}/{partition_key} "
                "(휴장일과 수집 실패를 구분하기 위한 규칙)"
            )
        existing = self.is_collected(dataset, market, partition_key)
        if existing is not None and not overwrite:
            return WriteResult(
                written=False,
                partition=partition,
                rows=existing.rows,
                reason="already_collected",
                manifest=existing,
            )

        columns = _ordered_columns(dataset, rows)
        normalized = _normalize_rows(rows, columns)
        payload, fmt = self._encode(normalized, columns)

        partition.mkdir(parents=True, exist_ok=True)
        data_file = partition / f"{_DATA_FILE_STEM}.{fmt}"
        manifest_file = partition / _MANIFEST_NAME
        # 순서가 중요하다: 이전 매니페스트를 먼저 지워 "매니페스트는 있는데
        # 새 데이터가 아직 없는" 창을 만들지 않는다.
        if existing is not None:
            manifest_file.unlink(missing_ok=True)
        self._atomic_write(data_file, payload)
        manifest = Manifest(
            dataset=dataset,
            market=market,
            partition_key=partition_key,
            rows=len(normalized),
            columns=columns,
            format=fmt,
            sha256=_sha256(payload),
            bytes=len(payload),
            collected_at=_utcnow_iso(),
            source=source,
            extra=dict(extra or {}),
        )
        self._atomic_write(
            manifest_file,
            (json.dumps(manifest.as_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )
        return WriteResult(written=True, partition=partition, rows=len(normalized), reason="written", manifest=manifest)

    def _encode(self, rows: Sequence[Mapping[str, str]], columns: Sequence[str]) -> Tuple[bytes, str]:
        if self.format == "parquet":
            arrays = {col: [row[col] for row in rows] for col in columns}
            table = pa.table({col: pa.array(values, type=pa.string()) for col, values in arrays.items()})
            buffer = io.BytesIO()
            pq.write_table(table, buffer, compression=self.compression)
            return buffer.getvalue(), "parquet"
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=list(columns), lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({col: row[col] for col in columns})
        return buffer.getvalue().encode("utf-8"), "csv"

    @staticmethod
    def _atomic_write(path: Path, payload: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(
            "wb", dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp", delete=False
        )
        try:
            with handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            replace_with_retry(handle.name, path)
        except BaseException:
            # 정리 중 Windows 잠금으로 unlink가 실패해도 원래 예외를 덮어쓰지 않는다.
            try:
                Path(handle.name).unlink(missing_ok=True)
            except OSError:
                pass
            raise

    # -- 상태 ------------------------------------------------------------
    def partitions(self, datasets: Optional[Sequence[str]] = None) -> List[Tuple[str, str, str]]:
        """``(dataset, market, key)`` 목록. ``datasets``를 주면 그 데이터셋만."""

        result: List[Tuple[str, str, str]] = []
        if not self.root.exists():
            return result
        wanted = set(datasets) if datasets is not None else None
        for dataset_dir in sorted(p for p in self.root.iterdir() if p.is_dir()):
            dataset = dataset_dir.name
            if not _DATASET_RE.match(dataset):
                continue
            if wanted is not None and dataset not in wanted:
                continue
            for market_dir in sorted(p for p in dataset_dir.iterdir() if p.is_dir() and p.name.startswith("market=")):
                market = market_dir.name.split("=", 1)[1]
                for key in self._keys_under(market_dir):
                    result.append((dataset, market, key))
        return result

    def audit(self, datasets: Optional[Sequence[str]] = None) -> Tuple[int, List[str]]:
        """전 파티션의 매니페스트·해시를 검사한다. ``(검사한 수, 실패 목록)``.

        백필 종료 시 자동으로 부른다(F5). 복구는 하지 않는다 — 사실만 보고하고,
        고치는 것은 다음 재실행(재개 판정이 해시를 보므로)의 몫이다.
        """

        checked = 0
        failures: List[str] = []
        for dataset, market, key in self.partitions(datasets):
            checked += 1
            try:
                self.verify(dataset, market, key)
            except StoreIntegrityError as exc:
                failures.append(f"{dataset}/{market}/{key}: {exc}")
        return checked, failures

    def summary(self) -> Dict[str, Dict[str, object]]:
        """데이터셋별 파티션 수·행 수 합계(백필 리포트 마무리용)."""

        result: Dict[str, Dict[str, object]] = {}
        if not self.root.exists():
            return result
        for dataset_dir in sorted(p for p in self.root.iterdir() if p.is_dir()):
            dataset = dataset_dir.name
            if not _DATASET_RE.match(dataset):
                continue
            partitions = 0
            total_rows = 0
            markets = set()
            for market_dir in sorted(p for p in dataset_dir.iterdir() if p.is_dir() and p.name.startswith("market=")):
                market = market_dir.name.split("=", 1)[1]
                for key in self._keys_under(market_dir):
                    manifest = self.is_collected(dataset, market, key)
                    if manifest is None:
                        continue
                    partitions += 1
                    total_rows += manifest.rows
                    markets.add(market)
            result[dataset] = {
                "partitions": partitions,
                "rows": total_rows,
                "markets": sorted(markets),
            }
        return result
