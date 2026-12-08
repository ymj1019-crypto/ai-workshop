import csv
from datetime import date

import pytest

from v2.config import Config
from v2.report import NAV_FIELDS, write_daily_nav
from v2.risk import RiskManager
from v2.sm2_s1 import interval


def test_fixed_qty_independent_of_stop_width_but_legacy_differs():
    fixed = RiskManager(Config.default(R_SIZE_MODE="fixed_pct"))
    legacy = RiskManager(Config.default())
    params = dict(nav=1e7, cash=1e7, price=10_000, adv20=3e9)
    assert fixed.size(**params, stop_pct=.04).qty == 120
    assert fixed.size(**params, stop_pct=.12).qty == 120
    assert legacy.size(**params, stop_pct=.12).qty < legacy.size(**params, stop_pct=.04).qty


def test_fixed_quantity_caps_and_sub_share():
    fixed = RiskManager(Config.default(R_SIZE_MODE="fixed_pct"))
    kwargs = dict(nav=1e7, cash=1e7, price=10_000, stop_pct=.12)
    limited = fixed.size(**kwargs, adv20=20e6)
    assert (limited.qty, limited.binding) == (10, "liq")
    limited = fixed.size(**{**kwargs, "cash": 2_550_000}, adv20=3e9)
    assert (limited.qty, limited.binding) == (4, "cash")
    assert not fixed.size(**kwargs, adv20=1e6).ok


def test_nav_calendar_csv_flags_missing_sessions(tmp_path):
    d0,d1,d2 = (date(2023,12,x) for x in (5,6,7))
    path=tmp_path/"nav.csv"
    rows=[{"date":d0,"nav_index":100,"cash_pct":1,"exposure_pct":0,
           "realized_pnl":0,"unrealized_pnl":0,"n_positions":0,"notes":"","cash":42}]
    write_daily_nav(path, rows, [d0,d2],start=d0,end=d2)
    with path.open() as fh:
        r=csv.DictReader(fh)
        assert tuple(r.fieldnames)==NAV_FIELDS
        out=list(r)
    assert [x["date"] for x in out]==[d0.isoformat(),d2.isoformat()]
    assert out[1]["notes"]=="missing_market_data"
    assert out[1]["nav_index"]==""
    assert "cash" not in out[0]
    with pytest.raises(ValueError):
        write_daily_nav(path, rows*2, [], start=d0, end=d2)


def test_bootstrap_independent_of_number_of_signals_per_day():
    assert interval([[3, 100]] * 60) == pytest.approx([.03, .03])
    assert interval([[-3, 100]] * 60) == pytest.approx([-.03, -.03])
    assert interval([[0, 0]] * 60) is None
