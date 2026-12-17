"""Plays a day from a script. No AI, no API key: it exists to demo and test the plumbing.

`{{Workbook.xlsx!Sheet!B2|pct}}` in a script is replaced by what is really in that cell, so a scripted agent can only
quote figures the production tools calculated.
"""

from __future__ import annotations

import re
import threading
from datetime import date, datetime, time
from pathlib import Path

import yaml
from openpyxl.utils import coordinate_to_tuple

from .. import documents
from ..config import Agent
from ..desk import Desk
from ..forms import ToolError
from ..office.base import thread_key

CELL = re.compile(r"\{\{([^!{}]+)!([^!{}]+)!([A-Z]+\d+)(?:\|(\w+))?\}\}")
SHOWN = {"pct": "{:.1%}", "n": "{:,.0f}", "usd": "${:,.2f}", None: "{}"}


class ScriptedBrain:
    def __init__(self, path: Path) -> None:
        script = yaml.safe_load(path.read_text(encoding="utf-8"))
        self.date: date | None = script.get("date")
        self.mail_from_humans: list[dict] = script["humans"]
        self.beats: list[dict] = script["beats"]
        self.meetings: dict[str, dict] = script["meetings"]
        self._lock = threading.Lock()
        self._done: set[int] = set()

    def _due(self, agent: Agent, now: datetime) -> list[tuple[int, dict]]:
        return [(i, b) for i, b in enumerate(self.beats)
                if i not in self._done and b["who"] == agent.id and time.fromisoformat(b["at"]) <= now.time()]

    def wants_shift(self, agent, now) -> bool:
        return bool(self._due(agent, now))

    def work(self, desk: Desk, unread, reminders, today) -> None:
        for index, beat in self._due(desk.agent, desk.now()):
            with self._lock:
                self._done.add(index)
            for step in beat["do"]:
                (tool, args), = step.items()
                args = self._fill_in(args, desk)
                expected = args.pop("expect", "")
                if edit := args.pop("edit", None):
                    if edit[0] not in args["content"]:
                        raise ToolError(f"script error: nothing to edit: {edit[0]!r}")
                    args["content"] = args["content"].replace(*edit)
                if "reply_to" in args:
                    subject = thread_key(args.pop("reply_to"))
                    author = desk.company.find(args.pop("from")).email
                    found = [m for m in desk.office.search_mail(desk.agent.email, "", 1000)
                             if m.thread == subject and m.sender == author]
                    if not found:
                        raise ToolError(f"script error: {desk.agent.id} has no email called {subject!r}")
                    args["message_id"] = found[0].id
                for key in ("start", "at", "due"):
                    if key in args:
                        args[key] = datetime.combine(desk.now().date(), time.fromisoformat(args[key]))
                result = desk.use(tool, args)
                if expected not in result:
                    raise ToolError(f"script error: {desk.agent.id} expected {expected!r} from {tool}, and got: {result[:300]}")

    def _fill_in(self, value, desk: Desk):
        if isinstance(value, dict):
            return {k: self._fill_in(v, desk) for k, v in value.items()}
        if isinstance(value, list):
            return [self._fill_in(v, desk) for v in value]
        if not isinstance(value, str):
            return value

        def look_up(match: re.Match) -> str:
            rows = documents.read_workbook(desk.office.read_file(match[1]))[match[2]]
            row, column = coordinate_to_tuple(match[3])
            return SHOWN[match[4]].format(rows[row - 1][column - 1][0])

        return CELL.sub(look_up, value)

    def speak(self, desk, event, thread) -> str:
        lines = self.meetings.get(event.subject, {}).get("lines", {})
        return lines.get(desk.agent.id, "Nothing to add from my side.")

    def minutes(self, desk, event, thread) -> str:
        return self.meetings.get(event.subject, {}).get("minutes", "No decisions were recorded.")
