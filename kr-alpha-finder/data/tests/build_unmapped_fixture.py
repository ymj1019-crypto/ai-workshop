#!/usr/bin/env python3
"""합성 fixture 생성기 — 미조인 분류표(109건) 검증용.

**실제 미조인 109건의 코드 목록은 저장소에 없다**(집 PC 결과에만 있다). 그래서
이 스크립트가 만드는 것은 **합성** 데이터이고, 이름도 전부 "합성…"이다.
실데이터가 들어오면 같은 CLI(``python3 -m data.unmapped``)를 실제 마스터
파티션에 돌리면 된다 — 코드는 fixture에 의존하지 않는다.

구성(합계 109건 = 코스피 107 + 코스닥 2):

===============  ====  ==========================================
원인              건수  처리 상태
===============  ====  ==========================================
우선주·종류주      100  EXCLUDE
리츠·선박           2  EXCLUDE
외국법인·KDR        1  EXCLUDE
스팩·영숫자         1  EXCLUDE
ETF·ETN            1  EXCLUDE
신규상장 시차       1  RETRY
코드 변경 후보      1  RELINK
보통주 미상(경보)   2  RETRY  ← 코스피 1 + 코스닥 1
===============  ====  ==========================================

여기에 **조인되는 보통주 40건**(코스피 30 + 코스닥 10)을 더해 마스터 149건을
만든다. 그래야 "미조인만 경보로 분리"가 표에서 눈으로 보인다.

    python3 data/tests/build_unmapped_fixture.py
"""

from __future__ import annotations

import json
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent / "fixtures" / "unmapped_109"
AS_OF = "2026-12-03"


def isin(ticker: str) -> str:
    """형식만 맞춘 합성 ISIN(KR7 + 6자리 + 00 + 검사숫자)."""

    digits = "".join(ch for ch in ticker if ch.isdigit()).ljust(6, "0")
    check = sum(int(d) for d in digits) % 10
    return f"KR7{digits}00{check}"


def master(
    ticker: str,
    name: str,
    *,
    market: str = "KOSPI",
    secugrp: str = "주권",
    kind: str = "보통주",
    list_dd: str = "20050101",
    cd: str | None = None,
) -> dict[str, str]:
    return {
        "ISU_CD": cd or isin(ticker),
        "ISU_SRT_CD": ticker,
        "ISU_NM": name,
        "LIST_DD": list_dd,
        "MKT_TP_NM": market,
        "SECUGRP_NM": secugrp,
        "KIND_STKCERT_TP_NM": kind,
        "PARVAL": "1000",
        "LIST_SHRS": "1000000",
    }


def build_rows() -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []

    # 100 우선주·종류주 (코스피)
    for index in range(100):
        ticker = f"{100001 + index:06d}"
        suffix = "우" if index % 3 == 0 else ("2우B" if index % 3 == 1 else "1우")
        rows.append(master(ticker, f"합성화학{index + 1}{suffix}", kind="우선주"))

    # 리츠·선박 (2)
    rows.append(master("103001", "합성리츠1호", market="KOSPI", secugrp="리츠", kind=""))
    rows.append(master("103002", "합성선박1호", market="KOSPI", secugrp="선박", kind=""))

    # 외국법인·KDR (1) — 9로 시작하는 코드
    rows.append(master("900001", "합성차이나KDR", market="KOSPI"))

    # 스팩·영숫자 티커 (1)
    rows.append(master("0010A0", "합성스팩1호", market="KOSPI", list_dd="20261001"))

    # ETF·ETN (1) — 코스닥
    rows.append(master("208001", "합성레버리지ETF", market="KOSDAQ"))

    # 신규상장 시차 (1) — 기준일 2026-12-03, 상장 2026-12-01 (3영업일)
    rows.append(master("105001", "합성신소재", market="KOSPI", list_dd="20261201"))

    # 코드 변경 후보 (1) — corpCode에 같은 이름의 법인이 다른 stock_code로 있다
    rows.append(master("106001", "합성물산보통주", market="KOSPI", list_dd="19990101"))

    # 보통주 미상 — 경보 (2)
    rows.append(master("107001", "합성정밀", market="KOSPI"))
    rows.append(master("207001", "합성바이오", market="KOSDAQ", list_dd="20150101"))

    # 조인되는 보통주 40건(코스피 30 + 코스닥 10)
    for index in range(30):
        rows.append(master(f"{110001 + index:06d}", f"합성상사{index + 1}", market="KOSPI"))
    for index in range(10):
        rows.append(master(f"{310001 + index:06d}", f"합성소재{index + 1}", market="KOSDAQ"))

    return rows


def build_corps(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    for row in rows:
        ticker = row["ISU_SRT_CD"]
        if ticker.startswith("1100") or ticker.startswith("3100"):
            entries.append(
                {
                    "corp_code": f"{int(ticker) + 500000:08d}",
                    "corp_name": row["ISU_NM"],
                    "stock_code": ticker,
                    "modify_date": "20261130",
                }
            )
    # 코드 변경 후보: 이름은 같고 stock_code가 다르다
    entries.append(
        {"corp_code": "00106077", "corp_name": "합성물산", "stock_code": "106777", "modify_date": "20261015"}
    )
    # 비상장 법인(stock_code 공란) — ⓑ 처리(제외)의 근거
    for index in range(3):
        entries.append(
            {"corp_code": f"0099900{index}", "corp_name": f"합성비상장{index + 1}", "stock_code": "", "modify_date": "20261101"}
        )
    return entries


def build_quotes(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    quotes: list[dict[str, str]] = []
    for row in rows:
        quotes.append(
            {
                "BAS_DD": "20261203",
                "ISU_CD": row["ISU_SRT_CD"],
                "ISU_NM": row["ISU_NM"],
                "MKT_NM": row["MKT_TP_NM"],
                "TDD_CLSPRC": "10000",
                "MKTCAP": "10000000000",
                "LIST_SHRS": "1000000",
            }
        )
    # 같은 종목의 중복 행(거래 증권 단위 반복) 250건 → 399건이 조인 가능
    mapped = [row for row in rows if row["ISU_SRT_CD"].startswith(("1100", "3100"))]
    for index in range(250):
        source = mapped[index % len(mapped)]
        quotes.append(
            {
                "BAS_DD": "20261203",
                "ISU_CD": source["ISU_SRT_CD"],
                "ISU_NM": source["ISU_NM"],
                "MKT_NM": source["MKT_TP_NM"],
                "TDD_CLSPRC": "10000",
                "MKTCAP": "10000000000",
                "LIST_SHRS": "1000000",
            }
        )
    # 마스터에 없는 코드 1건 → 실패율 1/400 = 0.25%
    quotes.append(
        {
            "BAS_DD": "20261203",
            "ISU_CD": "299999",
            "ISU_NM": "합성미등록",
            "MKT_NM": "KOSDAQ",
            "TDD_CLSPRC": "100",
            "MKTCAP": "1000",
            "LIST_SHRS": "10",
        }
    )
    return quotes


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    rows = build_rows()

    previous = [dict(row) for row in rows]
    # 11-30 스냅샷에서는 합성상사1의 ISIN이 달랐다 → 유효구간이 2개로 갈린다
    for row in previous:
        if row["ISU_SRT_CD"] == "110001":
            row["ISU_CD"] = "KR7110001009"

    payloads = {
        "master_20261203.json": {
            "synthetic": True,
            "as_of": AS_OF,
            "universe": {"total": 2772, "common": 2665},
            "note": "합성 fixture — 실제 미조인 109건 코드 목록이 아니다",
            "rows": rows,
        },
        "master_20261130.json": {
            "synthetic": True,
            "as_of": "2026-11-30",
            "universe": {"total": 2772, "common": 2665},
            "note": "ISIN 유효구간(코드 변경) 확인용 이전 스냅샷",
            "rows": previous,
        },
        "corp_codes.json": {
            "synthetic": True,
            "note": "OpenDART corpCode.xml 항목 형태(법인당 stock_code 1개, 비상장은 공란)",
            "corp_codes": build_corps(rows),
        },
        "quotes_20261203.json": {
            "synthetic": True,
            "as_of": AS_OF,
            "note": "2단 조인 실패율 계산용 — 400건 중 1건 실패(0.25%)",
            "rows": build_quotes(rows),
        },
    }
    for name, payload in payloads.items():
        path = OUT_DIR / name
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {path.relative_to(Path(__file__).resolve().parents[2])} ({path.stat().st_size:,}B)")


if __name__ == "__main__":
    main()
