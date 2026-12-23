"""Seam: every place in the PDF reader that reads the text of a poppler tool (`pdftotext`, `pdftohtml`) decodes it strictly (states-career-technical-education#116 item 4).

The tool writes U+FFFD itself (a ligature no font maps) as valid UTF-8, so a replacing decode was never needed to keep
that character; it could only turn bytes that are NOT valid UTF-8 into U+FFFD, which a caller's proven ligature mapping
(`restore_ligature_holes`) would then restore as if the PDF had drawn it. Output that is not UTF-8 is refused (ValueError,
so the source stays a stub)."""
import subprocess
from pathlib import Path

import pytest

from pdf_needs import require_pdf_reader

require_pdf_reader()

from corpus_toolkit import pdf_pages
from corpus_toolkit.pdf_to_text import pdf_to_text, tool_text

TOOLKIT = Path(__file__).resolve().parent.parent / "corpus_toolkit"
READERS = ("pdf_to_text.py", "pdf_pages.py", "pdf_ligatures.py")
BAD = b"caf\xe9 allocations\n"                  # Latin-1 bytes: not UTF-8


def fake_tool(monkeypatch, stdout: bytes):
    monkeypatch.setattr(subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr=b""))


SEAMS = {
    "pdf_to_text": lambda: pdf_to_text(b"%PDF"),
    "pdftohtml_xml": lambda: pdf_pages.pdftohtml_xml(b"%PDF"),
    "pdf_pages._crop": lambda: pdf_pages._crop(b"%PDF", 1, 0, 10, 0, 10),
    "pdf_pages._bbox_pages": lambda: pdf_pages._bbox_pages(b"%PDF"),
    "pdf_pages._raw_strip": lambda: pdf_pages._raw_strip(b"%PDF", 1, 0, 10),
}


@pytest.mark.parametrize("seam", SEAMS)
def test_output_that_is_not_utf8_is_refused_and_never_replaced(monkeypatch, seam):
    fake_tool(monkeypatch, BAD)
    with pytest.raises(ValueError, match="not valid UTF-8"):
        SEAMS[seam]()


def test_a_replacement_character_the_tool_wrote_is_kept_as_the_tool_wrote_it():
    assert tool_text("alloca�ons".encode(), "pdftotext") == "alloca�ons"


def test_the_refusal_names_the_tool_and_the_byte():
    with pytest.raises(ValueError, match=r"pdftotext.*0xe9 at offset 3"):
        tool_text(BAD, "pdftotext")


def test_no_pdf_reader_replaces_undecodable_bytes():
    """A source scan that can fail: the only replacing decode left is the UTF-16 of a font's ToUnicode map (pdf_ligatures)."""
    found = [(name, line.strip()) for name in READERS
             for line in (TOOLKIT / name).read_text(encoding="utf-8").splitlines()
             if "decode(" in line and ('"replace"' in line or "errors=" in line)]
    assert found == [("pdf_ligatures.py", 'return ((b"\\0" + raw) if len(raw) % 2 else raw).decode("utf-16-be", "replace")')]


# Bytes poppler cannot open: an empty body, an error page saved as .pdf.
UNREADABLE = (b"", b"not a pdf", b"<!DOCTYPE html><title>Not found</title>")


@pytest.mark.parametrize("raw", UNREADABLE)
@pytest.mark.parametrize("read", [pdf_to_text, pdf_pages.pdftohtml_xml], ids=["pdf_to_text", "pdftohtml_xml"])
def test_bytes_poppler_cannot_open_are_a_value_error_and_still_a_called_process_error(read, raw):
    """The contract is text or a ValueError. A caller written against the corpus's copies catches CalledProcessError, so it is
    that too."""
    with pytest.raises(ValueError) as refusal:
        read(raw)
    assert isinstance(refusal.value, subprocess.CalledProcessError)
