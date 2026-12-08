"""Report rules — 0종목 is a valid output, padding is a defect."""

from __future__ import annotations

import pytest

from alpha_finder.report import (
    NEW_CANDIDATE_GATE,
    ReportError,
    build_daily,
    build_weekly,
    daily_path,
    validate_weekly,
    weekly_path,
    write_report,
)


def candidate(ticker="100001", score=70.0, **overrides):
    data = dict(
        ticker=ticker,
        name=f"합성{ticker}",
        hypothesis="수주가 매출로 인식될 것",
        earnings_or_orders="수주 1,800억 공시",
        valuation_vs_price="PER 8.2, 업종 중위 11.4",
        risks="유상증자 가능성",
        score_total=score,
        rank_change="신규",
        evidence=["FIX-2026-1101"],
    )
    data.update(overrides)
    return data


def weekly_payload(candidates, focus=None):
    return {
        "week": "2026-W49",
        "as_of": "2026-11-30T18:00:00+09:00",
        "snapshot_sha256": "a" * 64,
        "rule_version": "af-rank-v1",
        "gate": NEW_CANDIDATE_GATE,
        "universe": {"members": 6, "excluded": 10, "label": "hypothesis-v0",
                     "config_fingerprint": "abc123"},
        "new_candidates": candidates,
        "focus": focus if focus is not None else candidates[:3],
        "rank_changes": [],
        "data_gaps": [],
    }


def test_zero_candidates_is_a_valid_report():
    text = build_weekly(weekly_payload([], focus=[]))
    assert "신규 상승 후보 (0종목)" in text
    assert "0종목" in text
    assert "미달 종목을 채워 넣지 않습니다" in text


def test_below_gate_candidates_are_counted_not_inserted():
    payload = weekly_payload([candidate(score=52.0)], focus=[])
    text = build_weekly(payload)
    assert "신규 상승 후보 (0종목)" in text
    assert "기준 미달로 제외: 1건" in text


def test_explicit_override_needs_a_reason():
    payload = weekly_payload([candidate(score=52.0, include_reason="전략 검토용 수동 포함")], focus=[])
    text = build_weekly(payload)
    assert "신규 상승 후보 (1종목)" in text


def test_candidates_are_capped_at_ten():
    many = [candidate(ticker=f"1000{i:02d}") for i in range(1, 15)]
    payload = weekly_payload(many, focus=many[:3])
    warnings = validate_weekly(payload)
    assert any("상한 10건" in w for w in warnings)


def test_missing_candidate_field_is_an_error():
    bad = candidate()
    bad.pop("risks")
    with pytest.raises(ReportError):
        build_weekly(weekly_payload([bad], focus=[]))


def test_focus_under_three_is_warned_not_padded():
    payload = weekly_payload([candidate()], focus=[candidate()])
    text = build_weekly(payload)
    assert "생성 경고" in text
    assert "억지로 채우지 않음" in text


def test_weekly_report_is_byte_deterministic():
    payload = weekly_payload([candidate(), candidate("100002", 66.0)], focus=[])
    assert build_weekly(payload) == build_weekly(payload)


def test_daily_empty_sections_still_produce_a_report():
    payload = {
        "date": "2026-12-01",
        "as_of": "2026-12-01T18:00:00+09:00",
        "new_disclosures": [],
        "earnings_changes": [],
        "hypothesis_breaks": [],
        "industry_news": [],
        "flow_spikes": [],
        "performance": [],
    }
    text = build_daily(payload)
    for title in ("신규 공시 (0건)", "실적 변경 (0건)", "상승 가설 훼손 (0건)",
                  "주요 산업 뉴스 (0건)", "수급 급변 (0건)", "기존 추천 종목 성과 (0건)"):
        assert title in text


def test_daily_items_render_with_source():
    payload = {
        "date": "2026-12-01",
        "as_of": "2026-12-01T18:00:00+09:00",
        "new_disclosures": [{"title": "단일판매·공급계약", "ticker": "100001",
                             "detail": "1,800억", "url": "DART:FIX-1"}],
        "earnings_changes": [], "hypothesis_breaks": [], "industry_news": [],
        "flow_spikes": [], "performance": [],
    }
    text = build_daily(payload)
    assert "단일판매·공급계약" in text
    assert "DART:FIX-1" in text


def test_file_paths_follow_the_rule():
    assert str(weekly_path("/tmp/r", "2026-W49")) == "/tmp/r/weekly/2026/2026-W49.md"
    assert str(daily_path("/tmp/r", "2026-12-01")) == "/tmp/r/daily/2026/2026-12-01.md"


def test_write_report_creates_the_file(tmp_path):
    result = write_report(weekly_payload([candidate()], focus=[]), "weekly", tmp_path)
    assert result.path.exists()
    assert result.path.read_text(encoding="utf-8") == result.text
