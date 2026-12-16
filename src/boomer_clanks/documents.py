"""Real .docx and .xlsx files, and just enough arithmetic to read one back."""

from __future__ import annotations

import bisect
import io
import itertools
import re
import zipfile
from collections import defaultdict
from collections.abc import Callable, Iterator
from datetime import date, datetime
from typing import Literal

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt
from docx.table import Table
from docx.text.paragraph import Paragraph
from lxml import etree
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .formulas import Calculator, FormulaError, Unsupported, for_excel, serial

Cell = str | int | float | bool | date | None

_FORBIDDEN_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]|^\.|\.$|^\s|\s$')
_FORBIDDEN_FORMULA = re.compile(
    r"WEBSERVICE|HYPERLINK|FILTERXML|\bIMAGE\b|\bRTD\b|\bCALL\b|REGISTER|\bEXEC\b|INDIRECT|\||\[|://|\\\\", re.I)

# Every save is a new file. This is an append-only log with optimistic concurrency control.
_VERSIONS = ["_v2", "_v3_FINAL", "_v4_FINAL_FINAL", "_v5_FINAL_USE_THIS_ONE", "_v6_FINAL_USE_THIS_ONE (2)"]


def without_drive(name: str) -> str:
    """Everybody writes S:\\Budget.xlsx sooner or later."""
    return re.sub(r"^\s*S:\s*(?:drive)?\s*[\\/]*\s*", "", name, flags=re.I).replace("\\", "/")


def check_filename(name: str, extension: str) -> str:
    name = without_drive(name)
    if not name.lower().endswith(extension):
        name += extension
    if _FORBIDDEN_NAME.search(name) or len(name) > 120:
        raise ValueError(f"{name!r} is not a usable file name")
    return name


def tidy_filename(name: str) -> str:
    """A name from somebody else's computer, made safe for ours."""
    stem, dot, extension = re.sub(r'[\\/:*?"<>|\x00-\x1f\s]+', " ", name).strip(" .").rpartition(".")
    return f"{stem[:100].strip(' .') or 'Attachment'}{dot}{extension}"


def next_version(name: str, taken: Callable[[str], bool]) -> str:
    """`Budget.xlsx` becomes `Budget_v2.xlsx`, then `Budget_v3_FINAL.xlsx`, and so on forever."""
    if not taken(name):
        return name
    stem, dot, extension = name.rpartition(".")
    for suffix in sorted(_VERSIONS, key=len, reverse=True):
        stem = stem.removesuffix(suffix)
    stem = re.sub(r"_v\d+_FINAL_PER_RON$", "", stem)
    candidates = itertools.chain(_VERSIONS, (f"_v{n}_FINAL_PER_RON" for n in itertools.count(7)))
    return next(c for s in candidates if not taken(c := f"{stem}{s}{dot}{extension}"))


def check_cell(value: Cell) -> Cell:
    if isinstance(value, str) and value.startswith("=") and _FORBIDDEN_FORMULA.search(value):
        raise ValueError(f"formula {value!r} reaches outside the workbook, which is not allowed")
    return value


# Excel

FORMATS = {"currency": "$#,##0.00", "percent": "0.0%", "number": "#,##0", "decimal": "#,##0.00", "date": "yyyy-mm-dd"}
Format = Literal["currency", "percent", "number", "decimal", "date"]


def build_workbook(sheets: list[tuple[str, list[list[Cell]]]], font: str = "Calibri",
                   formats: dict[str, dict[str, str]] | None = None) -> bytes:
    """`formats` maps a sheet title to {"C": "currency", "B7": "percent"}."""
    book = Workbook()
    book.remove(book.active)
    for title, rows in sheets:
        sheet = book.create_sheet(sheet_title(title))
        for row in rows:
            sheet.append([check_cell(v) for v in row])
        _format(sheet, font, (formats or {}).get(title, {}))
    return _save(book)


def sheet_title(title: str) -> str:
    return re.sub(r"[\\/*?:\[\]]", "-", title)[:31].strip("'") or "Sheet1"


def sheet_names(content: bytes) -> list[str]:
    return load_workbook(io.BytesIO(content), read_only=True).sheetnames


def edit_workbook(content: bytes, sheet: str | None, append: list[list[Cell]], cells: dict[str, Cell],
                  font: str = "Calibri", formats: dict[str, str] | None = None) -> bytes:
    book = load_workbook(io.BytesIO(content))
    if sheet and sheet not in book.sheetnames:
        raise ValueError(f"no sheet called {sheet!r}. Sheets: {', '.join(book.sheetnames)}")
    target = book[sheet] if sheet else book.worksheets[0]
    for ref, value in cells.items():
        if not re.fullmatch(r"[A-Za-z]{1,3}[1-9]\d{0,5}", ref):
            raise ValueError(f"{ref!r} is not a cell")
        target[ref.upper()] = check_cell(value)
    for row in append:
        target.append([check_cell(v) for v in row])
    _format(target, font, formats or {})
    return _save(book)


def _format(sheet, font: str, formats: dict[str, str]) -> None:
    yellow = PatternFill("solid", fgColor="FFFF00")
    plain, bold = Font(name=font, size=11), Font(name=font, size=11, bold=True)
    styles = {}
    for where, kind in formats.items():
        if not re.fullmatch(r"[A-Za-z]{1,3}([1-9]\d{0,5})?", where):
            raise ValueError(f"{where!r} is not a column or a cell")
        styles[where.upper()] = FORMATS[kind]
    widths: dict[int, int] = {}
    for row in sheet.iter_rows():
        for cell in row:
            cell.font = bold if cell.row == 1 else plain
            if cell.value is None:
                continue
            if cell.row == 1:
                cell.fill = yellow
                cell.alignment = Alignment(wrap_text=True, vertical="top")
            elif style := styles.get(cell.coordinate) or styles.get(cell.column_letter):
                cell.number_format = style
            elif isinstance(cell.value, date):
                cell.number_format = FORMATS["date"]
            if cell.data_type != "f":
                widths[cell.column] = max(widths.get(cell.column, 0), len(str(cell.value)))
    for column in range(1, sheet.max_column + 1):
        sheet.column_dimensions[get_column_letter(column)].width = min(max(widths.get(column, 0) + 2, 12), 60)
    sheet.freeze_panes = "A2"


def _save(book: Workbook) -> bytes:
    """Refuses a workbook with a broken formula, and stores each result beside its formula.

    Without the stored results, Protected View, phones and email previews show blanks where the totals should be.
    """
    calculator = Calculator(book)
    if problems := calculator.problems():
        raise ValueError("not saved, because these formulas need fixing: " + "; ".join(problems[:8])
                         + (f"; and {len(problems) - 8} more" if len(problems) > 8 else ""))
    results = []
    for sheet in book.worksheets:
        cells = {}
        for row in sheet.iter_rows():
            for cell in row:
                if cell.data_type == "f":
                    cells[cell.coordinate] = _settle(calculator.cell(sheet, cell.row, cell.column))
                    cell.value = for_excel(cell.value)
        results.append(cells)
    book.calculation.fullCalcOnLoad = True
    buffer, finished = io.BytesIO(), io.BytesIO()
    book.save(buffer)
    with zipfile.ZipFile(buffer) as before, zipfile.ZipFile(finished, "w", zipfile.ZIP_DEFLATED) as after:
        for item in before.infolist():
            data = before.read(item)
            match = re.fullmatch(r"xl/worksheets/sheet(\d+)\.xml", item.filename)
            if match and results[int(match[1]) - 1]:
                data = _store_results(data, results[int(match[1]) - 1])
            after.writestr(item, data)
    return finished.getvalue()


def _store_results(xml: bytes, results: dict[str, Cell]) -> bytes:
    root = etree.fromstring(xml)
    for cell in root.iter(f"{{{root.nsmap[None]}}}c"):
        if cell.get("r") not in results:
            continue
        value = results[cell.get("r")]
        holder = cell.find("{*}v")
        if holder is None:
            holder = etree.SubElement(cell, f"{{{root.nsmap[None]}}}v")
        cell.attrib.pop("t", None)
        if isinstance(value, bool):
            cell.set("t", "b")
            holder.text = str(int(value))
        elif isinstance(value, str):
            cell.set("t", "str")
            holder.text = value
        else:
            holder.text = repr(serial(value) if isinstance(value, date) else value)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _settle(value: Cell) -> Cell:
    """Drop the dust that binary arithmetic leaves after the tenth decimal."""
    if isinstance(value, float):
        value = round(value, 10)
        return int(value) if value.is_integer() and abs(value) < 1e15 else value
    return value


def read_workbook(content: bytes) -> dict[str, list[list[tuple[Cell, str | None]]]]:
    """Each cell as (value, formula), using the stored result when there is one."""
    book, stored = load_workbook(io.BytesIO(content)), load_workbook(io.BytesIO(content), data_only=True)
    calculator = Calculator(book)

    def read(sheet, cell) -> tuple[Cell, str | None]:
        if cell.data_type != "f":
            return cell.value, None
        formula = str(cell.value).replace("_xlfn.", "")
        value = stored[sheet.title][cell.coordinate].value
        if value is None:
            try:
                value = calculator.cell(sheet, cell.row, cell.column)
            except (FormulaError, Unsupported):
                value = formula
        return _settle(value), formula

    return {s.title: [[read(s, c) for c in row] for row in s.iter_rows()] for s in book.worksheets}


def shown_workbook(content: bytes, limit: int = 250) -> dict[str, list[list[tuple[str, str | None]]]]:
    """Each cell as (what Excel would display, formula), for the first rows of every sheet."""
    book = load_workbook(io.BytesIO(content))

    def display(value: Cell, style: str) -> Cell:
        if isinstance(value, datetime | date):
            return f"{value:%Y-%m-%d}"
        if isinstance(value, int | float) and not isinstance(value, bool) and style != "General":
            digits = len(match[1]) if (match := re.search(r"\.(0+)", style)) else 0
            if style.endswith("%"):
                return f"{value:.{digits}%}"
            return f"{'$' if '$' in style else ''}{value:{',' if ',' in style else ''}.{digits}f}"
        return value

    shown = {}
    for title, rows in read_workbook(content).items():
        sheet = book[title]
        shown[title] = [[(display(v, sheet.cell(r, c).number_format), f) for c, (v, f) in enumerate(row, start=1)]
                        for r, row in enumerate(rows[:limit], start=1)]
        if len(rows) > limit:
            shown[title].append([(f"({len(rows) - limit:,} more rows in the file)", None)])
    return shown


def workbook_text(content: bytes) -> str:
    return "\n".join(f"[Sheet: {title}]\n{rows_text(rows)}" for title, rows in read_workbook(content).items())


def rows_text(rows: list[list[tuple[Cell, str | None]]]) -> str:
    return "\n".join(
        f"{number}: " + " | ".join("" if v is None else f"{_show(v)} ({f})" if f and f != v else _show(v) for v, f in row)
        for number, row in enumerate(rows, start=1))


def odd_ones_out(rows: list[list[tuple[Cell, str | None]]]) -> list[tuple[str, list[int]]]:
    """Cells that break the pattern of a filled-down column, where overrides like to hide."""
    found = []
    for column in range(max(map(len, rows), default=0)):
        patterns: dict[str, list[int]] = defaultdict(list)
        for number, row in enumerate(rows[1:], start=2):
            value, formula = row[column] if column < len(row) else (None, None)
            pattern = re.sub(rf"(?<=[A-Za-z]){number}\b", "#", formula) if formula else "" if value is None else "typed"
            patterns[pattern].append(number)
        usual = max(patterns, key=lambda p: len(patterns[p]), default="")
        odd = sorted(n for p, numbers in patterns.items() if p != usual for n in numbers)
        if usual.startswith("=") and len(patterns[usual]) >= 10 and odd:
            found.append((get_column_letter(column + 1), odd))
    return found


def _show(value: Cell) -> str:
    return value.date().isoformat() if isinstance(value, datetime) else str(value)


def calculated(content: bytes) -> str:
    """The results of every formula, for the person who just wrote them."""
    lines = []
    for title, rows in read_workbook(content).items():
        if sum(any(f for _, f in row) for row in rows) > 60:
            lines.append(f"{title}: calculated columns filled in, no errors.")
            continue
        for number, row in enumerate(rows, start=1):
            found = [f"{get_column_letter(i)}{number}={_show(v)}" for i, (v, f) in enumerate(row, start=1) if f]
            if found:
                label = next((str(v) for v, f in row if isinstance(v, str) and not f), "")
                lines.append(f"{title}, {label or f'row {number}'}: " + ", ".join(found))
    return "\n".join(lines[:60]) + (f"\n... and {len(lines) - 60} more rows of formulas" if len(lines) > 60 else "")


# Word


def build_document(title: str, text: str, author: str, company: str, font: str = "Calibri", by_agent: bool = True) -> bytes:
    """Light markdown in (#, ##, -, | tables |), Word document out."""
    doc = Document()
    doc.core_properties.author = author
    doc.core_properties.title = title
    for style in ("Normal", "Title", "Heading 1", "Heading 2", "List Bullet"):
        doc.styles[style].font.name = font
        fonts = doc.styles[style].element.get_or_add_rPr().get_or_add_rFonts()
        for attribute in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
            fonts.set(qn(attribute), font)
        for attribute in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
            fonts.attrib.pop(qn(attribute), None)
    doc.styles["Normal"].font.size = Pt(11)
    doc.sections[0].header.paragraphs[0].text = f"{company}  |  INTERNAL USE ONLY"
    doc.sections[0].footer.paragraphs[0].text = f"Prepared by {author}{' (AI agent)' if by_agent else ''}. Please consider the environment before printing this document."
    doc.add_heading(title, level=0)
    table: list[list[str]] = []

    def flush() -> None:
        if not table:
            return
        width = max(len(r) for r in table)
        grid = doc.add_table(rows=0, cols=width, style="Table Grid")
        for number, row in enumerate(table):
            for cell, value in zip(grid.add_row().cells, [*row, *[""] * (width - len(row))], strict=True):
                cell.paragraphs[0].add_run(value).bold = number == 0
        table.clear()

    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("|") and line.endswith("|") and len(line) > 1:
            cells = [c.strip() for c in line.strip("|").split("|")]
            if not all(re.fullmatch(r":?-+:?", c) for c in cells):
                table.append(cells)
            continue
        flush()
        if not line:
            continue
        if line.startswith("## "):
            doc.add_heading(line[3:], level=2)
        elif line.startswith("# "):
            doc.add_heading(line[2:], level=1)
        elif line.startswith(("- ", "* ")):
            _runs(doc.add_paragraph(style="List Bullet"), line[2:])
        else:
            _runs(doc.add_paragraph(), line)
    flush()
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


PLACEHOLDER = re.compile(r"\b(TBD|TODO|TKTK|XXX?|lorem ipsum)\b|\[(insert|placeholder|name|date|number|amount)[^\]]*\]", re.I)
# Dates, versions, request numbers and section numbers are not figures anybody calculated.
_NOT_FIGURES = re.compile(
    r"\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4}|WR-\d+\S*|\bQ[1-4]\b|\bFY\s?\d+|[A-Za-z]+-?\d[\w-]*|"
    r"(?:section|policy|page|item|table|clause|step|version|no\.|§)\s*\d[\d.]*|"
    r"(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2}\b(?:,\s*\d{4})?|"
    r"\b(?:19|20)\d{2}\b|\b\d{1,2}:\d{2}\b", re.I)


def figures(text: str) -> list[str]:
    """Numbers in prose that somebody must have counted or calculated."""
    cleaned = _NOT_FIGURES.sub(" ", re.sub(r"\[[^\]]*\.(?:xlsx|csv|docx|pdf|pptx|txt|md)\]", " ", text))
    return list(dict.fromkeys(m[0].strip() for m in re.finditer(r"\$?\d[\d,]*(?:\.\d+)?%?", cleaned)))


def unsupported_figures(text: str, sources: list[str], numbers: set[float]) -> list[str]:
    """Figures that appear in none of the sources, allowing for rounding and for percentages stored as fractions."""
    known = set(numbers)
    for source in sources:
        for found in re.findall(r"-?\d[\d,]*(?:\.\d+)?", source):
            try:
                known.add(abs(float(found.replace(",", ""))))
            except ValueError:
                continue
    ordered = sorted(known)

    def near(value: float, slack: float) -> bool:
        at = bisect.bisect_left(ordered, value - slack)
        return at < len(ordered) and ordered[at] <= value + slack

    missing = []
    for figure in figures(text):
        bare = figure.strip("$%").replace(",", "")
        value, digits = float(bare), len(bare.partition(".")[2])
        slack = 0.5 * 10 ** -digits + 1e-9
        if value <= 1 and not digits:
            continue
        if not (near(value, slack) or (figure.endswith("%") and near(value / 100, slack / 100))):
            missing.append(figure)
    return missing


def plain_text(text: str) -> str:
    """The same light markdown, for the body of an email."""
    lines: list[str] = []
    in_table = False
    for raw in text.splitlines():
        line = raw.strip().replace("**", "")
        if line.startswith("|") and line.endswith("|") and len(line) > 1:
            cells = [c.strip() for c in line.strip("|").split("|")]
            if in_table and not all(re.fullmatch(r":?-+:?", c) for c in cells):
                lines.append("- " + ", ".join(c for c in cells if c))
            in_table = True  # The first row is the header.
            continue
        in_table = False
        lines.append(line.lstrip("#").strip().upper() if line.startswith("#") else line)
    return "\n".join(lines).strip()


def _runs(paragraph: Paragraph, text: str) -> None:
    for index, part in enumerate(re.split(r"\*\*(.+?)\*\*", text)):
        if part:
            paragraph.add_run(part).bold = bool(index % 2)


def read_document(content: bytes) -> Iterator[tuple[str, str | list[list[str]]]]:
    """Yields ("title" | "h1" | "h2" | "bullet" | "p", text) and ("table", rows)."""
    kinds = {"Title": "title", "Heading 1": "h1", "Heading 2": "h2", "List Bullet": "bullet"}
    for block in Document(io.BytesIO(content)).iter_inner_content():
        if isinstance(block, Table):
            yield "table", [[c.text for c in row.cells] for row in block.rows]
        elif block.text.strip():
            yield kinds.get(block.style.name, "p"), block.text


def document_text(content: bytes) -> str:
    marks = {"title": "", "h1": "# ", "h2": "## ", "bullet": "- ", "p": ""}
    lines = []
    for kind, value in read_document(content):
        if kind == "table":
            lines += ["| " + " | ".join(row) + " |" for row in value]
        else:
            lines.append(marks[kind] + value)
    return "\n".join(lines)
