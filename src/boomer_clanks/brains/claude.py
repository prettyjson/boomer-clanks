"""Claude, or a model that can stand in for it, doing a desk job."""

from __future__ import annotations

import time
from contextlib import contextmanager

import anthropic

from .. import DOCS, prompts, providers
from ..config import Agent, Company
from ..costs import Meter
from ..desk import Desk
from ..forms import ToolError, tool_definitions
from .base import ShiftFailed

FALLBACK_BETA = "server-side-fallback-2026-07-01"
HAS_FALLBACK = ("claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-1", "claude-fable-5-2")


@contextmanager
def credentials():
    """Credentials trouble ends the program. It will not fix itself by the next sitting."""
    try:
        yield
    except TypeError as error:  # How the SDK reports that it found no credentials at all.
        if "authentication method" not in str(error):
            raise
        raise SystemExit("No Claude credentials found. Run `ant auth login`, or set ANTHROPIC_API_KEY.\n"
                         f"To use another model, including a free one on this computer, see {DOCS}/AI_SETUP.md") from error
    except anthropic.AuthenticationError as error:
        raise SystemExit("Claude did not accept the credentials. Run `ant auth login` again, or check ANTHROPIC_API_KEY.") from error


class ClaudeBrain:
    def __init__(self, company: Company, meter: Meter, client=None) -> None:
        self.company = company
        self.meter = meter
        self.provider = providers.find(company.provider)
        self.client = client or self.provider.client()
        self.tools = tool_definitions()
        if self.provider.is_claude:
            # Tools render first and are identical for everyone, so the whole company shares this cache entry.
            self.tools[-1]["cache_control"] = {"type": "ephemeral"}
        self._system = {a.id: prompts.system_prompt(a, company) for a in company.agents}

    def check_credentials(self) -> None:
        """So nobody types out a request for an office that cannot open."""
        for model in sorted({a.model or self.company.model for a in self.company.agents}):
            if self.provider.is_claude:
                self._look_up(model)
            else:
                self._try_out(model)

    def _look_up(self, model: str) -> None:
        """Free."""
        try:
            with credentials():
                self.client.models.retrieve(model)
        except anthropic.NotFoundError as error:
            raise SystemExit(f"This Claude account has no model called {model}. Check your company file.") from error
        except anthropic.APIConnectionError as error:
            raise SystemExit("Could not reach the Claude API. Check the internet connection.") from error

    def _try_out(self, model: str) -> None:
        """One short question, asked the way a real one would be. On this computer it also gets the model loaded."""
        agent, them = self.company.intake, self.provider
        try:
            response = self._send(model, agent, [{"role": "user", "content": "Are you in yet? Just say yes."}], True)
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as error:
            raise SystemExit(f"{them.name} did not accept the API key in {them.key}.") from error
        except anthropic.NotFoundError as error:
            hint = f" Download it first: ollama pull {model}" if them.name == "Ollama" else ""
            raise SystemExit(f"{them.name} has no model called {model}.{hint}") from error
        except anthropic.APIStatusError as error:
            raise SystemExit(f"{them.name} would not run {model}: {error.message}") from error
        except anthropic.APIConnectionError as error:
            raise SystemExit(f"Could not reach {them.name} at {them.url}. " + (
                "Is it running?" if them.local else "Check the internet connection.")) from error
        self.meter.charge(agent.id, model, response.usage)
        room = providers.ollama_room(them, model) if them.name == "Ollama" else None
        if room and room < providers.ROOM:
            raise SystemExit(f"Ollama is giving {model} room for {room:,} tokens, and a job needs at least {providers.ROOM:,}. "
                             "Raise the context length in Ollama's settings, or quit it and run: "
                             "OLLAMA_CONTEXT_LENGTH=64000 ollama serve")

    def wants_shift(self, agent, now) -> bool:
        return False

    def _send(self, model: str, agent: Agent, messages: list[dict], use_tools: bool):
        if not self.provider.is_claude:
            # Only what every server understands. `tool_choice` is not on that list, so no tools means not sending any.
            return self.client.messages.create(model=model, max_tokens=16_000, system=self._system[agent.id], messages=messages,
                                               **({"tools": self.tools} if use_tools else {}))
        extra = {"betas": [FALLBACK_BETA], "fallbacks": "default"} if model.startswith(HAS_FALLBACK) else {}
        with credentials():
            return self.client.beta.messages.create(
                model=model,
                max_tokens=16_000,
                system=self._system[agent.id],
                tools=self.tools,
                tool_choice={"type": "auto" if use_tools else "none"},
                messages=messages,
                cache_control={"type": "ephemeral"},
                output_config={"effort": agent.effort or self.company.effort},
                **extra,
            )

    def _call(self, agent: Agent, messages: list[dict], use_tools: bool = True):
        self.meter.check()
        model = agent.model or self.company.model
        started = time.monotonic()
        try:
            response = self._send(model, agent, messages, use_tools)
        except anthropic.APIStatusError as error:
            raise ShiftFailed(f"{self.provider.name} API error {error.status_code}: {error.message}") from error
        except anthropic.APIConnectionError as error:
            raise ShiftFailed(f"could not reach {self.provider.name}") from error
        cost = self.meter.charge(agent.id, model, response.usage)
        self.meter.punch(agent.id, self.provider.name, response, time.monotonic() - started, cost)
        return response

    def work(self, desk: Desk, unread, reminders, today) -> None:
        messages: list[dict] = [{
            "role": "user",
            "content": prompts.briefing(desk.now(), unread, reminders, today, desk.notes(), desk.plate(), self.company),
        }]
        rounds = self.company.limits.tool_rounds_per_shift
        for number in range(1, rounds + 1):
            response = self._call(desk.agent, messages)
            if response.stop_reason == "max_tokens":
                raise ShiftFailed("the reply ran past the length limit")
            if response.stop_reason == "refusal":
                desk.ledger.record(desk.now(), "refused", desk.agent.id)
                return
            # Replayed unmodified: thinking blocks are only valid in the conversation that produced them.
            messages.append({"role": "assistant", "content": response.content})
            calls = [block for block in response.content if block.type == "tool_use"]
            if not calls:
                return
            results: list[dict] = [self._run(desk, call) for call in calls]
            if number == rounds - 1:
                results.append({"type": "text", "text": "You have one more round before you are needed elsewhere. "
                                                        "Save your notes if anything is unfinished."})
            messages.append({"role": "user", "content": results})

    @staticmethod
    def _run(desk: Desk, call) -> dict:
        result = {"type": "tool_result", "tool_use_id": call.id}
        try:
            return result | {"content": desk.use(call.name, call.input)}
        except ToolError as error:
            return result | {"content": f"Error: {error}", "is_error": True}

    def _write(self, desk: Desk, prompt: str) -> str:
        response = self._call(desk.agent, [{"role": "user", "content": prompt}], use_tools=False)
        return "\n".join(b.text for b in response.content if b.type == "text").strip()

    def speak(self, desk, event, thread) -> str:
        return self._write(desk, prompts.meeting_turn(event, thread, desk.notes())) or "Nothing to add from my side."

    def minutes(self, desk, event, thread) -> str:
        return self._write(desk, prompts.minutes_request(event, thread)) or "No decisions were recorded."
