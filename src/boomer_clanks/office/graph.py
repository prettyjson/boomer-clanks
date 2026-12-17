"""The real thing: Microsoft 365 through Microsoft Graph, app-only."""

from __future__ import annotations

import base64
import os
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from urllib.parse import quote as _quote
from zoneinfo import ZoneInfo

import msal
import requests

from .. import DOCS
from ..records import CABINET
from .base import Email, Event, Office, OfficeError
from .simulated import SimulatedOffice

quote = partial(_quote, safe="")
GRAPH = "https://graph.microsoft.com/v1.0"
FIELDS = "id,subject,from,toRecipients,ccRecipients,body,receivedDateTime,hasAttachments,importance,isRead"
EVENT_FIELDS = "id,iCalUId,subject,start,end,organizer,attendees,body,showAs,responseStatus,isCancelled"
MAX_ATTACHMENT = 2_750_000  # A send is limited to 4 MB, and base64 adds a third.
MAX_FILE = 10 * 1024 * 1024
MAX_PAGES = 20


class GraphError(OfficeError):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"Microsoft Graph {status} {code}: {message}")
        self.status = status


class GraphClient:
    """Tokens, throttling and errors. Graph allows four requests at a time per app and mailbox."""

    def __init__(self, token: Callable[[], str], session=None, sleep=time.sleep, read_only: bool = False) -> None:
        self._token = token
        self._session = session or requests.Session()
        self._sleep = sleep
        self.read_only = read_only
        self._slots: dict[str, threading.Semaphore] = defaultdict(lambda: threading.Semaphore(4))
        self._lock = threading.Lock()

    def call(self, method: str, path: str, *, params=None, json=None, data=None, headers=None,
             mailbox: str = "") -> requests.Response:
        if self.read_only and method != "GET":
            raise OfficeError(f"refused to {method} in read-only mode")
        url = path if path.startswith(GRAPH) else GRAPH + path
        with self._lock:
            slot = self._slots[mailbox.lower()]
        for attempt in range(6):
            send_headers = {"Authorization": f"Bearer {self._token()}", **(headers or {})}
            try:
                with slot:
                    response = self._session.request(method, url, params=params, json=json, data=data,
                                                     headers=send_headers, timeout=60)
            except requests.RequestException as error:
                # A send that timed out may have gone through. Only repeat what is safe to repeat.
                if method == "POST" or attempt == 5:
                    raise OfficeError(f"could not reach Microsoft Graph: {type(error).__name__}") from error
                self._sleep(2**attempt)
                continue
            retryable = response.status_code == 429 or (response.status_code in (502, 503, 504) and method != "POST")
            if not retryable or attempt == 5:
                break
            self._sleep(min(float(response.headers.get("Retry-After") or 2**attempt), 300))
        if response.status_code >= 400:
            try:
                error = response.json()["error"]
                raise GraphError(response.status_code, error.get("code", ""), error.get("message", ""))
            except (ValueError, KeyError, TypeError):
                raise GraphError(response.status_code, "", response.text[:200]) from None
        return response

    def pages(self, path: str, *, params=None, headers=None, mailbox: str = "") -> list[dict]:
        items, url = [], path
        for _ in range(MAX_PAGES):
            body = self.call("GET", url, params=params, headers=headers, mailbox=mailbox).json()
            items += body["value"]
            url, params = body.get("@odata.nextLink"), None
            if not url:
                break
        return items


class GraphOffice(Office):
    # Ids that survive a message moving from Drafts to Sent Items.
    _prefer = {"Prefer": 'IdType="ImmutableId", outlook.body-content-type="text", outlook.timezone="UTC"'}

    def __init__(self, client: GraphClient, drive_id: str, tz: ZoneInfo, since: datetime | None = None) -> None:
        self.client = client
        self.drive = f"/drives/{quote(drive_id)}"
        self.tz = tz
        self.since = since or datetime.now(UTC) - timedelta(days=3)
        """Unread mail older than this is left alone."""

    @classmethod
    def from_environment(cls, tz: ZoneInfo, read_only: bool = False) -> GraphOffice:
        names = ["M365_TENANT_ID", "M365_CLIENT_ID", "M365_CLIENT_SECRET", "M365_DRIVE_ID"]
        missing = [n for n in names if not os.environ.get(n)]
        if missing:
            raise ValueError(f"set {', '.join(missing)} first. See {DOCS}/M365_SETUP.md")
        tenant, client_id, secret, drive = (os.environ[n] for n in names)
        app = msal.ConfidentialClientApplication(
            client_id, client_credential=secret, authority=f"https://login.microsoftonline.com/{tenant}")

        def token() -> str:
            result = app.acquire_token_for_client(scopes=["https://graph.microsoft.com/.default"])
            if "access_token" not in result:
                raise OfficeError(f"Microsoft would not issue a token: {result.get('error')}")
            return result["access_token"]

        return cls(GraphClient(token, read_only=read_only), drive, tz)

    def _user(self, method: str, user: str, path: str, **kwargs) -> requests.Response:
        headers = self._prefer | kwargs.pop("headers", {})
        return self.client.call(method, f"/users/{quote(user)}{path}", headers=headers, mailbox=user, **kwargs)

    # Outlook

    def _email(self, item: dict) -> Email:
        def addresses(key: str) -> list[str]:
            return [r["emailAddress"].get("address", "") for r in item.get(key) or []]

        sender = ((item.get("from") or {}).get("emailAddress") or {}).get("address", "")
        return Email(
            id=item["id"], sender=sender, to=addresses("toRecipients"), cc=addresses("ccRecipients"),
            subject=item.get("subject") or "(no subject)", body=(item.get("body") or {}).get("content", ""),
            sent=_when(item["receivedDateTime"], self.tz), importance=item.get("importance", "normal"),
            attachments=["(open the message to see attachments)"] if item.get("hasAttachments") else [],
            read=item.get("isRead", False),
        )

    def unread(self, user):
        # $orderby properties have to lead the $filter, or Graph answers InefficientFilter.
        items = self.client.pages(
            f"/users/{quote(user)}/mailFolders/inbox/messages", headers=self._prefer, mailbox=user,
            params={"$filter": f"receivedDateTime ge {_utc(self.since)} and isRead eq false",
                    "$orderby": "receivedDateTime asc", "$select": FIELDS, "$top": "50"})
        emails = []
        for item in items:
            if "eventMessage" in item.get("@odata.type", ""):
                if not self.client.read_only:
                    self.mark_read(user, item["id"])  # Invitations are already on the calendar.
                continue
            email = self._email(item)
            if email.attachments:
                email.attachments = [a["name"] for a in self._attachments(user, email.id)]
            emails.append(email)
        return emails

    def mark_read(self, user, message_id):
        self._user("PATCH", user, f"/messages/{quote(message_id)}", json={"isRead": True})

    def get_email(self, user, message_id):
        item = self._user("GET", user, f"/messages/{quote(message_id)}", params={"$select": FIELDS}).json()
        email = self._email(item)
        if email.attachments:
            email.attachments = [a["name"] for a in self._attachments(user, message_id)]
        return email

    def search_mail(self, user, query, limit=10):
        phrase = query.replace("\\", " ").replace('"', " ")
        body = self._user("GET", user, "/messages",
                          params={"$search": f'"{phrase}"', "$select": FIELDS, "$top": str(limit)}).json()
        return [self._email(item) for item in body["value"]]

    def _attachments(self, user: str, message_id: str) -> list[dict]:
        items = self._user("GET", user, f"/messages/{quote(message_id)}/attachments",
                           params={"$select": "id,name,size"}).json()["value"]
        return [i for i in items if i.get("@odata.type", "").endswith("fileAttachment")]

    def fetch_attachment(self, user, message_id, name):
        found = next((a for a in self._attachments(user, message_id) if a["name"] == name), None)
        if not found:
            raise OfficeError(f"no attachment called {name!r} on that message")
        if found.get("size", 0) > MAX_FILE:
            raise OfficeError(f"{name} is too large to open")
        path = f"/messages/{quote(message_id)}/attachments/{quote(found['id'])}"
        return base64.b64decode(self._user("GET", user, path).json()["contentBytes"])

    def send(self, sender, to, cc, subject, body, attachments=None, importance="normal", reply_to=None):
        files = attachments or []
        if sum(len(content) for _, content in files) > MAX_ATTACHMENT:
            raise OfficeError("attachments are over 2.7 MB. Mention the file name instead; everyone has the S: drive.")
        message = {
            "subject": subject,
            "body": {"contentType": "Text", "content": body},
            "toRecipients": _recipients(to),
            "ccRecipients": _recipients(cc),
            "importance": importance,
        }
        packed = [{"@odata.type": "#microsoft.graph.fileAttachment", "name": name,
                   "contentBytes": base64.b64encode(content).decode()} for name, content in files]
        if not reply_to:
            self._user("POST", sender, "/sendMail", json={"message": message | {"attachments": packed},
                                                         "saveToSentItems": True})
            return
        # Reply by draft, so the recipients are the ones the desk approved and not the message's Reply-To.
        draft = self._user("POST", sender, f"/messages/{quote(reply_to)}/createReply").json()["id"]
        self._user("PATCH", sender, f"/messages/{quote(draft)}", json=message)
        for item in packed:
            self._user("POST", sender, f"/messages/{quote(draft)}/attachments", json=item)
        self._user("POST", sender, f"/messages/{quote(draft)}/send")

    # Calendar

    def _event(self, item: dict) -> Event:
        return Event(
            uid=item.get("iCalUId") or item["id"], id=item["id"], subject=item.get("subject") or "(no subject)",
            start=_when(item["start"]["dateTime"], self.tz), end=_when(item["end"]["dateTime"], self.tz),
            organizer=item["organizer"]["emailAddress"]["address"],
            attendees=[a["emailAddress"]["address"] for a in item.get("attendees") or []],
            body=(item.get("body") or {}).get("content", ""), busy=item.get("showAs") not in ("free", "workingElsewhere"),
            declined=(item.get("responseStatus") or {}).get("response") == "declined" or item.get("isCancelled", False),
        )

    def events(self, user, start, end):
        items = self.client.pages(
            f"/users/{quote(user)}/calendarView", headers=self._prefer, mailbox=user,
            params={"startDateTime": _utc(start), "endDateTime": _utc(end), "$top": "50", "$select": EVENT_FIELDS})
        return sorted((self._event(i) for i in items), key=lambda e: (e.start, e.uid))

    def get_event(self, user, event_id):
        return self._event(self._user("GET", user, f"/events/{quote(event_id)}", headers=self._prefer,
                                      params={"$select": EVENT_FIELDS}).json())

    def create_event(self, organizer, subject, start, end, attendees=None, body="", busy=True):
        item = self._user("POST", organizer, "/events", json={
            "subject": subject,
            "body": {"contentType": "Text", "content": body},
            "start": {"dateTime": _utc(start).rstrip("Z"), "timeZone": "UTC"},
            "end": {"dateTime": _utc(end).rstrip("Z"), "timeZone": "UTC"},
            "attendees": [r | {"type": "required"} for r in _recipients(attendees or [])],
            "showAs": "busy" if busy else "free",
        }).json()
        return self._event(item)

    def decline(self, user, event_id, comment):
        self._user("POST", user, f"/events/{quote(event_id)}/decline", json={"comment": comment, "sendResponse": True})

    # S: drive

    def list_files(self):
        items = self.client.pages(f"{self.drive}/root/children", params={"$select": "name,file", "$top": "200"})
        return sorted(i["name"] for i in items if "file" in i)

    def exists(self, name):
        try:
            self.client.call("GET", f"{self.drive}/root:/{quote(name)}", params={"$select": "id"})
        except GraphError as error:
            if error.status == 404:
                return False
            raise
        return True

    def read_file(self, name):
        path = f"{self.drive}/root:/{quote(name)}"
        try:
            if self.client.call("GET", path, params={"$select": "size"}).json().get("size", 0) > MAX_FILE:
                raise OfficeError(f"{name} is too large to open")
            return self.client.call("GET", f"{path}:/content").content
        except GraphError as error:
            if error.status == 404:
                raise OfficeError(f"no file called {name!r} on the S: drive") from None
            raise

    def write_file(self, name, content):
        self.client.call("PUT", f"{self.drive}/root:/{quote(name)}:/content", data=content,
                         headers={"Content-Type": "application/octet-stream"})

    def shelf(self) -> GraphShelf:
        return GraphShelf(self.client, f"{self.drive}/root:/{quote(CABINET.rstrip('/'))}")


class GraphShelf:
    """The "Filing Cabinet" folder in the library, subfolders and all. Read, never written."""

    def __init__(self, client: GraphClient, root: str) -> None:
        self.client = client
        self.root = root
        self._sizes: dict[str, int] = {}

    def versions(self):
        found: dict[str, str] = {}
        folders = [""]
        while folders:
            folder = folders.pop()
            path = self.root + "".join(f"/{quote(part)}" for part in folder.split("/") if part)
            try:
                items = self.client.pages(f"{path}:/children", params={"$select": "name,file,folder,size,cTag", "$top": "200"})
            except GraphError as error:
                if error.status == 404 and not folder:
                    return {}  # No filing cabinet in this library.
                raise
            for item in items:
                name = f"{folder}/{item['name']}".lstrip("/")
                if "folder" in item:
                    folders.append(name)
                elif "file" in item:
                    found[name], self._sizes[name] = item.get("cTag", ""), item.get("size", 0)
        return found

    def fetch(self, name):
        if self._sizes.get(name, 0) > MAX_FILE:
            raise OfficeError("too large to open")
        path = "".join(f"/{quote(part)}" for part in name.split("/"))
        return self.client.call("GET", f"{self.root}{path}:/content").content


class DryRunOffice(Office):
    """Reads the real tenant. Everything written goes to a simulated one laid over the top."""

    def __init__(self, real: Office, now: Callable[[], datetime], agents: set[str]) -> None:
        self.real = real
        self.agents = agents
        self.shadow = SimulatedOffice(now, prefix="dry-")
        self._read: set[str] = set()

    def _where(self, item_id: str) -> Office:
        return self.shadow if item_id.startswith("dry-") else self.real

    def unread(self, user):
        return [m for m in self.real.unread(user) if m.id not in self._read] + self.shadow.unread(user)

    def mark_read(self, user, message_id):
        if message_id.startswith("dry-"):
            self.shadow.mark_read(user, message_id)
        self._read.add(message_id)

    def get_email(self, user, message_id):
        return self._where(message_id).get_email(user, message_id)

    def search_mail(self, user, query, limit=10):
        return (self.shadow.search_mail(user, query, limit) + self.real.search_mail(user, query, limit))[:limit]

    def send(self, sender, to, cc, subject, body, attachments=None, importance="normal", reply_to=None):
        self.shadow.send(sender, to, cc, subject, body, attachments, importance, reply_to)

    def fetch_attachment(self, user, message_id, name):
        return self._where(message_id).fetch_attachment(user, message_id, name)

    def events(self, user, start, end):
        both = self.real.events(user, start, end) + self.shadow.events(user, start, end)
        return sorted(both, key=lambda e: (e.start, e.uid))

    def get_event(self, user, event_id):
        return self._where(event_id).get_event(user, event_id)

    def create_event(self, organizer, subject, start, end, attendees=None, body="", busy=True):
        return self.shadow.create_event(organizer, subject, start, end, attendees, body, busy)

    def decline(self, user, event_id, comment):
        if event_id.startswith("dry-"):
            self.shadow.decline(user, event_id, comment)

    def list_files(self):
        return sorted({*self.real.list_files(), *self.shadow.list_files()})

    def exists(self, name):
        return self.shadow.exists(name) or self.real.exists(name)

    def read_file(self, name):
        return (self.shadow if name in self.shadow.files else self.real).read_file(name)

    def write_file(self, name, content):
        self.shadow.write_file(name, content)


def _recipients(addresses: list[str]) -> list[dict]:
    return [{"emailAddress": {"address": a}} for a in addresses]


def _utc(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _when(text: str, tz: ZoneInfo) -> datetime:
    """Graph sends UTC with anything from zero to seven decimals, and sometimes no Z."""
    return datetime.fromisoformat(text[:19]).replace(tzinfo=UTC).astimezone(tz)
