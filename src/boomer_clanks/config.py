"""The org chart, loaded from YAML."""

from __future__ import annotations

from collections import Counter
from datetime import time
from functools import cached_property
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

COMPANIES = Path(__file__).parent / "companies"
Effort = Literal["low", "medium", "high", "xhigh", "max"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Ritual(Strict):
    """A recurring calendar block. The agent really is unavailable during it."""

    subject: str
    start: time
    minutes: int = Field(gt=0, le=240)


class Person(Strict):
    id: str
    name: str
    title: str
    email: str


class Human(Person):
    owner: bool = False


class Agent(Person):
    reports_to: str | None = None
    persona: str = ""
    sign_off: str = ""
    font: str = "Calibri"
    model: str | None = None
    effort: Effort | None = None
    rituals: list[Ritual] = []


class Limits(Strict):
    daily_budget_usd: float = Field(default=10.0, gt=0)
    emails_per_agent_per_day: int = Field(default=40, gt=0)
    replies_per_thread: int = Field(default=25, gt=0)
    tool_rounds_per_shift: int = Field(default=20, gt=0)
    meetings_per_agent_per_day: int = Field(default=4, gt=0)
    pieces_per_request: int = Field(default=12, gt=0)
    levels_per_request: int = Field(default=4, gt=1)
    """How many desks deep work can be handed down, the request itself included."""
    nudges_before_stuck: int = Field(default=4, gt=0)
    """After this many reminders with no progress, the person who asked is told that the work has stalled."""


class Pace(Strict):
    """Nobody likes a coworker who replies in 400 milliseconds."""

    seconds_before_acting: float = Field(default=20, ge=0, le=600)
    """Slept before every single action in a live office. Simulated offices only count it."""
    minutes_before_opening_email: int = Field(default=10, ge=0, le=480)
    """How long a message sits in the inbox before anyone looks at it."""
    follow_up_minutes: int = Field(default=45, ge=0, le=480)
    """How long work can sit on a desk before its owner is brought back to it. 0 turns this off."""


class Price(Strict):
    """USD per million tokens."""

    input: float
    output: float
    cache_read: float
    cache_write: float


class Company(BaseModel):
    model_config = ConfigDict(extra="forbid", ignored_types=(cached_property,))

    name: str
    motto: str = ""
    about: str = ""
    """A few sentences every agent should know: what the company does, its size, its financial year."""
    front_desk: str | None = None
    """The agent who receives new requests. Default: whoever is at the top."""
    knowledge: Path | None = None
    """A folder of company documents, relative to this file. With Microsoft 365, see docs/M365_SETUP.md."""
    timezone: str = "America/New_York"
    opens: time = time(8, 0)
    closes: time = time(17, 0)
    tick_minutes: int = Field(default=15, ge=5, le=60)
    tone: Literal["professional", "classic", "ridiculous"] = "classic"
    provider: str = "claude"
    """claude, deepseek, openrouter, ollama, lmstudio, or the address of a server. See docs/AI_SETUP.md."""
    model: str = "claude-opus-5-5"
    effort: Effort = "medium"
    limits: Limits = Limits()
    pace: Pace = Pace()
    prices: dict[str, Price] = {}
    humans: list[Human]
    agents: list[Agent]

    @model_validator(mode="after")
    def _check(self) -> Company:
        ids = [p.id for p in self.everyone]
        emails = [p.email.lower() for p in self.everyone]
        for label, values in (("id", ids), ("email", emails)):
            dupes = [v for v, count in Counter(values).items() if count > 1]
            if dupes:
                raise ValueError(f"duplicate {label}: {', '.join(sorted(dupes))}")
        agent_ids = {a.id for a in self.agents}
        boss = {a.id: a.reports_to for a in self.agents}
        for agent in self.agents:
            if agent.reports_to and agent.reports_to not in agent_ids:
                raise ValueError(f"{agent.id} reports to {agent.reports_to}, who does not work here")
            seen, at = {agent.id}, agent.reports_to
            while at:
                if at in seen:
                    raise ValueError(f"circular reporting line at {at} (a matrix organization is not supported)")
                seen.add(at)
                at = boss[at]
        if self.front_desk and self.front_desk not in agent_ids:
            raise ValueError(f"front_desk is {self.front_desk}, who does not work here")
        if not any(h.owner for h in self.humans):
            raise ValueError("one human must have `owner: true`. Somebody has to be accountable.")
        ZoneInfo(self.timezone)
        return self

    @property
    def everyone(self) -> list[Person]:
        return [*self.humans, *self.agents]

    @cached_property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @cached_property
    def owner(self) -> Human:
        return next(h for h in self.humans if h.owner)

    @cached_property
    def intake(self) -> Agent:
        return self.agents_by_id[self.front_desk] if self.front_desk else next(a for a in self.agents if not a.reports_to)

    @cached_property
    def agents_by_id(self) -> dict[str, Agent]:
        return {a.id: a for a in self.agents}

    @cached_property
    def agents_by_email(self) -> dict[str, Agent]:
        return {a.email.lower(): a for a in self.agents}

    @cached_property
    def _lookup(self) -> dict[str, Person | None]:
        table: dict[str, Person | None] = {}
        for person in self.everyone:
            table[person.id.lower()] = table[person.email.lower()] = table[person.name.lower()] = person
        for person in self.everyone:
            first = person.name.split()[0].lower()
            if first not in table:
                table[first] = person
            elif table[first] is not person:
                table[first] = None if table[first] and table[first].id.lower() != first else table[first]
        return table

    @cached_property
    def _reports(self) -> dict[str, list[Agent]]:
        table: dict[str, list[Agent]] = {}
        for agent in self.agents:
            if agent.reports_to:
                table.setdefault(agent.reports_to, []).append(agent)
        return table

    def find(self, who: str) -> Person | None:
        """Look somebody up by id, email, full name, or unambiguous first name."""
        return self._lookup.get(who.strip().lower())

    def reports(self, agent: Agent) -> list[Agent]:
        return self._reports.get(agent.id, [])

    def is_agent(self, person: Person) -> bool:
        return person.id in self.agents_by_id


def load_company(name_or_path: str | Path) -> Company:
    path = Path(name_or_path)
    if not path.suffix:
        path = COMPANIES / f"{name_or_path}.yaml"
    if not path.exists():
        shipped = ", ".join(sorted(p.stem for p in COMPANIES.glob("*.yaml")))
        raise FileNotFoundError(f"no company at {path}. Shipped companies: {shipped}")
    company = Company.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    if company.knowledge:
        company.knowledge = (path.parent / company.knowledge.expanduser()).resolve()
    return company
