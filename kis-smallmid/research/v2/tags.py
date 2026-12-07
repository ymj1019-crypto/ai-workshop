"""Sector tagger, lifted verbatim from v1's ``replay.py`` ``tag()``.

It is kept separate because it is a *snapshot* rule: it reads today's industry
and product description and applies it to every past session. That is the
post-hoc tag bias the audit lists under data bias (#10 lower down). The engine can
refuse it (``allow_tag_lookahead=False``); the real-data replay has to allow it,
because no dated industry master exists, and says so in every manifest.
"""

from __future__ import annotations

import re

_PATTERNS = (
    ("SEC", r"정보보호|정보 보안|정보보안|사이버.?보안|보안.?솔루션|네트워크.?보안|암호인증|보안소프트웨어"),
    ("SFT", r"소프트웨어|시스템 통합|자료처리|정보 서비스|호스팅"),
    ("PRT", r"반도체|전자부품|이차전지|광학기기|컴퓨터 및 주변"),
    ("PWR", r"전동기|발전기|전기장비|케이블|일반 목적용 기계"),
)
_CAPEX = re.compile(r"반도체|디스플레이|배터리|이차전지|2차전지|PCB|웨이퍼|OLED", re.I)
_MACHINE = re.compile(r"로봇|자동화|전력|기계|펌프|밸브|공작|장비")


def v1_tagger(industry: str, products: str = "") -> str:
    if _PATTERNS[0][1] and re.search(_PATTERNS[0][1], products):
        return "SEC"
    for tag, pat in _PATTERNS[1:]:
        if re.search(pat, industry):
            return tag
    if "특수 목적용 기계" in industry:
        if _CAPEX.search(products):
            return "PRT"
        if _MACHINE.search(products):
            return "PWR"
    return ""


def is_common_stock(code: str, name: str) -> bool:
    """6-digit common stock, no SPAC / REIT / preferred share."""
    if not re.fullmatch(r"[0-9A-Z]{6}", str(code)):
        return False
    bad = r"스팩|SPAC|기업인수목적|리츠|(?:[1-9]?우[B]?)$"
    return not re.search(bad, str(name or ""), re.IGNORECASE)
