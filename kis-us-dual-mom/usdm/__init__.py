"""미국 듀얼모멘텀 A 65/35 실행기 (한국장 kis-trader-v3와 완전 분리).

모의투자(paper)가 기본이고, 실전(live)은 ALLOW_LIVE 2중 잠금 + 1,000,000원 상한 가드를
통과해야만 주문이 나간다(usdm/guard.py).
"""
__version__ = "0.2.0"
