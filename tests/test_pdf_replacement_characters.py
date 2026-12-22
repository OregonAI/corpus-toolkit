"""Seam: corpus_toolkit.pdf_to_text.pdf_to_text over a PDF whose font has no Unicode mapping for a ligature (states-career-technical-education#103 review S3).

`pdftotext` writes such a glyph as U+FFFD ("alloca�ons" for "allocations"). A text with that character is not the
instrument's words, so the shared reader refuses it (the source becomes a stub) unless the caller supplies a mapping it has
proven from the PDF itself.

Fixtures: page 1 of New York's 2026-27 Perkins allocations (ny-perkins-allocations-2026-27, cut with pdfseparate and re-saved
with Ghostscript pdfwrite to shed shared resources; its `pdftotext -layout` output is the original page's, checked) and page
48 of the District of Columbia's Perkins V state plan (dc-perkins-plan-b, cut verbatim with pdfseparate)."""
import re
import subprocess
from pathlib import Path

import pytest

from pdf_needs import require_pdf_reader

require_pdf_reader()

from corpus_toolkit.pdf_to_text import pdf_to_text, restore_ligature_holes

PAGES = Path(__file__).resolve().parent / "fixtures" / "pdf"
NY = (PAGES / "ny-allocations-page-1.pdf").read_bytes()
DC = (PAGES / "dc-plan-page-48.pdf").read_bytes()


@pytest.mark.parametrize("raw", [NY, DC], ids=["new-york-allocations", "dc-plan-page-48"])
def test_a_pdf_whose_text_has_a_replacement_character_is_refused(raw):
    with pytest.raises(ValueError, match=r"U\+FFFD.*stub"):
        pdf_to_text(raw)


def test_the_refusal_names_the_place_it_found_the_character():
    with pytest.raises(ValueError, match="alloca"):
        pdf_to_text(NY)


def _holes(raw: bytes) -> list[str]:
    out = subprocess.run(["pdftotext", "-layout", "-", "-"], input=raw, capture_output=True, check=True).stdout.decode("utf-8")
    return sorted(set(re.findall(r"[^\W\d_]*�[^\W\d_]*", out.replace("ﬁ", "fi").replace("ﬂ", "fl"))))


def test_a_mapping_the_caller_supplies_restores_the_words_it_names():
    """CONSTRUCTED mapping, to show the mechanism only: every hole of the NY page read as `ti` (what the page prints, but
    this test proves nothing about the PDF). A real mapping is proven per document by the corpus that passes it."""
    mapping = {h: h.replace("�", "ti") for h in _holes(NY)}
    # the page also draws the font's wide "tt" glyph (which the ligature-glyph check refuses); passed here as constructed too
    text = pdf_to_text(NY, ligature_holes=mapping, ligature_glyphs={("ZKPKQK+Calibri", 0x01A9): {1: 2}})
    assert "�" not in text and "The allocations are determined" in text


def test_a_mapping_that_leaves_one_replacement_character_still_refuses():
    mapping = {h: h.replace("�", "ti") for h in _holes(NY)}
    del mapping["Sec�on"]
    with pytest.raises(ValueError, match=r"U\+FFFD.*Sec"):
        pdf_to_text(NY, ligature_holes=mapping)


def test_a_mapping_only_applies_to_whole_words():
    """"a�er" is "after"; it must not turn the tail of a longer word into "after"."""
    assert restore_ligature_holes("a\ufffder the end, and a\ufffder.", {"a\ufffder": "after"}) == "after the end, and after."
    with pytest.raises(ValueError, match="U\\+FFFD"):
        restore_ligature_holes("ma�er", {"a�er": "after"})


def test_a_mapping_entry_must_name_a_hole_and_must_not_contain_one():
    with pytest.raises(ValueError, match="mapping"):
        restore_ligature_holes("after", {"after": "later"})
    with pytest.raises(ValueError, match="mapping"):
        restore_ligature_holes("a�er", {"a�er": "a�er"})
