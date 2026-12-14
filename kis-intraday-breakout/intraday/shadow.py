"""섀도 로그 — 한 줄에 사건 하나(JSONL). 파일 하나 = 하루.

    logs/shadow-2026-12-14.jsonl   실시간 섀도(watch)
    logs/rehearsal-....jsonl       리허설 재생(rehearsal)

기록은 **읽기 쉬운 것**이 목적이다: 왜 안 샀는지(사유 코드), 얼마를 살 수 있었는지(예산),
어디서 나왔는지(청산 코드). 사후에 집계해 M1~M10(설계 §4.3)을 만들 수 있어야 한다.
"""
from __future__ import annotations

import json
from pathlib import Path

from .state import atomic_write_json


class ShadowLog:
    def __init__(self, log_dir: str | Path, day: str, *, prefix: str = "shadow"):
        self.dir = Path(log_dir)
        self.day = str(day)
        self.prefix = str(prefix)

    @property
    def path(self) -> Path:
        return self.dir / f"{self.prefix}-{self.day}.jsonl"

    def write(self, event: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")

    def write_many(self, events: list[dict]) -> None:
        for event in events:
            self.write(event)

    def read(self) -> list[dict]:
        if not self.path.exists():
            return []
        rows: list[dict] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return rows

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass

    def summarize(self) -> dict:
        return summarize(self.read())

    def write_summary(self, payload: dict) -> Path:
        path = self.dir / f"{self.prefix}-{self.day}-summary.json"
        atomic_write_json(path, payload)
        return path


def summarize(events: list[dict]) -> dict:
    """사건 목록 → 하루 요약(사유 분포·체결·손익).

    게이트 태그(`sample_bucket`)가 붙은 사건은 **표본 분류별로 따로 센다**(레드팀 지적 4번).
    진입·청산만 보지 않고 사건 묶음을 통째로 묶어야 "필터 OFF 기간에 몇 번 사려다 막혔는가"가
    같이 보인다. 태그가 없는 옛 사건은 `untagged` 로 따로 센다(정상 통과에 섮지 않는다).
    """
    counts: dict[str, int] = {}
    reasons: dict[str, int] = {}
    codes: dict[str, int] = {}
    entries: list[dict] = []
    exits: list[dict] = []
    buckets: dict[str, dict] = {}
    for event in events:
        kind = str(event.get("type", "?"))
        counts[kind] = counts.get(kind, 0) + 1
        bucket = str(event.get("sample_bucket") or "untagged")
        slot = buckets.setdefault(bucket, {"events": 0, "minute": 0, "entries": 0,
                                          "exits": 0, "signals": 0, "net_krw": 0.0,
                                          "market_filter": event.get("market_filter", ""),
                                          "blackout": bool(event.get("blackout", False))})
        slot["events"] += 1
        if kind == "minute":
            reason = str(event.get("reason", "?"))
            reasons[reason] = reasons.get(reason, 0) + 1
            slot["minute"] += 1
            if reason == "SIGNAL":
                slot["signals"] += 1
            for code in event.get("codes") or []:
                codes[str(code)] = codes.get(str(code), 0) + 1
        elif kind == "entry":
            entries.append(event)
            slot["entries"] += 1
        elif kind == "exit":
            exits.append(event)
            slot["exits"] += 1
            slot["net_krw"] = round(float(slot["net_krw"]) + float(event.get("net_krw") or 0))
    net = sum(float(e.get("net_krw") or 0) for e in exits)
    normal = buckets.get("normal") or {}
    return {"events": len(events), "counts": counts, "reasons": reasons, "codes": codes,
            "entries": len(entries), "exits": len(exits), "net_krw": round(net),
            "buckets": buckets,
            "normal": {"entries": normal.get("entries", 0), "exits": normal.get("exits", 0),
                       "net_krw": normal.get("net_krw", 0)},
            "restricted_entries": (buckets.get("restricted") or {}).get("entries", 0),
            "untagged_entries": (buckets.get("untagged") or {}).get("entries", 0),
            "last_entry": entries[-1] if entries else None,
            "last_exit": exits[-1] if exits else None}
