from datetime import datetime
from types import SimpleNamespace

import pytest

from boomer_agents.config import load_company
from boomer_agents.desk import Desk, HouseRules
from boomer_agents.ledger import Ledger
from boomer_agents.office.simulated import SimulatedOffice
from boomer_agents.pace import Pacer, SimulatedClock


@pytest.fixture
def building():
    """A company with the lights on and nobody working yet."""
    company = load_company("consolidated")
    clock = SimulatedClock(datetime(2026, 3, 2, 9, 0, tzinfo=company.tz))
    office, ledger, rules = SimulatedOffice(clock.now), Ledger(), HouseRules()
    pacer = Pacer(company.pace.seconds_before_acting, live=False)

    def desk(who: str) -> Desk:
        return Desk(company.agents_by_id[who], company, office, ledger, rules, pacer, clock.now)

    return SimpleNamespace(company=company, clock=clock, office=office, ledger=ledger, rules=rules, desk=desk)
