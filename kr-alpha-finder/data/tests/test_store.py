"""저장소 — 결정적 레이아웃·멱등·무결성·CSV 대체 경로."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from data import store as store_module
from data.store import (
    AF_DATA_VERSION,
    DATASET_COLUMNS,
    EmptyPartitionError,
    SnapshotStore,
    StoreIntegrityError,
)


def quote_rows(n: int = 2) -> list[dict[str, str]]:
    return [
        {
            "BAS_DD": "20261207",
            "ISU_CD": f"00000{i}",
            "ISU_NM": f"가상{i}",
            "MKT_NM": "KOSDAQ",
            "SECT_TP_NM": "벤처기업부",
            "TDD_CLSPRC": "1000",
            "CMPPREVDD_PRC": "10",
            "FLUC_RT": "1.01",
            "TDD_OPNPRC": "990",
            "TDD_HGPRC": "1010",
            "TDD_LWPRC": "980",
            "ACC_TRDVOL": "1234",
            "ACC_TRDVAL": "1234000",
            "MKTCAP": "100000000",
            "LIST_SHRS": "100000",
        }
        for i in range(1, n + 1)
    ]


# ---------------------------------------------------------------------------
# 쓰기 / 읽기
# ---------------------------------------------------------------------------


def test_write_read_roundtrip_parquet(tmp_path):
    store = SnapshotStore(tmp_path, format="parquet")
    result = store.write("krx_daily_quotes", "KOSDAQ", "2026-12-07", quote_rows(3), source="krx:test")

    assert result.written is True
    assert result.rows == 3
    assert result.partition == tmp_path / "krx_daily_quotes" / "market=KOSDAQ" / "key=2026-12-07"
    assert (result.partition / "data.parquet").exists()
    assert (result.partition / "_manifest.json").exists()

    rows = store.read("krx_daily_quotes", "KOSDAQ", "2026-12-07")
    assert len(rows) == 3
    assert rows[0]["ISU_NM"] == "가상1"
    assert list(rows[0].keys()) == list(DATASET_COLUMNS["krx_daily_quotes"])


def test_manifest_records_provenance_and_hash(tmp_path):
    store = SnapshotStore(tmp_path)
    result = store.write(
        "krx_index_series", "KOSDAQ", "2026-12-07", [{"BAS_DD": "20261207", "IDX_NM": "코스닥"}],
        source="krx:idx/kosdaq_dd_trd?basDd=20261207",
        extra={"endpoint": "idx/kosdaq_dd_trd"},
    )
    manifest = json.loads((result.partition / "_manifest.json").read_text(encoding="utf-8"))
    assert manifest["dataset"] == "krx_index_series"
    assert manifest["rows"] == 1
    assert manifest["source"].startswith("krx:idx/kosdaq_dd_trd")
    assert manifest["extra"]["endpoint"] == "idx/kosdaq_dd_trd"
    assert manifest["af_schema_version"] == AF_DATA_VERSION
    assert len(manifest["sha256"]) == 64
    assert manifest["bytes"] > 0
    # 매니페스트에 키·개인정보가 없다(값은 원천 데이터뿐)
    assert "TEST_KEY" not in json.dumps(manifest)


def test_layout_is_deterministic_and_partitioned(tmp_path):
    store = SnapshotStore(tmp_path)
    store.write("krx_daily_quotes", "KOSPI", "2026-12-07", quote_rows(1))
    store.write("krx_daily_quotes", "KOSDAQ", "2026-12-07", quote_rows(1))
    store.write("krx_daily_quotes", "KOSDAQ", "2026-12-04", quote_rows(1))

    assert store.list_partitions("krx_daily_quotes", "KOSDAQ") == ["2026-12-04", "2026-12-07"]
    assert store.list_partitions("krx_daily_quotes") == ["2026-12-04", "2026-12-07", "2026-12-07"]

    summary = store.summary()
    assert summary["krx_daily_quotes"]["partitions"] == 3
    assert summary["krx_daily_quotes"]["rows"] == 3
    assert summary["krx_daily_quotes"]["markets"] == ["KOSDAQ", "KOSPI"]


def test_column_order_stable_and_missing_columns_filled(tmp_path):
    store = SnapshotStore(tmp_path)
    rows = [{"ISU_CD": "000001", "ISU_NM": "가상", "EXTRA_COL": "x"}]
    store.write("krx_stock_master", "KOSPI", "2026-12-07", rows)

    read_back = store.read("krx_stock_master", "KOSPI", "2026-12-07")
    expected = list(DATASET_COLUMNS["krx_stock_master"]) + ["EXTRA_COL"]
    assert list(read_back[0].keys()) == expected
    assert read_back[0]["ISU_SRT_CD"] == ""     # 응답에 없던 열은 빈 문자열
    assert read_back[0]["EXTRA_COL"] == "x"      # 응답에만 있던 열은 뒤에 붙는다


def test_none_values_become_empty_strings(tmp_path):
    store = SnapshotStore(tmp_path, format="csv")
    store.write("krx_daily_quotes", "KOSDAQ", "2026-12-07", [{"ISU_CD": "000001", "ISU_NM": None}])
    assert store.read("krx_daily_quotes", "KOSDAQ", "2026-12-07")[0]["ISU_NM"] == ""


# ---------------------------------------------------------------------------
# 멱등성 · 무결성
# ---------------------------------------------------------------------------


def test_second_write_is_idempotent_and_leaves_file_alone(tmp_path):
    store = SnapshotStore(tmp_path)
    first = store.write("krx_daily_quotes", "KOSDAQ", "2026-12-07", quote_rows(2))
    before = (first.partition / "data.parquet").read_bytes()
    manifest_before = (first.partition / "_manifest.json").read_bytes()

    second = store.write("krx_daily_quotes", "KOSDAQ", "2026-12-07", quote_rows(5))

    assert second.written is False
    assert second.reason == "already_collected"
    assert (first.partition / "data.parquet").read_bytes() == before
    assert (first.partition / "_manifest.json").read_bytes() == manifest_before
    assert len(store.read("krx_daily_quotes", "KOSDAQ", "2026-12-07")) == 2


def test_overwrite_replaces_partition(tmp_path):
    store = SnapshotStore(tmp_path)
    store.write("krx_daily_quotes", "KOSDAQ", "2026-12-07", quote_rows(2))
    result = store.write("krx_daily_quotes", "KOSDAQ", "2026-12-07", quote_rows(4), overwrite=True)
    assert result.written is True
    assert result.rows == 4
    assert len(store.read("krx_daily_quotes", "KOSDAQ", "2026-12-07")) == 4


def test_empty_rows_are_refused(tmp_path):
    store = SnapshotStore(tmp_path)
    with pytest.raises(EmptyPartitionError):
        store.write("krx_daily_quotes", "KOSDAQ", "2026-12-05", [])
    assert not (tmp_path / "krx_daily_quotes").exists()


def test_integrity_check_detects_tampering(tmp_path):
    store = SnapshotStore(tmp_path)
    result = store.write("krx_daily_quotes", "KOSDAQ", "2026-12-07", quote_rows(2))
    store.verify("krx_daily_quotes", "KOSDAQ", "2026-12-07")  # 정상

    (result.partition / "data.parquet").write_bytes(b"corrupted")
    with pytest.raises(StoreIntegrityError):
        store.verify("krx_daily_quotes", "KOSDAQ", "2026-12-07")
    with pytest.raises(StoreIntegrityError):
        store.read("krx_daily_quotes", "KOSDAQ", "2026-12-07")


def test_missing_manifest_is_not_collected(tmp_path):
    store = SnapshotStore(tmp_path)
    result = store.write("krx_daily_quotes", "KOSDAQ", "2026-12-07", quote_rows(1))
    (result.partition / "_manifest.json").unlink()
    assert store.is_collected("krx_daily_quotes", "KOSDAQ", "2026-12-07") is None


# ---------------------------------------------------------------------------
# 경로 안전성 · 형식 대체
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["2026-12-07/../x", "../../etc", "20261207", "2026-13-01x"])
def test_bad_partition_keys_rejected(tmp_path, key):
    store = SnapshotStore(tmp_path)
    with pytest.raises(ValueError):
        store.write("krx_daily_quotes", "KOSDAQ", key, quote_rows(1))


def test_bad_market_and_dataset_rejected(tmp_path):
    store = SnapshotStore(tmp_path)
    with pytest.raises(ValueError):
        store.write("krx_daily_quotes", "KOSDAQ/..", "2026-12-07", quote_rows(1))
    with pytest.raises(ValueError):
        store.write("../escape", "KOSDAQ", "2026-12-07", quote_rows(1))


def test_csv_fallback_roundtrip(tmp_path):
    store = SnapshotStore(tmp_path, format="csv")
    result = store.write("krx_index_series", "KOSDAQ", "2026-12-07", [{"BAS_DD": "20261207", "IDX_NM": "코스닥, 종합"}])
    assert (result.partition / "data.csv").exists()
    rows = store.read("krx_index_series", "KOSDAQ", "2026-12-07")
    assert rows[0]["IDX_NM"] == "코스닥, 종합"   # 쉼표가 든 값도 왕복한다
    assert result.manifest is not None and result.manifest.format == "csv"


def test_available_formats_reports_parquet_when_installed():
    assert "parquet" in store_module.available_formats()
    assert store_module.HAS_PYARROW is True


# ---------------------------------------------------------------------------
# 원자적 쓰기 — Windows 잠금(PermissionError) 재시도
# ---------------------------------------------------------------------------


def test_write_survives_transient_replace_locks(tmp_path, monkeypatch):
    store = SnapshotStore(tmp_path, format="csv")
    real_replace = os.replace
    attempts = []
    delays = []

    def flaky_replace(src, dst):
        attempts.append(dst)
        if len(attempts) in (1, 3):          # 데이터 파일·매니페스트 각각 한 번씩 잠긴다
            raise PermissionError(13, "잠김", str(dst))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", flaky_replace)
    monkeypatch.setattr(time, "sleep", lambda seconds: delays.append(seconds))

    result = store.write("krx_daily_quotes", "KOSDAQ", "2026-12-07", quote_rows(2))

    assert result.written is True
    assert len(attempts) == 4               # 쓰기 2번 × (잠김 1 + 성공 1)
    assert delays == [pytest.approx(0.05), pytest.approx(0.05)]
    store.verify("krx_daily_quotes", "KOSDAQ", "2026-12-07")   # 해시까지 맞는다
    assert len(store.read("krx_daily_quotes", "KOSDAQ", "2026-12-07")) == 2


def test_atomic_write_raises_permission_error_and_leaves_nothing(tmp_path, monkeypatch):
    path = tmp_path / "data.csv"
    attempts = []
    delays = []

    def locked_replace(src, dst):
        attempts.append(dst)
        raise PermissionError(13, "잠김", str(dst))

    monkeypatch.setattr(os, "replace", locked_replace)
    monkeypatch.setattr(time, "sleep", lambda seconds: delays.append(seconds))

    with pytest.raises(PermissionError):
        SnapshotStore._atomic_write(path, b"a,b\n1,2\n")

    assert len(attempts) == store_module.REPLACE_ATTEMPTS
    assert len(delays) == store_module.REPLACE_ATTEMPTS - 1
    assert not path.exists()
    assert [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


def test_atomic_write_keeps_original_error_when_cleanup_is_locked(tmp_path, monkeypatch):
    path = tmp_path / "data.csv"

    def locked_unlink(self, *args, **kwargs):
        raise PermissionError(13, "정리 중에도 잠김", str(self))

    monkeypatch.setattr(Path, "unlink", locked_unlink)
    monkeypatch.setattr(
        os, "fsync", lambda fd: (_ for _ in ()).throw(RuntimeError("쓰기 중 원래 예외"))
    )

    with pytest.raises(RuntimeError):
        SnapshotStore._atomic_write(path, b"x")

    assert not path.exists()
