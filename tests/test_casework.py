"""A request goes in, gets split up, done, sent back, fixed, signed off and delivered."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest

from boomer_clanks.forms import ToolError
from boomer_clanks.worklog import FILE_NAME, WorkLog

PAT, LINDA, GARY, TOM = (f"{n}@consolidated.example" for n in ("pat", "linda", "gary", "tom"))
ROWS = [["Item", "Cost"], ["Staples", 4.5], ["Toner", 80], ["TOTAL", "=SUM(B2:B3)"]]


@pytest.fixture
def request_in(building):
    """Pat has asked Linda for something, and Linda has the email."""
    building.office.send(PAT, [LINDA], [], "Q3 supplies", "What did we spend on supplies?", [("q3.csv", b"Item,Cost\nStaples,4.50\nToner,80\n")])
    building.item = building.desk("linda").receive(building.office.unread(LINDA)[0])
    return building


def sheet(desk, name="Supplies.xlsx", rows=ROWS, **more):
    return desk.use("create_spreadsheet", {"filename": name, "sheets": [{"name": "Supplies", "rows": rows}]} | more)


def review(desk, item, decision="approve", **more):
    return desk.use("review_work", {"work_request": item, "decision": decision, "checked": "Added up both rows against the source."} | more)


def deliver(desk, message="We spent $84.50 on supplies.", files=("Supplies.xlsx",)):
    return desk.use("deliver_work", {"work_request": "WR-001", "message": message, "files": list(files)})


def to_pat(b):
    return [m for m in b.office.unread(PAT)]


def test_work_goes_down_the_org_chart_gets_sent_back_once_and_comes_back_up(request_in):
    b = request_in
    linda, gary, tom = map(b.desk, ("linda", "gary", "tom"))
    assert b.item.id == "WR-001" and b.item.attached == ["q3.csv"] and "YOURS TO DO" in linda.plate()

    assert "WR-001-A" in linda.use("assign_work", {"work_request": "WR-001", "to": "Gary", "title": "Supplies total", "instructions": "Add it up.", "files": ["q3.csv"]})
    assert "WR-001-B" in gary.use("assign_work", {"work_request": "WR-001-A", "to": "Tom", "title": "Build the sheet", "instructions": "From q3.csv."})
    with pytest.raises(ToolError, match="Tom Becker"):
        gary.use("submit_work", {"work_request": "WR-001-A", "message": "Done!"})  # It is not.

    sheet(tom, rows=[["Item", "Cost"], ["Staples", 4.5], ["TOTAL", "=B2"]])
    tom.use("submit_work", {"work_request": "WR-001-B", "message": "Done.", "files": ["Supplies.xlsx"]})
    with pytest.raises(ToolError, match="open Supplies.xlsx"):
        review(gary, "WR-001-B")
    gary.use("read_file", {"filename": "Supplies.xlsx"})
    review(gary, "WR-001-B", "return", comments="Where is the toner?")
    assert "Where is the toner?" in tom.plate()

    assert "v2" in sheet(tom)
    tom.use("submit_work", {"work_request": "WR-001-B", "message": "Toner added.", "files": ["Supplies_v2.xlsx"]})
    gary.use("read_file", {"filename": "Supplies_v2.xlsx"})
    assert "back with you" in review(gary, "WR-001-B")
    gary.use("submit_work", {"work_request": "WR-001-A", "message": "It is $84.50.", "files": ["Supplies_v2.xlsx"]})
    linda.use("read_file", {"filename": "Supplies_v2.xlsx"})
    review(linda, "WR-001-A")
    deliver(linda, files=["Supplies_v2.xlsx"])

    answer, = to_pat(b)
    assert answer.subject == "RE: Q3 supplies [WR-001]" and answer.attachments == ["Supplies_v2.xlsx"]
    assert "Prepared by Tom Becker. Checked by Gary Pruitt and Linda Marsh." in answer.body and "AI agent" in answer.body
    assert b.log.items["WR-001"].status == "closed" and b.log.items["WR-001-B"].returns == 1
    assert not any(b.desk(a.id).plate() for a in b.company.agents)


def test_nothing_reaches_a_person_until_someone_who_did_not_write_it_has_signed_it(request_in):
    b = request_in
    linda, gary = b.desk("linda"), b.desk("gary")
    sheet(linda)
    for attempt in (lambda: deliver(linda),
                    lambda: linda.use("send_email", {"to": ["Pat"], "subject": "Psst", "body": "Early look", "attachments": ["Supplies.xlsx"]}),
                    lambda: linda.use("send_email", {"to": ["Gary"], "cc": ["Pat"], "subject": "Psst", "body": "Early look", "attachments": ["Supplies.xlsx"]})):
        with pytest.raises(ToolError, match="not been approved"):
            attempt()
    linda.use("submit_work", {"work_request": "WR-001", "message": "Please check.", "reviewer": "Gary", "files": ["Supplies.xlsx"]})
    gary.use("read_file", {"filename": "Supplies.xlsx"})
    review(gary, "WR-001")
    linda.use("update_spreadsheet", {"filename": "Supplies.xlsx", "set_cells": [{"cell": "B2", "value": 5000}]})
    with pytest.raises(ToolError, match="as it is now, has not been approved"):
        deliver(linda)
    assert to_pat(b) == []


def test_finished_files_are_not_left_behind(request_in):
    """What a small model really did: it made the workbook, wrote "the census is complete", and attached nothing."""
    b = request_in
    linda, gary = b.desk("linda"), b.desk("gary")

    def submit(message="The census is complete.", **more):
        return linda.use("submit_work", {"work_request": "WR-001", "message": message, "reviewer": "Gary"} | more)

    sheet(linda)
    for attempt in (submit, lambda: deliver(linda, "It is complete.", files=[])):
        with pytest.raises(ToolError, match="attached.*Supplies.xlsx"):
            attempt()
    submit(files=["Supplies.xlsx"])
    gary.use("read_file", {"filename": "Supplies.xlsx"})
    review(gary, "WR-001")
    with pytest.raises(ToolError, match="Pat Whitfield cannot see the S: drive.*Supplies.xlsx"):
        deliver(linda, "It is complete.", files=[])
    assert to_pat(b) == [] and "closed" in deliver(linda, "It is complete.")


def test_a_file_from_another_job_is_no_reason_to_stop(request_in):
    b = request_in
    linda, gary = b.desk("linda"), b.desk("gary")
    sheet(linda, "Old draft.xlsx")
    b.log.finish(b.log.items["WR-001"], "closed", b.clock.now())
    b.office.send(PAT, [LINDA], [], "Lunch", "Is the kitchen open?")
    second = linda.receive(b.office.unread(LINDA)[-1])
    linda.use("submit_work", {"work_request": second.id, "message": "It is open.", "reviewer": "Gary"})
    review(gary, second.id)
    assert "closed" in linda.use("deliver_work", {"work_request": second.id, "message": "It is open."})


def test_fixing_a_file_yourself_means_somebody_else_has_to_approve_it(request_in):
    b = request_in
    linda, gary = b.desk("linda"), b.desk("gary")
    sheet(linda)
    linda.use("submit_work", {"work_request": "WR-001", "message": "Please check.", "reviewer": "Gary", "files": ["Supplies.xlsx"]})
    gary.use("update_spreadsheet", {"filename": "Supplies.xlsx", "set_cells": [{"cell": "B2", "value": 5}]})
    gary.use("read_file", {"filename": "Supplies.xlsx"})
    with pytest.raises(ToolError, match="you worked on"):
        review(gary, "WR-001")


def test_figures_nobody_checked_do_not_reach_a_person(request_in):
    b = request_in
    linda, gary = b.desk("linda"), b.desk("gary")
    with pytest.raises(ToolError, match=r"nobody has checked.*\$84.50"):
        deliver(linda, files=[])
    linda.use("submit_work", {"work_request": "WR-001", "message": "I make it $84.50.", "reviewer": "Gary"})
    review(gary, "WR-001")
    with pytest.raises(ToolError, match=r"\$94.50"):
        deliver(linda, "It was $94.50.", files=[])
    assert "closed" in deliver(linda, "It was $84.50, as of October 1, 2026.", files=[])


def test_nobody_has_to_approve_the_same_work_twice(request_in):
    """The first real job went round again because the reviewer asked for it to be formally submitted."""
    b = request_in
    linda, gary = b.desk("linda"), b.desk("gary")
    submit = {"work_request": "WR-001", "message": "I make it $84.50.", "reviewer": "Gary"}
    assert "answer comes by email" in linda.use("submit_work", submit)
    assert "it is finished" in review(gary, "WR-001")
    with pytest.raises(ToolError, match="belongs to Linda Marsh, who takes it from here"):
        deliver(gary, "It was $84.50.", files=[])
    assert "with deliver_work" in linda.plate()
    with pytest.raises(ToolError, match="Gary Pruitt has already approved this. Use deliver_work to send it to Pat"):
        linda.use("submit_work", {**submit, "message": "Gary says $84.50 is right.", "reviewer": "Ron"})
    linda.use("submit_work", {**submit, "message": "Sorry, $94.50."})  # A new figure does need another look.
    assert b.item.status == "in review"


def test_an_ordinary_email_is_no_way_around_the_check(request_in):
    """The second real job asked Pat to approve it, by email, with every figure in the message."""
    b = request_in
    linda, gary = b.desk("linda"), b.desk("gary")
    assert "(Q3 Total) has a typed-in total" in sheet(linda, "Typed.xlsx", [["Item", "Cost"], ["Staples", 4.5], ["Q3 Total", 4.5]])
    sheet(linda)
    submit = {"work_request": "WR-001", "message": "The spreadsheet says $84.50."}
    with pytest.raises(ToolError, match="Pat gets the finished work, after a colleague has checked it.*such as"):
        linda.use("submit_work", {**submit, "reviewer": "Pat"})
    with pytest.raises(ToolError, match="not attached anything.*You made: Typed.xlsx, Supplies.xlsx"):
        linda.use("submit_work", {**submit, "reviewer": "Gary"})
    email = {"to": ["Pat"], "subject": "Supplies", "body": "We spent $84.50, 12% more than in 2025. I looked at 2 files."}
    with pytest.raises(ToolError, match=r"cannot go to a person yet: \$84.50, 12%\. Have"):
        linda.use("send_email", email)
    with pytest.raises(ToolError, match=r"\$84.50"):
        linda.use("reply_email", {"message_id": b.item.message_id, "body": "$84.50."})
    assert not to_pat(b)
    linda.use("send_email", {**email, "to": ["Gary"]})  # Colleagues can talk numbers all day.

    linda.use("submit_work", {**submit, "reviewer": "Gary", "files": ["Supplies.xlsx"]})
    gary.use("read_file", {"filename": "Supplies.xlsx"})
    review(gary, "WR-001")
    linda.use("send_email", {**email, "body": "We spent $84.50: $80 on toner."})
    assert len(to_pat(b)) == 1


def test_a_question_pauses_the_work_and_the_answer_restarts_it(request_in):
    b = request_in
    linda = b.desk("linda")
    linda.use("ask_requester", {"work_request": "WR-001", "question": "Does toner count?"})
    assert b.item.status == "waiting" and not b.log.active() and not linda.plate()
    question, = to_pat(b)
    b.office.send(PAT, [LINDA], [], "RE: " + question.subject, "It does.")
    assert linda.receive(b.office.unread(LINDA)[-1]) is b.item and b.item.status == "open"
    assert len(b.log.requests()) == 1


def test_a_thank_you_can_be_closed_but_an_unanswered_request_cannot(request_in):
    b = request_in
    linda = b.desk("linda")
    with pytest.raises(ToolError, match="has not had an answer"):
        linda.use("close_request", {"work_request": "WR-001", "reason": "Seems fine"})
    linda.use("reply_email", {"message_id": b.item.message_id, "body": "Supplies are doing well."})
    linda.use("close_request", {"work_request": "WR-001", "reason": "Answered by email"})
    b.office.send(PAT, [LINDA], [], "RE: Q3 supplies [WR-001]", "Thanks!")
    linda.receive(b.office.unread(LINDA)[-1])
    assert b.item.status == "open"
    linda.use("close_request", {"work_request": "WR-001", "reason": "Just a thank-you"})


def test_work_cannot_go_in_circles_or_to_people(request_in):
    b = request_in
    linda, gary, tom = map(b.desk, ("linda", "gary", "tom"))

    def assign(desk, item, to):
        return desk.use("assign_work", {"work_request": item, "to": to, "title": "Hm", "instructions": f"Over to you, {to}."})

    with pytest.raises(ToolError, match="do not give people work"):
        assign(linda, "WR-001", "Pat")
    assign(linda, "WR-001", "Gary")
    with pytest.raises(ToolError, match="belongs to Gary"):
        assign(tom, "WR-001-A", "Dale")
    assign(gary, "WR-001-A", "Tom")
    with pytest.raises(ToolError, match="gave this to you"):
        assign(tom, "WR-001-B", "Linda")
    assign(tom, "WR-001-B", "Dale")
    with pytest.raises(ToolError, match="handed down enough"):
        assign(b.desk("dale"), "WR-001-C", "Barb")


def test_one_email_to_four_people_is_one_request(building):
    building.office.send(PAT, [LINDA, GARY, TOM], [], "Toner", "We are low.")
    items = {id(building.desk(who).receive(building.office.unread(f"{who}@consolidated.example")[0])) for who in ("tom", "gary", "linda")}
    assert len(items) == 1 and building.log.items["WR-001"].owner == "linda"


def test_an_office_of_one_says_nobody_checked(request_in):
    b = request_in
    b.company.agents[:] = [a for a in b.company.agents if a.id == "linda"]
    linda = b.desk("linda")
    sheet(linda)
    deliver(linda)
    assert "No second agent has checked this." in to_pat(b)[0].body


def test_the_log_survives_a_restart_and_is_a_spreadsheet_anyone_can_open(request_in, tmp_path):
    b = request_in
    b.log.path = tmp_path / "worklog.json"
    sheet(b.desk("linda"))
    b.desk("linda").use("assign_work", {"work_request": "WR-001", "to": "Gary", "title": "=Check", "instructions": "Go.", "due": "2026-03-02T15:00"})
    b.log.save()
    again = WorkLog(b.log.path)
    assert again.items == b.log.items and again.papers == b.log.papers
    from boomer_clanks.documents import build_workbook, read_workbook
    rows = read_workbook(build_workbook([("Requests", again.table(str))]))["Requests"]
    assert [r[0][0] for r in rows] == ["Number", "WR-001", "WR-001-A"] and rows[2][1][1] is None


class Forgetful:
    """Sits down, shuffles some paper, gets up again."""

    sittings = 0

    def wants_shift(self, agent, now):
        return False

    def work(self, desk, unread, reminders, today):
        self.sittings += 1


def test_forgotten_work_is_chased_and_then_the_person_is_told(building):
    from boomer_clanks.workday import Workday

    for agent in building.company.agents:
        agent.rituals = []
    building.office.send(PAT, [LINDA], [], "Q3 supplies", "Please add it up.")
    day = Workday(building.company, building.office, Forgetful(), building.ledger, building.clock, workers=2, log=building.log)
    day.run_until_done(days=2)
    assert building.log.items["WR-001"].status == "stuck"
    note, = to_pat(building)
    assert "stalled" in note.body and "Linda Marsh" in note.body
    assert day.brain.sittings == 1 + building.company.limits.nudges_before_stuck
    assert building.clock.now() < datetime(2026, 3, 2, 14, 0, tzinfo=building.company.tz)

    building.office.send(PAT, [LINDA], [], "RE: Q3 supplies [WR-001]", "Please try again.")
    building.clock.advance(15)
    with ThreadPoolExecutor(2) as pool:
        day.tick(pool)
    assert building.log.items["WR-001"].status == "open"


def test_the_log_belongs_to_the_building(building):
    with pytest.raises(ToolError, match="keeps itself up to date"):
        sheet(building.desk("gary"), FILE_NAME)


def test_weekends_are_skipped_and_the_budget_is_for_the_whole_run(building):
    from boomer_clanks.workday import Workday

    building.company.limits.nudges_before_stuck = 100
    building.clock.set(datetime(2026, 3, 6, 16, 0, tzinfo=building.company.tz))
    building.office.send(PAT, [LINDA], [], "Q3 supplies", "Please add it up.")
    day = Workday(building.company, building.office, Forgetful(), building.ledger, building.clock, workers=2, log=building.log)
    day.meter.spent = 1.0
    seen = set()
    day.run_until_done(days=2, on_tick=lambda d: seen.add(d.clock.now().date().isoformat()))
    assert seen == {"2026-03-06", "2026-03-09"} and day.meter.spent == 1.0
    assert building.clock.now() - datetime(2026, 3, 10, 8, 0, tzinfo=building.company.tz) < timedelta(minutes=1)
