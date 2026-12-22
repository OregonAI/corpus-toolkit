"""Seam: the PDF reader's two requirements that pip may leave out (corpus-toolkit#267): the `pdf` extra (pypdf) and poppler-utils.
Each is reported by name, the way `docx_to_text` reports pandoc and `xlsx_to_text` reports openpyxl."""
import subprocess
import sys
from pathlib import Path

import pytest

from pdf_needs import require_pdf_reader

require_pdf_reader()

from corpus_toolkit import pdf_pages
from corpus_toolkit.pdf_to_text import PdfReaderError, pdf_to_text

FIX = Path(__file__).resolve().parent / "fixtures" / "pdf"
PAGE = (FIX / "al-cos-hosp-2024-page-5.pdf").read_bytes()
FRAME = pdf_pages.RunningFrame(header_bottom=72, footer_top=751)

READS = {
    "pdf_to_text": lambda: pdf_to_text(PAGE),
    "read_running_columns": lambda: pdf_pages.read_running_columns(PAGE, FRAME),
    "repair_pages": lambda: pdf_pages.repair_pages(PAGE, ["x"]),
    "pdftohtml_xml": lambda: pdf_pages.pdftohtml_xml(PAGE),
}


@pytest.mark.parametrize("read", READS)
def test_without_poppler_the_refusal_names_the_tool_and_the_package(tmp_path, monkeypatch, read):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(PdfReaderError, match=r"pdfto(text|html) is not installed.*poppler-utils"):
        READS[read]()
    assert issubclass(PdfReaderError, ValueError)


@pytest.mark.parametrize("module", ["pdf_to_text", "pdf_pages", "pdf_ligatures"])
def test_without_the_extra_the_import_names_it(module):
    """A fresh interpreter in which `import pypdf` fails."""
    code = f"import sys; sys.modules['pypdf'] = None; import corpus_toolkit.{module}"
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          cwd=Path(__file__).resolve().parent.parent)
    assert proc.returncode != 0
    assert "pip install 'corpus-toolkit[pdf]'" in proc.stderr


def test_the_html_reader_needs_neither():
    code = ("import sys; sys.modules['pypdf'] = None; from corpus_toolkit import html_reader as h; "
            "print(h.line('<p>a</p>'))")
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env={"PATH": ""},
                          cwd=Path(__file__).resolve().parent.parent)
    assert (proc.returncode, proc.stdout) == (0, "a\n"), proc.stderr
