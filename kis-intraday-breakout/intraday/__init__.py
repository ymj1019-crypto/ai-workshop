"""kis-intraday-breakout — 프로티나(468530)·큐리옥스(445680) **장중 급등·돌파 전용 트랙 v0(REST 섀도)**.

설계: `data/reports/taboi-intraday-breakout-track-20261214.md` (커밋 1552e85) §1~§5.

이 패키지는 **v0 = REST 섀도**다. 다음이 코드로 고정되어 있다.

* 표준 라이브러리만 쓴다(외부 패키지 0개). 웹소켓은 v1 과제다.
* **주문 전송 경로가 없다.** 주문 TR·주문 경로·주문 본문을 만드는 함수가 이 패키지에 없고,
  `feed_rest.ReadOnlyTransport` 는 조회 TR 화이트리스트 밖의 호출을 거부한다.
* `--live` 또는 `DRY_RUN=false` 가 들어와도 실행하지 않는다(`intraday.guard.v0_shadow_gate`,
  종료코드 9). v0 에는 열 수 있는 잠금이 없다 — 잠금을 여는 코드가 없기 때문이다.

스윙 트랙(`kis-protina-curiox/`)은 **읽기만** 한다: `state/position-*.json`·`orders-*.jsonl` 로
합산 노출을 계산하고, 락 이름 규약(`{day}-send-{종목}.lock`)을 그대로 쓴다.

v0.2(2026-12-14 레드팀 후속 4건)에서 더해진 것

* `gates.py` — 코스닥 60일선 필터·이벤트 블랙아웃·전일 종가 소스 보수 판정, 표본 분류.
* `state/bans-{day}.json` — F1(+10% 초과) 당일 영구 금지 기록(재시작해도 유지).
* 사건 태그 `market_filter`·`blackout`·`sample_bucket` 과 집계 분리(`normal_only`).
"""
from __future__ import annotations

__version__ = "0.3.0"

TRACK = "intraday-breakout-v0"
MODE_NOTICE = "v0 REST 섀도 — 실주문 미연결(주문 0건 고정)"
