import csv
import json
import re
from datetime import datetime

import pytest
import yaml
from openpyxl import load_workbook

from boomer_clanks import bench, documents
from boomer_clanks.cli import main
from boomer_clanks.config import COMPANIES, Company, load_company


def data_in(page):
    return json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>', page.read_text(), re.S)[1])


def test_the_stapler_day_runs_without_a_hitch(tmp_path, capsys):
    main(["demo", "stapler", "--output", str(tmp_path)])
    out = capsys.readouterr().out
    assert "⚠" not in out and "Meetings held .............. 4" in out
    assert (tmp_path / "S-Drive" / "Stapler Budget Tracker_v4_FINAL_FINAL.xlsx").exists()
    tracker = data_in(tmp_path / "office.html")["files"]["Stapler Budget Tracker_v4_FINAL_FINAL.xlsx"]["sheets"][0]["rows"]
    meetings, _, total = tracker[-3:]
    assert (meetings[1]["v"], meetings[3]["v"]) == (17.75, "$0.02")
    assert (total[0]["v"], total[3]["v"]) == ("TOTAL", "$22.42")


@pytest.fixture(scope="module")
def report_day(tmp_path_factory):
    folder = tmp_path_factory.mktemp("report")
    main(["demo", "report", "--output", str(folder)])
    return folder


@pytest.fixture(scope="module")
def answers():
    """The same three measures, worked out from the raw files with nothing but the csv module."""
    cabinet = COMPANIES / "consolidated-files"
    with open(cabinet / "HR/Security Training Records Q3 2026.csv") as file:
        people = {r["Employee ID"]: r for r in csv.DictReader(file)}.values()
    counted = [p for p in people if p["Status"] == "Active" and p["Hire Date"] < "2026-09-01"]
    trained = [p for p in counted if p["Completed"] and p["Completed"] <= "2026-09-30"]
    with open(cabinet / "IT/Access Reviews Q3 2026.csv") as file:
        reviews = list(csv.DictReader(file))
    reviewed = [r for r in reviews if r["Completed"] and r["Completed"] <= r["Due"]]
    rows = load_workbook(cabinet / "Procurement/Vendor Register.xlsx")["Vendors"].iter_rows(min_row=2, values_only=True)
    vendors = [r for r in rows if r[3] == "Active"]
    current = [v for v in vendors if v[4] >= datetime(2025, 10, 1)]
    return {
        "counts": [(len(counted), len(trained)), (len(reviews), len(reviewed)), (len(vendors), len(current))],
        "exceptions": {p["Name"] for p in counted if p not in trained} | {r["System"] for r in reviews if r not in reviewed}
                      | {v[1] for v in vendors if v not in current},
        "bystanders": {p["Name"] for p in people if p not in counted} | {p["Name"] for p in trained}
                      | {r["System"] for r in reviewed} | {v[1] for v in current}}


def test_the_compliance_report_is_right(report_day, answers):
    report = documents.document_text((report_day / "S-Drive/Q3 2026 Compliance Report_v2.docx").read_bytes())
    book = documents.read_workbook((report_day / "S-Drive/Q3 2026 Compliance Workbook_v2.xlsx").read_bytes())
    summary = [[value for value, _ in row] for row in book["Summary"][1:]]
    assert [(r[1], r[2]) for r in summary] == answers["counts"] == [(139, 131), (24, 21), (40, 37)]
    table = [line for line in report.splitlines() if line.endswith(("| Yes |", "| No |"))]
    assert len(table) == 3
    for line, (total, good), target in zip(table, answers["counts"], (0.95, 1, 0.9), strict=True):
        assert f"| {good / total:.1%} |" in line and line.endswith("| Yes |" if good / total >= target else "| No |")
        assert f"{good} of {total}" in report
    assert all(name in report for name in answers["exceptions"])
    # Dale, Barb and Tyler appear as owners of the fixes, not as exceptions.
    assert not {n for n in answers["bystanders"] if n in report} - {"Dale Stokes", "Barb Tillman", "Tyler Voss"}
    assert not re.search(r"\| *\|", report.partition("# Corrective actions")[2].partition("# How")[0])


def test_excel_gets_the_same_numbers_without_recalculating(report_day):
    """Previews and Protected View show the results stored in the file, not freshly calculated ones."""
    stored = load_workbook(report_day / "S-Drive/Q3 2026 Compliance Workbook_v2.xlsx", data_only=True)["Summary"]
    assert [stored.cell(r, 4).value for r in (2, 3, 4)] == [pytest.approx(131 / 139), 0.875, 0.925]


def test_the_review_caught_a_wrong_number_before_anybody_saw_it(report_day):
    data = data_in(report_day / "office.html")
    first = data["files"]["Q3 2026 Compliance Workbook.xlsx"]["sheets"][0]["rows"][1]
    assert [c["v"] for c in first[1:3]] == [148, 133]  # Nine people who had already left.
    reviews = [(e["who"], e["item"], e["approved"]) for e in data["events"] if e["kind"] == "review"]
    assert reviews == [("gary", "WR-001-C", False), ("gary", "WR-001-C", True), ("phyllis", "WR-001-B", True),
                       ("linda", "WR-001-A", False), ("linda", "WR-001-A", True)]
    to_pat = [e for e in data["events"] if e["kind"] == "email" and "pat" in e["to"]]
    assert len(to_pat) == 1 and to_pat[0]["attachments"] == ["Q3 2026 Compliance Report_v2.docx", "Q3 2026 Compliance Workbook_v2.xlsx"]
    assert not [e for e in data["events"] if e["kind"] in ("problem", "gave_up", "stuck")]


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
