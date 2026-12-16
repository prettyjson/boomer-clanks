"""Plays a day from a script. No AI, no API key: it exists to demo and test the plumbing."""

from __future__ import annotations

import threading
from datetime import datetime, time
from pathlib import Path

import yaml

from ..config import Agent
from ..desk import Desk, ToolError
from ..office.base import thread_key


class ScriptedBrain:
    def __init__(self, path: Path) -> None:
        script = yaml.safe_load(path.read_text())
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
                args = dict(args)
                if "reply_to" in args:
                    subject = thread_key(args.pop("reply_to"))
                    author = desk.company.find(args.pop("from")).email
                    found = [m for m in desk.office.search_mail(desk.agent.email, "", 1000)
                             if m.thread == subject and m.sender == author]
                    if not found:
                        raise ToolError(f"script error: {desk.agent.id} has no email called {subject!r}")
                    args["message_id"] = found[0].id
                for key in ("start", "at"):
                    if key in args:
                        args[key] = datetime.combine(desk.now().date(), time.fromisoformat(args[key]))
                desk.use(tool, args)

    def speak(self, desk, event, thread) -> str:
        lines = self.meetings.get(event.subject, {}).get("lines", {})
        return lines.get(desk.agent.id, "Nothing to add from my side.")

    def minutes(self, desk, event, thread) -> str:
        return self.meetings.get(event.subject, {}).get("minutes", "No decisions were recorded.")
