import io

import pytest
from docx import Document
from openpyxl import load_workbook

from boomer_clanks import documents


def test_workbook_round_trip_works_out_the_formulas():
    rows = [["Item", "Qty", "Cost", "Total"], ["Stapler", 2, 19.99, "=B2*C2"], ["Tape", 1, 3, "=B3*C3"],
            ["TOTAL", None, None, "=SUM(D2:D3)"], ["Avg", None, None, "=ROUND(AVERAGE(D2:D3),2)"],
            ["Tax", None, None, "=SUM($D$2:$D$3)*0.1"]]
    read = documents.read_workbook(documents.build_workbook([("Summary", rows)]))["Summary"]
    assert [row[3][0] for row in read[1:]] == [39.98, 3, 42.98, 21.49, pytest.approx(4.298)]


@pytest.mark.parametrize("rows", [[["=A2"], ["=A1"]], [["=__import__('os')"]], [["=1/0"]], [["=2**9999"]], [["=TODAY()"]],
                                  [["=VLOOKUP(1,B1:C2,2,FALSE)"]], [["=Missing!A1"]]])
def test_a_workbook_with_a_formula_nobody_could_trust_is_not_saved(rows):
    with pytest.raises(ValueError, match="A1"):
        documents.build_workbook([("S", rows)])


def test_editing_keeps_the_rest():
    book = documents.build_workbook([("One", [["a", "b"], [1, 2]]), ("Two", [["keep"]])])
    edited = load_workbook(io.BytesIO(documents.edit_workbook(book, "One", [[3, 4]], {"b2": 9})))
    assert [[c.value for c in row] for row in edited["One"]] == [["a", "b"], [1, 9], [3, 4]]
    assert edited["Two"]["A1"].value == "keep"
    with pytest.raises(ValueError, match="no sheet"):
        documents.edit_workbook(book, "Three", [[1]], {})


def test_document_has_structure_the_font_and_says_who_wrote_it():
    text = "# Why\nBecause **reasons**.\n- one\n- two\n| A | B |\n|---|---|\n| 1 | 2 |"
    content = documents.build_document("Memo", text, "Barb Tillman", "Acme", "Comic Sans MS")
    assert list(documents.read_document(content)) == [
        ("title", "Memo"), ("h1", "Why"), ("p", "Because reasons."), ("bullet", "one"), ("bullet", "two"),
        ("table", [["A", "B"], ["1", "2"]])]
    doc = Document(io.BytesIO(content))
    assert doc.styles["Normal"].font.name == "Comic Sans MS"
    assert "AI agent" in doc.sections[0].footer.paragraphs[0].text


def test_minutes_read_like_an_email():
    text = "# Decisions\n- Use **the** stapler\n\n| Owner | Action |\n|---|---|\n| Tyler | Walk it over |"
    assert documents.plain_text(text) == "DECISIONS\n- Use the stapler\n\n- Tyler, Walk it over"
