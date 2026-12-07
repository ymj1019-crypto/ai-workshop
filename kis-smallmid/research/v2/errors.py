"""Engine exceptions.

Each maps to one class of silent failure the audit found in v1:
``DataUnavailable`` refuses to invent data, ``PITViolation`` refuses future
information, ``LedgerInvariantError`` refuses a corrupted book,
``ConfigError`` refuses an out-of-range parameter instead of clamping.
"""


class EngineError(Exception):
    """Base class for every engine refusal."""

    code = "E_ENGINE"


class ConfigError(EngineError):
    code = "E_CONFIG"


class DataUnavailable(EngineError):
    """Required data does not exist. Never replaced by a fabricated value."""

    code = "E_DATA_UNAVAILABLE"


class PITViolation(EngineError):
    """A value was usable before it was knowable."""

    code = "E_PIT_VIOLATION"


class LedgerInvariantError(EngineError):
    code = "E_LEDGER_INVARIANT"


class ProvenanceError(EngineError):
    """Synthetic and measured data were about to be mixed silently."""

    code = "E_PROVENANCE"
