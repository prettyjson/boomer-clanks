"""Nine to five. Sits agents down, holds their meetings, sends everyone home."""

from __future__ import annotations

import json
import re
import threading
import time as _time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from pathlib import Path

from .brains import Brain, ShiftFailed
from .config import Agent, Company
from .costs import Meter, SpendingFreeze
from .desk import Desk, HouseRules
from .documents import build_workbook, plain_text
from .forms import ToolError
from .ledger import Ledger
from .office import Email, Event, Office, OfficeError
from .pace import Pacer, SimulatedClock, WallClock
from .records import Records
from .worklog import FILE_NAME, Item, WorkLog

IN_SESSION = "[In session] "
MAX_ATTEMPTS = 3
FILED = re.compile(r"Approved: .*\[WR-\d+-[A-Z]+\]$")
"""Good news about a finished piece. Nobody has to sit down to read it."""


class State:
    """What has to survive a restart, so nobody sits through the same meeting twice."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.day = ""
        self.spent = 0.0
        self.done: set[str] = set()
        self.minutes_due: list[dict] = []
        self._lock = threading.Lock()
        if path and path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            self.day, self.spent, self.done = data["day"], data["spent"], set(data["done"])
            self.minutes_due = data["minutes_due"]

    def claim(self, key: str) -> bool:
        """True the first time a key is seen today."""
        with self._lock:
            if key in self.done:
                return False
            self.done.add(key)
            return True

    def save(self) -> None:
        if self.path:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                scratch = self.path.with_suffix(".tmp")
                scratch.write_text(json.dumps({"day": self.day, "spent": self.spent, "done": sorted(self.done),
                                               "minutes_due": self.minutes_due}), encoding="utf-8")
                scratch.replace(self.path)


class Workday:
    def __init__(self, company: Company, office: Office, brain: Brain, ledger: Ledger,
                 clock: SimulatedClock | WallClock, meter: Meter | None = None, workers: int = 32,
                 state: State | None = None, pacer: Pacer | None = None, log: WorkLog | None = None,
                 cabinet: Records | None = None) -> None:
        self.company = company
        self.office = office
        self.brain = brain
        self.ledger = ledger
        self.clock = clock
        self.meter = meter or Meter(company)
        self.state = state or State()
        self.meter.spent = max(self.meter.spent, self.state.spent)
        self.pacer = pacer or Pacer(company.pace.seconds_before_acting, live=not clock.simulated)
        self.rules = HouseRules()
        self.log = log or WorkLog()
        self.cabinet = cabinet or Records()
        self.workers = workers
        self.frozen = False
        self.budget_renews = True
        """Each morning. Not when a simulated week is really one afternoon of spending."""
        self._attempts: Counter[str] = Counter()
        self._cabinet_checked: datetime | None = None

    def desk(self, agent: Agent) -> Desk:
        return Desk(agent, self.company, self.office, self.ledger, self.rules, self.pacer, self.clock.now,
                    self.log, self.cabinet)

    # The day

    def open_office(self, pool: ThreadPoolExecutor) -> None:
        today = self.clock.now().date()
        if self.state.day != today.isoformat():
            self.state.day, self.state.done = today.isoformat(), set()
            if self.budget_renews:
                self.frozen = False
                self.meter.reset()
        self._tidy_cabinet()
        list(pool.map(lambda a: self._block_rituals(a, today), self.company.agents))

    def _tidy_cabinet(self) -> None:
        """Notice new and changed documents, once an hour."""
        now = self.clock.now()
        if self._cabinet_checked and now - self._cabinet_checked < timedelta(hours=1):
            return
        self._cabinet_checked = now
        try:
            self.cabinet.refresh()
        except OfficeError as error:
            self.ledger.record(now, "problem", "building", error=f"filing cabinet: {error}")

    def _block_rituals(self, agent: Agent, today: date) -> None:
        if not agent.rituals or not self.state.claim(f"rituals:{agent.id}"):
            return
        existing = {e.subject for e in self.desk(agent).day(agent, today)}
        for ritual in agent.rituals:
            start = datetime.combine(today, ritual.start, self.company.tz)
            if ritual.subject in existing:
                continue
            self.office.create_event(agent.email, ritual.subject, start, start + timedelta(minutes=ritual.minutes))
            self.ledger.record(self.clock.now(), "block", agent.id, subject=ritual.subject,
                               start=start.isoformat(), minutes=ritual.minutes)

    def tick(self, pool: ThreadPoolExecutor) -> None:
        """One look around the office. Mail sent during a tick is picked up in a later one."""
        try:
            self._tick(self.clock.now(), pool)
        finally:
            self.state.spent = self.meter.spent
            self.state.save()
            self._update_log()

    def _update_log(self) -> None:
        if not self.log.changed:
            return
        self.log.changed = False
        self.log.save()
        names = {p.id: p.name for p in self.company.everyone}
        try:
            self.office.write_file(FILE_NAME, build_workbook([("Requests", self.log.table(lambda i: names.get(i, i)))]))
        except OfficeError as error:
            self.ledger.record(self.clock.now(), "problem", "building", error=f"{FILE_NAME}: {error}")

    def _tick(self, now: datetime, pool: ThreadPoolExecutor) -> None:
        looked = zip(self.company.agents, pool.map(lambda a: self._day(a, now), self.company.agents), strict=True)
        days = {agent.id: events for agent, events in looked if events is not None}
        agents = [a for a in self.company.agents if a.id in days]
        self._send_minutes(now, pool)
        in_meeting = self._hold_meetings(now, days, pool)
        free = [a for a in agents if a.id not in in_meeting and not any(e.covers(now) for e in days[a.id])]
        if not self.frozen:
            inboxes = list(pool.map(lambda a: self._inbox(a, now), free))
            list(pool.map(lambda pair: self._sit_down(pair[0], pair[1], days[pair[0].id], now),
                          zip(free, inboxes, strict=True)))

    def run_simulated_day(self, until: time | None = None, on_tick=None) -> None:
        close = datetime.combine(self.clock.now().date(), until or self.company.closes, self.company.tz)
        with ThreadPoolExecutor(self.workers) as pool:
            self.open_office(pool)
            while self.clock.now() < close:
                self.tick(pool)
                if on_tick:
                    on_tick(self)
                self.clock.advance(self.company.tick_minutes)
            self._send_minutes(self.clock.now(), pool)

    def run_until_done(self, days: int = 5, on_tick=None) -> None:
        """Work through every open request, however many simulated days it takes."""
        self.budget_renews = False
        worked: set[date] = set()
        with ThreadPoolExecutor(self.workers) as pool:
            while not self.frozen and (self.log.active() or self.unopened()):
                now = self.clock.now()
                if now.weekday() > 4 or now.time() >= self.company.closes:
                    tomorrow = now.date() + timedelta(days=1)
                    self.clock.set(datetime.combine(tomorrow, self.company.opens, self.company.tz))
                    continue
                if now.time() < self.company.opens:
                    self.clock.set(datetime.combine(now.date(), self.company.opens, self.company.tz))
                    continue
                worked.add(now.date())
                if len(worked) > days:
                    return
                self.open_office(pool)
                self.tick(pool)
                if on_tick:
                    on_tick(self)
                self.clock.advance(self.company.tick_minutes)

    def unopened(self) -> bool:
        """Whether a person's email is still waiting for its first reader."""
        return any((person := self.company.find(m.sender)) and not self.company.is_agent(person)
                   for a in self.company.agents for m in self.office.unread(a.email))

    def run_forever(self, sleep=_time.sleep, stop=lambda: False) -> None:
        with ThreadPoolExecutor(self.workers) as pool:
            while not stop():
                now = self.clock.now()
                if now.weekday() < 5 and self.company.opens <= now.time() < self.company.closes:
                    try:
                        self.open_office(pool)
                        self.tick(pool)
                    except OfficeError as error:
                        self.ledger.record(now, "problem", "building", error=str(error))
                    spent = (self.clock.now() - now).total_seconds()
                    sleep(max(0, self.company.tick_minutes * 60 - spent))
                else:
                    sleep(60)

    # One agent

    def _day(self, agent: Agent, now: datetime) -> list[Event] | None:
        """None when the calendar will not open. One broken mailbox must not close the office."""
        try:
            return self.desk(agent).day(agent, now.date())
        except OfficeError as error:
            self.ledger.record(now, "problem", agent.id, error=str(error))
            return None

    def _inbox(self, agent: Agent, now: datetime) -> list[Email]:
        """Mail old enough to open, from people in the directory."""
        ready = []
        patience = timedelta(minutes=self.company.pace.minutes_before_opening_email)
        try:
            for email in self.office.unread(agent.email):
                if not self.company.find(email.sender):
                    self.ledger.record(now, "held", agent.id, subject="(outside sender)")
                    self.office.mark_read(agent.email, email.id)
                elif email.subject.startswith(IN_SESSION) and self.company.agents_by_email.get(email.sender.lower()):
                    self.office.mark_read(agent.email, email.id)
                elif now - email.sent < patience:
                    continue
                elif self.company.agents_by_email.get(email.sender.lower()):
                    if FILED.match(email.subject):
                        self.office.mark_read(agent.email, email.id)
                    else:
                        ready.append(email)
                else:
                    if f"received:{agent.id}:{email.id}" not in self.state.done:
                        self.desk(agent).receive(email)
                        self.state.claim(f"received:{agent.id}:{email.id}")
                    ready.append(email)
        except OfficeError as error:
            self.ledger.record(now, "problem", agent.id, error=str(error))
        return ready

    def _sit_down(self, agent: Agent, unread: list[Email], today: list[Event], now: datetime) -> None:
        reminders = [e for e in today if e.is_reminder and e.start <= now and f"reminder:{e.uid}" not in self.state.done]
        patience = self.company.pace.follow_up_minutes
        sitting = self.log.overdue_moves(agent.id, now, patience) if patience else []
        if not (unread or reminders or sitting or self.brain.wants_shift(agent, now)) or self.frozen:
            return
        before = {item.id: item.touched for item in sitting}
        desk = self.desk(agent)
        self.pacer.start()
        self.pacer.pause()
        try:
            self.brain.work(desk, unread, reminders, today)
        except SpendingFreeze as error:
            self._freeze(now, str(error))
            return
        except (ShiftFailed, ToolError, OfficeError) as error:
            self.ledger.record(now, "problem", agent.id, error=str(error))
            key = f"{agent.id}:{min((m.id for m in unread), default='')}"
            self._attempts[key] += 1
            if self._attempts[key] < MAX_ATTEMPTS:
                return
            self.ledger.record(now, "gave_up", agent.id, subjects=[m.subject for m in unread])
        self._follow_up([i for i in sitting if i.touched == before[i.id] and self.log.court(i) == agent.id], agent, now)
        for reminder in reminders:
            self.state.claim(f"reminder:{reminder.uid}")
        try:
            for email in unread:
                self.office.mark_read(agent.email, email.id)
        except OfficeError as error:
            self.ledger.record(now, "problem", agent.id, error=str(error))
        self.ledger.record(now, "shift", agent.id, read=len(unread), seconds=self.pacer.total)

    def _follow_up(self, unmoved: list[Item], agent: Agent, now: datetime) -> None:
        """Work that did not move gets another reminder. After enough of those, the person who asked is told."""
        self.log.nudge(unmoved, now)
        for item in unmoved:
            request = self.log.root(item)
            if item.nudges < self.company.limits.nudges_before_stuck or not request.live:
                continue
            owner = self.desk(self.company.agents_by_id[request.owner])
            where = "" if item is request else f" The piece called \"{item.title}\" has not moved."
            try:
                owner._write_back(request, f"This request has stalled, and nothing more will happen until somebody steps in. It is with "
                                           f"{agent.name}.{where}\n\nReply to this email with whatever might help, or just ask "
                                           f"for it to be tried again. This is an automatic message.", [])
            except (ToolError, OfficeError) as error:
                self.ledger.record(now, "problem", agent.id, error=str(error))
            self.log.finish(request, "stuck", now)
            self.ledger.record(now, "stuck", agent.id, item=item.id, title=request.title)

    def _freeze(self, now: datetime, reason: str) -> None:
        if not self.frozen:
            self.frozen = True
            self.ledger.record(now, "freeze", "finance", reason=reason)

    # Meetings

    def _hold_meetings(self, now: datetime, days: dict[str, list[Event]], pool: ThreadPoolExecutor) -> set[str]:
        """Hold meetings that are starting. Returns everyone who went."""
        rooms: dict[str, tuple[Event, list[Agent]]] = {}
        late = timedelta(minutes=2 * self.company.tick_minutes)
        for agent in self.company.agents:
            for event in days.get(agent.id, []):
                if event.is_meeting and not event.declined and event.start <= now < event.start + late:
                    rooms.setdefault(event.uid, (event, []))[1].append(agent)
        sessions, taken = [], set()
        for uid, (event, people) in sorted(rooms.items()):
            organizer = self.company.agents_by_email.get(event.organizer.lower())
            # A meeting with a person in it belongs to the people. Agents stay off the call.
            if not organizer or any(not self.company.agents_by_email.get(a.lower()) for a in event.attendees):
                continue
            present = [a for a in people if a.id not in taken]
            if len(present) < 2 or organizer not in present or not self.state.claim(f"meeting:{uid}"):
                continue
            taken.update(a.id for a in present)
            sessions.append((event, organizer, present))
        if not self.frozen:
            list(pool.map(lambda s: self._meet(*s, now), sessions))
        return taken

    def _meet(self, event: Event, organizer: Agent, present: list[Agent], now: datetime) -> None:
        """This meeting could have been an email. So it is one: a reply-all thread, in turn."""
        thread: list[tuple[str, str]] = []
        self.pacer.start()
        try:
            for agent in [organizer, *(a for a in present if a is not organizer)]:
                desk = self.desk(agent)
                self.pacer.pause()
                text = self.brain.speak(desk, event, thread)
                others = [a.email for a in present if a is not agent]
                self.office.send(agent.email, others, [], IN_SESSION + event.subject,
                                 f"{text}\n\n{desk.signature(present)}")
                thread.append((agent.name, text))
        except SpendingFreeze as error:
            self._freeze(now, str(error))
        except (ShiftFailed, ToolError, OfficeError) as error:
            self.ledger.record(now, "problem", organizer.id, error=f"{event.subject}: {error}")
        self.ledger.record(now, "meeting", organizer.id, subject=event.subject, attendees=[a.id for a in present],
                           minutes=round((event.end - event.start).total_seconds() / 60),
                           thread=[{"who": n, "text": t} for n, t in thread], paused=self.pacer.total)
        if thread:
            with self.rules.lock:
                self.state.minutes_due.append({
                    "subject": event.subject, "agenda": event.body, "start": event.start.isoformat(),
                    "end": event.end.isoformat(), "organizer": organizer.id,
                    "present": [a.id for a in present], "thread": thread})

    def _send_minutes(self, now: datetime, pool: ThreadPoolExecutor) -> None:
        due = [m for m in self.state.minutes_due if datetime.fromisoformat(m["end"]) <= now]
        if due and not self.frozen:
            list(pool.map(lambda m: self._write_up(m, now), due))

    def _write_up(self, meeting: dict, now: datetime) -> None:
        organizer = self.company.agents_by_id[meeting["organizer"]]
        start, end = (datetime.fromisoformat(meeting[k]) for k in ("start", "end"))
        event = Event("", "", meeting["subject"], start, end, organizer.email, body=meeting["agenda"])
        desk = self.desk(organizer)
        self.pacer.start()
        self.pacer.pause()
        try:
            notes = self.brain.minutes(desk, event, [tuple(t) for t in meeting["thread"]])
            title = " ".join("".join(c if c.isalnum() or c in " -_&,()" else " " for c in event.subject).split())
            saved = desk.use("create_document", {
                "filename": f"Minutes - {title[:80].strip()}.docx", "title": f"Minutes: {event.subject}",
                "content": notes})
            name = saved.removeprefix("Saved as ").partition(".docx")[0] + ".docx"
            desk.use("send_email", {
                "to": [a for a in meeting["present"] if a != organizer.id], "subject": f"Minutes: {event.subject}",
                "body": f"Minutes attached. Please reply with any corrections.\n\n{plain_text(notes)}", "attachments": [name]})
        except SpendingFreeze as error:
            self._freeze(now, str(error))
            return
        except (ShiftFailed, ToolError, OfficeError) as error:
            self.ledger.record(now, "problem", organizer.id, error=f"minutes for {event.subject}: {error}")
        with self.rules.lock:
            self.state.minutes_due.remove(meeting)
