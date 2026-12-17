"""An entire Microsoft 365 tenant, in a dictionary."""

from __future__ import annotations

import itertools
import json
import threading
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path

from .base import Email, Event, Office, OfficeError


class SimulatedOffice(Office):
    def __init__(self, now: Callable[[], datetime], prefix: str = "") -> None:
        self._now = now
        self._prefix = prefix
        self._lock = threading.RLock()
        self._ids = itertools.count(1)
        self.mail: dict[str, dict[str, Email]] = defaultdict(dict)
        self.sent: dict[str, list[Email]] = defaultdict(list)
        self.calendar: dict[str, dict[str, Event]] = defaultdict(dict)
        self.files: dict[str, bytes] = {}
        self._names: set[str] = set()
        self._blobs: dict[tuple[str, str], bytes] = {}
        self._on_disk: dict[Path, bytes] = {}

    def _id(self, kind: str) -> str:
        return f"{self._prefix}{kind}{next(self._ids)}"

    # Outlook

    def unread(self, user):
        with self._lock:
            return [replace(m) for m in self.mail[user].values() if not m.read]

    def mark_read(self, user, message_id):
        with self._lock:
            self._message(user, message_id).read = True

    def _message(self, user: str, message_id: str) -> Email:
        try:
            return self.mail[user][message_id]
        except KeyError:
            raise OfficeError(f"no message {message_id} in this mailbox") from None

    def get_email(self, user, message_id):
        with self._lock:
            return replace(self._message(user, message_id))

    def search_mail(self, user, query, limit=10):
        words = query.lower().split()
        with self._lock:
            hits = [
                replace(m)
                for m in self.mail[user].values()
                if all(w in f"{m.sender} {m.subject} {m.body}".lower() for w in words)
            ]
        return hits[::-1][:limit]

    def send(self, sender, to, cc, subject, body, attachments=None, importance="normal", reply_to=None):
        with self._lock:
            email = Email(
                id=self._id("m"), sender=sender, to=list(to), cc=list(cc), subject=subject, body=body,
                sent=self._now(), attachments=[n for n, _ in attachments or []], importance=importance,
            )
            for name, content in attachments or []:
                self._blobs[email.id, name] = content
            self.sent[sender].append(email)
            for address in dict.fromkeys([*to, *cc]):
                self.mail[address][email.id] = replace(email)

    def fetch_attachment(self, user, message_id, name):
        with self._lock:
            self._message(user, message_id)
            try:
                return self._blobs[message_id, name]
            except KeyError:
                raise OfficeError(f"no attachment called {name!r} on that message") from None

    # Calendar

    def events(self, user, start, end):
        with self._lock:
            found = [replace(e) for e in self.calendar[user].values() if e.start < end and e.end > start]
        return sorted(found, key=lambda e: (e.start, e.uid))

    def create_event(self, organizer, subject, start, end, attendees=None, body="", busy=True):
        with self._lock:
            uid = self._id("e")
            event = Event(uid, uid, subject, start, end, organizer, list(attendees or []), body, busy)
            for person in dict.fromkeys([organizer, *event.attendees]):
                self.calendar[person][uid] = replace(event)
            return event

    def get_event(self, user, event_id):
        with self._lock:
            try:
                return replace(self.calendar[user][event_id])
            except KeyError:
                raise OfficeError(f"no event {event_id} on this calendar") from None

    def decline(self, user, event_id, comment):
        self.get_event(user, event_id)
        with self._lock:
            self.calendar[user][event_id].declined = True

    # S: drive

    def list_files(self):
        with self._lock:
            return sorted(self.files)

    def exists(self, name):
        with self._lock:
            return name.lower() in self._names

    def read_file(self, name):
        with self._lock:
            try:
                return self.files[name]
            except KeyError:
                raise OfficeError(f"no file called {name!r} on the S: drive") from None

    def write_file(self, name, content):
        with self._lock:
            self.files[name] = content
            self._names.add(name.lower())

    # On disk, so the office is still there tomorrow

    def save(self, folder: Path) -> None:
        drive, records = folder / "S-Drive", folder / "records"
        blobs = records / "attachments"
        for place in (drive, blobs):
            place.mkdir(parents=True, exist_ok=True)
        with self._lock:
            wanted = {drive / name: content for name, content in self.files.items()}
            wanted |= {blobs / f"{message_id}__{name}": content for (message_id, name), content in self._blobs.items()}
            for path, content in wanted.items():
                if self._on_disk.get(path) is not content:
                    path.write_bytes(content)
                    self._on_disk[path] = content
            scratch = records / "office.tmp"
            scratch.write_text(json.dumps({
                "next_id": next(self._ids),
                "mail": {u: [asdict(m) for m in box.values()] for u, box in self.mail.items()},
                "sent": {u: [asdict(m) for m in box] for u, box in self.sent.items()},
                "calendar": {u: [asdict(e) for e in box.values()] for u, box in self.calendar.items()},
            }, default=lambda d: d.isoformat(), indent=1), encoding="utf-8")
            scratch.replace(records / "office.json")

    @classmethod
    def load(cls, folder: Path, now: Callable[[], datetime]) -> SimulatedOffice:
        office = cls(now)
        path = folder / "records" / "office.json"
        if not path.exists():
            return office
        data = json.loads(path.read_text(encoding="utf-8"))

        def dates(item: dict, *keys: str) -> dict:
            return item | {k: datetime.fromisoformat(item[k]).astimezone(now().tzinfo) for k in keys}

        office._ids = itertools.count(data["next_id"])
        for user, box in data["mail"].items():
            office.mail[user] = {m["id"]: Email(**dates(m, "sent")) for m in box}
        for user, box in data["sent"].items():
            office.sent[user] = [Email(**dates(m, "sent")) for m in box]
        for user, box in data["calendar"].items():
            office.calendar[user] = {e["id"]: Event(**dates(e, "start", "end")) for e in box}
        for path in (folder / "S-Drive").glob("*"):
            office.write_file(path.name, path.read_bytes())
        for path in (folder / "records" / "attachments").glob("*__*"):
            message_id, name = path.name.split("__", 1)
            office._blobs[message_id, name] = path.read_bytes()
        return office
