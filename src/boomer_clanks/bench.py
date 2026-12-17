"""Does it scale, and what would it cost?

Runs the production code (Workday, Desk, ClaudeBrain, GraphOffice) with two things swapped out:
Claude is a stand-in that follows a fixed playbook, and Microsoft Graph is FakeGraph, which enforces
Microsoft's published Outlook limits. So the plumbing results are measured, and the dollar figures are
modelled: real prompts, real tool calls, token counts estimated from their length, list prices.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from .brains import ClaudeBrain
from .config import Agent, Company, Human, Limits, Pace, load_company
from .costs import PRICES, Meter
from .ledger import Ledger
from .office.fake_graph import FakeGraph
from .office.graph import GraphClient, GraphOffice
from .pace import SimulatedClock
from .viewer import build_viewer
from .workday import Workday

try:
    import resource
except ImportError:  # Windows keeps no count.
    resource = None

CHARS_PER_TOKEN = 3.5
THINKING_TOKENS = 400  # Assumed per call.
SECONDS_PER_CALL = 10  # Assumed, for working out how long a tick would take live.
SEAT_USD = 7.0  # Microsoft 365 Business Basic per user per month, US list price since July 2026.
WORKDAYS = 21
SPAN = 7
HAIKU_TIER = 100_000  # Haiku 5.5 has a higher price past this, so longer runs leave it out.
START = datetime(2026, 3, 2, 8, 0, tzinfo=ZoneInfo("America/New_York"))

LOREM = (
    "I went through the figures we have on file for our area and checked them against last quarter. Most lines are "
    "where we expected them. Two needed a second look, and I have left a note beside each so you can see what I "
    "changed and why. Let me know if you would like it cut a different way before it goes any further. "
)


def synthetic_company(size: int, flat: bool = False) -> Company:
    """An org chart where everybody has at most seven reports, or nobody has any."""
    cast = load_company("consolidated").agents
    agents = [
        Agent(id=f"a{i}", name=f"Agent{i} Smith", title=cast[i % len(cast)].title, email=f"a{i}@bench.example",
              persona=cast[i % len(cast)].persona, rituals=cast[i % len(cast)].rituals,
              reports_to=None if flat or i == 0 else f"a{(i - 1) // SPAN}")
        for i in range(size)]
    return Company(
        name="Benchmark & Sons", agents=agents, model="claude-haiku-5-5",
        humans=[Human(id="pat", name="Pat Whitfield", title="The Human", email="pat@bench.example", owner=True)],
        limits=Limits(daily_budget_usd=1e9, replies_per_thread=10**9, pieces_per_request=10**9, levels_per_request=10**9),
        pace=Pace(follow_up_minutes=0 if flat else 45))


class PlaybookClaude:
    """Answers `messages.create` like a diligent employee, from a playbook.

    Managers split a request between all their reports and book a team meeting; everyone else builds a spreadsheet
    and hands it in. Managers open and approve what comes back, and once everything is in they add it up in a workbook
    of their own and hand that in. The boss also writes it up in Word, has a colleague check it, and delivers it.
    """

    def __init__(self, company: Company, clock: SimulatedClock, flat: bool = False) -> None:
        self.company = company
        self.clock = clock
        self.flat = flat
        self.beta = SimpleNamespace(messages=self)
        self.calls_per_tick: Counter[str] = Counter()
        self.longest_prompt = 0
        self._tools_warm: str = ""
        self._tools_tokens = 0
        self._local = threading.local()
        self._lock = threading.Lock()
        self._received: dict[str, dict[str, str]] = defaultdict(dict)

    @staticmethod
    def figure(agent_id: str) -> int:
        return 100 + int(agent_id[1:]) * 7 % 900

    def create(self, *, system, tools, messages, tool_choice, **_) -> SimpleNamespace:
        me = self.company.agents_by_email[re.search(r"Email address: (\S+)", system)[1]]
        local = self._local
        fresh = len(messages) == 1
        text = _text(messages[-1]["content"])
        if fresh:
            local.cached = 0
            local.rounds = [] if tool_choice["type"] == "none" else self._plan(me, text)
            local.total = 0
        new = _tokens(text) + (_tokens(system) if fresh else local.replayed)
        with self._lock:
            tick = self.clock.now().isoformat()
            self.calls_per_tick[tick] += 1
            self._tools_tokens = self._tools_tokens or _tokens(json.dumps(tools))
            warm = self._tools_warm == tick
            self._tools_warm = tick
        read = local.cached + (self._tools_tokens if warm or not fresh else 0)
        write = new + (self._tools_tokens if fresh and not warm else 0)
        local.cached += new
        self.longest_prompt = max(self.longest_prompt, read + write)

        if tool_choice["type"] == "none":
            words = 170 if "Write its minutes" in text else 60
            content = [SimpleNamespace(type="text", text=" ".join((LOREM * 4).split()[:words]))]
            output = _tokens(content[0].text)
        else:
            step = local.rounds.pop(0) if local.rounds else None
            calls = step(text) if step else []
            content = [SimpleNamespace(type="tool_use", id=f"toolu_{i}", name=name, input=args)
                       for i, (name, args) in enumerate(calls)]
            output = sum(_tokens(json.dumps(args)) + 20 for _, args in calls) or 15
        output += THINKING_TOKENS
        local.replayed = output
        usage = SimpleNamespace(input_tokens=0, output_tokens=output, cache_read_input_tokens=read,
                                cache_creation_input_tokens=write)
        return SimpleNamespace(stop_reason="end_turn", content=content, usage=usage)

    def _plan(self, me: Agent, briefing: str) -> list:
        if self.flat:
            task = re.search(r"^\[(\S+)\] From: .*\nSubject: TASK", briefing, re.M)
            return [lambda _: [("reply_email", {"message_id": task[1], "reply_all": True,
                                                "body": f"TOTAL: {self.figure(me.id)}. {LOREM}"})]] if task else []
        plate = briefing.partition("On your plate:")[2].partition("Unread email (")[0]
        checks = re.findall(r"^(WR-\S+) .* sent this for YOU TO CHECK\. Files: (.*)\.$", plate, re.M)
        if checks:
            return self._check(me, [(item, files.split(", ")) for item, files in checks])
        mine = re.search(r"^(WR-\S+) .*YOURS TO DO(.*)", plate, re.M | re.S)
        if not mine:
            return []
        if ready := re.search(r"It is ready to deliver\b.* Files: (.*)$", mine[2], re.M):
            return self._deliver(me, mine[1], ready[1].split(", "))
        with self._lock:
            files = self._received.get(me.id)
        if files:
            return self._consolidate(me, mine[1], sorted(files.values()))
        return self._delegate(me, mine[1]) if self.company.reports(me) else self._produce(me, mine[1])

    def _delegate(self, me: Agent, item: str) -> list:
        team = [r.name for r in self.company.reports(me)]
        today = self.clock.now().date()
        return [
            lambda _: [("view_calendar", {"day": today.isoformat(), "people": team})],
            lambda _: [
                *(("assign_work", {"work_request": item, "to": name, "title": f"Quarterly number for {name}",
                                   "instructions": f"Please put together your part in Excel and send it back. {LOREM}"}) for name in team),
                ("schedule_meeting", {"subject": f"{me.id} team check-in", "attendees": team, "minutes": 30,
                                      "start": f"{today}T14:00", "agenda": "Where we are, and what is in the way."}),
                ("update_notes", {"content": f"Asked the team for their parts. Waiting on all of them.\n{LOREM}"}),
            ]]

    def _hand_in(self, me: Agent, item: str, files: list[str], total: int) -> tuple[str, dict]:
        """Upwards, or to a colleague first when there is nobody above."""
        if len(self.company.agents) == 1:
            return "deliver_work", {"work_request": item, "files": files, "message": f"TOTAL: {total}. {LOREM}"}
        reviewer = {} if me.reports_to else {"reviewer": self.company.reports(me)[0].name}
        return "submit_work", {"work_request": item, "files": files, "message": f"TOTAL: {total}. {LOREM}"} | reviewer

    def _produce(self, me: Agent, item: str) -> list:
        share, rest = divmod(self.figure(me.id), 10)
        rows = [["Line", "Note", "Amount"]] + [[f"Line {n}", LOREM[:60], share + (rest if n == 1 else 0)] for n in range(1, 11)]
        rows.append(["TOTAL", None, "=SUM(C2:C11)"])
        name = f"Part {me.id}.xlsx"
        return [
            lambda _: [("create_spreadsheet", {"filename": name, "sheets": [{"name": "Part", "rows": rows}]})],
            lambda _: [self._hand_in(me, item, [name], self.figure(me.id))]]

    def _check(self, me: Agent, items: list[tuple[str, list[str]]]) -> list:
        local = self._local

        def decide(_) -> list:
            return [("review_work", {"work_request": item, "decision": "approve", "checked": LOREM[:200]}) for item, _ in items]

        def carry_on(results: str) -> list:
            parent = re.search(r"last open piece of (\S+), so it is back with you", results)
            if not parent:
                return [("update_notes", {"content": f"Checked what came in. Waiting on the rest of the team.\n{LOREM}"})]
            with self._lock:
                files = sorted(self._received[me.id].values())
            local.rounds = self._consolidate(me, parent[1], files)
            return local.rounds.pop(0)(results)

        mine = {item: files[0] for item, files in items if files[0].startswith(("Part", "Summary")) and len(files) == 1}
        with self._lock:
            self._received[me.id].update(mine)
        return [lambda _: [("read_file", {"filename": f}) for _, files in items for f in files], decide,
                *([carry_on] if mine else [])]

    def _consolidate(self, me: Agent, item: str, files: list[str]) -> list:
        book, report, local = f"Summary {me.id}.xlsx", f"Report {me.id}.docx", self._local
        top = not me.reports_to

        def add_up(results: str) -> list:
            found = list(map(int, re.findall(r"TOTAL \|  \| (\d+)", results)))
            local.total = sum(found)
            rows = [["Part", "Note", "Amount"], *([f, LOREM[:60], n] for f, n in zip(files, found, strict=True)),
                    ["TOTAL", None, f"=SUM(C2:C{len(found) + 1})"]]
            return [("create_spreadsheet", {"filename": book, "sheets": [{"name": "Summary", "rows": rows}], "sources": files})]

        def write(_) -> list:
            return [("create_document", {"filename": report, "title": "Quarterly number", "sources": [book],
                                         "content": f"# Result\nTOTAL: {local.total}\n\n# Detail\n{LOREM * 4}"})]

        return [lambda _: [("read_file", {"filename": f}) for f in files], add_up, *([write] if top else []),
                lambda _: [self._hand_in(me, item, [book, report] if top else [book], local.total)]]

    def _deliver(self, me: Agent, item: str, files: list[str]) -> list:
        def send(results: str) -> list:
            total = re.search(r"TOTAL: (\d+)", results)[1]
            return [("deliver_work", {"work_request": item, "files": files, "message": f"TOTAL: {total}. {LOREM}"})]

        return [lambda _: [("read_file", {"filename": files[-1]})], send]


def _text(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(str(c.get("content", c.get("text", ""))) for c in content)


def _tokens(text: str) -> int:
    return round(len(text) / CHARS_PER_TOKEN)


def run(size: int, flat: bool = False, workers: int = 32, replay: Path | None = None) -> dict:
    """One full working day. Raises if a single answer went missing.

    `peak_memory_mb` is for the whole process so far, so read it from a run on its own.
    """
    company = synthetic_company(size, flat)
    clock = SimulatedClock(START)
    graph = FakeGraph(clock.now, {p.email for p in company.everyone})
    office = GraphOffice(GraphClient(lambda: "token", graph, sleep=lambda s: time.sleep(0.001)), "drive", company.tz, START)
    claude = PlaybookClaude(company, clock, flat)
    meter, ledger = Meter(company), Ledger()
    day = Workday(company, office, ClaudeBrain(company, meter, claude), ledger, clock, meter, workers)

    first = [a.email for a in company.agents] if flat else [company.agents[0].email]
    office.send("pat@bench.example", first, [], "TASK: the quarterly number", f"What is our total for the quarter? {LOREM}")
    began = time.perf_counter()
    day.run_simulated_day()
    seconds = time.perf_counter() - began

    problems = [e for e in ledger.entries if e["kind"] in ("problem", "gave_up", "freeze")]
    if problems:
        raise AssertionError(f"{len(problems)} problems, starting with {problems[0]}")
    answers = [m for m in office.unread("pat@bench.example") if m.subject.startswith("RE: TASK")]
    totals = [int(re.search(r"TOTAL: (\d+)", m.body)[1]) for m in answers]
    workers_on_it = company.agents if flat else [a for a in company.agents if not company.reports(a)]
    expected = sum(claude.figure(a.id) for a in workers_on_it)
    if sum(totals) != expected or len(answers) != (size if flat else 1):
        raise AssertionError(f"expected one total of {expected}, got {totals[:5]}")

    if replay:
        replay.write_text(build_viewer(company, graph.files, ledger, meter,
                                       f"{size} agents, simulated. Cost modelled on Claude Haiku 5.5, no AI was running."), encoding="utf-8")
    score = ledger.scoreboard()
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (2**20 if sys.platform == "darwin" else 2**10) if resource else 0
    sent = Counter(e["who"] for e in ledger.entries if e["kind"] == "email")
    return {
        "agents": size, "shape": "reply-all" if flat else "org chart", "wall_seconds": round(seconds, 1),
        "answered_at": max(m.sent for m in answers).strftime("%H:%M"),
        "emails": score["emails"], "deliveries": sum(graph.recipients.values()), "meetings": score["meetings"],
        "files": len(graph.files), "claude_calls": meter.calls, "tokens": dict(meter.tokens),
        "longest_prompt_tokens": claude.longest_prompt,
        "cost_usd": {model: round(_price(meter.tokens, model), 4) for model in PRICES if model != "claude-opus-4-8"
                     and (model != "claude-haiku-5-5" or claude.longest_prompt <= HAIKU_TIER)},
        "peak_calls_per_tick": max(claude.calls_per_tick.values()),
        "graph_requests": dict(graph.requests), "throttled_and_retried": graph.throttled,
        "peak_requests_per_mailbox_10min": graph.peak_window, "most_emails_from_one_agent": max(sent.values()),
        "busiest_tick_minutes": {w: round(_busiest_tick(ledger, company, w), 1) for w in (32, 128, 512)},
        "peak_memory_mb": round(rss),
    }


def watch(size: int, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    page = folder / f"swarm-{size}.html"
    run(size, replay=page)
    return page


def _price(tokens: Counter, model: str) -> float:
    return sum(count * getattr(PRICES[model], kind) for kind, count in tokens.items()) / 1e6


def _busiest_tick(ledger: Ledger, company: Company, workers: int) -> float:
    """How long the busiest tick would last live, with everyone taking their 20 seconds."""
    pause = company.pace.seconds_before_acting
    ticks: dict[str, list[float]] = defaultdict(list)
    for e in ledger.entries:
        if e["kind"] == "shift":
            ticks[e["at"]].append(e["seconds"] + SECONDS_PER_CALL * (e["seconds"] / pause + 1))
        elif e["kind"] == "meeting":
            ticks[e["at"]].append(len(e["attendees"]) * (pause + SECONDS_PER_CALL))
    longest = 0.0
    for jobs in ticks.values():
        lanes = [0.0] * workers
        for job in sorted(jobs, reverse=True):
            lane = lanes.index(min(lanes))
            lanes[lane] += job
        longest = max(longest, max(lanes))
    return longest / 60


def main(sizes: list[int], folder: Path) -> None:
    from .charts import cost_chart

    folder.mkdir(parents=True, exist_ok=True)
    print("Microsoft Graph is simulated with its published Outlook limits. Claude is a stand-in; costs are modelled.\n")
    print(f"{'agents':>7} {'wall':>7} {'answer by':>10} {'emails':>7} {'meetings':>9} {'files':>6} {'calls':>7} "
          f"{'Haiku 5.5':>10} {'per agent':>10} {'Opus 5.5':>10}")
    charted, results = [], []
    for size in sizes:
        row = run(size)
        results.append(row)
        print(f"{size:>7,} {row['wall_seconds']:>6}s {row['answered_at']:>10} {row['emails']:>7,} {row['meetings']:>9,} "
              f"{row['files']:>6,} {row['claude_calls']:>7,} {row['cost_usd']['claude-haiku-5-5']:>10,.2f} "
              f"{row['cost_usd']['claude-haiku-5-5'] / size:>10,.4f} {row['cost_usd']['claude-opus-5-5']:>10,.2f}", flush=True)
    print("\nSame question, sent to everyone at once, answered reply-all:")
    for size in (10, 25, 50, 100, 200):
        row = run(size, flat=True)
        results.append(row)
        charted.append((run(size), row))
        print(f"{size:>7,} agents: {row['deliveries']:>7,} inbox deliveries, "
              f"${row['cost_usd']['claude-opus-5-5']:,.2f} (org chart: ${charted[-1][0]['cost_usd']['claude-opus-5-5']:,.2f})")
    (folder / "results.json").write_text(json.dumps({"runs": results, "org_chart_at_reply_all_sizes": [a for a, _ in charted]}, indent=1), encoding="utf-8")
    (folder / "cost-per-agent.svg").write_text(cost_chart(
        [(a["agents"], a["cost_usd"]["claude-opus-5-5"] / a["agents"], b["cost_usd"]["claude-opus-5-5"] / b["agents"])
         for a, b in charted]), encoding="utf-8")
    print(f"\nSaved to {folder}/")
