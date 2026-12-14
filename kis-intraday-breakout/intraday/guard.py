"""v0 섀도 잠금 — 이 트랙에는 **열 수 있는 잠금이 없다**.

스윙 트랙은 `KIS_ENV=live` + `DRY_RUN=false` + `ALLOW_LIVE=true` 셋이면 실주문을 보낸다.
장중 트랙 v0 는 그 셋이 모두 맞아도 **시작하지 않는다**: 주문 TR·주문 경로·주문 본문을 만드는
코드가 아예 없고, 조회 전송기(`feed_rest.ReadOnlyTransport`)는 화이트리스트 밖 호출을 거부한다.

그래서 `--live` 나 `DRY_RUN=false` 는 "잠금이 열렸다"가 아니라 **"실행 거부"**다(종료코드 9).
이 판정을 코드 한 곳(`v0_shadow_gate`)에 모아 CLI 가 빠짐없이 부르게 한다.
"""
from __future__ import annotations

from .config import Config
from .errors import LiveBlocked

V0_NOTICE = ("v0(REST 섀도)는 실주문을 보내지 않습니다 — 이 실행은 시작하지 않습니다. "
             "실주문 경로는 이 트랙에 없고, 2중 잠금을 열어도 열리지 않습니다(설계 §5 단계 구분).")


def v0_shadow_gate(cfg: Config, *, cli_live: bool = False) -> None:
    """실주문 요청을 fail-closed 로 막는다. 통과하면 섀도 실행만 허용된다."""
    if cli_live:
        raise LiveBlocked(f"--live 요청 — {V0_NOTICE}")
    if cfg.dry_run is False:
        raise LiveBlocked(f"DRY_RUN=false — {V0_NOTICE}")
    if cfg.allow_live:
        raise LiveBlocked(f"ALLOW_LIVE=true — {V0_NOTICE}")


def mode_line(cfg: Config) -> str:
    """사람이 읽을 모드 한 줄."""
    return (f"[모드] v0 REST 섀도 | DRY_RUN={str(cfg.dry_run).lower()} "
            f"ALLOW_LIVE={str(cfg.allow_live).lower()} KIS_ENV={cfg.env} | 실주문 코드 없음")


def requested_live(cfg: Config, cli_live: bool = False) -> bool:
    """실주문을 요청한 상태인가(판정 결과를 로그·요약에 남기기 위해)."""
    return bool(cli_live) or cfg.dry_run is False or cfg.allow_live
