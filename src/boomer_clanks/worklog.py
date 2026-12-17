"""Work requests: who asked for what, who has it now, and who has checked it.

An agent can forget. This cannot. Every request from a person gets a number, and it stays open until that person
has an answer. Files are remembered by their content, so a signature stops counting the moment a file changes.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

TAG = re.compile(r"\[(WR-\d{3,}(?:-[A-Z]+)?)\]")
FILE_NAME = "Work Request Log.xlsx"


@dataclass
class Item:
    """A request from a person (WR-001), or one piece of it (WR-001-B)."""

    id: str
    title: str
    given_by: str
    owner: str
    opened: datetime
    touched: datetime
    detail: str = ""
    parent: str | None = None
    due: datetime | None = None
    status: str = "open"
    """open, in review, returned, waiting (on the person who asked), done, stuck or closed."""
    reviewer: str | None = None
    files: list[str] = field(default_factory=list)
    attached: list[str] = field(default_factory=list)
    """Files that came with the request."""
    message_id: str = ""
    fingerprint: str = ""
    message: str = ""
    """What was said when it was last sent for checking."""
    outcome: str = ""
    returns: int = 0
    nudges: int = 0
    answered: bool = False
    approved: bool = False
    """A request whose answer a second agent has checked, and which has not changed since."""

    @property
    def is_request(self) -> bool:
        return self.parent is None

    @property
    def live(self) -> bool:
        return self.status in ("open", "in review", "returned")


@dataclass
class Paper:
    """What is known about one exact version of a file."""

    name: str
    authors: list[str]
    sources: list[str] = field(default_factory=list)
    opened_by: list[str] = field(default_factory=list)
    signed_by: list[str] = field(default_factory=list)
    jobs: list[str] = field(default_factory=list)
    """The requests its author had open at the time. Usually one, and then that is what it is for."""


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


class WorkLog:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.items: dict[str, Item] = {}
        self.papers: dict[str, Paper] = {}
        self.changed = False
        self._pages: dict[tuple[str, str], set[int]] = {}
        self.lock = threading.RLock()
        if path and path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            self.papers = {k: Paper(**p) for k, p in data["papers"].items()}
            for raw in data["items"]:
                for key in ("opened", "touched", "due"):
                    raw[key] = datetime.fromisoformat(raw[key]) if raw[key] else None
                self.items[raw["id"]] = Item(**raw)

    def save(self) -> None:
        if self.path:
            with self.lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                scratch = self.path.with_suffix(".tmp")
                scratch.write_text(json.dumps(
                    {"items": [asdict(i) for i in self.items.values()], "papers": {k: asdict(p) for k, p in self.papers.items()}},
                    default=lambda d: d.isoformat(), indent=1), encoding="utf-8")
                scratch.replace(self.path)

    # Looking things up

    def get(self, item_id: str) -> Item | None:
        return self.items.get(item_id.strip().strip("[]").upper())

    def tagged(self, subject: str) -> Item | None:
        found = TAG.search(subject)
        return self.items.get(found[1]) if found else None

    def root(self, item: Item) -> Item:
        while item.parent:
            item = self.items[item.parent]
        return item

    def pieces(self, item: Item) -> list[Item]:
        return [i for i in self.items.values() if i.parent == item.id]

    def court(self, item: Item) -> str | None:
        """Whose move it is. None when the answer is nobody here."""
        if not item.live or not self.root(item).live and not item.is_request:
            return None
        if item.status == "in review":
            return item.reviewer
        return None if any(p.live for p in self.pieces(item)) else item.owner

    def requests(self) -> list[Item]:
        return [i for i in self.items.values() if i.is_request]

    def active(self) -> list[Item]:
        return [i for i in self.requests() if i.live]

    def concerning(self, agent_id: str) -> list[Item]:
        """Live work this agent owns, reviews or is waiting for."""
        with self.lock:
            return [i for i in self.items.values() if i.live and self.root(i).live
                    and agent_id in (i.owner, i.reviewer if i.status == "in review" else None, i.given_by)]

    def overdue_moves(self, agent_id: str, now: datetime, minutes: int) -> list[Item]:
        """Items that have sat in this agent's court too long."""
        with self.lock:
            return [i for i in self.items.values()
                    if self.court(i) == agent_id and (now - i.touched).total_seconds() >= minutes * 60]

    # Changing things

    def _touch(self, item: Item, now: datetime) -> None:
        self.changed = True
        while True:
            item.touched, item.nudges = now, 0
            if not item.parent:
                return
            item = self.items[item.parent]

    def open(self, requester: str, owner: str, title: str, detail: str, message_id: str, now: datetime) -> tuple[Item, bool]:
        """The same email sent to four people is still one request."""
        fingerprint = digest(f"{requester}\0{title}\0{detail.strip()}\0{now.date()}".encode())
        with self.lock:
            for item in self.requests():
                if item.fingerprint == fingerprint:
                    return item, False
            item = Item(f"WR-{len(self.requests()) + 1:03}", title, requester, owner, now, now, detail,
                        message_id=message_id, fingerprint=fingerprint)
            self.items[item.id] = item
            self.changed = True
            return item, True

    def replied(self, item: Item, text: str, now: datetime) -> bool:
        """The person wrote back. True when that reopened something."""
        with self.lock:
            request = self.root(item)
            request.detail += f"\n\n{text}"
            reopened = not request.live
            if reopened:
                request.status, request.approved = "open", False
            for item in self.items.values():
                if self.root(item) is request:
                    item.nudges = 0
            self._touch(request, now)
            return reopened

    def assign(self, parent: Item, given_by: str, owner: str, title: str, detail: str, due: datetime | None, now: datetime) -> Item:
        with self.lock:
            request = self.root(parent)
            number = sum(self.root(i) is request for i in self.items.values())
            letters = ""
            while number:
                number, remainder = divmod(number - 1, 26)
                letters = chr(65 + remainder) + letters
            item = Item(f"{request.id}-{letters}", title, given_by, owner, now, now, detail, parent=parent.id, due=due)
            self.items[item.id] = item
            parent.approved = False
            self._touch(item, now)
            return item

    def submit(self, item: Item, reviewer: str, files: list[str], message: str, now: datetime) -> None:
        with self.lock:
            item.status, item.reviewer, item.files, item.approved = "in review", reviewer, list(files), False
            item.message = message
            self._touch(item, now)

    def review(self, item: Item, approve: bool, notes: str, now: datetime) -> None:
        with self.lock:
            item.outcome, item.approved = notes, approve
            if approve:
                item.status = "open" if item.is_request else "done"
            else:
                item.status = "returned"
                item.returns += 1
            self._touch(item, now)

    def finish(self, item: Item, status: str, now: datetime, outcome: str = "") -> None:
        with self.lock:
            item.status, item.outcome = status, outcome or item.outcome
            self._touch(item, now)

    def nudge(self, items: Iterable[Item], now: datetime) -> None:
        with self.lock:
            for item in items:
                item.touched = now
                item.nudges += 1
                self.changed = True

    # Papers

    def wrote(self, content: bytes, name: str, author: str, sources: list[str], before: bytes | None = None) -> None:
        """Editing somebody's file makes you one of its authors, so you can no longer be the one who checks it."""
        with self.lock:
            earlier = self.papers.get(digest(before)) if before else None
            authors = [*(earlier.authors if earlier else []), author]
            self.papers[digest(content)] = Paper(name, list(dict.fromkeys(authors)),
                                                 list(dict.fromkeys([*(earlier.sources if earlier else []), *sources])),
                                                 jobs=sorted({self.root(i).id for i in self.concerning(author)}))
            self.changed = True

    def paper(self, content: bytes) -> Paper | None:
        return self.papers.get(digest(content))

    def opened(self, content: bytes, agent_id: str, page: int = 1, pages: int = 1) -> None:
        """Skipping to the last page does not count as reading it."""
        with self.lock:
            read = self._pages.setdefault((digest(content), agent_id), set())
            read.add(page)
            if len(read) == pages and (paper := self.paper(content)) and agent_id not in paper.opened_by:
                paper.opened_by.append(agent_id)

    def sign(self, content: bytes, name: str, agent_id: str) -> None:
        with self.lock:
            paper = self.papers.setdefault(digest(content), Paper(name, []))
            if agent_id not in paper.signed_by:
                paper.signed_by.append(agent_id)

    def signed_off(self, content: bytes) -> bool:
        paper = self.paper(content)
        return bool(paper and set(paper.signed_by) - set(paper.authors))

    def table(self, name_of) -> list[list]:
        """The log as rows, for the spreadsheet everybody can open."""
        with self.lock:
            rows: list[list] = [["Number", "What", "Asked by", "Who has it", "Status", "Opened", "Due", "Files"]]
            for i in sorted(self.items.values(), key=lambda i: (self.root(i).id, len(i.id), i.id)):
                holder = self.court(i)
                rows.append([i.id, i.title if not i.title.startswith("=") else "'" + i.title, name_of(i.given_by),
                             name_of(holder) if holder else "", i.status, f"{i.opened:%Y-%m-%d %H:%M}",
                             f"{i.due:%Y-%m-%d %H:%M}" if i.due else None, ", ".join(i.files) or None])
            return rows
