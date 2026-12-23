#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v3 섹터 — 섹터 바스켓 모멘텀·상대강도·클러스터 돌파·섹터 ETF 필터.

이 모듈은 네트워크를 직접 호출하지 않습니다(표준 라이브러리만). 실행기가 넘겨준
일봉·시세·ETF 메타데이터로 계산만 합니다.

포함
  1) 20일 모멘텀 — 섹터 구성 종목 동일가중 평균, 종목의 지수 대비 상대강도(RS)
  2) 비레버리지 국내주식형 현물 ETF 화이트리스트 판정
     (해외·원자재·채권·커버드콜·금리·선물·합성·레버리지·2X·인버스·ETN 제외)
  3) ETF 유동성 필터 — 20일 평균 거래대금 30억 원 이상(권장 50~100억), AUM 300억 원 이상,
     호가 스프레드 0.3% 이하, 실시간 iNAV 괴리율 ±0.3% 이내
  4) LP 호가 공백 시간대 차단 — 09:00~09:05, 15:20~15:30은 ETF 신규 진입·청산 금지
     (허용 09:06~15:19)
  5) 클러스터 돌파 감지 — 같은 섹터 3종목 이상이 같은 날 T3 돌파

주의
  - ETF 코드·구성은 예시입니다. 실제 매핑은 `data/sectors.json`에서 읽어 쓰고,
    상품명·보수·AUM은 매일 확인해야 합니다(상장폐지·분배·괴리 변동).
  - 국내주식형 ETF의 '거래세 0%·매매차익 비과세'와 '분배금 배당소득세 15.4%'는 별개입니다.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

# ---------------- ETF 필터 기본값 ----------------
ETF_MIN_TURNOVER_EOK = 30.0            # 20일 일평균 거래대금 하한(억 원)
ETF_RECOMMENDED_TURNOVER_EOK = 50.0    # 권장 하한
ETF_MIN_AUM_EOK = 300.0                # 순자산(AUM) 하한(억 원)
ETF_MAX_SPREAD_PCT = 0.3               # 호가 스프레드 상한(%)
ETF_MAX_PREMIUM_PCT = 0.3              # iNAV 괴리율 상한(%, 절댓값)

# ETF 신규 진입·청산 허용 시간(당일). LP 호가 공백 시간대는 막습니다.
ETF_WINDOW_OPEN = "0906"
ETF_WINDOW_CLOSE = "1519"
ETF_BLOCKED_WINDOWS = (("0900", "0905"), ("1520", "1530"))

# 국내주식형 현물 ETF가 아닌 상품을 걸러내는 키워드(상품명·분류에 하나라도 있으면 제외)
ETF_DENY_KEYWORDS = (
    "레버리지", "인버스", "2X", "3X", "합성", "선물", "채권", "금리",
    "해외", "원자재", "커버드콜", "ETN", "TDF", "MMF", "리츠",
    "미국", "나스닥", "S&P", "유로", "일본", "중국", "인도", "베트남",
    "글로벌", "선진국", "신흥국",
)
ALLOWED_PRODUCTS = ("ETF",)
ALLOWED_KINDS = ("국내주식형",)


@dataclass(frozen=True)
class EtfInfo:
    """ETF 한 종목의 판정용 정보. 수치는 실행기가 매일 채웁니다.

    메타 수치의 기본값은 `None`(미수집=미확인)입니다. 이전에는 0.0 기본값이라
    메타를 채우지 않은 ETF 가 "AUM 0억·거래대금 0억"으로 보여 A(ETF 위성)에서
    영구 탈락했다. `None` 은 0과 구분해 '미확인' 사유로 드러낸다.
    """
    code: str
    name: str = ""
    product: str = "ETF"              # ETF / ETN
    kind: str = "국내주식형"          # 국내주식형 / 해외주식형 / 채권형 / ...
    aum_eok: Optional[float] = None            # 순자산(억 원) — None = 메타 미수집
    avg_turnover_eok: Optional[float] = None   # 20일 일평균 거래대금(억 원) — None = 미수집
    spread_pct: Optional[float] = None         # 호가 스프레드(%) — None = 미수집
    premium_pct: Optional[float] = None        # iNAV 괴리율(%) — None = 미수집


def is_domestic_equity_spot(info):
    """비레버리지 국내주식형 **현물** ETF인지 판정합니다."""
    if info.product not in ALLOWED_PRODUCTS:
        return False
    if info.kind not in ALLOWED_KINDS:
        return False
    haystack = "%s %s" % (info.name or "", info.kind or "")
    for word in ETF_DENY_KEYWORDS:
        if word.lower() in haystack.lower():
            return False
    return True


def _norm_hhmm(hhmm):
    """'09:05' / '0905' / '9:05' → '0905'."""
    s = str(hhmm).strip().replace(":", "")
    if len(s) == 3:
        s = "0" + s
    if len(s) != 4 or not s.isdigit():
        raise ValueError("시각은 HHMM 또는 HH:MM 형식이어야 합니다: %r" % (hhmm,))
    return s


def etf_time_allowed(hhmm):
    """ETF 신규 진입·청산 가능 시간인지. 09:06~15:19만 허용합니다.

    09:00~09:05(개장 직후)와 15:20~15:30(마감 직전)은 LP 호가 공백 시간대로 차단합니다.
    """
    t = _norm_hhmm(hhmm)
    for start, end in ETF_BLOCKED_WINDOWS:
        if start <= t <= end:
            return False
    return ETF_WINDOW_OPEN <= t <= ETF_WINDOW_CLOSE


ETF_META_FIELDS = ("aum_eok", "avg_turnover_eok", "spread_pct", "premium_pct")


def etf_missing_metadata(info):
    """메타 수치 중 미수집(None) 항목 이름 목록. 0.0 은 '실제 0'이지 미수집이 아니다."""
    return [name for name in ETF_META_FIELDS if getattr(info, name, None) is None]


def etf_filter_reasons(info, now_hhmm=None, *,
                       min_turnover_eok=ETF_MIN_TURNOVER_EOK,
                       min_aum_eok=ETF_MIN_AUM_EOK,
                       max_spread_pct=ETF_MAX_SPREAD_PCT,
                       max_premium_pct=ETF_MAX_PREMIUM_PCT):
    """ETF 진입 불가 사유 목록. 비어 있으면 통과입니다.

    메타 미수집(None)은 '미달'과 구분해 '미확인' 사유로 남깁니다(확인 전 진입 금지).
    """
    reasons = []
    if not is_domestic_equity_spot(info):
        reasons.append("국내주식형 현물 ETF 아님(레버리지·인버스·합성·해외·채권 등 제외)")
    if info.aum_eok is None:
        reasons.append("AUM 미확인(메타 미수집)")
    elif info.aum_eok < min_aum_eok:
        reasons.append("AUM 미달(%s억 < %s억)" % (info.aum_eok, min_aum_eok))
    if info.avg_turnover_eok is None:
        reasons.append("거래대금 미확인(메타 미수집)")
    elif info.avg_turnover_eok < min_turnover_eok:
        reasons.append("거래대금 미달(%s억 < %s억)" % (info.avg_turnover_eok, min_turnover_eok))
    if info.spread_pct is None:
        reasons.append("스프레드 미확인(메타 미수집)")
    elif info.spread_pct > max_spread_pct:
        reasons.append("스프레드 초과(%s%% > %s%%)" % (info.spread_pct, max_spread_pct))
    if info.premium_pct is None:
        reasons.append("괴리율 미확인(메타 미수집)")
    elif abs(info.premium_pct) > max_premium_pct:
        reasons.append("괴리율 초과(|%s%%| > %s%%)" % (info.premium_pct, max_premium_pct))
    if now_hhmm is not None and not etf_time_allowed(now_hhmm):
        reasons.append("LP 호가 공백 시간대(%s) — 09:06~15:19만 허용" % now_hhmm)
    return reasons


def etf_filter_check(info, now_hhmm=None, **kwargs):
    """ETF 필터 상세 — {"ok", "reasons", "missing", "metadata_complete"}."""
    reasons = etf_filter_reasons(info, now_hhmm, **kwargs)
    missing = etf_missing_metadata(info)
    return {"ok": not reasons, "reasons": reasons, "missing": missing,
            "metadata_complete": not missing}


def etf_tradable(info, now_hhmm=None, **kwargs):
    """(통과 여부, 사유 문자열)을 돌려줍니다."""
    reasons = etf_filter_reasons(info, now_hhmm, **kwargs)
    return (not reasons), "; ".join(reasons)


# ---------------- 모멘텀·상대강도 ----------------
def pct_return(bars, lookback=20):
    """일봉 리스트의 lookback 거래일 수익률(%). 봉이 모자라면 None."""
    if not bars or len(bars) < lookback + 1:
        return None
    first = bars[-1 - lookback]["close"]
    last = bars[-1]["close"]
    if not first:
        return None
    return (last / first - 1.0) * 100.0


def sector_momentum(bars_by_code, members, lookback=20, min_members=3):
    """섹터 구성 종목의 동일가중 모멘텀(%). 유효 종목이 min_members 미만이면 None.

    bars_by_code: {종목코드: [일봉, ...]} — 각 봉은 close를 가진 dict.
    """
    rets = []
    for code in members:
        r = pct_return(bars_by_code.get(code), lookback)
        if r is not None:
            rets.append(r)
    if len(rets) < min_members:
        return None
    return sum(rets) / len(rets)


def relative_strength(stock_bars, index_bars, lookback=20):
    """지수 대비 20일 상대수익률(%p). 둘 중 하나라도 모자라면 None."""
    s = pct_return(stock_bars, lookback)
    i = pct_return(index_bars, lookback)
    if s is None or i is None:
        return None
    return s - i


def strong_sectors(mom_by_sector, min_momentum=0.0):
    """모멘텀이 min_momentum을 넘는 섹터를 강한 순으로 돌려줍니다."""
    picked = [(name, m) for name, m in mom_by_sector.items()
              if m is not None and m > min_momentum]
    return [name for name, _ in sorted(picked, key=lambda x: -x[1])]


# ---------------- 클러스터 돌파 ----------------
def detect_clusters(breakout_codes, code_to_sector, min_count=3):
    """같은 섹터에서 min_count종목 이상이 같은 날 돌파했는지 감지합니다.

    breakout_codes: 그날 T3 돌파한 종목코드 iterable
    code_to_sector: {종목코드: 섹터명}
    반환: {섹터명: [종목코드, ...]} — min_count 미만 섹터는 빠집니다.
    """
    buckets = {}
    for code in breakout_codes:
        sector = code_to_sector.get(str(code))
        if not sector:
            continue
        buckets.setdefault(sector, []).append(str(code))
    return {sector: sorted(set(codes))
            for sector, codes in buckets.items() if len(set(codes)) >= min_count}


def pick_etf(sector, sector_etf_map):
    """섹터 → 섹터 ETF 코드. 없으면 None."""
    return (sector_etf_map or {}).get(sector)


# ---------------- 예시 매핑(실제 운영은 data/sectors.json) ----------------
# 코드는 공개 시세 정보이며 매수 권유가 아닙니다. 실제 구성·상품명은 매일 확인하세요.
SECTOR_ETF_MAP_EXAMPLE = {
    "반도체": "396500",       # TIGER 반도체TOP10
    "2차전지": "305720",      # KODEX 2차전지산업
    "방산": "449450",         # 섹터 ETF 예시(설계 문서 인용)
}

CODE_TO_SECTOR_EXAMPLE = {
    "005930": "반도체",
    "000660": "반도체",
    "042700": "반도체",
    "247540": "2차전지",
    "066970": "2차전지",
}
