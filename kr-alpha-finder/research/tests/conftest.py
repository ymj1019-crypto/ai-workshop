"""Shared fixtures. The synthetic store is built once per session and never
mutated: tests that need future data clone it first.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_finder.backtest import PipelineConfig, run_pipeline  # noqa: E402
from alpha_finder.fixtures import T0, build_full_fixture  # noqa: E402


@pytest.fixture(scope="session")
def store():
    return build_full_fixture("session")


@pytest.fixture(scope="session")
def result(store):
    return run_pipeline(store, T0, PipelineConfig())


@pytest.fixture()
def t0():
    return T0
