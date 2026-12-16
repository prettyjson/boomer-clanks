"""Handing work down, checking it, and handing it back up."""

from __future__ import annotations

import contextlib
import math
import re
from typing import TYPE_CHECKING

from . import documents, records, tables
from .config import Person
from .forms import AskRequester, AssignWork, CloseRequest, DeliverWork, ReviewWork, SubmitWork, ToolError
from .office import Email, OfficeError
from .worklog import Item

if TYPE_CHECKING:
    from .desk import Desk

QUOTED = re.compile(r"\n\s*(From: .*\n\s*(Sent|Date): |-+ ?Original Message ?-+|_{10,}|On .{5,80} wrote:)", re.I)
PROMISES_A_FILE = re.compile(r"attach|spreadsheet|workbook|\.(xlsx|docx)", re.I)
WAIT = "The answer comes by email, so leave it there and get on with something else."
SAVEABLE = (".xlsx", ".docx", ".csv", ".txt", ".md", ".pdf", ".pptx")


def new_text(body: str) -> str:
    """An email without the older ones quoted underneath."""
    return QUOTED.split("\n" + body, maxsplit=1)[0].strip()


def _middle_out(text: str, limit: int = 6000) -> str:
    """How it started and how it stands."""
    return text if len(text) <= limit else f"{text[:limit // 2]}\n[...]\n{text[-limit // 2:]}"


class Casework:
    """The part of a desk that deals with work requests. Mixed into Desk."""

    @property
    def _alone(self: Desk) -> bool:
        """With one agent there is nobody to check the work, and the person is told so."""
        return len(self.company.agents) == 1

    def _item(self: Desk, item_id: str) -> Item:
        item = self.log.get(item_id)
        if item is None:
            raise ToolError(f"there is no work request {item_id}")
        return item

    def _mine(self: Desk, item_id: str) -> Item:
        item = self._item(item_id)
        if item.owner != self.agent.id:
            raise ToolError(f"{item.id} belongs to {self._who(item.owner)}, who takes it from here. Leave it with them.")
        if item.status in ("done", "closed"):
            raise ToolError(f"{item.id} is already {item.status}")
        return item

    def _who(self: Desk, person_id: str) -> str:
        return next((p.name for p in self.company.everyone if p.id == person_id), person_id)

    def _person(self: Desk, person_id: str) -> Person:
        return next(p for p in self.company.everyone if p.id == person_id)

    def _colleague(self: Desk, name: str) -> Person:
        person, = self._resolve([name])
        if not self.company.is_agent(person):
            raise ToolError(f"{person.name} is a person. Agents do not give people work. Ask by email instead.")
        if person.id == self.agent.id:
            raise ToolError("that is you")
        return person

    def _unfinished(self: Desk, item: Item) -> None:
        live = [p for p in self.log.pieces(item) if p.live]
        if live:
            raise ToolError("still under way: " + ", ".join(f"{p.id} with {self._who(self.log.court(p) or p.owner)}" for p in live)
                            + ". Wait for it, or close it if it is no longer needed.")

    # Down

    def _assign_work(self: Desk, args: AssignWork) -> str:
        parent = self._mine(args.work_request)
        if parent.status == "in review":
            raise ToolError(f"{parent.id} is being checked")
        person = self._colleague(args.to)
        request, above = self.log.root(parent), parent
        depth = 1
        while above.parent:
            if above.given_by == person.id:
                raise ToolError(f"{person.name} gave this to you. Send it back with submit_work, or reply with your question.")
            above, depth = self.log.items[above.parent], depth + 1
        if depth >= self.company.limits.levels_per_request:
            raise ToolError("this has been handed down enough times. Do it yourself.")
        if sum(self.log.root(i) is request for i in list(self.log.items.values())) > self.company.limits.pieces_per_request:
            raise ToolError("this request is already in as many pieces as it can be")
        due = self._local(args.due) if args.due else None
        item = self.log.assign(parent, self.agent.id, person.id, args.title, args.instructions, due, self.now())
        asked_by = self._who(request.given_by)
        details = [f"Work request: {item.id}, part of \"{request.title}\" for {asked_by}",
                   *([f"Due: {due:%A %H:%M}"] if due else []), "Please send it back to me to check when it's done."]
        try:
            self._post([person], [], f"{args.title} [{item.id}]", args.instructions.strip() + "\n\n" + "\n".join(details), args.files)
        except (ToolError, OfficeError):
            self.log.items.pop(item.id)
            raise
        self.ledger.record(self.now(), "assign", self.agent.id, item=item.id, to=person.id, title=args.title,
                           paused=self.pacer.seconds)
        return f"Assigned to {person.name} as {item.id}."

    # Up

    def _submit_work(self: Desk, args: SubmitWork) -> str:
        item = self._mine(args.work_request)
        if item.status == "in review":
            raise ToolError(f"{item.id} is already with {self._who(item.reviewer)}. {WAIT}")
        if self._alone:
            raise ToolError("there is nobody else here to check it. Check it yourself, then use deliver_work.")
        self._unfinished(item)
        if item.approved and item.is_request:
            papers = [self._content(name) for name in args.files or item.files]
            if all(self.log.signed_off(content) for _, content in papers) and not self._unchecked(item, args.message, papers):
                raise ToolError(f"{self._who(item.reviewer)} has already approved this. Use deliver_work to send it to {self._who(item.given_by)}.")
        boss = self.company.agents_by_id.get(self.agent.reports_to or "")
        default = self.company.agents_by_id.get(item.given_by) or boss
        if not args.reviewer and not default:
            raise ToolError("say who should check this, with `reviewer`")
        if args.reviewer and not self.company.is_agent(self._resolve([args.reviewer])[0]):
            other = default or next(a for a in self.company.agents if a.id != self.agent.id)
            raise ToolError(f"{args.reviewer} gets the finished work, after a colleague has checked it. Send it to one first, such as {other.name}.")
        reviewer = self._colleague(args.reviewer) if args.reviewer else default
        if not args.files and (forgotten := self._unseen(item, args.message)):
            raise ToolError(f"you have not attached anything to check. Put it in `files`. You made: {', '.join(forgotten)}.")
        files = []
        for name in args.files:
            name, content = self._content(name)
            if name.startswith(records.CABINET):
                raise ToolError(f"{name} is a company record. List it as a source instead.")
            paper = self.log.paper(content)
            if paper and reviewer.id in paper.authors:
                raise ToolError(f"{reviewer.name} worked on {name}, so somebody else has to check it")
            files.append(name)
        self._post([reviewer], [], f"RE: {item.title} [{item.id}]", f"{args.message.strip()}\n\nReady for you to check.", files)
        self.log.submit(item, reviewer.id, files, args.message, self.now())
        self.ledger.record(self.now(), "submit", self.agent.id, item=item.id, to=reviewer.id, files=files, paused=self.pacer.seconds)
        return f"Sent to {reviewer.name} to check. {WAIT}"

    def _review_work(self: Desk, args: ReviewWork) -> str:
        item = self._item(args.work_request)
        if item.status != "in review" or item.reviewer != self.agent.id:
            raise ToolError(f"{item.id} is not waiting for you to check it")
        approve = args.decision == "approve"
        if not approve and not args.comments.strip():
            raise ToolError("say what has to change, in `comments`")
        papers = [self._content(name) for name in item.files]
        for name, content in papers:
            paper = self.log.paper(content)
            if not paper or self.agent.id not in paper.opened_by:
                raise ToolError(f"open {name} and read all of it before you decide. It may have changed since you last looked.")
            if approve and self.agent.id in paper.authors:
                raise ToolError(f"you worked on {name}, so somebody else has to approve it")
        owner, giver = self._person(item.owner), self._person(item.given_by)
        to_tell = [giver] if self.company.is_agent(giver) and giver.id != self.agent.id else []
        if approve:
            # An approval nobody has to act on is filed, not read. See Workday._inbox.
            prefix = "RE" if to_tell or item.is_request else "Approved"
            body = f"Approved.\n\nWhat I checked: {args.checked.strip()}" + (f"\n\n{args.comments.strip()}" if args.comments else "")
            if item.is_request:
                body += f"\n\nIt's ready for you to send to {giver.name}."
        else:
            prefix = "RE"
            body = f"{args.comments.strip()}\n\nWhat I checked: {args.checked.strip()}\n\nPlease send it back to me when it's fixed."
            to_tell = []
        self._post([owner], to_tell, f"{prefix}: {item.title} [{item.id}]", body, item.files if approve and to_tell else [])
        if approve:
            for name, content in papers:
                self.log.sign(content, name, self.agent.id)
        self.log.review(item, approve, args.checked if approve else args.comments, self.now())
        self.ledger.record(self.now(), "review", self.agent.id, item=item.id, of=item.owner, approved=approve,
                           files=item.files, notes=args.checked if approve else args.comments, paused=self.pacer.seconds)
        if approve:
            parent = self.log.items.get(item.parent) if item.parent else None
            if parent and self.log.court(parent) == self.agent.id:
                return f"Approved. That was the last open piece of {parent.id}, so it is back with you."
            return f"Approved, and {owner.name} has been told. That was your part of {item.id}, and it is finished."
        note = " It has come back three times now. Consider fixing it yourself, or asking for help." if item.returns >= 3 else ""
        return f"Returned to {owner.name}.{note}"

    # Back to the person who asked

    def _request(self: Desk, item_id: str) -> Item:
        item = self._mine(item_id)
        if not item.is_request:
            raise ToolError(f"{item.id} is a piece of {self.log.root(item).id}. Send it to {self._who(item.given_by)} with submit_work.")
        return item

    def _write_back(self: Desk, item: Item, body: str, files: list[str]) -> None:
        try:
            original = self.office.get_email(self.agent.email, item.message_id)
        except OfficeError:
            original = None  # Deleted or moved. A new thread will do.
        subject = item.title if item.title.lower().startswith("re:") else f"RE: {item.title}"
        self._post([self._person(item.given_by)], [], f"{subject} [{item.id}]", body, files, "normal", original)

    def _ask_requester(self: Desk, args: AskRequester) -> str:
        item = self._request(args.work_request)
        self._write_back(item, args.question, [])
        self.log.finish(item, "waiting", self.now())
        self.ledger.record(self.now(), "ask", self.agent.id, item=item.id, paused=self.pacer.seconds)
        return f"Asked {self._who(item.given_by)}. You will hear when there is an answer."

    def _deliver_work(self: Desk, args: DeliverWork) -> str:
        item = self._request(args.work_request)
        if item.status == "in review":
            raise ToolError(f"{item.id} is still with {self._who(item.reviewer)}. {WAIT}")
        self._unfinished(item)
        if not args.files and (forgotten := item.files or self._unseen(item, args.message)):
            raise ToolError(f"nothing is attached, and {self._who(item.given_by)} cannot see the S: drive. Put the finished work in `files`. "
                            f"There is: {', '.join(forgotten)}.")
        authors, checkers = [], []
        papers = [self._content(name) for name in args.files]
        for name, content in papers:
            if not self._alone and not self.log.signed_off(content):
                raise ToolError(f"{name}, as it is now, has not been approved by anyone who did not write it. Use submit_work first.")
            paper = self.log.paper(content)
            if paper:
                authors += paper.authors
                checkers += [p for p in paper.signed_by if p not in paper.authors]
        if not self._alone and (loose := self._unchecked(item, args.message, papers)):
            raise ToolError(f"nobody has checked these figures in your message: {', '.join(loose[:10])}. Use figures from the "
                            "attached files, or have the message itself checked with submit_work.")

        def names(ids: list[str]) -> str:
            people = [self._who(i) for i in dict.fromkeys(ids)]
            return " and ".join([", ".join(people[:-1]), people[-1]] if len(people) > 1 else people)

        credits = [f"Prepared by {names(authors)}."] if authors else []
        if papers:
            credits.append(f"Checked by {names(checkers)}." if checkers else "No second agent has checked this.")
        body = args.message.strip() + (f"\n\n{' '.join(credits)} All of us are AI agents, so please look it over before you rely on it."
                                       if credits else "")
        self._write_back(item, body, [n for n, _ in papers])
        item.answered = True
        item.files = [n for n, _ in papers]
        self.log.finish(item, "closed", self.now(), args.message)
        self.ledger.record(self.now(), "deliver", self.agent.id, item=item.id, to=item.given_by, files=item.files,
                           title=item.title, message=body, paused=self.pacer.seconds)
        return f"Delivered to {self._who(item.given_by)}. {item.id} is closed."

    def _close_request(self: Desk, args: CloseRequest) -> str:
        item = self._item(args.work_request)
        if item.is_request:
            self._request(args.work_request)
            if not item.answered:
                raise ToolError(f"{self._who(item.given_by)} has not had an answer yet. Use deliver_work.")
        elif item.given_by != self.agent.id:
            raise ToolError(f"only {self._who(item.given_by)} can close {item.id}")
        for piece in [item, *self.log.pieces(item)]:
            if piece.live or piece is item:
                self.log.finish(piece, "closed", self.now(), args.reason)
        self.ledger.record(self.now(), "close", self.agent.id, item=item.id, reason=args.reason, paused=self.pacer.seconds)
        return "Closed."

    # What is on the desk

    def receive(self: Desk, email: Email) -> Item:
        """Log an email from a person. Every one gets a number, so every one gets an answer."""
        person = self.company.find(email.sender)
        item = self.log.tagged(email.subject)
        if item:
            item = self.log.root(item)
            if item.given_by != person.id:
                return item  # Somebody else wrote in about it. The owner still owns it.
            self.log.replied(item, f"{person.name} wrote on {email.sent:%B %d at %H:%M}:\n{new_text(email.body)}", self.now())
        else:
            first = next((a for address in email.to if (a := self.company.agents_by_email.get(address.lower()))), self.agent)
            item, new = self.log.open(person.id, first.id, email.subject, email.body, email.id, email.sent)
            if first.id == self.agent.id:
                item.message_id = email.id
            if new:
                self.ledger.record(self.now(), "request", person.id, item=item.id, title=item.title, to=item.owner)
        if item.owner == self.agent.id:
            for name in email.attachments:
                try:
                    if not name.lower().endswith(SAVEABLE):
                        raise ToolError("not a kind of file we can open")
                    content = self.office.fetch_attachment(self.agent.email, email.id, name)
                    saved = self._store(documents.tidy_filename(name), content)
                except (OfficeError, ToolError, ValueError) as error:
                    item.detail += f"\n\n(The attachment {name} could not be saved: {error}. Tell {person.name} if it matters.)"
                    continue
                self.log.wrote(content, saved, person.id, [])
                item.attached.append(saved)
        return item

    def plate(self: Desk) -> str:
        """Everything this agent has open, with enough detail to pick it up cold."""
        parts = []
        for item in self.log.concerning(self.agent.id):
            request, move = self.log.root(item), self.log.court(item)
            head = f"{item.id} \"{item.title}\"" + (f", part of \"{request.title}\"" if item is not request else "") \
                + f", for {self._who(request.given_by)}" + (f", due {item.due:%a %H:%M}" if item.due else "")
            if move != self.agent.id:
                if item.owner != self.agent.id or not item.is_request:
                    parts.append(f"{head}: with {self._who(move or item.owner)}, {item.status}. Nothing for you to do yet.")
                continue
            if item.status == "in review":
                parts.append(f"{head}: {self._who(item.owner)} sent this for YOU TO CHECK. Files: {', '.join(item.files) or 'none'}.\n"
                             f"What was asked for: {_middle_out(item.detail, 3000)}")
                continue
            lines = [f"{head}: YOURS TO DO, from {self._who(item.given_by)}.", f"What was asked for: {_middle_out(item.detail)}"]
            if item.attached:
                lines.append(f"Files that came with it: {', '.join(item.attached)}")
            if item.status == "returned":
                lines.append(f"{self._who(item.reviewer)} sent it back: {item.outcome}")
            elif item.approved:
                lines.append(f"{self._who(item.reviewer)} has approved it. It is ready to deliver to "
                             f"{self._who(item.given_by)}, with deliver_work. Files: {', '.join(item.files) or 'none'}")
            lines += [f"- {p.id} \"{p.title}\", {self._who(p.owner)}: {p.status}" + (f", files: {', '.join(p.files)}" if p.files else "")
                      for p in self.log.pieces(item)]
            if item.nudges:
                lines.append("This has been sitting here a while. Finish it, pass it on, or say what is blocking it.")
            parts.append("\n".join(lines))
        return "\n\n".join(parts)

    # Checking

    def _unseen(self: Desk, item: Item, message: str) -> list[str]:
        """Files this agent made for this job that nobody else has approved. Small models forget to attach them."""
        job = self.log.root(item).id
        mine = [p for p in list(self.log.papers.values())
                if p.authors[-1:] == [self.agent.id] and job in p.jobs and not set(p.signed_by) - set(p.authors)]
        # With several jobs on the desk there is no telling which one a file is for, unless the message mentions one.
        return list(dict.fromkeys(p.name for p in mine if p.jobs == [job] or PROMISES_A_FILE.search(message)))[-5:]

    def _vet(self: Desk, people: list[Person], body: str, files: list[str], original: Email | None = None) -> None:
        """An ordinary email is no way around having your figures checked."""
        readers = {p.id for p in people if not self.company.is_agent(p)}
        if self._alone or not readers:
            return
        numbers = set().union(*(self._numbers(*self._content(name)) for name in files))
        said = [original.body] if original else []
        for item in self.log.requests():
            if item.given_by in readers:
                said += [item.detail, item.message if item.approved else ""]
                for name in item.files if item.approved else []:
                    with contextlib.suppress(ToolError, OfficeError, ValueError):
                        numbers |= self._numbers(*self._content(name))
        loose = [f for f in documents.unsupported_figures(body, said, numbers) if re.search(r"[$%,.]|\d{4}", f)]
        if loose:
            raise ToolError(f"nobody has checked these figures, so they cannot go to a person yet: {', '.join(loose[:10])}. "
                            "Have a colleague check them with submit_work, then use deliver_work.")

    def _unchecked(self: Desk, item: Item, message: str, papers: list[tuple[str, bytes]]) -> list[str]:
        """Figures in a message that nobody else has seen, in the files or in a message they approved."""
        numbers = set().union(*(self._numbers(name, content) for name, content in papers))
        if item.approved:
            numbers |= self._prose_numbers([item.message])
        return documents.unsupported_figures(message, [], numbers)

    def _numbers(self: Desk, name: str, content: bytes) -> set[float]:
        found: set[float] = set()
        extension = name.lower().rpartition(".")[2]
        if extension == "xlsx":
            for rows in documents.read_workbook(content).values():
                found |= {abs(float(v)) for row in rows for v, _ in row if isinstance(v, int | float) and not isinstance(v, bool)}
                found |= self._prose_numbers(str(v) for row in rows for v, _ in row if isinstance(v, str))
        elif extension == "csv":
            table = tables.load(content, name)
            found = {abs(float(v)) for row in table.rows for v in row if isinstance(v, int | float)} | {float(len(table.rows))}
        else:
            found = self._prose_numbers(text for _, text in records.pages(content, name))
        return {n for n in found if math.isfinite(n)}

    @staticmethod
    def _prose_numbers(texts) -> set[float]:
        return {float(n.replace(",", "")) for text in texts for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}

    def concerns(self: Desk, name: str, content: bytes) -> list[str]:
        """What a careful reader would circle in red. Shown to the author and to whoever checks the file."""
        found = []
        paper = self.log.paper(content)
        sources = paper.sources if paper else []
        if name.lower().endswith(".docx"):
            text = documents.document_text(content).partition("\n# Sources\n")[0]
            if left := documents.PLACEHOLDER.search(text):
                found.append(f"there is still a placeholder in it: {left[0]}")
            if documents.figures(text) and not sources:
                found.append("it contains figures but lists no sources")
            elif sources:
                numbers: set[float] = set()
                for source in sources:
                    numbers |= self._numbers(source, self._content(source)[1])
                if loose := documents.unsupported_figures(text, [], numbers):
                    found.append(f"these figures are not in any listed source: {', '.join(loose[:12])}")
        elif name.lower().endswith(".xlsx"):
            for title, rows in documents.read_workbook(content).items():
                for number, row in enumerate(rows, start=1):
                    label = next((v for v, _ in row if v is not None), None)
                    typed = any(isinstance(v, int | float) and not isinstance(v, bool) and not f for v, f in row)
                    if isinstance(label, str) and re.match(r"(grand |sub)?total\b|.*\btotals?:?$", label.strip(), re.I) and typed:
                        found.append(f"{title} row {number} ({label}) has a typed-in total instead of a formula")
                found += [f"{title} column {column}: row{'s' if len(odd) > 1 else ''} {', '.join(map(str, odd[:5]))} "
                          "do not follow the formula the rest of the column uses" for column, odd in documents.odd_ones_out(rows)]
        return found[:8]
