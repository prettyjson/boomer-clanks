import copy
from types import SimpleNamespace as NS

import pytest

from boomer_clanks.brains import ClaudeBrain, ShiftFailed
from boomer_clanks.config import Price
from boomer_clanks.costs import Meter, SpendingFreeze

USAGE = NS(input_tokens=1000, output_tokens=1000, cache_read_input_tokens=10_000, cache_creation_input_tokens=2000)


class FakeClaude:
    def __init__(self, *turns):
        self.turns = list(turns)
        self.requests = []
        self.beta = NS(messages=self)

    def create(self, **request):
        self.requests.append(copy.deepcopy(request))
        stop, content = self.turns.pop(0)
        return NS(stop_reason=stop, content=content, usage=USAGE)


def call(name, n=0, **args):
    return NS(type="tool_use", id=f"t{n}", name=name, input=args)


def text(words):
    return NS(type="text", text=words)


def brain(building, *turns):
    client = FakeClaude(*turns)
    meter = Meter(building.company)
    return ClaudeBrain(building.company, meter, client), client, meter


def test_a_shift_runs_tools_reports_errors_and_stops(building):
    thinking = NS(type="thinking", thinking="", signature="s")
    claude, client, meter = brain(
        building,
        ("tool_use", [thinking, call("send_email", 1, to=["Craig"], subject="Hi", body="x"),
                      call("send_email", 2, to=["stranger@x.example"], subject="Hi", body="x")]),
        ("end_turn", [text("Done.")]))
    claude.work(building.desk("gary"), [], [], [])
    first, second = client.requests
    assert second["messages"][: len(first["messages"])] == first["messages"]  # History only ever grows.
    assert second["messages"][1]["content"][0] == thinking
    good, bad = second["messages"][2]["content"]
    assert good["tool_use_id"] == "t1" and "is_error" not in good
    assert bad["tool_use_id"] == "t2" and bad["is_error"]
    assert len(building.office.sent["gary@consolidated.example"]) == 1
    assert meter.spent == pytest.approx(2 * (1000 * 4 + 1000 * 20 + 10_000 * 0.2 + 2000 * 5) / 1e6)
    assert first["model"] == "claude-opus-5-5" and first["fallbacks"] == "default"


def test_the_shared_prefix_does_not_change_between_agents_or_over_time(building):
    claude, client, _ = brain(building, *[("end_turn", [])] * 3)
    claude.work(building.desk("gary"), [], [], [])
    building.clock.advance(60)
    claude.work(building.desk("gary"), [], [], [])
    claude.work(building.desk("tyler"), [], [], [])
    a, b, c = client.requests
    assert a["tools"] == c["tools"] and a["tools"][-1]["cache_control"]
    assert a["system"] == b["system"] != c["system"]
    assert (a["output_config"], c["output_config"]) == ({"effort": "low"}, {"effort": "high"})


def test_an_agent_that_never_stops_is_stopped_after_one_warning(building):
    rounds = building.company.limits.tool_rounds_per_shift
    claude, client, _ = brain(building, *[("tool_use", [call("list_files")])] * 50)
    claude.work(building.desk("gary"), [], [], [])
    assert len(client.requests) == rounds
    assert "one more round" in client.requests[-1]["messages"][-1]["content"][-1]["text"]


def test_truncated_replies_are_not_acted_on_and_refusals_end_the_shift(building):
    cut_off = ("max_tokens", [call("send_email", to=["Craig"], subject="Hi", body="half a sen")])
    claude, _, _ = brain(building, cut_off)
    with pytest.raises(ShiftFailed):
        claude.work(building.desk("gary"), [], [], [])
    assert not building.office.sent
    claude, _, _ = brain(building, ("refusal", []))
    claude.work(building.desk("gary"), [], [], [])
    assert building.ledger.entries[-1]["kind"] == "refused"


def test_no_call_is_made_once_the_budget_is_gone(building):
    building.company.limits.daily_budget_usd = 0.03
    claude, client, _ = brain(building, *[("tool_use", [call("list_files")])] * 50)
    with pytest.raises(SpendingFreeze):
        claude.work(building.desk("gary"), [], [], [])
    assert len(client.requests) == 1


def test_fallback_attempts_are_charged_at_their_own_price_and_unpriced_models_are_refused(building):
    meter = Meter(building.company)
    attempts = [NS(model="claude-opus-5-5", **vars(USAGE)), NS(model="claude-opus-4-8", **vars(USAGE))]
    one = Meter(building.company).charge("gary", "claude-opus-5-5", USAGE)
    both = meter.charge("gary", "claude-opus-5-5", NS(iterations=attempts, **vars(USAGE)))
    assert both > 2 * one
    building.company.model = "claude-mystery-9"
    with pytest.raises(ValueError, match="no price"):
        Meter(building.company)
    building.company.prices = {"claude-mystery-9": Price(input=1, output=1, cache_read=1, cache_write=1)}
    Meter(building.company)


def test_meeting_turns_cannot_use_tools(building):
    claude, client, _ = brain(building, ("end_turn", [text("I have one.")]))
    event = NS(subject="Kickoff", body="Align")
    assert claude.speak(building.desk("tyler"), event, [("Craig Lund", "Welcome.")]) == "I have one."
    assert client.requests[0]["tool_choice"] == {"type": "none"}
    assert "Craig Lund wrote:\nWelcome." in client.requests[0]["messages"][0]["content"]


def test_running_without_credentials_says_so_and_spends_nothing(tmp_path, monkeypatch, capsys):
    import anthropic

    from boomer_clanks.cli import main

    client = anthropic.Anthropic(api_key=None, auth_token=None, base_url="http://127.0.0.1:9", max_retries=0)
    client.api_key = client.auth_token = None
    monkeypatch.setattr(client, "credentials", None, raising=False)
    monkeypatch.setattr(anthropic, "Anthropic", lambda **_: client)
    with pytest.raises(SystemExit, match="ANTHROPIC_API_KEY"):
        main(["ask", "Compare leasing and buying", "--output", str(tmp_path)])
    assert "END OF DAY" not in capsys.readouterr().out and not (tmp_path / "Out-Tray").exists()
