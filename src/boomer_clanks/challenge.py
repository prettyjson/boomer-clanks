"""The challenge: pack up a finished job as a pull request, and look over one that somebody else packed.

An entry is a folder of finished files, a record of how they got made, and a page that tells the story. The record
comes from a stranger, so nothing here trusts it: a damaged or invented one has to end in a sentence, not a traceback.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

from . import __version__, documents
from .config import Company
from .ledger import Ledger
from .viewer import build_viewer
from .worklog import WorkLog, digest

ENTRIES = Path("challenge/entries")
RECORD, STORY = "entry.json", "README.md"
FINISHED = (".xlsx", ".docx")
LOGIN = re.compile(r"[a-z\d][a-z\d_-]{0,38}", re.I)
BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
MAX_ENTRY = 10 * 1024 * 1024
MAX_UNPACKED = 100 * 1024 * 1024


# Packing


def wallet(text: str) -> str | None:
    """A Solana address, or None for somebody who would rather not. Never repeats what it was given: it may be a secret."""
    text = text.strip()
    if text.lower() == "none":
        return None
    number = 0
    for letter in text:
        if letter not in BASE58:
            raise ValueError("that is not a Solana address. Copy it again from your wallet, or use --sol none")
        number = number * 58 + BASE58.index(letter)
    size = len(text) - len(text.lstrip("1")) + (number.bit_length() + 7) // 8
    if size == 64:
        raise ValueError("THAT IS A PRIVATE KEY, not an address. Never give it to anybody. Nothing was saved, but it is in your "
                         "terminal's history, so move what is in that wallet to a new one")
    if size != 32:
        raise ValueError("that is not a whole Solana address. Copy it again from your wallet, or use --sol none")
    return text


def enter(company: Company, office: Path, github: str, sol: str, request: str | None = None, everything: bool = False,
          entries: Path = ENTRIES) -> Path:
    """Puts everything an entry needs in its own folder. Nothing leaves this computer until it is pushed."""
    sol = wallet(sol)
    if not LOGIN.fullmatch(github):
        raise ValueError(f"{github!r} is not a GitHub username")
    if not entries.is_dir():
        raise ValueError(f"there is no {entries} folder here. Run this from the top of your copy of boomer-clanks")
    records = office / "records"
    if not (records / "worklog.json").exists():
        raise ValueError(f"nobody has worked in {office} yet. Give them a job first, with `boomer inbox`")
    log = WorkLog(records / "worklog.json")
    ledger = Ledger(records / "ledger.jsonl", resume=True)
    delivered = {e["item"]: e for e in ledger.entries if e["kind"] == "deliver"}
    if not delivered:
        raise ValueError("no job has been delivered yet. Run `boomer ask`, without a question, to carry on")
    request = request.upper() if request else list(delivered)[-1]
    if request not in delivered:
        raise ValueError(f"{request} has not been delivered. These have: {', '.join(delivered)}")
    if (others := [i.id for i in log.requests() if i.id != request]) and not everything:
        raise ValueError(f"an entry shows everything that happened in the office, and this one has also worked on {', '.join(others)}. "
                         "If anyone may read that too, add --everything. Otherwise do the job again in an office of its own, "
                         "with --output my-challenge, and pack it with --office my-challenge")
    punched = records / "timecards.jsonl"
    cards = [json.loads(line) for line in punched.read_text(encoding="utf-8").splitlines()] if punched.exists() else []
    files = {name: (office / "S-Drive" / name).read_bytes() for name in delivered[request]["files"]}
    entry = {
        "github": github, "sol": sol, "packed": datetime.now(UTC).isoformat(timespec="seconds"), "version": __version__,
        "office": _staff(company), "request": request,
        "items": [asdict(i) for i in log.items.values()],
        "papers": {key: asdict(paper) for content in files.values() if (paper := log.papers.get(key := digest(content)))},
        "events": ledger.entries, "timecards": cards,
    }
    record = json.dumps(entry, indent=1, default=lambda d: d.isoformat())
    # An error message can quote a path, and a path has somebody's name in it.
    record = record.replace(json.dumps(str(Path.home()))[1:-1], "~")

    folder = entries / github.lower()
    folder.mkdir(exist_ok=True)
    for old in folder.iterdir():
        if old.name in (RECORD, STORY) or old.suffix in FINISHED:
            old.unlink()
    for name, content in files.items():
        (folder / name).write_bytes(content)
    (folder / RECORD).write_text(record + "\n", encoding="utf-8")
    (folder / STORY).write_text(story(json.loads(record)), encoding="utf-8")
    return folder


def _staff(company: Company) -> dict:
    """Enough of the org chart to play the day back. Personas stay home, and so do real email addresses."""
    people = {"id", "name", "title"}
    staff = company.model_dump(mode="json", include={
        "name": True, "motto": True, "timezone": True, "opens": True, "closes": True,
        "humans": {"__all__": people | {"owner"}}, "agents": {"__all__": people | {"reports_to", "font"}}})
    for person in staff["humans"] + staff["agents"]:
        person["email"] = f"{person['id']}@office.example"
    return staff


# Checking


def check(folder: Path) -> tuple[list[str], dict | None]:
    """What is wrong with an entry, and the entry itself if it can be read. No problems means it hangs together.

    It does not mean it is true. Somebody determined could type a record by hand, so a person has the last word.
    """
    if not folder.is_dir():
        return [f"there is no folder called {folder}"], None
    problems, files = [], {}
    for path in sorted(folder.iterdir()):
        if path.is_symlink() or not path.is_file():
            problems.append(f"{path.name} is not an ordinary file")
        elif path.suffix in FINISHED:
            files[path.name] = path.read_bytes()
        elif path.name not in (RECORD, STORY):
            problems.append(f"{path.name} does not belong in an entry. Put pictures in the pull request's description")
    if sum(map(len, files.values())) > MAX_ENTRY:
        return [*problems, f"the files come to more than {MAX_ENTRY // 1024 ** 2} MB"], None
    for name, content in files.items():
        if trouble := unsafe(name, content):
            problems.append(f"{name} {trouble}")
    if not (folder / RECORD).is_file():
        return [*problems, f"there is no {RECORD}. Make one with `boomer challenge enter`"], None
    try:
        entry = json.loads((folder / RECORD).read_text(encoding="utf-8"))
        problems += _inconsistencies(folder, entry, files)
        story(entry), replay(entry, {})
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError) as error:
        return [*problems, f"{RECORD} is damaged ({type(error).__name__}). Make it again with `boomer challenge enter`"], None
    return problems, entry


def _inconsistencies(folder: Path, entry: dict, files: dict[str, bytes]) -> list[str]:
    problems = []
    if entry["github"].lower() != folder.name.lower():
        problems.append(f"the folder is called {folder.name}, but the entry is from {entry['github']}")
    if entry["sol"] is not None:
        try:
            wallet(entry["sol"])
        except ValueError as error:
            problems.append(str(error))
    for moment in entry["events"] + entry["timecards"]:
        datetime.fromisoformat(moment["at"])
    request = _request(entry)
    handed_over = [e for e in entry["events"] if e["kind"] == "deliver" and e["item"] == request["id"]]
    if request["status"] != "closed" or not handed_over:
        problems.append(f"{request['id']} was never delivered")
    elif not handed_over[-1]["files"]:
        problems.append(f"{request['id']} was answered without a file. Ask for a spreadsheet or a document")
    elif set(handed_over[-1]["files"]) != set(files):
        problems.append(f"the files here are not the ones that were delivered: {', '.join(handed_over[-1]['files'])}")

    agents = {a["id"] for a in entry["office"]["agents"]}
    busy = {card["agent"] for card in entry["timecards"] if card["model"] and card["output"] > 0}
    if not busy:
        problems.append("there are no timecards, so no AI model did this. The scripted demo does not count")
    for name, content in files.items():
        paper = entry["papers"].get(digest(content))
        if not paper or not paper["authors"]:
            problems.append(f"nobody in the office wrote this version of {name}")
            continue
        if not set(paper["signed_by"]) - set(paper["authors"]):
            problems.append(f"no second agent approved {name}")
        hands = set(paper["authors"]) | set(paper["signed_by"])
        if strangers := hands - agents:
            problems.append(f"{', '.join(sorted(strangers))} worked on {name}, but does not work here")
        elif busy and (idle := hands - busy):
            problems.append(f"{', '.join(sorted(idle))} worked on {name} without a timecard")

    mine = _fingerprints(entry)
    for path in sorted(folder.parent.glob(f"*/{RECORD}")):
        if path.parent.resolve() == folder.resolve():
            continue
        other = json.loads(path.read_text(encoding="utf-8"))
        if mine & _fingerprints(other):
            problems.append(f"this is the same work as {path.parent.name}'s entry")
        if entry["sol"] and entry["sol"] == other["sol"]:
            problems.append(f"this has the same SOL address as {path.parent.name}'s entry. It's one entry each")
    return problems


def _request(entry: dict) -> dict:
    return next((i for i in entry["items"] if i["id"] == entry["request"] and not i["parent"]), None) or _missing("request")


def _missing(what: str):
    raise ValueError(f"no {what}")


def _fingerprints(entry: dict) -> set:
    """Two offices never write the same bytes or get the same answer at the same second."""
    return set(entry["papers"]) | {(c["at"], c["agent"], c["input"], c["output"]) for c in entry["timecards"]}


def unsafe(name: str, content: bytes) -> str | None:
    """People will open these files on their own computers, so they may only hold what an agent could have put there."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as package:
            if sum(part.file_size for part in package.infolist()) > MAX_UNPACKED:
                return "is far bigger than it looks"
            for part in package.namelist():
                if re.search(r"vba|macro|activex|embeddings|externallink|\.bin$", part, re.I):
                    return f"has something hidden in it ({part})"
                if part.endswith(".rels") and re.search(rb"TargetMode\s*=\s*[\"']External", package.read(part)):
                    return "links to something outside itself"
                if part.startswith("word/") and re.search(rb"instrText|fldSimple", package.read(part)):
                    return "has a field code in it"
        if name.endswith(".docx"):
            documents.document_text(content)
        else:
            for rows in documents.read_workbook(content).values():
                for row in rows:
                    for _, formula in row:
                        documents.check_cell(formula)
    except Exception as error:  # Whatever a stranger's file does to the libraries, the answer is the same.
        return f"does not open properly ({error})"
    return None


# Showing


def replay(entry: dict, files: dict[str, bytes]) -> str:
    """The day, played back by our own page. Never open one that came with a pull request."""
    ledger = Ledger()
    ledger.entries = entry["events"]
    return build_viewer(Company.model_validate(entry["office"]), files, ledger,
                        SimpleNamespace(spent=sum(c["cost"] for c in entry["timecards"])),
                        f"@{entry['github']}'s office, agents by {_models(entry)}.")


def _models(entry: dict) -> str:
    return ", ".join(f"{model} ({provider})" for (model, provider), _ in
                     Counter((c["model"], c["provider"]) for c in entry["timecards"]).most_common()) or "nobody"


def _plain(text: str) -> str:
    """Somebody else's words, kept from turning into Markdown."""
    return re.sub(r"([\\`*_{}\[\]<>|#~@!$])", r"\\\1", " ".join(str(text).split()))


def _quoted(text: str) -> str:
    return "\n".join(f"> {_plain(line)}".rstrip() for line in str(text).strip().splitlines())


def _length(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 1:
        return "under a minute"
    hours, minutes = divmod(minutes, 60)
    return " ".join(f"{n} {unit}{'s' * (n != 1)}" for n, unit in ((hours, "hour"), (minutes, "minute")) if n)


def story(entry: dict) -> str:
    """The entry as a page, written from the record."""
    request, cards = _request(entry), entry["timecards"]
    names = {p["id"]: p["name"] for p in entry["office"]["humans"] + entry["office"]["agents"]}
    events = [e for e in entry["events"] if str(e.get("item", "")).split("-")[:2] == request["id"].split("-")]
    ledger = Ledger()
    ledger.entries = entry["events"]
    score = ledger.scoreboard()

    def who(person: str) -> str:
        return _plain(names.get(person, person))

    told = {
        "request": lambda e: f"{who(e['who'])} asks for it",
        "assign": lambda e: f"{who(e['who'])} gives {who(e['to'])} a piece: {_plain(e['title'])}",
        "submit": lambda e: f"{who(e['who'])} sends {_plain(e['item'])} to {who(e['to'])} to check",
        "review": lambda e: f"{who(e['who'])} {'approves' if e['approved'] else 'sends back'} {_plain(e['item'])}: {_plain(e['notes'])}",
        "ask": lambda e: f"{who(e['who'])} has a question",
        "deliver": lambda e: f"{who(e['who'])} delivers it",
    }
    steps = [f"| {datetime.fromisoformat(e['at']):%a %H:%M} | {told[e['kind']](e)} |" for e in events if e["kind"] in told]
    answer = [e for e in events if e["kind"] == "deliver"]
    files = [f"- [{_plain(name)}]({quote(name)})" for name in (answer[-1]["files"] if answer else [])]
    waited = 0.0
    if cards:
        first, last = (datetime.fromisoformat(cards[i]["at"]) for i in (0, -1))
        waited = (last - first).total_seconds() + cards[0]["seconds"]
    cost = sum(c["cost"] for c in cards)
    numbers = [
        ("Brain", _plain(_models(entry))), ("AI calls", f"{len(cards):,}"),
        ("Agents who did something", len({c["agent"] for c in cards})),
        ("Took, in real life", _length(waited)), ("AI bill", f"${cost:.2f}" if cost else "Nothing"),
        ("SOL address", f"`{entry['sol']}`" if entry["sol"] else "None, they did it for the respect"),
        ("Emails", score["emails"]), ("Meetings", score["meetings"]), ("Times work was sent back", score["sent_back"]),
    ]
    return "\n".join([
        f"# {_plain(request['title'])}", "",
        f"An entry in [the Boomer Clanks challenge](../../../CHALLENGE.md) from [@{entry['github']}](https://github.com/{quote(entry['github'])}).", "",
        "## They were asked", "", _quoted(request["detail"]), "",
        "## They answered", "", _quoted(answer[-1]["message"]) if answer else "Nothing yet.", "", *files, "",
        "## How it got done", "", "| Office time | |", "|---|---|", *steps, "",
        "## The numbers", "", "| | |", "|---|---|", *(f"| {k} | {v} |" for k, v in numbers), ""])
