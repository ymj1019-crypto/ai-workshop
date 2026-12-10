"""USSBM — 미장 오프라인 스윙 백테스트 시뮬레이터 (USSwingBacktest Model).

`kis-us-dual-mom/` 실전 실행기와 **완전히 분리된** 연구용 패키지다.
import 경로도, 상태 파일도, 설정 파일도 공유하지 않는다.
표준 라이브러리만 사용한다(요구사항 없음).

    python3 -m ussb run --years 10 --capital 680

안전선: 이 패키지는 주문 API를 호출하지 않는다. 네트워크는 Yahoo Finance 일봉
조회(GET)에만 쓴다.
"""

__version__ = "1.0.0"
__all__ = ["__version__"]
