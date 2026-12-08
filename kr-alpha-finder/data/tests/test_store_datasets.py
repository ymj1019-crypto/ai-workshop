"""store의 새 데이터셋 열 순서가 각 모듈 상수와 같은지, 그리고 왕복이 되는지."""

from __future__ import annotations

from datetime import date

import pytest

from data.b2 import B2_SUBFACTOR_WEIGHTS
from data.dart_facts import DART_FACT_COLUMNS
from data.dart_fin import DART_FIN_COLUMNS
from data.dart_ledger import DART_CORP_MAP_COLUMNS, DART_FILING_COLUMNS
from data.delisted import DELISTED_QUOTE_COLUMNS, DELISTING_MASTER_COLUMNS, QUOTE_COLUMNS
from data.sector_pit import SECTOR_PIT_COLUMNS
from data.store import DATASET_COLUMNS, SnapshotStore


def test_store_dataset_columns_match_the_owning_modules():
    assert DATASET_COLUMNS["dart_corp_map"] == DART_CORP_MAP_COLUMNS
    assert DATASET_COLUMNS["dart_filing"] == DART_FILING_COLUMNS
    assert DATASET_COLUMNS["dart_filing_fact"] == DART_FACT_COLUMNS
    for dataset in ("dart_fin_q1", "dart_fin_h1", "dart_fin_q3", "dart_fin_annual"):
        assert DATASET_COLUMNS[dataset] == DART_FIN_COLUMNS
    assert DATASET_COLUMNS["krx_delisting_master"] == DELISTING_MASTER_COLUMNS
    assert DATASET_COLUMNS["krx_delisted_quotes"] == DELISTED_QUOTE_COLUMNS
    assert DATASET_COLUMNS["sector_pit"] == SECTOR_PIT_COLUMNS


def test_delisted_quotes_start_with_the_same_fifteen_columns_as_daily_quotes():
    assert DATASET_COLUMNS["krx_delisted_quotes"][:15] == DATASET_COLUMNS["krx_daily_quotes"]
    assert DATASET_COLUMNS["krx_delisted_quotes"][:15] == QUOTE_COLUMNS


def test_b2_weights_are_still_the_registered_ones():
    assert B2_SUBFACTOR_WEIGHTS == {"c_ratio": 8.0, "shareholder_return": 7.0,
                                    "new_business": 6.0, "c_size": 4.0}


def test_new_datasets_round_trip_through_the_store(tmp_path):
    store = SnapshotStore(tmp_path / "_store", format="csv")
    row = {column: "" for column in DART_FACT_COLUMNS}
    row.update({
        "rcept_no": "20240321000123", "ticker": "123456", "fact_type": "CONTRACT_NEW",
        "amount": "1000.0", "fact_status": "PARSED",
    })
    store.write("dart_filing_fact", "KOSPI", "2024-03-21", [row])
    back = store.read("dart_filing_fact", "KOSPI", "2024-03-21")
    assert back[0]["fact_type"] == "CONTRACT_NEW"
    assert tuple(back[0]) == DART_FACT_COLUMNS


def test_empty_partition_is_still_refused_for_the_new_datasets(tmp_path):
    from data.store import EmptyPartitionError

    store = SnapshotStore(tmp_path / "_store", format="csv")
    with pytest.raises(EmptyPartitionError):
        store.write("dart_filing", "KOSPI", "2024-03-21", [])
