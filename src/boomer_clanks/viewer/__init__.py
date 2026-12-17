"""One self-contained HTML file that plays the day back."""

from __future__ import annotations

import json
from pathlib import Path

from .. import documents
from ..config import Company
from ..costs import Meter
from ..ledger import Ledger

MAX_FILES = 200


def build_viewer(company: Company, contents: dict[str, bytes], ledger: Ledger, meter: Meter | None = None,
                 note: str = "") -> str:
    files = {}
    for name, content in sorted(contents.items())[:MAX_FILES]:
        if name.endswith(".xlsx"):
            sheets = documents.shown_workbook(content)
            files[name] = {"kind": "xlsx", "sheets": [
                {"name": title, "rows": [[{"v": v, "f": f} for v, f in row] for row in rows]}
                for title, rows in sheets.items()]}
        elif name.endswith(".docx"):
            files[name] = {"kind": "docx", "blocks": list(documents.read_document(content))}
    fonts = {a.name: a.font for a in company.agents}
    data = {
        "company": company.name, "motto": company.motto, "note": note,
        "opens": company.opens.hour * 60 + company.opens.minute,
        "closes": company.closes.hour * 60 + company.closes.minute,
        "people": [
            {"id": p.id, "name": p.name, "title": p.title, "email": p.email, "human": not company.is_agent(p),
             "boss": getattr(p, "reports_to", None)} for p in company.everyone],
        "events": ledger.entries, "files": files, "fonts": fonts, "score": ledger.scoreboard(),
        "cost": round(meter.spent, 2) if meter else None,
    }
    payload = json.dumps(data, default=str).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return (Path(__file__).parent / "template.html").read_text(encoding="utf-8").replace("__DATA__", payload)
