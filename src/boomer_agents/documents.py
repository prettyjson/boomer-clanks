"""Real .docx and .xlsx files, and just enough arithmetic to read one back."""

from __future__ import annotations

import ast
import io
import itertools
import operator
import re
from collections.abc import Callable, Iterator

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt
from docx.table import Table
from docx.text.paragraph import Paragraph
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter, range_boundaries

Cell = str | int | float | bool | None

_FORBIDDEN_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]|^\.|\.$|^\s|\s$')
_FORBIDDEN_FORMULA = re.compile(
    r"WEBSERVICE|HYPERLINK|FILTERXML|\bIMAGE\b|\bRTD\b|\bCALL\b|REGISTER|\bEXEC\b|INDIRECT|\||\[|://|\\\\", re.I)

# Every save is a new file. This is an append-only log with optimistic concurrency control.
_VERSIONS = ["_v2", "_v3_FINAL", "_v4_FINAL_FINAL", "_v5_FINAL_USE_THIS_ONE", "_v6_FINAL_USE_THIS_ONE (2)"]


def check_filename(name: str, extension: str) -> str:
    if not name.lower().endswith(extension):
        name += extension
    if _FORBIDDEN_NAME.search(name) or len(name) > 120:
        raise ValueError(f"{name!r} is not a usable file name")
    return name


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


def build_workbook(sheets: list[tuple[str, list[list[Cell]]]], font: str = "Calibri") -> bytes:
    book = Workbook()
    book.remove(book.active)
    for title, rows in sheets:
        sheet = book.create_sheet(re.sub(r"[\\/*?:\[\]]", "-", title)[:31] or "Sheet1")
        for row in rows:
            sheet.append([check_cell(v) for v in row])
        _format(sheet, font)
    return _save(book)


def edit_workbook(content: bytes, sheet: str | None, append: list[list[Cell]], cells: dict[str, Cell],
                  font: str = "Calibri") -> bytes:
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
    _format(target, font)
    return _save(book)


def _format(sheet, font: str) -> None:
    yellow = PatternFill("solid", fgColor="FFFF00")
    for row in sheet.iter_rows():
        for cell in row:
            cell.font = Font(name=font, size=11, bold=cell.row == 1)
            if cell.row == 1 and cell.value is not None:
                cell.fill = yellow
                cell.alignment = Alignment(wrap_text=True, vertical="top")
    for index, column in enumerate(sheet.iter_cols(), start=1):
        longest = max((len(str(c.value)) for c in column if c.value is not None), default=8)
        sheet.column_dimensions[get_column_letter(index)].width = min(max(longest + 2, 10), 60)
    sheet.freeze_panes = "A2"


def _save(book: Workbook) -> bytes:
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def read_workbook(content: bytes) -> dict[str, list[list[tuple[Cell, str | None]]]]:
    """Each cell as (value, formula). A formula too fancy to work out has itself as its value."""
    book = load_workbook(io.BytesIO(content))
    return {
        sheet.title: [[_evaluate(sheet, c.coordinate) for c in row] for row in sheet.iter_rows()]
        for sheet in book.worksheets
    }


_OPERATORS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.USub: operator.neg, ast.UAdd: operator.pos,
}
_FUNCTIONS = {
    "SUM": sum, "MIN": min, "MAX": max, "COUNT": len, "AVERAGE": lambda v: sum(v) / len(v),
}


def _evaluate(sheet, ref: str, seen: frozenset[str] = frozenset()) -> tuple[Cell, str | None]:
    value = sheet[ref].value
    if not (isinstance(value, str) and value.startswith("=")):
        return value, None
    try:
        if ref in seen:
            raise ValueError("circular reference")
        return round(_solve(sheet, value[1:], seen | {ref}), 10), value
    except (ValueError, SyntaxError, TypeError, ZeroDivisionError, RecursionError):
        return value, value


def _solve(sheet, formula: str, seen: frozenset[str]) -> float:
    values: dict[str, list[float]] = {}

    def capture(match: re.Match) -> str:
        key = f"_r{len(values)}"
        first, last = match["first"].replace("$", ""), (match["last"] or "").replace("$", "")
        if last:
            left, top, right, bottom = range_boundaries(f"{first}:{last}")
            if (right - left + 1) * (bottom - top + 1) > 10_000:
                raise ValueError("range too large")
            refs = [f"{get_column_letter(c)}{r}" for r in range(top, bottom + 1) for c in range(left, right + 1)]
        else:
            refs = [first]
        found = [_evaluate(sheet, r, seen)[0] for r in refs]
        numbers = [v for v in found if isinstance(v, int | float) and not isinstance(v, bool)]
        if not last and not numbers:
            if found[0] is not None:
                raise ValueError("not a number")
            numbers = [0]
        values[key] = numbers
        return key

    text = re.sub(r"(?P<first>\$?[A-Z]{1,3}\$?\d+)(?::(?P<last>\$?[A-Z]{1,3}\$?\d+))?", capture, formula)

    def visit(node) -> float | list[float]:
        match node:
            case ast.Expression(body=body):
                return visit(body)
            case ast.Constant(value=int() | float() as number):
                return number
            case ast.Name(id=name) if name in values:
                return values[name][0] if len(values[name]) == 1 else values[name]
            case ast.BinOp(left=left, op=op, right=right) if type(op) in _OPERATORS:
                return _OPERATORS[type(op)](visit(left), visit(right))
            case ast.UnaryOp(op=op, operand=operand) if type(op) in _OPERATORS:
                return _OPERATORS[type(op)](visit(operand))
            case ast.Call(func=ast.Name(id=name), args=args) if name.upper() in _FUNCTIONS:
                flat: list[float] = []
                for arg in args:
                    result = visit(arg)
                    flat.extend(result if isinstance(result, list) else [result])
                return _FUNCTIONS[name.upper()](flat)
        raise ValueError("unsupported formula")

    result = visit(ast.parse(text, mode="eval"))
    if isinstance(result, list):
        raise ValueError("a range is not a number")
    return result


def workbook_text(content: bytes) -> str:
    lines = []
    for title, rows in read_workbook(content).items():
        lines.append(f"[Sheet: {title}]")
        for number, row in enumerate(rows, start=1):
            shown = ["" if v is None else f"{v} ({f})" if f and f != v else str(v) for v, f in row]
            lines.append(f"{number}: " + " | ".join(shown))
    return "\n".join(lines)


# Word


def build_document(title: str, text: str, author: str, company: str, font: str = "Calibri") -> bytes:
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
    doc.sections[0].footer.paragraphs[0].text = f"Prepared by {author} (AI agent). Please consider the environment before printing this document."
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
