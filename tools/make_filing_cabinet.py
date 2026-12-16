"""Builds the sample company's filing cabinet. Everybody and everything in it is invented.

    python tools/make_filing_cabinet.py

The data is awkward on purpose: people who left, people on leave, new starters, duplicate rows, work finished late.
The rules for handling each are written down in the policies, where an agent has to go and find them.
"""

from __future__ import annotations

import csv
import io
import random
import shutil
from datetime import date, timedelta
from pathlib import Path

from openpyxl import Workbook

from boomer_clanks.documents import build_document

OUT = Path(__file__).parent.parent / "src/boomer_clanks/companies/consolidated-files"
RNG = random.Random(1987)
START, END = date(2026, 7, 1), date(2026, 9, 30)
FIRST = """Alice Arthur Beverly Bruce Carol Cliff Darlene Dennis Diane Earl Eileen Frank Gail Glenn Harriet Howard Irene Jerry
Joanne Keith Laverne Leonard Lois Marvin Maureen Nancy Norman Opal Pamela Ralph Rhonda Roger Sharon Stanley Theresa Vernon
Wanda Wayne Yvonne Walter""".split()
LAST = """Abbott Baxter Colby Dunning Eckhart Farley Gorman Hadley Ivers Jessup Kessler Lomax Mercer Nolan Osgood Pruett Quigley
Rourke Sayles Tibbs Upton Vickers Weller Yost Zeller Bascom Crandall Dorsey Ellery Fenton""".split()
DEPARTMENTS = ["Accounting", "Customer Service", "Facilities", "Human Resources", "IT", "Legal", "Operations", "Procurement", "Sales"]


def between(a: date, b: date) -> date:
    return a + timedelta(days=RNG.randrange((b - a).days + 1))


def write(name: str, content: bytes) -> None:
    path = OUT / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def document(name: str, title: str, text: str, author: str = "Phyllis Grant") -> None:
    write(name, build_document(title, text, author, "Consolidated Amalgamated Holdings", by_agent=False))


def table(name: str, rows: list[list]) -> None:
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="\n").writerows(rows)
    write(name, buffer.getvalue().encode())


def workbook(name: str, sheets: dict[str, list[list]]) -> None:
    book = Workbook()
    book.remove(book.active)
    for title, rows in sheets.items():
        sheet = book.create_sheet(title)
        for row in rows:
            sheet.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    write(name, buffer.getvalue())


def pdf(name: str, lines: list[str]) -> None:
    text = "BT /F1 12 Tf 72 720 Td 18 TL " + " ".join(
        "({}) Tj T*".format(line.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")) for line in lines) + " ET"
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
               f"<< /Length {len(text)} >>\nstream\n{text}\nendstream", "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{o:010} 00000 n \n".encode() for o in offsets)
    write(name, out + f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())


def training() -> None:
    cast = {"Ron Kowalczyk": "Operations", "Linda Marsh": "Operations", "Craig Lund": "Operations", "Gary Pruitt": "Accounting",
            "Tom Becker": "Accounting", "Doug Henning": "Procurement", "Barb Tillman": "Human Resources", "Dale Stokes": "IT",
            "Phyllis Grant": "Legal", "Tyler Voss": "Operations"}
    strangers = [f"{f} {n}" for f in FIRST for n in LAST]
    RNG.shuffle(strangers)
    names = iter(strangers)
    rows = []

    def add(person: str, department: str, status: str, hired: date, done: date | None) -> None:
        rows.append([person, department, status, hired.isoformat(), done.isoformat() if done else ""])

    long_ago = (date(1988, 3, 1), date(2026, 6, 30))
    for person, department in cast.items():
        done = {"Ron Kowalczyk": None, "Tyler Voss": START}.get(person, between(START, END))
        add(person, department, "Active", between(*long_ago), done)
    for count, status, hired, done in [
        (122, "Active", long_ago, (START, END)),                                  # On time, with nine of the cast: 131.
        (3, "Active", long_ago, (END + timedelta(days=1), END + timedelta(days=2))),  # Finished late.
        (4, "Active", long_ago, None),                                            # Not done, with Ron: 5.
        (2, "Terminated", long_ago, (START, END)), (7, "Terminated", long_ago, None),
        (1, "On leave", long_ago, (START, END)), (3, "On leave", long_ago, None),
        (3, "Active", (date(2026, 9, 1), END), (date(2026, 9, 15), END)), (3, "Active", (date(2026, 9, 1), END), None),
    ]:
        for _ in range(count):
            start = between(*hired)
            finished = between(max(done[0], start), done[1]) if done else None
            add(next(names), RNG.choice(DEPARTMENTS), status, start, finished)
    RNG.shuffle(rows)
    numbered = [[f"{1001 + i}", *row] for i, row in enumerate(sorted(rows, key=lambda r: r[3]))]
    finished = [r for r in numbered if r[5] and r[3] == "Active" and r[4] < "2026-07-01" and r[5] <= END.isoformat()]
    for copy in RNG.sample(finished, 2):
        numbered.insert(RNG.randrange(len(numbered)), list(copy))
    table("HR/Security Training Records Q3 2026.csv",
          [["Employee ID", "Name", "Department", "Status", "Hire Date", "Completed"], *numbered])


def access() -> None:
    systems = """Payroll|General Ledger|Email|File Server|Door Badges|Time Clock|Customer Database|Warehouse Scanner|Phone System|
Purchasing|Expense Reports|Contract Archive|Website|VPN|Backup Server|Print Server|Parking Gate|Visitor Log|Help Desk|Benefits Portal|
Sales Forecast|Inventory|Shipping Labels|Fax Gateway""".replace("\n", "").split("|")
    owners = ["Dale Stokes", "Gary Pruitt", "Barb Tillman", "Doug Henning"]
    rows = []
    for number, system in enumerate(systems):
        due = date(2026, 7, 31) + timedelta(days=30 * (number % 3))
        done: date | None = due - timedelta(days=RNG.randrange(1, 20))
        if system in ("Parking Gate", "Visitor Log"):
            done = due + timedelta(days=6)
        if system == "Fax Gateway":
            done = None
        rows.append([system, "Dale Stokes" if done is None else RNG.choice(owners), due.isoformat(), done.isoformat() if done else ""])
    table("IT/Access Reviews Q3 2026.csv", [["System", "Reviewer", "Due", "Completed"], *rows])


def vendors() -> None:
    kinds = ["Paper & Print", "Janitorial", "Software", "Freight", "Catering", "Security", "Equipment Rental", "Consulting"]
    words = RNG.sample([f"{n} {k}" for n in LAST for k in ("Supply Co.", "& Sons", "Services", "Partners")], 46)
    rows = []
    for number, name in enumerate(words):
        active = number < 40
        stale = number in (3, 17, 29) or not active and number != 41
        assessed = between(date(2024, 5, 1), date(2025, 9, 15)) if stale else between(date(2025, 10, 10), date(2026, 9, 20))
        rows.append([f"V-{201 + number}", name, RNG.choice(kinds), "Active" if active else "Inactive", assessed, RNG.randrange(2, 190) * 500])
    RNG.shuffle(rows)
    workbook("Procurement/Vendor Register.xlsx", {
        "Vendors": [["Vendor ID", "Vendor", "Category", "Status", "Last Risk Assessment", "Annual Spend"], *rows],
        "Read Me": [["Kept by Doug Henning. If a vendor is not on this list, I still probably know a guy."]]})


def spending() -> None:
    plan = {"Freight": 182_000, "Office Supplies": 24_000, "Software": 96_000, "Travel": 61_000, "Utilities": 73_000, "Catering": 12_000}
    share = {"Freight": 1.08, "Office Supplies": 0.97, "Software": 0.91, "Travel": 1.22, "Utilities": 1.01, "Catering": 1.64}
    rows, number = [], 5001
    for category, budget in plan.items():
        left, count = round(budget * share[category], 2), RNG.randrange(18, 34)
        for i in range(count, 0, -1):
            amount = left if i == 1 else round(left / i * RNG.uniform(0.5, 1.5), 2)
            left = round(left - amount, 2)
            rows.append([f"INV-{number}", between(START, END).isoformat(), category, f"{amount:,.2f}"])
            number += 1
    for month in (date(2026, 6, 28), date(2026, 10, 2), date(2026, 10, 5)):  # Filed with the wrong quarter.
        rows.append([f"INV-{number}", month.isoformat(), "Travel", f"{RNG.uniform(900, 2400):,.2f}"])
        number += 1
    rows += [list(r) for r in RNG.sample(rows[:-3], 4)]  # Entered twice.
    rows.sort(key=lambda r: (r[1], r[0]))
    table("Finance/Operating Expenses Q3 2026.csv", [["Invoice", "Date", "Category", "Amount"], *rows])
    workbook("Finance/Budget 2026.xlsx", {"By Quarter": [
        ["Category", "Q1", "Q2", "Q3", "Q4"],
        *([c, round(b * 0.95), round(b * 0.98), b, round(b * 1.04)] for c, b in plan.items())]})


def policies() -> None:
    document("Policies/Compliance Reporting Standard.docx", "Compliance Reporting Standard", """
# 1. Purpose
The Audit Committee receives a compliance report every quarter. This standard says what goes in it and how each figure is worked out, so that one quarter can be compared with the next.

# 2. Measures and targets
| Measure | Target |
| Security awareness training completed on time | 95% or more |
| Access reviews completed on time | 100% |
| Active vendors with a current risk assessment | 90% or more |

# 3. Who counts for training
Count every employee who was active on the last day of the quarter, once each. Leave out:
- anyone whose status is Terminated
- anyone whose status is On leave
- anyone hired during the last 30 days of the quarter, because new hires have 30 days to finish
- duplicate records

# 4. What counts as on time
Training counts if it was completed on or before the last day of the quarter. Training finished after that is late and counts as not completed. An access review counts if it was completed on or before its own due date.

# 5. Vendors
Only active vendors are measured. An assessment is current for 12 months, as set out in the Vendor Management Policy.

# 6. What the report contains
- The overall result in the first paragraph
- A table of each measure: this quarter, last quarter, the target, and whether it was met
- Every exception, by name
- A corrective action for each missed target, with an owner and a date
- A workbook showing how every figure was calculated

Percentages are shown to one decimal place and are never rounded up to meet a target.
""")
    document("Policies/Vendor Management Policy.docx", "Vendor Management Policy", """
# 1. Risk assessments
Every active vendor has a risk assessment at least once every 12 months. An assessment is current at quarter end if it is dated within the 12 months before the last day of the quarter.

# 2. New vendors
Three quotes are required for any purchase over $5,000. Quotes may be received by email, by post or by fax.

# 3. Inactive vendors
Inactive vendors stay on the register for seven years. They do not need an assessment.
""", "Doug Henning")
    document("Policies/Expense Reporting Policy.docx", "Expense Reporting Policy", """
# 1. Which quarter
An invoice belongs to the quarter of its invoice date, whichever file it was saved in.

# 2. Duplicates
An invoice number is only ever counted once.

# 3. Variances
A category is reported as over budget when actual spending is more than 5% above the budget for the quarter. Each one needs an explanation from the department that spent it.
""", "Gary Pruitt")
    document("Policies/Records Retention Schedule.docx", "Records Retention Schedule", """
# Retention periods
| Record | Keep for |
| Contracts | 7 years after they end |
| Compliance reports | 7 years |
| Training records | 7 years |
| Email | 7 years |
| Everything else | 7 years |
""")
    document("Policies/Refrigerator Policy.docx", "Second-Floor Refrigerator Policy", """
# 1. Clean-out
The refrigerator is emptied every Friday at 3:00 PM. Everything goes. This includes condiments.

# 2. Labels
Label your food with your name and the date. "Mine" is not a name.
""", "Barb Tillman")
    document("HR/Employee Handbook.docx", "Employee Handbook", """
# Working hours
The office is open from 8:00 AM to 5:00 PM, Monday to Friday.

# New hires
New employees complete security awareness training within 30 days of their hire date.

# Dress code
Fridays are casual. Ties remain optional, as they have been since 2011.
""", "Barb Tillman")
    document("Past Reports/Q2 2026 Compliance Report.docx", "Q2 2026 Compliance Report", """
Two of the three targets were missed in the second quarter.

# Results
| Measure | Q1 2026 | Q2 2026 | Target | Met |
| Security awareness training completed on time | 89.6% | 91.3% | 95.0% | No |
| Access reviews completed on time | 83.3% | 83.3% | 100.0% | No |
| Active vendors with a current risk assessment | 88.1% | 92.1% | 90.0% | Yes |

# Corrective actions
| Action | Owner | Due |
| Send weekly reminders to anyone with training outstanding | Barb Tillman | July 31, 2026 |
| Put access review due dates on reviewers' calendars | Dale Stokes | July 15, 2026 |
""")
    pdf("Audit Committee/2026 Meeting Calendar.pdf", [
        "Audit Committee: 2026 Meeting Calendar", "", "Q1 review: April 23, 2026", "Q2 review: July 23, 2026",
        "Q3 review: October 22, 2026", "Q4 review: January 21, 2027", "",
        "Reports reach the committee 14 days before each meeting.", "The Q3 report is therefore due on October 8, 2026.",
        "Light refreshments will be provided (see Refrigerator Policy)."])
    table("Facilities/Stapler Register.csv", [
        ["Asset", "Location", "Acquired", "Condition"], ["ST-001", "Pat's desk", "1994-02-11", "Jams"],
        ["ST-002", "Tyler's desk", "2024-06-03", "Works"], ["ST-003", "Conference Room B", "2001-09-18", "Chained to table"]])


if __name__ == "__main__":
    shutil.rmtree(OUT, ignore_errors=True)
    training()
    access()
    vendors()
    spending()
    policies()
    print(*sorted(str(p.relative_to(OUT)) for p in OUT.rglob("*") if p.is_file()), sep="\n")
