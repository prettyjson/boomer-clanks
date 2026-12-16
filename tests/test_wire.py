"""The whole program, with the real Anthropic SDK talking to a pretend Claude API on this computer."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from boomer_clanks import providers
from boomer_clanks.cli import main
from boomer_clanks.config import load_company
from boomer_clanks.costs import Meter

USAGE = {"input_tokens": 10, "output_tokens": 200, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 500}


class PretendClaude(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def _reply(self, status, body):
        content = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        self.server.asked.append(self.path)
        if self.path == "/api/ps":
            return self._reply(200, {"models": [{"model": "qwen3.5:latest", "context_length": self.server.room}]})
        if self.server.refuse:
            return self._reply(self.server.refuse, {"type": "error", "error": {"type": "error", "message": "no"}})
        self._reply(200, {"type": "model", "id": self.path.rsplit("/", 1)[1], "display_name": "x", "created_at": "2026-01-01T00:00:00Z"})

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.server.refuse:
            return self._reply(self.server.refuse, {"type": "error", "error": {"type": "error", "message": "no"}})
        self.server.requests.append((self.headers.get("anthropic-beta"), request))
        self.server.keys.add(self.headers.get("x-api-key") or self.headers["authorization"].removeprefix("Bearer "))
        who = next(n for n in ("Linda Marsh", "Gary Pruitt") if f"You are {n}" in json.dumps(request["system"]))
        checking_in = "Are you in yet?" in json.dumps(request["messages"])
        uses = self.server.playbook[who].pop(0) if self.server.playbook.get(who) and not checking_in else []
        content = [{"type": "tool_use", "id": f"toolu_{len(self.server.requests)}_{i}", "name": name, "input": args}
                   for i, (name, args) in enumerate(uses)] or [{"type": "text", "text": "Done."}]
        self._reply(200, {"id": "msg_1", "type": "message", "role": "assistant", "model": request["model"], "content": content,
                          "stop_reason": "tool_use" if uses else "end_turn", "stop_sequence": None, "usage": USAGE})


@pytest.fixture
def claude(monkeypatch):
    server = HTTPServer(("127.0.0.1", 0), PretendClaude)
    server.asked, server.requests, server.refuse, server.playbook = [], [], 0, {}
    server.keys, server.room = set(), 64_000
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    yield server
    server.shutdown()
    server.server_close()


def supplies_job(claude, tmp_path):
    supplies = tmp_path / "supplies.csv"
    supplies.write_text("Item,Cost\nStaples,4.50\nToner,80\n")
    claude.playbook = {
        "Linda Marsh": [
            [("read_file", {"filename": "supplies.csv"})],
            [("create_spreadsheet", {"filename": "Total.xlsx", "sheets": [
                {"name": "Data", "copy_from": {"filename": "supplies.csv"}},
                {"name": "Summary", "rows": [["What", "Amount"], ["TOTAL", "=SUM(Data!B:B)"]]}]})],
            [("submit_work", {"work_request": "WR-001", "message": "It comes to 84.50.", "files": ["Total.xlsx"], "reviewer": "Gary"})],
            [],
            [("deliver_work", {"work_request": "WR-001", "message": "Supplies came to 84.50.", "files": ["Total.xlsx"]})]],
        "Gary Pruitt": [
            [("read_file", {"filename": "Total.xlsx"}), ("read_file", {"filename": "Total.xlsx", "sheet": "Data"})],
            [("review_work", {"work_request": "WR-001", "decision": "approve", "checked": "Added the CSV up again: 84.50."})]]}
    return ["ask", "What did supplies cost?", "--attach", str(supplies), "--output", str(tmp_path / "office")]


def test_boomer_ask_from_the_command_to_the_out_tray(claude, tmp_path, capsys):
    main([*supplies_job(claude, tmp_path), "--workers", "1"])
    printed = capsys.readouterr().out
    tray = tmp_path / "office/Out-Tray/WR-001 What did supplies cost"
    assert load_workbook(tray / "Total.xlsx", data_only=True)["Summary"]["B2"].value == 84.5
    assert "Supplies came to 84.50." in printed and "WR-001: delivered" in printed and "Checks by a second agent ... 1" in printed
    assert claude.asked == ["/v1/models/claude-opus-5-5"]
    assert not any(claude.playbook.values())
    for beta, request in claude.requests:
        assert beta == "server-side-fallback-2026-07-01" and request["fallbacks"] == "default"
        assert request["model"] == "claude-opus-5-5" and request["cache_control"] == {"type": "ephemeral"}
        assert request["output_config"]["effort"] in ("low", "medium") and len(request["tools"]) == 25
        assert request["messages"][0]["role"] == "user" and "thinking" not in request
        assert not request["tool_choice"].keys() - {"type"} and request["tool_choice"]["type"] in ("auto", "none")


@pytest.mark.parametrize("command", [["ask", "Compare leasing and buying"], ["inbox", "--no-open"]])
def test_trouble_with_the_account_is_explained_before_anything_is_asked(claude, command, tmp_path, monkeypatch):
    command += ["--output", str(tmp_path)]
    for status, message in ((401, "did not accept the credentials"), (404, "no model called claude-opus-5-5")):
        claude.refuse = status
        with pytest.raises(SystemExit, match=message):
            main(command)
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.setenv("HOME", str(tmp_path / "nobody"))  # No saved sign-in either.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "nobody"))
    with pytest.raises(SystemExit, match="ANTHROPIC_API_KEY"):
        main(command)
    assert not claude.requests and not (tmp_path / "records/office.json").exists()


@pytest.fixture
def ollama(claude, monkeypatch):
    """The same pretend server, as Ollama. The Claude key stays set, to see whether it goes anywhere."""
    address = f"http://127.0.0.1:{claude.server_address[1]}"
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "not-a-real-token")
    monkeypatch.setitem(providers.PROVIDERS, "ollama", providers.Provider("Ollama", address))
    return claude


def test_the_same_job_on_an_open_source_model(ollama, tmp_path, capsys):
    main([*supplies_job(ollama, tmp_path), "--provider", "ollama", "--model", "qwen3.5"])
    printed = capsys.readouterr().out
    assert "WR-001: delivered" in printed and "Cost ....................... $0.00" in printed
    assert ollama.keys == {"local"}
    for beta, request in ollama.requests:
        assert beta is None and request.keys() == {"model", "max_tokens", "system", "messages", "tools"}
        assert request["model"] == "qwen3.5" and "cache_control" not in json.dumps(request)


def test_trouble_with_a_local_model_is_explained(ollama, tmp_path, monkeypatch):
    command = ["ask", "Compare leasing and buying", "--provider", "ollama", "--output", str(tmp_path)]
    with pytest.raises(SystemExit, match="Pick one with --model"):
        main(command)
    command += ["--model", "qwen3.5"]
    ollama.room = 4096
    with pytest.raises(SystemExit, match="OLLAMA_CONTEXT_LENGTH=64000 ollama serve"):
        main(command)
    for status, message in ((404, "ollama pull qwen3.5"), (400, "would not run qwen3.5")):
        ollama.refuse = status
        with pytest.raises(SystemExit, match=message):
            main(command)
    monkeypatch.setitem(providers.PROVIDERS, "ollama", providers.Provider("Ollama", "http://127.0.0.1:1"))
    monkeypatch.setattr("time.sleep", lambda _: None)
    with pytest.raises(SystemExit, match="Is it running"):
        main(command)
    with pytest.raises(SystemExit, match="Set DEEPSEEK_API_KEY"):
        main(["ask", "x", "--provider", "deepseek", "--output", str(tmp_path)])


def test_other_providers_are_priced_and_billed(claude, monkeypatch):
    listed = {"data": [
        {"id": "maker/cheap", "supported_parameters": ["tools"], "pricing": {"prompt": "0.00000003", "completion": "0.00000015"}},
        {"id": "maker/singer", "supported_parameters": [], "pricing": {"prompt": "0", "completion": "0"}}]}
    reply = SimpleNamespace(json=lambda: listed, raise_for_status=lambda: None)
    monkeypatch.setattr(providers.requests, "get", lambda *_, **__: reply)
    company = load_company("consolidated")
    providers.choose(company, "openrouter", "maker/cheap")
    assert {a.model for a in company.agents} == {None} and company.prices["maker/cheap"].output == pytest.approx(0.15)
    usage = {"input_tokens": 1_000_000, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    meter = Meter(company)
    assert meter.charge("gary", "maker/cheap", SimpleNamespace(**usage)) == pytest.approx(0.03)
    assert meter.charge("gary", "maker/cheap", SimpleNamespace(**usage, cost=0.02)) == 0.02
    with pytest.raises(ValueError, match="cannot use tools"):
        providers.choose(load_company("consolidated"), "openrouter", "maker/singer")
    with pytest.raises(ValueError, match="no model called"):
        providers.choose(load_company("consolidated"), "openrouter", "maker/imaginary")

    company = load_company("pilot")
    assert providers.choose(company, "deepseek").name == "DeepSeek" and company.model == "deepseek-flash"
    Meter(company)
    company = load_company("pilot")
    providers.choose(company, model="haiku")
    assert company.model == "claude-haiku-5-5" and company.provider == "claude"
    elsewhere = load_company("pilot")
    providers.choose(elsewhere, "https://models.example/v1", "their-model")
    assert providers.find(elsewhere.provider).url == "https://models.example"
    with pytest.raises(ValueError, match="no price for their-model"):
        Meter(elsewhere)
