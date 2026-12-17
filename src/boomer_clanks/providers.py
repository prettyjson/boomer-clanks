"""Who does the thinking: Claude, or any model served in Claude's Messages format."""

from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlparse

import anthropic
import requests

from . import DOCS
from .config import Company, Price

FREE = Price(input=0, output=0, cache_read=0, cache_write=0)
NICKNAMES = {"opus": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5"}
ROOM = 32_000
"""The least context, in tokens, that an agent can do a job in. Below it, Ollama quietly drops part of what it was sent."""


@dataclass(frozen=True)
class Provider:
    name: str
    url: str | None = None
    key: str | None = None
    """The environment variable its API key is in."""
    model: str | None = None
    """Used when nobody picks one."""

    @property
    def local(self) -> bool:
        return bool(self.url) and urlparse(self.url).hostname in ("localhost", "127.0.0.1", "::1")

    @property
    def is_claude(self) -> bool:
        return self.url is None

    def client(self) -> anthropic.Anthropic:
        if self.is_claude:
            return anthropic.Anthropic(max_retries=4)
        key = os.environ.get(self.key or "")
        if not key and not self.local:
            raise ValueError(f"{self.name} needs an API key. Set {self.key}.")
        # Given explicitly, so a Claude key or sign-in on this computer is never sent to somebody else.
        return anthropic.Anthropic(base_url=self.url, api_key=key or "local", max_retries=4,
                                   timeout=3600 if self.local else 600)

    def prices(self, models: set[str]) -> dict[str, Price]:
        if self.local:
            return dict.fromkeys(models, FREE)
        return openrouter_prices(models) if self.name == "OpenRouter" else {}


PROVIDERS = {
    "claude": Provider("Claude"),
    "deepseek": Provider("DeepSeek", "https://api.deepseek.com/anthropic", "DEEPSEEK_API_KEY", "deepseek-flash"),
    "openrouter": Provider("OpenRouter", "https://openrouter.ai/api", "OPENROUTER_API_KEY"),
    "ollama": Provider("Ollama", "http://localhost:11434"),
    "lmstudio": Provider("LM Studio", "http://localhost:1234", "LM_API_TOKEN"),
}


def find(name: str) -> Provider:
    if name.startswith(("http://", "https://")):
        return Provider(urlparse(name).netloc, name.rstrip("/").removesuffix("/v1"), "BOOMER_API_KEY")
    if name.lower() not in PROVIDERS:
        raise ValueError(f"no provider called {name}. Choose from {', '.join(PROVIDERS)}, or give a web address")
    return PROVIDERS[name.lower()]


def choose(company: Company, provider: str | None = None, model: str | None = None) -> Provider:
    """Settles which model everybody uses and what it costs, before anyone sits down."""
    company.provider = provider or company.provider
    chosen = find(company.provider)
    if model:
        company.model = NICKNAMES.get(model, model) if chosen.is_claude else model
        for agent in company.agents:
            agent.model = None
    elif not chosen.is_claude:
        # A company file written for Claude names Claude models, which nobody else has.
        for agent in company.agents:
            if agent.model and agent.model.startswith("claude-"):
                agent.model = None
        if company.model.startswith("claude-"):
            if not chosen.model:
                raise ValueError(f"{chosen.name} has many models. Pick one with --model. See {DOCS}/AI_SETUP.md")
            company.model = chosen.model
    company.prices = chosen.prices({a.model or company.model for a in company.agents}) | company.prices
    return chosen


def openrouter_prices(models: set[str]) -> dict[str, Price]:
    """From the public price list. The bill itself comes back with every answer."""
    try:
        reply = requests.get("https://openrouter.ai/api/v1/models", timeout=30)
        reply.raise_for_status()
        listed = {entry["id"]: entry for entry in reply.json()["data"]}
    except requests.RequestException as error:
        raise ValueError("could not reach OpenRouter for its price list") from error
    prices = {}
    for model in models:
        if model not in listed:
            raise ValueError(f"OpenRouter has no model called {model}. The list is at https://openrouter.ai/models")
        if "tools" not in listed[model].get("supported_parameters", []):
            raise ValueError(f"{model} cannot use tools, so it could not open a spreadsheet. Pick another model")
        usd = {kind: float(amount) * 1e6 for kind, amount in listed[model]["pricing"].items() if isinstance(amount, str)}
        prices[model] = Price(input=usd["prompt"], output=usd["completion"],
                              cache_read=usd.get("input_cache_read", usd["prompt"]),
                              cache_write=usd.get("input_cache_write", usd["prompt"]))
    return prices


def ollama_room(provider: Provider, model: str) -> int | None:
    """How much context Ollama loaded the model with. None if it does not say."""
    try:
        running = requests.get(f"{provider.url}/api/ps", timeout=10).json()["models"]
    except (requests.RequestException, ValueError, KeyError):
        return None
    return next((m.get("context_length") for m in running if m["model"].removesuffix(":latest") == model.removesuffix(":latest")), None)
