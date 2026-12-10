from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from typing import Callable


@dataclass(frozen=True)
class ReplayClock:
    """Trusted process-local clock for replay against a private experimental store."""

    now: Callable[[], datetime]
    forecast_multiplier: float = 1


replay_clock: ContextVar[ReplayClock | None] = ContextVar("replay_clock", default=None)
