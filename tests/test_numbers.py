"""Formulas, pivot tables and the filing cabinet."""

import io
import json
import zipfile
from collections import Counter
from datetime import date

import pytest
from openpyxl import Workbook

from boomer_clanks import bench, cli, documents, forms, prompts, tables
from boomer_clanks.brains import ScriptedBrain
from boomer_clanks.config import COMPANIES
from boomer_clanks.forms import tool_definitions
from boomer_clanks.records import CABINET, FolderShelf, Records
from boomer_clanks.tables import Filter, Measure

F = lambda column, op, value=None: Filter(column=column, op=op, value=value)  # noqa: E731
DATA = [["Who", "Kind", "Amount", "Day"], ["Ann", "a", 10, date(2026, 1, 5)], ["Bob", "b", 20, date(2026, 2, 5)],
        ["Cy", "a", 30, date(2026, 3, 5)], ["Di", "a", None, None]]


@pytest.mark.parametrize("formula,answer", [
    ("=SUM(Data!C2:C5)", 60), ("=SUM(Data!C:C)", 60), ("=AVERAGE(Data!C2:C5)", 20), ("=COUNT(Data!C2:C5)", 3),
    ("=COUNTA(Data!A2:A5)", 4), ("=COUNTBLANK(Data!C2:C5)", 1), ("=MAX(Data!C2:C5)-MIN(Data!C2:C5)", 20),
    ('=SUMIF(Data!B:B,"a",Data!C:C)', 40), ('=SUMIFS(Data!C:C,Data!B:B,"a",Data!C:C,">10")', 30),
    ('=COUNTIFS(Data!D:D,">="&DATE(2026,2,1),Data!D:D,"<"&DATE(2026,3,1))', 1),
    ('=SUMPRODUCT((Data!B2:B5="a")*(Data!C2:C5>5))', 2), ('=SUMPRODUCT(--(Data!B2:B5="a"),Data!C2:C5)', 40),
    ('=SUMPRODUCT((Data!B2:B5="a")+0)/2', 1.5), ('=SUMPRODUCT(Data!B2:B5="a")', 0), ("=SUMPRODUCT(--(MONTH(Data!D2:D4)=2))", 1),
    ("=VLOOKUP(\"Bob\",Data!A2:C5,3,FALSE)", 20),
    ('=INDEX(Data!C2:C5,MATCH("Cy",Data!A2:A5,0))', 30), ('=XLOOKUP("Ann",Data!A2:A5,Data!C2:C5)', 10),
    ('=IFERROR(VLOOKUP("Zed",Data!A2:C5,3,FALSE),"none")', "none"), ("=ROUND(2.5,0)", 3), ("=ROUND(-2.5,0)", -3),
    ("=-2^2", 4), ("=10%*50", 5), ('="Q"&3', "Q3"), ("=IF(AND(1<2,NOT(FALSE)),\"y\",\"n\")", "y"),
    ("=ROUND(PMT(7%/12,60,-38000),2)", 752.45), ('=TEXT(0.94245,"0.0%")', "94.2%"), ("=EOMONTH(DATE(2026,1,31),1)-DATE(2026,2,28)", 0),
])
def test_formulas_agree_with_excel(formula, answer):
    book = documents.build_workbook([("Data", DATA), ("Out", [["x"], [formula]])])
    assert documents.read_workbook(book)["Out"][1][0][0] == answer


def test_a_pivot_table_adds_up_and_owns_up():
    table = tables.load(b"Who,Kind,Amount\nAnn,a,10\nBob,b,$20.00\nAnn,a,10\nCy,a,n/a\n", "x.csv")
    text = tables.analyze(table, ["Kind"], [Measure(op="sum", column="Amount"), Measure(op="count")], [])
    assert "a | 20 | 3" in text and "b | 20 | 1" in text and "TOTAL | 40 | 4" in text
    assert "duplicate" in text and "1 " in text.partition("TOTAL")[2]
    text = tables.analyze(tables.without_duplicates(table), [], [Measure(op="sum", column="Amount")], [F("Kind", "=", "a")])
    assert "sum of Amount: 10" in text and "1 duplicate row left out" in text
    for kind, dropped, note in [("a", False, "1 row is an exact duplicate"), ("b", False, "None of these rows is a duplicate"),
                                ("a", True, "1 duplicate row left out"), ("b", True, "0 duplicate rows left out")]:
        assert note in tables.analyze(table, [], [], [F("Kind", "=", kind)], drop_duplicates=dropped)
    with pytest.raises(ValueError, match="Columns: Who, Kind, Amount"):
        tables.analyze(table, ["Type"], [], [])


def test_dates_compare_as_dates_and_blanks_are_not_early():
    table = tables.load(b"Who,Done\nAnn,2026-09-30\nBob,10/1/2026\nCy,\n", "x.csv")
    assert [r[0] for r in tables.keep(table, [F("Done", "<=", "2026-09-30")]).rows] == ["Ann"]
    assert [r[0] for r in tables.keep(table, [F("Done", "blank")]).rows] == ["Cy"]


def test_a_typed_over_formula_is_spotted():
    rows = [["n", "double"], *([n, f"=A{n + 1}*2"] for n in range(1, 15))]
    rows[7][1] = 999
    (column, odd), = documents.odd_ones_out(documents.read_workbook(documents.build_workbook([("S", rows)]))["S"])
    assert (column, odd) == ("B", [8])


def test_invented_figures_are_spotted_and_rounded_ones_are_not():
    missing = documents.unsupported_figures(
        "On October 22, 2026, section 3 of WR-001: 94.2% of 1,234 people, $5,000, up 17%.", [], {0.94245, 1234, 4999.6})
    assert missing == ["17%"]


@pytest.fixture
def cabinet():
    return Records(FolderShelf(COMPANIES / "consolidated-files"))


@pytest.mark.parametrize("query,file", [
    ("who counts for training terminated on leave", "Policies/Compliance Reporting Standard.docx"),
    ("when is the Q3 report due to the audit committee", "Audit Committee/2026 Meeting Calendar.pdf"),
    ("three quotes purchase over 5,000", "Policies/Vendor Management Policy.docx"),
    ("last quarter access reviews result", "Past Reports/Q2 2026 Compliance Report.docx"),
    ("condiments", "Policies/Refrigerator Policy.docx"),
])
def test_questions_find_the_right_document(cabinet, query, file):
    assert file in [p.file for p in cabinet.search(query)[:3]]


def test_every_sample_file_can_be_read(cabinet):
    assert len(cabinet.names()) == 14 and not cabinet.unreadable


def test_the_cabinet_notices_changes_and_survives_bad_files(tmp_path):
    (tmp_path / "Legal").mkdir()
    (tmp_path / "Legal/nda.md").write_text("# Term\nThe NDA lasts three years.")
    (tmp_path / "broken.xlsx").write_bytes(b"not a workbook")
    (tmp_path / "photo.png").write_bytes(b"\x89PNG")
    (tmp_path / ".secret.txt").write_text("hidden")
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("private")
    (tmp_path / "link.txt").symlink_to(outside)
    deck = io.BytesIO()
    with zipfile.ZipFile(deck, "w") as z:
        z.writestr("ppt/slides/slide1.xml", '<p:sld xmlns:p="p" xmlns:a="a"><a:p><a:r><a:t>Synergy targets</a:t></a:r></a:p></p:sld>')
    (tmp_path / "deck.pptx").write_bytes(deck.getvalue())
    cabinet = Records(FolderShelf(tmp_path))
    assert cabinet.names() == [CABINET + "Legal/nda.md", CABINET + "deck.pptx"]
    assert set(cabinet.unreadable) == {"broken.xlsx", "photo.png"}
    assert cabinet.search("synergy")[0].where == "slide 1"
    (tmp_path / "Legal/nda.md").write_text("The NDA lasts five years, on reflection.")
    cabinet.refresh()
    assert "five" in cabinet.search("nda years")[0].text


def test_agents_can_read_the_cabinet_but_not_write_to_it(building, cabinet):
    building.cabinet.__dict__.update(cabinet.__dict__)
    gary = building.desk("gary")
    assert "never rounded up" in gary.use("read_file", {"filename": "Filing Cabinet/Policies/Compliance Reporting Standard.docx"})
    assert "refrigerator" in gary.use("read_file", {"filename": "refrigerator policy.docx"}).lower()  # No need to know where it is.
    from boomer_clanks.forms import ToolError
    for tool, args in (("update_spreadsheet", {"filename": "Filing Cabinet/Procurement/Vendor Register.xlsx", "set_cells": [{"cell": "A1", "value": 1}]}),
                       ("create_document", {"filename": "Filing Cabinet/Policies/New.docx", "title": "x", "content": "x"})):
        with pytest.raises(ToolError):
            gary.use(tool, args)


def test_a_long_data_file_is_summarised_not_dumped(building):
    book = Workbook()
    book.active.append(["Id", "Cost"])
    for n in range(5000):
        book.active.append([n, n % 7])
    buffer = io.BytesIO()
    book.save(buffer)
    building.office.write_file("big.xlsx", buffer.getvalue())
    text = building.desk("gary").use("read_file", {"filename": "big.xlsx"})
    assert len(text) < 2000 and "5,000 rows" in text and "analyze_data" in text


def test_slips_a_small_model_made_on_its_first_day():
    """All from a real job done by qwen3.5 on a laptop."""
    table = tables.Table([str(h) for h in DATA[0]], DATA[1:])
    text = tables.analyze(table, ["Day by month"], [Measure(op="sum", column="C")], [F("B", "=", "a")])
    assert "Day by month | sum of C | rows" in text and "2026-01 | 10 | 1" in text and "2026-03 | 30" in text and "(blank)" in text
    assert 'put "Day by month" in group_by' in tables.analyze(table, ["Day"], [], [])
    assert "2026 Q1 | 60" in tables.analyze(table, ["day by quarter"], [Measure(op="sum", column="Amount")], [])
    assert forms.SendEmail(to='["Gary"]', subject="Hi", body='["not a list"]').model_dump(include={"to", "body"}) == {
        "to": ["Gary"], "body": '["not a list"]'}
    with pytest.raises(ValueError, match="Who has no dates"):
        tables.analyze(table, ["Who by month"], [], [])
    assert {documents.check_filename(n, ".xlsx") for n in ("S:/Total.xlsx", "S:\\Total", "S: drive/Total.xlsx")} == {"Total.xlsx"}
    assert documents.figures("July 2026 came to $12.50, up from June 2026. Paid on July 4, 2026.") == ["$12.50"]


def test_gary_bills_meetings_at_what_an_agent_costs(tmp_path, monkeypatch):
    """The stapler tracker's $0.001 an hour, estimated the way the benchmark does it."""
    tokens, agent_hours, warm = Counter(), [], set()

    class Metered(ScriptedBrain):
        def _count(self, desk, prompt, reply):
            instructions = bench._tokens(prompts.system_prompt(desk.agent, desk.company) + prompt)
            tools = bench._tokens(json.dumps(tool_definitions()))
            tokens["cache_write"] += instructions
            tokens["cache_read" if desk.now() in warm else "cache_write"] += tools
            tokens["output"] += bench._tokens(reply) + bench.THINKING_TOKENS
            warm.add(desk.now())
            return reply

        def speak(self, desk, event, thread):
            return self._count(desk, prompts.meeting_turn(event, thread, desk.notes()), super().speak(desk, event, thread))

        def minutes(self, desk, event, thread):
            agent_hours.append(len({who for who, _ in thread}) * (event.end - event.start).total_seconds() / 3600)
            return self._count(desk, prompts.minutes_request(event, thread), super().minutes(desk, event, thread))

    monkeypatch.setattr(cli, "ScriptedBrain", Metered)
    cli.main(["demo", "stapler", "--output", str(tmp_path)])
    assert sum(agent_hours) == 17.75
    assert bench._price(tokens, "claude-haiku-5-5") / 17.75 == pytest.approx(0.001, rel=0.1)
