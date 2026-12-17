"""What the agents cost, counted before Finance asks."""

from __future__ import annotations

import json
import threading
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from .config import Company, Price

# USD per million tokens, 5-minute cache writes. Anthropic first-party rates as of 2026-11.
# Haiku's rate is for prompts under 100K tokens, which a shift never reaches.
PRICES = {
    "claude-opus-5-5": Price(input=4, output=20, cache_read=0.20, cache_write=5),
    "claude-sonnet-5-5": Price(input=2, output=10, cache_read=0.10, cache_write=2.5),
    "claude-haiku-5-5": Price(input=0.10, output=0.50, cache_read=0.01, cache_write=0.125),
    "claude-fable-5-2": Price(input=8, output=40, cache_read=0.20, cache_write=10),
    "claude-opus-4-8": Price(input=5, output=25, cache_read=0.50, cache_write=6.25),
    # DeepSeek's own rates as of 2026-12, at peak hours. They are half this the rest of the time.
    "deepseek-flash": Price(input=0.30, output=1.20, cache_read=0.006, cache_write=0.30),
    "deepseek-v4-pro": Price(input=1.32, output=3.96, cache_read=0.044, cache_write=1.32),
}


class SpendingFreeze(Exception):
    """The daily budget is gone."""


class Meter:
    def __init__(self, company: Company, spent: float = 0.0, timecards: Path | None = None) -> None:
        self.prices = PRICES | company.prices
        self.budget = company.limits.daily_budget_usd
        self.spent = spent
        self.calls = 0
        self.tokens: Counter[str] = Counter()
        self.by_agent: Counter[str] = Counter()
        self.timecards = timecards
        self._lock = threading.Lock()
        for model in {a.model or company.model for a in company.agents}:
            if model not in self.prices:
                raise ValueError(f"no price for {model}. Add it under `prices:` so the budget means something.")

    def check(self) -> None:
        """Raise once the budget is gone. Calls already in flight still finish, so a busy
        office can overshoot by up to one call per worker."""
        if self.spent >= self.budget:
            raise SpendingFreeze(f"daily budget of ${self.budget:.2f} is spent")

    def charge(self, agent_id: str, model: str, usage) -> float:
        attempts = [i for i in getattr(usage, "iterations", None) or [] if getattr(i, "model", None)] or [usage]
        cost = 0.0
        with self._lock:
            for attempt in attempts:
                price = self.prices.get(getattr(attempt, "model", None) or model) or self.prices[model]
                counts = {
                    "input": attempt.input_tokens or 0,
                    "output": attempt.output_tokens or 0,
                    "cache_read": attempt.cache_read_input_tokens or 0,
                    "cache_write": attempt.cache_creation_input_tokens or 0,
                }
                self.tokens.update(counts)
                billed = getattr(attempt, "cost", None)  # OpenRouter says what it charged.
                cost += billed if billed is not None else sum(n * getattr(price, kind) for kind, n in counts.items()) / 1e6
            self.calls += 1
            self.spent += cost
            self.by_agent[agent_id] += cost
        return cost

    def punch(self, agent_id: str, provider: str, response, seconds: float, cost: float) -> None:
        """One line for every answer, on the real clock instead of the office one. Not what was said, only that it was."""
        if not self.timecards:
            return
        usage = response.usage
        card = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "seconds": round(seconds, 1), "agent": agent_id,
                "provider": provider, "model": response.model, "id": response.id,
                "input": sum(getattr(usage, f"{kind}input_tokens") or 0 for kind in ("", "cache_read_", "cache_creation_")),
                "output": usage.output_tokens or 0, "cost": round(cost, 6)}
        with self._lock:
            self.timecards.parent.mkdir(parents=True, exist_ok=True)
            with self.timecards.open("a", encoding="utf-8") as file:
                file.write(json.dumps(card) + "\n")

    def reset(self) -> None:
        with self._lock:
            self.spent = 0.0
