"""What an agent can reach from its desk: Outlook, Word, Excel and the S: drive.

Every guardrail lives here, in code, so no amount of persuasive email gets around it.
"""

from __future__ import annotations

import hashlib
import threading
from collections import Counter
from collections.abc import Callable
from datetime import date, datetime, time, timedelta

from pydantic import ValidationError

from . import documents, records, tables
from .casework import SAVEABLE, Casework
from .config import Agent, Company, Person
from .forms import (
    TOOLS,
    AnalyzeData,
    BlockCalendar,
    CreateDocument,
    CreateSpreadsheet,
    DeclineMeeting,
    Directory,
    ListFiles,
    ReadEmail,
    ReadFile,
    ReplyEmail,
    SaveAttachment,
    ScheduleMeeting,
    SearchMailbox,
    SearchRecords,
    SendEmail,
    SetReminder,
    ToolError,
    UpdateNotes,
    UpdateSpreadsheet,
    ViewCalendar,
)
from .ledger import Ledger
from .office import Email, Event, Office, OfficeError
from .office.base import REMINDER, thread_key
from .pace import Pacer
from .records import Records
from .worklog import FILE_NAME as LOG_NAME
from .worklog import WorkLog

MAX_READ = 20_000
MAX_ROWS_SHOWN = 80
ROWS_IN_A_PREVIEW = 8
MAX_ROWS_COPIED = 20_000
NOTES = "Notes - {}.docx"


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


class Desk(Casework):
    def __init__(self, agent: Agent, company: Company, office: Office, ledger: Ledger, rules: HouseRules,
                 pacer: Pacer, now: Callable[[], datetime], log: WorkLog | None = None, cabinet: Records | None = None) -> None:
        self.agent = agent
        self.company = company
        self.office = office
        self.ledger = ledger
        self.rules = rules
        self.pacer = pacer
        self.now = now
        self.log = log or WorkLog()
        self.cabinet = cabinet or Records()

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
        except ToolError:
            raise
        except Exception as error:  # A damaged file is one agent's bad afternoon, not everybody's.
            self.ledger.record(self.now(), "problem", self.agent.id, error=f"{tool}: {type(error).__name__}: {error}")
            raise ToolError(f"that did not work ({type(error).__name__}). Try another way, or say what is blocking you.") from error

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
        self._vet([*to, *cc], args.body, args.attachments)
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
        item = None
        if not self.company.is_agent(self.company.find(original.sender)):
            item = self.log.tagged(subject) or self.receive(original)
            subject = subject if self.log.tagged(subject) else f"{subject} [{item.id}]"
        self._vet([*people, *others], args.body, args.attachments, original)
        self._post(people, others, subject, args.body, args.attachments, "normal", original)
        result = f"Replied to {', '.join(p.name for p in [*people, *others])}."
        if item and item.is_request and item.owner == self.agent.id:
            item.answered = True
            if item.live:
                result += f" {item.id} is still open: deliver_work when the answer is ready, or close_request if that was all they needed."
        return result

    def _post(self, to: list[Person], cc: list[Person], subject: str, body: str, attachments: list[str],
              importance: str = "normal", original: Email | None = None) -> None:
        everyone = [*to, *cc]
        if any(p.id == self.agent.id for p in everyone):
            raise ToolError("you cannot email yourself. Use your notes or a reminder.")
        files = [self._content(name) for name in attachments]
        if not self._alone and any(not self.company.is_agent(p) for p in everyone):
            for name, content in files:
                if not self.log.signed_off(content):
                    raise ToolError(f"{name} has not been approved by anyone who did not write it, so it cannot go to a person. "
                                    "Use submit_work, then deliver_work.")
        files = [(name.rpartition("/")[2], content) for name, content in files]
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
        if extension not in SAVEABLE:
            raise ToolError(f"only {', '.join(SAVEABLE)} attachments can be saved")
        content = self.office.fetch_attachment(self.agent.email, args.message_id, args.attachment)
        saved = self._store(args.attachment, content)
        if not self.log.paper(content):
            self.log.wrote(content, saved, self.company.find(email.sender).id, [])
        return f"Saved as {saved}."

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

    # Files

    def _content(self, filename: str) -> tuple[str, bytes]:
        """A file by name, from the S: drive or the filing cabinet. Forgives a missing folder or odd capitals."""
        filename = documents.without_drive(filename)
        if self.cabinet.holds(filename):
            return filename, self.cabinet.read(filename)
        if self.office.exists(filename):
            try:
                return filename, self.office.read_file(filename)
            except OfficeError:
                pass
        wanted = filename.lower().rpartition("/")[2]
        close = [n for n in [*self.office.list_files(), *self.cabinet.names()] if n.lower().rpartition("/")[2] == wanted]
        if len(close) == 1:
            return close[0], self.cabinet.read(close[0]) if self.cabinet.holds(close[0]) else self.office.read_file(close[0])
        if close:
            raise ToolError(f"there is more than one {filename!r}: {', '.join(close)}")
        raise ToolError(f"no file called {filename!r} on the S: drive or in the filing cabinet")

    def _looked(self, what: str) -> None:
        """Research leaves a trace, so a person can see how an answer was reached."""
        self.ledger.record(self.now(), "research", self.agent.id, what=what, paused=self.pacer.seconds)

    def _search_records(self, args: SearchRecords) -> str:
        self._looked(f"searched the filing cabinet for \"{args.query}\"")
        found = self.cabinet.search(args.query)
        if not found:
            return "Nothing in the filing cabinet matches. Try other words, or list_files to see what is there."
        return "\n\n".join(f"[{records.CABINET}{p.file}{', ' + p.where if p.where else ''}]\n{p.text}" for p in found)

    def _list_files(self, args: ListFiles) -> str:
        names = [n for n in [*self.office.list_files(), *self.cabinet.names()] if args.contains.lower() in n.lower()]
        more = f"\n... and {len(names) - 100} more. Narrow it down." if len(names) > 100 else ""
        return "\n".join(names[:100]) + more or "There is nothing like that on the S: drive or in the filing cabinet."

    def _read_file(self, args: ReadFile) -> str:
        name, content = self._content(args.filename)
        text = self._as_text(name, content)
        last = max(1, -(-len(text) // MAX_READ))
        if args.page > last:
            raise ToolError(f"{name} has {last} page{'s' if last > 1 else ''}")
        shown = text[(args.page - 1) * MAX_READ: args.page * MAX_READ]
        self.log.opened(content, self.agent.id, args.page, last)
        if args.page < last:
            return f"{shown}\n[Page {args.page} of {last}.]"
        self._looked(f"read {name}")
        warnings = self.concerns(name, content) if self.log.paper(content) else []
        return shown + ("\n\nWorth a look before this goes further:\n" + "\n".join(f"- {w}" for w in warnings) if warnings else "")

    def _as_text(self, name: str, content: bytes) -> str:
        extension = name.lower().rpartition(".")[2]
        if extension == "docx":
            return documents.document_text(content)
        if extension not in ("xlsx", "csv"):
            return "\n\n".join(f"[{where}]\n{text}" if where else text for where, text in records.pages(content, name))
        parts = []
        sheets = documents.read_workbook(content) if extension == "xlsx" else {None: []}
        for sheet, cells in sheets.items():
            label = f"[Sheet: {sheet}]\n" if sheet else ""
            if sheet and len(cells) <= MAX_ROWS_SHOWN:
                parts.append(label + documents.rows_text(cells))
                continue
            try:
                table = tables.load(content, name, sheet)
            except ValueError as error:
                parts.append(f"{label}({error})")
                continue
            limit = MAX_ROWS_SHOWN if len(table.rows) <= MAX_ROWS_SHOWN else ROWS_IN_A_PREVIEW
            body = documents.rows_text(cells[:limit + 1]) if sheet else "\n".join(
                [" | ".join(table.headers), *(" | ".join("" if v is None else str(v) for v in row) for row in table.rows[:limit])])
            rest = f"\n... {len(table.rows) - limit:,} more rows. Use analyze_data for the rest." if len(table.rows) > limit else ""
            parts.append(f"{label}{tables.outline(table)}\n\n{body}{rest}")
        return "\n\n".join(parts)

    def _analyze_data(self, args: AnalyzeData) -> str:
        name, content = self._content(args.filename)
        table = tables.load(content, name, args.sheet)
        self._looked(f"analyzed {name}" + (f" where {tables.describe_filters(args.filters)}" if args.filters else ""))
        return tables.analyze(table, args.group_by, args.measures, args.filters, args.sort_by,
                              drop_duplicates=args.drop_duplicates)

    def _store(self, name: str, content: bytes) -> str:
        """Write a new file under the first free name."""
        extension = "." + name.rpartition(".")[2].lower()
        name = documents.check_filename(name, extension)
        if name.lower() == LOG_NAME.lower():
            raise ToolError(f"{LOG_NAME} keeps itself up to date")
        with self.rules.drive:
            saved = documents.next_version(name, self.office.exists)
            self.office.write_file(saved, content)
        self.ledger.record(self.now(), "file", self.agent.id, name=saved, paused=self.pacer.seconds)
        return saved

    def _save(self, name: str, extension: str, content: bytes, sources: list[str]) -> str:
        name = documents.check_filename(name, extension)
        saved = self._store(name, content)
        self.log.wrote(content, saved, self.agent.id, sources)
        result = f"Saved as {saved}." + (f" ({name} was already taken.)" if saved != name else "")
        if warnings := self.concerns(saved, content):
            result += "\nBefore you send it on:\n" + "\n".join(f"- {w}" for w in warnings)
        return result

    def _sources(self, names: list[str]) -> list[str]:
        return list(dict.fromkeys(self._content(n)[0] for n in names))

    def _create_spreadsheet(self, args: CreateSpreadsheet) -> str:
        sources, sheets, copied = self._sources(args.sources), [], []
        for sheet in args.sheets:
            rows = sheet.rows
            if wanted := sheet.copy_from:
                name, content = self._content(wanted.filename)
                table = tables.load(content, name, wanted.sheet)
                table = tables.keep(table, wanted.filters)
                if wanted.drop_duplicates:
                    table = tables.without_duplicates(table)
                if len(table.rows) > MAX_ROWS_COPIED:
                    raise ToolError(f"that is {len(table.rows):,} rows. The limit is {MAX_ROWS_COPIED:,}. Filter it, or use analyze_data.")
                columns = [table.column(c) for c in wanted.columns] or range(len(table.headers))
                # Copied text is never a formula, whatever it starts with.
                rows = [[table.headers[c] for c in columns],
                        *([f"'{v}" if isinstance(v := row[c], str) and v.startswith("=") else v for c in columns] for row in table.rows)]
                for header, formula in wanted.add_columns.items():
                    rows[0].append(header)
                    for number, row in enumerate(rows[1:], start=2):
                        row.append(formula.replace("{row}", str(number)))
                sources.append(name)
                letters = ", ".join(f"{documents.get_column_letter(i)}={h}" for i, h in enumerate(rows[0], start=1))
                copied.append(f"{documents.sheet_title(sheet.name)}: {len(table.rows):,} rows copied, in rows 2 to {len(table.rows) + 1}. {letters}"
                              + (f" ({table.repeats} duplicates left out)" if wanted.drop_duplicates else "") + (f". Only where {tables.describe_filters(wanted.filters)}" if wanted.filters else ""))
            sheets.append((sheet.name, rows))
        sources = list(dict.fromkeys(sources))
        if sources and not any(s.name.lower() == "sources" for s in args.sheets):
            sheets.append(("Sources", [["File"], *([s] for s in sources)]))
        content = documents.build_workbook(sheets, self.agent.font, {s.name: s.formats for s in args.sheets})
        parts = [self._save(args.filename, ".xlsx", content, sources), *copied]
        if results := documents.calculated(content):
            parts.append(f"Calculated:\n{results}")
        return "\n".join(parts)

    def _update_spreadsheet(self, args: UpdateSpreadsheet) -> str:
        if not args.append_rows and not args.set_cells and not args.formats:
            raise ToolError("nothing to change")
        if args.filename.lower() == LOG_NAME.lower():
            raise ToolError(f"{LOG_NAME} keeps itself up to date")
        cells = {edit.cell: edit.value for edit in args.set_cells}
        with self.rules.drive:
            name, before = self._content(args.filename)
            if name.startswith(records.CABINET):
                raise ToolError("the filing cabinet is read-only. Copy what you need into a new workbook.")
            after = documents.edit_workbook(before, args.sheet, args.append_rows, cells, self.agent.font, args.formats)
            self.office.write_file(name, after)
        self.log.wrote(after, name, self.agent.id, [], before)
        self.ledger.record(self.now(), "edit", self.agent.id, name=name, paused=self.pacer.seconds)
        results = documents.calculated(after)
        return "Saved." + (f"\nCalculated:\n{results}" if results else "")

    def _create_document(self, args: CreateDocument) -> str:
        sources = self._sources(args.sources)
        listed = "\n\n# Sources\n" + "\n".join(f"- {s}" for s in sources) if sources else ""
        return self._save(args.filename, ".docx", self._document(args.title, args.content + listed), sources)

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
