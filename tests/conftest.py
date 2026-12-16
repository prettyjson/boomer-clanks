from datetime import datetime
from types import SimpleNamespace

import pytest

from boomer_clanks.config import load_company
from boomer_clanks.desk import Desk, HouseRules
from boomer_clanks.ledger import Ledger
from boomer_clanks.office.simulated import SimulatedOffice
from boomer_clanks.pace import Pacer, SimulatedClock
from boomer_clanks.records import Records
from boomer_clanks.worklog import WorkLog


@pytest.fixture
def building():
    """A company with the lights on and nobody working yet."""
    company = load_company("consolidated")
    clock = SimulatedClock(datetime(2026, 3, 2, 9, 0, tzinfo=company.tz))
    office, ledger, rules = SimulatedOffice(clock.now), Ledger(), HouseRules()
    log, cabinet = WorkLog(), Records()
    pacer = Pacer(company.pace.seconds_before_acting, live=False)

    def desk(who: str) -> Desk:
        return Desk(company.agents_by_id[who], company, office, ledger, rules, pacer, clock.now, log, cabinet)

    return SimpleNamespace(company=company, clock=clock, office=office, ledger=ledger, rules=rules, log=log,
                           cabinet=cabinet, desk=desk)
