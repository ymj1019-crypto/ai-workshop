"""테스트 공용 도구 — 임시 디렉터리, 설정, 봉 만들기."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

TRACK_DIR = Path(__file__).resolve().parent.parent
if str(TRACK_DIR) not in sys.path:
    sys.path.insert(0, str(TRACK_DIR))

from intraday.bars1m import Bar  # noqa: E402
from intraday.config import Config, load_config  # noqa: E402


def make_config(base: Path, env: dict | None = None, **overrides) -> Config:
    """기본 설정 + base 디렉터리 기준 상대경로. `overrides` 는 속성 덮어쓰기."""
    cfg = load_config(None, env or {})
    cfg.base_dir = str(base)
    cfg.state_dir = "state"
    cfg.log_dir = "logs"
    cfg.sample_dir = "sample"
    cfg.swing_state_dir = "swing-state"
    cfg.shared_lock_dir = "state"
    for key, value in overrides.items():
        setattr(cfg, key, value)
    # 기본 테스트 기준선은 '건강한 스윙 state(디렉터리 존재·보유 0)'다.
    # 기본값이 swing_exposure_strict=True 이므로 디렉터리가 없으면 모든 진입이 fail-closed 로 막힌다.
    # 장애·누락 시나리오는 각 테스트가 따로 만든다.
    Path(cfg.swing_state_path).mkdir(parents=True, exist_ok=True)
    return cfg


def series(prices, *, start: int = 901, volumes=None, step: int = 1) -> list[Bar]:
    """종가 목록 → 봉 목록. 시가는 직전 종가(첫 봉은 종가)."""
    bars: list[Bar] = []
    hhmm = int(start)
    previous = float(prices[0])
    cum = 0
    for index, price in enumerate(prices):
        volume = int(volumes[index]) if volumes else 1000
        cum += max(0, volume)
        bars.append(Bar(hhmm=hhmm, open=previous, high=float(price), low=float(price),
                        close=float(price), volume=volume, cum_volume=cum))
        previous = float(price)
        hhmm += step
    return bars


class TempCase(unittest.TestCase):
    """임시 디렉터리를 붙여 주는 기본 TestCase."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="intraday-test-")
        self.tmp = Path(self._tmp.name)
        self.cfg = make_config(self.tmp)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, name: str, text: str) -> Path:
        path = self.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path
