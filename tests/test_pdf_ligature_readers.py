"""Seam: corpus_toolkit.pdf_to_text.pdf_to_text over a PDF with a ligature glyph the font reads as one letter
(`corpus_toolkit.pdf_ligatures`, corpus-toolkit#267). The page is page 48 of the District of Columbia's Perkins V state plan
(cut verbatim with pdfseparate); `HOLES` is the mapping of its replacement characters that states-career-technical-education
proved from the PDF."""
import hashlib
from pathlib import Path

import pytest
import yaml

from pdf_needs import require_pdf_reader

require_pdf_reader()

from corpus_toolkit.pdf_ligatures import load_clearances, wide_glyph_uses
from corpus_toolkit.pdf_to_text import pdf_to_text

FIX = Path(__file__).resolve().parent / "fixtures" / "pdf"
PAGE_48 = (FIX / "dc-plan-page-48.pdf").read_bytes()
DC_GLYPH = ("VGVLAX+Calibri", 0x01A9)
HOLES = {
    'addi\ufffdonal': 'additional',
    'a\ufffder': 'after',
    'defini\ufffdons': 'definitions',
    'determina\ufffdon': 'determination',
    'educa\ufffdon': 'education',
    'exis\ufffdng': 'existing',
    'gradua\ufffdon': 'graduation',
    'iden\ufffdfied': 'identified',
    'iden\ufffdfy': 'identify',
    'iden\ufffdfying': 'identifying',
    'ini\ufffdal': 'initial',
    'instruc\ufffdonal': 'instructional',
    'introduc\ufffdon': 'introduction',
    'mee\ufffdng': 'meeting',
    'na\ufffdonal': 'national',
    'occupa\ufffdons': 'occupations',
    'opportuni\ufffdes': 'opportunities',
    'par\ufffdcipa\ufffdng': 'participating',
    'poten\ufffdal': 'potential',
    'poten\ufffdally': 'potentially',
    'programma\ufffdc': 'programmatic',
    'ques\ufffdons': 'questions',
    'representa\ufffdves': 'representatives',
    '\ufffdmes': 'times',
}


def test_pdf_to_text_refuses_a_pdf_with_such_a_glyph():
    with pytest.raises(ValueError, match=r"VGVLAX\+Calibri.*0x01A9.*stub"):
        pdf_to_text(PAGE_48, ligature_holes=HOLES)


def test_pdf_to_text_reads_it_when_the_caller_proves_the_glyph():
    text = pdf_to_text(PAGE_48, ligature_holes=HOLES, ligature_glyphs={DC_GLYPH: {1: 3}})
    assert "Commitee" in text           # the reader does not rewrite; the caller that proved the glyph restores the words


def test_pdf_to_text_reads_it_when_the_caller_passes_a_clearance_for_its_bytes(tmp_path):
    path = tmp_path / "c.yml"
    path.write_text(yaml.safe_dump({"clearances": [{
        "name": "dc-page-48", "date": "2026-12-11", "evidence": "test", "pdf_sha256": hashlib.sha256(PAGE_48).hexdigest(),
        "glyphs": 1, "uses": 3}]}))
    assert "Commitee" in pdf_to_text(PAGE_48, ligature_holes=HOLES, ligature_clearances=load_clearances(path))


def test_a_pdf_without_such_a_glyph_reads_as_before():
    plain = (FIX / "al-cos-hosp-2024-page-5.pdf").read_bytes()
    assert wide_glyph_uses(plain) == []
    assert pdf_to_text(plain)
