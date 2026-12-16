"""What an office can do. Two implementations: a simulated one and Microsoft 365."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime

REMINDER = "Reminder: "


class OfficeError(Exception):
    """The office could not do what was asked."""


@dataclass
class Email:
    id: str
    sender: str
    to: list[str]
    cc: list[str]
    subject: str
    body: str
    sent: datetime
    attachments: list[str] = field(default_factory=list)
    importance: str = "normal"
    read: bool = False

    @property
    def thread(self) -> str:
        return thread_key(self.subject)


@dataclass
class Event:
    uid: str
    """Same for every attendee's copy of one meeting."""
    id: str
    """Identifies one person's copy."""
    subject: str
    start: datetime
    end: datetime
    organizer: str
    attendees: list[str] = field(default_factory=list)
    body: str = ""
    busy: bool = True
    declined: bool = False

    @property
    def is_meeting(self) -> bool:
        return bool(self.attendees)

    @property
    def is_reminder(self) -> bool:
        return not self.attendees and self.subject.startswith(REMINDER)

    def covers(self, at: datetime) -> bool:
        return self.busy and not self.declined and self.start <= at < self.end


def thread_key(subject: str) -> str:
    """The subject without RE:, FW: or a work request number."""
    bare = re.sub(r"\s*\[WR-\d+(-[A-Z]+)?\]", "", subject).strip()
    return re.sub(r"^((re|fw|fwd|approved)\s*:\s*)+", "", bare, flags=re.I).lower()


class Office(ABC):
    """Mailboxes, calendars and one shared drive. People are identified by email address."""

    @abstractmethod
    def unread(self, user: str) -> list[Email]: ...

    @abstractmethod
    def mark_read(self, user: str, message_id: str) -> None: ...

    @abstractmethod
    def get_email(self, user: str, message_id: str) -> Email: ...

    @abstractmethod
    def search_mail(self, user: str, query: str, limit: int = 10) -> list[Email]: ...

    @abstractmethod
    def send(
        self,
        sender: str,
        to: list[str],
        cc: list[str],
        subject: str,
        body: str,
        attachments: list[tuple[str, bytes]] | None = None,
        importance: str = "normal",
        reply_to: str | None = None,
    ) -> None: ...

    @abstractmethod
    def fetch_attachment(self, user: str, message_id: str, name: str) -> bytes: ...

    @abstractmethod
    def events(self, user: str, start: datetime, end: datetime) -> list[Event]: ...

    @abstractmethod
    def get_event(self, user: str, event_id: str) -> Event: ...

    @abstractmethod
    def create_event(
        self,
        organizer: str,
        subject: str,
        start: datetime,
        end: datetime,
        attendees: list[str] | None = None,
        body: str = "",
        busy: bool = True,
    ) -> Event: ...

    @abstractmethod
    def decline(self, user: str, event_id: str, comment: str) -> None: ...

    @abstractmethod
    def list_files(self) -> list[str]: ...

    @abstractmethod
    def exists(self, name: str) -> bool: ...

    @abstractmethod
    def read_file(self, name: str) -> bytes: ...

    @abstractmethod
    def write_file(self, name: str, content: bytes) -> None: ...
