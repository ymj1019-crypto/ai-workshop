"""kis-protina — 프로티나(468530) 전용 매수·매도 계획기.

이 패키지는 **기존 매매 코드(kis-trader-v3, kis-us-dual-mom, us-swing-backtest)와
코드·설정·상태·로그를 공유하지 않는다.** 네트워크를 쓰는 곳은 `kis.py` 의 전송
어댑터 하나뿐이고, 기본값(DRY_RUN=true, ALLOW_LIVE=false)에서는 그 어댑터가
호출되지 않는다.
"""

__all__ = ["config", "guards", "indicators", "signals", "plan", "state", "kis"]
__version__ = "0.1.0"
