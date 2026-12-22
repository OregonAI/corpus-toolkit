"""Seam: `corpus_toolkit.pdf_pages.read_running_columns` (opt-in) runs the same two refusals as `pdf_to_text`: the replacement
character (U+FFFD, a lost ligature) and the ligature glyph the font reads as one letter (`corpus_toolkit.pdf_ligatures`), unless
a clearance for the bytes is passed in (corpus-toolkit#267)."""
import hashlib
from pathlib import Path

import pytest

from pdf_needs import require_pdf_reader

require_pdf_reader()

from corpus_toolkit import pdf_ligatures
from corpus_toolkit.pdf_pages import RunningFrame, read_running_columns

FIX = Path(__file__).resolve().parent / "fixtures" / "pdf"
FRAME = RunningFrame(header_bottom=72, footer_top=751)


def clearances(raw: bytes) -> list[dict]:
    """A clearance for exactly these bytes."""
    found = pdf_ligatures.wide_glyph_uses(raw)
    return [{"name": "test", "date": "2026-12-11", "pdf_sha256": hashlib.sha256(raw).hexdigest(), "glyphs": len(found),
             "uses": sum(g.uses for g in found), "evidence": "test"}]


def test_a_chapter_page_with_an_uncleared_wide_glyph_is_refused():
    raw = (FIX / "mo-csr-200-page-4.pdf").read_bytes()
    assert [g.letter for g in pdf_ligatures.wide_glyph_uses(raw)] == ["t", "f"]
    with pytest.raises(ValueError, match="ligature"):
        read_running_columns(raw, FRAME)


def test_the_same_page_is_read_once_a_clearance_covers_its_bytes():
    raw = (FIX / "mo-csr-200-page-4.pdf").read_bytes()
    assert len(read_running_columns(raw, FRAME, ligature_clearances=clearances(raw))) == 1


def test_a_cached_read_does_not_skip_the_check():
    raw = (FIX / "mo-csr-200-page-4.pdf").read_bytes()
    read_running_columns(raw, FRAME, ligature_clearances=clearances(raw))
    with pytest.raises(ValueError, match="ligature"):
        read_running_columns(raw, FRAME)


def test_a_page_whose_text_layer_has_a_replacement_character_is_refused():
    """District of Columbia's plan, page 48 (one column of prose; its text layer holds U+FFFD, so the PDF is refused whole)."""
    raw = (FIX / "dc-plan-page-48.pdf").read_bytes()
    with pytest.raises(ValueError, match="U\\+FFFD"):             # the glyph check is satisfied: only the character is left
        read_running_columns(raw, FRAME, ligature_clearances=clearances(raw))
