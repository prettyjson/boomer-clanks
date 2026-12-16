"""The forms. Every tool an agent can use, and what has to be filled in."""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Literal, get_origin

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .documents import Format
from .tables import Filter, Measure


class ToolError(Exception):
    """Told to the agent, who is expected to cope."""


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("*", mode="before")
    @classmethod
    def _unpack(cls, value, info):
        """Smaller models sometimes hand in a list as text that looks like one."""
        if isinstance(value, str) and get_origin(cls.model_fields[info.field_name].annotation) in (list, dict):
            try:
                return json.loads(value)
            except ValueError:
                pass
        return value


REQUEST = Field(description="Its number, e.g. WR-001 or WR-001-B.")
FILES = Field(default=[], description="Names of files on the S: drive.")
SOURCES = Field(default=[], description="Files the facts and figures came from. They are listed at the end and figures are checked against them.")


# Outlook


class ReadEmail(Args):
    message_id: str


class SearchMailbox(Args):
    query: str = Field(min_length=1, description="Words that must all appear in the sender, subject or body.")


class SendEmail(Args):
    to: list[str] = Field(min_length=1, description="Names or email addresses from the company directory.")
    cc: list[str] = []
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, description="Plain text. Your signature is added for you.")
    attachments: list[str] = FILES
    importance: Literal["normal", "high"] = "normal"


class ReplyEmail(Args):
    message_id: str
    body: str = Field(min_length=1, description="Plain text. Your signature is added for you.")
    reply_all: bool = False
    attachments: list[str] = FILES


class SaveAttachment(Args):
    message_id: str
    attachment: str


class Directory(Args):
    query: str = Field(description="Part of a name or job title. Empty lists the first 25 people.")


class ViewCalendar(Args):
    day: date
    people: list[str] = Field(default=[], description="Whose free/busy to check. Empty means your own calendar.")


class ScheduleMeeting(Args):
    subject: str = Field(min_length=1, max_length=150)
    attendees: list[str] = Field(min_length=1)
    start: datetime = Field(description="Local office time, e.g. 2026-03-02T14:00")
    minutes: int = Field(ge=15, le=120)
    agenda: str = Field(min_length=1)


class DeclineMeeting(Args):
    meeting_id: str
    reason: str = Field(min_length=1)


class BlockCalendar(Args):
    subject: str = Field(min_length=1, max_length=150)
    start: datetime = Field(description="Local office time, e.g. 2026-03-02T14:00")
    minutes: int = Field(ge=15, le=240)


class SetReminder(Args):
    at: datetime = Field(description="Local office time. You are brought back to your desk then.")
    note: str = Field(min_length=1, max_length=200)


# Work requests


class AssignWork(Args):
    work_request: str = REQUEST
    to: str
    title: str = Field(min_length=1, max_length=100)
    instructions: str = Field(min_length=1, description="Everything they need: what to produce, from which files, "
                                                        "which rules apply, and what the result is for.")
    due: datetime | None = Field(default=None, description="Local office time.")
    files: list[str] = FILES


class SubmitWork(Args):
    work_request: str = REQUEST
    message: str = Field(min_length=1, description="The answer first, then how you got it and anything you are unsure of.")
    files: list[str] = FILES
    reviewer: str | None = Field(default=None, description="Default: whoever gave it to you.")


class ReviewWork(Args):
    work_request: str = REQUEST
    decision: Literal["approve", "return"]
    checked: str = Field(min_length=20, description="What you compared against what, and what you found.")
    comments: str = Field(default="", description="What has to change. Required when returning.")


class AskRequester(Args):
    work_request: str = REQUEST
    question: str = Field(min_length=1, description="One email with everything you need to know, and why.")


class DeliverWork(Args):
    work_request: str = REQUEST
    message: str = Field(min_length=1, description="The answer first, in plain words. Then what is attached, and anything "
                                                   "the reader should know before relying on it.")
    files: list[str] = FILES


class CloseRequest(Args):
    work_request: str = REQUEST
    reason: str = Field(min_length=1)


# Files


class SearchRecords(Args):
    query: str = Field(min_length=2, description="Plain keywords, e.g. `training deadline new hires`.")


class ListFiles(Args):
    contains: str = ""


class ReadFile(Args):
    filename: str
    page: int = Field(default=1, ge=1)


class AnalyzeData(Args):
    filename: str = Field(description="A .csv or .xlsx file.")
    sheet: str | None = None
    filters: list[Filter] = Field(default=[], description="Keep rows where all of these are true.")
    drop_duplicates: bool = Field(default=False, description="Leave out rows that exactly repeat another.")
    group_by: list[str] = Field(default=[], max_length=3, description="Columns. For a date, `Date by month`, quarter or year.")
    measures: list[Measure] = Field(default=[], description="Default: count the rows.")
    sort_by: str | None = Field(default=None, description="A measure, largest first, e.g. `sum of Amount`.")


class CopyFrom(Args):
    filename: str
    sheet: str | None = None
    columns: list[str] = Field(default=[], description="Default: all of them.")
    filters: list[Filter] = []
    drop_duplicates: bool = Field(default=False, description="Leave out rows that exactly repeat another.")
    add_columns: dict[str, str] = Field(default={}, description='Calculated columns, placed after the copied ones. {row} is the '
                                        'row number, e.g. {"Late": "=IF(D{row}>C{row},1,0)"}.')


class Sheet(Args):
    name: str
    rows: list[list[str | int | float | bool | None]] = Field(
        default=[], description="First row is the header. Formulas start with =, e.g. =SUM(B2:B9) or "
                                "=COUNTIFS(Data!C:C,\"Late\").")
    copy_from: CopyFrom | None = Field(default=None, description="Fill this sheet with rows from a data file instead of "
                                                                 "typing them. Other sheets can point formulas at it.")
    formats: dict[str, Format] = Field(default={}, description='By column or cell, e.g. {"C": "currency", "D7": "percent"}.')

    @model_validator(mode="after")
    def _one_of(self) -> Sheet:
        if bool(self.rows) == bool(self.copy_from):
            raise ValueError("give a sheet either rows or copy_from")
        return self


class CreateSpreadsheet(Args):
    filename: str
    sheets: list[Sheet] = Field(min_length=1, max_length=10)
    sources: list[str] = SOURCES


class CellEdit(Args):
    cell: str
    value: str | int | float | bool | None


class UpdateSpreadsheet(Args):
    filename: str
    sheet: str | None = None
    append_rows: list[list[str | int | float | bool | None]] = []
    set_cells: list[CellEdit] = []
    formats: dict[str, Format] = {}


class CreateDocument(Args):
    filename: str
    title: str
    content: str = Field(min_length=1, description="Light markdown: # headings, - bullets, **bold**, | tables |.")
    sources: list[str] = SOURCES


class UpdateNotes(Args):
    content: str = Field(min_length=1, max_length=6000, description="Replaces your whole notes document.")


TOOLS: dict[str, tuple[type[Args], str]] = {
    "read_email": (ReadEmail, "Open one message from your mailbox in full."),
    "search_mailbox": (SearchMailbox, "Search your mailbox, newest first."),
    "send_email": (SendEmail, "Start a new email. Reply to the existing thread instead when there is one."),
    "reply_email": (ReplyEmail, "Reply to a message. Reply-all only when everyone on it needs the answer."),
    "save_attachment": (SaveAttachment, "Save an email attachment to the S: drive so it can be opened."),
    "look_up_people": (Directory, "Search the company directory for a colleague."),
    "view_calendar": (ViewCalendar, "See a day's appointments, yours or colleagues' free/busy."),
    "schedule_meeting": (ScheduleMeeting, "Send a meeting invitation. Check calendars first. You run the meetings you schedule."),
    "decline_meeting": (DeclineMeeting, "Decline an invitation, with a reason."),
    "block_calendar": (BlockCalendar, "Block time for focused work. You will not be reachable during it."),
    "set_reminder": (SetReminder, "Put a follow-up in your calendar, e.g. to chase a reply that has not come."),
    "assign_work": (AssignWork, "Hand a piece of a work request you own to a colleague. They get it by email with its own "
                                "number, and send the result back to you to check."),
    "submit_work": (SubmitWork, "Send finished work to be checked by somebody who did not write it."),
    "review_work": (ReviewWork, "Approve work sent to you, or return it with corrections. Open every file first."),
    "ask_requester": (AskRequester, "Ask the person who made the request a question. Work pauses until they answer."),
    "deliver_work": (DeliverWork, "Send the finished answer to the person who asked, and close the request. Only files a "
                                  "colleague has approved can go."),
    "close_request": (CloseRequest, "Close a request that needs nothing more, such as a thank-you."),
    "search_records": (SearchRecords, "Search the filing cabinet: company policies, data, contracts and past reports."),
    "list_files": (ListFiles, "List files on the S: drive and in the filing cabinet."),
    "read_file": (ReadFile, "Open a file from the S: drive or the filing cabinet. Long ones come in pages."),
    "analyze_data": (AnalyzeData, "Count, add up and group the rows of a data file exactly, like a pivot table. "
                                  "Use this instead of adding up rows yourself."),
    "create_spreadsheet": (CreateSpreadsheet, "Save a new Excel workbook to the S: drive. An existing name gets a new "
                                              "version. Formulas are calculated and the results shown to you."),
    "update_spreadsheet": (UpdateSpreadsheet, "Edit cells or add rows in an Excel workbook on the S: drive."),
    "create_document": (CreateDocument, "Save a new Word document to the S: drive. An existing name gets a new version."),
    "update_notes": (UpdateNotes, "Rewrite your own notes. They are all you remember between sittings."),
}


def tool_definitions() -> list[dict]:
    """In a fixed order, so every agent shares one cached prefix."""
    return [
        {"name": name, "description": description, "input_schema": args.model_json_schema()}
        for name, (args, description) in TOOLS.items()
    ]
