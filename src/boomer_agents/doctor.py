"""Checks a tenant before anybody gets an email from it."""

from __future__ import annotations

from datetime import datetime, timedelta

from .config import Company
from .office import OfficeError
from .office.graph import GraphError, GraphOffice


def examine(company: Company, canary: str, office: GraphOffice | None = None) -> bool:
    """Read-only. True when everything that should work does, and the canary mailbox is out of reach."""
    healthy = True

    def report(ok: bool, text: str) -> None:
        nonlocal healthy
        healthy &= ok
        print(f"  {'ok  ' if ok else 'FAIL'}  {text}")

    if company.find(canary) and company.is_agent(company.find(canary)):
        raise ValueError("the canary has to be a mailbox that is not one of the agents")
    office = office or GraphOffice.from_environment(company.tz, read_only=True)
    now = datetime.now(company.tz)
    for agent in company.agents:
        try:
            office.unread(agent.email)
            office.events(agent.email, now, now + timedelta(days=1))
            report(True, f"{agent.name}: mailbox and calendar")
        except OfficeError as error:
            report(False, f"{agent.name}: {error}")
    try:
        report(True, f"S: drive ({len(office.list_files())} files)")
    except OfficeError as error:
        report(False, f"S: drive: {error}")
    for what, look in (("mailbox", lambda: office.unread(canary)),
                       ("calendar", lambda: office.events(canary, now, now + timedelta(days=1)))):
        try:
            look()
            report(False, f"{canary}: the app can open this {what}. It is not scoped to the agents. Do not go live.")
        except GraphError as error:
            denied = error.status == 403
            report(denied, f"{canary}: {what} is out of reach, as it should be" if denied else f"{canary}: {error}")
        except OfficeError as error:
            report(False, f"{canary}: {error}")
    print("\n  Ready for a dry run." if healthy else "\n  Not ready. See docs/M365_SETUP.md.")
    return healthy
