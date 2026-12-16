from datetime import timedelta

import pytest
import requests

from boomer_clanks.doctor import examine
from boomer_clanks.office import OfficeError
from boomer_clanks.office.fake_graph import FakeGraph, Reply
from boomer_clanks.office.graph import DryRunOffice, GraphClient, GraphError, GraphOffice

PAT, GARY, CRAIG = (f"{n}@consolidated.example" for n in ("pat", "gary", "craig"))


@pytest.fixture
def tenant(building):
    graph = FakeGraph(building.clock.now, {p.email for p in building.company.everyone})
    since = building.clock.now() - timedelta(days=1)
    building.graph = graph
    building.m365 = lambda **kw: GraphOffice(GraphClient(lambda: "t", graph, sleep=lambda s: None, **kw), "d",
                                             building.company.tz, since)
    return building


def test_mail_calendar_and_files_round_trip(tenant):
    office = tenant.m365()
    office.send(PAT, [GARY], [CRAIG], "Numbers", "please", [("a.xlsx", b"123")], "high")
    email, = office.unread(GARY)
    assert (email.sender, email.to, email.cc, email.subject, email.body) == (PAT, [GARY], [CRAIG], "Numbers", "please")
    assert email.sent == tenant.clock.now() and email.importance == "high" and email.attachments == ["a.xlsx"]
    assert office.fetch_attachment(GARY, email.id, "a.xlsx") == b"123"
    office.mark_read(GARY, email.id)
    assert office.unread(GARY) == []

    start = tenant.clock.now() + timedelta(hours=1)
    made = office.create_event(CRAIG, "Sync", start, start + timedelta(minutes=30), [GARY], "agenda")
    mine, = office.events(GARY, tenant.clock.now(), start + timedelta(hours=1))
    assert mine.uid == made.uid and mine.id != made.id and mine.start == start and mine.is_meeting
    assert office.unread(GARY) == []  # The invitation itself is not a task.
    assert office.get_event(GARY, mine.id) == mine
    office.decline(GARY, mine.id, "no")
    assert office.events(GARY, tenant.clock.now(), start + timedelta(hours=1))[0].declined

    assert not office.exists("Q1 #2 50%.docx")
    office.write_file("Q1 #2 50%.docx", b"hi")
    assert office.exists("Q1 #2 50%.docx") and office.read_file("Q1 #2 50%.docx") == b"hi"
    with pytest.raises(OfficeError, match="no file called"):
        office.read_file("nope.docx")


def test_replies_go_where_the_desk_said_not_where_reply_to_points(tenant):
    office = tenant.m365()
    office.send(PAT, [GARY], [], "Numbers", "please")
    email, = office.unread(GARY)
    tenant.graph.messages[GARY][email.id]["replyTo"] = [{"emailAddress": {"address": "thief@rival.example"}}]
    office.send(GARY, [PAT], [], "RE: Numbers", "here", [("a.docx", b"x")], reply_to=email.id)
    reply, = office.unread(PAT)
    assert reply.body == "here" and reply.attachments == ["a.docx"]
    assert "thief@rival.example" not in tenant.graph.messages


def test_long_inboxes_are_paged(tenant):
    office = tenant.m365()
    for number in range(120):
        office.send(PAT, [GARY], [], f"n{number}", "x")
    assert len(office.unread(GARY)) == 120


def test_throttling_is_waited_out_and_sends_are_never_repeated_blindly():
    naps = []

    class Session:
        def __init__(self, *replies):
            self.replies = list(replies)

        def request(self, *args, **kwargs):
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

    busy = Reply(429, {"error": {}}, headers={"Retry-After": "7"})
    ok = Reply(200, {"value": []})
    GraphClient(lambda: "t", Session(busy, busy, ok), naps.append).call("POST", "/users/x/sendMail")
    assert naps == [7, 7]
    GraphClient(lambda: "t", Session(requests.Timeout(), ok), naps.append).call("GET", "/x")
    with pytest.raises(OfficeError, match="could not reach"):
        GraphClient(lambda: "t", Session(requests.Timeout(), ok), naps.append).call("POST", "/users/x/sendMail")
    with pytest.raises(GraphError) as error:
        GraphClient(lambda: "t", Session(Reply(504, {"error": {"code": "timeout"}}), ok), naps.append).call("POST", "/x")
    assert error.value.status == 504


def test_dry_run_reads_the_tenant_and_changes_nothing_in_it(tenant):
    live = tenant.m365()
    live.send(PAT, [GARY], [], "Numbers", "please")
    start = tenant.clock.now() + timedelta(hours=1)
    live.create_event(CRAIG, "Sync", start, start + timedelta(minutes=30), [GARY])
    live.write_file("real.docx", b"real")
    before = (repr(tenant.graph.messages), repr(tenant.graph.events), dict(tenant.graph.files))

    office = DryRunOffice(tenant.m365(read_only=True), tenant.clock.now, set())
    email, = office.unread(GARY)
    office.send(GARY, [CRAIG], [], "RE: Numbers", "on it", reply_to=email.id)
    office.mark_read(GARY, email.id)
    office.write_file("shadow.docx", b"s")
    office.create_event(GARY, "Block", start, start + timedelta(minutes=30))
    for event in office.events(GARY, tenant.clock.now(), start + timedelta(hours=1)):
        office.decline(GARY, event.id, "no")

    assert office.unread(GARY) == [] and [m.subject for m in office.unread(CRAIG)] == ["RE: Numbers"]
    assert office.read_file("real.docx") == b"real" and office.read_file("shadow.docx") == b"s"
    assert before == (repr(tenant.graph.messages), repr(tenant.graph.events), dict(tenant.graph.files))
    with pytest.raises(OfficeError, match="read-only"):
        tenant.m365(read_only=True).send(GARY, [PAT], [], "x", "y")


def test_doctor_passes_a_scoped_app_and_fails_one_that_can_read_the_canary(tenant, capsys):
    canary = "ceo@consolidated.example"
    assert examine(tenant.company, canary, tenant.m365(read_only=True))
    tenant.graph.mailboxes.add(canary)
    assert not examine(tenant.company, canary, tenant.m365(read_only=True))
    assert "Do not go live" in capsys.readouterr().out
    with pytest.raises(ValueError, match="canary"):
        examine(tenant.company, GARY, tenant.m365(read_only=True))


def test_the_filing_cabinet_can_live_in_the_library(tenant):
    from boomer_clanks.records import Records

    tenant.graph.files |= {"Filing Cabinet/HR/Leave & Pay.txt": b"Leave is 20 days.", "Filing Cabinet/top.md": b"Hello",
                           "ordinary.txt": b"On the S: drive"}
    office = tenant.m365(read_only=True)
    cabinet = Records(office.shelf())
    assert cabinet.names() == ["Filing Cabinet/HR/Leave & Pay.txt", "Filing Cabinet/top.md"] and not cabinet.unreadable
    assert "20 days" in cabinet.search("leave")[0].text and office.list_files() == ["ordinary.txt"]
    tenant.graph.files["Filing Cabinet/HR/Leave & Pay.txt"] = b"Leave is 25 days."
    cabinet.refresh()
    assert "25 days" in cabinet.search("leave")[0].text
    tenant.graph.files.clear()
    assert Records(office.shelf()).names() == []
