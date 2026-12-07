"""Ledger package — two books that must never touch.

``operational``  money, integer shares, slots, cash floor, kill-switch state.
                 The only book an execution path may write to.
``signals``      every signal ever generated, including the rejected ones, with
                 MFE/MAE, 1R/2R reach and the non-entry reason.
                 Read-only for the execution path; it can never move cash.

The separation is enforced in code, not by convention: ``OperationalLedger`` has
no signal API and ``SignalLedger`` has no cash/position API, and
``tests/test_ledger_separation.py`` asserts that neither module imports the
other and that the classes expose no cross-over attributes.
"""

from .operational import OperationalLedger, Position, OrderRecord, FillRecord
from .signals import SignalLedger, SignalRecord

__all__ = [
    "OperationalLedger", "Position", "OrderRecord", "FillRecord",
    "SignalLedger", "SignalRecord",
]
