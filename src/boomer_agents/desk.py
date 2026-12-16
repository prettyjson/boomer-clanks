"""What an agent can reach from its desk: Outlook, Word, Excel and the S: drive.

Every guardrail lives here, in code, so no amount of persuasive email gets around it.
"""

from __future__ import annotations

import hashlib
import threading
from collections import Counter
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import documents
from .config import Agent, Company, Person
from .ledger import Ledger
from .office import Email, Event, Office, OfficeError
from .office.base import REMINDER, thread_key
from .pace import Pacer

MAX_READ = 20_000
NOTES = "Notes - {}.docx"


class ToolError(Exception):
    """Told to the agent, who is expected to cope."""


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReadEmail(Args):
    message_id: str


class SearchMailbox(Args):
    query: str = Field(min_length=1, description="Words that must all appear in the sender, subject or body.")


class SendEmail(Args):
    to: list[str] = Field(min_length=1, description="Names or email addresses from the company directory.")
    cc: list[str] = []
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, description="Plain text. Your signature is added for you.")
    attachments: list[str] = Field(default=[], description="Names of files on the S: drive.")
    importance: Literal["normal", "high"] = "normal"


class ReplyEmail(Args):
    message_id: str
    body: str = Field(min_length=1, description="Plain text. Your signature is added for you.")
    reply_all: bool = False
    attachments: list[str] = Field(default=[], description="Names of files on the S: drive.")


class SaveAttachment(Args):
    message_id: str
    attachment: str


class Directory(Args):
    query: str = Field(description="Part of a name or job title. Empty lists the first 25 people.")


class ViewCalendar(Args):
    day: date
    people: list[str] = Field(default=[], description="Whose free/busy to check. Empty means your own calendar.")


class ScheduleMeeting(Args):
    subject: str = Field(min_length=1, max_length=150)
    attendees: list[str] = Field(min_length=1)
    start: datetime = Field(description="Local office time, e.g. 2026-03-02T14:00")
    minutes: int = Field(ge=15, le=120)
    agenda: str = Field(min_length=1)


class DeclineMeeting(Args):
    meeting_id: str
    reason: str = Field(min_length=1)


class BlockCalendar(Args):
    subject: str = Field(min_length=1, max_length=150)
    start: datetime = Field(description="Local office time, e.g. 2026-03-02T14:00")
    minutes: int = Field(ge=15, le=240)


class SetReminder(Args):
    at: datetime = Field(description="Local office time. You are brought back to your desk then.")
    note: str = Field(min_length=1, max_length=200)


class ListFiles(Args):
    contains: str = ""


class ReadFile(Args):
    filename: str


class Sheet(Args):
    name: str
    rows: list[list[str | int | float | bool | None]] = Field(
        min_length=1, description="First row is the header. Formulas start with =, e.g. =SUM(B2:B9).")


class CreateSpreadsheet(Args):
    filename: str
    sheets: list[Sheet] = Field(min_length=1, max_length=10)


class CellEdit(Args):
    cell: str
    value: str | int | float | bool | None


class UpdateSpreadsheet(Args):
    filename: str
    sheet: str | None = None
    append_rows: list[list[str | int | float | bool | None]] = []
    set_cells: list[CellEdit] = []


class CreateDocument(Args):
    filename: str
    title: str
    content: str = Field(min_length=1, description="Light markdown: # headings, - bullets, **bold**, | tables |.")


class UpdateNotes(Args):
    content: str = Field(min_length=1, max_length=6000, description="Replaces your whole notes document.")


TOOLS: dict[str, tuple[type[Args], str]] = {
    "read_email": (ReadEmail, "Open one message from your mailbox in full."),
    "search_mailbox": (SearchMailbox, "Search your mailbox, newest first."),
    "send_email": (SendEmail, "Start a new email. Reply to the existing thread instead when there is one."),
    "reply_email": (ReplyEmail, "Reply to a message. Reply-all only when everyone on it needs the answer."),
    "save_attachment": (SaveAttachment, "Save an email attachment to the S: drive so it can be opened."),
    "look_up_people": (Directory, "Search the company directory for a colleague."),
    "view_calendar": (ViewCalendar, "See a day's appointments, yours or colleagues' free/busy."),
    "schedule_meeting": (ScheduleMeeting, "Send a meeting invitation. Check calendars first. You run the meetings you schedule."),
    "decline_meeting": (DeclineMeeting, "Decline an invitation, with a reason."),
    "block_calendar": (BlockCalendar, "Block time for focused work. You will not be reachable during it."),
    "set_reminder": (SetReminder, "Put a follow-up in your calendar, e.g. to chase a reply that has not come."),
    "list_files": (ListFiles, "List files on the shared S: drive."),
    "read_file": (ReadFile, "Open a Word document or Excel workbook from the S: drive."),
    "create_spreadsheet": (CreateSpreadsheet, "Save a new Excel workbook to the S: drive. An existing name gets a new version."),
    "update_spreadsheet": (UpdateSpreadsheet, "Edit cells or add rows in an existing Excel workbook."),
    "create_document": (CreateDocument, "Save a new Word document to the S: drive. An existing name gets a new version."),
    "update_notes": (UpdateNotes, "Rewrite your own notes. They are all you remember between sittings."),
}


def tool_definitions() -> list[dict]:
    """In a fixed order, so every agent shares one cached prefix."""
    return [
        {"name": name, "description": description, "input_schema": args.model_json_schema()}
        for name, (args, description) in TOOLS.items()
    ]


class HouseRules:
    """Counters shared by every desk in the building."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.sent: Counter[tuple[str, date]] = Counter()
        self.threads: Counter[tuple[str, date]] = Counter()
        self.meetings: Counter[tuple[str, date]] = Counter()
        self.fingerprints: set[tuple[str, date]] = set()
        self.drive = threading.RLock()
        """New versions are named under this lock, so two people never save over each other."""


class Desk:
    def __init__(self, agent: Agent, company: Company, office: Office, ledger: Ledger, rules: HouseRules,
                 pacer: Pacer, now: Callable[[], datetime]) -> None:
        self.agent = agent
        self.company = company
        self.office = office
        self.ledger = ledger
        self.rules = rules
        self.pacer = pacer
        self.now = now

    def use(self, tool: str, args: dict) -> str:
        """Run one tool. Raises ToolError with something the agent can act on."""
        if tool not in TOOLS:
            raise ToolError(f"there is no tool called {tool}")
        try:
            parsed = TOOLS[tool][0].model_validate(args)
        except ValidationError as error:
            problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()[:5])
            raise ToolError(f"that form was filled in incorrectly: {problems}") from None
        self.pacer.pause()
        try:
            return getattr(self, f"_{tool}")(parsed)
        except (OfficeError, ValueError) as error:
            raise ToolError(str(error)) from error

    # People

    def _resolve(self, names: list[str]) -> list[Person]:
        people = {}
        for name in names:
            person = self.company.find(name)
            if person is None:
                raise ToolError(f"{name!r} is not in the company directory, or the name is ambiguous. "
                                "You can only contact people in the directory.")
            people[person.id] = person
        return list(people.values())

    def _look_up_people(self, args: Directory) -> str:
        query = args.query.lower()
        found = [p for p in self.company.everyone if query in f"{p.name} {p.title} {p.email}".lower()][:25]
        return "\n".join(f"{p.name}, {p.title} <{p.email}>" for p in found) or "Nobody by that name."

    # Outlook

    def _read_email(self, args: ReadEmail) -> str:
        email = self.office.get_email(self.agent.email, args.message_id)
        self._require_colleague(email)
        return format_email(email, self.company)

    def _require_colleague(self, email: Email) -> None:
        if not self.company.find(email.sender):
            raise ToolError("that message is from outside the company directory and is being held for a person to review")

    def _search_mailbox(self, args: SearchMailbox) -> str:
        found = [m for m in self.office.search_mail(self.agent.email, args.query) if self.company.find(m.sender)]
        return "\n".join(
            f"[{m.id}] {m.sent:%a %H:%M} {self._name(m.sender)}: {m.subject}" for m in found) or "No results."

    def _name(self, address: str) -> str:
        person = self.company.find(address)
        return person.name if person else address

    def _send_email(self, args: SendEmail) -> str:
        to = self._resolve(args.to)
        cc = [p for p in self._resolve(args.cc) if p not in to]
        self._post(to, cc, args.subject, args.body, args.attachments, args.importance)
        return f"Sent to {', '.join(p.name for p in [*to, *cc])}."

    def _reply_email(self, args: ReplyEmail) -> str:
        original = self.office.get_email(self.agent.email, args.message_id)
        self._require_colleague(original)
        to, cc = [original.sender], []
        if args.reply_all:
            cc = [a for a in [*original.to, *original.cc] if self.company.find(a)]
        people = self._resolve(to)
        others = [p for p in self._resolve(cc) if p not in people and p.id != self.agent.id]
        subject = original.subject if original.subject.lower().startswith("re:") else f"RE: {original.subject}"
        self._post(people, others, subject, args.body, args.attachments, "normal", original)
        return f"Replied to {', '.join(p.name for p in [*people, *others])}."

    def _post(self, to: list[Person], cc: list[Person], subject: str, body: str, attachments: list[str],
              importance: str = "normal", original: Email | None = None) -> None:
        everyone = [*to, *cc]
        if any(p.id == self.agent.id for p in everyone):
            raise ToolError("you cannot email yourself. Use your notes or a reminder.")
        files = [(name, self.office.read_file(name)) for name in attachments]
        today, limits = self.now().date(), self.company.limits
        thread = (thread_key(subject), today)
        fingerprint = hashlib.sha256(
            "\0".join([self.agent.id, *sorted(p.id for p in everyone), thread[0], body.strip()]).encode()).hexdigest()
        with self.rules.lock:
            if (fingerprint, today) in self.rules.fingerprints:
                raise ToolError("you already sent exactly that today")
            if self.rules.sent[self.agent.id, today] >= limits.emails_per_agent_per_day:
                raise ToolError("you have reached your email limit for today. Pick this up tomorrow.")
            if self.rules.threads[thread] >= limits.replies_per_thread:
                raise ToolError("Reply-All Storm Protection: this thread is closed for the day.")
            self.rules.fingerprints.add((fingerprint, today))
            self.rules.sent[self.agent.id, today] += 1
            self.rules.threads[thread] += 1
        text = f"{body.strip()}\n\n{self.signature(everyone)}"
        if original:
            quoted = "\n".join(f"> {line}" for line in original.body.splitlines()[:40])
            text += f"\n\nFrom: {self._name(original.sender)}\nSent: {original.sent:%A, %B %d, %Y %I:%M %p}\n{quoted}"
        self.office.send(self.agent.email, [p.email for p in to], [p.email for p in cc], subject, text, files,
                         importance, original.id if original else None)
        self.ledger.record(self.now(), "email", self.agent.id, to=[p.id for p in to], cc=[p.id for p in cc],
                           subject=subject, body=body.strip(), attachments=attachments, importance=importance,
                           paused=self.pacer.seconds)

    def _disclosed(self, text: str, recipients: list[Person]) -> str:
        """Invitations and declines have no signature, except when a person will read them."""
        return text if all(map(self.company.is_agent, recipients)) else f"{text}\n\n{self.signature(recipients)}"

    def signature(self, recipients: list[Person]) -> str:
        lines = [self.agent.sign_off or "Regards,", f"{self.agent.name}", f"{self.agent.title}, {self.company.name}"]
        if any(not self.company.is_agent(p) for p in recipients):
            lines.append(f"{self.agent.name} is an AI agent. Questions or concerns: {self.company.owner.name} "
                         f"<{self.company.owner.email}>")
        return "\n".join(lines)

    def _save_attachment(self, args: SaveAttachment) -> str:
        email = self.office.get_email(self.agent.email, args.message_id)
        self._require_colleague(email)
        extension = "." + args.attachment.rpartition(".")[2].lower()
        if extension not in (".xlsx", ".docx", ".txt", ".csv"):
            raise ToolError("only .xlsx, .docx, .txt and .csv attachments can be saved")
        content = self.office.fetch_attachment(self.agent.email, args.message_id, args.attachment)
        return self._save(args.attachment, extension, content)

    # Calendar

    def _local(self, at: datetime) -> datetime:
        at = at.replace(tzinfo=self.company.tz) if at.tzinfo is None else at.astimezone(self.company.tz)
        if at < self.now():
            raise ToolError(f"{at:%a %H:%M} has already happened. It is {self.now():%a %H:%M}.")
        return at

    def day(self, person: Person, day: date) -> list[Event]:
        """Invitations from outside the directory are left out: strangers get no say in how anyone spends the day."""
        start = datetime.combine(day, time(0), self.company.tz)
        events = self.office.events(person.email, start, start + timedelta(days=1))
        return [e for e in events if self.company.find(e.organizer)]

    def _view_calendar(self, args: ViewCalendar) -> str:
        if not args.people:
            return format_day(self.day(self.agent, args.day), self.company) or "Nothing scheduled."
        lines = []
        for person in self._resolve(args.people):
            if not self.company.is_agent(person):
                lines.append(f"{person.name}: calendar is private. Ask them.")
                continue
            busy = [f"{e.start:%H:%M}-{e.end:%H:%M}" for e in self.day(person, args.day) if e.busy and not e.declined]
            lines.append(f"{person.name}: busy {', '.join(busy)}" if busy else f"{person.name}: free all day")
        return "\n".join(lines)

    def _schedule_meeting(self, args: ScheduleMeeting) -> str:
        people = [p for p in self._resolve(args.attendees) if p.id != self.agent.id]
        if not people:
            raise ToolError("a meeting needs somebody else in it")
        start = self._local(args.start)
        end = start + timedelta(minutes=args.minutes)
        self._office_hours(start, end)
        if start < self.now() + timedelta(minutes=self.company.tick_minutes):
            raise ToolError("that is too short notice. Give people a little time to see the invitation.")
        key = (self.agent.id, self.now().date())
        with self.rules.lock:
            if self.rules.meetings[key] >= self.company.limits.meetings_per_agent_per_day:
                raise ToolError("you have scheduled enough meetings for one day. Send an email.")
            self.rules.meetings[key] += 1
        self.office.create_event(self.agent.email, args.subject, start, end, [p.email for p in people],
                                 self._disclosed(args.agenda, people))
        self.ledger.record(self.now(), "invite", self.agent.id, subject=args.subject, start=start.isoformat(),
                           minutes=args.minutes, attendees=[p.id for p in people], agenda=args.agenda,
                           paused=self.pacer.seconds)
        clashes = [p.name for p in people if self.company.is_agent(p)
                   and sum(e.covers(start) for e in self.day(p, start.date())) > 1]
        warning = f" Note: {', '.join(clashes)} already had something then." if clashes else ""
        return f"Invitation sent for {start:%a %H:%M}.{warning}"

    def _office_hours(self, start: datetime, end: datetime) -> None:
        if start.weekday() > 4 or start.time() < self.company.opens or end.time() > self.company.closes \
                or end.date() != start.date():
            raise ToolError(f"the office is open {self.company.opens:%H:%M} to {self.company.closes:%H:%M}, Monday to Friday")

    def _decline_meeting(self, args: DeclineMeeting) -> str:
        organizer = self.company.find(self.office.get_event(self.agent.email, args.meeting_id).organizer)
        if organizer is None:
            raise ToolError("that invitation is from outside the company directory. Leave it for a person.")
        self.office.decline(self.agent.email, args.meeting_id, self._disclosed(args.reason, [organizer]))
        self.ledger.record(self.now(), "decline", self.agent.id, reason=args.reason, paused=self.pacer.seconds)
        return "Declined."

    def _block_calendar(self, args: BlockCalendar) -> str:
        start = self._local(args.start)
        end = start + timedelta(minutes=args.minutes)
        self._office_hours(start, end)
        self.office.create_event(self.agent.email, args.subject, start, end)
        self.ledger.record(self.now(), "block", self.agent.id, subject=args.subject, start=start.isoformat(),
                           minutes=args.minutes, paused=self.pacer.seconds)
        return "Blocked."

    def _set_reminder(self, args: SetReminder) -> str:
        at = self._local(args.at)
        self.office.create_event(self.agent.email, REMINDER + args.note, at, at + timedelta(minutes=15), busy=False)
        return f"Reminder set for {at:%a %H:%M}."

    # S: drive

    def _list_files(self, args: ListFiles) -> str:
        names = [n for n in self.office.list_files() if args.contains.lower() in n.lower()]
        more = f"\n... and {len(names) - 100} more. Narrow it down." if len(names) > 100 else ""
        return "\n".join(names[:100]) + more or "The S: drive has nothing like that."

    def _read_file(self, args: ReadFile) -> str:
        content = self.office.read_file(args.filename)
        extension = args.filename.lower().rpartition(".")[2]
        if extension == "xlsx":
            text = documents.workbook_text(content)
        elif extension == "docx":
            text = documents.document_text(content)
        elif extension in ("txt", "csv"):
            text = content.decode("utf-8", errors="replace")
        else:
            raise ToolError("that file type will not open on this computer")
        if len(text) > MAX_READ:
            text = text[:MAX_READ] + f"\n[Stopped here. The file is {len(text):,} characters long.]"
        return text

    def _save(self, name: str, extension: str, content: bytes) -> str:
        name = documents.check_filename(name, extension)
        with self.rules.drive:
            saved = documents.next_version(name, self.office.exists)
            self.office.write_file(saved, content)
        self.ledger.record(self.now(), "file", self.agent.id, name=saved, paused=self.pacer.seconds)
        return f"Saved as {saved}." + (f" ({name} was already taken.)" if saved != name else "")

    def _create_spreadsheet(self, args: CreateSpreadsheet) -> str:
        sheets = [(s.name, s.rows) for s in args.sheets]
        return self._save(args.filename, ".xlsx", documents.build_workbook(sheets, self.agent.font))

    def _update_spreadsheet(self, args: UpdateSpreadsheet) -> str:
        if not args.append_rows and not args.set_cells:
            raise ToolError("nothing to change")
        cells = {edit.cell: edit.value for edit in args.set_cells}
        with self.rules.drive:
            before = self.office.read_file(args.filename)
            after = documents.edit_workbook(before, args.sheet, args.append_rows, cells, self.agent.font)
            self.office.write_file(args.filename, after)
        self.ledger.record(self.now(), "edit", self.agent.id, name=args.filename, paused=self.pacer.seconds)
        return "Saved."

    def _create_document(self, args: CreateDocument) -> str:
        return self._save(args.filename, ".docx", self._document(args.title, args.content))

    def _document(self, title: str, content: str) -> bytes:
        return documents.build_document(title, content, self.agent.name, self.company.name, self.agent.font)

    # Memory is a Word document, like everything else

    def notes(self) -> str:
        name = NOTES.format(self.agent.name)
        if not self.office.exists(name):
            return ""
        return documents.document_text(self.office.read_file(name)).partition("\n")[2]

    def _update_notes(self, args: UpdateNotes) -> str:
        with self.rules.drive:
            self.office.write_file(NOTES.format(self.agent.name), self._document("Notes", args.content))
        return "Notes saved."


def format_email(email: Email, company: Company) -> str:
    def names(addresses: list[str]) -> str:
        return ", ".join(p.name if (p := company.find(a)) else a for a in addresses)

    lines = [
        f"[{email.id}] From: {names([email.sender])} | To: {names(email.to)}"
        + (f" | Cc: {names(email.cc)}" if email.cc else ""),
        f"Subject: {email.subject}" + (" (HIGH IMPORTANCE)" if email.importance == "high" else ""),
        f"Sent: {email.sent:%a %H:%M}" + (f" | Attached: {', '.join(email.attachments)}" if email.attachments else ""),
        "",
        email.body[:MAX_READ],
    ]
    return "\n".join(lines)


def format_day(events: list[Event], company: Company) -> str:
    lines = []
    for event in events:
        who = ""
        if event.is_meeting:
            people = [event.organizer, *event.attendees]
            who = " with " + ", ".join(p.name if (p := company.find(a)) else a for a in people)
        state = " (you declined)" if event.declined else ""
        lines.append(f"{event.start:%H:%M}-{event.end:%H:%M} {event.subject}{who} [{event.id}]{state}")
    return "\n".join(lines)
