"""Works out Excel formulas, so nobody signs a spreadsheet that has never been calculated.

Covers the functions office reports are made of. Anything else is refused when the file is saved, because a
number that could not be checked here should not go to a person.
"""

from __future__ import annotations

import math
import re
import statistics
from collections.abc import Callable
from datetime import date, datetime, timedelta
from functools import cached_property

from openpyxl.utils import column_index_from_string

Value = float | int | str | bool | date | None
Grid = list[list[Value]]

EPOCH = date(1899, 12, 30)
MAX_CELLS = 1_000_000


class FormulaError(Exception):
    """An error Excel would show in the cell, such as #DIV/0!."""


class Unsupported(Exception):
    """Excel might manage it. We cannot check it."""


# Excel 2010 and later store these under a prefix. Without it the cell shows #NAME?.
NEWER = {"XLOOKUP", "MAXIFS", "MINIFS", "IFS", "CONCAT", "TEXTJOIN"}
VOLATILE = {"TODAY", "NOW", "RAND", "RANDBETWEEN", "OFFSET"}

_SHEET = r"(?:(?:'(?:[^']|'')+'|[A-Za-z_][\w.]*)!)?"
_CELL = r"\$?[A-Za-z]{1,3}\$?[1-9]\d*"
_TOKEN = re.compile(rf"""\s*(?:
    (?P<string>"(?:[^"]|"")*")
  | (?P<range>{_SHEET}(?:{_CELL}:{_CELL}|\$?[A-Za-z]{{1,3}}:\$?[A-Za-z]{{1,3}}(?![\w(])|{_CELL}(?![\w(])))
  | (?P<number>\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+)
  | (?P<function>(?:_xlfn\.)?[A-Za-z][A-Za-z0-9.]*)(?=\s*\()
  | (?P<word>TRUE|FALSE)\b
  | (?P<op><>|<=|>=|[-+*/^&=<>%(),])
)""", re.X | re.I)


def tokenize(formula: str) -> list[tuple[str, str]]:
    tokens, at = [], 0
    text = formula.rstrip()
    while at < len(text):
        match = _TOKEN.match(text, at)
        if not match:
            raise Unsupported(f"cannot read {text[at:at + 20]!r}")
        tokens.append((match.lastgroup, match[match.lastgroup]))
        at = match.end()
    return tokens


def for_excel(formula: str) -> str:
    """Add the storage prefix to newer functions, outside of quoted text."""
    parts = re.split(r'("(?:[^"]|"")*")', formula)
    pattern = re.compile(rf"(?<![\w.])({'|'.join(NEWER)})(?=\s*\()", re.I)
    return "".join(p if i % 2 else pattern.sub(lambda m: f"_xlfn.{m[1].upper()}", p) for i, p in enumerate(parts))


# Coercion, the Excel way


def serial(value: date) -> float:
    if isinstance(value, datetime):
        return (value.date() - EPOCH).days + (value.hour * 3600 + value.minute * 60 + value.second) / 86400
    return float((value - EPOCH).days)


def number(value: Value) -> float:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, date):
        return serial(value)
    if value is None:
        return 0.0
    try:
        return float(value.replace(",", ""))
    except ValueError:
        raise FormulaError("#VALUE!") from None


def string(value: Value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value).upper()
    if isinstance(value, date):
        value = serial(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def truth(value: Value) -> bool:
    if isinstance(value, str):
        if value.upper() in ("TRUE", "FALSE"):
            return value.upper() == "TRUE"
        raise FormulaError("#VALUE!")
    return bool(number(value))


def as_date(value: Value) -> date:
    return value if isinstance(value, date) else EPOCH + timedelta(days=int(number(value)))


def single(value) -> Value:
    if isinstance(value, list):
        if len(value) == 1 and len(value[0]) == 1:
            return value[0][0]
        raise Unsupported("a range where one value belongs")
    return value


def row_by_row(apply, *values):
    """Excel's array arithmetic: single values stretch, ranges have to be the same shape."""
    shapes = {(len(v), len(v[0])) for v in values if isinstance(v, list)}
    if not shapes:
        return apply(*values)
    if len(shapes) > 1:
        raise FormulaError("#VALUE!")
    (rows, columns), = shapes
    return [[apply(*(v[r][c] if isinstance(v, list) else v for v in values)) for c in range(columns)] for r in range(rows)]


def flat(value) -> list[Value]:
    return [v for row in value for v in row] if isinstance(value, list) else [value]


def numbers(args) -> list[float]:
    """Numbers for SUM and friends: text and blanks inside a range are skipped, as Excel does."""
    found = []
    for arg in args:
        if isinstance(arg, list):
            found += [number(v) for v in flat(arg) if isinstance(v, int | float | date) and not isinstance(v, bool)]
        else:
            found.append(number(arg))
    return found


def compare(left: Value, op: str, right: Value) -> bool:
    def rank(v: Value):
        if isinstance(v, bool):
            return 2, v
        if isinstance(v, str):
            return 1, v.lower()
        return 0, number(v)

    if left is None:
        left = "" if isinstance(right, str) else 0
    if right is None:
        right = "" if isinstance(left, str) else 0
    a, b = rank(left), rank(right)
    return {"=": a == b, "<>": a != b, "<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]


def criterion(value: Value) -> Callable[[Value], bool]:
    """The little language inside COUNTIFS: ">5", "<>", "Over*", or a plain value."""
    if not isinstance(value, str):
        wanted = number(value)
        return lambda v: isinstance(v, int | float | date) and not isinstance(v, bool) and number(v) == wanted
    op, text = re.fullmatch(r"(<>|<=|>=|=|<|>)?(.*)", value, re.S).groups()
    try:
        wanted = float(text.replace(",", "")) if text else None
    except ValueError:
        wanted = None
    if wanted is not None:
        def numeric(v: Value) -> bool:
            if isinstance(v, str):
                try:
                    v = float(v)
                except ValueError:
                    return op == "<>"
            return v is not None and compare(number(v), op or "=", wanted) if op != "<>" else v is None or number(v) != wanted
        return numeric
    if op in ("<", ">", "<=", ">="):
        return lambda v: isinstance(v, str) and compare(v, op, text)
    if not text:
        if op == "<>":
            return lambda v: v is not None
        return lambda v: v is None or (v == "" and op is None)
    pattern = re.sub(r"~\\([*?])|\\([*?])", lambda m: f"\\{m[1]}" if m[1] else {"*": ".*", "?": "."}[m[2]], re.escape(text))
    match = re.compile(pattern, re.I | re.S).fullmatch
    if op == "<>":
        return lambda v: not (isinstance(v, str) and match(v))
    return lambda v: bool(match(string(v))) if isinstance(v, str | bool) else False


def _matching(args) -> list[int]:
    if len(args) % 2:
        raise FormulaError("#VALUE!")
    keep: list[int] | None = None
    size = len(flat(args[0]))
    for area, wanted in zip(args[::2], args[1::2], strict=True):
        cells, test = flat(area), criterion(single(wanted))
        if len(cells) != size:
            raise FormulaError("#VALUE!")
        keep = [i for i in (range(size) if keep is None else keep) if test(cells[i])]
    return keep or []


def _picked(area, where: list[int]) -> list[float]:
    cells = flat(area)
    if where and where[-1] >= len(cells):
        raise FormulaError("#VALUE!")
    return numbers([[[cells[i] for i in where]]])


def _average(values: list[float]) -> float:
    if not values:
        raise FormulaError("#DIV/0!")
    return math.fsum(values) / len(values)


def _round(value: float, digits: float, how=None) -> float:
    scale = 10 ** int(digits)
    scaled = abs(value) * scale
    # Nudged, so 2.675 rounds the way people and Excel expect instead of the way binary does.
    whole = how(round(scaled, 9)) if how else math.floor(round(scaled, 9) + 0.5)
    return math.copysign(whole / scale, value) if whole else 0.0


def _match(wanted: Value, area, mode: Value = 1) -> int:
    cells = flat(area)
    mode = int(number(mode))
    if mode == 0:
        test = criterion(wanted) if isinstance(wanted, str) and re.search(r"[*?]", wanted) else None
        for i, v in enumerate(cells):
            if v is not None and (test(v) if test else compare(v, "=", wanted)):
                return i
        raise FormulaError("#N/A")
    best = None
    for i, v in enumerate(cells):
        if v is not None and isinstance(v, str) == isinstance(wanted, str) and compare(v, "<=" if mode > 0 else ">=", wanted):
            best = i
    if best is None:
        raise FormulaError("#N/A")
    return best


def _vlookup(wanted, table: Grid, column, approximate=True):
    index = int(number(column))
    if not 1 <= index <= len(table[0]):
        raise FormulaError("#REF!")
    return table[_match(wanted, [[row[0]] for row in table], 1 if truth(approximate) else 0)][index - 1]


def _xlookup(wanted, keys, results, default=None):
    try:
        return flat(results)[_match(wanted, keys, 0)]
    except FormulaError:
        if default is None:
            raise
        return default


def _index(area: Grid, row, column=None):
    r, c = int(number(row)), int(number(column)) if column is not None else None
    if c is None:
        r, c = (1, r) if len(area) == 1 else (r, 1)
    if not (1 <= r <= len(area) and 1 <= c <= len(area[0])):
        raise FormulaError("#REF!")
    return area[r - 1][c - 1]


def _sumproduct(*areas) -> float:
    columns = [flat(a) for a in areas]
    if len({len(c) for c in columns}) != 1:
        raise FormulaError("#VALUE!")
    return math.fsum(math.prod(number(v) if isinstance(v, int | float | date) and not isinstance(v, bool) else 0.0 for v in row)
                     for row in zip(*columns, strict=True))


def _networkdays(start, end, holidays=None) -> float:
    a, b = as_date(start), as_date(end)
    off = {as_date(h) for h in flat(holidays)} if holidays else set()
    step = 1 if a <= b else -1
    days = (a + timedelta(days=i * step) for i in range(abs((b - a).days) + 1))
    return step * sum(d.weekday() < 5 and d not in off for d in days)


def _datedif(start, end, unit) -> float:
    a, b = as_date(start), as_date(end)
    if a > b:
        raise FormulaError("#NUM!")
    months = (b.year - a.year) * 12 + b.month - a.month - (b.day < a.day)
    return {"D": (b - a).days, "M": months, "Y": months // 12}[string(unit).upper()]


def _edate(start, months) -> date:
    d, total = as_date(start), int(number(months))
    year, month = divmod(d.year * 12 + d.month - 1 + total, 12)
    last = (date(year + (month == 11), (month + 1) % 12 + 1, 1) - timedelta(days=1)).day
    return date(year, month + 1, min(d.day, last))


def _pmt(rate, periods, present, future=0, due=0) -> float:
    r, n, pv, fv, when = map(number, (rate, periods, present, future, due))
    if not r:
        return -(pv + fv) / n
    growth = (1 + r) ** n
    return -(pv * growth + fv) * r / ((growth - 1) * (1 + r * when))


def _fv(rate, periods, payment, present=0, due=0) -> float:
    r, n, pmt, pv, when = map(number, (rate, periods, payment, present, due))
    growth = (1 + r) ** n
    return -(pv * growth + (pmt * (1 + r * when) * (growth - 1) / r if r else pmt * n))


def _pv(rate, periods, payment, future=0, due=0) -> float:
    r, n, pmt, fv, when = map(number, (rate, periods, payment, future, due))
    growth = (1 + r) ** n
    return -((pmt * (1 + r * when) * (growth - 1) / r if r else pmt * n) + fv) / growth


def _npv(rate, *flows) -> float:
    r = number(rate)
    return math.fsum(v / (1 + r) ** i for i, v in enumerate(numbers(flows), start=1))


def _text(value, pattern) -> str:
    pattern = string(pattern)
    if match := re.fullmatch(r"(\$?)(#,##)?0(\.(0+))?(%?)", pattern):
        amount = number(value) * (100 if match[5] else 1)
        digits = len(match[4] or "")
        return f"{match[1]}{_round(amount, digits):{',' if match[2] else ''}.{digits}f}{match[5]}"
    named = {"yyyy-mm-dd": "%Y-%m-%d", "mm/dd/yyyy": "%m/%d/%Y", "mmm yyyy": "%b %Y", "mmmm yyyy": "%B %Y", "yyyy": "%Y"}
    if pattern.lower() in named:
        return as_date(value).strftime(named[pattern.lower()])
    raise Unsupported(f"TEXT format {pattern!r}")


def _ends(values: list[float], pick) -> float:
    return pick(values) if values else 0.0


FUNCTIONS: dict[str, Callable] = {
    "SUM": lambda *a: math.fsum(numbers(a)),
    "AVERAGE": lambda *a: _average(numbers(a)),
    "MEDIAN": lambda *a: statistics.median(numbers(a) or [0]),
    "MIN": lambda *a: _ends(numbers(a), min),
    "MAX": lambda *a: _ends(numbers(a), max),
    "COUNT": lambda *a: len(numbers(a)),
    "COUNTA": lambda *a: sum(v is not None for x in a for v in flat(x)),
    "COUNTBLANK": lambda a: sum(v is None or v == "" for v in flat(a)),
    "COUNTIF": lambda *a: len(_matching(a)),
    "COUNTIFS": lambda *a: len(_matching(a)),
    "SUMIF": lambda area, test, total=None: math.fsum(_picked(area if total is None else total, _matching((area, test)))),
    "SUMIFS": lambda total, *a: math.fsum(_picked(total, _matching(a))),
    "AVERAGEIF": lambda area, test, total=None: _average(_picked(area if total is None else total, _matching((area, test)))),
    "AVERAGEIFS": lambda total, *a: _average(_picked(total, _matching(a))),
    "MAXIFS": lambda total, *a: _ends(_picked(total, _matching(a)), max),
    "MINIFS": lambda total, *a: _ends(_picked(total, _matching(a)), min),
    "SUMPRODUCT": _sumproduct,
    "ROUND": lambda v, d=0: _round(number(v), number(d)),
    "ROUNDUP": lambda v, d=0: _round(number(v), number(d), math.ceil),
    "ROUNDDOWN": lambda v, d=0: _round(number(v), number(d), math.floor),
    "INT": lambda v: math.floor(number(v)),
    "ABS": lambda v: abs(number(v)),
    "MOD": lambda a, b: number(a) % number(b) if number(b) else _raise("#DIV/0!"),
    "SQRT": lambda v: math.sqrt(number(v)) if number(v) >= 0 else _raise("#NUM!"),
    "AND": lambda *a: all(truth(v) for x in a for v in flat(x) if v is not None),
    "OR": lambda *a: any(truth(v) for x in a for v in flat(x) if v is not None),
    "NOT": lambda v: not truth(v),
    "ISBLANK": lambda v: v is None,
    "ISNUMBER": lambda v: isinstance(v, int | float | date) and not isinstance(v, bool),
    "VLOOKUP": _vlookup,
    "XLOOKUP": _xlookup,
    "MATCH": lambda wanted, area, mode=1: _match(wanted, area, mode) + 1,
    "INDEX": _index,
    "DATE": lambda y, m, d: _edate(date(int(number(y)), 1, 1), number(m) - 1) + timedelta(days=int(number(d)) - 1),
    "YEAR": lambda v: as_date(v).year,
    "MONTH": lambda v: as_date(v).month,
    "DAY": lambda v: as_date(v).day,
    "DAYS": lambda end, start: (as_date(end) - as_date(start)).days,
    "EDATE": _edate,
    "EOMONTH": lambda v, m: _edate(as_date(v).replace(day=1), number(m) + 1) - timedelta(days=1),
    "DATEDIF": _datedif,
    "NETWORKDAYS": _networkdays,
    "PMT": _pmt, "PV": _pv, "FV": _fv, "NPV": _npv,
    "CONCATENATE": lambda *a: "".join(string(v) for x in a for v in flat(x)),
    "CONCAT": lambda *a: "".join(string(v) for x in a for v in flat(x)),
    "TEXTJOIN": lambda sep, skip, *a: string(sep).join(
        string(v) for x in a for v in flat(x) if not (truth(skip) and v in (None, ""))),
    "LEFT": lambda v, n=1: string(v)[: int(number(n))],
    "RIGHT": lambda v, n=1: string(v)[-int(number(n)):] if number(n) else "",
    "MID": lambda v, start, n: string(v)[int(number(start)) - 1:][: int(number(n))],
    "LEN": lambda v: len(string(v)),
    "TRIM": lambda v: " ".join(string(v).split()),
    "UPPER": lambda v: string(v).upper(),
    "LOWER": lambda v: string(v).lower(),
    "TEXT": _text,
}
TAKES_RANGES = {  # The rest get single values.
    "SUM", "AVERAGE", "MEDIAN", "MIN", "MAX", "COUNT", "COUNTA", "COUNTBLANK", "COUNTIF", "COUNTIFS", "SUMIF", "SUMIFS",
    "AVERAGEIF", "AVERAGEIFS", "MAXIFS", "MINIFS", "SUMPRODUCT", "AND", "OR", "VLOOKUP", "XLOOKUP", "MATCH", "INDEX",
    "NETWORKDAYS", "NPV", "CONCATENATE", "CONCAT", "TEXTJOIN"}
LAZY = {"IF", "IFS", "IFERROR"}
SUPPORTED = sorted({*FUNCTIONS, *LAZY})


def _raise(code: str):
    raise FormulaError(code)


class Calculator:
    """Evaluates one openpyxl workbook, remembering every cell it has worked out."""

    def __init__(self, book) -> None:
        self.book = book
        self._cells: dict[tuple[str, int, int], Value | FormulaError | Unsupported] = {}
        self._open: set[tuple[str, int, int]] = set()

    @cached_property
    def _sheets(self) -> dict[str, object]:
        return {s.title.lower(): s for s in self.book.worksheets}

    def cell(self, sheet, row: int, column: int) -> Value:
        """The calculated value. Raises FormulaError or Unsupported."""
        if row > sheet.max_row or column > sheet.max_column:
            return None
        key = (sheet.title, row, column)
        if key not in self._cells:
            raw = sheet.cell(row, column).value
            if isinstance(raw, str) and raw.startswith("=") and len(raw) > 1:
                if key in self._open:
                    raise Unsupported("a circular reference")
                self._open.add(key)
                try:
                    result = single(_Parser(self, sheet, tokenize(raw[1:])).parse())
                    self._cells[key] = 0 if result is None else result
                except (FormulaError, Unsupported) as error:
                    self._cells[key] = error
                except (TypeError, ValueError, KeyError, IndexError, OverflowError, AttributeError):
                    self._cells[key] = FormulaError("#VALUE!")
                except ZeroDivisionError:
                    self._cells[key] = FormulaError("#DIV/0!")
                except RecursionError:
                    self._cells[key] = Unsupported("a chain of formulas that is too long")
                finally:
                    self._open.discard(key)
            else:
                self._cells[key] = raw
        value = self._cells[key]
        if isinstance(value, Exception):
            raise value
        return value

    def area(self, home, reference: str) -> Grid:
        name, _, cells = reference.rpartition("!")
        sheet = home
        if name:
            title = name[1:-1].replace("''", "'") if name.startswith("'") else name
            sheet = self._sheets.get(title.lower())
            if sheet is None:
                raise FormulaError("#REF!")
        first, _, last = cells.replace("$", "").partition(":")
        left, top = re.fullmatch(r"([A-Za-z]+)(\d*)", first).groups()
        right, bottom = re.fullmatch(r"([A-Za-z]+)(\d*)", last or first).groups()
        columns = sorted((column_index_from_string(left.upper()), column_index_from_string(right.upper())))
        rows = sorted((int(top or 1), int(bottom or sheet.max_row)))
        if not last:
            return [[self.cell(sheet, rows[0], columns[0])]]
        if not top:
            rows = [1, sheet.max_row]
        if (columns[1] - columns[0] + 1) * (min(rows[1], sheet.max_row) - rows[0] + 1) > MAX_CELLS:
            raise Unsupported("a range that large")
        # Past the last used row there is nothing but blanks.
        return [[self.cell(sheet, r, c) for c in range(columns[0], columns[1] + 1)]
                for r in range(rows[0], max(rows[0], min(rows[1], sheet.max_row)) + 1)]

    def problems(self) -> list[str]:
        """Every formula a person would open and frown at."""
        found = []
        for sheet in self.book.worksheets:
            for row in sheet.iter_rows():
                for c in row:
                    if isinstance(c.value, str) and c.value.startswith("="):
                        try:
                            self.cell(sheet, c.row, c.column)
                        except FormulaError as error:
                            found.append(f"{sheet.title}!{c.coordinate} {c.value} gives {error}")
                        except Unsupported as error:
                            found.append(f"{sheet.title}!{c.coordinate} {c.value} cannot be checked: {error}")
        return found


class _Parser:
    """Excel's grammar, evaluated as it is read. IF and IFERROR skip the branch they do not need."""

    def __init__(self, calculator: Calculator, sheet, tokens: list[tuple[str, str]]) -> None:
        self.calculator = calculator
        self.sheet = sheet
        self.tokens = tokens
        self.at = 0
        self.arrays = False
        """Inside SUMPRODUCT, the one place every version of Excel does arithmetic on whole ranges."""

    def parse(self):
        value = self.comparison()
        if self.at != len(self.tokens):
            raise Unsupported(f"unexpected {self.tokens[self.at][1]!r}")
        return value

    def peek(self) -> tuple[str, str]:
        return self.tokens[self.at] if self.at < len(self.tokens) else ("end", "")

    def take(self, *wanted: str) -> str | None:
        kind, text = self.peek()
        if kind == "op" and text in wanted:
            self.at += 1
            return text
        return None

    def expect(self, text: str) -> None:
        if not self.take(text):
            raise Unsupported(f"missing {text!r}")

    def _binary(self, below, ops: tuple[str, ...], apply):
        left = below()
        while op := self.take(*ops):
            right = below()
            if self.arrays:
                left = row_by_row(lambda a, b, op=op: apply(a, op, b), left, right)
            else:
                left = apply(single(left), op, single(right))
        return left

    def comparison(self):
        return self._binary(self.joined, ("=", "<>", "<=", ">=", "<", ">"), compare)

    def joined(self):
        return self._binary(self.sum, ("&",), lambda a, _, b: string(a) + string(b))

    def sum(self):
        return self._binary(self.product, ("+", "-"), lambda a, op, b: number(a) + (number(b) if op == "+" else -number(b)))

    def product(self):
        def apply(a, op, b):
            if op == "*":
                return number(a) * number(b)
            if not number(b):
                raise FormulaError("#DIV/0!")
            return number(a) / number(b)
        return self._binary(self.power, ("*", "/"), apply)

    def power(self):
        def apply(a, _, b):
            if abs(number(b)) > 1000:
                raise FormulaError("#NUM!")
            result = number(a) ** number(b)
            return result if isinstance(result, float) else _raise("#NUM!")
        return self._binary(self.unary, ("^",), apply)

    def unary(self):
        if op := self.take("-", "+"):
            value = self.unary() if self.arrays else single(self.unary())
            return row_by_row(lambda v: -number(v), value) if op == "-" else value
        value = self.atom()
        while self.take("%"):
            value = number(single(value)) / 100
        return value

    def atom(self):
        kind, text = self.peek()
        self.at += 1
        if kind == "number":
            return float(text) if "." in text or "e" in text.lower() else int(text)
        if kind == "string":
            return text[1:-1].replace('""', '"')
        if kind == "word":
            return text.upper() == "TRUE"
        if kind == "range":
            return self.calculator.area(self.sheet, text)
        if kind == "function":
            return self.function(text.upper().removeprefix("_XLFN."))
        if (kind, text) == ("op", "("):
            value = self.comparison()
            self.expect(")")
            return value
        raise Unsupported(f"unexpected {text!r}" if text else "an unfinished formula")

    def function(self, name: str):
        if name in VOLATILE:
            raise Unsupported(f"{name} changes every time the file is opened, so nobody could check it. Type the value in")
        if name not in FUNCTIONS and name not in LAZY:
            raise Unsupported(f"{name} is not one of the functions this office can check")
        self.expect("(")
        if name in LAZY:
            return self._lazy(name)
        args, outer = [], self.arrays
        self.arrays = name == "SUMPRODUCT" or (outer and name not in TAKES_RANGES)
        if not self.take(")"):
            while True:
                value = self.comparison() if self.peek() not in (("op", ","), ("op", ")")) else None
                args.append(value if name in TAKES_RANGES or self.arrays else single(value))
                if self.take(")"):
                    break
                self.expect(",")
        self.arrays = outer
        if outer and name not in TAKES_RANGES:
            return row_by_row(FUNCTIONS[name], *args)
        return FUNCTIONS[name](*args)

    def _skip(self) -> None:
        depth = 0
        while self.at < len(self.tokens):
            kind, text = self.tokens[self.at]
            if kind == "op":
                if depth == 0 and text in (",", ")"):
                    return
                depth += {"(": 1, ")": -1}.get(text, 0)
            self.at += 1

    def _close(self) -> None:
        while self.take(","):
            self._skip()
        self.expect(")")

    def _lazy(self, name: str):
        if self.arrays:
            raise Unsupported(f"{name} inside SUMPRODUCT")
        if name == "IFERROR":
            start = self.at
            try:
                value = single(self.comparison())
                self.expect(",")
                self._skip()
            except (FormulaError, ZeroDivisionError):
                self.at = start
                self._skip()
                self.expect(",")
                value = self.comparison()
            self._close()
            return value
        while True:
            chosen = truth(single(self.comparison()))
            self.expect(",")
            if chosen:
                value = self.comparison()
                self._close()
                return value
            self._skip()
            if not self.take(","):
                self.expect(")")
                return False if name == "IF" else _raise("#N/A")
            if name == "IF":
                value = self.comparison()
                self._close()
                return value

