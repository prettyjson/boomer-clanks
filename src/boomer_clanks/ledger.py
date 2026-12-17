"""Everything that happened, in order. Feeds the scoreboard and the viewer."""

from __future__ import annotations

import json
import threading
from collections import Counter
from datetime import datetime
from pathlib import Path


class Ledger:
    def __init__(self, path: Path | None = None, echo=None, resume: bool = False) -> None:
        self.entries: list[dict] = []
        self._path = path
        self._echo = echo
        self._lock = threading.Lock()
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            if resume and path.exists():
                self.entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def record(self, at: datetime, kind: str, who: str, **details) -> None:
        entry = {"at": at.isoformat(), "kind": kind, "who": who, **details}
        with self._lock:
            self.entries.append(entry)
            if self._path:
                with self._path.open("a", encoding="utf-8") as file:
                    file.write(json.dumps(entry) + "\n")
        if self._echo:
            self._echo(entry)

    def scoreboard(self) -> dict[str, int | float]:
        with self._lock:
            entries = list(self.entries)
        kinds = Counter(e["kind"] for e in entries)
        meetings = [e for e in entries if e["kind"] == "meeting"]
        files = [e["name"] for e in entries if e["kind"] == "file"]
        return {
            "emails": kinds["email"],
            "emails_to_multiple_people": sum(len(e["to"]) + len(e["cc"]) > 1 for e in entries if e["kind"] == "email"),
            "meetings": len(meetings),
            "meeting_hours": round(sum(e["minutes"] * len(e["attendees"]) for e in meetings) / 60, 1),
            "spreadsheets": sum(f.endswith(".xlsx") for f in files),
            "word_documents": sum(f.endswith(".docx") for f in files),
            "files_named_final": sum("FINAL" in f for f in files),
            "requests": kinds["request"],
            "delivered": kinds["deliver"],
            "checked": kinds["review"],
            "sent_back": sum(e["kind"] == "review" and not e["approved"] for e in entries),
            "shifts": kinds["shift"],
            "pause_hours": round(sum(e.get("paused", 0) for e in entries) / 3600, 1),
        }
