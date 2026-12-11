"""Excel workbooks (.xlsx) as text, read with openpyxl (corpus-toolkit#239, ADR-0020).

Needs the `xlsx` extra (`corpus-toolkit[xlsx]`). Generic; no corpus-specific knowledge: what a
corpus says about how it read a workbook (its conversion notes) stays in the corpus.

The reader assumes every workbook is read as en-US shows it: Excel's built-in number formats that depend on the
viewer's locale (ids 14 and 22) are rendered as en-US (m/d/yyyy, m/d/yyyy h:mm).
"""
from __future__ import annotations

import datetime
import io
import re
import zipfile
from decimal import ROUND_HALF_UP, Decimal

from corpus_toolkit._table_row import join_row

try:
    import openpyxl
except ImportError as exc:      # the extra is optional: say which one to install
    raise ImportError("corpus_toolkit.xlsx_to_text needs openpyxl: install the extra, "
                      "`pip install 'corpus-toolkit[xlsx]'`") from exc


class XlsxReaderError(ValueError):
    """A workbook the reader will not turn into text. A ValueError, so a caller that already refuses bad
    input with ValueError keeps working."""


HIDDEN_SHEET_PREFIX = "Sheet (hidden in the workbook): "
# The text after HIDDEN_SKIPPED_PREFIX ("N row(s), M column(s)") is stable public surface (ADR-0020 point 3): a corpus
# parses it, so do not reword it.
HIDDEN_SKIPPED_PREFIX = "Hidden rows and columns with text, not mirrored: "


def _covered(ws) -> set[tuple[int, int]]:
    """(row, column) of every merged cell except the one the merge starts at: a merged cell is written once."""
    covered = set()
    for rng in ws.merged_cells.ranges:
        for r in range(rng.min_row, rng.max_row + 1):
            for c in range(rng.min_col, rng.max_col + 1):
                if (r, c) != (rng.min_row, rng.min_col):
                    covered.add((r, c))
    return covered


def _hidden_columns(ws) -> set[int]:
    """Column numbers hidden by a column-dimension entry (one entry may span a range of columns)."""
    hidden = set()
    for dim in ws.column_dimensions.values():
        if dim.hidden and dim.min and dim.max:
            hidden.update(range(dim.min, dim.max + 1))
    return hidden


# The number formats that are applied: an optional dollar sign, an optional thousands separator, an integer part and
# decimal places, an optional percent sign. Any other format (a fraction, a scientific number, a negative-number
# section, a unit suffix) is not guessed at: the stored number is written as General would show it.
_SIMPLE_FORMAT = re.compile(r'^(?P<cur>"?\$"?)?(?P<sep>#,##)?(?P<int>0+)(?:\.(?P<dec>0+))?(?P<pct>%)?$')

# A date format that is only year, month and day tokens with separators: written as the cell shows it. Only the
# token runs below are rendered (yy, yyyy; m to mmmm; d, dd): a longer run (`dddd` is a weekday name, `mmmmm` a
# one-letter month), a locale prefix, a quoted literal, a time or an era is not guessed at: the date is written in ISO.
_RUNS = re.compile(r"y+|m+|d+|.")
_ALLOWED = {"y": (2, 4), "m": (1, 2, 3, 4), "d": (1, 2)}
_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"]
# Built-in number formats Excel draws by the viewer's locale. The reader assumes en-US for every workbook and renders
# them as en-US shows them (14 as m/d/yyyy, 22 as m/d/yyyy h:mm); openpyxl names them mm-dd-yy and m/d/yy h:mm,
# which Excel does not show.
_BUILTIN_EN_US = {14: "m/d/yyyy", 22: "m/d/yyyy h:mm"}


def _date(v: datetime.datetime, fmt: str) -> str | None:
    """The date as `fmt` shows it, or None when the format is not one this reader renders exactly."""
    plain = fmt.split(";")[0].replace("\\", "").lower()
    if plain == "m/d/yyyy h:mm":
        return f"{v.month}/{v.day}/{v.year:04d} {v.hour}:{v.minute:02d}"
    runs = _RUNS.findall(plain)
    if not runs:
        return None
    parts = {"yyyy": f"{v.year:04d}", "yy": f"{v.year % 100:02d}", "mmmm": _MONTHS[v.month - 1],
             "mmm": _MONTHS[v.month - 1][:3], "mm": f"{v.month:02d}", "m": str(v.month),
             "dd": f"{v.day:02d}", "d": str(v.day)}
    out = []
    for run in runs:
        if run[0] in _ALLOWED:
            if len(run) not in _ALLOWED[run[0]]:
                return None
            out.append(parts[run])
        elif run in "-/. ,":
            out.append(run)
        else:
            return None
    return "".join(out)


def _general(v: float | int) -> str:
    """A number as the General format shows it: no trailing `.0`, and no binary noise past 15 digits."""
    if isinstance(v, float):
        v = float(f"{v:.15g}")
        if v == int(v) and abs(v) < 1e15:
            return str(int(v))
    return str(v)


def _number(value, fmt: str) -> str:
    m = _SIMPLE_FORMAT.match(fmt)
    if not m:
        return _general(value)
    d = Decimal(f"{float(value):.15g}")
    if m["pct"]:
        d *= 100
    places = len(m["dec"] or "")
    d = d.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    shown = f"{abs(d):,.{places}f}" if m["sep"] else f"{abs(d):.{places}f}"
    width = len(m["int"]) + (places + 1 if places else 0)    # leading zeros of a `000000` format
    shown = shown.zfill(width) if not m["sep"] else shown
    return ("-" if d < 0 else "") + (("$" if m["cur"] else "") + shown) + ("%" if m["pct"] else "")


def _cell_text(cell) -> str:
    v = cell.value
    if v is None:
        return ""
    if isinstance(v, bool):
        shown = "TRUE" if v else "FALSE"
    elif isinstance(v, datetime.datetime) and (
            plain := _date(v, _BUILTIN_EN_US.get(cell._style.numFmtId, cell.number_format))) is not None:
        shown = plain
    elif isinstance(v, datetime.datetime):
        shown = v.date().isoformat() if v.time() == datetime.time(0) else v.isoformat(sep=" ")
    elif isinstance(v, (datetime.date, datetime.time)):
        shown = v.isoformat()
    elif isinstance(v, (int, float)):
        shown = _number(v, cell.number_format)
    else:
        shown = str(v)
    return " ".join(shown.split())


def _rows(ws) -> tuple[list[str], int, int]:
    """The sheet's lines, and how many hidden rows and hidden columns held text and were left out."""
    covered, hidden = _covered(ws), _hidden_columns(ws)
    lines, hidden_rows, hidden_cols = [], 0, set()
    for r, row in enumerate(ws.iter_rows(), 1):
        texts = {c.column: _cell_text(c) for c in row if (r, c.column) not in covered}
        if ws.row_dimensions[r].hidden:
            hidden_rows += any(texts.values())
            continue
        hidden_cols.update(col for col in hidden if texts.get(col))
        cells = [t for col, t in texts.items() if col not in hidden]
        while cells and not cells[-1]:
            cells.pop()
        if cells:
            lines.append(join_row(cells))
    return lines, hidden_rows, len(hidden_cols)


def _check_cached(raw: bytes, wb) -> None:
    """A formula whose result the workbook did not save would be read as an empty cell: refuse the workbook."""
    formulas = openpyxl.load_workbook(io.BytesIO(raw))
    for ws in formulas.worksheets:
        for row in ws.iter_rows():
            for c in row:
                if c.data_type == "f" and wb[ws.title][c.coordinate].value is None:
                    raise XlsxReaderError(f"sheet {ws.title!r} cell {c.coordinate} is a formula with no cached value "
                                     f"(the workbook was not saved by a spreadsheet program): its result is unknown")


def _open(raw: bytes) -> None:
    """Refuse what cannot be mirrored faithfully: not a workbook, an encrypted one, a macro workbook."""
    if raw.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        raise XlsxReaderError("password-protected (or a legacy .xls) workbook: an encrypted .xlsx is an OLE file and cannot be read")
    try:
        names = zipfile.ZipFile(io.BytesIO(raw)).namelist()
        content_types = zipfile.ZipFile(io.BytesIO(raw)).read("[Content_Types].xml")
    except (zipfile.BadZipFile, KeyError):
        raise XlsxReaderError("not an .xlsx workbook (not a zip with a [Content_Types].xml)") from None
    if "xl/workbook.xml" not in names:
        raise XlsxReaderError("not an .xlsx workbook (no xl/workbook.xml)")
    if "xl/vbaProject.bin" in names or b"macroEnabled" in content_types:
        raise XlsxReaderError("a macro-enabled workbook (.xlsm) is not read")


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def xlsx_to_text(raw: bytes) -> str:
    """The text of every visible sheet in workbook order, then every hidden sheet that has text under a line that
    marks it hidden: a line with the sheet's name, then each row that has text with its cells joined by ' | '.
    Hidden rows and columns are left out; a closing line counts those that held text."""
    _open(raw)
    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True)
    _check_cached(raw, wb)
    blocks, shown_rows, skipped_rows, skipped_cols = [], 0, 0, 0
    for ws in sorted(wb.worksheets, key=lambda w: w.sheet_state != "visible"):    # stable: workbook order within each
        lines, hr, hc = _rows(ws)
        skipped_rows, skipped_cols = skipped_rows + hr, skipped_cols + hc
        if ws.sheet_state == "visible":
            shown_rows += len(lines)
            blocks.append("\n".join([ws.title.strip(), *lines]))
        elif lines:
            blocks.append("\n".join([f"{HIDDEN_SHEET_PREFIX}{ws.title.strip()}", *lines]))
    if not shown_rows:
        raise XlsxReaderError("the workbook has no text in any visible sheet")
    if skipped_rows or skipped_cols:
        blocks.append(f"{HIDDEN_SKIPPED_PREFIX}{_plural(skipped_rows, 'row')}, {_plural(skipped_cols, 'column')}")
    return "\n\n".join(blocks) + "\n"
