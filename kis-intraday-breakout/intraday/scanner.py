"""시장 전체(코스피·코스닥) 급등·돌파 스캐너 — 2단계 분리(S0 0콜 → S1 상세).

설계: PR #42 `data/reports/taboi-market-breakout-scanner-design-20261223.md` (커밋 572906a).
이 모듈은 **조회 전용**이다. 주문 경로·주문 TR 은 없다.

* **S0 (0콜)** — KIS 순위 응답만으로 거른다: 당일 등락 +1~+10% · 가격 5,000~150,000원 ·
  당일 누적 거래대금 ≥ 30억 원 · ETF/ETN/스팩/관리/거래정지 제외(코드·종목명 이중 필터).
* **S1** — S0 통과 후보(최대 `s1_candidate_cap`)에 대해 일봉(1일 1캐시) + 현재가 1콜 →
  RVOL 사전값 ≥ 1.5 · C7(전일 확정 5일선 위) · C8(스프레드 ≤ 3틱) · VI/거래정지 제외 →
  상위 `top_n`(기본 5)을 `state/scanner/watch-{day}.json` 에 원자적 저장.
* 감시목록에는 `watch_ttl_min`(기본 20분) hysteresis 를 둔다 — 방금까지 후보였던 종목은
  잠시 빠져도 수명 동안 유지한다.

모든 임계값은 `config.universe.scanner` 로 노출되어 있다(코드 수정 없이 1줄 설정으로 조정).
임계값 중 실호출로 확인하지 못한 값(제외 코드 자릿수·`FID_PRC_CLS_CODE` 정렬 등)은
`config.example.json` 주석에 "집 PC 실호출 검증 필요"로 표시했다.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .clock import KST, diff_minutes, elapsed_fraction, now_kst
from .config import HARD_WATCH_TOP_N, Config, ScannerConfig
from .errors import QuoteFailed
from .feed_naver import daily_stats
from .feed_rest import (PATH_RANK_FLUCTUATION, PATH_RANK_VOLUME, PATH_RANK_VOLUME_POWER,
                        TR_RANK_FLUCTUATION, TR_RANK_VOLUME, TR_RANK_VOLUME_POWER,
                        KisCallError, Quote, parse_book, parse_daily_rows, parse_quote)
from .ratelimit import CallPacer, call_with_retry, is_retryable
from .state import atomic_write_json
from .ticks import ticks_between

HARD_S1_CANDIDATE_CAP = 150
VOLUME_SORT_AXES = {"3": "value_rank", "1": "volume_growth", "2": "volume_turnover",
                    "4": "value_turnover"}
# FHPST01700000(등락률 순위, 공식 「국내주식 등락률 순위[v1_국내주식-088]」) 파라미터 규격.
# 2026-12-24 집 PC 실호출이 `OPSQ2002 ERROR INVALID INPUT_FILED_SIZE [FID_RANK_SORT_CLS_CODE] [4]`
# 로 거절된 원인은 4자리 `"0000"` 이었다 — 공식 길이는 2, 값은 0:상승율순 1:하락율순
# 2:시가대비상승율 3:시가대비하락율 4:변동율. 그래서 상승율순은 1자리 `"0"` 이다.
FLUCTUATION_RANK_SORT_UP = "0"
# 등락률 순위 공식 문서가 `0:전체` 만 정의하는 칸(대상·제외·분류)과 `FID_INPUT_CNT_1`(0:전체/당일).
FLUCTUATION_ALL = "0"
# 거래량 순위(FHPST01710000)·체결강도 상위(FHPST01680000) 공식 문서에서 `0:전체` 인 대상 구분 코드.
RANK_TRGT_ALL = "0"
WATCHLIST_PRODUCER = "kis-intraday-breakout.scanner/v0.3.0"
_CODE_RE = re.compile(r"^\d{6}$")
_PREFERRED_NAME_RE = re.compile(r"(우|우B|우C|우선주|\d우B?)$")
S1_REQUIRED_KEYS = ("symbol", "name", "price", "change_pct", "turnover_krw", "sources",
                    "last_seen_hhmm")
WATCHLIST_TOP_KEYS = ("day", "producer", "generated_at", "payload_sha256", "symbols", "entries")


def payload_digest(payload: Mapping[str, Any]) -> str:
    """`payload_sha256` 를 뺀 나머지의 정규화 JSON(SHA-256) — watch 파일 무결성 검증용."""
    body = {key: value for key, value in payload.items() if key != "payload_sha256"}
    canonical = json.dumps(body, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _parse_iso(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=KST)
    return moment


class WatchlistError(ValueError):
    """watch-{day}.json / candidates-{day}.json 형식 검증 실패."""


# ---------------------------------------------------------------- 파라미터 빌더
def _volume_floor(sc: ScannerConfig) -> str:
    """`FID_VOL_CNT`(거래량 ~ 하한) — 0 이면 공란(전체).

    예전에는 거래량 순위 요청에 `s1_candidate_cap`(후보 수 상한)을 넣어 **최소 거래량 30주**
    필터가 됐다. 공식 문서의 `FID_VOL_CNT` 는 '거래량 ~'(하한)이며 전체 대상일 때는 공란이다.
    후보 수 상한은 요청이 아니라 로컬 `s1_candidate_cap` 이 거른다.
    """
    floor = int(sc.min_volume)
    return str(floor) if floor > 0 else ""


def volume_rank_params(cfg: Config, market: str, *, sort: str | None = None) -> dict:
    """거래대금/거래량 순위 `FHPST01710000` 파라미터(공식 「거래량순위[v1_국내주식-047]」).

    `sort` 는 `FID_BLNG_CLS_CODE` — 3 거래금액순(기본), 1 거래증가율, 2 평균거래회전율,
    4 평균거래금액회전율.

    * `FID_TRGT_CLS_CODE` — 9자리 비트열(증거금 30/40/50/60/100%, 신용보증금 30/40/50/60%) `"111111111"`.
    * `FID_TRGT_EXLS_CLS_CODE` — 공식은 **10자리** 비트열(투자위험/경고/주의, 관리종목, 정리매매,
      불성실공시, 우선주, 거래정지, ETF, ETN, 신용주문불가, SPAC). 설정 `trgt_exls_code` 기본값을
      문서 길이에 맞춰 `"0000001111"`(ETF·ETN·신용주문불가·SPAC 제외)로 바꿨다.
    * `FID_VOL_CNT` — 거래량 하한(전체면 공란). `FID_INPUT_DATE_1` — 공란.
    """
    sc = cfg.universe.scanner
    return {
        "FID_COND_MRKT_DIV_CODE": "J",
        "FID_COND_SCR_DIV_CODE": "20171",
        "FID_INPUT_ISCD": str(market),
        "FID_DIV_CLS_CODE": str(sc.div_cls_code),
        "FID_BLNG_CLS_CODE": str(sc.rank_sort_volume if sort is None else sort),
        "FID_TRGT_CLS_CODE": "111111111",
        "FID_TRGT_EXLS_CLS_CODE": str(sc.trgt_exls_code),
        "FID_INPUT_PRICE_1": str(int(sc.min_price)),
        "FID_INPUT_PRICE_2": str(int(sc.max_price)),
        "FID_VOL_CNT": _volume_floor(sc),
        "FID_INPUT_DATE_1": "",
    }


def fluctuation_params(cfg: Config, market: str) -> dict:
    """등락률순위 `FHPST01700000` 파라미터 — 공식 「국내주식 등락률 순위[v1_국내주식-088]」.

    * `FID_RANK_SORT_CLS_CODE` — 길이 2. `"0"` 상승율순(1 하락율순 2 시가대비상승율
      3 시가대비하락율 4 변동율). 4자리 `"0000"` 은 2026-12-24 실호출에서
      `OPSQ2002 INVALID INPUT_FILED_SIZE [FID_RANK_SORT_CLS_CODE] [4]` 로 거절됐다.
    * `FID_PRC_CLS_CODE` — 상승율순일 때 `0` 저가대비 / `1` 종가대비(전일 종가 대비) → 설정값(기본 1).
    * `FID_INPUT_CNT_1` — `0` 전체(공식 예제 값, 0:전체 · 누적일수). 응답은 한 번에 최대 30건이다.
      (후보 수 상한은 로컬 `s1_candidate_cap` 이 거른다.)
    * `FID_TRGT_CLS_CODE`·`FID_TRGT_EXLS_CLS_CODE`·`FID_DIV_CLS_CODE` — 공식 문서는 모두 `0:전체`만
      정의한다(거래량순위의 9자리·10자리 비트열과 다르다). `0` 을 보내고 ETF/ETN·우선주·관리
      제외는 S0 로컬 필터가 맡는다.
    * `FID_VOL_CNT` — `""`(전체 거래량). `FID_RSFL_RATE1/2` — 등락률 하한/상한(%, `1.00`~`10.00`).
    """
    sc = cfg.universe.scanner
    return {
        "FID_RSFL_RATE2": f"{float(sc.max_change_pct):.2f}",
        "FID_COND_MRKT_DIV_CODE": "J",
        "FID_COND_SCR_DIV_CODE": "20170",
        "FID_INPUT_ISCD": str(market),
        "FID_RANK_SORT_CLS_CODE": FLUCTUATION_RANK_SORT_UP,
        "FID_INPUT_CNT_1": FLUCTUATION_ALL,
        "FID_PRC_CLS_CODE": str(sc.rank_sort_fluctuation),
        "FID_INPUT_PRICE_1": str(int(sc.min_price)),
        "FID_INPUT_PRICE_2": str(int(sc.max_price)),
        "FID_VOL_CNT": "",
        "FID_TRGT_CLS_CODE": FLUCTUATION_ALL,
        "FID_TRGT_EXLS_CLS_CODE": FLUCTUATION_ALL,
        "FID_DIV_CLS_CODE": FLUCTUATION_ALL,
        "FID_RSFL_RATE1": f"{float(sc.min_change_pct):.2f}",
    }


def volume_power_params(cfg: Config, market: str = "0000") -> dict:
    """체결강도 상위 `FHPST01680000` 파라미터(공식 「국내주식 체결강도 상위[v1_국내주식-101]」).

    PR #43 Stage 0 5콜의 5번째(선택). 공식 파라미터는 9개다 — 시장·화면(20168)·종목코드·분류·
    가격1/2·거래량(`FID_VOL_CNT`)·대상(`0:전체`)·제외(`0:전체`). 예전 요청에는 규격에 없는
    `FID_INPUT_CNT_1` 이 들어가고 `FID_VOL_CNT` 가 빠져 있었다(OPSQ2002 잠재 원인).
    """
    sc = cfg.universe.scanner
    return {
        "FID_TRGT_EXLS_CLS_CODE": RANK_TRGT_ALL,
        "FID_COND_MRKT_DIV_CODE": "J",
        "FID_COND_SCR_DIV_CODE": "20168",
        "FID_INPUT_ISCD": str(market),
        "FID_DIV_CLS_CODE": str(sc.div_cls_code),
        "FID_INPUT_PRICE_1": str(int(sc.min_price)),
        "FID_INPUT_PRICE_2": str(int(sc.max_price)),
        "FID_VOL_CNT": _volume_floor(sc),
        "FID_TRGT_CLS_CODE": RANK_TRGT_ALL,
    }


def build_rank_requests(cfg: Config) -> list[dict]:
    """한 사이클에 보낼 순위 조회 목록.

    * 기본(오늘 첫 섀도, PR #42 안): 거래대금 + 등락률 × 시장 1개 = **2콜**.
    * PR #43 Stage 0 5콜: `market_codes ["0001","1001"]` + `volume_power true` = 2×2+1 = 5콜.
    * 확장 축: `extra_volume_sorts ["1","4"]` 로 거래증가율·평균거래금액회전율 축을 더한다.
    """
    requests: list[dict] = []
    scanner = cfg.universe.scanner
    for market in scanner.market_codes:
        for source in scanner.sources:
            if source == "value_rank":
                primary = str(scanner.rank_sort_volume)
                requests.append({"kind": "volume_rank", "source": "value_rank",
                                 "market": str(market), "sort": primary,
                                 "label": f"value_rank:{market}",
                                 "tr_id": TR_RANK_VOLUME, "path": PATH_RANK_VOLUME,
                                 "params": volume_rank_params(cfg, market)})
                for sort in scanner.extra_volume_sorts:
                    if str(sort) == primary:
                        continue
                    axis = VOLUME_SORT_AXES.get(str(sort), f"volume_rank_{sort}")
                    requests.append({"kind": "volume_rank", "source": axis,
                                     "market": str(market), "sort": str(sort),
                                     "label": f"{axis}:{market}",
                                     "tr_id": TR_RANK_VOLUME, "path": PATH_RANK_VOLUME,
                                     "params": volume_rank_params(cfg, market, sort=str(sort))})
            elif source == "fluctuation":
                requests.append({"kind": "fluctuation", "source": "fluctuation",
                                 "market": str(market), "sort": str(scanner.rank_sort_fluctuation),
                                 "label": f"fluctuation:{market}",
                                 "tr_id": TR_RANK_FLUCTUATION,
                                 "path": PATH_RANK_FLUCTUATION,
                                 "params": fluctuation_params(cfg, market)})
    if scanner.volume_power:
        requests.append({"kind": "volume_power", "source": "volume_power", "market": "0000",
                         "sort": "", "label": "volume_power:0000",
                         "tr_id": TR_RANK_VOLUME_POWER, "path": PATH_RANK_VOLUME_POWER,
                         "params": volume_power_params(cfg)})
    return requests


# ---------------------------------------------------------------- 순위 응답 파싱
def _num(value: Any, default: float = 0.0) -> float:
    try:
        if value in (None, ""):
            return default
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class RankRow:
    """순위 API 응답 한 행(정규화) — S0 는 이 행만으로 판정한다(0콜)."""

    code: str
    name: str
    price: float
    change_pct: float
    volume: int
    turnover: float
    avg_volume: float = 0.0
    avg_turnover: float = 0.0
    market: str = ""
    source: str = ""
    halted: bool = False
    managed: bool = False

    def to_dict(self) -> dict:
        return {"symbol": self.code, "name": self.name, "price": self.price,
                "change_pct": self.change_pct, "volume": self.volume,
                "turnover": self.turnover, "avg_volume": self.avg_volume,
                "avg_turnover": self.avg_turnover, "market": self.market,
                "source": self.source, "halted": self.halted, "managed": self.managed}


def _first(mapping: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping.get(key) not in (None, ""):
            return mapping.get(key)
    return None


def parse_rank_rows(envelope: Mapping[str, Any], *, source: str = "",
                    market: str = "") -> list[RankRow]:
    """순위 응답 → RankRow 목록.

    파서 함정(설계 §1.1): ① 거래대금순위 코드 키 `mksc_shrn_iscd`, 등락률순위 `stck_shrn_iscd`
    ② 응답 키 `output`/`Output` 둘 다 허용 — 둘 다 받는다.
    """
    if not isinstance(envelope, Mapping):
        raise QuoteFailed("순위 응답 형식이 아닙니다.")
    if str(envelope.get("rt_cd", "1")) != "0":
        raise KisCallError(
            f"순위 조회 실패({source}:{market}) rt_cd={envelope.get('rt_cd')} "
            f"msg={envelope.get('msg1') or envelope.get('msg')}",
            msg_cd=str(envelope.get("msg_cd") or ""))
    container = envelope.get("output")
    if container in (None, ""):
        container = envelope.get("Output")
    if isinstance(container, Mapping):
        container = [container]
    if not isinstance(container, Iterable) or isinstance(container, (str, bytes)):
        return []
    rows: list[RankRow] = []
    for raw in container:
        if not isinstance(raw, Mapping):
            continue
        code = str(_first(raw, "mksc_shrn_iscd", "stck_shrn_iscd", "stck_code", "code",
                          "pdno") or "").strip()
        if not code:
            continue
        name = str(_first(raw, "hts_kor_isnm", "prdt_name", "name") or "").strip()
        price = _num(_first(raw, "stck_prpr", "price"), 0.0)
        change_pct = _num(_first(raw, "prdy_ctrt", "change_pct"), 0.0)
        volume = int(_num(_first(raw, "acml_vol", "volume"), 0.0))
        turnover = _num(_first(raw, "acml_tr_pbmn", "turnover"), 0.0)
        if turnover <= 0 and price > 0 and volume > 0:
            turnover = price * volume
        avg_volume = _num(_first(raw, "avrg_vol", "avg_volume"), 0.0)
        avg_turnover = _num(_first(raw, "avrg_tr_pbmn", "avg_turnover"), 0.0)
        halted = (str(raw.get("trht_yn") or "").upper() == "Y"
                  or str(raw.get("temp_stop_yn") or "").upper() == "Y"
                  or str(raw.get("halted") or "").upper() in ("Y", "TRUE", "1"))
        warn_code = str(raw.get("mrkt_warn_cls_code") or "").strip()
        managed = (bool(raw.get("is_managed"))
                   or (bool(warn_code) and warn_code not in ("0", "00"))
                   or str(raw.get("managed") or "").upper() in ("Y", "TRUE", "1"))
        rows.append(RankRow(code=code, name=name, price=price, change_pct=change_pct,
                            volume=volume, turnover=turnover, avg_volume=avg_volume,
                            avg_turnover=avg_turnover, market=str(market), source=str(source),
                            halted=halted, managed=managed))
    return rows


# ---------------------------------------------------------------- S0 (0콜)
def code_excluded(code: str, scanner: ScannerConfig) -> str:
    """코드 필터 — 6자리 종목코드 형식 · 제외 코드 · 제외 접두(기본 '5' = ETN 대역)."""
    text = str(code).strip()
    if not _CODE_RE.match(text):
        return "S0_CODE"
    if text in set(scanner.exclude_codes):
        return "S0_EXCLUDE_CODE"
    for prefix in scanner.exclude_code_prefixes:
        if prefix and text.startswith(str(prefix)):
            return "S0_EXCLUDE_CODE"
    return ""


def name_excluded(name: str, scanner: ScannerConfig) -> bool:
    """종목명 키워드 필터 — 보수적 제외(오탐이면 후보 하나 놓칠 뿐)."""
    text = str(name or "").upper()
    if not text:
        return False
    return any(str(keyword).upper() in text
               for keyword in scanner.exclude_names if str(keyword).strip())


def preferred_excluded(code: str, name: str, scanner: ScannerConfig) -> bool:
    """우선주 제외 — 코드 끝자리(기본 5·7·9) 또는 종목명 끝 '우/우B/우C/우선주'."""
    text = str(code or "").strip()
    suffixes = tuple(str(suffix) for suffix in scanner.exclude_preferred_suffixes)
    if suffixes and text.endswith(suffixes):
        return True
    return bool(_PREFERRED_NAME_RE.search(str(name or "").strip()))


def turnover_threshold(scanner: ScannerConfig, hhmm: int | None = None) -> float:
    """당일 거래대금 하한 — 기본은 고정 `min_turnover_krw`.

    `min_turnover_time_weighted=true` 면 `30억 × max(경과분/390, 0.05)`(하한
    `min_turnover_floor_krw`)로 시간 보정한다(뮤즈 권고 — 오전 편향 완화, 기본 꺼짐).
    """
    base = float(scanner.min_turnover_krw)
    if not scanner.min_turnover_time_weighted:
        return base
    fraction = elapsed_fraction(int(hhmm if hhmm is not None else 900))
    return max(float(scanner.min_turnover_floor_krw), base * fraction)


def evaluate_s0(row: RankRow, scanner: ScannerConfig,
                hhmm: int | None = None) -> tuple[bool, list[str]]:
    """S0 1차 필터 — 순위 응답만으로 판정한다(KIS 콜 0)."""
    reasons: list[str] = []
    code_reason = code_excluded(row.code, scanner)
    if code_reason:
        reasons.append(code_reason)
    if name_excluded(row.name, scanner):
        reasons.append("S0_EXCLUDE_NAME")
    if preferred_excluded(row.code, row.name, scanner):
        reasons.append("S0_EXCLUDE_PREFERRED")
    if row.halted:
        reasons.append("S0_HALTED")
    if row.managed:
        reasons.append("S0_MANAGED")
    price = float(row.price or 0.0)
    if price <= 0 or price < float(scanner.min_price) or price > float(scanner.max_price):
        reasons.append("S0_PRICE")
    change = float(row.change_pct)
    if change < float(scanner.min_change_pct) - 1e-9:
        reasons.append("S0_CHANGE_LOW")
    elif change > float(scanner.max_change_pct) + 1e-9:
        reasons.append("S0_CHANGE_HIGH")
    turnover = float(row.turnover or 0.0)
    if turnover <= 0 and price > 0 and row.volume > 0:
        turnover = price * int(row.volume)
    if turnover < turnover_threshold(scanner, hhmm):
        reasons.append("S0_TURNOVER")
    if int(scanner.min_volume) > 0 and int(row.volume) < int(scanner.min_volume):
        reasons.append("S0_VOLUME")
    return (not reasons), reasons


# ---------------------------------------------------------------- S1 (상세)
def rvol_pre(volume: float, avg_volume: float, hhmm: int) -> float:
    """RVOL 사전값 — (누적거래량 / 20일 평균 거래량) ÷ max(경과분/390, 0.05)."""
    if avg_volume <= 0:
        return 0.0
    return (float(volume) / float(avg_volume)) / elapsed_fraction(int(hhmm))


@dataclass
class S1Result:
    symbol: str
    name: str
    passed: bool
    reasons: list[str] = field(default_factory=list)
    price: float = 0.0
    change_pct: float = 0.0
    rvol_pre: float = 0.0
    ma5: float = 0.0
    spread_ticks: int = 999
    checks: dict = field(default_factory=dict)


def evaluate_s1(candidate: Mapping[str, Any], quote: Quote | None,
                daily_rows: list[dict], day: str, cfg: Config, hhmm: int) -> S1Result:
    """S1 2차 필터 — RVOL 사전 1.5 · C7 5일선 위 · C8 스프레드 ≤3틱 · VI/거래정지 제외.

    전일 종가 대조 — 현재가 응답의 `stck_sdpr`(기준가)와 직전 거래일 일봉 `stck_clpr`
    (`daily_stats.prev_close`)이 `gates.prev_close_tolerance_pct` 를 넘게 갈리면 `S1_PREV_CLOSE`
    로 탈락시킨다. 둘이 갈린 날은 등락률·F1(+10%) 경계가 소스에 따라 뒤집히므로(2026-12-14
    리허설 사례) 보수적으로 그 종목을 건너뛴다. `stck_sdpr` 가 없는 응답이면 일봉만으로 판정한다.
    """
    sc = cfg.universe.scanner
    reasons: list[str] = []
    checks: dict[str, Any] = {}
    stats = daily_stats(list(daily_rows or []), str(day))
    symbol = str(candidate.get("symbol") or candidate.get("code") or "")
    name = str(candidate.get("name") or "")
    result = S1Result(symbol=symbol, name=name, passed=False, checks=checks)

    if quote is None:
        result.reasons = ["S1_QUOTE_MISSING"]
        return result

    price = float(quote.last) if quote.last > 0 else float(candidate.get("price") or 0.0)
    result.price = price
    checks["price"] = price
    if price <= 0 or price < float(sc.min_price) or price > float(sc.max_price):
        reasons.append("S1_PRICE")

    change = float(quote.change_pct) if quote.change_pct else float(candidate.get("change_pct") or 0.0)
    result.change_pct = change
    checks["change_pct"] = round(change, 3)
    if change > float(sc.max_change_pct) + 1e-9:
        reasons.append("F1")          # +10% 초과 — F1 영구 금지와 같은 경계
    elif change < float(sc.min_change_pct) - 1e-9:
        reasons.append("S1_CHANGE_LOW")

    # 전일 종가 대조 — 현재가 기준가(stck_sdpr) vs 직전 거래일 일봉 종가(stck_clpr)
    prev_close_quote = float(getattr(quote, "prev_close", 0) or 0.0)
    prev_close_daily = float(stats.prev_close or 0.0)
    checks["prev_close_quote"] = prev_close_quote
    checks["prev_close_daily"] = prev_close_daily
    prev_close_tolerance = float(getattr(getattr(cfg, "gates", None),
                                        "prev_close_tolerance_pct", 0.3))
    if prev_close_quote > 0 and prev_close_daily > 0:
        diff_pct = abs(prev_close_quote - prev_close_daily) / prev_close_daily * 100.0
        checks["prev_close_diff_pct"] = round(diff_pct, 3)
        if diff_pct > prev_close_tolerance + 1e-9:
            reasons.append("S1_PREV_CLOSE")

    if stats.sessions < int(sc.min_history_days):
        reasons.append("S1_HISTORY")
    if float(stats.avg_turnover_20 or 0.0) < float(sc.min_avg_turnover_krw):
        reasons.append("S1_AVG_TURNOVER")

    volume = int(quote.volume) if quote.volume > 0 else int(candidate.get("volume") or 0)
    avg_volume = float(stats.avg_volume_20 or 0.0) or float(candidate.get("avg_volume") or 0.0)
    rvol_value = rvol_pre(volume, avg_volume, int(hhmm))
    result.rvol_pre = rvol_value
    checks["rvol_pre"] = round(rvol_value, 3)
    if rvol_value < float(sc.rvol_prefilter_min):
        reasons.append("S1_RVOL")

    ma5 = float(stats.ma5 or 0.0)
    result.ma5 = ma5
    checks["ma5"] = round(ma5, 2)
    if ma5 > 0 and price < ma5:
        reasons.append("C7")

    gap_base = prev_close_quote if prev_close_quote > 0 else prev_close_daily
    if float(sc.max_gap_pct) > 0 and quote.open > 0 and gap_base > 0:
        gap_pct = (float(quote.open) / gap_base - 1.0) * 100.0
        checks["gap_pct"] = round(gap_pct, 2)
        if gap_pct > float(sc.max_gap_pct):
            reasons.append("S1_GAP")     # 시초 갭 상한(옵션, 기본 꺼짐) — 갭 종목 C4-A 완화
    if quote.halted:
        reasons.append("F6")
    if quote.vi_active:
        reasons.append("F5")
    if quote.ask1 > 0 and quote.bid1 > 0 and quote.last > 0:
        spread = ticks_between(quote.ask1, quote.bid1, quote.last)
    else:
        spread = 999                     # 호가 공백 — 아주 넓다고 본다
    result.spread_ticks = int(spread)
    checks["spread_ticks"] = int(spread)
    if int(spread) > int(cfg.entry.max_spread_ticks):
        reasons.append("C8")

    result.reasons = reasons
    result.passed = not reasons
    return result


# ---------------------------------------------------------------- 합집합·순위
def merge_candidates(rows_by_source: Mapping[str, Iterable[RankRow]]) -> list[dict]:
    """여러 순위 소스의 S0 통과 행을 합집합으로 합치고 중복 등장 소스 수를 남긴다."""
    merged: dict[str, dict] = {}
    for source, rows in rows_by_source.items():
        for row in rows or []:
            code = str(row.code).strip()
            if not _CODE_RE.match(code):
                continue
            slot = merged.get(code)
            if slot is None:
                slot = {"symbol": code, "name": row.name, "price": float(row.price),
                        "change_pct": float(row.change_pct), "volume": int(row.volume),
                        "turnover": float(row.turnover), "avg_volume": float(row.avg_volume),
                        "avg_turnover": float(row.avg_turnover),
                        "sources": [str(source)], "markets": [row.market] if row.market else []}
                merged[code] = slot
            else:
                if str(source) not in slot["sources"]:
                    slot["sources"].append(str(source))
                if row.market and row.market not in slot["markets"]:
                    slot["markets"].append(row.market)
                if float(row.turnover) > slot["turnover"]:
                    slot["turnover"] = float(row.turnover)
                    slot["volume"] = int(row.volume)
                    slot["price"] = float(row.price)
                    slot["change_pct"] = float(row.change_pct)
                if float(row.avg_volume) > slot["avg_volume"]:
                    slot["avg_volume"] = float(row.avg_volume)
                if not slot.get("name") and row.name:
                    slot["name"] = row.name
    return rank_candidates(list(merged.values()))


def rank_candidates(candidates: list[dict]) -> list[dict]:
    """중복 소스 수 → 당일 거래대금 → 등락률 순(동률은 코드 오름차순)."""
    return sorted(candidates, key=lambda c: (-len(c.get("sources") or []),
                                              -float(c.get("turnover") or 0.0),
                                              -float(c.get("change_pct") or 0.0),
                                              str(c.get("symbol") or "")))


# ---------------------------------------------------------------- watch-{day}.json
@dataclass
class Watchlist:
    day: str = ""
    symbols: tuple[str, ...] = ()
    entries: tuple[dict, ...] = ()
    generated_at: str = ""
    valid: bool = False
    error: str = ""


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _check_entry(entry: Any, index: int) -> dict:
    if not isinstance(entry, Mapping):
        raise WatchlistError(f"entries[{index}] 는 객체여야 합니다.")
    for key in S1_REQUIRED_KEYS:
        if key not in entry:
            raise WatchlistError(f"entries[{index}] 에 필수 키가 없습니다: {key}")
    code = entry.get("symbol")
    if not isinstance(code, str) or not _CODE_RE.match(code):
        raise WatchlistError(f"entries[{index}].symbol 이 6자리 종목코드가 아닙니다: {code!r}")
    if not isinstance(entry.get("name"), str):
        raise WatchlistError(f"entries[{index}].name 은 문자열이어야 합니다.")
    if not _is_number(entry.get("price")) or float(entry.get("price")) <= 0:
        raise WatchlistError(f"entries[{index}].price 는 양수여야 합니다: {entry.get('price')!r}")
    if not _is_number(entry.get("change_pct")):
        raise WatchlistError(f"entries[{index}].change_pct 는 숫자여야 합니다.")
    if not _is_number(entry.get("turnover_krw")) or float(entry.get("turnover_krw")) < 0:
        raise WatchlistError(f"entries[{index}].turnover_krw 는 0 이상 숫자여야 합니다.")
    sources = entry.get("sources")
    if not isinstance(sources, (list, tuple)) or not all(isinstance(s, str) for s in sources):
        raise WatchlistError(f"entries[{index}].sources 는 문자열 목록이어야 합니다.")
    last_seen = entry.get("last_seen_hhmm")
    if isinstance(last_seen, bool) or not isinstance(last_seen, (int, float)):
        raise WatchlistError(f"entries[{index}].last_seen_hhmm 은 정수 시각이어야 합니다.")
    if not (0 <= int(last_seen) <= 2359):
        raise WatchlistError(f"entries[{index}].last_seen_hhmm 범위 오류: {last_seen!r}")
    return dict(entry)


def validate_watchlist(payload: Any, *, day: str | None = None,
                       max_top_n: int = HARD_WATCH_TOP_N,
                       producer: str | None = None, now: datetime | None = None,
                       ttl_min: int | None = None) -> list[dict]:
    """`watch-{day}.json` 무결성 검증 — 통과하면 entries, 실패하면 WatchlistError.

    뮤즈 P0 #3: ① `producer`(생성 주체) ② `generated_at`(당일·TTL 신선도) ③ `payload_sha256`
    (내용 SHA-256)을 모두 검사한다. 불일치·만료·훼손이면 예외 → 호출부가 fail-closed.
    """
    if not isinstance(payload, Mapping):
        raise WatchlistError("watch 파일 최상위는 객체여야 합니다.")
    if day is not None and str(payload.get("day") or "") != str(day):
        raise WatchlistError(f"watch 파일의 day 가 다릅니다: {payload.get('day')!r} ≠ {day!r}")
    file_producer = payload.get("producer")
    if not isinstance(file_producer, str) or not file_producer.strip():
        raise WatchlistError("watch 파일에 producer 가 없습니다.")
    if producer is not None and file_producer != producer:
        raise WatchlistError(f"watch 파일의 producer 가 다릅니다: {file_producer!r} ≠ {producer!r}")
    digest = payload.get("payload_sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise WatchlistError("watch 파일에 payload_sha256 이 없거나 형식이 아닙니다.")
    expected = payload_digest(payload)
    if not hmac.compare_digest(digest, expected):
        raise WatchlistError("watch 파일 내용 해시(payload_sha256)가 맞지 않습니다 — 훼손 의심.")
    generated = _parse_iso(payload.get("generated_at"))
    if generated is None:
        raise WatchlistError("watch 파일의 generated_at 이 없거나 ISO 시각이 아닙니다.")
    file_day = str(payload.get("day") or "")
    if generated.date().isoformat() != file_day:
        raise WatchlistError(f"watch 파일 generated_at 날짜가 day 와 다릅니다: "
                             f"{payload.get('generated_at')!r} vs {file_day!r}")
    if now is not None:
        now_aware = now if now.tzinfo is not None else now.replace(tzinfo=KST)
        age = (now_aware - generated).total_seconds()
        if age < -300:
            raise WatchlistError(f"watch 파일 generated_at 이 미래입니다: {payload.get('generated_at')!r}")
        if ttl_min is not None and age > int(ttl_min) * 60:
            raise WatchlistError(f"watch 파일이 오래됐습니다(신선도 {int(ttl_min)}분 초과): "
                                 f"generated_at={payload.get('generated_at')!r}")
    symbols = payload.get("symbols")
    if not isinstance(symbols, list):
        raise WatchlistError("watch 파일의 symbols 는 목록이어야 합니다.")
    if len(symbols) > int(max_top_n):
        raise WatchlistError(f"watch 파일 symbols 가 상한 {max_top_n}개를 넘었습니다: {len(symbols)}")
    seen: set[str] = set()
    for code in symbols:
        if not isinstance(code, str) or not _CODE_RE.match(code):
            raise WatchlistError(f"watch 파일 symbols 에 6자리 종목코드가 아닌 값이 있습니다: {code!r}")
        if code in seen:
            raise WatchlistError(f"watch 파일 symbols 에 중복이 있습니다: {code}")
        seen.add(code)
    entries = payload.get("entries")
    if not isinstance(entries, list):
        raise WatchlistError("watch 파일의 entries 는 목록이어야 합니다.")
    if len(entries) != len(symbols):
        raise WatchlistError("watch 파일의 symbols 와 entries 개수가 다릅니다.")
    checked = [_check_entry(entry, index) for index, entry in enumerate(entries)]
    if [entry["symbol"] for entry in checked] != list(symbols):
        raise WatchlistError("watch 파일의 symbols 가 entries 순서와 다릅니다.")
    return checked


def _append_error_log(error_log: str | Path | None, *, day: str | None,
                      file_path: str | Path, error: str) -> None:
    """watch 파일 거부 경고 로그(JSONL) — 훼손·만료 시 사람이 볼 수 있게 남긴다."""
    if error_log is None:
        return
    try:
        target = Path(error_log)
        target.parent.mkdir(parents=True, exist_ok=True)
        line = {"time": now_kst().isoformat(timespec="seconds"), "day": str(day or ""),
                "file": Path(file_path).name, "error": str(error)}
        with target.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        pass


def load_watchlist(path: str | Path | None, *, day: str | None = None,
                   max_top_n: int = HARD_WATCH_TOP_N, producer: str | None = None,
                   now: datetime | None = None, ttl_min: int | None = None,
                   error_log: str | Path | None = None) -> Watchlist | None:
    """watch 파일을 읽고 검증한다. 파일 없음 → None, 검증 실패 → `valid=False`(fail-closed)."""
    if path is None:
        return None
    file_path = Path(path)
    if not file_path.exists():
        return None
    try:
        payload = json.loads(file_path.read_text(encoding="utf-8"))
        entries = validate_watchlist(payload, day=day, max_top_n=max_top_n,
                                     producer=producer, now=now, ttl_min=ttl_min)
    except (OSError, json.JSONDecodeError, WatchlistError) as exc:
        _append_error_log(error_log, day=day, file_path=file_path, error=str(exc))
        return Watchlist(day=str(day or ""), valid=False, error=str(exc))
    return Watchlist(day=str(payload.get("day") or day or ""),
                     symbols=tuple(payload.get("symbols") or ()),
                     entries=tuple(entries),
                     generated_at=str(payload.get("generated_at") or ""),
                     valid=True)


def normalize_entry(entry: Mapping[str, Any]) -> dict:
    out = dict(entry)
    out["symbol"] = str(out.get("symbol") or "")
    out["name"] = str(out.get("name") or out["symbol"])
    out["price"] = float(out.get("price") or 0.0)
    out["change_pct"] = float(out.get("change_pct") or 0.0)
    if "turnover_krw" not in out:
        out["turnover_krw"] = float(out.get("turnover") or 0.0)
    out["turnover_krw"] = float(out.get("turnover_krw") or 0.0)
    sources = out.get("sources") or []
    if not isinstance(sources, (list, tuple)):
        sources = [sources]
    out["sources"] = [str(item) for item in sources]
    out["last_seen_hhmm"] = int(out.get("last_seen_hhmm") or 0)
    out.setdefault("last_seen", "")
    out.setdefault("first_seen_hhmm", out["last_seen_hhmm"])
    out.setdefault("first_seen", out.get("last_seen", ""))
    return out


def update_watch_entries(previous_entries: Iterable[Mapping[str, Any]],
                         passes: Iterable[Mapping[str, Any]], *, hhmm: int, top_n: int,
                         watch_ttl_min: int, now_iso: str) -> list[dict]:
    """새 S1 통과분을 우선으로, 직전 감시목록 중 수명(`watch_ttl_min`) 안의 종목을 유지한다."""
    prev_by_symbol: dict[str, dict] = {}
    retained: list[dict] = []
    for entry in previous_entries or ():
        if not isinstance(entry, Mapping):
            continue
        code = str(entry.get("symbol") or "")
        if not _CODE_RE.match(code):
            continue
        current = normalize_entry(entry)
        prev_by_symbol[code] = current
        age = diff_minutes(int(hhmm), int(current["last_seen_hhmm"]))
        if 0 <= age <= int(watch_ttl_min):
            retained.append(dict(current))
    new_entries: list[dict] = []
    seen: set[str] = set()
    for cand in passes or ():
        code = str(cand.get("symbol") or "")
        if not _CODE_RE.match(code) or code in seen:
            continue
        prev = prev_by_symbol.get(code)
        entry = normalize_entry({**dict(cand), "symbol": code,
                                 "last_seen_hhmm": int(hhmm), "last_seen": now_iso,
                                 "first_seen_hhmm": (prev["first_seen_hhmm"] if prev else int(hhmm)),
                                 "first_seen": (prev["first_seen"] if prev else now_iso)})
        new_entries.append(entry)
        seen.add(code)
    merged = new_entries + [entry for entry in retained if entry["symbol"] not in seen]
    return merged[: max(0, int(top_n))]


def write_watchlist(path: str | Path, day: str, entries: list[dict], *,
                    generated_at: str = "", producer: str = WATCHLIST_PRODUCER) -> Path:
    """`watch-{day}.json` 원자적 저장 — producer·generated_at·payload_sha256 포함, 저장 전 검증."""
    normalized = [normalize_entry(entry) for entry in entries]
    payload = {"day": str(day), "producer": str(producer),
               "generated_at": str(generated_at or now_kst().isoformat(timespec="seconds")),
               "top_n": len(normalized),
               "symbols": [entry["symbol"] for entry in normalized],
               "entries": normalized}
    payload["payload_sha256"] = payload_digest(payload)
    validate_watchlist(payload, day=str(day), producer=str(producer))
    target = Path(path)
    atomic_write_json(target, payload)
    return target


# ---------------------------------------------------------------- candidates-{day}.json
def write_candidates(path: str | Path, day: str, candidates: list[dict], *,
                     generated_at: str = "", producer: str = WATCHLIST_PRODUCER) -> Path:
    """S0 통과 후보 목록(원자적 저장) — S1 단계가 상세 조회하는 당일 후보 허용 집합."""
    items = []
    symbols = []
    for cand in candidates:
        code = str(cand.get("symbol") or "")
        if not _CODE_RE.match(code) or code in symbols:
            continue
        symbols.append(code)
        items.append({"symbol": code, "name": str(cand.get("name") or ""),
                      "price": float(cand.get("price") or 0.0),
                      "change_pct": float(cand.get("change_pct") or 0.0),
                      "turnover_krw": float(cand.get("turnover") or 0.0),
                      "sources": [str(s) for s in (cand.get("sources") or [])]})
    payload = {"day": str(day), "producer": str(producer),
               "generated_at": str(generated_at or now_kst().isoformat(timespec="seconds")),
               "count": len(items), "symbols": symbols, "items": items}
    payload["payload_sha256"] = payload_digest(payload)
    target = Path(path)
    atomic_write_json(target, payload)
    return target


def load_candidate_symbols(path: str | Path | None, *, day: str | None = None,
                           max_candidates: int = HARD_S1_CANDIDATE_CAP,
                           producer: str = WATCHLIST_PRODUCER) -> tuple[str, ...]:
    """후보 파일에서 허용 종목만 읽는다 — 형식 오류·훼손·파일 없음 → 빈 튜플(fail-closed)."""
    if path is None:
        return ()
    file_path = Path(path)
    if not file_path.exists():
        return ()
    try:
        payload = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ()
    if not isinstance(payload, Mapping):
        return ()
    if day is not None and str(payload.get("day") or "") != str(day):
        return ()
    if str(payload.get("producer") or "") != producer:
        return ()
    digest = payload.get("payload_sha256")
    if not isinstance(digest, str) or not hmac.compare_digest(digest, payload_digest(payload)):
        return ()
    symbols = payload.get("symbols")
    if not isinstance(symbols, list) or len(symbols) > int(max_candidates):
        return ()
    seen: set[str] = set()
    for code in symbols:
        if not isinstance(code, str) or not _CODE_RE.match(code) or code in seen:
            return ()
        seen.add(code)
    return tuple(symbols)


# ---------------------------------------------------------------- 일봉 1일 1캐시
def daily_cache_path(cache_dir: str | Path, day: str, symbol: str) -> Path:
    return Path(cache_dir) / f"daily-{day}-{symbol}.json"


def cached_daily_rows(cache_dir: str | Path, day: str, symbol: str,
                      fetch: Callable[[], list[dict]]) -> tuple[list[dict], bool]:
    """일봉 1일 1캐시 — 있으면 읽고(0콜), 없으면 `fetch()` 후 저장(1콜). (rows, fetched)."""
    path = daily_cache_path(cache_dir, day, symbol)
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            rows = data.get("rows") if isinstance(data, Mapping) else None
            if isinstance(rows, list) and all(isinstance(r, Mapping) and "date" in r for r in rows):
                return [dict(r) for r in rows], False
        except (OSError, json.JSONDecodeError):
            pass
    rows = [dict(row) for row in fetch()]
    if rows:
        atomic_write_json(path, {"day": str(day), "symbol": str(symbol), "rows": rows})
    return rows, True


# ---------------------------------------------------------------- 데이터 소스
class FixtureProvider:
    """fixture(딕셔너리·파일)로 순위·현재가·일봉을 돌려주는 오프라인 소스(네트워크 0)."""

    name = "fixture"

    def __init__(self, fixture: Mapping[str, Any]):
        self.fixture = dict(fixture or {})
        self.calls = 0

    def rank(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        self.calls += 1
        rank = self.fixture.get("rank") or {}
        kind = str(request.get("kind") or request.get("source") or "")
        source = str(request.get("source") or kind)
        market = str(request.get("market") or "")
        sort = str(request.get("sort") or "")
        for key in (f"{kind}:{market}:{sort}", f"{source}:{market}", f"{kind}:{market}",
                    kind, source):
            if key in rank:
                return rank[key]
        return {"rt_cd": "0", "output": []}

    def quote(self, symbol: str) -> Quote:
        self.calls += 1
        quotes = self.fixture.get("quotes") or {}
        if symbol not in quotes:
            raise QuoteFailed(f"fixture 에 현재가가 없습니다: {symbol}")
        entry = quotes[symbol]           # KIS 처럼 현재가·호가 응답을 따로 담는다
        return replace(parse_quote(symbol, entry["price"]), **parse_book(symbol, entry["book"]))

    def daily(self, symbol: str, start: str, end: str) -> list[dict]:
        self.calls += 1
        daily = self.fixture.get("daily") or {}
        if symbol not in daily:
            raise QuoteFailed(f"fixture 에 일봉이 없습니다: {symbol}")
        return parse_daily_rows(daily[symbol], symbol=symbol)


def load_fixture(path: str | Path) -> dict:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("fixture 최상위는 객체여야 합니다.")
    return payload


class KisScannerProvider:
    """KIS 조회 전용 피드 + 유량 제어(`CallPacer`) + 재시도 래퍼."""

    name = "kis"

    def __init__(self, cfg: Config, feed, *, pacer: CallPacer | None = None,
                 sleeper=None, rand=None):
        self.cfg = cfg
        self.feed = feed
        if pacer is None:
            from .ratelimit import make_pacers
            cooldown_file = None
            try:
                cooldown_file = cfg.resolve(cfg.api.cooldown_file)
            except Exception:  # noqa: BLE001
                cooldown_file = None
            _watch, pacer = make_pacers(cfg.api, sleeper=sleeper, cooldown_file=cooldown_file)
        self.pacer = pacer
        self.max_retries = int(cfg.api.max_retries)
        self.cap = float(cfg.api.backoff_cap_s)
        self.sleeper = sleeper
        self.rand = rand
        self.calls = 0

    def _call(self, fn):
        def counted():
            self.calls += 1
            return fn()
        return call_with_retry(counted, self.pacer, max_retries=self.max_retries,
                               cap=self.cap, sleeper=self.sleeper, rand=self.rand)

    def rank(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        source = request["source"]
        market = request["market"]
        kind = request.get("kind") or ("volume_rank" if source == "value_rank" else source)

        def call():
            if kind == "volume_rank":
                envelope = self.feed.rank_volume(request["params"])
            elif kind == "fluctuation":
                envelope = self.feed.rank_fluctuation(request["params"])
            elif kind == "volume_power":
                envelope = self.feed.rank_volume_power(request["params"])
            else:
                raise QuoteFailed(f"알 수 없는 순위 소스입니다: {kind!r}")
            if str(envelope.get("rt_cd", "1")) != "0":
                msg_cd = str(envelope.get("msg_cd") or "")
                raise KisCallError(
                    f"순위 조회 실패({source}:{market}) rt_cd={envelope.get('rt_cd')} "
                    f"msg_cd={msg_cd} msg={envelope.get('msg1') or envelope.get('msg')}",
                    msg_cd=msg_cd)
            return envelope
        return self._call(call)

    def quote(self, symbol: str) -> Quote:
        price = self._call(lambda: self.feed.price(symbol))
        book = self._call(lambda: self.feed.book(symbol))
        return replace(price, **book)

    def daily(self, symbol: str, start: str, end: str) -> list[dict]:
        return self._call(lambda: self.feed.daily_bars(symbol, start, end))


# ---------------------------------------------------------------- 스캔 사이클
@dataclass
class ScanCycleResult:
    day: str
    hhmm: int
    source: str
    rows_by_source: dict[str, int] = field(default_factory=dict)
    s0_passed: int = 0
    s1_evaluated: int = 0
    s1_passed: int = 0
    watch_symbols: list[str] = field(default_factory=list)
    dropped: dict[str, int] = field(default_factory=dict)
    calls: int = 0
    api_error: str = ""
    api_error_kind: str = ""
    watch_path: str = ""
    candidates_path: str = ""
    candidates: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"day": self.day, "hhmm": self.hhmm, "source": self.source,
                "rows_by_source": dict(self.rows_by_source), "s0_passed": self.s0_passed,
                "s1_evaluated": self.s1_evaluated, "s1_passed": self.s1_passed,
                "watch_symbols": list(self.watch_symbols), "dropped": dict(self.dropped),
                "calls": self.calls, "api_error": self.api_error,
                "api_error_kind": self.api_error_kind,
                "watch_path": self.watch_path, "candidates_path": self.candidates_path}


def classify_error(exc: BaseException) -> str:
    """오류 분류 — token(만료) / rate_limit(EGW00201·429) / other."""
    msg_cd = str(getattr(exc, "msg_cd", "") or "").upper()
    status = getattr(exc, "http_status", None)
    if msg_cd == "EGW00123" or status == 401:
        return "token"
    if is_retryable(exc) or msg_cd == "EGW00123":
        return "rate_limit"
    return "other"


def _daily_range(day: str) -> tuple[str, str]:
    d = date.fromisoformat(str(day))
    return (d - timedelta(days=400)).strftime("%Y%m%d"), d.strftime("%Y%m%d")


class Scanner:
    """2단계 스캐너 한 사이클 — S0(0콜) → S1(일봉 캐시 + 현재가) → watch 원자적 저장."""

    def __init__(self, cfg: Config, provider, *, clock_fn: Callable | None = None):
        self.cfg = cfg
        self.provider = provider
        self.scanner = cfg.universe.scanner
        self.cache_dir = cfg.scanner_cache_path
        self._clock = clock_fn or now_kst

    def _calls_used(self, before: int) -> int:
        return max(0, int(getattr(self.provider, "calls", 0)) - int(before))

    def _append_log(self, day: str, result: ScanCycleResult, now_iso: str) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path = self.cache_dir / f"scan-{day}.jsonl"
        line = {"time": now_iso, "source": result.source,
                "rows": dict(result.rows_by_source), "s0": result.s0_passed,
                "s1_evaluated": result.s1_evaluated, "s1_passed": result.s1_passed,
                "watch": list(result.watch_symbols), "dropped": dict(result.dropped),
                "calls": result.calls, "api_error": result.api_error,
                "api_error_kind": result.api_error_kind}
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, ensure_ascii=False) + "\n")

    def run_cycle(self, day: str | None = None, hhmm: int | None = None) -> ScanCycleResult:
        moment = self._clock()
        day = str(day or moment.date().isoformat())
        hhmm = int(hhmm if hhmm is not None else (moment.hour * 100 + moment.minute))
        now_iso = moment.isoformat(timespec="seconds")
        result = ScanCycleResult(day=day, hhmm=hhmm,
                                 source=str(getattr(self.provider, "name", "?")))
        before = int(getattr(self.provider, "calls", 0))
        requests = build_rank_requests(self.cfg)
        if not requests:
            result.api_error = "순위 조회 요청이 없습니다(config.universe.scanner.sources 확인)."
            result.calls = self._calls_used(before)
            self._append_log(day, result, now_iso)
            return result

        rows_by_source: dict[str, list[RankRow]] = {}
        try:
            for request in requests:
                envelope = self.provider.rank(request)
                rows = parse_rank_rows(envelope, source=request["source"],
                                       market=request["market"])
                rows_by_source.setdefault(request["source"], []).extend(rows)
                label = str(request.get("label") or f"{request['source']}:{request['market']}")
                result.rows_by_source[label] = len(rows)
        except Exception as exc:  # noqa: BLE001 — 유니버스 실패는 직전 감시목록 유지
            detail = f"{type(exc).__name__}: {exc}"
            msg_cd = str(getattr(exc, "msg_cd", "") or "")
            if msg_cd:
                detail += f" [msg_cd={msg_cd}]"
            status = getattr(exc, "http_status", None)
            if isinstance(status, int) and status not in (0, 200):
                detail += f" [HTTP {status}]"
            result.api_error = detail
            result.api_error_kind = classify_error(exc)
            result.calls = self._calls_used(before)
            self._append_log(day, result, now_iso)
            return result

        dropped: dict[str, int] = {}
        s0_rows: dict[str, list[RankRow]] = {}
        for source, rows in rows_by_source.items():
            for row in rows:
                ok, reasons = evaluate_s0(row, self.scanner, hhmm=hhmm)
                if not ok:
                    for reason in reasons:
                        dropped[reason] = dropped.get(reason, 0) + 1
                    continue
                s0_rows.setdefault(source, []).append(row)
        ranked = merge_candidates(s0_rows)
        result.s0_passed = len(ranked)
        pool = ranked[: int(self.scanner.s1_candidate_cap)]

        # S1 단계가 상세 조회할 당일 후보 허용 집합(먼저 저장 — 조회 게이트가 이 파일을 읽는다)
        candidates_path = self.cfg.candidates_path(day)
        write_candidates(candidates_path, day, pool, generated_at=now_iso,
                         producer=WATCHLIST_PRODUCER)
        result.candidates_path = str(candidates_path)

        start, end = _daily_range(day)
        passes: list[dict] = []
        top_n = int(self.scanner.top_n)
        for cand in pool:
            if len(passes) >= top_n:
                break                    # 상위 top_n 통과분이 차면 더 조회하지 않는다(콜 절약)
            result.s1_evaluated += 1
            symbol = cand["symbol"]
            try:
                daily_rows, _fetched = cached_daily_rows(
                    self.cache_dir, day, symbol,
                    lambda s=symbol: self.provider.daily(s, start, end))
                quote = self.provider.quote(symbol)
            except Exception:  # noqa: BLE001 — 개별 후보 실패는 그 종목만 탈락시킨다
                dropped["S1_QUOTE_FAILED"] = dropped.get("S1_QUOTE_FAILED", 0) + 1
                continue
            check = evaluate_s1(cand, quote, daily_rows, day, self.cfg, hhmm)
            if not check.passed:
                for reason in check.reasons:
                    dropped[reason] = dropped.get(reason, 0) + 1
                continue
            passes.append({
                "symbol": symbol, "name": check.name or cand.get("name") or symbol,
                "price": check.price, "change_pct": check.change_pct,
                "turnover_krw": float(cand.get("turnover") or 0.0),
                "sources": list(cand.get("sources") or []),
                "rvol_pre": round(check.rvol_pre, 3), "ma5": round(check.ma5, 2),
                "spread_ticks": int(check.spread_ticks),
            })
        result.s1_passed = len(passes)

        watch_path = self.cfg.watchlist_path(day)
        previous = load_watchlist(watch_path, day=day, max_top_n=HARD_WATCH_TOP_N,
                                  producer=WATCHLIST_PRODUCER, now=moment,
                                  ttl_min=int(self.scanner.watch_file_ttl_min))
        previous_entries = list(previous.entries) if previous is not None and previous.valid else []
        entries = update_watch_entries(previous_entries, passes, hhmm=hhmm,
                                       top_n=int(self.scanner.top_n),
                                       watch_ttl_min=int(self.scanner.watch_ttl_min),
                                       now_iso=now_iso)
        write_watchlist(watch_path, day, entries, generated_at=now_iso,
                        producer=WATCHLIST_PRODUCER)
        result.watch_symbols = [entry["symbol"] for entry in entries]
        result.watch_path = str(watch_path)
        result.dropped = dropped
        result.candidates = passes
        result.calls = self._calls_used(before)
        self._append_log(day, result, now_iso)
        return result


def describe(result: ScanCycleResult) -> str:
    """CLI 출력용 한 화면 요약."""
    lines = [f"[스캔 {result.day} {result.hhmm}] 소스 {result.source} · "
             f"순위행 {' '.join(f'{k}={v}' for k, v in result.rows_by_source.items()) or '없음'} · "
             f"S0 {result.s0_passed} · S1 조회 {result.s1_evaluated}/통과 {result.s1_passed} · "
             f"호출 {result.calls}"]
    if result.api_error:
        lines.append(f"  ! API 오류[{result.api_error_kind or 'other'}] — 직전 감시목록 유지: "
                     f"{result.api_error}")
    lines.append(f"  감시목록({len(result.watch_symbols)}) "
                 f"{', '.join(result.watch_symbols) if result.watch_symbols else '없음'}"
                 + (f" → {result.watch_path}" if result.watch_path else ""))
    if result.dropped:
        top = sorted(result.dropped.items(), key=lambda item: -item[1])[:8]
        lines.append("  탈락 사유: " + ", ".join(f"{key} {value}" for key, value in top))
    for cand in result.candidates or []:
        lines.append(f"  후보 {cand['symbol']} {cand.get('name', '')} "
                     f"{cand.get('price', 0):,.0f}원 {cand.get('change_pct', 0):+.2f}% "
                     f"RVOL {cand.get('rvol_pre', 0):.2f} 소스 {len(cand.get('sources') or [])}")
    return "\n".join(lines)
