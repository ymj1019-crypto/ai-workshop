"""kis-protina-curiox — 코스닥 바이오 5종목(프로티나·큐리옥스·에이프릴바이오·오름테라퓨틱·리가켐바이오) 전용 매매기.

이 패키지는 **기존 매매 코드(kis-trader-v3, kis-us-dual-mom, us-swing-backtest)와
코드·설정·상태·로그를 공유하지 않는다.**

네트워크를 쓰는 곳은 두 군데뿐이다.
  * `feed.LiveFeed` — KIS 시세·일봉·지수 **조회**(읽기 전용)
  * `kis.HttpTransport` — 주문 전송. runner 가 `KIS_ENV=live + DRY_RUN=false +
    ALLOW_LIVE=true` 를 모두 확인한 경우에만 만든다.

기본값(DRY_RUN=true, ALLOW_LIVE=false)에서는 주문 어댑터가 만들어지지 않는다.
"""

__all__ = ["config", "guards", "indicators", "signals", "plan", "state", "kis", "feed"]
__version__ = "0.2.0"
