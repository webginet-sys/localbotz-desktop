"""Excel / Word OOXML core for LocalBotz — stdlib only (zip + XML).

No openpyxl / python-docx dependency: the sidecar ships as a PyInstaller
binary built from stdlib-only sources (see localbotz_sidecar.spec), so
.xlsx/.docx reading and writing is done directly over the OOXML zip.

Data model (JSON-friendly, what the /library/docs/* routes exchange):

Workbook  {"sheets": [Sheet, ...]}
Sheet     {"name": str, "rows": [[Cell, ...], ...],
           "merged_cells": ["A1:B1", ...], "column_widths": {"A": 24}}
Cell      plain value (str / int / float / bool / None) or a dict:
          {"value": ..., "formula": "SUM(A1:A3)" (no leading '='),
           "bold": True, "italic": True, "fill": "#DCE6F1",
           "font_color": "#1F3864", "font_size": 11,
           "number_format": "#,##0.00", "alignment": "center"}
          On write, a plain string starting with "=" is a formula.
          On read, a cell is only a dict when it carries a formula or a
          non-default style; plain values stay plain.

Document  {"blocks": [Block, ...], "images": [...], "hyperlinks": [...]}
Block     {"type": "paragraph", "style": "Heading1"|"Normal"|...,
           "heading_level": 1|None, "text": str,
           "runs": [{"text","bold","italic","underline","hyperlink"}],
           "list": {"kind": "bullet"|"number", "level": 0} | None}
          {"type": "table", "header": bool,
           "rows": [[{"text": str, "paragraphs": [Block, ...]}]]}
          On write, a plain string block is a Normal paragraph and a
          table row cell may be a plain string.

Agent helpers never write files: they return a draft plus
{"requires_approval": True, "applied": False}; approval is the UI's job.
``chat_fn`` is injectable: callable(prompt: str) -> str (a dict reply
with "content"/"text" is also accepted). Without one, deterministic
local fallbacks are used so the features still work offline.
"""

from __future__ import annotations

import base64
import copy
import csv
import io
import mimetypes
import re
import shutil
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from xml.etree import ElementTree as ET

__all__ = [
    "OfficeDocsError",
    "read_xlsx", "write_xlsx", "read_csv", "write_csv", "parse_csv",
    "rows_to_csv", "evaluate_sheet", "evaluate_workbook", "evaluate_formula",
    "set_cell", "get_cell", "cell_ref", "parse_ref",
    "read_docx", "write_docx", "document_text",
    "list_templates", "word_template", "create_word_template",
    "excel_template", "create_excel_template",
    "sales_report_workbook", "quotation_items_workbook",
    "summarize_sheet", "clean_data", "draft_document",
    "rewrite_document", "summarize_document",
    "sheet_to_items", "sheet_to_sales", "backup_file",
]


class OfficeDocsError(ValueError):
    """Raised for unreadable / unsupported office files or bad input."""


# ------------------------------------------------------------------ utils

def _local(tag):
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _children(el, name=None):
    if el is None:
        return []
    return [c for c in el if name is None or _local(c.tag) == name]


def _child(el, name):
    for c in _children(el, name):
        return c
    return None


def _find_path(el, *names):
    for name in names:
        el = _child(el, name)
        if el is None:
            return None
    return el


def _attr(el, name, default=None):
    """Attribute lookup ignoring namespace (r:id, w:val, plain id...)."""
    if el is None:
        return default
    for key, val in el.attrib.items():
        if _local(key) == name:
            return val
    return default


def _esc_text(value):
    return "" if value is None else str(value)


def _num(value):
    """float(value) or None; bools are not numbers here."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip().replace(",", ""))
    except (TypeError, ValueError):
        return None


def _tidy_number(value):
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e15:
        return int(value)
    return value


def _open_zip(path, kind):
    p = Path(path)
    if not p.is_file():
        raise OfficeDocsError(f"File not found: {p}")
    try:
        return zipfile.ZipFile(p)
    except zipfile.BadZipFile as exc:
        raise OfficeDocsError(f"Not a valid {kind} file: {p.name}") from exc


def _zip_xml(zf, name):
    try:
        data = zf.read(name)
    except KeyError:
        return None
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise OfficeDocsError(f"Corrupt XML part {name}: {exc}") from exc


def _rels(zf, part):
    """{Id: (Target, Type)} for a part's .rels, {} when absent."""
    folder, _, base = part.rpartition("/")
    rels_name = f"{folder}/_rels/{base}.rels" if folder else f"_rels/{base}.rels"
    root = _zip_xml(zf, rels_name)
    out = {}
    for rel in _children(root, "Relationship"):
        out[_attr(rel, "Id")] = (_attr(rel, "Target", ""),
                                 _attr(rel, "Type", ""))
    return out


def _resolve_target(part, target):
    if target.startswith("/"):
        return target.lstrip("/")
    folder = part.rpartition("/")[0]
    parts = (folder.split("/") if folder else []) + target.split("/")
    stack = []
    for piece in parts:
        if piece in ("", "."):
            continue
        if piece == "..":
            if stack:
                stack.pop()
        else:
            stack.append(piece)
    return "/".join(stack)


def _xml_bytes(root):
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


# ------------------------------------------------------------- cell refs

_REF_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([0-9]+)$")


def col_to_index(col):
    n = 0
    for ch in col.upper():
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def index_to_col(index):
    col = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        col = chr(65 + rem) + col
    return col


def cell_ref(row, col):
    """0-based (row, col) -> 'B3'."""
    return f"{index_to_col(col)}{row + 1}"


def parse_ref(ref):
    """'B3' -> 0-based (row, col)."""
    m = _REF_RE.match(str(ref).strip())
    if not m:
        raise OfficeDocsError(f"Bad cell reference: {ref!r}")
    return int(m.group(2)) - 1, col_to_index(m.group(1))


def _cell_value(cell):
    if isinstance(cell, dict):
        return cell.get("value")
    return cell


def _cell_formula(cell):
    if isinstance(cell, dict) and cell.get("formula"):
        return str(cell["formula"]).lstrip("=")
    if isinstance(cell, str) and cell.startswith("=") and len(cell) > 1:
        return cell[1:]
    return None


def _normalise_cell(cell):
    """Plain value or dict -> dict form ({} for empty)."""
    if cell is None:
        return {}
    if isinstance(cell, dict):
        out = dict(cell)
        if out.get("formula"):
            out["formula"] = str(out["formula"]).lstrip("=")
        return out
    formula = _cell_formula(cell)
    if formula is not None:
        return {"formula": formula}
    return {"value": cell}


def _sheet_grid(sheet):
    """{(row, col): normalised cell dict} from rows and/or cells dict."""
    grid = {}
    for r, row in enumerate(sheet.get("rows") or []):
        for c, cell in enumerate(row or []):
            norm = _normalise_cell(cell)
            if norm:
                grid[(r, c)] = norm
    for ref, cell in (sheet.get("cells") or {}).items():
        norm = _normalise_cell(cell)
        if norm:
            grid[parse_ref(ref)] = norm
    return grid


def _grid_to_rows(grid):
    if not grid:
        return []
    max_row = max(r for r, _ in grid)
    max_col = max(c for _, c in grid)
    rows = []
    for r in range(max_row + 1):
        row = []
        for c in range(max_col + 1):
            cell = grid.get((r, c))
            if not cell:
                row.append(None)
            elif set(cell) == {"value"}:
                row.append(cell["value"])
            else:
                row.append(cell)
        while row and row[-1] is None:
            row.pop()
        rows.append(row)
    while rows and not rows[-1]:
        rows.pop()
    return rows


def get_cell(sheet, ref):
    row, col = parse_ref(ref)
    rows = sheet.get("rows") or []
    if row < len(rows) and col < len(rows[row]):
        return rows[row][col]
    return (sheet.get("cells") or {}).get(ref.upper())


def set_cell(sheet, ref, value):
    """Return a copy of sheet with ref set and formulas recalculated."""
    sheet = copy.deepcopy(sheet)
    grid = _sheet_grid(sheet)
    norm = _normalise_cell(value)
    if norm:
        grid[parse_ref(ref)] = norm
    else:
        grid.pop(parse_ref(ref), None)
    sheet["rows"] = _grid_to_rows(grid)
    sheet.pop("cells", None)
    return evaluate_sheet(sheet)


# ----------------------------------------------------------- formula calc

class _FormulaError(Exception):
    def __init__(self, code="#VALUE!"):
        super().__init__(code)
        self.code = code


_TOKEN_RE = re.compile(r"""
    \s*(?:
      (?P<string>"(?:[^"]|"")*")
    | (?P<number>\d+(?:\.\d*)?|\.\d+)
    | (?P<sheet>'(?:[^']|'')+'|[A-Za-z_][A-Za-z0-9_.]*)!
    | (?P<ref>\$?[A-Za-z]{1,3}\$?\d+)
    | (?P<name>[A-Za-z_][A-Za-z0-9_.]*)
    | (?P<op><=|>=|<>|[-+*/^%(),:;=<>])
    )""", re.VERBOSE)

_AGGREGATES = ("SUM", "AVERAGE", "COUNT", "COUNTA", "MIN", "MAX")


class _Evaluator:
    """Evaluates formulas against {sheet_name: {(row,col): cell}} grids."""

    def __init__(self, grids, default_sheet):
        self.grids = grids
        self.default = default_sheet
        self.cache = {}
        self.visiting = set()

    def cell_value(self, sheet_name, row, col):
        key = (sheet_name, row, col)
        if key in self.cache:
            return self.cache[key]
        cell = self.grids.get(sheet_name, {}).get((row, col))
        if not cell:
            return None
        formula = cell.get("formula")
        if not formula:
            return cell.get("value")
        if key in self.visiting:
            raise _FormulaError("#CIRC!")
        self.visiting.add(key)
        try:
            value = self.evaluate(formula, sheet_name)
        finally:
            self.visiting.discard(key)
        self.cache[key] = value
        return value

    def evaluate(self, formula, sheet_name=None):
        self._sheet = sheet_name or self.default
        self._tokens = self._tokenize(str(formula).lstrip("="))
        self._pos = 0
        value = self._comparison()
        if self._pos != len(self._tokens):
            raise _FormulaError("#VALUE!")
        if isinstance(value, list):
            raise _FormulaError("#VALUE!")
        return _tidy_number(value) if isinstance(value, float) else value

    def _tokenize(self, text):
        tokens, pos = [], 0
        while pos < len(text):
            if text[pos].isspace():
                pos += 1
                continue
            m = _TOKEN_RE.match(text, pos)
            if not m or m.end() == pos:
                raise _FormulaError("#NAME?")
            pos = m.end()
            kind = m.lastgroup
            tokens.append((kind, m.group(kind)))
        return tokens

    def _peek(self):
        return self._tokens[self._pos] if self._pos < len(self._tokens) \
            else (None, None)

    def _next(self):
        tok = self._peek()
        self._pos += 1
        return tok

    def _expect_op(self, op):
        if self._next() != ("op", op):
            raise _FormulaError("#VALUE!")

    # grammar: comparison > additive > multiplicative > power > unary
    def _comparison(self):
        left = self._additive()
        kind, val = self._peek()
        if kind == "op" and val in ("=", "<>", "<", ">", "<=", ">="):
            self._next()
            right = self._additive()
            return self._compare(left, val, right)
        return left

    def _additive(self):
        value = self._multiplicative()
        while self._peek() in (("op", "+"), ("op", "-")):
            op = self._next()[1]
            rhs = self._multiplicative()
            value = self._arith(value, op, rhs)
        return value

    def _multiplicative(self):
        value = self._power()
        while self._peek() in (("op", "*"), ("op", "/")):
            op = self._next()[1]
            rhs = self._power()
            value = self._arith(value, op, rhs)
        return value

    def _power(self):
        value = self._unary()
        if self._peek() == ("op", "^"):
            self._next()
            value = self._arith(value, "^", self._unary())
        return value

    def _unary(self):
        if self._peek() == ("op", "-"):
            self._next()
            return -self._as_number(self._unary())
        if self._peek() == ("op", "+"):
            self._next()
            return self._unary()
        value = self._primary()
        if self._peek() == ("op", "%"):
            self._next()
            value = self._as_number(value) / 100.0
        return value

    def _primary(self):
        kind, val = self._next()
        if kind == "number":
            return float(val)
        if kind == "string":
            return val[1:-1].replace('""', '"')
        if (kind, val) == ("op", "("):
            value = self._comparison()
            self._expect_op(")")
            return value
        sheet = self._sheet
        if kind == "sheet":
            sheet = val[1:-1].replace("''", "'") if val.startswith("'") \
                else val
            kind, val = self._next()
            if kind not in ("ref", "name"):
                raise _FormulaError("#REF!")
        if kind == "ref":
            row, col = parse_ref(val)
            if self._peek() == ("op", ":"):
                self._next()
                kind2, val2 = self._next()
                if kind2 == "sheet":  # Sheet1!A1:Sheet1!B2 style
                    kind2, val2 = self._next()
                if kind2 != "ref":
                    raise _FormulaError("#REF!")
                row2, col2 = parse_ref(val2)
                return [self.cell_value(sheet, r, c)
                        for r in range(min(row, row2), max(row, row2) + 1)
                        for c in range(min(col, col2), max(col, col2) + 1)]
            return self.cell_value(sheet, row, col)
        if kind == "name":
            upper = val.upper()
            if upper in ("TRUE", "FALSE"):
                return upper == "TRUE"
            if self._peek() == ("op", "("):
                return self._function(upper)
            raise _FormulaError("#NAME?")
        raise _FormulaError("#VALUE!")

    def _function(self, name):
        self._expect_op("(")
        args = []
        if self._peek() != ("op", ")"):
            args.append(self._comparison())
            while self._peek() == ("op", ",") or self._peek() == ("op", ";"):
                self._next()
                args.append(self._comparison())
        self._expect_op(")")
        if name in _AGGREGATES:
            nums, nonempty = [], 0
            for arg in args:
                for item in (arg if isinstance(arg, list) else [arg]):
                    if item is not None and item != "":
                        nonempty += 1
                    n = _num(item)
                    if n is not None:
                        nums.append(n)
            if name == "SUM":
                return sum(nums)
            if name == "COUNT":
                return float(len(nums))
            if name == "COUNTA":
                return float(nonempty)
            if not nums:
                if name == "AVERAGE":
                    raise _FormulaError("#DIV/0!")
                return 0.0
            if name == "AVERAGE":
                return sum(nums) / len(nums)
            if name == "MIN":
                return min(nums)
            return max(nums)
        if name in ("SUMIF", "COUNTIF"):
            if len(args) < 2 or not isinstance(args[0], list):
                raise _FormulaError("#VALUE!")
            criteria = args[1]
            total, count = 0.0, 0
            for i, item in enumerate(args[0]):
                if self._matches(item, criteria):
                    count += 1
                    source = args[2][i] if len(args) > 2 and \
                        isinstance(args[2], list) and i < len(args[2]) else item
                    total += _num(source) or 0.0
            return total if name == "SUMIF" else float(count)
        if name == "IF":
            if len(args) < 2:
                raise _FormulaError("#VALUE!")
            return args[1] if self._truthy(args[0]) else \
                (args[2] if len(args) > 2 else False)
        if name == "ROUND" and args:
            digits = int(_num(args[1]) or 0) if len(args) > 1 else 0
            return round(self._as_number(args[0]), digits)
        if name == "ABS" and args:
            return abs(self._as_number(args[0]))
        raise _FormulaError("#NAME?")

    @staticmethod
    def _matches(item, criteria):
        if isinstance(criteria, str):
            m = re.match(r"^(>=|<=|<>|=|>|<)(.*)$", criteria.strip())
            if m:
                rhs = _num(m.group(2))
                lhs = _num(item)
                if lhs is not None and rhs is not None:
                    return _Evaluator._compare(lhs, m.group(1), rhs)
                criteria = m.group(2)
            return str(item if item is not None else "").strip().lower() == \
                criteria.strip().lower()
        return item == criteria

    @staticmethod
    def _truthy(value):
        if isinstance(value, bool):
            return value
        n = _num(value)
        return bool(n) if n is not None else bool(value)

    @staticmethod
    def _as_number(value):
        if value is None or value == "":
            return 0.0
        if isinstance(value, bool):
            return 1.0 if value else 0.0
        n = _num(value)
        if n is None:
            raise _FormulaError("#VALUE!")
        return n

    def _arith(self, left, op, right):
        a, b = self._as_number(left), self._as_number(right)
        if op == "+":
            return a + b
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        if op == "/":
            if b == 0:
                raise _FormulaError("#DIV/0!")
            return a / b
        return a ** b

    @staticmethod
    def _compare(left, op, right):
        ln, rn = _num(left), _num(right)
        if ln is not None and rn is not None:
            left, right = ln, rn
        else:
            left = "" if left is None else str(left).lower()
            right = "" if right is None else str(right).lower()
        return {"=": left == right, "<>": left != right, "<": left < right,
                ">": left > right, "<=": left <= right,
                ">=": left >= right}[op]


def evaluate_formula(formula, sheet=None):
    """Evaluate one formula, optionally against a sheet dict."""
    sheet = sheet or {"name": "Sheet1", "rows": []}
    ev = _Evaluator({sheet.get("name", "Sheet1"): _sheet_grid(sheet)},
                    sheet.get("name", "Sheet1"))
    try:
        return ev.evaluate(formula)
    except _FormulaError as exc:
        return exc.code


def evaluate_sheet(sheet):
    """Copy of sheet with every formula cell's cached value recalculated."""
    sheet = copy.deepcopy(sheet)
    name = sheet.get("name", "Sheet1")
    grid = _sheet_grid(sheet)
    ev = _Evaluator({name: grid}, name)
    for (row, col), cell in grid.items():
        if cell.get("formula"):
            try:
                cell["value"] = ev.cell_value(name, row, col)
            except _FormulaError as exc:
                cell["value"] = exc.code
    sheet["rows"] = _grid_to_rows(grid)
    sheet.pop("cells", None)
    return sheet


def evaluate_workbook(workbook):
    """Copy of workbook with formulas recalculated (cross-sheet aware)."""
    workbook = copy.deepcopy(workbook)
    sheets = workbook.get("sheets") or []
    grids = {s.get("name", f"Sheet{i + 1}"): _sheet_grid(s)
             for i, s in enumerate(sheets)}
    ev = _Evaluator(grids, sheets[0].get("name") if sheets else "Sheet1")
    for sheet in sheets:
        name = sheet.get("name", "Sheet1")
        grid = grids[name]
        for (row, col), cell in grid.items():
            if cell.get("formula"):
                try:
                    cell["value"] = ev.cell_value(name, row, col)
                except _FormulaError as exc:
                    cell["value"] = exc.code
        sheet["rows"] = _grid_to_rows(grid)
        sheet.pop("cells", None)
    return workbook


# ------------------------------------------------------------------- XLSX

_XLSX_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
ET.register_namespace("", _XLSX_NS)
ET.register_namespace("r", _R_NS)

_BUILTIN_NUM_FMTS = {
    1: "0", 2: "0.00", 3: "#,##0", 4: "#,##0.00", 9: "0%", 10: "0.00%",
    11: "0.00E+00", 12: "# ?/?", 13: "# ??/??", 14: "mm-dd-yy",
    15: "d-mmm-yy", 16: "d-mmm", 17: "mmm-yy", 18: "h:mm AM/PM",
    19: "h:mm:ss AM/PM", 20: "h:mm", 21: "h:mm:ss", 22: "m/d/yy h:mm",
    37: "#,##0 ;(#,##0)", 38: "#,##0 ;[Red](#,##0)",
    39: "#,##0.00;(#,##0.00)", 40: "#,##0.00;[Red](#,##0.00)",
    44: '_("$"* #,##0.00_);_("$"* \\(#,##0.00\\);_("$"* "-"??_);_(@_)',
    45: "mm:ss", 46: "[h]:mm:ss", 47: "mmss.0", 48: "##0.0E+0", 49: "@",
}
_ERROR_VALUES = {"#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!",
                 "#N/A", "#NULL!", "#GETTING_DATA"}


def _rich_text(el):
    """Concatenate all <t> descendants (shared strings / inlineStr)."""
    if el is None:
        return ""
    return "".join(t.text or "" for t in el.iter()
                   if _local(t.tag) == "t")


def _parse_styles(zf):
    """Return list of style dicts indexed by cellXfs position."""
    root = _zip_xml(zf, "xl/styles.xml")
    if root is None:
        return []
    num_fmts = dict(_BUILTIN_NUM_FMTS)
    for fmt in _children(_child(root, "numFmts"), "numFmt"):
        try:
            num_fmts[int(_attr(fmt, "numFmtId"))] = _attr(fmt, "formatCode", "")
        except (TypeError, ValueError):
            pass
    fonts = []
    for font in _children(_child(root, "fonts"), "font"):
        style = {}
        if _child(font, "b") is not None and \
                _attr(_child(font, "b"), "val") not in ("0", "false"):
            style["bold"] = True
        if _child(font, "i") is not None and \
                _attr(_child(font, "i"), "val") not in ("0", "false"):
            style["italic"] = True
        sz = _child(font, "sz")
        if sz is not None and _attr(sz, "val"):
            size = _num(_attr(sz, "val"))
            if size and size != 11:
                style["font_size"] = _tidy_number(size)
        color = _child(font, "color")
        rgb = _attr(color, "rgb") if color is not None else None
        if rgb and len(rgb) == 8 and rgb[2:].upper() != "000000":
            style["font_color"] = "#" + rgb[2:].upper()
        fonts.append(style)
    fills = []
    for fill in _children(_child(root, "fills"), "fill"):
        pattern = _child(fill, "patternFill")
        value = None
        if pattern is not None and _attr(pattern, "patternType") == "solid":
            fg = _child(pattern, "fgColor")
            rgb = _attr(fg, "rgb") if fg is not None else None
            if rgb and len(rgb) == 8:
                value = "#" + rgb[2:].upper()
        fills.append(value)
    styles = []
    for xf in _children(_child(root, "cellXfs"), "xf"):
        style = {}
        try:
            font_id = int(_attr(xf, "fontId", 0))
            fill_id = int(_attr(xf, "fillId", 0))
            fmt_id = int(_attr(xf, "numFmtId", 0))
        except (TypeError, ValueError):
            font_id = fill_id = fmt_id = 0
        if 0 <= font_id < len(fonts):
            style.update(fonts[font_id])
        if 0 < fill_id < len(fills) and fills[fill_id]:
            style["fill"] = fills[fill_id]
        if fmt_id and fmt_id in num_fmts and num_fmts[fmt_id] != "General":
            style["number_format"] = num_fmts[fmt_id]
        align = _child(xf, "alignment")
        if align is not None and _attr(align, "horizontal"):
            style["alignment"] = _attr(align, "horizontal")
        styles.append(style)
    return styles


def read_xlsx(path):
    """Read .xlsx -> workbook dict (formulas + cached values + styles)."""
    with _open_zip(path, "Excel") as zf:
        workbook_root = _zip_xml(zf, "xl/workbook.xml")
        if workbook_root is None:
            raise OfficeDocsError("Not an Excel workbook (no xl/workbook.xml).")
        rels = _rels(zf, "xl/workbook.xml")
        shared = []
        shared_root = _zip_xml(zf, "xl/sharedStrings.xml")
        for si in _children(shared_root, "si"):
            shared.append(_rich_text(si))
        styles = _parse_styles(zf)
        sheets = []
        for sheet_el in _children(_child(workbook_root, "sheets"), "sheet"):
            name = _attr(sheet_el, "name", f"Sheet{len(sheets) + 1}")
            target, _ = rels.get(_attr(sheet_el, "id"), ("", ""))
            part = _resolve_target("xl/workbook.xml", target) if target \
                else f"xl/worksheets/sheet{len(sheets) + 1}.xml"
            root = _zip_xml(zf, part)
            if root is None:
                sheets.append({"name": name, "rows": []})
                continue
            sheets.append(_parse_sheet(root, name, shared, styles))
    return {"sheets": sheets}


def _parse_sheet(root, name, shared, styles):
    widths = {}
    for col in _children(_child(root, "cols"), "col"):
        try:
            first, last = int(_attr(col, "min")), int(_attr(col, "max"))
            width = float(_attr(col, "width"))
        except (TypeError, ValueError):
            continue
        for idx in range(first, last + 1):
            widths[index_to_col(idx - 1)] = _tidy_number(width)
    grid = {}
    shared_formulas = {}
    for row_el in _children(_child(root, "sheetData"), "row"):
        row_idx = None
        if _attr(row_el, "r"):
            try:
                row_idx = int(_attr(row_el, "r")) - 1
            except ValueError:
                row_idx = None
        next_col = 0
        for c in _children(row_el, "c"):
            ref = _attr(c, "r")
            if ref and _REF_RE.match(ref):
                r, col = parse_ref(ref)
            else:
                r = row_idx if row_idx is not None else 0
                col = next_col
            next_col = col + 1
            cell = {}
            formula_el = _child(c, "f")
            if formula_el is not None:
                formula = (formula_el.text or "").strip()
                if _attr(formula_el, "t") == "shared":
                    si = _attr(formula_el, "si")
                    if formula:
                        shared_formulas[si] = (formula, r, col)
                    elif si in shared_formulas:
                        base, br, bc = shared_formulas[si]
                        formula = _shift_formula(base, r - br, col - bc)
                if formula:
                    cell["formula"] = formula.lstrip("=")
            cell_type = _attr(c, "t", "n")
            v_el, is_el = _child(c, "v"), _child(c, "is")
            if cell_type == "s" and v_el is not None:
                try:
                    idx = int(float(v_el.text))
                    cell["value"] = shared[idx] if 0 <= idx < len(shared) else ""
                except (TypeError, ValueError):
                    cell["value"] = ""
            elif cell_type == "inlineStr":
                cell["value"] = _rich_text(is_el)
            elif cell_type == "b" and v_el is not None:
                cell["value"] = (v_el.text or "").strip() in ("1", "true")
            elif cell_type in ("str", "e") and v_el is not None:
                cell["value"] = v_el.text or ""
            elif v_el is not None and (v_el.text or "").strip() != "":
                number = _num(v_el.text)
                cell["value"] = _tidy_number(number) if number is not None \
                    else v_el.text
            style_idx = _attr(c, "s")
            if style_idx is not None:
                try:
                    style = styles[int(style_idx)]
                except (ValueError, IndexError):
                    style = {}
                cell.update(style)
            if cell:
                grid[(r, col)] = cell
    merged = [_attr(m, "ref") for m in
              _children(_child(root, "mergeCells"), "mergeCell")
              if _attr(m, "ref")]
    sheet = {"name": name, "rows": _grid_to_rows(grid)}
    if merged:
        sheet["merged_cells"] = merged
    if widths:
        sheet["column_widths"] = widths
    return sheet


def _shift_formula(formula, d_row, d_col):
    def repl(m):
        col_dollar, col, row_dollar, row = m.groups()
        new_col = col if col_dollar else index_to_col(col_to_index(col) + d_col)
        new_row = row if row_dollar else str(int(row) + d_row)
        return f"{col_dollar}{new_col}{row_dollar}{new_row}"
    return re.sub(r"(?<![A-Za-z0-9_.])(\$?)([A-Za-z]{1,3})(\$?)(\d+)",
                  repl, formula)


def _sheet_name(name, taken):
    clean = re.sub(r"[\[\]:*?/\\]", " ", str(name or "Sheet")).strip()[:31] \
        or "Sheet"
    base, n = clean, 2
    while clean.lower() in taken:
        suffix = f" {n}"
        clean = base[:31 - len(suffix)] + suffix
        n += 1
    taken.add(clean.lower())
    return clean


def _build_styles(cells):
    """Dedupe (font, fill, numFmt, alignment) combos -> styles.xml + map."""
    fonts = [{}]
    fills = [None, "gray125"]
    num_fmts = {}
    combos = [({}, 0, 0, 0, None)]
    combo_index = {(0, 0, 0, None): 0}
    next_fmt_id = 164

    def style_id(cell):
        nonlocal next_fmt_id
        font = {k: cell[k] for k in ("bold", "italic", "font_color",
                                     "font_size") if cell.get(k)}
        if font not in fonts:
            fonts.append(font)
        fill = cell.get("fill")
        if fill and fill not in fills:
            fills.append(fill)
        fmt = cell.get("number_format")
        fmt_id = 0
        if fmt:
            if fmt not in num_fmts:
                builtin = [k for k, v in _BUILTIN_NUM_FMTS.items() if v == fmt]
                if builtin:
                    num_fmts[fmt] = builtin[0]
                else:
                    num_fmts[fmt] = next_fmt_id
                    next_fmt_id += 1
            fmt_id = num_fmts[fmt]
        key = (fonts.index(font), fills.index(fill) if fill else 0,
                fmt_id, cell.get("alignment"))
        if key not in combo_index:
            combo_index[key] = len(combos)
            combos.append((font, key[0], key[1], fmt_id, key[3]))
        return combo_index[key]

    ids = {id(cell): style_id(cell) for cell in cells}
    root = ET.Element(f"{{{_XLSX_NS}}}styleSheet")
    if num_fmts:
        el = ET.SubElement(root, f"{{{_XLSX_NS}}}numFmts",
                           {"count": str(len(num_fmts))})
        for fmt, fmt_id in num_fmts.items():
            if fmt_id >= 164:
                ET.SubElement(el, f"{{{_XLSX_NS}}}numFmt",
                              {"numFmtId": str(fmt_id), "formatCode": fmt})
    fonts_el = ET.SubElement(root, f"{{{_XLSX_NS}}}fonts",
                             {"count": str(len(fonts))})
    for font in fonts:
        f = ET.SubElement(fonts_el, f"{{{_XLSX_NS}}}font")
        if font.get("bold"):
            ET.SubElement(f, f"{{{_XLSX_NS}}}b")
        if font.get("italic"):
            ET.SubElement(f, f"{{{_XLSX_NS}}}i")
        ET.SubElement(f, f"{{{_XLSX_NS}}}sz",
                      {"val": str(font.get("font_size", 11))})
        if font.get("font_color"):
            ET.SubElement(f, f"{{{_XLSX_NS}}}color",
                          {"rgb": "FF" + str(font["font_color"]).lstrip("#")})
        ET.SubElement(f, f"{{{_XLSX_NS}}}name", {"val": "Calibri"})
    fills_el = ET.SubElement(root, f"{{{_XLSX_NS}}}fills",
                             {"count": str(len(fills))})
    for fill in fills:
        f = ET.SubElement(fills_el, f"{{{_XLSX_NS}}}fill")
        if fill is None:
            ET.SubElement(f, f"{{{_XLSX_NS}}}patternFill",
                          {"patternType": "none"})
        elif fill == "gray125":
            ET.SubElement(f, f"{{{_XLSX_NS}}}patternFill",
                          {"patternType": "gray125"})
        else:
            pattern = ET.SubElement(f, f"{{{_XLSX_NS}}}patternFill",
                                    {"patternType": "solid"})
            ET.SubElement(pattern, f"{{{_XLSX_NS}}}fgColor",
                          {"rgb": "FF" + str(fill).lstrip("#")})
            ET.SubElement(pattern, f"{{{_XLSX_NS}}}bgColor",
                          {"rgb": "FF" + str(fill).lstrip("#")})
    borders = ET.SubElement(root, f"{{{_XLSX_NS}}}borders", {"count": "1"})
    border = ET.SubElement(borders, f"{{{_XLSX_NS}}}border")
    for edge in ("left", "right", "top", "bottom", "diagonal"):
        ET.SubElement(border, f"{{{_XLSX_NS}}}{edge}")
    style_xfs = ET.SubElement(root, f"{{{_XLSX_NS}}}cellStyleXfs",
                              {"count": "1"})
    ET.SubElement(style_xfs, f"{{{_XLSX_NS}}}xf",
                  {"numFmtId": "0", "fontId": "0", "fillId": "0",
                   "borderId": "0"})
    cell_xfs = ET.SubElement(root, f"{{{_XLSX_NS}}}cellXfs",
                             {"count": str(len(combos))})
    for _font, font_id, fill_id, fmt_id, alignment in combos:
        attrs = {"numFmtId": str(fmt_id), "fontId": str(font_id),
                 "fillId": str(fill_id), "borderId": "0", "xfId": "0"}
        if fmt_id:
            attrs["applyNumberFormat"] = "1"
        if font_id:
            attrs["applyFont"] = "1"
        if fill_id:
            attrs["applyFill"] = "1"
        xf = ET.SubElement(cell_xfs, f"{{{_XLSX_NS}}}xf", attrs)
        if alignment:
            ET.SubElement(xf, f"{{{_XLSX_NS}}}alignment",
                          {"horizontal": str(alignment), "wrapText": "1"})
    cell_styles = ET.SubElement(root, f"{{{_XLSX_NS}}}cellStyles",
                                {"count": "1"})
    ET.SubElement(cell_styles, f"{{{_XLSX_NS}}}cellStyle",
                  {"name": "Normal", "xfId": "0", "builtinId": "0"})
    return root, ids


def write_xlsx(path, workbook):
    """Write workbook dict -> .xlsx (formulas get fresh cached values)."""
    if isinstance(workbook, list):
        workbook = {"sheets": workbook}
    workbook = evaluate_workbook(workbook)
    sheets = workbook.get("sheets") or [{"name": "Sheet1", "rows": []}]
    taken, names = set(), []
    for sheet in sheets:
        names.append(_sheet_name(sheet.get("name"), taken))
    grids = [_sheet_grid(s) for s in sheets]
    all_cells = [cell for grid in grids for cell in grid.values()]
    styles_root, style_ids = _build_styles(all_cells)
    shared, shared_index, shared_count = [], {}, 0
    for cell in all_cells:
        value = cell.get("value")
        if isinstance(value, str) and value not in _ERROR_VALUES:
            shared_count += 1
            if value not in shared_index:
                shared_index[value] = len(shared)
                shared.append(value)

    def sheet_xml(sheet, grid):
        root = ET.Element(f"{{{_XLSX_NS}}}worksheet")
        widths = sheet.get("column_widths") or {}
        if widths:
            cols = ET.SubElement(root, f"{{{_XLSX_NS}}}cols")
            for col_name in sorted(widths, key=col_to_index):
                idx = col_to_index(col_name) + 1
                ET.SubElement(cols, f"{{{_XLSX_NS}}}col",
                              {"min": str(idx), "max": str(idx),
                               "width": str(widths[col_name]),
                               "customWidth": "1"})
        data = ET.SubElement(root, f"{{{_XLSX_NS}}}sheetData")
        rows = {}
        for (r, c), cell in grid.items():
            rows.setdefault(r, []).append((c, cell))
        for r in sorted(rows):
            row_el = ET.SubElement(data, f"{{{_XLSX_NS}}}row",
                                   {"r": str(r + 1)})
            for c, cell in sorted(rows[r]):
                attrs = {"r": cell_ref(r, c)}
                sid = style_ids.get(id(cell), 0)
                if sid:
                    attrs["s"] = str(sid)
                value = cell.get("value")
                if isinstance(value, bool):
                    attrs["t"] = "b"
                elif isinstance(value, str) and value in _ERROR_VALUES:
                    attrs["t"] = "e"
                elif isinstance(value, str):
                    attrs["t"] = "s"
                c_el = ET.SubElement(row_el, f"{{{_XLSX_NS}}}c", attrs)
                if cell.get("formula"):
                    f_el = ET.SubElement(c_el, f"{{{_XLSX_NS}}}f")
                    f_el.text = cell["formula"]
                if value is not None and value != "":
                    v_el = ET.SubElement(c_el, f"{{{_XLSX_NS}}}v")
                    if isinstance(value, bool):
                        v_el.text = "1" if value else "0"
                    elif isinstance(value, str) and value not in _ERROR_VALUES:
                        v_el.text = str(shared_index[value])
                    elif isinstance(value, (date, datetime)):
                        v_el.text = str(_date_to_serial(value))
                    else:
                        v_el.text = repr(value) if isinstance(value, float) \
                            else str(value)
        merged = sheet.get("merged_cells") or []
        if merged:
            merge_el = ET.SubElement(root, f"{{{_XLSX_NS}}}mergeCells",
                                     {"count": str(len(merged))})
            for ref in merged:
                ET.SubElement(merge_el, f"{{{_XLSX_NS}}}mergeCell",
                              {"ref": str(ref)})
        return root

    workbook_root = ET.Element(f"{{{_XLSX_NS}}}workbook")
    ET.SubElement(workbook_root, f"{{{_XLSX_NS}}}calcPr",
                  {"fullCalcOnLoad": "1"})
    sheets_el = ET.SubElement(workbook_root, f"{{{_XLSX_NS}}}sheets")
    for i, name in enumerate(names):
        ET.SubElement(sheets_el, f"{{{_XLSX_NS}}}sheet",
                      {"name": name, "sheetId": str(i + 1),
                       f"{{{_R_NS}}}id": f"rId{i + 1}"})
    rels_root = ET.Element(f"{{{_PKG_REL_NS}}}Relationships")
    for i in range(len(names)):
        ET.SubElement(rels_root, f"{{{_PKG_REL_NS}}}Relationship",
                      {"Id": f"rId{i + 1}",
                       "Type": f"{_R_NS}/worksheet",
                       "Target": f"worksheets/sheet{i + 1}.xml"})
    ET.SubElement(rels_root, f"{{{_PKG_REL_NS}}}Relationship",
                  {"Id": f"rId{len(names) + 1}", "Type": f"{_R_NS}/styles",
                   "Target": "styles.xml"})
    ET.SubElement(rels_root, f"{{{_PKG_REL_NS}}}Relationship",
                  {"Id": f"rId{len(names) + 2}",
                   "Type": f"{_R_NS}/sharedStrings",
                   "Target": "sharedStrings.xml"})
    root_rels = ET.Element(f"{{{_PKG_REL_NS}}}Relationships")
    ET.SubElement(root_rels, f"{{{_PKG_REL_NS}}}Relationship",
                  {"Id": "rId1", "Type": f"{_R_NS}/officeDocument",
                   "Target": "xl/workbook.xml"})
    types = ET.Element(f"{{{_CT_NS}}}Types")
    for ext, ctype in (("rels", "application/vnd.openxmlformats-package"
                                ".relationships+xml"),
                       ("xml", "application/xml")):
        ET.SubElement(types, f"{{{_CT_NS}}}Default",
                      {"Extension": ext, "ContentType": ctype})
    overrides = [
        ("/xl/workbook.xml",
         "application/vnd.openxmlformats-officedocument.spreadsheetml"
         ".sheet.main+xml"),
        ("/xl/styles.xml",
         "application/vnd.openxmlformats-officedocument.spreadsheetml"
         ".styles+xml"),
        ("/xl/sharedStrings.xml",
         "application/vnd.openxmlformats-officedocument.spreadsheetml"
         ".sharedStrings+xml"),
    ] + [(f"/xl/worksheets/sheet{i + 1}.xml",
          "application/vnd.openxmlformats-officedocument.spreadsheetml"
          ".worksheet+xml") for i in range(len(names))]
    for part, ctype in overrides:
        ET.SubElement(types, f"{{{_CT_NS}}}Override",
                      {"PartName": part, "ContentType": ctype})
    sst = ET.Element(f"{{{_XLSX_NS}}}sst",
                     {"count": str(shared_count),
                      "uniqueCount": str(len(shared))})
    for text in shared:
        si = ET.SubElement(sst, f"{{{_XLSX_NS}}}si")
        t = ET.SubElement(si, f"{{{_XLSX_NS}}}t")
        if text != text.strip():
            t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        t.text = text
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _xml_bytes(types))
        zf.writestr("_rels/.rels", _xml_bytes(root_rels))
        zf.writestr("xl/workbook.xml", _xml_bytes(workbook_root))
        zf.writestr("xl/_rels/workbook.xml.rels", _xml_bytes(rels_root))
        zf.writestr("xl/styles.xml", _xml_bytes(styles_root))
        zf.writestr("xl/sharedStrings.xml", _xml_bytes(sst))
        for i, (sheet, grid) in enumerate(zip(sheets, grids)):
            zf.writestr(f"xl/worksheets/sheet{i + 1}.xml",
                        _xml_bytes(sheet_xml(sheet, grid)))
    return str(path)


def _date_to_serial(value):
    base = datetime(1899, 12, 30)
    if isinstance(value, datetime):
        return (value - base).total_seconds() / 86400
    return (datetime(value.year, value.month, value.day) - base).days


def _serial_to_date(value):
    return (datetime(1899, 12, 30) + timedelta(days=float(value))).date()


# -------------------------------------------------------------------- CSV

def _infer(value):
    text = value.strip()
    if text == "":
        return None
    if text.lower() in ("true", "false"):
        return text.lower() == "true"
    number = _num(text) if re.fullmatch(r"-?\d+(\.\d+)?", text) else None
    return _tidy_number(number) if number is not None else value


def parse_csv(text, infer=True):
    rows = list(csv.reader(io.StringIO(text)))
    if infer:
        rows = [[_infer(c) for c in row] for row in rows]
    return rows


def read_csv(path, infer=True):
    """Read .csv -> workbook dict with one sheet named after the file."""
    p = Path(path)
    if not p.is_file():
        raise OfficeDocsError(f"File not found: {p}")
    text = p.read_text(encoding="utf-8-sig", errors="replace")
    return {"sheets": [{"name": p.stem[:31] or "Sheet1",
                        "rows": parse_csv(text, infer=infer)}]}


def rows_to_csv(rows):
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    for row in rows:
        writer.writerow(["" if _cell_value(c) is None else _cell_value(c)
                         for c in row])
    return buffer.getvalue()


def write_csv(path, sheet_or_rows):
    rows = sheet_or_rows.get("rows") if isinstance(sheet_or_rows, dict) \
        else sheet_or_rows
    if isinstance(sheet_or_rows, dict) and "sheets" in sheet_or_rows:
        rows = (sheet_or_rows["sheets"] or [{}])[0].get("rows") or []
    rows = evaluate_sheet({"name": "CSV", "rows": rows or []})["rows"]
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(rows_to_csv(rows), encoding="utf-8")
    return str(path)


# ------------------------------------------------------------------- DOCX

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
ET.register_namespace("w", _W_NS)
_MAX_DATA_URI = 256 * 1024


def _w(tag):
    return f"{{{_W_NS}}}{tag}"


def _on_off(el):
    return el is not None and _attr(el, "val") not in ("0", "false", "off")


def _parse_run(run_el, rels, hyperlink=None):
    rpr = _child(run_el, "rPr")
    text_parts = []
    for node in run_el.iter():
        kind = _local(node.tag)
        if kind == "t":
            text_parts.append(node.text or "")
        elif kind == "tab":
            text_parts.append("\t")
        elif kind in ("br", "cr"):
            text_parts.append("\n")
    run = {"text": "".join(text_parts)}
    if rpr is not None:
        if _on_off(_child(rpr, "b")):
            run["bold"] = True
        if _on_off(_child(rpr, "i")):
            run["italic"] = True
        underline = _child(rpr, "u")
        if underline is not None and _attr(underline, "val") != "none":
            run["underline"] = True
        sz = _child(rpr, "sz")
        if sz is not None and _attr(sz, "val"):
            size = _num(_attr(sz, "val"))
            if size:
                run["font_size"] = _tidy_number(size / 2)
        color = _child(rpr, "color")
        if color is not None and _attr(color, "val") not in (None, "auto"):
            run["font_color"] = "#" + _attr(color, "val").upper()
    if hyperlink:
        run["hyperlink"] = hyperlink
        run.setdefault("underline", True)
    return run


def _parse_paragraph(p_el, style_names, numbering, rels, style_lists=None):
    ppr = _child(p_el, "pPr")
    style_id = None
    list_info = None
    alignment = None
    if ppr is not None:
        style_el = _child(ppr, "pStyle")
        style_id = _attr(style_el, "val") if style_el is not None else None
        jc = _child(ppr, "jc")
        alignment = _attr(jc, "val") if jc is not None else None
        num_pr = _child(ppr, "numPr")
        if num_pr is not None:
            num_id = _attr(_child(num_pr, "numId"), "val")
            level = _attr(_child(num_pr, "ilvl"), "val")
            list_info = {"kind": numbering.get(num_id, "bullet"),
                         "level": int(level) if str(level).isdigit() else 0}
    style = style_names.get(style_id, style_id) or "Normal"
    if list_info is None and style_lists and style_id in style_lists:
        # numbering defined on the paragraph style (e.g. "List Bullet")
        list_info = dict(style_lists[style_id])
    if list_info is None and re.match(r"(?i)list\s+(bullet|number)", style):
        list_info = {"kind": "number" if "number" in style.lower()
                     else "bullet", "level": 0}
    heading = re.match(r"(?i)heading\s*([1-6])", style or "")
    runs, images = [], []
    for child in p_el:
        kind = _local(child.tag)
        if kind == "r":
            runs.append(_parse_run(child, rels))
            for blip in child.iter():
                if _local(blip.tag) == "blip":
                    target, _ = rels.get(_attr(blip, "embed"), ("", ""))
                    if target:
                        images.append(Path(target).name)
        elif kind == "hyperlink":
            target, _ = rels.get(_attr(child, "id"), ("", ""))
            anchor = _attr(child, "anchor")
            url = target or (f"#{anchor}" if anchor else "")
            for run_el in _children(child, "r"):
                runs.append(_parse_run(run_el, rels, hyperlink=url or None))
        elif kind == "smartTag":
            for run_el in _children(child, "r"):
                runs.append(_parse_run(run_el, rels))
    runs = [r for r in runs if r["text"] != "" or len(runs) == 1]
    block = {"type": "paragraph", "style": style,
             "heading_level": int(heading.group(1)) if heading else None,
             "text": "".join(r["text"] for r in runs), "runs": runs,
             "list": list_info}
    if alignment and alignment != "left":
        block["alignment"] = alignment
    if images:
        block["images"] = images
    return block


def _parse_table(tbl_el, style_names, numbering, rels, style_lists=None):
    rows = []
    for tr in _children(tbl_el, "tr"):
        row = []
        for tc in _children(tr, "tc"):
            paragraphs = [_parse_paragraph(p, style_names, numbering, rels,
                                           style_lists)
                          for p in _children(tc, "p")]
            row.append({"text": "\n".join(p["text"] for p in paragraphs),
                        "paragraphs": paragraphs})
        rows.append(row)
    header = bool(rows) and _child(_children(tbl_el, "tr")[0], "trPr") \
        is not None and _child(_find_path(tbl_el, "tr", "trPr"),
                               "tblHeader") is not None
    return {"type": "table", "header": header, "rows": rows}


def read_docx(path):
    """Read .docx -> document dict (paragraphs, runs, tables, images)."""
    with _open_zip(path, "Word") as zf:
        root = _zip_xml(zf, "word/document.xml")
        if root is None:
            raise OfficeDocsError("Not a Word document (no word/document.xml).")
        rels = _rels(zf, "word/document.xml")
        style_names = {}
        style_num_ids, style_based_on = {}, {}
        styles_root = _zip_xml(zf, "word/styles.xml")
        for style in _children(styles_root, "style"):
            style_id = _attr(style, "styleId")
            name_el = _child(style, "name")
            if style_id and name_el is not None:
                style_names[style_id] = _attr(name_el, "val", style_id)
            if style_id:
                num_id = _attr(_find_path(style, "pPr", "numPr", "numId"),
                               "val")
                if num_id is not None:
                    style_num_ids[style_id] = num_id
                based = _attr(_child(style, "basedOn"), "val")
                if based:
                    style_based_on[style_id] = based
        numbering = {}
        numbering_root = _zip_xml(zf, "word/numbering.xml")
        abstract = {}
        for abs_el in _children(numbering_root, "abstractNum"):
            fmt = _attr(_find_path(abs_el, "lvl", "numFmt"), "val", "bullet")
            abstract[_attr(abs_el, "abstractNumId")] = \
                "number" if fmt in ("decimal", "upperRoman", "lowerRoman",
                                    "upperLetter", "lowerLetter") else "bullet"
        for num_el in _children(numbering_root, "num"):
            abs_id = _attr(_child(num_el, "abstractNumId"), "val")
            numbering[_attr(num_el, "numId")] = abstract.get(abs_id, "bullet")
        style_lists = {}
        for style_id in style_names:
            seen, current = set(), style_id
            while current and current not in seen:
                seen.add(current)
                if current in style_num_ids:
                    style_lists[style_id] = {
                        "kind": numbering.get(style_num_ids[current],
                                              "bullet"),
                        "level": 0}
                    break
                current = style_based_on.get(current)
        body = _child(root, "body")
        blocks = []
        for child in _children(body):
            kind = _local(child.tag)
            if kind == "p":
                blocks.append(_parse_paragraph(child, style_names,
                                               numbering, rels, style_lists))
            elif kind == "tbl":
                blocks.append(_parse_table(child, style_names, numbering,
                                           rels, style_lists))
        images = []
        for info in zf.infolist():
            if info.filename.startswith("word/media/") and not info.is_dir():
                image = {"name": Path(info.filename).name,
                         "path": info.filename, "size": info.file_size,
                         "content_type": mimetypes.guess_type(info.filename)[0]
                         or "application/octet-stream"}
                if info.file_size <= _MAX_DATA_URI:
                    data = zf.read(info.filename)
                    image["data_uri"] = (
                        f"data:{image['content_type']};base64,"
                        + base64.b64encode(data).decode("ascii"))
                images.append(image)
    hyperlinks = [{"text": run["text"], "url": run["hyperlink"]}
                  for block in blocks if block["type"] == "paragraph"
                  for run in block["runs"] if run.get("hyperlink")]
    return {"blocks": blocks, "images": images, "hyperlinks": hyperlinks}


def document_text(document):
    """Plain text of a document dict (tables as tab-separated rows)."""
    lines = []
    for block in document.get("blocks") or []:
        if isinstance(block, str):
            lines.append(block)
        elif block.get("type") == "table":
            for row in block.get("rows") or []:
                lines.append("\t".join(
                    cell if isinstance(cell, str) else cell.get("text", "")
                    for cell in row))
        else:
            lines.append(block.get("text") or "".join(
                r.get("text", "") for r in block.get("runs") or []))
    return "\n".join(lines)


_DOCX_STYLES = [
    # styleId, name, type, basedOn, bold, size(pt), color, spacing-after
    ("Normal", "Normal", "paragraph", None, False, 11, None, 120),
    ("Title", "Title", "paragraph", "Normal", True, 26, "1F3864", 240),
    ("Heading1", "heading 1", "paragraph", "Normal", True, 16, "1F3864", 160),
    ("Heading2", "heading 2", "paragraph", "Normal", True, 13, "2E5596", 120),
    ("Heading3", "heading 3", "paragraph", "Normal", True, 11.5, "2E5596", 100),
    ("Quote", "Quote", "paragraph", "Normal", False, 11, "595959", 120),
    ("ListParagraph", "List Paragraph", "paragraph", "Normal", False, 11,
     None, 60),
]


def _docx_styles_xml():
    root = ET.Element(_w("styles"))
    doc_defaults = ET.SubElement(root, _w("docDefaults"))
    rpr_default = ET.SubElement(doc_defaults, _w("rPrDefault"))
    rpr = ET.SubElement(rpr_default, _w("rPr"))
    ET.SubElement(rpr, _w("rFonts"),
                  {_w("ascii"): "Calibri", _w("hAnsi"): "Calibri"})
    ET.SubElement(rpr, _w("sz"), {_w("val"): "22"})
    for style_id, name, stype, based, bold, size, color, after in _DOCX_STYLES:
        style = ET.SubElement(root, _w("style"),
                              {_w("type"): stype, _w("styleId"): style_id})
        ET.SubElement(style, _w("name"), {_w("val"): name})
        if based:
            ET.SubElement(style, _w("basedOn"), {_w("val"): based})
        if style_id.startswith("Heading") or style_id == "Title":
            ET.SubElement(style, _w("keepNext"))
            ET.SubElement(style, _w("outlineLvl"),
                          {_w("val"): style_id[-1] if style_id[-1].isdigit()
                           else "0"})
        ppr = ET.SubElement(style, _w("pPr"))
        ET.SubElement(ppr, _w("spacing"), {_w("after"): str(after)})
        if style_id == "ListParagraph":
            ET.SubElement(ppr, _w("ind"), {_w("left"): "720"})
        rpr = ET.SubElement(style, _w("rPr"))
        if bold:
            ET.SubElement(rpr, _w("b"))
        if style_id == "Quote":
            ET.SubElement(rpr, _w("i"))
        ET.SubElement(rpr, _w("sz"), {_w("val"): str(int(size * 2))})
        if color:
            ET.SubElement(rpr, _w("color"), {_w("val"): color})
    table_style = ET.SubElement(root, _w("style"),
                                {_w("type"): "table",
                                 _w("styleId"): "TableGrid"})
    ET.SubElement(table_style, _w("name"), {_w("val"): "Table Grid"})
    tbl_pr = ET.SubElement(table_style, _w("tblPr"))
    borders = ET.SubElement(tbl_pr, _w("tblBorders"))
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        ET.SubElement(borders, _w(edge),
                      {_w("val"): "single", _w("sz"): "4",
                       _w("color"): "B4C6E7"})
    return root


def _docx_numbering_xml():
    root = ET.Element(_w("numbering"))
    for abs_id, fmt, text in ((0, "bullet", "•"), (1, "decimal", "%1.")):
        abs_el = ET.SubElement(root, _w("abstractNum"),
                               {_w("abstractNumId"): str(abs_id)})
        for level in range(3):
            lvl = ET.SubElement(abs_el, _w("lvl"), {_w("ilvl"): str(level)})
            ET.SubElement(lvl, _w("start"), {_w("val"): "1"})
            ET.SubElement(lvl, _w("numFmt"), {_w("val"): fmt})
            ET.SubElement(lvl, _w("lvlText"), {_w("val"): text})
            ppr = ET.SubElement(lvl, _w("pPr"))
            ET.SubElement(ppr, _w("ind"),
                          {_w("left"): str(720 * (level + 1)),
                           _w("hanging"): "360"})
    for num_id, abs_id in ((1, 0), (2, 1)):
        num_el = ET.SubElement(root, _w("num"), {_w("numId"): str(num_id)})
        ET.SubElement(num_el, _w("abstractNumId"), {_w("val"): str(abs_id)})
    return root


def _write_run(parent, run, hyperlink_rels):
    if isinstance(run, str):
        run = {"text": run}
    url = run.get("hyperlink")
    holder = parent
    if url:
        if url not in hyperlink_rels:
            hyperlink_rels[url] = f"rId{len(hyperlink_rels) + 10}"
        holder = ET.SubElement(parent, _w("hyperlink"),
                               {f"{{{_R_NS}}}id": hyperlink_rels[url]})
    r_el = ET.SubElement(holder, _w("r"))
    rpr = ET.SubElement(r_el, _w("rPr"))
    if run.get("bold"):
        ET.SubElement(rpr, _w("b"))
    if run.get("italic"):
        ET.SubElement(rpr, _w("i"))
    if run.get("underline") or url:
        ET.SubElement(rpr, _w("u"), {_w("val"): "single"})
    if run.get("font_size"):
        ET.SubElement(rpr, _w("sz"),
                      {_w("val"): str(int(float(run["font_size"]) * 2))})
    color = run.get("font_color") or ("0563C1" if url else None)
    if color:
        ET.SubElement(rpr, _w("color"),
                      {_w("val"): str(color).lstrip("#").upper()})
    for i, chunk in enumerate(str(run.get("text", "")).split("\n")):
        if i:
            ET.SubElement(r_el, _w("br"))
        if chunk:
            t = ET.SubElement(r_el, _w("t"))
            if chunk != chunk.strip():
                t.set("{http://www.w3.org/XML/1998/namespace}space",
                      "preserve")
            t.text = chunk


def _write_paragraph(parent, block, hyperlink_rels):
    if isinstance(block, str):
        block = {"type": "paragraph", "text": block}
    p_el = ET.SubElement(parent, _w("p"))
    ppr = ET.SubElement(p_el, _w("pPr"))
    style = block.get("style")
    if block.get("heading_level") and not style:
        style = f"Heading{block['heading_level']}"
    style_id = re.sub(r"(?i)heading\s*([1-6])", r"Heading\1",
                      str(style or "Normal")).replace(" ", "")
    if style_id not in {s[0] for s in _DOCX_STYLES}:
        style_id = "Normal"
    ET.SubElement(ppr, _w("pStyle"), {_w("val"): style_id})
    list_info = block.get("list")
    if list_info:
        num_pr = ET.SubElement(ppr, _w("numPr"))
        ET.SubElement(num_pr, _w("ilvl"),
                      {_w("val"): str(list_info.get("level", 0))})
        ET.SubElement(num_pr, _w("numId"),
                      {_w("val"): "2" if list_info.get("kind") == "number"
                       else "1"})
    if block.get("alignment"):
        ET.SubElement(ppr, _w("jc"), {_w("val"): str(block["alignment"])})
    runs = block.get("runs") or [{"text": block.get("text", "")}]
    for run in runs:
        _write_run(p_el, run, hyperlink_rels)
    return p_el


def _write_table(parent, block, hyperlink_rels):
    tbl = ET.SubElement(parent, _w("tbl"))
    tbl_pr = ET.SubElement(tbl, _w("tblPr"))
    ET.SubElement(tbl_pr, _w("tblStyle"), {_w("val"): "TableGrid"})
    ET.SubElement(tbl_pr, _w("tblW"), {_w("w"): "0", _w("type"): "auto"})
    rows = block.get("rows") or []
    col_count = max((len(row) for row in rows), default=1)
    grid = ET.SubElement(tbl, _w("tblGrid"))
    for _ in range(col_count):
        ET.SubElement(grid, _w("gridCol"),
                      {_w("w"): str(9026 // col_count)})
    for r_idx, row in enumerate(rows):
        tr = ET.SubElement(tbl, _w("tr"))
        if r_idx == 0 and block.get("header"):
            tr_pr = ET.SubElement(tr, _w("trPr"))
            ET.SubElement(tr_pr, _w("tblHeader"), {_w("val"): "true"})
        for cell in row:
            tc = ET.SubElement(tr, _w("tc"))
            if r_idx == 0 and block.get("header"):
                tc_pr = ET.SubElement(tc, _w("tcPr"))
                ET.SubElement(tc_pr, _w("shd"),
                              {_w("val"): "clear", _w("fill"): "DCE6F1"})
            if isinstance(cell, dict) and cell.get("paragraphs"):
                for para in cell["paragraphs"]:
                    _write_paragraph(tc, para, hyperlink_rels)
            else:
                text = cell if isinstance(cell, str) else \
                    _esc_text(cell.get("text") if isinstance(cell, dict)
                              else cell)
                para = {"type": "paragraph",
                        "runs": [{"text": text,
                                  "bold": bool(r_idx == 0
                                               and block.get("header"))}]}
                _write_paragraph(tc, para, hyperlink_rels)
    return tbl


def write_docx(path, document):
    """Write document dict (or list of blocks) -> .docx."""
    if isinstance(document, list):
        document = {"blocks": document}
    hyperlink_rels = {}
    root = ET.Element(_w("document"))
    body = ET.SubElement(root, _w("body"))
    for block in document.get("blocks") or []:
        if isinstance(block, dict) and block.get("type") == "table":
            _write_table(body, block, hyperlink_rels)
        else:
            _write_paragraph(body, block, hyperlink_rels)
    sect = ET.SubElement(body, _w("sectPr"))
    ET.SubElement(sect, _w("pgSz"),
                  {_w("w"): "11906", _w("h"): "16838"})  # A4
    ET.SubElement(sect, _w("pgMar"),
                  {_w("top"): "1440", _w("right"): "1440",
                   _w("bottom"): "1440", _w("left"): "1440"})
    types = ET.Element(f"{{{_CT_NS}}}Types")
    for ext, ctype in (("rels", "application/vnd.openxmlformats-package"
                                ".relationships+xml"),
                       ("xml", "application/xml")):
        ET.SubElement(types, f"{{{_CT_NS}}}Default",
                      {"Extension": ext, "ContentType": ctype})
    for part, ctype in (
            ("/word/document.xml",
             "application/vnd.openxmlformats-officedocument"
             ".wordprocessingml.document.main+xml"),
            ("/word/styles.xml",
             "application/vnd.openxmlformats-officedocument"
             ".wordprocessingml.styles+xml"),
            ("/word/numbering.xml",
             "application/vnd.openxmlformats-officedocument"
             ".wordprocessingml.numbering+xml")):
        ET.SubElement(types, f"{{{_CT_NS}}}Override",
                      {"PartName": part, "ContentType": ctype})
    root_rels = ET.Element(f"{{{_PKG_REL_NS}}}Relationships")
    ET.SubElement(root_rels, f"{{{_PKG_REL_NS}}}Relationship",
                  {"Id": "rId1", "Type": f"{_R_NS}/officeDocument",
                   "Target": "word/document.xml"})
    doc_rels = ET.Element(f"{{{_PKG_REL_NS}}}Relationships")
    ET.SubElement(doc_rels, f"{{{_PKG_REL_NS}}}Relationship",
                  {"Id": "rId1", "Type": f"{_R_NS}/styles",
                   "Target": "styles.xml"})
    ET.SubElement(doc_rels, f"{{{_PKG_REL_NS}}}Relationship",
                  {"Id": "rId2", "Type": f"{_R_NS}/numbering",
                   "Target": "numbering.xml"})
    for url, rel_id in hyperlink_rels.items():
        ET.SubElement(doc_rels, f"{{{_PKG_REL_NS}}}Relationship",
                      {"Id": rel_id, "Type": f"{_R_NS}/hyperlink",
                       "Target": url, "TargetMode": "External"})
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _xml_bytes(types))
        zf.writestr("_rels/.rels", _xml_bytes(root_rels))
        zf.writestr("word/document.xml", _xml_bytes(root))
        zf.writestr("word/styles.xml", _xml_bytes(_docx_styles_xml()))
        zf.writestr("word/numbering.xml", _xml_bytes(_docx_numbering_xml()))
        zf.writestr("word/_rels/document.xml.rels", _xml_bytes(doc_rels))
    return str(path)


# -------------------------------------------------------------- templates

def _p(text="", style="Normal", runs=None, **extra):
    block = {"type": "paragraph", "style": style, "text": text,
             "runs": runs or [{"text": text}], "list": None,
             "heading_level": None}
    m = re.match(r"Heading([1-6])", style)
    if m:
        block["heading_level"] = int(m.group(1))
    block.update(extra)
    return block


def _bold_p(label, value):
    return _p(f"{label} {value}",
              runs=[{"text": label + " ", "bold": True}, {"text": str(value)}])


def _list_block(items, kind="bullet"):
    return [_p(str(item), style="ListParagraph",
               list={"kind": kind, "level": 0}) for item in items]


def _table_block(headers, rows):
    return {"type": "table", "header": True,
            "rows": [[{"text": h, "paragraphs": [_p(h)]} for h in headers]]
            + [[{"text": _esc_text(c), "paragraphs": [_p(_esc_text(c))]}
                for c in row] for row in rows]}


def _today(data):
    return str(data.get("date") or date.today().isoformat())


def _company(data):
    return str(data.get("company") or "[Your Company]")


def _letter(data):
    blocks = [_p(_company(data), style="Heading1"),
              _p(_today(data)),
              _p(str(data.get("recipient") or "[Recipient Name]")),
              _p(str(data.get("recipient_address") or "[Recipient Address]")),
              _bold_p("Subject:", data.get("subject") or "[Subject]"),
              _p(str(data.get("greeting") or "Dear Sir/Madam,"))]
    body = data.get("body") or ("[Write your letter here. State the purpose "
                                "in the first paragraph, the details in the "
                                "middle, and the requested action at the end.]")
    blocks += [_p(para) for para in str(body).split("\n\n") if para.strip()]
    blocks += [_p(str(data.get("closing") or "Yours faithfully,")),
               _p(str(data.get("sender") or "[Your Name]")),
               _p(str(data.get("sender_title") or "[Title]"))]
    return blocks


def _quotation_cover(data):
    blocks = [_p(_company(data), style="Title"),
              _p("Quotation", style="Heading1"),
              _bold_p("Quotation No:", data.get("number") or "[Q-0001]"),
              _bold_p("Date:", _today(data)),
              _bold_p("Prepared for:", data.get("client") or "[Client Name]"),
              _bold_p("Valid until:", data.get("valid_until")
                      or "[Validity date]"),
              _p(str(data.get("intro") or
                     "Thank you for your enquiry. We are pleased to submit "
                     "our quotation as detailed in the attached items sheet."))]
    items = data.get("items") or []
    if items:
        currency = data.get("currency") or ""
        rows = [[item.get("description", ""), item.get("qty", 1),
                 item.get("unit", ""), item.get("unit_price", 0),
                 round((_num(item.get("qty")) or 0)
                       * (_num(item.get("unit_price")) or 0), 2)]
                for item in items]
        blocks.append(_table_block(
            ["Description", "Qty", "Unit", f"Unit Price {currency}".strip(),
             f"Amount {currency}".strip()], rows))
    blocks += [_p("Terms", style="Heading2")]
    blocks += _list_block(data.get("terms") or [
        "Prices are valid until the date stated above.",
        "Payment terms: [e.g. 50% advance, balance on delivery].",
        "Delivery: [lead time] from confirmed order."])
    blocks += [_p(str(data.get("closing") or
                      "We look forward to your confirmation.")),
               _p(str(data.get("sender") or "[Your Name]")),
               _p(_company(data))]
    return blocks


def _meeting_minutes(data):
    blocks = [_p("Meeting Minutes", style="Title"),
              _bold_p("Meeting:", data.get("title") or "[Meeting title]"),
              _bold_p("Date:", _today(data)),
              _bold_p("Chair:", data.get("chair") or "[Chair]"),
              _p("Attendees", style="Heading2")]
    blocks += _list_block(data.get("attendees") or ["[Attendee 1]",
                                                    "[Attendee 2]"])
    blocks.append(_p("Agenda", style="Heading2"))
    blocks += _list_block(data.get("agenda") or ["[Agenda item 1]",
                                                 "[Agenda item 2]"],
                          kind="number")
    blocks.append(_p("Discussion", style="Heading2"))
    blocks += [_p(para) for para in
               str(data.get("discussion") or "[Key points discussed.]")
               .split("\n\n") if para.strip()]
    blocks.append(_p("Decisions", style="Heading2"))
    blocks += _list_block(data.get("decisions") or ["[Decision 1]"])
    blocks.append(_p("Action Items", style="Heading2"))
    actions = data.get("actions") or [{"action": "[Action]", "owner": "[Owner]",
                                       "due": "[Date]"}]
    blocks.append(_table_block(
        ["Action", "Owner", "Due"],
        [[a.get("action", ""), a.get("owner", ""), a.get("due", "")]
         if isinstance(a, dict) else [a, "", ""] for a in actions]))
    return blocks


def _proposal(data):
    blocks = [_p(_company(data), style="Title"),
              _p(str(data.get("title") or "Proposal"), style="Heading1"),
              _bold_p("Prepared for:", data.get("client") or "[Client Name]"),
              _bold_p("Date:", _today(data)),
              _p("Executive Summary", style="Heading2"),
              _p(str(data.get("summary") or
                     "[One paragraph: the problem, our solution, the outcome.]")),
              _p("Scope of Work", style="Heading2")]
    blocks += _list_block(data.get("scope") or ["[Deliverable 1]",
                                                "[Deliverable 2]"])
    blocks += [_p("Timeline", style="Heading2"),
               _p(str(data.get("timeline") or "[Milestones and dates.]")),
               _p("Investment", style="Heading2")]
    items = data.get("items") or []
    if items:
        blocks.append(_table_block(
            ["Item", "Qty", "Unit Price", "Amount"],
            [[i.get("description", ""), i.get("qty", 1),
              i.get("unit_price", 0),
              round((_num(i.get("qty")) or 0)
                    * (_num(i.get("unit_price")) or 0), 2)] for i in items]))
    else:
        blocks.append(_p(str(data.get("investment")
                             or "[Pricing summary.]")))
    blocks += [_p("Terms & Next Steps", style="Heading2"),
               _p(str(data.get("terms") or
                      "[Validity, payment terms, and how to accept.]"))]
    return blocks


def _report(data):
    blocks = [_p(str(data.get("title") or "Report"), style="Title"),
              _bold_p("Prepared by:", data.get("author") or _company(data)),
              _bold_p("Date:", _today(data)),
              _p("Summary", style="Heading1"),
              _p(str(data.get("summary") or "[Key findings in brief.]"))]
    sections = data.get("sections") or [
        {"heading": "Findings", "body": "[Detail the findings.]"},
        {"heading": "Recommendations", "body": "[What should happen next.]"}]
    for section in sections:
        if isinstance(section, dict):
            blocks.append(_p(str(section.get("heading") or "Section"),
                             style="Heading1"))
            blocks += [_p(para) for para in
                       str(section.get("body") or "").split("\n\n")
                       if para.strip()]
            if section.get("bullets"):
                blocks += _list_block(section["bullets"])
        else:
            blocks.append(_p(str(section)))
    return blocks


_WORD_TEMPLATES = {
    "letter": ("Business Letter", _letter),
    "quotation-cover": ("Quotation Cover Letter", _quotation_cover),
    "meeting-minutes": ("Meeting Minutes", _meeting_minutes),
    "proposal": ("Proposal", _proposal),
    "report": ("Report", _report),
}
_EXCEL_TEMPLATES = {
    "sales-report": "Sales Report",
    "quotation-items": "Quotation Items",
}
_HEADER_FILL = "#DCE6F1"
_MONEY_FMT = "#,##0.00"


def _template_key(name):
    return re.sub(r"[\s_]+", "-", str(name or "").strip().lower())


def list_templates():
    return {
        "word": [{"id": key, "name": label, "kind": "word"}
                 for key, (label, _) in _WORD_TEMPLATES.items()],
        "excel": [{"id": key, "name": label, "kind": "excel"}
                  for key, label in _EXCEL_TEMPLATES.items()],
    }


def word_template(name, data=None):
    """Document dict for a Word template; data fills the placeholders."""
    key = _template_key(name)
    if key not in _WORD_TEMPLATES:
        raise OfficeDocsError(
            f"Unknown Word template {name!r}. "
            f"Available: {', '.join(_WORD_TEMPLATES)}")
    return {"blocks": _WORD_TEMPLATES[key][1](data or {}),
            "images": [], "hyperlinks": []}


def create_word_template(path, name, data=None):
    write_docx(path, word_template(name, data))
    return {"path": str(path), "template": _template_key(name), "kind": "word"}


def _header_row(headers):
    return [{"value": h, "bold": True, "fill": _HEADER_FILL} for h in headers]


def sales_report_workbook(entries, month=None, title=None):
    """Workbook from office sales entries (client/product/amount/...).

    'Sales' sheet lists entries with a SUM total; 'Summary' aggregates by
    status / salesperson / month with live SUMIF/COUNTIF formulas.
    """
    entries = [dict(e) for e in (entries or [])]
    if month:
        entries = [e for e in entries
                   if str(e.get("date", ""))[:7] == str(month)[:7]]
    entries.sort(key=lambda e: (str(e.get("date", "")),
                                str(e.get("client", ""))))
    headers = ["Date", "Month", "Client", "Product", "Amount", "Currency",
               "Status", "Salesperson", "Notes"]
    rows = [[{"value": title or (f"Sales Report {month}" if month
                                 else "Sales Report"),
              "bold": True, "font_size": 14}], [], _header_row(headers)]
    for entry in entries:
        rows.append([
            str(entry.get("date", "")), str(entry.get("date", ""))[:7],
            entry.get("client", ""), entry.get("product", ""),
            {"value": _tidy_number(_num(entry.get("amount")) or 0),
             "number_format": _MONEY_FMT},
            entry.get("currency", ""), entry.get("status", ""),
            entry.get("salesperson", ""), entry.get("notes", "")])
    first, last = 4, 3 + len(entries)
    if entries:
        rows.append([{"value": "TOTAL", "bold": True}, None, None, None,
                     {"formula": f"SUM(E{first}:E{last})", "bold": True,
                      "number_format": _MONEY_FMT}])
    sales_sheet = {"name": "Sales", "rows": rows,
                   "merged_cells": ["A1:I1"],
                   "column_widths": {"A": 12, "B": 10, "C": 26, "D": 24,
                                     "E": 14, "F": 10, "G": 12, "H": 16,
                                     "I": 30}}
    summary = [[{"value": "Summary", "bold": True, "font_size": 14}], []]

    def breakdown(heading, values, criteria_col):
        summary.append([{"value": heading, "bold": True, "fill": _HEADER_FILL},
                        {"value": "Count", "bold": True, "fill": _HEADER_FILL},
                        {"value": "Total", "bold": True, "fill": _HEADER_FILL}])
        for value in values:
            label = value or "(unassigned)"
            crit = '"' + str(value).replace('"', '""') + '"'
            summary.append([
                label,
                {"formula": f"COUNTIF(Sales!{criteria_col}{first}:"
                            f"{criteria_col}{last},{crit})"},
                {"formula": f"SUMIF(Sales!{criteria_col}{first}:"
                            f"{criteria_col}{last},{crit},"
                            f"Sales!E{first}:E{last})",
                 "number_format": _MONEY_FMT}])
        summary.append([])

    if entries:
        breakdown("By Status",
                  sorted({str(e.get("status", "")) for e in entries}), "G")
        breakdown("By Salesperson",
                  sorted({str(e.get("salesperson", "")) for e in entries}),
                  "H")
        breakdown("By Month",
                  sorted({str(e.get("date", ""))[:7] for e in entries}), "B")
    summary_sheet = {"name": "Summary", "rows": summary,
                     "column_widths": {"A": 26, "B": 10, "C": 16}}
    return evaluate_workbook({"sheets": [sales_sheet, summary_sheet]})


def quotation_items_workbook(items, currency="", tax_rate=0,
                             discount_percent=0, title=None, client=None,
                             number=None):
    """Quotation items sheet with line-total / subtotal / tax formulas."""
    rows = [[{"value": title or "Quotation", "bold": True, "font_size": 14}]]
    if number:
        rows.append([{"value": "Quotation No:", "bold": True}, str(number)])
    if client:
        rows.append([{"value": "Client:", "bold": True}, str(client)])
    rows.append([])
    header_row = len(rows) + 1
    rows.append(_header_row(
        ["#", "Description", "Unit", "Qty",
         f"Unit Price {currency}".strip(), "Discount %",
         f"Line Total {currency}".strip()]))
    first = header_row + 1
    for i, item in enumerate(items or [], start=1):
        r = first + i - 1
        rows.append([
            i, item.get("description", ""), item.get("unit", ""),
            _tidy_number(_num(item.get("qty")) if item.get("qty") is not None
                         else 1),
            {"value": _tidy_number(_num(item.get("unit_price")) or 0),
             "number_format": _MONEY_FMT},
            _tidy_number(_num(item.get("discount_percent")) or 0),
            {"formula": f"D{r}*E{r}*(1-F{r}/100)",
             "number_format": _MONEY_FMT}])
    last = first + max(len(items or []), 1) - 1
    totals = [("Subtotal", f"SUM(G{first}:G{last})")]
    r = last + 2
    subtotal_row = r
    rows.append([None] * 5 + [{"value": "Subtotal", "bold": True},
                              {"formula": totals[0][1], "bold": True,
                               "number_format": _MONEY_FMT}])
    if discount_percent:
        r += 1
        rows.append([None] * 5 + [
            {"value": f"Discount ({discount_percent}%)", "bold": True},
            {"formula": f"G{subtotal_row}*{discount_percent}/100",
             "number_format": _MONEY_FMT}])
    discount_row = r if discount_percent else None
    net = f"G{subtotal_row}" + (f"-G{discount_row}" if discount_row else "")
    if tax_rate:
        r += 1
        tax_row = r
        rows.append([None] * 5 + [
            {"value": f"Tax ({tax_rate}%)", "bold": True},
            {"formula": f"({net})*{tax_rate}/100",
             "number_format": _MONEY_FMT}])
        net = f"{net}+G{tax_row}"
    rows.append([None] * 5 + [
        {"value": f"Grand Total {currency}".strip(), "bold": True,
         "fill": _HEADER_FILL},
        {"formula": net, "bold": True, "fill": _HEADER_FILL,
         "number_format": _MONEY_FMT}])
    sheet = {"name": "Quotation Items", "rows": rows,
             "merged_cells": ["A1:G1"],
             "column_widths": {"A": 5, "B": 44, "C": 10, "D": 10,
                               "E": 16, "F": 12, "G": 16}}
    return evaluate_workbook({"sheets": [sheet]})


def excel_template(name, data=None):
    data = data or {}
    key = _template_key(name)
    if key == "sales-report":
        return sales_report_workbook(data.get("entries") or data.get("sales")
                                     or [], month=data.get("month"),
                                     title=data.get("title"))
    if key == "quotation-items":
        return quotation_items_workbook(
            data.get("items") or [], currency=data.get("currency", ""),
            tax_rate=data.get("tax_rate", 0),
            discount_percent=data.get("discount_percent", 0),
            title=data.get("title"), client=data.get("client"),
            number=data.get("number"))
    raise OfficeDocsError(
        f"Unknown Excel template {name!r}. "
        f"Available: {', '.join(_EXCEL_TEMPLATES)}")


def create_excel_template(path, name, data=None):
    write_xlsx(path, excel_template(name, data))
    return {"path": str(path), "template": _template_key(name),
            "kind": "excel"}


# ---------------------------------------------------------- import helpers

_HEADER_ALIASES = {
    "description": ("description", "item", "item description", "product",
                    "particulars", "name", "details"),
    "qty": ("qty", "quantity", "qnty", "count"),
    "unit": ("unit", "uom", "units"),
    "unit_price": ("unit price", "unit_price", "price", "rate",
                   "unit rate", "amount per unit"),
    "discount_percent": ("discount %", "discount", "discount_percent",
                         "disc %"),
    "date": ("date", "sale date", "order date"),
    "client": ("client", "customer", "company", "buyer", "name"),
    "product": ("product", "item", "description", "service"),
    "amount": ("amount", "total", "value", "sale amount", "grand total",
               "line total"),
    "currency": ("currency", "curr", "ccy"),
    "status": ("status", "stage", "state"),
    "salesperson": ("salesperson", "sales person", "sales rep", "owner",
                    "sold by"),
    "notes": ("notes", "note", "remarks", "comment"),
}


def _plain_rows(rows):
    if isinstance(rows, dict) and "sheets" in rows:
        rows = (rows["sheets"] or [{}])[0].get("rows") or []
    elif isinstance(rows, dict):
        rows = rows.get("rows") or []
    return [[_cell_value(c) for c in (row or [])] for row in rows]


def _header_map(rows, fields):
    """Find the header row (first 15 rows) and map field -> column index."""
    best = (0, None, {})
    for r_idx, row in enumerate(rows[:15]):
        mapping = {}
        for c_idx, value in enumerate(row):
            label = re.sub(r"\s+", " ", str(value or "")).strip().lower()
            label = re.sub(r"\s*\([a-z]{3}\)$", "", label)
            for field in fields:
                if field not in mapping and label in _HEADER_ALIASES[field]:
                    mapping[field] = c_idx
        if len(mapping) > best[0]:
            best = (len(mapping), r_idx, mapping)
    return best[1], best[2]


def _parse_money(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = re.sub(r"[^0-9.\-]", "", str(value or "").replace(",", ""))
    return _num(text)


def _parse_date_value(value):
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (int, float)) and 20000 < value < 80000:
        return _serial_to_date(value).isoformat()  # Excel serial date
    text = str(value or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y",
                "%d %b %Y", "%d %B %Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text[:10] if fmt == "%Y-%m-%d"
                                     else text, fmt).date().isoformat()
        except ValueError:
            continue
    return text


def sheet_to_items(rows):
    """Rows/sheet/workbook -> quotation items [{description, qty, unit,
    unit_price, discount_percent}]. Header row is auto-detected; total
    rows and blanks are skipped. Without headers, columns are assumed
    description, qty, unit, unit_price."""
    plain = _plain_rows(rows)
    header_idx, mapping = _header_map(
        plain, ("description", "qty", "unit", "unit_price",
                "discount_percent"))
    if "description" not in mapping:
        header_idx, mapping = -1, {"description": 0, "qty": 1, "unit": 2,
                                   "unit_price": 3}
    items = []
    for row in plain[header_idx + 1:]:
        def get(field, default=None):
            idx = mapping.get(field)
            return row[idx] if idx is not None and idx < len(row) else default
        description = str(get("description") or "").strip()
        if not description or re.match(
                r"(?i)^(sub\s*total|grand\s*total|total|tax|discount|vat)\b",
                description):
            continue
        qty = _parse_money(get("qty"))
        price = _parse_money(get("unit_price"))
        if qty is None and price is None:
            continue
        items.append({
            "description": description,
            "qty": _tidy_number(qty if qty is not None else 1),
            "unit": str(get("unit") or "").strip(),
            "unit_price": _tidy_number(price or 0),
            "discount_percent": _tidy_number(
                _parse_money(get("discount_percent")) or 0),
        })
    return items


_STATUS_SYNONYMS = {
    "quote": "quote", "quoted": "quote", "quotation": "quote",
    "sent": "sent", "pending": "sent", "open": "sent",
    "won": "won", "closed won": "won", "confirmed": "won", "order": "won",
    "paid": "paid", "payment received": "paid", "completed": "paid",
    "lost": "lost", "closed lost": "lost", "cancelled": "lost",
    "canceled": "lost", "rejected": "lost",
}


def sheet_to_sales(rows, default_currency="USD"):
    """Rows/sheet/workbook -> sales entries in office.py shape
    {date, client, product, amount, currency, status, salesperson, notes}."""
    plain = _plain_rows(rows)
    header_idx, mapping = _header_map(
        plain, ("date", "client", "product", "amount", "currency",
                "status", "salesperson", "notes"))
    if "client" not in mapping and "amount" not in mapping:
        header_idx, mapping = -1, {"date": 0, "client": 1, "product": 2,
                                   "amount": 3, "currency": 4, "status": 5,
                                   "salesperson": 6, "notes": 7}
    entries = []
    for row in plain[header_idx + 1:]:
        def get(field, default=None):
            idx = mapping.get(field)
            return row[idx] if idx is not None and idx < len(row) else default
        client = str(get("client") or "").strip()
        amount = _parse_money(get("amount"))
        if not client or re.match(r"(?i)^(total|grand\s*total)\b", client) \
                or amount is None:
            continue
        status = _STATUS_SYNONYMS.get(
            str(get("status") or "").strip().lower(), "quote")
        entries.append({
            "date": _parse_date_value(get("date")) or date.today().isoformat(),
            "client": client,
            "product": str(get("product") or "").strip(),
            "amount": _tidy_number(amount),
            "currency": str(get("currency") or default_currency).strip()
            .upper()[:3] or default_currency,
            "status": status,
            "salesperson": str(get("salesperson") or "").strip(),
            "notes": str(get("notes") or "").strip(),
        })
    return entries


# ----------------------------------------------------------- agent helpers

def _ask(chat_fn, prompt):
    if chat_fn is None:
        return None
    reply = chat_fn(prompt)
    if isinstance(reply, dict):
        reply = reply.get("content") or reply.get("text") or ""
    return str(reply).strip() or None


def _sheet_stats(sheet):
    plain = _plain_rows(sheet)
    numeric_cols = {}
    nonempty = formulas = 0
    for row in (sheet.get("rows") or []) if isinstance(sheet, dict) else []:
        for c_idx, cell in enumerate(row or []):
            if _cell_formula(cell):
                formulas += 1
            value = _cell_value(cell)
            if value is not None and value != "":
                nonempty += 1
                number = _num(value)
                if number is not None:
                    numeric_cols.setdefault(c_idx, []).append(number)
    columns = []
    header = plain[0] if plain else []
    for c_idx in sorted(numeric_cols):
        values = numeric_cols[c_idx]
        columns.append({
            "column": index_to_col(c_idx),
            "header": str(header[c_idx]) if c_idx < len(header)
            and header[c_idx] is not None else "",
            "count": len(values), "sum": _tidy_number(round(sum(values), 2)),
            "average": _tidy_number(round(sum(values) / len(values), 2)),
            "min": _tidy_number(min(values)), "max": _tidy_number(max(values)),
        })
    return {"name": sheet.get("name") if isinstance(sheet, dict) else None,
            "rows": len(plain),
            "columns": max((len(r) for r in plain), default=0),
            "nonempty_cells": nonempty, "formula_cells": formulas,
            "numeric_columns": columns}


def summarize_sheet(sheet_or_workbook, chat_fn=None):
    """Summary + stats for a sheet (or first sheet of a workbook)."""
    sheet = sheet_or_workbook
    if isinstance(sheet, dict) and "sheets" in sheet:
        sheet = (sheet["sheets"] or [{}])[0]
    sheet = evaluate_sheet(sheet)
    stats = _sheet_stats(sheet)
    preview = rows_to_csv(_plain_rows(sheet)[:30])
    summary = _ask(chat_fn,
                   "Summarise this spreadsheet for a business owner. "
                   "Mention totals, notable highs/lows and anything "
                   f"unusual. Keep it under 150 words.\n\n{preview}")
    if summary is None:
        bits = [f"Sheet '{stats['name'] or 'Sheet'}' has {stats['rows']} rows "
                f"and {stats['columns']} columns "
                f"({stats['nonempty_cells']} filled cells, "
                f"{stats['formula_cells']} formulas)."]
        for col in stats["numeric_columns"]:
            label = col["header"] or f"Column {col['column']}"
            bits.append(f"{label}: total {col['sum']}, average "
                        f"{col['average']}, min {col['min']}, "
                        f"max {col['max']} over {col['count']} values.")
        summary = " ".join(bits)
    return {"summary": summary, "stats": stats,
            "requires_approval": True, "applied": False}


def clean_data(rows_or_sheet, chat_fn=None):
    """Cleaning suggestions + a cleaned COPY (original is untouched):
    trims whitespace, drops empty rows, removes exact duplicate rows."""
    is_sheet = isinstance(rows_or_sheet, dict)
    plain = _plain_rows(rows_or_sheet)
    suggestions, cleaned, seen = [], [], set()
    trimmed = empty = duplicates = 0
    for row in plain:
        new_row = []
        for value in row:
            if isinstance(value, str) and value != value.strip():
                trimmed += 1
                value = value.strip()
            new_row.append(value if value != "" else None)
        while new_row and new_row[-1] is None:
            new_row.pop()
        if not any(v is not None for v in new_row):
            empty += 1
            continue
        key = tuple(str(v).lower() if isinstance(v, str) else v
                    for v in new_row)
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        cleaned.append(new_row)
    if trimmed:
        suggestions.append(f"Trim leading/trailing spaces in {trimmed} cells.")
    if empty:
        suggestions.append(f"Remove {empty} empty row(s).")
    if duplicates:
        suggestions.append(f"Remove {duplicates} duplicate row(s).")
    if not suggestions:
        suggestions.append("No cleaning issues found.")
    extra = _ask(chat_fn,
                 "Review this data and list any other cleaning issues "
                 "(inconsistent formats, typos, outliers) as short bullets. "
                 "Do not rewrite the data.\n\n"
                 + rows_to_csv(plain[:50]))
    result = {"suggestions": suggestions,
              "stats": {"rows_before": len(plain), "rows_after": len(cleaned),
                        "trimmed_cells": trimmed, "empty_rows": empty,
                        "duplicate_rows": duplicates},
              "requires_approval": True, "applied": False}
    if extra:
        result["ai_suggestions"] = extra
    if is_sheet and "sheets" not in rows_or_sheet:
        sheet = copy.deepcopy(rows_or_sheet)
        sheet["rows"] = cleaned
        result["cleaned_sheet"] = evaluate_sheet(sheet)
    result["cleaned_rows"] = cleaned
    return result


def _draft_result(text, kind):
    return {"kind": kind, "draft": text, "text": text,
            "requires_approval": True, "applied": False}


def draft_document(prompt, chat_fn=None, kind="letter", data=None):
    """Draft a document from a prompt; returns draft text + blocks."""
    text = _ask(chat_fn,
                f"Draft a professional {kind} document. "
                f"Request: {prompt}\n"
                "Use a clear heading, short paragraphs, and placeholders "
                "like [Name] where details are missing.")
    if text is None:
        doc = word_template(kind if _template_key(kind) in _WORD_TEMPLATES
                            else "letter", data or {})
        text = document_text(doc)
        if prompt:
            text = f"{prompt}\n\n{text}"
    blocks = []
    for para in text.split("\n\n"):
        para = para.strip()
        if para:
            blocks.append(_p(para.lstrip("# ").strip(),
                             style="Heading1" if para.startswith("#")
                             else "Normal"))
    result = _draft_result(text, kind)
    result["document"] = {"blocks": blocks, "images": [], "hyperlinks": []}
    return result


def rewrite_document(text_or_document, instruction, chat_fn=None):
    text = document_text(text_or_document) \
        if isinstance(text_or_document, dict) else str(text_or_document)
    rewritten = _ask(chat_fn,
                     f"Rewrite the following document. Instruction: "
                     f"{instruction}\nKeep all facts, names, dates and "
                     f"numbers unchanged.\n\n{text}")
    if rewritten is None:
        rewritten = text  # honest no-op without a model
    result = _draft_result(rewritten, "rewrite")
    result["changed"] = rewritten != text
    result["original"] = text
    return result


def summarize_document(text_or_document, chat_fn=None):
    text = document_text(text_or_document) \
        if isinstance(text_or_document, dict) else str(text_or_document)
    summary = _ask(chat_fn,
                   "Summarise this document in under 120 words, keeping "
                   f"names, dates and amounts.\n\n{text[:12000]}")
    if summary is None:
        sentences = re.split(r"(?<=[.!?])\s+", text.replace("\n", " "))
        summary = " ".join(s.strip() for s in sentences[:3] if s.strip())
    result = _draft_result(summary, "summary")
    result["summary"] = summary
    result["word_count"] = len(text.split())
    return result


# ------------------------------------------------------------------ backup

def backup_file(path, backup_dir=None):
    """Timestamped copy next to the file (or in backup_dir).

    'Quotation.xlsx' -> 'Quotation_20261222_104959.xlsx'. Returns the
    backup path. Call before overwriting a user's document."""
    source = Path(path)
    if not source.is_file():
        raise OfficeDocsError(f"File not found: {source}")
    folder = Path(backup_dir) if backup_dir else source.parent
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = folder / f"{source.stem}_{stamp}{source.suffix}"
    n = 2
    while target.exists():
        target = folder / f"{source.stem}_{stamp}_{n}{source.suffix}"
        n += 1
    shutil.copy2(source, target)
    return str(target)
