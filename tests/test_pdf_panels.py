"""Seam: corpus_toolkit.pdf_to_text.pdf_to_text over a page of two panels side by side (states-career-technical-education#103 item 2).

The page is the held snapshot of South Carolina's "Nontraditional CTE Programs" list (sc-scde-perkins-v-nontraditional-programs,
fetched 2026-12-04, one page): two lists of CIP-coded programs, for females on the left and for males on the right, each under
its own header row, a full-width title above them and a note on the right under the male list. `pdftotext -layout` prints the
lists interleaved line by line. The expected order is derived here from the word boxes (`pdftotext -bbox`), not from the
reader: every word left of the gutter by height, then every word right of it."""
import re
import subprocess
from collections import Counter
from pathlib import Path

from pdf_needs import require_pdf_reader

require_pdf_reader()

from corpus_toolkit.pdf_to_text import pdf_to_text

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pdf"
PDF = FIXTURES / "sc-nontraditional-programs.pdf"
GUTTER = 315          # any x in the free strip between the lists: the left list ends at 310.7 points, the right begins at 349.2


def _boxes():
    out = subprocess.run(["pdftotext", "-bbox", str(PDF), "-"], capture_output=True, check=True).stdout.decode("utf-8")
    return [(float(a), float(b), float(c), float(d), t) for a, b, c, d, t in
            re.findall(r'xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">(.*?)</word>', out)]


def _codes_by_side():
    words = [w for w in _boxes() if re.fullmatch(r"\d{6}", w[4]) and w[1] > 120]
    left = sorted((w for w in words if w[0] < GUTTER), key=lambda w: w[1])
    right = sorted((w for w in words if w[0] >= GUTTER), key=lambda w: w[1])
    return [w[4] for w in left], [w[4] for w in right]


def test_the_two_lists_are_read_one_after_the_other_each_top_to_bottom():
    left, right = _codes_by_side()
    assert len(left) > 30 and len(right) >= 5
    text = pdf_to_text(PDF.read_bytes())
    assert re.findall(r"\b\d{6}\b", text) == left + right


def test_no_line_joins_a_program_of_one_list_with_the_other():
    text = pdf_to_text(PDF.read_bytes())
    for line in text.splitlines():
        assert len(re.findall(r"\b\d{6}\b", line)) <= 1, line
    assert not any("Mechatronics" in l and "Note:" in l for l in text.splitlines())


def test_a_title_that_wraps_stays_beside_its_code_in_its_own_list():
    lines = [l.strip() for l in pdf_to_text(PDF.read_bytes()).splitlines()]
    i = lines.index("111003")
    assert "Computer and Information Systems" in lines[i - 1:i + 2] and "Security/Information Assurance" in lines[i - 1:i + 2]


def test_the_full_width_title_is_read_first_and_the_headers_of_both_lists_are_kept():
    text = pdf_to_text(PDF.read_bytes())
    assert text.index("Nontraditional CTE Programs") < text.index("Nontraditional Programs for Females") \
        < text.index("Nontraditional Programs for Males")
    assert text.count("CIP Code") == 2


def test_the_page_keeps_every_letter_and_digit_that_pdftotext_prints_and_adds_none():
    layout = subprocess.run(["pdftotext", "-layout", str(PDF), "-"], capture_output=True, check=True).stdout.decode("utf-8")
    k = lambda s: Counter(re.sub(r"[\W_]+", "", s).casefold())
    assert k(pdf_to_text(PDF.read_bytes())) == k(layout)


def _plain_lines(path: Path) -> list[str]:
    out = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, check=True).stdout.decode("utf-8")
    return [l.strip() for l in out.replace("\f", "\n").splitlines() if l.strip()]


def test_a_contents_page_with_a_gutter_and_a_repeated_heading_is_not_split():
    """Page 5 of the Alabama Hospitality and Tourism course of study (al-cos-hosp-2024, cut verbatim): titles on the left, page
    numbers on the right, and the words "Table of Contents" on the left and in the page head. An earlier version of the rule,
    without the baseline test, split it."""
    path = FIXTURES / "al-cos-hosp-2024-page-5.pdf"
    assert [l.strip() for l in pdf_to_text(path.read_bytes()).splitlines() if l.strip()] == _plain_lines(path)


def test_a_table_whose_rows_run_across_the_page_is_not_split():
    """Page 21 of Colorado's secondary pathways table (co-cte-secondary-pathways-2026-27, cut verbatim)."""
    path = FIXTURES / "co-pathways-page-21.pdf"
    assert [l.strip() for l in pdf_to_text(path.read_bytes()).splitlines() if l.strip()] == _plain_lines(path)


MO_PLAN_PAGE_80 = FIXTURES / "mo-state-plan-page-80.pdf"


def test_a_six_column_indicator_table_is_not_split():
    """Page 80 of Missouri's state plan (mo-state-plan-career-education, cut verbatim with pdfseparate): a table of
    Perkins indicators with six columns, one indicator per row. Its left and right halves both start "Column Column
    Column", the one thing the rule's repeated-header test used to ask for, and the page was kept whole only by a
    baseline share of 0.28 against a limit of 0.25."""
    path = MO_PLAN_PAGE_80
    assert [l.strip() for l in pdf_to_text(path.read_bytes()).splitlines() if l.strip()] == _plain_lines(path)


def test_the_repeated_header_alone_keeps_the_six_column_table_whole(monkeypatch):
    """The baseline limit is loosened to 0.30 (it would split the page: the share is 0.28), so only the header test is
    left standing between the table and the split. A header of one word repeated ("Column", "Column", "Column") is
    not two panels' header: it needs at least two distinct words."""
    from corpus_toolkit import pdf_pages
    monkeypatch.setattr(pdf_pages, "MAX_ALIGNED", 0.30)
    path = MO_PLAN_PAGE_80
    assert [l.strip() for l in pdf_to_text(path.read_bytes()).splitlines() if l.strip()] == _plain_lines(path)
