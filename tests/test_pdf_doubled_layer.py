"""Seam: corpus_toolkit.pdf_to_text.pdf_to_text over PDFs whose text layer is doubled by an invisible copy (states-career-technical-education#103 item 1).

Fixtures (in tests/fixtures/pdf/) are single pages cut with pdfseparate from two held Missouri snapshots,
`mo-irc-guidance-previous` (pages 2 and 8) and `mo-irc-guidance-2026-27` (pages 2, 7 and 47), fetched 2026-12-04. Pages 2, 7 and 8
were then re-saved with Ghostscript pdfwrite to shed the document's shared resources (250 KB each become 70-95 KB); the reader's
output on each is identical before and after, checked. Page 47 is verbatim, because a re-save changed which check fires on it.
On those pages DESE's banner and its "Back to Table of Contents" link are in the file twice: once visible, once as a second text
object in a font with opacity 0 (`pdftohtml -xml` reports it as `opacity="0.000000"`), drawn over the first. `pdftotext -layout`
prints the two together, offset: "Thisisis the thePrevious". The expected lines are the visible layer as `pdftotext -raw` reads it, which keeps the layers apart."""
import re
import subprocess
from pathlib import Path

import pytest

from pdf_needs import require_pdf_reader

require_pdf_reader()

from corpus_toolkit.pdf_to_text import pdf_to_text

FIX = Path(__file__).resolve().parent / "fixtures" / "pdf"

BANNER_PREVIOUS = ("Created October 2026 – This is the Previous System Guidance Document which can be used for class of 2027 "
                   "and 2028 (can also use “new system guidance”). You must use the “new system guidance” "
                   "for class of 2029 and 2030.")
BANNER_NEW = ("Updated September 2026 – “New System” Guidance (Class of 2029 and 2030 MUST be under this system.)")


def _squash(text: str) -> str:
    return " ".join(text.split())


def _raw(path: Path) -> str:
    return subprocess.run(["pdftotext", "-raw", str(path), "-"], capture_output=True, check=True).stdout.decode("utf-8")


@pytest.mark.parametrize("name", ["mo-irc-previous-page-2.pdf"])
def test_the_banner_of_the_previous_system_guidance_is_read_once_in_the_visible_layers_own_words(name):
    text = pdf_to_text((FIX / name).read_bytes())
    assert _squash(text).count(BANNER_PREVIOUS) == 1
    assert "Thisisis" not in text and "thePrevious" not in text
    assert '"new system guidance"' not in text           # the invisible copy's straight quotes


@pytest.mark.parametrize("name", ["mo-irc-2026-27-page-2.pdf", "mo-irc-2026-27-page-7.pdf"])
def test_the_banner_and_back_links_of_the_new_system_guidance_are_read_once(name):
    text = pdf_to_text((FIX / name).read_bytes())
    assert _squash(text).count(BANNER_NEW) == 1
    assert "Tableofof" not in text and "TableofofContents" not in text
    assert _squash(text).count("Back to Table of Contents") == 1


@pytest.mark.parametrize("name", ["mo-irc-previous-page-2.pdf", "mo-irc-2026-27-page-2.pdf"])
def test_the_page_keeps_every_letter_of_the_visible_layer_and_nothing_else(name):
    """Independent of the reader: `pdftotext -raw` lists the visible layer and the invisible copy as separate lines, the
    copy being a line whose letters and digits another line has too. The result has every letter and digit of the raw page
    less the second line of each such pair, and no other."""
    path = FIX / name
    text = _squash(pdf_to_text(path.read_bytes()))
    letters = lambda s: sorted(re.sub(r"[\W_]+", "", s).casefold())
    kept, seen = [], set()
    for line in (l for l in _raw(path).splitlines() if l.strip()):
        k = "".join(letters(line))
        if k in seen:
            continue
        seen.add(k)
        kept.append(line)
    assert len(kept) < len([l for l in _raw(path).splitlines() if l.strip()]), "fixture has no invisible copy"
    assert letters(text) == letters(" ".join(kept))


def _letters(text: str) -> list[str]:
    return sorted(re.sub(r"[\W_]+", "", text).casefold())


def test_invisible_copies_of_links_inside_table_cells_are_dropped_and_the_visible_table_is_read_as_printed():
    """The partial copies (states-career-technical-education#103 item 1). Page 8 of the previous system guidance has, besides the doubled banner, invisible
    text (opacity 0) laid over two e-mail addresses and the word "to" in table cells, so `pdftotext -layout` prints
    "NKitler@nccer.orgto / to". The copies are not whole lines, so they are not rewritten band by band: the page is read with
    the invisible text left out, which is the page's visible layer in the order `pdftotext -layout` gives it. The address is in
    the visible text three times (the Carpentry, Construction and Electrical rows) and must be printed three times."""
    path = FIX / "mo-irc-previous-page-8.pdf"
    text = pdf_to_text(path.read_bytes())
    assert text.count("NKitler@nccer.org") == 3
    assert "nccer.orgto" not in text
    assert _squash(text).count("Contact Nicole Kitler at 386-518-6922 or email NKitler@nccer.org to") == 2
    assert "NKitler@nccer.org to set up and purchase the exam." in text
    # Independent oracle: pdftotext -raw lists every letter of both layers; the invisible copies are the two addresses, the
    # word "to" and the banner line printed again at the end. Nothing else may be missing and nothing added.
    banner_copy = next(l for l in reversed(_raw(path).splitlines()) if l.startswith("Created October 2026"))
    extra = _letters(banner_copy + " NKitler@nccer.org NKitler@nccer.org to")
    left = list(_letters(_raw(path)))
    for ch in extra:
        left.remove(ch)
    assert _letters(text) == left


PAGES = FIX


def test_visible_text_inside_the_strip_of_a_doubled_line_is_read_once_with_the_invisible_copy_left_out():
    """Page 47 of the 2026-27 guidance (mo-irc-guidance-2026-27, cut verbatim with pdfseparate): the cluster headings
    "Aircraft Mechanics, Airframe - CIP Code 47.0607" are in the file twice, once invisible, and the visible text
    "STS Cluster #14:" lies in the strip of one of them and is not its twin, so the band rule cannot place the words and
    refuses. The page is read with the invisible text left out of the file (rule 3 of corpus_toolkit/pdf_pages.py), which prints the
    visible layer as it is drawn: the heading words once, the banner and the back link once."""
    text = _squash(pdf_to_text((PAGES / "mo-irc-2026-27-page-47.pdf").read_bytes()))
    assert text.count("Aircraft Mechanics, Airframe – CIP Code 47.0607") == 1
    assert text.count("Aircraft Mechanics, Powerframe – CIP Code 47.0608") == 1
    assert text.count("STS Cluster #14:") == 3
    assert text.count("Back to Table of Contents") == 1
    assert text.count("Updated September 2026") == 1


def test_a_page_with_invisible_text_that_is_not_in_the_visible_text_is_refused():
    """Page 2 of Missouri's Perkins V state plan (mo-perkins-v-state-plan, cut with pdfseparate and re-saved with Ghostscript
    -dPDFSETTINGS=/screen, 1 MB to 107 KB; the re-save dropped the 'Lbl' structure tags the original's invisible layer has, so this
    fixture is NOT a verbatim cut and shows only the second defect): its invisible layer has lines in the document's own words
    with a superscript footnote mark ('(Check one):²', 'one box below):³') that the visible layer prints on another line or
    not at all, so three invisible lines are not a run of the visible text of their lines (measured on this file). The 'Lbl' tags
    and the scanned page 3 of the whole plan are refused too, but that is not shown here; no fixture of them is kept.
    Which text is the document's is not certain and the PDF is refused (the entry stays a stub)."""
    with pytest.raises(ValueError, match="is not all in the visible text on its lines"):
        pdf_to_text((PAGES / "mo-perkins-plan-page-2.pdf").read_bytes())


def test_a_page_whose_invisible_text_is_not_taken_out_by_the_stripped_file_is_refused(monkeypatch):
    """CONSTRUCTED. If the changed file still has the invisible text (the file shows it another way than the alpha), the
    page is refused and never read with the copy in it."""
    from corpus_toolkit import pdf_pages
    monkeypatch.setattr(pdf_pages, "_strip_invisible_text", lambda raw, pages: raw)
    with pytest.raises(ValueError, match="taking it out of the file changed the visible text"):
        pdf_to_text((PAGES / "mo-irc-previous-page-8.pdf").read_bytes())


def test_a_repaired_page_that_lost_a_word_is_refused(monkeypatch):
    """Check (c). CONSTRUCTED: no held page trips it, so the repair is made to go wrong on purpose. A real page (page 2 of
    the previous guidance, repaired correctly) has its first band's first line cut by one word, as a faulty band would
    leave it; the letters of the result then differ from those of the page as pdftotext read it, less the invisible copy,
    and the PDF is refused."""
    from corpus_toolkit import pdf_pages
    real = pdf_pages._doubled_bands

    def faulty(elements):
        bands = real(elements)
        if bands:
            first = bands[0]
            bands[0] = first._replace(lines=[" ".join(first.lines[0].split()[:-1])] + first.lines[1:])
        return bands

    monkeypatch.setattr(pdf_pages, "_doubled_bands", faulty)
    with pytest.raises(ValueError, match="letters of the repaired page"):
        pdf_to_text((FIX / "mo-irc-previous-page-2.pdf").read_bytes())


def test_a_page_of_invisible_text_with_no_visible_twin_is_left_exactly_as_pdftotext_prints_it():
    """Page 1 of Missouri's Perkins V state determined performance levels FY21-FY24 (mo-perkins-sdpl-fy21-fy24, re-saved
    with Ghostscript -dPDFSETTINGS=/screen to shrink the 300 dpi scan image; `pdftotext -layout` and `-raw` output equal the
    original's, checked): every one of its 69 text elements is in a font with opacity 0 (a scan's recognised text) and nothing is
    visible text, so there is no copy to remove and the page is read as pdftotext -layout prints it."""
    path = PAGES / "mo-sdpl-fy21-fy24-page-1.pdf"
    layout = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, check=True).stdout.decode("utf-8")
    plain = "\n".join(l.rstrip() for l in layout.replace("\f", "\n").split("\n"))     # what pdf_to_text always does
    assert pdf_to_text(path.read_bytes()) == re.sub(r"\n{3,}", "\n\n", plain).strip("\n") + "\n"


@pytest.mark.parametrize("tool", ["_xml_pages", "_bbox_pages"])
def test_a_pdf_poppler_cannot_read_with_its_other_tools_is_refused_not_read_unchecked(monkeypatch, tool):
    """`pdftotext -layout` reads the file but `pdftohtml` or `pdftotext -bbox` fails on it: the checks cannot run, so the
    reader refuses (the entry stays a stub) and never publishes the text without them."""
    from corpus_toolkit import pdf_pages

    def fails(raw):
        raise subprocess.CalledProcessError(1, "pdftohtml")

    monkeypatch.setattr(pdf_pages, tool, fails)
    with pytest.raises(ValueError, match="stub"):
        pdf_to_text((PAGES / "co-pathways-page-21.pdf").read_bytes())


# ---- the guards of rule 3, each proved by a CONSTRUCTED fault: no held page trips them, so each is made to go wrong on purpose ----

def test_a_stripped_file_whose_visible_text_changed_is_refused(monkeypatch):
    """Check (b), its visible half. The file read with its invisible text left out is made to report one visible text element
    with other words, as if the removal had touched the visible layer; the invisible text is gone, so only this half can
    refuse, and the page is never read from that file."""
    from corpus_toolkit import pdf_pages
    real, calls = pdf_pages._xml_pages, []

    def changed(raw):
        pages = real(raw)
        calls.append(raw)
        if len(calls) > 1:
            first = next(i for i, e in enumerate(pages[0]) if not e.invisible and e.text.strip())
            pages[0][first] = pages[0][first]._replace(text=pages[0][first].text + " moved")
        return pages

    monkeypatch.setattr(pdf_pages, "_xml_pages", changed)
    with pytest.raises(ValueError, match="taking it out of the file changed the visible text"):
        pdf_to_text((PAGES / "mo-irc-previous-page-8.pdf").read_bytes())


def test_a_refused_page_that_also_shows_two_panels_is_refused(monkeypatch):
    """Check (d). The page-8 fixture is read by rule 3; its word boxes are made to show two panels, and the page is refused
    because two defects on one page are not read here."""
    from corpus_toolkit import pdf_pages
    monkeypatch.setattr(pdf_pages, "_panel_bands", lambda *a: [object()])
    with pytest.raises(ValueError, match="also has two panels"):
        pdf_to_text((PAGES / "mo-irc-previous-page-8.pdf").read_bytes())


def test_a_page_read_without_its_invisible_text_that_has_other_letters_than_the_page_less_its_copy_is_refused(monkeypatch):
    """Check (c). pdftotext's reading of the changed file is made to print three letters the page does not have; the letters
    of the new page then differ from those of the page as pdftotext read it less the invisible copy, and the page is refused."""
    from corpus_toolkit import pdf_pages
    real, inputs = subprocess.run, []

    def run(cmd, *a, **k):
        done = real(cmd, *a, **k)
        if cmd[:2] == ["pdftotext", "-layout"] and isinstance(k.get("input"), bytes):
            inputs.append(k["input"])
            if k["input"] != inputs[0]:                       # the changed file, not the original
                done.stdout = done.stdout.replace(b"\f", b"zzz\f", 1)
        return done

    monkeypatch.setattr(pdf_pages.subprocess, "run", run)
    with pytest.raises(ValueError, match="are not those of the page as pdftotext read it less the invisible copy"):
        pdf_to_text((PAGES / "mo-irc-previous-page-8.pdf").read_bytes())


def test_an_object_painted_while_the_alpha_is_zero_is_refused():
    """The strip cannot tell the text inside a form XObject painted while the alpha is 0 from the page's own, so it refuses.
    CONSTRUCTED: a one-page PDF whose content is `q /G0 gs /F0 Do Q`, with G0 an ExtGState whose `ca` is 0."""
    from io import BytesIO
    from pypdf import PdfWriter
    from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, FloatObject, NameObject
    from corpus_toolkit import pdf_pages
    writer = PdfWriter()
    page = writer.add_blank_page(width=200, height=200)
    gs = DictionaryObject({NameObject("/ca"): FloatObject(0)})
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/ExtGState"): DictionaryObject({NameObject("/G0"): writer._add_object(gs)})})
    content = DecodedStreamObject()
    content.set_data(b"q /G0 gs /F0 Do Q")
    page[NameObject("/Contents")] = writer._add_object(content)
    out = BytesIO()
    writer.write(out)
    with pytest.raises(ValueError, match="an object is painted while the alpha is 0"):
        pdf_pages._strip_invisible_text(out.getvalue(), {1})


def test_an_invisible_text_whose_letters_are_in_the_visible_text_in_another_order_is_refused(monkeypatch):
    """Check (a) asks for the invisible element's letters in order, not only the same letters somewhere on its lines.
    CONSTRUCTED: the first invisible element of the page-8 fixture is reported with its letters reversed, so every letter is
    among the visible text of its lines but no word of it is."""
    from corpus_toolkit import pdf_pages
    real, calls = pdf_pages._xml_pages, []

    def reversed_ghost(raw):
        pages = real(raw)
        calls.append(raw)
        if len(calls) == 1:
            i = next(i for i, e in enumerate(pages[0]) if e.invisible and len(pdf_pages._key(e.text)) > 4)
            pages[0][i] = pages[0][i]._replace(text=pages[0][i].text[::-1])
        return pages

    monkeypatch.setattr(pdf_pages, "_xml_pages", reversed_ghost)
    with pytest.raises(ValueError, match="is not all in the visible text on its lines"):
        pdf_to_text((PAGES / "mo-irc-previous-page-8.pdf").read_bytes())
