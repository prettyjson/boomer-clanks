"""Rows and columns from a file, and the pivot table somebody always asks for.

The arithmetic happens here, not in a language model's head.
"""

from __future__ import annotations

import csv
import io
import math
import re
import statistics
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Literal

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from pydantic import BaseModel, ConfigDict, Field

from .formulas import Calculator, FormulaError, Unsupported

Value = str | int | float | bool | date | None
MAX_ROWS = 100_000
BLANK = "(blank)"


class Filter(BaseModel):
    """Keep the rows where this is true."""

    model_config = ConfigDict(extra="forbid")
    column: str
    op: Literal["=", "!=", ">", ">=", "<", "<=", "contains", "in", "blank", "not blank"]
    value: str | int | float | bool | list[str | int | float] | None = Field(
        default=None, description="Dates as YYYY-MM-DD. A list for `in`. Leave out for `blank` and `not blank`.")


class Measure(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["count", "sum", "average", "median", "min", "max", "distinct"]
    column: str | None = Field(default=None, description="Not needed for count.")


@dataclass
class Table:
    headers: list[str]
    rows: list[list[Value]]
    sheet: str = ""
    notes: list[str] = field(default_factory=list)
    repeats: int = 0
    """How many duplicates the whole file has. A smaller selection says how many of them are its own."""
    dropped: bool = False

    def remarks(self) -> list[str]:
        here = len(self.rows) - len({tuple(map(repr, row)) for row in self.rows})
        if self.dropped:
            about = f"{self.repeats} duplicate row{'s' if self.repeats != 1 else ''} left out."
        elif here:
            about = f"{here} row{'s are exact duplicates' if here > 1 else ' is an exact duplicate'} of another."
        elif self.repeats:
            about = "None of these rows is a duplicate. The duplicates in this file are in rows you filtered out."
        else:
            return self.notes
        return [*self.notes, about]

    def column(self, name: str) -> int:
        wanted = name.strip().lower()
        for index, header in enumerate(self.headers):
            if header.lower() == wanted:
                return index
        for index in range(len(self.headers)):
            if get_column_letter(index + 1).lower() == wanted:  # How read_file labels them, and how Excel does.
                return index
        raise ValueError(f"no column called {name!r}. Columns: {', '.join(self.headers)}")


def parse(text: str) -> Value:
    """A CSV cell as Excel would see it, except that codes with leading zeros stay codes."""
    text = text.strip()
    if not text:
        return None
    if match := re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})|(\d{1,2})/(\d{1,2})/(\d{4})", text):
        y, m, d, m2, d2, y2 = (int(g) if g else 0 for g in match.groups())
        try:
            return date(y or y2, m or m2, d or d2)
        except ValueError:
            return text
    if re.fullmatch(r"-?0\d+", text):
        return text
    if re.fullmatch(r"-?\$?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?|\(\$?[\d,]+(\.\d+)?\)", text):
        amount = float(re.sub(r"[$,()]", "", text)) * (-1 if text.startswith("(") else 1)
        return int(amount) if amount.is_integer() and "." not in text and abs(amount) < 1e15 else amount
    if re.fullmatch(r"-?\d+(\.\d+)?%", text):
        return float(text[:-1]) / 100
    return text


def load(content: bytes, name: str, sheet: str | None = None) -> Table:
    if name.lower().endswith(".csv"):
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("cp1252", errors="replace")
        try:
            dialect = csv.Sniffer().sniff(text[:4096], ",;\t|")
        except csv.Error:
            dialect = csv.excel
        rows: list[list[Value]] = [[parse(c) for c in row] for row in csv.reader(io.StringIO(text), dialect)]
        title = ""
    elif name.lower().endswith(".xlsx"):
        values = load_workbook(io.BytesIO(content), data_only=True)
        if sheet and sheet not in values.sheetnames:
            raise ValueError(f"no sheet called {sheet!r}. Sheets: {', '.join(values.sheetnames)}")
        title = sheet or values.sheetnames[0]
        rows = [[v.date() if isinstance(v, datetime) and not (v.hour or v.minute) else v for v in row]
                for row in values[title].iter_rows(values_only=True)]
        rows = _calculated(content, title, rows)
    else:
        raise ValueError("only .csv and .xlsx files have rows and columns")
    rows = [row for row in rows if any(v is not None for v in row)]
    # Some files open with a title. The header is the first row that fills most of the width.
    width = max((sum(v is not None for v in row) for row in rows), default=0)
    start = next((i for i, row in enumerate(rows) if sum(isinstance(v, str) for v in row) > width / 2), 0)
    if not rows or len(rows) == start + 1:
        raise ValueError(f"{name} has no rows of data")
    body = rows[start + 1:]
    if len(body) > MAX_ROWS:
        raise ValueError(f"{name} has {len(body):,} rows. The limit is {MAX_ROWS:,}.")
    headers, seen = [], set()
    for index, value in enumerate(rows[start]):
        header = str(value).strip() if value is not None else f"Column {index + 1}"
        while header.lower() in seen:
            header += " (2)"
        seen.add(header.lower())
        headers.append(header)
    body = [[*row[: len(headers)], *[None] * (len(headers) - len(row))] for row in body]
    table = Table(headers, body, title)
    if start:
        table.notes.append(f"The header is on row {start + 1}.")
    table.repeats = len(body) - len({tuple(map(repr, row)) for row in body})
    return table


def _calculated(content: bytes, title: str, rows: list[list[Value]]) -> list[list[Value]]:
    """Fill in formulas from files that were never opened in Excel, and so hold no saved values."""
    book = load_workbook(io.BytesIO(content))
    sheet, calculator = book[title], Calculator(book)
    for row in sheet.iter_rows():
        for cell in row:
            if cell.data_type == "f" and rows[cell.row - 1][cell.column - 1] is None:
                try:
                    rows[cell.row - 1][cell.column - 1] = calculator.cell(sheet, cell.row, cell.column)
                except (FormulaError, Unsupported):
                    pass
    return rows


def _test(rule: Filter):
    def same(value: Value):
        return value.strip().lower() if isinstance(value, str) else value

    wanted = rule.value
    if rule.op == "blank":
        return lambda v: v is None or v == ""
    if rule.op == "not blank":
        return lambda v: v not in (None, "")
    if wanted is None:
        raise ValueError(f"the filter on {rule.column!r} needs a value")
    if rule.op == "in":
        options = {same(parse(w) if isinstance(w, str) else w) for w in (wanted if isinstance(wanted, list) else [wanted])}
        return lambda v: same(v) in options
    if isinstance(wanted, list):
        raise ValueError("only `in` takes a list")
    if rule.op == "contains":
        return lambda v: v is not None and str(wanted).lower() in str(v).lower()
    target = same(parse(wanted) if isinstance(wanted, str) else wanted)
    if rule.op in ("=", "!="):
        return lambda v: (same(v) == target or str(same(v)) == str(target)) == (rule.op == "=")

    def ordered(value: Value) -> bool:
        if value is None or isinstance(value, str) != isinstance(target, str) or isinstance(value, date) != isinstance(target, date):
            return False  # A blank is neither before nor after anything.
        return {">": value > target, ">=": value >= target, "<": value < target, "<=": value <= target}[rule.op]
    return ordered


def keep(table: Table, filters: list[Filter]) -> Table:
    rows = table.rows
    for rule in filters:
        index, test = table.column(rule.column), _test(rule)
        rows = [row for row in rows if test(row[index])]
    return replace(table, rows=rows)


def without_duplicates(table: Table) -> Table:
    rows = list({tuple(map(repr, row)): row for row in reversed(table.rows)}.values())[::-1]
    return replace(table, rows=rows, repeats=len(table.rows) - len(rows), dropped=True)


def describe_filters(filters: list[Filter]) -> str:
    return " and ".join(f"{f.column} {f.op}" + (f" {f.value}" if f.value is not None else "") for f in filters)


def show(value: Value) -> str:
    if value is None:
        return BLANK
    if isinstance(value, float):
        return f"{round(value, 6):,}".removesuffix(".0")
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) >= 10_000:
        return f"{value:,}"
    return str(value)


def grouping(table: Table, asked: str) -> tuple[str, int, str]:
    """`Region`, or `Date by month`: a heading, which column, and the period if there is one."""
    period = re.fullmatch(r"(.+?) by (month|quarter|year)", asked.strip(), re.I)
    if not period or asked.strip().lower() in [h.lower() for h in table.headers]:
        index = table.column(asked)
        return table.headers[index], index, ""
    index = table.column(period[1])
    if not any(isinstance(row[index], date) for row in table.rows):
        raise ValueError(f"{table.headers[index]} has no dates in it")
    return f"{table.headers[index]} by {period[2].lower()}", index, period[2].lower()


def bucket(value: Value, period: str) -> str:
    if not period or not isinstance(value, date):
        return show(value)
    return {"month": f"{value:%Y-%m}", "quarter": f"{value.year} Q{(value.month + 2) // 3}", "year": f"{value.year}"}[period]


def analyze(table: Table, group_by: list[str], measures: list[Measure], filters: list[Filter],
            sort_by: str | None = None, limit: int = 50, drop_duplicates: bool = False) -> str:
    chosen = keep(table, filters)
    if drop_duplicates:
        chosen = without_duplicates(chosen)
    keys = [grouping(table, g) for g in group_by]
    names, columns = [], []
    for m in measures or [Measure(op="count")]:
        if m.op != "count" and not m.column:
            raise ValueError(f"{m.op} needs a column")
        names.append("count" if m.op == "count" and not m.column else f"{m.op} of {m.column}")
        columns.append((m.op, table.column(m.column) if m.column else None))
    if keys and ("count", None) not in columns:
        names.append("rows")  # So nobody has to count them by eye.
        columns.append(("count", None))
    skipped = [0] * len(columns)

    def work_out(rows: list[list[Value]], tally: bool = False) -> list[Value]:
        results: list[Value] = []
        for position, (op, index) in enumerate(columns):
            if op == "count":
                results.append(len(rows) if index is None else sum(r[index] not in (None, "") for r in rows))
                continue
            values = [r[index] for r in rows if r[index] not in (None, "")]
            if op == "distinct":
                results.append(len({v.lower() if isinstance(v, str) else v for v in values}))
                continue
            kinds = int | float | date if op in ("min", "max") else int | float
            usable = [v for v in values if isinstance(v, kinds) and not isinstance(v, bool)]
            if tally:
                skipped[position] = len(rows) - len(usable)
            if not usable:
                results.append(None)
            else:
                results.append({"sum": math.fsum, "average": lambda v: math.fsum(v) / len(v), "median": statistics.median,
                                "min": min, "max": max}[op](usable))
        return results

    total = work_out(chosen.rows, tally=True)
    lines = [f"{len(chosen.rows):,} of {len(table.rows):,} rows" + (f" where {describe_filters(filters)}." if filters else ".")]
    if keys:
        groups: dict[tuple, list[list[Value]]] = {}
        for row in chosen.rows:
            groups.setdefault(tuple(bucket(row[index], period) for _, index, period in keys), []).append(row)
        results = [(group, work_out(rows)) for group, rows in groups.items()]
        if sort_by:
            options = [n.lower() for n in names]
            if sort_by.lower() not in options:
                raise ValueError(f"cannot sort by {sort_by!r}. Choose one of: {', '.join(names)}")
            at = options.index(sort_by.lower())
            results.sort(key=lambda r: (r[1][at] is None, -(r[1][at] or 0) if isinstance(r[1][at], int | float) else 0, r[0]))
        else:
            results.sort(key=lambda r: r[0])
        lines.append(" | ".join([*(heading for heading, *_ in keys), *names]))
        lines += [" | ".join([*group, *map(show, values)]) for group, values in results[:limit]]
        if len(results) > limit:
            lines.append(f"... and {len(results) - limit} more groups, included in the total.")
        lines.append(" | ".join(["TOTAL", *[""] * (len(keys) - 1), *map(show, total)]))
    else:
        lines += [f"{name}: {show(value)}" for name, value in zip(names, total, strict=True)]
    if by_day := next((table.headers[index] for _, index, period in keys
                       if not period and any(isinstance(row[index], date) for row in chosen.rows)), None):
        lines.append(f"Note: to group by month, put \"{by_day} by month\" in group_by.")
    for (op, index), count in zip(columns, skipped, strict=True):
        if count:
            lines.append(f"Note: {count} of these rows {'has' if count == 1 else 'have'} no usable number in {table.headers[index]}, left out of the {op}.")
    return "\n".join([*lines, *(f"Note: {n}" for n in chosen.remarks())])


def outline(table: Table) -> str:
    """What is in each column, so nobody has to read ten thousand rows to find out."""
    lines = [f"{len(table.rows):,} rows"]
    for index, header in enumerate(table.headers):
        values = [row[index] for row in table.rows if row[index] not in (None, "")]
        blanks = len(table.rows) - len(values)
        distinct = {show(v) for v in values}
        if values and all(isinstance(v, int | float | date) and not isinstance(v, bool) for v in values) \
                and len({isinstance(v, date) for v in values}) == 1:
            about = f"{'dates' if isinstance(values[0], date) else 'numbers'} from {show(min(values))} to {show(max(values))}"
        elif len(distinct) <= 12:
            about = ", ".join(sorted(distinct))
        else:
            about = f"{len(distinct):,} different values, e.g. {', '.join(list(dict.fromkeys(map(show, values)))[:3])}"
        lines.append(f"- {get_column_letter(index + 1)}, {header}: {about}" + (f" ({blanks} blank)" if blanks else ""))
    return "\n".join([*lines, *table.remarks()])
