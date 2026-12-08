"""G0 2단계 리포트 — 측정만 적고, 미실행은 숫자 없이 표기한다."""

from __future__ import annotations

import json
from datetime import date

import pytest

from data.g0_report import (
    MEASURED,
    NO_DATA,
    NOT_RUN,
    OPEN_ITEMS,
    STAGE2_ITEMS,
    G0ReportError,
    G0Stage2Report,
    Measurement,
    load_measurements,
    main,
)


def test_an_empty_report_says_every_item_is_not_run():
    report = G0Stage2Report.empty(as_of=date(2026, 12, 8))
    text = "\n".join(report.render_markdown())
    assert "미실행" in text
    assert len(report.measurements) == len(STAGE2_ITEMS)
    assert len(report.open_items) == len(OPEN_ITEMS) == 12


def test_measured_requires_a_value_and_a_source():
    with pytest.raises(G0ReportError):
        Measurement("x", "항목", MEASURED, value=None, source="출처")
    with pytest.raises(G0ReportError):
        Measurement("x", "항목", MEASURED, value=1.0, source="")


def test_not_run_cannot_carry_a_number():
    with pytest.raises(G0ReportError):
        Measurement("x", "항목", NOT_RUN, value=0.9)


def test_no_data_is_a_status_not_a_zero():
    item = Measurement("delisting_return", "정리매매 손실", NO_DATA)
    assert item.render_value() == "데이터 없음"


def test_measured_ratio_is_rendered_as_a_percentage_but_stored_as_a_ratio():
    item = Measurement("delisted_coverage_af", "폐지 커버리지", MEASURED, value=0.81, unit="%",
                       source="journal 6창")
    assert item.render_value() == "81.0%"
    assert item.value == 0.81


def test_payload_measurement_closes_hash5_only_when_it_reaches_the_gate():
    closed = G0Stage2Report.from_payload({
        "as_of": "2026-12-08",
        "measurements": [{"key": "delisted_coverage_af", "value": 0.81, "source": "journal"}],
    })
    assert "닫힘" in closed.g0_verdict()["hash5"]

    short = G0Stage2Report.from_payload({
        "as_of": "2026-12-08",
        "measurements": [{"key": "delisted_coverage_af", "value": 0.52, "source": "journal"}],
    })
    assert "미달" in short.g0_verdict()["hash5"]


def test_without_a_coverage_measurement_hash5_is_not_claimed():
    report = G0Stage2Report.empty(as_of=date(2026, 12, 8))
    assert "미측정" in report.g0_verdict()["hash5"]


def test_g0_never_reports_a_pass_while_hash1_and_hash6_remain():
    report = G0Stage2Report.from_payload({
        "as_of": "2026-12-08",
        "measurements": [{"key": "delisted_coverage_af", "value": 0.99, "source": "journal"}],
    })
    verdict = report.g0_verdict()
    assert verdict["g0_passed"] is False
    assert "#1" in verdict["reason"] and "#6" in verdict["reason"]
    assert verdict["ranking_label"] == "PROVISIONAL"


def test_open_items_can_be_marked_no_data():
    report = G0Stage2Report.from_payload({
        "as_of": "2026-12-08",
        "measurements": [{"key": "delisting_return", "status": "NO_DATA", "note": "정리매매 시세 없음"}],
    })
    assert report.open_items["delisting_return"].status == NO_DATA
    text = "\n".join(report.render_markdown())
    assert "데이터 없음" in text


def test_markdown_lists_unmeasured_items_instead_of_numbers():
    report = G0Stage2Report.empty(as_of=date(2026, 12, 8))
    text = "\n".join(report.render_markdown())
    assert "미측정(실행하지 않았다)" in text
    assert "7.0%" not in text


def test_load_measurements_from_json(tmp_path):
    path = tmp_path / "m.json"
    path.write_text(json.dumps({
        "as_of": "2026-12-08",
        "measurements": [
            {"key": "b2_first_batch_parse_rate", "value": 0.62, "unit": "%", "source": "코스닥 1년"},
            {"key": "sector_stale_ratio", "status": "NOT_RUN"},
        ],
    }, ensure_ascii=False), encoding="utf-8")
    report = load_measurements(path)
    assert report.measured("b2_first_batch_parse_rate") == 0.62
    assert report.measurements["sector_stale_ratio"].status == NOT_RUN


def test_cli_writes_the_report_to_a_file(tmp_path):
    out = tmp_path / "report.md"
    assert main(["--out", str(out), "--as-of", "2026-12-08"]) == 0
    text = out.read_text(encoding="utf-8")
    assert "# AF-G0 2단계 판정·검증 리포트" in text
    assert "미실행" in text


def test_cli_rejects_a_measurement_file_that_carries_a_number_without_a_status(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({
        "measurements": [{"key": "delisted_coverage_af", "status": "NOT_RUN", "value": 0.9}],
    }), encoding="utf-8")
    assert main(["--measurements", str(path), "--out", str(tmp_path / "r.md")]) == 2
