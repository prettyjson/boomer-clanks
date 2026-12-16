from __future__ import annotations

from datetime import datetime
from typing import Protocol

from ..config import Agent
from ..desk import Desk
from ..office import Email, Event


class ShiftFailed(Exception):
    """The agent could not finish. Its mail stays unread so it can try again."""


class Brain(Protocol):
    def wants_shift(self, agent: Agent, now: datetime) -> bool:
        """Whether to sit this agent down even with an empty inbox."""

    def work(self, desk: Desk, unread: list[Email], reminders: list[Event], today: list[Event]) -> None:
        """One sitting at the desk."""

    def speak(self, desk: Desk, event: Event, thread: list[tuple[str, str]]) -> str:
        """One contribution to a meeting."""

    def minutes(self, desk: Desk, event: Event, thread: list[tuple[str, str]]) -> str:
        """The organizer's write-up."""
