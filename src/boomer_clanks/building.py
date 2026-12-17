"""A simulated office that is still there tomorrow. `boomer ask` and `boomer inbox` both work in one."""

from __future__ import annotations

import re
import shutil
import threading
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

from .brains import Brain, ClaudeBrain
from .config import Agent, Company
from .costs import Meter
from .documents import tidy_filename
from .ledger import Ledger
from .office import Email
from .office.simulated import SimulatedOffice
from .pace import SimulatedClock
from .records import FolderShelf, Records
from .viewer import build_viewer
from .workday import State, Workday
from .worklog import Item, WorkLog


def weekday(company: Company, day: date | None = None) -> datetime:
    """Opening time that day, or today, or the next day anybody would be at work."""
    day = day or datetime.now(company.tz).date()
    while day.weekday() > 4:
        day += timedelta(days=1)
    return datetime.combine(day, company.opens, company.tz)


class Building:
    def __init__(self, company: Company, folder: Path, brain: Callable[[Company, Meter], Brain] = ClaudeBrain,
                 echo=None, workers: int = 32, start: datetime | None = None) -> None:
        self.company = company
        self.folder = folder
        records = folder / "records"
        start = start or weekday(company)
        self._clock_file = records / "clock.txt"
        if self._clock_file.exists():
            start = max(start, datetime.fromisoformat(self._clock_file.read_text(encoding="utf-8")).astimezone(company.tz))
        self.clock = SimulatedClock(start)
        self.office = SimulatedOffice.load(folder, self.clock.now)
        self.ledger = Ledger(records / "ledger.jsonl", echo, resume=True)
        self.log = WorkLog(records / "worklog.json")
        self.cabinet = Records(FolderShelf(company.knowledge)) if company.knowledge else Records()
        self.meter = Meter(company, timecards=records / "timecards.jsonl")
        state = State(records / "state.json")
        state.spent = 0.0  # Every visit comes with its own budget.
        self.day = Workday(company, self.office, brain(company, self.meter), self.ledger, self.clock, self.meter,
                           workers, state, log=self.log, cabinet=self.cabinet)
        self._saving = threading.Lock()
        self._filed = len(self.ledger.entries)

    # From the person

    def send(self, body: str, subject: str = "", files: list[tuple[str, bytes]] | None = None,
             about: str | None = None, to: str | None = None) -> None:
        """Puts an email from the owner in an agent's inbox. `about` is the number of an earlier request."""
        owner = self.company.owner
        recipient: Agent = self.company.intake
        if to:
            person = self.company.find(to)
            if person is None or not self.company.is_agent(person):
                raise ValueError(f"nobody called {to} works here")
            recipient = person
        if about:
            item = self.log.get(about)
            if item is None:
                raise ValueError(f"there is no request {about}")
            item = self.log.root(item)
            subject, recipient = f"RE: {item.title} [{item.id}]", self.company.agents_by_id[item.owner]
        if not body.strip():
            raise ValueError("write something first")
        subject = " ".join((subject or body.strip().splitlines()[0]).split())[:90]
        files = [(tidy_filename(Path(name).name), content) for name, content in files or []]
        self.office.send(owner.email, [recipient.email], [], subject, body, files)
        self.ledger.record(self.clock.now(), "email", owner.id, to=[recipient.id], cc=[], subject=subject,
                           body=body, attachments=[n for n, _ in files], importance="normal")
        self.save()

    def work(self, days: int = 5) -> None:
        """Keep going until every request is answered, waiting on a person, or out of time or money."""
        seen = 0

        def after_a_tick(_) -> None:
            nonlocal seen
            if len(self.ledger.entries) != seen:
                seen = len(self.ledger.entries)
                self.save()

        try:
            self.day.run_until_done(days, after_a_tick)
        finally:
            self.save()

    @property
    def busy(self) -> bool:
        return bool(self.log.active() or self.day.unopened())

    # What is going on

    def mail_about(self, item: Item) -> list[Email]:
        """The conversation between the person and the office, oldest first."""
        person = next(p for p in self.company.humans if p.id == item.given_by)
        both = [m for m in self.office.sent[person.email] if m.id == item.message_id or self.log.tagged(m.subject) is item]
        both += [m for m in self.office.mail[person.email].values() if self.log.tagged(m.subject) is item]
        return sorted(both, key=lambda m: m.sent)

    def replay(self) -> str:
        return build_viewer(self.company, self.office.files, self.ledger, self.meter if self.meter.calls else None,
                            f"Simulated office, agents by {self.company.model}.")

    def out_tray(self, item: Item) -> Path:
        title = re.sub(r"[^\w &,.()-]+", " ", item.title).strip(" .")[:60]
        return self.folder / "Out-Tray" / f"{item.id} {title}".strip()

    def save(self) -> None:
        with self._saving:
            self.office.save(self.folder)
            self.log.save()
            self._clock_file.parent.mkdir(parents=True, exist_ok=True)
            self._clock_file.write_text(self.clock.now().isoformat(), encoding="utf-8")
            entries = self.ledger.entries
            for entry in entries[self._filed:]:
                if entry["kind"] == "deliver":
                    tray = self.out_tray(self.log.items[entry["item"]])
                    tray.mkdir(parents=True, exist_ok=True)
                    (tray / "Cover note.txt").write_text(entry["message"] + "\n", encoding="utf-8")
                    for name in entry["files"]:
                        shutil.copyfile(self.folder / "S-Drive" / name, tray / name)
            self._filed = len(entries)
