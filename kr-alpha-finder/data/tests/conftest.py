"""테스트 공통 설정 — 네트워크 없이 픽스처로만 돈다.

``kr-alpha-finder``를 ``sys.path``에 넣어 ``import data.krx_client``가
``kr-alpha-finder/data`` 패키지를 가리키게 한다. 저장소 루트의 ``data/``
(리포트 폴더)와 이름이 같으므로 경로를 명시적으로 앞에 둔다.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

PACKAGE_DIR = Path(__file__).resolve().parents[1]      # kr-alpha-finder/data
PROJECT_DIR = PACKAGE_DIR.parent                       # kr-alpha-finder
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"

if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))


def read_fixture(name: str) -> bytes:
    return (FIXTURES_DIR / name).read_bytes()


def json_fixture(name: str) -> dict:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


@pytest.fixture
def fixture_bytes():
    return read_fixture


@pytest.fixture
def fixture_json():
    return json_fixture
