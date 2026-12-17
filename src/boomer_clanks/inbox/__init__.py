"""The inbox: a web page on this computer where a person hands out work and collects it.

It listens on 127.0.0.1 only. Every request has to carry a key that only the page itself was given, and the Host
header has to be this computer, so another website open in the same browser cannot use it.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import json
import secrets
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from ..building import Building
from ..casework import new_text
from ..worklog import Item

MAX_POST = 60 * 1024 * 1024
PAGE = Path(__file__).parent / "page.html"


class Inbox:
    """Runs the office in the background whenever there is something to do."""

    def __init__(self, building: Building, days: int = 5) -> None:
        self.building = building
        self.days = days
        self.working = False
        self.trouble = ""
        self._wake = threading.Event()
        self._closing = False
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()
        if self.building.busy:
            self._wake.set()

    def close(self) -> None:
        self._closing = True
        self.building.day.frozen = True  # Finish the current sitting, then go home.
        self._wake.set()
        self._thread.join(timeout=120)
        self.building.save()

    def send(self, **email) -> None:
        self.building.send(**email)
        self._wake.set()

    def _run(self) -> None:
        while True:
            self._wake.wait()
            self._wake.clear()
            if self._closing:
                return
            self.working, self.trouble = True, ""
            try:
                self.building.work(self.days)
                if self.building.busy and not self._closing:
                    spent = self.building.meter
                    self.trouble = f"The budget of ${spent.budget:.2f} is spent, so everyone has stopped." if self.building.day.frozen \
                        else f"Still not finished after {self.days} working days. Write to them again to keep them going."
            except SystemExit as error:  # How missing credentials are reported.
                self.trouble = str(error)
            except Exception as error:
                self.trouble = f"Something broke: {type(error).__name__}: {error}"
            finally:
                self.working = False

    # What the page shows

    def state(self) -> dict:
        b = self.building
        names = {p.id: p.name for p in b.company.everyone}
        with b.log.lock:
            requests = [self._request(item, names) for item in reversed(b.log.requests())]
        waiting = [{"subject": m.subject, "body": m.body, "files": m.attachments}
                   for m in b.office.unread(b.company.intake.email) if b.company.find(m.sender) is b.company.owner]
        return {
            "now": f"{b.clock.now():%A, %B} {b.clock.now().day}, {_time(b.clock.now())}", "working": self.working, "trouble": self.trouble,
            "spent": round(b.meter.spent, 2), "budget": b.meter.budget, "requests": requests, "waiting": waiting,
            "latest": [line for e in list(b.ledger.entries)[-60:] if (line := _line(e, names))][-5:]}

    def _request(self, item: Item, names: dict[str, str]) -> dict:
        b = self.building
        holders = [names[h] for i in [item, *(i for i in b.log.items.values() if i.parent and b.log.root(i) is item)]
                   if (h := b.log.court(i))]
        status = {"waiting": "Question for you", "stuck": "Stalled", "closed": "Delivered" if item.files else "Answered"}.get(
            item.status, "With " + " and ".join(dict.fromkeys(n.split()[0] for n in holders)) if holders else "In progress")
        return {
            "id": item.id, "title": item.title, "status": status, "state": item.status,
            "mail": [{"from": m.sender if not b.company.find(m.sender) else b.company.find(m.sender).name,
                      "mine": not b.company.agents_by_email.get(m.sender.lower()), "at": f"{m.sent:%a} {_time(m.sent)}",
                      "body": new_text(m.body), "files": m.attachments, "id": m.id} for m in b.mail_about(item)],
            "trail": [{"at": f"{at:%a} {_time(at)}", "kind": _stamp(e), "text": line}
                      for e in list(b.ledger.entries) if e.get("item", "").split("-")[:2] == item.id.split("-")
                      and (line := _line(e, names)) and (at := datetime.fromisoformat(e["at"]))]}

    def attachment(self, message_id: str, name: str) -> bytes:
        return self.building.office.fetch_attachment(self.building.company.owner.email, message_id, name)


def _time(at: datetime) -> str:
    """9:05 AM. Windows has no %-I."""
    return f"{at:%I:%M %p}".lstrip("0")


def _stamp(entry: dict) -> str:
    return {"review": "approved" if entry.get("approved") else "returned", "deliver": "delivered"}.get(entry["kind"], "")


def _line(entry: dict, names: dict[str, str]) -> str:
    who, to = names.get(entry["who"], entry["who"]).split()[0], names.get(str(entry.get("to")), "").split()[:1]
    to = to[0] if to else ""
    return {
        "assign": lambda: f"{who} gave {to} \"{entry['title']}\"",
        "submit": lambda: f"{who} sent it to {to} to check" + (f": {', '.join(entry['files'])}" if entry["files"] else ""),
        "review": lambda: f"{who} {'approved it' if entry['approved'] else 'sent it back'}. {entry['notes']}",
        "ask": lambda: f"{who} asked you a question",
        "deliver": lambda: f"{who} delivered it to you",
        "stuck": lambda: f"It has stalled with {who}",
        "meeting": lambda: f"{len(entry['attendees'])} people met about \"{entry['subject']}\"",
        "research": lambda: f"{who} {entry['what']}",
        "file": lambda: f"{who} saved {entry['name']}",
        "problem": lambda: f"Trouble at {who}'s desk: {entry['error']}",
    }.get(entry["kind"], lambda: "")()


def serve(inbox: Inbox, port: int = 8365) -> ThreadingHTTPServer:
    key = secrets.token_urlsafe(24)
    company = inbox.building.company

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_) -> None:
            pass

        def _send(self, status: int, body: bytes, kind: str = "application/json") -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def _problem(self, status: int, text: str) -> None:
            self._send(status, json.dumps({"error": text}).encode())

        def _allowed(self, needs_key: bool = True) -> bool:
            port = self.server.server_address[1]
            if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                self._problem(403, "this inbox only answers to this computer")
            elif needs_key and not hmac.compare_digest(self.headers.get("X-Inbox-Key", "").encode(), key.encode()):
                self._problem(403, "open the inbox page first")
            else:
                return True
            return False

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            if not self._allowed(needs_key=url.path != "/"):
                return
            try:
                if url.path == "/":
                    settings = {"key": key, "company": company.name, "motto": company.motto, "front": company.intake.name,
                                "me": company.owner.name, "files": len(inbox.building.cabinet.names())}
                    page = PAGE.read_text(encoding="utf-8").replace("__SETTINGS__", json.dumps(settings).replace("<", "\\u003c"))
                    self._send(200, page.encode(), "text/html; charset=utf-8")
                elif url.path == "/state":
                    self._send(200, json.dumps(inbox.state()).encode())
                elif url.path == "/file":
                    query = parse_qs(url.query)
                    self._send(200, inbox.attachment(query["message"][0], query["name"][0]), "application/octet-stream")
                elif url.path == "/replay":
                    self._send(200, inbox.building.replay().encode(), "text/html; charset=utf-8")
                else:
                    self._problem(404, "no such page")
            except Exception as error:
                self._problem(500, str(error))

        def do_POST(self) -> None:
            if not self._allowed():
                return
            try:
                size = int(self.headers.get("Content-Length", 0))
                if self.path != "/send" or size > MAX_POST:
                    return self._problem(413 if size > MAX_POST else 404, "that is too much to attach" if size > MAX_POST else "no such page")
                form = json.loads(self.rfile.read(size))
                files = [(str(f["name"]), base64.b64decode(f["data"], validate=True)) for f in form.get("files", [])]
                inbox.send(body=str(form["body"]), subject=str(form.get("subject") or ""), files=files, about=form.get("about") or None)
                self._send(200, b"{}")
            except (ValueError, KeyError, TypeError, binascii.Error) as error:
                self._problem(400, str(error))

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
