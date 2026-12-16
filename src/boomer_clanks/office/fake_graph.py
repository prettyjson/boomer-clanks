"""A stand-in for Microsoft Graph that speaks its HTTP and enforces its published Outlook limits.

Used by the tests and `boomer bench`, so the real GraphOffice code runs against something that pushes back.
Limits: 10,000 requests per 10 minutes and 4 at once per app and mailbox
(https://learn.microsoft.com/graph/throttling-limits), and 10,000 recipients a day per mailbox
(Exchange Online limits). SharePoint's separate limits on the shared drive are not modelled, only counted.
"""

from __future__ import annotations

import base64
import itertools
import json
import re
import threading
from collections import Counter, defaultdict, deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit

REQUESTS_PER_WINDOW = 10_000
WINDOW = timedelta(minutes=10)
CONCURRENT = 4
RECIPIENTS_PER_DAY = 10_000


class Reply:
    def __init__(self, status: int = 200, body=None, content: bytes = b"", headers: dict | None = None) -> None:
        self.status_code = status
        self._body = body
        self.content = content
        self.headers = headers or {}

    def json(self):
        # A copy, as over a real wire. Nobody gets to hold the server's own dictionaries.
        return json.loads(json.dumps(self._body))

    @property
    def text(self) -> str:
        return str(self._body)


def _error(status: int, code: str, headers: dict | None = None) -> Reply:
    return Reply(status, {"error": {"code": code, "message": code}}, headers=headers)


class FakeGraph:
    """Drop-in for requests.Session."""

    def __init__(self, now: Callable[[], datetime], mailboxes: set[str]) -> None:
        self.now = now
        self.mailboxes = {m.lower() for m in mailboxes}
        self.messages: dict[str, dict[str, dict]] = defaultdict(dict)
        self.unread: dict[str, dict[str, dict]] = defaultdict(dict)
        self.events: dict[str, dict[str, dict]] = defaultdict(dict)
        self.files: dict[str, bytes] = {}
        self.attachments: dict[str, list[dict]] = defaultdict(list)
        self.requests: Counter[str] = Counter()
        self.recipients: Counter[str] = Counter()
        self.peak_window: int = 0
        self.peak_concurrent: int = 0
        self.throttled: int = 0
        self._windows: dict[str, deque] = defaultdict(deque)
        self._active: Counter[str] = Counter()
        self._ids = itertools.count(1)
        self._lock = threading.RLock()

    def request(self, method, url, params=None, json=None, data=None, headers=None, timeout=None) -> Reply:
        parts = urlsplit(url)
        path = unquote(parts.path.removeprefix("/v1.0"))
        params = {**(params or {}), **dict(parse_qsl(parts.query))}
        user = path.split("/")[2].lower() if path.startswith("/users/") else ""
        with self._lock:
            self.requests["outlook" if user else "sharepoint"] += 1
            if user:
                if user not in self.mailboxes:
                    return _error(403, "ErrorAccessDenied")
                window = self._windows[user]
                while window and window[0] <= self.now() - WINDOW:
                    window.popleft()
                if len(window) >= REQUESTS_PER_WINDOW or self._active[user] >= CONCURRENT:
                    self.throttled += 1
                    return _error(429, "ApplicationThrottled", {"Retry-After": "0"})
                window.append(self.now())
                self._active[user] += 1
                self.peak_window = max(self.peak_window, len(window))
                self.peak_concurrent = max(self.peak_concurrent, self._active[user])
        try:
            with self._lock:
                if user:
                    return self._outlook(method, user, path.split("/", 3)[3], params, json)
                return self._drive(method, path, data)
        finally:
            if user:
                with self._lock:
                    self._active[user] -= 1

    def _id(self) -> str:
        return f"AAMk{next(self._ids)}="

    def _stamp(self) -> str:
        return self.now().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def deliver(self, sender: str, message: dict, files: list[dict]) -> Reply:
        recipients = [r["emailAddress"]["address"].lower()
                      for key in ("toRecipients", "ccRecipients") for r in message.get(key, [])]
        if self.recipients[sender] + len(recipients) > RECIPIENTS_PER_DAY:
            return _error(429, "ErrorExceededMessageLimit")
        self.recipients[sender] += len(recipients)
        for address in dict.fromkeys(recipients):
            item = message | {"id": self._id(), "from": {"emailAddress": {"address": sender}},
                              "receivedDateTime": self._stamp(), "isRead": False, "hasAttachments": bool(files)}
            self.messages[address][item["id"]] = self.unread[address][item["id"]] = item
            if files:
                self.attachments[item["id"]] = files
        return Reply(202)

    def _outlook(self, method: str, user: str, path: str, params: dict, body) -> Reply:
        box = self.messages[user]
        if path == "sendMail":
            message = dict(body["message"])
            return self.deliver(user, message, self._file(message.pop("attachments", [])))
        if path == "mailFolders/inbox/messages":
            ordered, filtered = params["$orderby"].split()[0], params["$filter"]
            if not filtered.startswith(ordered):
                return _error(400, "InefficientFilter")
            since = re.search(r"ge (\S+)", filtered)[1]
            items = [m for m in self.unread[user].values() if m["receivedDateTime"] >= since]
            return self._page(user, path, items, params)
        if path == "messages":
            words = params["$search"].strip('"').lower().split()
            items = [m for m in box.values() if all(w in f"{m['subject']} {m['body']['content']}".lower() for w in words)]
            return Reply(body={"value": items[::-1][: int(params["$top"])]})
        if path == "calendarView":
            items = [e for e in self.events[user].values()
                     if e["start"]["dateTime"] < params["endDateTime"].rstrip("Z")
                     and e["end"]["dateTime"] > params["startDateTime"].rstrip("Z")]
            return self._page(user, path, items, params)
        if path == "events" and method == "POST":
            return self._new_event(user, body)
        if (match := re.fullmatch(r"events/([^/]+)", path)) and method == "GET":
            return Reply(200, self.events[user][match[1]])
        if match := re.fullmatch(r"events/([^/]+)/decline", path):
            self.events[user][match[1]]["responseStatus"] = {"response": "declined"}
            return Reply(202)
        match = re.fullmatch(r"messages/([^/]+)(?:/(\w+))?(?:/([^/]+))?", path)
        if not match or match[1] not in box:
            return _error(404, "ErrorItemNotFound")
        message_id, action, child = match.groups()
        item = box[message_id]
        if action == "createReply":
            draft = {"id": self._id(), "isDraft": True, "subject": f"RE: {item['subject']}", "isRead": True,
                     "toRecipients": item.get("replyTo") or [item["from"]], "ccRecipients": [],
                     "body": {"content": ""}, "receivedDateTime": self._stamp()}
            box[draft["id"]] = draft
            return Reply(201, draft)
        if action == "send":
            draft = {k: v for k, v in box.pop(message_id).items() if k != "isDraft"}
            return self.deliver(user, draft, self.attachments.pop(message_id, []))
        if action == "attachments":
            if method == "POST":
                self.attachments[message_id] = self.attachments[message_id] + self._file([body])
                return Reply(201, {})
            files = self.attachments[message_id]
            if child:
                return Reply(body=next(f for f in files if f["id"] == child))
            return Reply(body={"value": [{k: v for k, v in f.items() if k != "contentBytes"} for f in files]})
        if method == "PATCH":
            item.update(body)
            if item.get("isRead"):
                self.unread[user].pop(message_id, None)
        return Reply(body=item)

    @staticmethod
    def _page(user: str, path: str, items: list[dict], params: dict) -> Reply:
        size, skip = int(params["$top"]), int(params.get("$skip", 0))
        body: dict = {"value": items[skip: skip + size]}
        if len(items) > skip + size:
            query = urlencode(params | {"$skip": skip + size})
            body["@odata.nextLink"] = f"https://graph.microsoft.com/v1.0/users/{quote(user)}/{path}?{query}"
        return Reply(body=body)

    def _file(self, files: list[dict]) -> list[dict]:
        return [f | {"id": self._id(), "size": len(base64.b64decode(f["contentBytes"]))} for f in files]

    def _new_event(self, organizer: str, body: dict) -> Reply:
        uid = self._id()
        attendees = [a["emailAddress"]["address"].lower() for a in body["attendees"]]
        own = None
        for person in dict.fromkeys([organizer, *attendees]):
            copy = body | {"id": self._id(), "iCalUId": uid, "organizer": {"emailAddress": {"address": organizer}},
                           "responseStatus": {"response": "none"}}
            self.events[person][copy["id"]] = copy
            own = own or copy
            if person != organizer:  # Exchange also drops the invitation in the inbox.
                invite = {"@odata.type": "#microsoft.graph.eventMessageRequest", "id": self._id(),
                          "subject": body["subject"], "from": {"emailAddress": {"address": organizer}},
                          "body": body["body"], "receivedDateTime": self._stamp(), "isRead": False}
                self.messages[person][invite["id"]] = self.unread[person][invite["id"]] = invite
        return Reply(201, own)

    def _drive(self, method: str, path: str, data) -> Reply:
        if path.endswith("/children"):
            folder = path.partition("root:/")[2].removesuffix(":/children")
            inside = [n.removeprefix(f"{folder}/") for n in self.files if not folder or n.startswith(f"{folder}/")]
            if folder and not inside:
                return _error(404, "itemNotFound")
            files = [{"name": n, "file": {}, "size": len(content), "cTag": str(hash(content))} for n in inside if "/" not in n
                     for content in [self.files[f"{folder}/{n}".lstrip("/")]]]
            return Reply(body={"value": files + [{"name": n, "folder": {}} for n in {n.split("/")[0] for n in inside if "/" in n}]})
        name = path.split("root:/", 1)[1].removesuffix(":/content")
        if method == "PUT":
            self.files[name] = data
            return Reply(201, {"name": name})
        if name not in self.files:
            return _error(404, "itemNotFound")
        if path.endswith(":/content"):
            return Reply(content=self.files[name])
        return Reply(body={"size": len(self.files[name])})
