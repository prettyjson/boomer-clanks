import json
import re

import pytest
import yaml

from boomer_clanks import bench
from boomer_clanks.cli import main
from boomer_clanks.config import Company, load_company


def test_the_demo_day_runs_without_a_hitch(tmp_path, capsys):
    main(["demo", "--output", str(tmp_path)])
    out = capsys.readouterr().out
    assert "⚠" not in out and "Meetings held .............. 4" in out
    assert (tmp_path / "S-Drive" / "Stapler Budget Tracker_v4_FINAL_FINAL.xlsx").exists()
    page = (tmp_path / "office.html").read_text()
    data = json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>', page, re.S)[1])
    tracker = data["files"]["Stapler Budget Tracker_v4_FINAL_FINAL.xlsx"]["sheets"][0]["rows"]
    assert tracker[-1][0]["v"] == "TOTAL" and tracker[-1][3]["v"] == 1229.4
    assert tracker[-1][1]["v"] == 17.75


@pytest.mark.parametrize("size", [1, 2, 9, 60])
def test_every_answer_arrives_through_the_real_stack_at_any_size(size):
    row = bench.run(size)  # Raises if the total is wrong, so a lost or repeated reply fails here.
    assert row["peak_requests_per_mailbox_10min"] < 100


def test_every_tier_of_headcount_costs_about_the_same_per_agent():
    small, large = (bench.run(n)["cost_usd"]["claude-opus-5-5"] / n for n in (30, 120))
    assert large < small * 1.25


@pytest.mark.parametrize("name", ["consolidated", "pilot"])
def test_shipped_companies_load(name):
    assert load_company(name).owner


@pytest.mark.parametrize("change,problem", [
    (lambda c: c["humans"][0].pop("owner"), "accountable"),
    (lambda c: c["agents"][0].update(reports_to="tyler"), "circular"),
    (lambda c: c["agents"][1].update(reports_to="nobody"), "does not work here"),
    (lambda c: c["agents"][1].update(email="ron@consolidated.example"), "duplicate email"),
    (lambda c: c.update(synergy=True), "synergy"),
])
def test_broken_org_charts_are_explained(change, problem):
    company = yaml.safe_load((bench.Path(bench.__file__).parent / "companies/consolidated.yaml").read_text())
    change(company)
    with pytest.raises(ValueError, match=problem):
        Company.model_validate(company)
