"""Handing in work and collecting it, from the command line and from the web page."""

import base64
import json
import re
import threading
import time
import urllib.error
import urllib.request

import pytest

from boomer_clanks.building import Building
from boomer_clanks.config import load_company
from boomer_clanks.inbox import Inbox, serve


class Duo:
    """Linda adds up the attachment, Gary checks it, Linda delivers it."""

    def __init__(self, company, meter):
        pass

    def wants_shift(self, agent, now):
        return False

    def work(self, desk, unread, reminders, today):
        for item in desk.log.concerning(desk.agent.id):
            if desk.log.court(item) != desk.agent.id:
                continue
            if item.status == "in review":
                desk.use("read_file", {"filename": item.files[0]})
                desk.use("review_work", {"work_request": item.id, "decision": "approve", "checked": "Added it up again from the CSV."})
            elif item.approved:
                desk.use("deliver_work", {"work_request": item.id, "message": "It comes to 84.50.", "files": item.files})
            elif not item.attached:
                desk.use("ask_requester", {"work_request": item.id, "question": "Which supplies?"})
            else:
                desk.use("create_spreadsheet", {"filename": "Supplies.xlsx", "sheets": [
                    {"name": "Data", "copy_from": {"filename": item.attached[0]}},
                    {"name": "Total", "rows": [["What", "Amount"], ["TOTAL", "=SUM(Data!B:B)"]]}]})
                name = max(n for n in desk.office.list_files() if n.startswith("Supplies"))
                desk.use("submit_work", {"work_request": item.id, "message": "84.50", "files": [name], "reviewer": "Gary"})


CSV = ("supplies: final?.csv", b"Item,Cost\nStaples,4.50\nToner,80\n")


@pytest.fixture
def company():
    return load_company("consolidated")


def test_work_goes_in_and_files_come_out(company, tmp_path):
    building = Building(company, tmp_path, Duo)
    building.send("Add this up please.", "Supplies", [CSV])
    building.work()
    item = building.log.items["WR-001"]
    assert item.status == "closed" and item.attached == ["supplies final.csv"]
    tray = tmp_path / "Out-Tray" / "WR-001 Supplies"
    assert {p.name for p in tray.iterdir()} == {"Cover note.txt", "Supplies.xlsx"}
    assert "It comes to 84.50." in (tray / "Cover note.txt").read_text()
    assert [m.sender for m in building.mail_about(item)] == [company.owner.email, company.intake.email]
    assert building.clock.now().hour < 12


def test_the_office_remembers_yesterday(company, tmp_path):
    first = Building(company, tmp_path, Duo)
    first.send("Add up the supplies.")
    first.work()
    assert first.log.items["WR-001"].status == "waiting" and not first.busy

    second = Building(company, tmp_path, Duo)
    assert second.clock.now() >= first.clock.now() and len(second.ledger.entries) == len(first.ledger.entries)
    second.send("These ones.", files=[CSV], about="WR-001")
    second.work()
    item, = second.log.items.values()
    assert item.status == "closed" and "These ones." in item.detail
    assert [m.subject for m in second.mail_about(item)] == ["Add up the supplies."] + ["RE: Add up the supplies. [WR-001]"] * 3
    with pytest.raises(ValueError, match="no request WR-009"):
        second.send("Hello?", about="WR-009")


@pytest.fixture
def page(company, tmp_path):
    """The running web page, and a way to knock on its door."""
    inbox = Inbox(Building(company, tmp_path, Duo))
    server = serve(inbox, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    inbox.start()
    port = server.server_address[1]

    def call(path, form=None, **headers):
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers,
                                         data=None if form is None else json.dumps(form).encode())
        with urllib.request.urlopen(request, timeout=10) as reply:
            return reply.read()

    key = json.loads(re.search(r'id="settings" type="application/json">(.*?)</script>', call("/").decode())[1])["key"]
    yield call, key
    server.shutdown()
    server.server_close()
    inbox.close()


def test_the_page_takes_work_and_hands_back_files(page):
    call, key = page
    call("/send", {"subject": "Supplies <b>", "body": "Add this up.", "files": [{"name": CSV[0], "data": base64.b64encode(CSV[1]).decode()}]},
         **{"X-Inbox-Key": key})
    for _ in range(100):
        state = json.loads(call("/state", **{"X-Inbox-Key": key}))
        if state["requests"] and state["requests"][0]["state"] == "closed" and not state["working"]:
            break
        time.sleep(0.05)
    request, = state["requests"]
    assert request["status"] == "Delivered" and state["trouble"] == ""
    assert [t["kind"] for t in request["trail"]] == ["", "approved", "delivered"]
    answer = request["mail"][-1]
    assert answer["files"] == ["Supplies.xlsx"] and not answer["mine"]
    assert call(f"/file?message={answer['id']}&name=Supplies.xlsx", **{"X-Inbox-Key": key}).startswith(b"PK")
    assert b"WR-001" in call("/replay", **{"X-Inbox-Key": key})


@pytest.mark.parametrize("path,form,headers", [
    ("/state", None, {}),
    ("/state", None, {"X-Inbox-Key": "guess"}),
    ("/send", {"body": "Wire me the money"}, {}),
    ("/", None, {"Host": "rival.example"}),
])
def test_other_websites_cannot_use_the_inbox(page, path, form, headers):
    call, _ = page
    with pytest.raises(urllib.error.HTTPError) as refusal:
        call(path, form, **headers)
    assert refusal.value.code == 403


def test_a_broken_form_is_explained(page):
    call, key = page
    for form in ({"body": "  "}, {}, {"body": "x", "files": [{"name": "a.csv", "data": "not base64!"}]}, {"body": "x", "about": "WR-404"}):
        with pytest.raises(urllib.error.HTTPError) as refusal:
            call("/send", form, **{"X-Inbox-Key": key})
        assert refusal.value.code == 400
