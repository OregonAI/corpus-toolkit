"""PDF files as text, read with poppler's `pdftotext -layout` (corpus-toolkit#267, ADR-0020).

`pdf_to_text(raw)` returns the text or raises ValueError; it never returns a text with a known hole. Needs the `pdf` extra
(`corpus-toolkit[pdf]`, pypdf) and poppler-utils (`pdftotext`, `pdftohtml`). Generic; no corpus-specific knowledge: what a corpus
knows about one of its files (pages that are figures, a proven ligature mapping, a recorded clearance) is passed in.

Also here, for a corpus reader that runs a poppler tool itself and wants the same rules: `tool_text` (strict decoding),
`restore_ligature_holes` (the refusal of U+FFFD, or a proven mapping) and `LIGATURES`.

The output is public surface (ADR-0020 point 3): the full contract is in docs/format-readers.md. This is not the text the
drift hash and verification read a PDF as (`corpus_toolkit.repo`), which repairs nothing and refuses nothing of this."""
from __future__ import annotations

import re
import subprocess

from corpus_toolkit.pdf_ligatures import check_ligature_glyphs

MIN_PDF_WORDS = 30   # below this a PDF is a scan (or an image-only page), not a text document


# pdftotext emits a typographic ligature glyph where a PDF used one ("conﬁgured"). It is the
# same letters, but keyword search cannot match "conﬁgured" against "configured".
LIGATURES = {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi",
              "\ufb04": "ffl", "\ufb05": "st", "\ufb06": "st"}


class PdfReaderError(ValueError):
    """A poppler the reader cannot use. A ValueError, as `DocxReaderError` is, so a caller that already refuses bad input with
    ValueError keeps working. The reader's refusals of a PDF's content are plain ValueErrors."""


class _PopplerFailed(subprocess.CalledProcessError, ValueError):
    """A poppler tool that could not read the PDF (an empty body, an error page saved as .pdf, a corrupt file). A ValueError,
    because that is what a reader refuses with, and still the CalledProcessError the corpus's copies raised."""


def _poppler(cmd: list[str], input: bytes | None = None) -> subprocess.CompletedProcess:
    """One run of a poppler tool, its output captured; a tool that fails raises `_PopplerFailed`."""
    try:
        return subprocess.run(cmd, input=input, capture_output=True, check=True)
    except subprocess.CalledProcessError as e:
        raise _PopplerFailed(e.returncode, e.cmd, e.output, e.stderr) from None
    except FileNotFoundError:
        raise PdfReaderError(f"{cmd[0]} is not installed: the PDF reader needs poppler-utils (`pdftotext`, `pdftohtml`)") from None


def restore_ligature_holes(text: str, holes: dict[str, str] | None = None) -> str:
    """`text` with each word of `holes` (a word with U+FFFD in it, to the word it is) written as the word it is, then a
    refusal if any U+FFFD is left. A font with no Unicode mapping for a ligature glyph (`ti`, `ft`) makes pdftotext write the
    replacement character ("alloca\ufffdons"); a text with one is not the instrument's words, so the source becomes a stub
    unless the caller has PROVEN what each hole is from the PDF itself (the same word printed intact elsewhere, the glyph's
    shape) and passes it here. A word is replaced only as a whole word, so "a\ufffder" never reaches inside "ma\ufffder"."""
    for hole, word in (holes or {}).items():
        if "\ufffd" not in hole or "\ufffd" in word:
            raise ValueError(f"a ligature mapping must map a word holding U+FFFD to a word without it, not {hole!r}: {word!r}")
        text = re.sub(rf"(?<![^\W\d_]){re.escape(hole)}(?![^\W\d_])", lambda _: word, text)
    if "\ufffd" in text:
        at = text.index("\ufffd")
        raise ValueError(f"the PDF's text layer has a character no font maps (U+FFFD, a lost ligature) near "
                         f"{text[max(0, at - 20):at + 20]!r}: what it stands for is not proven, make the entry a stub")
    return text


def tool_text(stdout: bytes, tool: str) -> str:
    """What a poppler tool (`pdftotext`, `pdftohtml`) printed, as text. Strict: the tools write UTF-8, and write U+FFFD
    themselves (a ligature no font maps) as valid UTF-8, which this keeps for the callers' own refusal or proven mapping
    (`restore_ligature_holes`). Bytes that are NOT UTF-8 are refused (ValueError, so the source stays a stub), never turned
    into U+FFFD, where a mapping that names U+FFFD words would restore them as if the PDF had drawn them."""
    try:
        return stdout.decode("utf-8")
    except UnicodeDecodeError as e:
        raise ValueError(f"{tool} wrote bytes that are not valid UTF-8 (byte 0x{stdout[e.start]:02x} at offset {e.start}): "
                         "its text cannot be read as the PDF's words, make the entry a stub") from None


def pdf_to_text(raw: bytes, no_text_pages=(), ligature_holes: dict[str, str] | None = None,
                ligature_glyphs: dict[tuple[str, int], dict[int, int]] | None = None,
                ligature_clearances: list[dict] | None = None) -> str:
    """`pdftotext -layout`, as the drift detector reads PDFs, with form feeds and trailing
    space removed and ligature glyphs written as their letters. Page headers, footers and
    column layout are kept: removing furniture per document would be editing the instrument.
    A page with no words (a scanned page) makes the whole PDF a refusal, because the text
    would silently lack that page; only pages the caller lists in `no_text_pages` (a
    figure, a blank page or a scanned form it has looked at) are let through, and a listed page
    that does have text is refused too, so the list stays true. A text with a replacement character (U+FFFD: a ligature
    the font does not map) is refused unless `ligature_holes` names every such word, see `restore_ligature_holes`. A PDF that draws a
    glyph its font reads as one letter (t f i l h) yet sets about two letters wide (the "tt" of "Commitee") is refused too, unless
    `ligature_glyphs` carries the caller's proof of that glyph or `ligature_clearances` holds a clearance recorded for these
    bytes, see `pdf_ligatures`; the proof only lets the PDF be read: the caller rewrites the words it proved."""
    text = tool_text(_poppler(["pdftotext", "-layout", "-", "-"], raw).stdout, "pdftotext")
    pages = text.split("\f")
    if len(pages) > 1 and not pages[-1].strip():
        pages.pop()
    empty = [n for n, page in enumerate(pages, 1) if not page.split()]
    listed = sorted(set(no_text_pages))
    if [n for n in empty if n not in listed]:
        raise ValueError(f"PDF page(s) {', '.join(str(n) for n in empty if n not in listed)} "
                         f"have no text layer (a scan): needs OCR, make the entry a stub, or list the "
                         f"page as no_text_pages if it is a figure or blank")
    if [n for n in listed if n not in empty]:
        raise ValueError(f"seed entry lists page(s) {', '.join(str(n) for n in listed if n not in empty)} "
                         f"as no_text_pages but the PDF has text there")
    text = text.translate(str.maketrans(LIGATURES))
    from corpus_toolkit.pdf_pages import repair_pages   # imported here: pdf_pages imports this module; doubled layers and two-panel pages are rewritten, see its docstring
    pages = repair_pages(raw, [p.translate(str.maketrans(LIGATURES)) for p in pages])
    text = "\f".join(pages)
    text = "\n".join(line.rstrip() for line in text.replace("\f", "\n").split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text).strip("\n") + "\n"
    text = restore_ligature_holes(text, ligature_holes)
    check_ligature_glyphs(raw, ligature_glyphs, ligature_clearances)
    if len(text.split()) < MIN_PDF_WORDS:
        raise ValueError("PDF has no text layer (a scan): needs OCR, make the entry a stub")
    return text
