"""부분 체결 포지션 누락 회귀 테스트 — 뮤즈 PR #36 재검토 지적.

지적 원문: "남은 부분 전송 시 포지션 파일 누락(1차 체결·2차 거절 시 체결분이 장부에 안 남는 문제)".

계획은 1차(3주 @64,100) → 2차(2주 @62,500) 두 건으로 나간다. 예전 코드는 **두 건을 다 보낸
뒤에만** `state/position-468530.json` 을 썼기 때문에, 1차가 접수된 뒤 2차가 거절·미확인·가드
차단·기타 예외로 끝나면 1차 체결분이 장부에서 사라졌다(노출 0 → 합산 상한 재개방 → 다음 날
또 매수 → 손절·익절 관리 미작동). 이제는 접수된 분할 건마다 즉시 포지션 파일에 누적 기록한다.

모두 오프라인이며 전송은 `ScriptedTransport`(호출 순서별 응답)로만 흉내 낸다.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import _support

import runner
from protina_curiox import feed, guards, kis, plan as planner, signals, state as state_mod
from protina_curiox.config import Config

SAMPLE = Path(__file__).resolve().parents[1] / "sample"
PROTINA = str(SAMPLE / "468530_20261210.json")
CURIOX = str(SAMPLE / "445680_20261210.json")
MARKET = str(SAMPLE / "kosdaq_20261210.json")
TODAY = state_mod.today_kst()

CODE = "468530"
AS_OF = "2026-12-09"
FIRST_QTY, FIRST_PRICE, FIRST_AMOUNT = 3, 64_100, 192_300      # 1차 눌림(MA5)
SECOND_QTY, SECOND_PRICE, SECOND_AMOUNT = 2, 62_500, 125_000   # 2차 깊은 눌림(MA20)
PLAN_QTY, PLAN_AMOUNT, PLAN_AVG, PLAN_STOP = 5, 317_300, 63_460, 49_700


# ---------------------------------------------------------------- 대역
class ScriptedTransport:
    """호출 순서대로 응답/예외를 돌려주는 전송 대역. 마지막 항목은 계속 반복된다."""

    def __init__(self, *script):
        self.script = list(script) or [{"rt_cd": "0", "output": {"ODNO": "0001"}}]
        self.calls = []

    def __call__(self, base_url, path, tr_id, params, body):
        self.calls.append({"path": path, "tr_id": tr_id, "body": dict(body or {})})
        step = self.script[min(len(self.calls) - 1, len(self.script) - 1)]
        if isinstance(step, Exception):
            raise step
        return dict(step)


def ok(odno="0001"):
    return {"rt_cd": "0", "output": {"ODNO": odno}}


def live_cfg(state_dir: str) -> Config:
    cfg = Config(env="live", dry_run=False, allow_live=True)
    cfg.entry.require_market_filter = False
    cfg.state_dir = state_dir
    return cfg


def client_for(cfg, transport):
    return kis.KisClient(cfg, transport=transport, cano="1", acnt_prdt_cd="01",
                         app_key="k", app_secret="s", access_token="t")


def sample_feed():
    return feed.SampleFeed([PROTINA, CURIOX], MARKET, as_of=AS_OF)


def plans():
    """샘플 2026-12-09 기준 실제 계획기로 만든 468530 진입 계획 1건."""
    cfg = Config()
    cfg.entry.require_market_filter = False
    prices, market = sample_feed().load(cfg)
    decision = signals.evaluate_entry(prices[CODE], market, cfg, allow_breakout=False)
    decision.reasons.setdefault("symbol", CODE)
    entry_plan = planner.build_entry_plan(cfg, decision.snapshot, mode="ladder", symbol=CODE,
                                          available_krw=400_000,
                                          reference_price=decision.signal_close)
    return [(CODE, decision, entry_plan)]


def send(cfg, transport, *, plans_=None, total_exposure=PLAN_AMOUNT):
    """`_send_buys` 를 한 번 돌린다(출력 캡처)."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = runner._send_buys(cfg, state_mod.Store(cfg.state_dir), TODAY,
                                 client_for(cfg, transport), plans_ or plans(),
                                 total_exposure, sample_feed())
    return code, out.getvalue()


def journal(state_dir) -> list[dict]:
    path = Path(state_dir) / f"orders-{TODAY}.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def locks(state_dir) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8"))
            for p in Path(state_dir).glob(f"{TODAY}-send-*.lock")]


def args_for(**over) -> argparse.Namespace:
    base = dict(source="live", mode="ladder", allow_breakout=False, day=None,
                interval=60, iterations=1, once=True, force=False, as_of=AS_OF,
                prices=[PROTINA, CURIOX], market=MARKET, sessions=200, symbol=None,
                no_market_filter=True, json=False, strict=False, config=None)
    base.update(over)
    return argparse.Namespace(**base)


# ---------------------------------------------------------------- 회귀
class PartialFillPositionTest(unittest.TestCase):
    """1차 체결 + 2차 실패 — 1차 체결분이 포지션 장부에 남아야 한다."""

    def _assert_first_fill_recorded(self, cfg, out, transport):
        store = state_mod.Store(cfg.state_dir)
        position = store.load_position(CODE)
        self.assertIsNotNone(position, f"1차 체결분이 포지션 파일에 없으면 뮤즈 지적 재발\n{out}")
        self.assertEqual(position.qty, FIRST_QTY)
        self.assertEqual(position.avg_price, FIRST_PRICE)
        self.assertEqual(position.stop_price, PLAN_STOP, "손절가는 계획서에 보여 준 값 그대로")
        self.assertEqual(position.entry_date, TODAY)
        # 장부(JSONL)의 'sent' 1차 건과 포지션이 같은 수량·주문번호를 가리킨다
        sent = [r for r in journal(cfg.state_dir) if r.get("state") == "sent"]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["qty"], FIRST_QTY)
        self.assertEqual(sent[0]["price_krw"], FIRST_PRICE)
        self.assertEqual(position.qty, sum(r["qty"] for r in sent))
        self.assertEqual(len(transport.calls), 2, "2차 시도를 실패로 끝내고 3차 재전송은 없다")
        self.assertEqual(transport.calls[1]["body"]["ORD_UNPR"], str(SECOND_PRICE))
        self.assertIn("포지션 저장", out)

    def test_second_tranche_rejected_keeps_first_fill(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            transport = ScriptedTransport(ok(), kis.OrderRejected("KIS 주문 거부 APBK0400 잔고부족"))
            code, out = send(cfg, transport)
            self.assertEqual(code, guards.EXIT_PLAN_INVALID, out)
            self._assert_first_fill_recorded(cfg, out, transport)
            self.assertIn("이미 접수된 3주는 포지션 장부에 기록했습니다", out)
            self.assertEqual([r["state"] for r in journal(tmp)], ["sent", "rejected"])
            lock_rows = locks(tmp)
            self.assertEqual(len(lock_rows), 1, "나간 건이 있으면 락을 남겨 같은 날 재전송을 막는다")
            self.assertEqual(lock_rows[0]["state"], "partial")

    def test_second_tranche_unknown_keeps_first_fill(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            transport = ScriptedTransport(ok(), kis.KISError("KIS HTTP 500", transport=True))
            code, out = send(cfg, transport)
            self.assertEqual(code, guards.EXIT_TRANSPORT_UNKNOWN, out)
            self._assert_first_fill_recorded(cfg, out, transport)
            self.assertEqual([r["state"] for r in journal(tmp)], ["sent", "unknown"])
            lock_rows = locks(tmp)
            self.assertEqual(len(lock_rows), 1)
            self.assertEqual(lock_rows[0]["state"], "partial")

    def test_second_tranche_guard_block_keeps_first_fill(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            transport = ScriptedTransport(ok(),
                                          guards.CapExceeded("주문 1건 200,000원 > 남은 상한 0원"))
            with self.assertRaises(guards.CapExceeded):
                send(cfg, transport)
            store = state_mod.Store(tmp)
            position = store.load_position(CODE)
            self.assertIsNotNone(position, "2차 가드 차단으로 끝나도 1차 체결분은 남는다")
            self.assertEqual(position.qty, FIRST_QTY)
            self.assertEqual(len(transport.calls), 2, "2차 시도만 있고 재전송은 없다")
            self.assertEqual([r["state"] for r in journal(tmp)], ["sent"])
            lock_rows = locks(tmp)
            self.assertEqual(len(lock_rows), 1)
            self.assertEqual(lock_rows[0]["state"], "partial")

    def test_second_tranche_unexpected_error_keeps_first_fill(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            transport = ScriptedTransport(ok(), RuntimeError("응답 파싱 폭발"))
            with self.assertRaises(RuntimeError):
                send(cfg, transport)
            position = state_mod.Store(tmp).load_position(CODE)
            self.assertIsNotNone(position, "예상 못 한 예외로 빠져도 1차 체결분은 남는다")
            self.assertEqual(position.qty, FIRST_QTY)
            self.assertEqual(position.avg_price, FIRST_PRICE)

    def test_first_tranche_rejected_leaves_no_position_and_releases_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            transport = ScriptedTransport(kis.OrderRejected("KIS 주문 거부 APBK0400"))
            code, out = send(cfg, transport)
            self.assertEqual(code, guards.EXIT_PLAN_INVALID, out)
            self.assertIsNone(state_mod.Store(tmp).load_position(CODE),
                              "한 건도 안 나갔으면 포지션을 만들지 않는다")
            self.assertEqual(locks(tmp), [], "한 건도 안 나갔으면 락을 푼다")

    def test_partial_fill_counts_as_exposure_and_blocks_next_cycle(self):
        """부분 체결 뒤에는 노출이 0이 아니고, 다음 감시 주기가 같은 종목을 또 사지 않는다."""
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            transport = ScriptedTransport(ok(), kis.OrderRejected("KIS 주문 거부 APBK0400"))
            send(cfg, transport)

            prices, _market = sample_feed().load(cfg)
            per, total = runner.exposure_of(cfg, prices)
            self.assertGreater(total, 0, "포지션이 노출 계산에 잡혀야 합산 상한이 다시 열리지 않는다")
            self.assertAlmostEqual(total, per[CODE], places=1)

            quiet = ScriptedTransport(ok())
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                runner.watch_once(cfg, args_for(), sample_feed(),
                                  client=client_for(cfg, quiet))
            self.assertEqual(quiet.calls, [], "보유 중이면 다음 주기에 다시 사지 않는다")
            self.assertIn("보유", out.getvalue())


class FullFillTest(unittest.TestCase):
    """전 분할 체결은 예전과 같은 포지션(계획 평단·손절가·총수량)을 남긴다."""

    def test_all_tranches_filled_matches_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            transport = ScriptedTransport(ok("0001"), ok("0002"))
            code, out = send(cfg, transport)
            self.assertEqual(code, guards.EXIT_OK, out)
            self.assertEqual(len(transport.calls), 2)
            position = state_mod.Store(tmp).load_position(CODE)
            self.assertIsNotNone(position)
            self.assertEqual(position.qty, PLAN_QTY)
            self.assertEqual(position.avg_price, PLAN_AVG, "계획서에 보여 준 평균단가")
            self.assertEqual(position.stop_price, PLAN_STOP, "계획서에 보여 준 손절가")
            self.assertGreater(position.r_unit, 0)
            self.assertEqual([t["label"] for t in position.tranches],
                             ["1차 눌림(MA5)", "2차 깊은 눌림(MA20)"])
            self.assertEqual(len(journal(tmp)), 2)
            self.assertEqual(sum(r["qty"] for r in journal(tmp)), PLAN_QTY)

    def test_position_is_updated_not_duplicated_per_tranche(self):
        """분할 1건마다 파일을 다시 쓰되, 수량은 누적이고 파일은 하나다."""
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            transport = ScriptedTransport(ok("0001"), ok("0002"))
            _code, out = send(cfg, transport)
            self.assertIn("포지션 저장", out)
            self.assertIn("포지션 갱신", out)
            files = sorted(p.name for p in Path(tmp).glob("position-*.json"))
            self.assertEqual(files, [f"position-{CODE}.json"])

    def test_shadow_run_never_writes_position(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config()          # DRY_RUN 기본값 — 잠금 닫힘
            cfg.entry.require_market_filter = False
            cfg.state_dir = tmp
            store = state_mod.Store(tmp)
            with contextlib.redirect_stdout(io.StringIO()):
                written = runner._record_fills(
                    cfg, store, TODAY, CODE, plans()[0][1], plans()[0][2],
                    [{"label": "1차", "limit_price": FIRST_PRICE, "qty": FIRST_QTY,
                      "amount": FIRST_AMOUNT, "odno": "0001"}])
            self.assertIsNone(written)
            self.assertIsNone(store.load_position(CODE), "dry_run 에서는 실포지션을 만들지 않는다")


class ForeignPositionTest(unittest.TestCase):
    """오늘 이 계획이 만든 파일이 아니면 덮어쓰지 않고 경고만 남긴다(원본 손절 이력 보존)."""

    def test_existing_position_is_not_overwritten(self):
        from protina_curiox import risk
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            store = state_mod.Store(tmp)
            original = risk.new_position(symbol=CODE, entry_date="2026-12-01",
                                         entry_price=70_000, qty=5, atr14=6_000, cfg=Config())
            store.save_position(original)
            transport = ScriptedTransport(ok(), ok())
            code, out = send(cfg, transport)
            self.assertEqual(code, guards.EXIT_OK, out)
            position = store.load_position(CODE)
            self.assertEqual(position.qty, 5)
            self.assertEqual(position.avg_price, 70_000, "남의 포지션 파일은 덮어쓰지 않는다")
            self.assertEqual(position.entry_date, "2026-12-01")
            self.assertIn("덮어쓰지 않습니다", out)


if __name__ == "__main__":
    unittest.main()
