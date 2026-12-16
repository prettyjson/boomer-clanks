"""The whole program, with the real Anthropic SDK talking to a pretend Claude API on this computer."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from openpyxl import load_workbook

from boomer_clanks.cli import main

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
        if self.server.refuse:
            return self._reply(self.server.refuse, {"type": "error", "error": {"type": "error", "message": "no"}})
        self._reply(200, {"type": "model", "id": self.path.rsplit("/", 1)[1], "display_name": "x", "created_at": "2026-01-01T00:00:00Z"})

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.headers.get("anthropic-beta"), request))
        who = next(n for n in ("Linda Marsh", "Gary Pruitt") if f"You are {n}" in json.dumps(request["system"]))
        uses = self.server.playbook[who].pop(0) if self.server.playbook.get(who) else []
        content = [{"type": "tool_use", "id": f"toolu_{len(self.server.requests)}_{i}", "name": name, "input": args}
                   for i, (name, args) in enumerate(uses)] or [{"type": "text", "text": "Done."}]
        self._reply(200, {"id": "msg_1", "type": "message", "role": "assistant", "model": request["model"], "content": content,
                          "stop_reason": "tool_use" if uses else "end_turn", "stop_sequence": None, "usage": USAGE})


@pytest.fixture
def claude(monkeypatch):
    server = HTTPServer(("127.0.0.1", 0), PretendClaude)
    server.asked, server.requests, server.refuse, server.playbook = [], [], 0, {}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    yield server
    server.shutdown()
    server.server_close()


def test_boomer_ask_from_the_command_to_the_out_tray(claude, tmp_path, capsys):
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
    main(["ask", "What did supplies cost?", "--attach", str(supplies), "--output", str(tmp_path / "office"), "--workers", "1"])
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
