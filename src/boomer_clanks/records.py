"""The filing cabinet: everything the company has written down, read-only and searchable.

An ordinary keyword index (BM25) over the text of every document, kept in memory. No embeddings and no vector
database. Phyllis has never needed one.
"""

from __future__ import annotations

import io
import math
import re
import threading
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from lxml import etree

from . import documents, tables

CABINET = "Filing Cabinet/"
READABLE = (".docx", ".xlsx", ".csv", ".pdf", ".pptx", ".txt", ".md")
MAX_FILE = 25 * 1024 * 1024
PASSAGE = 1200
ROWS_PER_PASSAGE = 25
ROWS_INDEXED = 2_000


class Shelf(Protocol):
    """Where the files are kept. Versions change when the content does."""

    def versions(self) -> dict[str, str]: ...

    def fetch(self, name: str) -> bytes: ...


class FolderShelf:
    def __init__(self, folder: Path) -> None:
        self.folder = folder.resolve()
        if not self.folder.is_dir():
            raise FileNotFoundError(f"no folder at {folder}")

    def versions(self):
        return {str(path.relative_to(self.folder)).replace("\\", "/"): f"{path.stat().st_mtime_ns}:{path.stat().st_size}"
                for path in sorted(self.folder.rglob("*"))
                if path.is_file() and not any(part.startswith((".", "~$")) for part in path.relative_to(self.folder).parts)
                and path.resolve().is_relative_to(self.folder)}

    def fetch(self, name):
        return (self.folder / name).read_bytes()


@dataclass(frozen=True)
class Passage:
    file: str
    where: str
    text: str


def words(text: str) -> list[str]:
    return [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w
            for w in re.findall(r"[a-z0-9]+(?:\.[0-9]+)*", text.lower())]


def pages(content: bytes, name: str) -> list[tuple[str, str]]:
    """The readable text of a file as (where, text) pairs."""
    extension = name.lower().rpartition(".")[2]
    if extension == "docx":
        sections: list[tuple[str, list[str]]] = [("", [])]
        for kind, value in documents.read_document(content):
            if kind in ("title", "h1", "h2"):
                sections.append((value, []))
            elif kind == "table":
                sections[-1][1].extend(" | ".join(row) for row in value)
            else:
                sections[-1][1].append(value)
        return [(title, "\n".join(lines)) for title, lines in sections if lines or title]
    if extension == "pdf":
        from pypdf import PdfReader

        return [(f"page {n}", page.extract_text() or "") for n, page in enumerate(PdfReader(io.BytesIO(content)).pages, 1)]
    if extension == "pptx":
        with zipfile.ZipFile(io.BytesIO(content)) as deck:
            slides = sorted((int(m[1]), n) for n in deck.namelist() if (m := re.fullmatch(r"ppt/slides/slide(\d+)\.xml", n)))
            parser = etree.XMLParser(resolve_entities=False, no_network=True)
            return [(f"slide {number}", "\n".join(
                "".join(p.itertext("{*}t")) for p in etree.fromstring(deck.read(n), parser).iter("{*}p")).strip())
                for number, n in slides]
    if extension in ("txt", "md"):
        return [("", content.decode("utf-8", errors="replace"))]
    raise ValueError("that file type will not open on this computer")


def passages(content: bytes, name: str) -> list[Passage]:
    found = []
    if name.lower().endswith((".xlsx", ".csv")):
        for sheet in documents.sheet_names(content) if name.lower().endswith(".xlsx") else [None]:
            try:
                table = tables.load(content, name, sheet)
            except ValueError:
                continue
            label = f"sheet {sheet}, " if sheet else ""
            header = " | ".join(table.headers)
            for start in range(0, min(len(table.rows), ROWS_INDEXED), ROWS_PER_PASSAGE):
                rows = table.rows[start:start + ROWS_PER_PASSAGE]
                body = "\n".join(" | ".join("" if v is None else str(v) for v in row) for row in rows)
                found.append(Passage(name, f"{label}data rows {start + 1}-{start + len(rows)}", f"{header}\n{body}"))
        return found
    for where, text in pages(content, name):
        chunk = ""
        for line in [*text.splitlines(), None]:
            if line is None or len(chunk) + len(line) > PASSAGE:
                if chunk.strip() or (line is None and where):
                    found.append(Passage(name, where, chunk.strip()))
                chunk = ""
            if line is not None:
                chunk += line + "\n"
    return found


class Records:
    """Every document on the shelf. Only files that changed are read again."""

    def __init__(self, shelf: Shelf | None = None) -> None:
        self.shelf = shelf
        self.unreadable: dict[str, str] = {}
        self._versions: dict[str, str] = {}
        self._passages: dict[str, list[Passage]] = {}
        self._index: dict[str, list[tuple[int, int]]] = {}
        self._flat: list[Passage] = []
        self._lengths: list[int] = []
        self._lock = threading.RLock()
        self.refresh()

    def refresh(self) -> None:
        if not self.shelf:
            return
        latest = self.shelf.versions()
        with self._lock:
            if latest == self._versions:
                return
            for name in self._versions.keys() - latest.keys():
                self._passages.pop(name, None)
                self.unreadable.pop(name, None)
            for name, version in latest.items():
                if self._versions.get(name) == version:
                    continue
                self._passages.pop(name, None)
                self.unreadable.pop(name, None)
                if not name.lower().endswith(READABLE):
                    self.unreadable[name] = "not a kind of file the agents can open"
                    continue
                try:
                    content = self.shelf.fetch(name)
                    if len(content) > MAX_FILE:
                        raise ValueError("too large")
                    self._passages[name] = passages(content, name)
                    if not any(p.text for p in self._passages[name]):
                        self.unreadable[name] = "no text in it, possibly a scan"
                except Exception as error:  # One damaged file must not close the cabinet.
                    self.unreadable[name] = str(error) or type(error).__name__
            self._versions = latest
            self._build()

    def _build(self) -> None:
        self._flat = [p for name in sorted(self._passages) for p in self._passages[name]]
        index: dict[str, list[tuple[int, int]]] = defaultdict(list)
        self._lengths = []
        for number, passage in enumerate(self._flat):
            # The file name and heading count double: they say what the passage is about.
            title = words(f"{passage.file.rpartition('.')[0]} {passage.where}")
            counts = Counter([*words(passage.text), *title, *title])
            self._lengths.append(sum(counts.values()))
            for word, count in counts.items():
                index[word].append((number, count))
        self._index = dict(index)

    def names(self) -> list[str]:
        with self._lock:
            return [CABINET + n for n in sorted(self._versions) if n not in self.unreadable]

    def holds(self, name: str) -> bool:
        with self._lock:
            return name.removeprefix(CABINET) in self._versions and name.startswith(CABINET)

    def read(self, name: str) -> bytes:
        short = name.removeprefix(CABINET)
        if not self.holds(name):
            raise ValueError(f"no file called {name!r} in the filing cabinet")
        return self.shelf.fetch(short)

    def search(self, query: str, limit: int = 6) -> list[Passage]:
        with self._lock:
            total = len(self._flat)
            if not total:
                return []
            average = sum(self._lengths) / total
            scores: dict[int, float] = defaultdict(float)
            for word in set(words(query)):
                hits = self._index.get(word, [])
                weight = math.log(1 + (total - len(hits) + 0.5) / (len(hits) + 0.5))
                for number, count in hits:
                    scores[number] += weight * count * 2.2 / (count + 1.2 * (0.25 + 0.75 * self._lengths[number] / average))
            best = sorted(scores, key=lambda n: (-scores[n], n))
            # At most two passages from one file, so one long document cannot crowd out the rest.
            chosen, per_file = [], Counter()
            for number in best:
                passage = self._flat[number]
                if per_file[passage.file] < 2:
                    per_file[passage.file] += 1
                    chosen.append(passage)
                    if len(chosen) == limit:
                        break
            return chosen
