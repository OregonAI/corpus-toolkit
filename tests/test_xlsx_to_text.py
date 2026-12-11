"""Seam: corpus_toolkit.xlsx_to_text.xlsx_to_text (corpus-toolkit#239, ADR-0020).

Workbooks are built with openpyxl in the tests; the real-bytes tests read tests/fixtures/xlsx/ (see its
README). Needs the `xlsx` extra: skipped without openpyxl on a developer machine only, and in CI (CI=true)
a missing openpyxl FAILS the module, so it cannot pass unread."""
import datetime
import hashlib
import io
import os
import re
import zipfile
from pathlib import Path

import pytest

if not os.environ.get("CI"):
    pytest.importorskip("openpyxl", reason="the xlsx extra (openpyxl) is not installed")
import openpyxl

from corpus_toolkit import xlsx_to_text as xt
from corpus_toolkit.xlsx_to_text import xlsx_to_text

FIX = Path(__file__).resolve().parent / "fixtures" / "xlsx"


def book(build) -> bytes:
    wb = openpyxl.Workbook()
    build(wb)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---- layout -------------------------------------------------------------------------------------

def test_each_sheet_is_a_line_naming_it_then_its_rows_with_cells_joined_by_bars():
    def build(wb):
        ws = wb.active
        ws.title = "State Focus List"
        ws.append(["Code", "Credential"])
        ws.append(["A1", "Welder"])
        wb.create_sheet("Bundles").append(["x", "y"])
    assert xlsx_to_text(book(build)) == "State Focus List\nCode | Credential\nA1 | Welder\n\nBundles\nx | y\n"


def test_empty_rows_and_trailing_empty_cells_are_dropped_but_inner_gaps_keep_their_columns():
    def build(wb):
        ws = wb.active
        ws.title = "S"
        ws.append(["a", None, "c", None, None])
        ws.append([None, None])
        ws.append([None, "b"])
    assert xlsx_to_text(book(build)) == "S\na |  | c\n| b\n"


def test_whitespace_inside_a_cell_is_one_space_so_a_row_stays_one_line():
    def build(wb):
        ws = wb.active
        ws.title = "S"
        ws.append(["Line one\nline  two ", "  x "])
    assert xlsx_to_text(book(build)) == "S\nLine one line two | x\n"


def test_a_merged_cell_is_written_once_where_it_starts():
    def build(wb):
        ws = wb.active
        ws.title = "S"
        ws.append(["Heading", None, None, "tail"])
        ws.append(["r1", "v", "w", "z"])
        ws.merge_cells("A1:C1")
        ws.append(["tall", "p"])
        ws.append([None, "q"])
        ws.merge_cells("A3:A4")
    assert xlsx_to_text(book(build)) == "S\nHeading | tail\nr1 | v | w | z\ntall | p\nq\n"


def test_a_sheet_name_is_written_without_the_spaces_around_it():
    def build(wb):
        wb.active.title = " Padded name "
        wb.active.append(["a"])
    assert xlsx_to_text(book(build)) == "Padded name\na\n"


# ---- hidden content -----------------------------------------------------------------------------

def test_a_hidden_sheet_with_text_is_mirrored_after_the_visible_sheets_under_a_line_that_marks_it_hidden():
    def build(wb):
        ws = wb.active
        ws.title = "Shown"
        ws.append(["a"])
        wb.create_sheet("Hidden").append(["SECRET-SHEET", "x"])
        wb["Hidden"].sheet_state = "hidden"
        wb.create_sheet("VeryHidden").append(["SECRET-VH"])
        wb["VeryHidden"].sheet_state = "veryHidden"
        wb.create_sheet("Late").append(["b"])
        wb.create_sheet("EmptyHidden")
        wb["EmptyHidden"].sheet_state = "hidden"
    assert xlsx_to_text(book(build)) == (
        "Shown\na\n\nLate\nb\n\nSheet (hidden in the workbook): Hidden\nSECRET-SHEET | x\n\n"
        "Sheet (hidden in the workbook): VeryHidden\nSECRET-VH\n")


def test_hidden_rows_and_columns_are_skipped_and_counted_when_they_hold_text():
    def build(wb):
        ws = wb.active
        ws.title = "Shown"
        ws.append(["a", "SECRET-COL", "c"])
        ws.append(["SECRET-ROW", "x", "y"])
        ws.append(["d", "e", "f"])
        ws.column_dimensions["B"].hidden = True
        ws.row_dimensions[2].hidden = True
    assert xlsx_to_text(book(build)) == (
        "Shown\na | c\nd | f\n\nHidden rows and columns with text, not mirrored: 1 row, 1 column\n")


def test_hidden_rows_and_columns_with_no_text_add_nothing():
    def build(wb):
        ws = wb.active
        ws.title = "Shown"
        ws.append(["a", None, "c"])
        ws.append([None, None, None])
        ws.column_dimensions["B"].hidden = True
        ws.row_dimensions[2].hidden = True
    assert xlsx_to_text(book(build)) == "Shown\na | c\n"


def test_a_column_range_hidden_in_one_dimension_entry_hides_every_column_in_it():
    def build(wb):
        ws = wb.active
        ws.title = "S"
        ws.append(["a", "b", "c", "d"])
        ws.column_dimensions.group("B", "C", hidden=True)
    assert xlsx_to_text(book(build)).startswith("S\na | d\n")


def test_the_marker_lines_are_public_constants_a_caller_can_find_in_the_text():
    def build(wb):
        ws = wb.active
        ws.title = "Shown"
        ws.append(["a", "b"])
        ws.column_dimensions["B"].hidden = True
        wb.create_sheet("Tracker").append(["t"])
        wb["Tracker"].sheet_state = "hidden"
    text = xlsx_to_text(book(build))
    assert f"{xt.HIDDEN_SHEET_PREFIX}Tracker" in text.splitlines()
    assert any(l.startswith(xt.HIDDEN_SKIPPED_PREFIX) for l in text.splitlines())


# ---- values -------------------------------------------------------------------------------------

def with_cached(raw: bytes, values: dict) -> bytes:
    """Excel stores a formula's last result beside it; openpyxl cannot write one, so put `<v>` in by hand
    ({cell: result}, numeric results only), as a workbook saved by Excel carries it."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                xml = data.decode()
                for ref, v in values.items():
                    start = xml.index(f'<c r="{ref}">')
                    end = xml.index("</c>", start)
                    xml = xml[:start] + xml[start:end].replace("<v />", f"<v>{v}</v>") + xml[end:]
                data = xml.encode()
            dst.writestr(item, data)
    return out.getvalue()


def test_a_formula_is_read_as_the_result_the_workbook_cached_never_as_the_formula():
    def build(wb):
        ws = wb.active
        ws.title = "S"
        ws.append([1, 2, "=SUM(A1:B1)"])
    assert xlsx_to_text(with_cached(book(build), {"C1": 3})) == "S\n1 | 2 | 3\n"


def test_a_formula_with_no_cached_result_refuses_the_workbook():
    def build(wb):
        wb.active.append([1, 2, "=SUM(A1:B1)"])
    with pytest.raises(ValueError, match="C1 is a formula with no cached value"):
        xlsx_to_text(book(build))


def test_numbers_booleans_and_text_are_written_as_the_workbook_shows_them():
    def build(wb):
        ws = wb.active
        ws.title = "S"
        ws.append([7, 7.0, 2.5, True, False, "007", 1234567, 0.1 + 0.2])
    assert xlsx_to_text(book(build)) == "S\n7 | 7 | 2.5 | TRUE | FALSE | 007 | 1234567 | 0.3\n"


def with_raw_value(raw: bytes, ref: str, text: str) -> bytes:
    """Put `text` in as the stored `<v>` of numeric cell `ref`: openpyxl normalises floats on save, a workbook
    saved by Excel can carry the full 17-digit value."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                xml, n = re.subn(rf'(<c r="{ref}"[^>]*><v>)[^<]*(</v>)', rf"\g<1>{text}\g<2>", data.decode())
                assert n == 1
                data = xml.encode()
            dst.writestr(item, data)
    return out.getvalue()


def test_binary_float_noise_stored_in_the_workbook_is_not_shown():
    def build(wb):
        ws = wb.active
        ws.title = "S"
        ws.append([1.0, 1.0])
    raw = with_raw_value(with_raw_value(book(build), "A1", "0.30000000000000004"), "B1", "2.9999999999999996")
    assert xlsx_to_text(raw) == "S\n0.3 | 3\n"


def test_a_tie_rounds_half_up_not_to_even():
    def build(wb):
        ws = wb.active
        ws.title = "S"
        ws.append([2.5, 0.125])
        ws["A1"].number_format = "0"
        ws["B1"].number_format = "0.00"
    assert xlsx_to_text(book(build)) == "S\n3 | 0.13\n"


def test_a_negative_number_keeps_its_sign_under_a_thousands_format():
    def build(wb):
        ws = wb.active
        ws.title = "S"
        ws.append([-1234.5, -0.5])
        ws["A1"].number_format = "#,##0.00"
        ws["B1"].number_format = "0%"
    assert xlsx_to_text(book(build)) == "S\n-1,234.50 | -50%\n"


def test_a_number_format_that_shows_a_percent_decimals_or_separators_is_applied():
    def build(wb):
        ws = wb.active
        ws.title = "S"
        ws.append([0.85, 0.125, 1234.5, 1234567, 12.3456, 3.0])
        for cell, fmt in zip(ws[1], ["0%", "0.0%", "#,##0.00", "#,##0", "0.00", "0.0"]):
            cell.number_format = fmt
    assert xlsx_to_text(book(build)) == "S\n85% | 12.5% | 1,234.50 | 1,234,567 | 12.35 | 3.0\n"


def test_a_dollar_format_writes_the_dollar_sign():
    def build(wb):
        ws = wb.active
        ws.title = "S"
        ws.append([1234.5, 12])
        ws["A1"].number_format = "$#,##0.00"
        ws["B1"].number_format = '"$"#,##0'
    assert xlsx_to_text(book(build)) == "S\n$1,234.50 | $12\n"


def test_a_zero_padded_format_keeps_its_leading_zeros_as_a_cip_code_column_shows_them():
    def build(wb):
        ws = wb.active
        ws.title = "S"
        ws.append([18301, 460101, 7])
        for cell, fmt in zip(ws[1], ["000000", "000000", "00"]):
            cell.number_format = fmt
    assert xlsx_to_text(book(build)) == "S\n018301 | 460101 | 07\n"


def test_a_format_the_reader_does_not_render_writes_the_stored_number_as_general_would():
    def build(wb):
        ws = wb.active
        ws.title = "S"
        ws.append([0.5, 1234.5])
        ws["A1"].number_format = "# ?/?"
        ws["B1"].number_format = "0.00E+00"
    assert xlsx_to_text(book(build)) == "S\n0.5 | 1234.5\n"


def test_dates_are_written_as_iso_and_a_time_of_day_only_when_the_cell_has_one():
    def build(wb):
        ws = wb.active
        ws.title = "S"
        ws.append([datetime.datetime(2026, 5, 21), datetime.datetime(2026, 5, 21, 14, 30), datetime.time(9, 5)])
    assert xlsx_to_text(book(build)) == "S\n2026-05-21 | 2026-05-21 14:30:00 | 09:05:00\n"


def test_a_plain_date_format_is_written_as_the_cell_shows_it():
    def build(wb):
        ws = wb.active
        ws.title = "S"
        d = datetime.datetime(2026, 10, 8)
        ws.append([d] * 8)
        for cell, fmt in zip(ws[1], ["mm-dd-yy", "m/d/yyyy;@", "m\\-yyyy", "d-mmm-yy", "mmmm d, yyyy", "yyyy-mm-dd",
                                     "dd/mm/yyyy", "mmm yyyy"]):
            cell.number_format = fmt
    assert xlsx_to_text(book(build)) == (
        "S\n10/8/2026 | 10/8/2026 | 10-2026 | 8-Oct-26 | October 8, 2026 | 2026-10-08 | 08/10/2026 | Oct 2026\n")


def test_a_date_format_with_a_time_or_anything_else_unusual_falls_back_to_iso():
    def build(wb):
        ws = wb.active
        ws.title = "S"
        ws.append([datetime.datetime(2026, 10, 8, 14, 30), datetime.datetime(2026, 10, 8)])
        ws["A1"].number_format = "h:mm AM/PM"
        ws["B1"].number_format = "[$-409]dddd"
    assert xlsx_to_text(book(build)) == "S\n2026-10-08 14:30:00 | 2026-10-08\n"


@pytest.mark.parametrize("fmt", ["dddd, mmmm d, yyyy", "ddd d-mmm", "mmmmm", "dddd", "mmmmmm yyyy"])
def test_a_date_format_the_reader_cannot_render_exactly_falls_back_to_iso(fmt):
    def build(wb):
        ws = wb.active
        ws.title = "S"
        ws.append([datetime.datetime(2026, 10, 8)])
        ws["A1"].number_format = fmt
    assert xlsx_to_text(book(build)) == "S\n2026-10-08\n"


def test_built_in_date_format_22_is_month_day_year_with_a_24_hour_clock():
    def build(wb):
        ws = wb.active
        ws.title = "S"
        ws.append([datetime.datetime(2026, 7, 5, 9, 4)])
        ws["A1"].number_format = "m/d/yy h:mm"       # the string openpyxl stores as built-in id 22
    raw = book(build)
    # pin the premise: the cell really carries built-in id 22, so the lookup (not the custom-format path) runs
    cell = openpyxl.load_workbook(io.BytesIO(raw))["S"]["A1"]
    assert cell._style.numFmtId == 22
    assert xlsx_to_text(raw) == "S\n7/5/2026 9:04\n"


def test_a_cell_error_is_written_as_the_workbook_shows_it():
    def build(wb):
        ws = wb.active
        ws.title = "S"
        ws["A1"] = "#N/A"
        ws["A1"].data_type = "e"
    assert xlsx_to_text(book(build)) == "S\n#N/A\n"


# ---- refusals -----------------------------------------------------------------------------------

def test_a_macro_workbook_is_refused():
    raw = book(lambda wb: wb.active.append(["a"]))
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as src, zipfile.ZipFile(out, "w") as dst:
        for item in src.infolist():
            dst.writestr(item, src.read(item.filename))
        dst.writestr("xl/vbaProject.bin", b"\xd0\xcf\x11\xe0")
    with pytest.raises(xt.XlsxReaderError, match="macro"):
        xlsx_to_text(out.getvalue())


def test_a_workbook_whose_content_types_say_macro_enabled_is_refused():
    raw = book(lambda wb: wb.active.append(["a"]))
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as src, zipfile.ZipFile(out, "w") as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "[Content_Types].xml":
                data = data.replace(b"spreadsheetml.sheet.main+xml", b"ms-excel.sheet.macroEnabled.main+xml")
            dst.writestr(item, data)
    with pytest.raises(xt.XlsxReaderError, match="macro"):
        xlsx_to_text(out.getvalue())


def test_a_password_protected_workbook_is_refused():
    # An encrypted .xlsx is an OLE compound file (the same magic as a legacy .xls), not a zip.
    with pytest.raises(xt.XlsxReaderError, match="password-protected"):
        xlsx_to_text(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600)


def test_bytes_that_are_not_a_workbook_are_refused():
    with pytest.raises(xt.XlsxReaderError, match="not an .xlsx workbook"):
        xlsx_to_text(b"<html>not a workbook</html>")


def test_a_zip_that_is_not_a_workbook_is_refused():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", "<d/>")
    with pytest.raises(xt.XlsxReaderError, match="no xl/workbook.xml"):
        xlsx_to_text(out.getvalue())


def test_a_workbook_with_nothing_to_read_is_refused():
    with pytest.raises(xt.XlsxReaderError, match="no text"):
        xlsx_to_text(book(lambda wb: None))


def test_every_refusal_is_a_value_error_so_a_caller_that_refuses_bad_input_with_it_keeps_working():
    assert issubclass(xt.XlsxReaderError, ValueError)


def test_importing_the_module_without_openpyxl_names_the_extra(monkeypatch):
    import importlib
    import sys
    monkeypatch.setitem(sys.modules, "openpyxl", None)          # `import openpyxl` raises ImportError
    monkeypatch.delitem(sys.modules, "corpus_toolkit.xlsx_to_text")
    with pytest.raises(ImportError, match=r"corpus-toolkit\[xlsx\]"):
        importlib.import_module("corpus_toolkit.xlsx_to_text")


# ---- real workbooks (bytes fetched 2026-12-05 through a corpus Fetcher, unchanged; see the README) ----

def real(name: str) -> str:
    return xlsx_to_text((FIX / name).read_bytes())


def test_real_njdoe_credential_list_keeps_cip_leading_zeros_and_mirrors_its_hidden_sheet_last():
    """CIP columns are a 000000 number format, the workbook's second sheet ('Credential Change Tracker') is
    hidden, and rows 141 and 145-148 and column O are hidden but empty."""
    text = real("nj-ivc-list.xlsx")
    lines = text.splitlines()
    assert lines[0] == "Approved Credential List"
    assert ("Approved Veterinary Associate | National Association of Veterinary Technicians in America | "
            "Agriculture, Food & Natural Resources | Tier II | New 2025 | 018301") in lines
    marker = lines.index("Sheet (hidden in the workbook): Credential Change Tracker")
    assert marker > lines.index("End of worksheet")
    assert any(l.startswith("Preparation for Refinish | I-Car | ") and l.endswith("| 2/1/2025") for l in lines[marker:])
    assert "Hidden rows and columns" not in text


def test_built_in_date_format_14_is_written_as_excel_shows_it_in_en_us_not_as_openpyxls_mm_dd_yy():
    """The Kentucky version-history dates are built-in format 14: Excel (en-US) shows 10/28/2026."""
    text = real("ky-valid-industry-certifications-2026-27.xlsx")
    dates = [l.split(" | ")[2] for l in text.splitlines() if l.startswith(("1.2 | ", "1.1 | ", "1.0 | "))]
    assert dates == ["10/28/2026", "10/20/2026", "7/15/2026"]


def test_real_iowa_list_writes_its_m_yyyy_dates_as_the_cell_shows_them():
    """The Iowa IRC list carries a `m\\-yyyy` format on 36 cells: month-year, not an ISO date."""
    text = real("ia-irc-list-by-tier.xlsx")
    assert text.splitlines()[0]
    assert any(re.search(r"\| \d{1,2}-20\d\d( \||$)", l) for l in text.splitlines())
    assert "00:00:00" not in text


# ---- a row whose first cell is empty starts at its pipe (corpus-toolkit#251) ---------------------

def test_a_row_with_an_empty_first_cell_starts_at_its_pipe_not_after_a_space():
    def build(wb):
        ws = wb.active
        ws.title = "S"
        ws.append([None, "b"])
        ws.append([None, None, "c"])
        ws.append(["a", None, "c"])
        ws.append(["a", "b"])
    assert xlsx_to_text(book(build)) == "S\n| b\n|  | c\na |  | c\na | b\n"


# SHA-256 of each fixture's text as v1.40.1 wrote it, with the leading space before a pipe removed
# (measured on the unfixed reader, not derived from this one). Equal digests prove the fix changed
# nothing but that space; the Iowa, Kentucky and New Jersey files have 2, 3 and 0 such rows.
# To regenerate after an intentional reader change: unpack the previous release (`git archive v1.40.1 corpus_toolkit`
# into a scratch dir), read each fixture with that copy's reader (xlsx_to_text(raw)),
# and print `hashlib.sha256(re.sub(r'(?m)^ \|', '|', text).encode()).hexdigest()`.
_DIGESTS_V1_40_1_LEADING_SPACE_REMOVED = {
    "ia-irc-list-by-tier.xlsx": "97ab1bf07324daa602cc285e7e413cf95088f42ab2356e8438f46b074fcac131",
    "ky-valid-industry-certifications-2026-27.xlsx": "b13f684487c9424f5d0cd1062ee18bd10d555e53a73172f8e6d83fd5fd371e64",
    "nj-ivc-list.xlsx": "3a6ce759dd965aa5529cbd3eee9179b5d008245d381add520473ce2d85496d24",
}


@pytest.mark.parametrize("name", sorted(_DIGESTS_V1_40_1_LEADING_SPACE_REMOVED))
def test_the_row_start_fix_changes_nothing_else_in_any_fixtures_text(name):
    text = xlsx_to_text((FIX / name).read_bytes())
    assert not any(l.startswith(" |") for l in text.splitlines())
    assert hashlib.sha256(text.encode()).hexdigest() == _DIGESTS_V1_40_1_LEADING_SPACE_REMOVED[name]
