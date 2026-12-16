"""Clocks, and the 20 seconds everybody takes before doing anything."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


class WallClock:
    simulated = False

    def __init__(self, tz: ZoneInfo) -> None:
        self.tz = tz

    def now(self) -> datetime:
        return datetime.now(self.tz)


class SimulatedClock:
    simulated = True

    def __init__(self, start: datetime) -> None:
        self._now = start

    def now(self) -> datetime:
        return self._now

    def set(self, at: datetime) -> None:
        self._now = at

    def advance(self, minutes: float) -> None:
        self._now += timedelta(minutes=minutes)


class Pacer:
    """Waits like a person in a live office. In a simulated one it only keeps the tally."""

    def __init__(self, seconds: float, live: bool, sleep=time.sleep) -> None:
        self.seconds = seconds
        self.live = live
        self._sleep = sleep
        self._local = threading.local()

    def start(self) -> None:
        self._local.total = 0.0

    def pause(self) -> None:
        self._local.total = self.total + self.seconds
        if self.live and self.seconds:
            self._sleep(self.seconds)

    @property
    def total(self) -> float:
        return getattr(self._local, "total", 0.0)
