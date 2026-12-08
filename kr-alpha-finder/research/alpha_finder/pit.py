"""Point-in-time store: ``as_of(t)`` is the only way a backtest reads data.

Three guarantees, each with a test:

1. **Availability.** ``as_of(t)`` returns, for every logical record, the latest
   version whose ``as_of`` is at or before ``t``. Nothing else.
2. **Append-only history.** A correction is a new version that supersedes the
   old one; a version whose revision history rewrites the past, or whose
   ``as_of`` moves backwards, is refused.
3. **Contamination is an error, not a warning.** ``assert_pit`` raises
   ``PITViolation`` when a record that was not knowable at ``t`` reaches a
   query result — the failure mode that made the earlier shadow numbers
   unquotable.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple

from .schema import (
    PitRecord,
    SchemaError,
    canonical_json,
    is_aware,
    require_valid,
    sha256_hex,
)


class PITViolation(RuntimeError):
    """A record that was not knowable at ``t`` reached a query result."""


class AppendOnlyViolation(RuntimeError):
    """A correction tried to rewrite history instead of appending to it."""


class DuplicateRecord(RuntimeError):
    """The same record version was appended twice."""


@dataclass(frozen=True)
class PitAudit:
    as_of: datetime
    records: int
    tables: Mapping[str, int]
    latest_as_of: Optional[datetime]

    def payload(self) -> dict:
        return {
            "as_of": self.as_of,
            "records": self.records,
            "tables": dict(self.tables),
            "latest_as_of": self.latest_as_of,
        }


@dataclass(frozen=True)
class LeakReport:
    """Diagnosis for a failed invariance check: which field moved, for whom."""

    t: datetime
    field_counts: Mapping[str, int]
    tickers: Tuple[str, ...]
    new_keys: Tuple[Tuple[str, Tuple[str, ...]], ...] = ()
    changed_rows: Tuple[str, ...] = ()
    version_changes: int = 0

    @property
    def is_empty(self) -> bool:
        return (not self.field_counts and not self.new_keys
                and not self.changed_rows and not self.version_changes)

    def describe(self) -> str:
        if self.is_empty:
            return "누출 없음: t 시점 조회 결과가 동일합니다."
        lines = [f"PIT 불변성 실패 @ {self.t.isoformat()}"]
        if self.field_counts:
            fields = ", ".join(f"{k} x{v}" for k, v in sorted(self.field_counts.items()))
            lines.append(f"  누출 의심 컬럼: {fields}")
        if self.version_changes:
            lines.append(f"  t 시점에 선택되는 레코드 버전이 바뀐 건수: {self.version_changes}")
        if self.tickers:
            lines.append(f"  영향 종목: {', '.join(self.tickers[:20])}")
        if self.new_keys:
            lines.append(f"  t 이후에야 알 수 있는 레코드 {len(self.new_keys)}건이 결과에 포함됨")
        if self.changed_rows:
            lines.append(f"  순위가 바뀐 종목: {', '.join(self.changed_rows[:20])}")
        return "\n".join(lines)


# Metadata that legitimately differs when a *different version* is selected;
# the content columns are what a leak diagnosis should point at.
_META = ("as_of", "published_at", "source", "revisions", "first_collected_at",
         "record_id", "supersedes", "table")


class PitStore:
    """In-memory append-only store. Persistence is the caller's job (JSONL/Parquet)."""

    def __init__(self, name: str = "store") -> None:
        self.name = name
        self._versions: Dict[Tuple[str, Tuple[str, ...]], List[PitRecord]] = {}
        self._order: List[PitRecord] = []

    # ---- writing --------------------------------------------------------
    def append(self, record: PitRecord) -> str:
        require_valid(record)
        ident = (record.TABLE, record.key())
        versions = self._versions.setdefault(ident, [])
        if not versions:
            if record.revision_seq != 0:
                raise AppendOnlyViolation(
                    f"{ident}: first version must have revision_seq 0, got {record.revision_seq}"
                )
        else:
            previous = versions[-1]
            if record.record_id == previous.record_id:
                raise DuplicateRecord(f"{ident}: version already stored")
            if record.revision_seq != previous.revision_seq + 1:
                raise AppendOnlyViolation(
                    f"{ident}: revision_seq must be {previous.revision_seq + 1}, "
                    f"got {record.revision_seq}"
                )
            if record.as_of < previous.as_of:
                raise AppendOnlyViolation(f"{ident}: correction as_of moved backwards")
            if record.revisions[: len(previous.revisions)] != previous.revisions:
                raise AppendOnlyViolation(f"{ident}: correction rewrote earlier revisions")
        versions.append(record)
        self._order.append(record)
        return record.record_id

    def extend(self, records: Iterable[PitRecord]) -> int:
        n = 0
        for rec in records:
            self.append(rec)
            n += 1
        return n

    # ---- reading --------------------------------------------------------
    def as_of(
        self,
        t: datetime,
        table: Optional[str] = None,
        *,
        strict: bool = True,
    ) -> Tuple[PitRecord, ...]:
        """Latest knowable version per logical record at ``t``."""
        if not is_aware(t):
            raise PITViolation("as_of(t) requires a timezone-aware timestamp")
        picked: Dict[Tuple[str, Tuple[str, ...]], PitRecord] = {}
        for ident, versions in self._versions.items():
            if table is not None and ident[0] != table:
                continue
            knowable = [r for r in versions if r.as_of <= t]
            if not knowable:
                continue
            # Later revision wins; if two share a seq the later as_of wins, and
            # an exact tie is a data error we refuse to paper over.
            knowable.sort(key=lambda r: (r.revision_seq, r.as_of))
            top = knowable[-1]
            if len(knowable) > 1 and knowable[-2].revision_seq == top.revision_seq:
                raise PITViolation(f"{ident}: two versions share revision_seq {top.revision_seq}")
            picked[ident] = top
        out = tuple(sorted(picked.values(), key=lambda r: (r.TABLE, r.key())))
        if strict:
            assert_pit(out, t)
        return out

    def as_of_table(self, t: datetime, table: str) -> Tuple[PitRecord, ...]:
        return self.as_of(t, table=table)

    def only(self, t: datetime, table: str, record_type=None) -> Tuple[PitRecord, ...]:
        rows = self.as_of(t, table=table)
        if record_type is None:
            return rows
        return tuple(r for r in rows if isinstance(r, record_type))

    def versions(self, table: str, key: Sequence[str]) -> Tuple[PitRecord, ...]:
        return tuple(self._versions.get((table, tuple(key)), ()))

    def audit(self, t: datetime, table: Optional[str] = None) -> PitAudit:
        rows = self.as_of(t, table=table)
        counts: Dict[str, int] = {}
        latest: Optional[datetime] = None
        for rec in rows:
            counts[rec.TABLE] = counts.get(rec.TABLE, 0) + 1
            if latest is None or rec.as_of > latest:
                latest = rec.as_of
        return PitAudit(as_of=t, records=len(rows), tables=counts, latest_as_of=latest)

    # ---- fingerprints ---------------------------------------------------
    def fingerprint(self, t: datetime, table: Optional[str] = None) -> str:
        """Content hash of everything knowable at ``t`` (order-independent)."""
        rows = self.as_of(t, table=table)
        return sha256_hex([r.payload() for r in rows])

    def __len__(self) -> int:
        return len(self._order)

    @property
    def records(self) -> Tuple[PitRecord, ...]:
        return tuple(self._order)

    # ---- diagnostics ----------------------------------------------------
    def leak_report(self, other: "PitStore", t: datetime,
                    changed_rows: Sequence[str] = ()) -> LeakReport:
        """What changed at ``t`` between two versions of the same history.

        Used when a snapshot hash moves after future data was added: it names
        the columns that moved, so the leaking loader can be found instead of
        guessing.
        """
        before = {(r.TABLE, r.key()): r for r in self.as_of(t)}
        after = {(r.TABLE, r.key()): r for r in other.as_of(t)}
        field_counts: Dict[str, int] = {}
        tickers = set()
        new_keys = []
        version_changes = 0
        for ident, rec in after.items():
            old = before.get(ident)
            if old is None:
                new_keys.append(ident)
                tickers.add(rec.ticker)
                continue
            if old.record_id != rec.record_id:
                version_changes += 1
            old_payload = {k: v for k, v in old.payload().items() if k not in _META}
            new_payload = {k: v for k, v in rec.payload().items() if k not in _META}
            for field_name in sorted(set(old_payload) | set(new_payload)):
                if old_payload.get(field_name) != new_payload.get(field_name):
                    field_counts[field_name] = field_counts.get(field_name, 0) + 1
                    tickers.add(rec.ticker)
        return LeakReport(
            t=t,
            field_counts=field_counts,
            tickers=tuple(sorted(tickers)),
            new_keys=tuple(new_keys),
            changed_rows=tuple(changed_rows),
            version_changes=version_changes,
        )

    def clone(self) -> "PitStore":
        """Copy for mutation experiments (future data added, past untouched)."""
        copy = PitStore(name=f"{self.name}-copy")
        for rec in self._order:
            copy.append(rec)
        return copy


def assert_pit(records: Iterable[PitRecord], t: datetime, context: str = "") -> None:
    """Raise if any record in ``records`` was not knowable at ``t``."""
    if not is_aware(t):
        raise PITViolation("assert_pit requires a timezone-aware timestamp")
    offenders = [r for r in records if r.as_of > t]
    if offenders:
        names = ", ".join(f"{r.TABLE}:{r.ticker}@{r.as_of.isoformat()}" for r in offenders[:10])
        where = f" ({context})" if context else ""
        raise PITViolation(
            f"{len(offenders)} record(s) not knowable at {t.isoformat()}{where}: {names}"
        )


def future_records(records: Iterable[PitRecord], t: datetime) -> Tuple[PitRecord, ...]:
    return tuple(r for r in records if r.as_of > t)


def split_at(records: Iterable[PitRecord], t: datetime) -> Tuple[Tuple[PitRecord, ...], Tuple[PitRecord, ...]]:
    """Split into (knowable, future) — handy for invariance experiments."""
    knowable, future = [], []
    for rec in records:
        (knowable if rec.as_of <= t else future).append(rec)
    return tuple(knowable), tuple(future)


def dump_jsonl(store: PitStore, path, t: Optional[datetime] = None) -> int:
    """Write the store (or its ``as_of(t)`` view) as JSONL, one record per line."""
    from pathlib import Path

    rows = store.as_of(t) if t is not None else store.records
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for rec in rows:
            fh.write(canonical_json(rec.payload()) + "\n")
    return len(rows)
