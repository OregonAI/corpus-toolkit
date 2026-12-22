"""Pages of a PDF that `pdftotext -layout` cannot read in order, and how they are read instead (corpus-toolkit#267;
states-career-technical-education#103, where these rules were written).

Two defects are repaired here, each only where the file itself shows it and each checked before it is trusted. When a page
shows the defect but the check is not met, the PDF is refused (`ValueError`) so the source stays a stub; a page that shows
neither defect is left exactly as `pdftotext -layout` printed it, so no other document changes.

1. A doubled text layer: a second copy of a line of text, drawn over the first in a font whose opacity is 0 (`pdftohtml -xml`
   reports `opacity="0.000000"` for the font). `pdftotext` reads both, offset, so every word comes out twice and mixed
   ("Thisisis the thePrevious"). The rule: an invisible text element is the second copy only when the visible text elements
   inside its box spell, letter for letter (letters and digits, case ignored), the same text. Only then are both read as the
   visible copy, one line per invisible element, in the words the visible copy prints (curly quotes and dashes stay as the
   visible layer has them). An invisible element with no visible twin is not a copy: when it is on a page with no twin at
   all (a scan's recognised text, the only text there is) the page is left alone, and when it is on a page that also has
   twins the page is refused.
2. Side-by-side panels (two-column pages): see `_panel_bands`.
3. Partial invisible copies: on a page the rule of 1 refuses (invisible words laid over e-mail addresses, link text or a
   heading inside a table cell, which are not whole lines and cannot be told from their neighbours by place), the page is read
   with its invisible text left out of the file: see `_ghost_free_pages`, which proves it before the page is trusted.

A page is rewritten as bands from top to bottom. A band that is neither defect is `pdftotext -layout` over that strip of the
page (`-x -y -W -H`; a character belongs to a strip by its baseline, so every strip edge is put where no text is). The result
is checked against the page as `pdftotext -layout` read it: every letter and digit of the page is in the result, no more
and no fewer, except the invisible copies. Needs the `pdf` extra (`corpus-toolkit[pdf]`, pypdf) and poppler-utils (`pdftotext`, `pdftohtml`). `pdf_to_text` applies
`repair_pages` to every PDF; the columns rule at the end is opt-in. The full contract is in docs/format-readers.md."""
from __future__ import annotations

import functools
import html as html_mod
import itertools
import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from typing import NamedTuple

from corpus_toolkit.pdf_ligatures import check_ligature_glyphs
from corpus_toolkit.pdf_to_text import LIGATURES, restore_ligature_holes, tool_text

_EDGE = 1.0           # points added to each side of a band so that the whole line is inside it
_TWIN_SLACK = 3.0     # points a visible element may stick out of the invisible element's box and still be its twin


def _key(text: str) -> str:
    """Letters and digits only, case ignored: what "the same text" means for a visible line and its invisible copy."""
    return re.sub(r"[\W_]+", "", text.translate(str.maketrans(LIGATURES))).casefold()


def _letters(text: str) -> Counter:
    return Counter(_key(text))


class Element(NamedTuple):
    """One text element of `pdftohtml -xml -zoom 1` (so its units are points, y down): a run of one line in one font."""
    top: float
    left: float
    width: float
    height: float
    text: str
    invisible: bool

    @property
    def bottom(self) -> float:
        return self.top + self.height

    @property
    def right(self) -> float:
        return self.left + self.width


def pdftohtml_xml(raw: bytes, zoom: float | None = None) -> str:
    """`pdftohtml -xml`: every piece of text with its position and font. `zoom=1` makes the units points (poppler's default
    is 1.5)."""
    with tempfile.TemporaryDirectory() as tmp:                 # pdftohtml cannot read standard input
        pdf = Path(tmp) / "plan.pdf"
        pdf.write_bytes(raw)
        return tool_text(subprocess.run(["pdftohtml", "-xml", "-i", *(["-zoom", str(zoom)] if zoom else []), "-stdout", str(pdf)],
                              capture_output=True, check=True).stdout, "pdftohtml")


def _xml_pages(raw: bytes) -> list[list[Element]]:
    """The text elements of every page. A font is invisible when its fontspec has an opacity of 0."""
    xml = pdftohtml_xml(raw, zoom=1)
    pages: list[list[Element]] = []
    invisible: set[str] = set()
    for m in re.finditer(r'<page number="\d+"|<fontspec ([^>]*)/?>|<text ([^>]*)>(.*?)</text>', xml, flags=re.S):
        if m.group(0).startswith("<page"):
            pages.append([])             # font ids are the document's: a page uses the fontspecs of an earlier page
        elif m.group(1) is not None:
            a = dict(re.findall(r'(\w+)="([^"]*)"', m.group(1)))
            if "opacity" in a and float(a["opacity"]) == 0.0:
                invisible.add(a["id"])
            else:
                invisible.discard(a["id"])
        else:
            a = dict(re.findall(r'(\w+)="([^"]*)"', m.group(2)))
            text = html_mod.unescape(re.sub(r"<[^>]+>", "", m.group(3)))
            pages[-1].append(Element(float(a["top"]), float(a["left"]), float(a["width"]), float(a["height"]), text,
                                     a.get("font") in invisible))
    return pages


def _join(pieces: list[Element]) -> str:
    """The pieces of one line, left to right, as the visible layer prints them: a space where a piece ends or begins with
    one, or where there is a gap between two pieces."""
    out = ""
    last = None
    for p in sorted(pieces, key=lambda e: e.left):
        if last is not None and not out.endswith(" ") and not p.text.startswith(" ") and p.left - last.right >= 2.0:
            out += " "
        out += p.text
        last = p
    return " ".join(out.split())


_INVISIBLE_ALPHA = 0.0


def _strip_invisible_text(raw: bytes, pages: set[int]) -> bytes:
    """The PDF with, on each of `pages` (1-based), every text-showing operator (Tj, TJ, ', ") that runs while the graphics state's
    fill alpha (`ca` of an ExtGState set by `gs`, tracked through q and Q) is 0 taken out of the page's content. The invisible
    copies of the files this was written over are drawn that way, and `pdftohtml` reports exactly that as a font with opacity 0. A form
    XObject painted while the alpha is 0 is refused (its text would be left in). Nothing here is trusted: `_ghost_free_pages`
    compares the result with the original."""
    from io import BytesIO
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import ContentStream, NameObject
    reader = PdfReader(BytesIO(raw))
    writer = PdfWriter(clone_from=reader)
    for n in pages:
        page = writer.pages[n - 1]
        resources = page.get("/Resources")
        resources = resources.get_object() if resources is not None else {}
        gstates = resources.get("/ExtGState")
        gstates = gstates.get_object() if gstates is not None else {}
        content = page.get_contents()
        if content is None:
            continue
        stream = ContentStream(content, writer)
        alpha, stack, kept = 1.0, [], []
        for operands, operator in stream.operations:
            if operator == b"q":
                stack.append(alpha)
            elif operator == b"Q":
                alpha = stack.pop() if stack else alpha
            elif operator == b"gs":
                state = gstates.get(operands[0])
                state = state.get_object() if state is not None else {}
                if "/ca" in state:
                    alpha = float(state["/ca"])
            elif alpha == _INVISIBLE_ALPHA and operator in (b"Tj", b"TJ"):
                continue
            elif alpha == _INVISIBLE_ALPHA and operator in (b"'", b'"'):
                raise ValueError(f"page {n}: an invisible line is shown with the operator {operator.decode()}, which also moves the "
                                 "line: make the entry a stub")
            elif alpha == _INVISIBLE_ALPHA and operator == b"Do":
                raise ValueError(f"page {n}: an object is painted while the alpha is 0, so the invisible text cannot be told apart "
                                 "in it: make the entry a stub")
            kept.append((operands, operator))
        stream.operations = kept
        page.replace_contents(stream)
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def _ghost_free_pages(raw: bytes, pages: list[str], refused: dict[int, ValueError], xml_pages: list[list[Element]]) -> dict[int, str]:
    """Rule 3 of the module. For each page in `refused` (the page numbers the doubled-layer rule could not read), the page as
    `pdftotext -layout` prints it from the PDF with the invisible text taken out, when ALL of these hold, else the page's own
    refusal is raised: (a) every invisible text element's letters and digits, in order, are a run of the letters and digits of the
    visible text elements on the same lines of the page (no word exists only in the invisible layer, so nothing is lost);
    (b) in the changed file the page's visible text elements are exactly the original's, same text and place, and none
    is invisible (so what was taken out is the invisible layer and the visible layer did not move); (c) the letters and digits
    of the new page are those of the page as pdftotext read it less those of the invisible elements. A page whose boxes
    show two panels is refused too: two defects on one page are not read here."""
    stripped = _strip_invisible_text(raw, set(refused))
    try:
        new_xml = _xml_pages(stripped)
        new_layout = tool_text(subprocess.run(["pdftotext", "-layout", "-", "-"], input=stripped, capture_output=True,
                                              check=True).stdout, "pdftotext").translate(str.maketrans(LIGATURES)).split("\f")
        bbox_pages = _bbox_pages(raw)
    except subprocess.CalledProcessError as e:
        raise ValueError(f"poppler cannot read the PDF with its invisible text left out ({e}): make the entry a stub") from None
    if len(new_layout) > 1 and not new_layout[-1].strip():
        new_layout.pop()
    if not (len(new_xml) == len(xml_pages) == len(new_layout) == len(pages) == len(bbox_pages)):
        raise ValueError("the PDF with its invisible text left out has a different number of pages: make the entry a stub")
    out: dict[int, str] = {}
    for n, error in refused.items():
        elements, now = xml_pages[n - 1], new_xml[n - 1]
        ghosts = [e for e in elements if e.invisible and _key(e.text)]
        seen = [e for e in elements if not e.invisible and e.text.strip()]
        for g in ghosts:
            near = "".join(v.text for v in seen if v.bottom > g.top and v.top < g.bottom)
            if _key(g.text) not in _key(near):
                raise ValueError(f"{error}; page {n} cannot be read without its invisible text either: the invisible text "
                                 f"{g.text.strip()[:40]!r} is not all in the visible text on its lines") from None
        if [e for e in now if e.invisible and _key(e.text)] or [e for e in now if not e.invisible] != [e for e in elements if not e.invisible]:
            raise ValueError(f"{error}; page {n} cannot be read without its invisible text either: taking it out of the "
                             "file changed the visible text") from None
        if _panel_bands(*bbox_pages[n - 1]):
            raise ValueError(f"{error}; page {n} also has two panels: two defects on one page are not read here") from None
        text = new_layout[n - 1]
        if _letters(text) != _letters(pages[n - 1]) - _letters("".join(g.text for g in ghosts)) or \
                _letters("".join(g.text for g in ghosts)) - _letters(pages[n - 1]):
            raise ValueError(f"{error}; page {n}: the letters of the page read without its invisible text are not those of the "
                             "page as pdftotext read it less the invisible copy: make the entry a stub") from None
        out[n] = text
    return out


class _Band(NamedTuple):
    top: float
    bottom: float
    lines: list[str]          # the text of the band, one line each


def _doubled_bands(elements: list[Element]) -> list[_Band]:
    """The bands of a page whose text has an invisible second copy, [] when it has none (or only invisible text that is
    nobody's copy). Raises ValueError when the page has copies and something it cannot account for."""
    ghosts = [e for e in elements if e.invisible and _key(e.text)]
    if not ghosts:
        return []
    seen = [e for e in elements if not e.invisible and e.text.strip()]
    twins: dict[int, list[Element]] = {i: [] for i in range(len(ghosts))}
    for v in seen:
        best, best_overlap = None, 0.0
        for i, g in enumerate(ghosts):
            if v.left < g.left - _TWIN_SLACK or v.right > g.right + _TWIN_SLACK:
                continue
            overlap = min(v.bottom, g.bottom) - max(v.top, g.top)
            if overlap >= 0.5 * v.height and overlap > best_overlap:
                best, best_overlap = i, overlap
        if best is not None:
            twins[best].append(v)
    matched = [i for i, g in enumerate(ghosts) if twins[i] and _key("".join(t.text for t in sorted(twins[i], key=lambda e: e.left))) == _key(g.text)]
    if not matched:
        return []
    if len(matched) != len(ghosts):
        raise ValueError("a page has an invisible text layer that copies some of its visible lines and not others: "
                         "which text is the document's is not certain, make the entry a stub")
    spans = sorted((min(g.top, *(t.top for t in twins[i])) - _EDGE, max(g.bottom, *(t.bottom for t in twins[i])) + _EDGE, i)
                   for i, g in enumerate(ghosts))
    bands: list[list] = []
    for top, bottom, i in spans:
        if bands and top <= bands[-1][1]:
            bands[-1][1] = max(bands[-1][1], bottom)
            bands[-1][2].append(i)
        else:
            bands.append([top, bottom, [i]])
    taken = {id(t) for ts in twins.values() for t in ts}
    for v in seen:
        if id(v) not in taken and any(v.bottom > top and v.top < bottom for top, bottom, _ in bands):
            raise ValueError(f"visible text {v.text.strip()!r} lies in the strip of a doubled line and is not its copy: "
                             "its place in the page is not certain, make the entry a stub")
    out = []
    for top, bottom, members in bands:
        order = sorted(members, key=lambda i: (ghosts[i].top, ghosts[i].left))
        out.append(_Band(top, bottom, [_join(twins[i]) for i in order]))
    return out


def _crop(raw: bytes, page: int, top: float, bottom: float, left: float, right: float) -> str:
    """`pdftotext -layout` over one rectangle of one page, ligature glyphs written as their letters, no trailing space."""
    top_i, bottom_i = int(top), int(bottom) + (0 if bottom == int(bottom) else 1)
    left_i, right_i = int(left), int(right) + (0 if right == int(right) else 1)
    text = tool_text(subprocess.run(["pdftotext", "-layout", "-f", str(page), "-l", str(page), "-x", str(left_i), "-y", str(top_i),
                           "-W", str(right_i - left_i), "-H", str(bottom_i - top_i), "-", "-"], input=raw,
                          capture_output=True, check=True).stdout, "pdftotext")
    text = text.translate(str.maketrans(LIGATURES)).replace("\f", "")
    return "\n".join(line.rstrip() for line in text.split("\n")).strip("\n")


class _Word(NamedTuple):
    x0: float
    y0: float
    x1: float
    y1: float
    text: str


def _bbox_pages(raw: bytes) -> list[tuple[float, list[_Word]]]:
    """(page width, words with their boxes in points, y down) of every page, from `pdftotext -bbox`."""
    out = tool_text(subprocess.run(["pdftotext", "-bbox", "-", "-"], input=raw, capture_output=True,
                         check=True).stdout, "pdftotext")
    pages: list[tuple[float, list[_Word]]] = []
    for m in re.finditer(r'<page width="([\d.]+)"|<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">(.*?)</word>', out):
        if m.group(1):
            pages.append((float(m.group(1)), []))
        else:
            pages[-1][1].append(_Word(float(m.group(2)), float(m.group(3)), float(m.group(4)), float(m.group(5)),
                                      html_mod.unescape(m.group(6))))
    return pages


GUTTER_MIN = 8.0        # points of free vertical strip between two panels
PANEL_LINES_MIN = 6     # lines each panel of a band must have
HEADER_APART = 8.0      # points: the repeated header of the two panels is this close in height, or it is a coincidence
ALIGNED = 1.0           # points: two lines this close share a baseline
MAX_ALIGNED = 0.25      # at most this share of the shorter panel's lines may share a baseline with the other panel
_LINE_TOLERANCE = 3.0   # points: words whose centres are this close are on one line


class _Panels(NamedTuple):
    top: float
    bottom: float
    left: float            # the strip's left edge in points: the page's left edge
    middle: float          # the middle of the gutter
    right: float


def _lines(words: list[_Word]) -> list[list[_Word]]:
    """Words grouped into lines by the height of their centres, top to bottom."""
    out: list[list[_Word]] = []
    for w in sorted(words, key=lambda w: (w.y0 + w.y1) / 2):
        c = (w.y0 + w.y1) / 2
        if out and abs(c - sum((v.y0 + v.y1) / 2 for v in out[-1]) / len(out[-1])) <= _LINE_TOLERANCE:
            out[-1].append(w)
        else:
            out.append([w])
    return out


def _panel_bands(width: float, words: list[_Word]) -> list[_Panels]:
    """The strips of a page that are two panels side by side, [] when it has none.

    The rule, all of which must hold for a strip. (1) Gutter: pick a vertical line x in the middle half of the page that at
    most 3 words plus 5% of the page's lines touch (the full-width heading lines and notes: each has one word on the
    line). Those words cut the page's height into stretches, and a stretch is a candidate strip. In it, no word touches x,
    and the free space around x between the strip's own words is at least GUTTER_MIN points wide: that is the gutter. A
    full-width heading above or a note below is in no strip and is read across the page. (2) Each side of the gutter has at
    least PANEL_LINES_MIN lines in the strip. (3) The panels repeat a header: one of the first two lines of the left panel
    has the same words (at least two DISTINCT words: a header of one word repeated, "Column Column Column", is a table's) as one of the first two lines of the right panel, no more than HEADER_APART points higher or lower (`CIP Code | Program Title` twice). Rule 3 is what
    tells two panels of one list from one table whose rows run across the page (a row's left cell and its right cell are
    related, and reading the left column first would separate them): a strip with no repeated header is not split. (4) The
    panels are independent: each is at least a quarter of the page wide, and at most MAX_ALIGNED of the shorter panel's lines
    sit on a baseline of the other panel (ALIGNED points). A table, a contents list with its page numbers and columns
    set on one baseline grid all share baselines row by row; two lists set independently (here 15.9 and 20.2 points apart)
    do not. Columns of running text that share one leading are therefore not split: that source stays a stub. Where
    several x give strips that overlap, the one with the most words in it is the page's."""
    if len(words) < 2 * PANEL_LINES_MIN:
        return []
    lo, hi = int(width * 0.25), int(width * 0.75)
    allowed = 3 + 0.05 * len(_lines(words))
    found: dict[tuple[float, float, float, float], tuple[int, _Panels]] = {}
    covered = [0] * (hi + 2)                 # covered[x]: words that touch the vertical line x (one point resolution)
    for w in words:
        for x in range(max(lo, int(w.x0 - 0.5) + 1), min(hi, int(w.x1 + 0.5)) + 1):
            if w.x0 < x + 0.5 and w.x1 > x - 0.5:
                covered[x] += 1
    for x in range(lo, hi + 1):
        if covered[x] > allowed:
            continue
        crossing = sorted((w for w in words if w.x0 < x + 0.5 and w.x1 > x - 0.5), key=lambda w: w.y0)
        stretches, y = [], 0.0
        for w in crossing:
            if w.y0 > y:
                stretches.append((y, w.y0))
            y = max(y, w.y1)
        stretches.append((y, 1_000_000.0))
        for top, bottom in stretches:
            inside = [w for w in words if w.y0 >= top and w.y1 <= bottom and w not in crossing]
            if len(inside) < 2 * PANEL_LINES_MIN:
                continue
            a = max([w.x1 for w in inside if w.x1 <= x] or [0.0])
            b = min([w.x0 for w in inside if w.x0 >= x] or [width])
            if b - a < GUTTER_MIN or any(w.x0 < b and w.x1 > a for w in inside):
                continue
            left = [w for w in inside if w.x1 <= a]
            right = [w for w in inside if w.x0 >= b]
            if len(_lines(left)) < PANEL_LINES_MIN or len(_lines(right)) < PANEL_LINES_MIN:
                continue
            head = lambda side: [([_key(w.text) for w in sorted(line, key=lambda w: w.x0)], sum(w.y0 for w in line) / len(line))
                                 for line in _lines(side)[:2]]
            if not any(len(set(h)) >= 2 and any(h == g and abs(y - z) <= HEADER_APART for g, z in head(right))
                       for h, y in head(left)):
                continue
            if min(max(w.x1 for w in side) - min(w.x0 for w in side) for side in (left, right)) < 0.25 * width:
                continue
            centre = lambda line: sum((w.y0 + w.y1) / 2 for w in line) / len(line)
            ys = sorted((centre(line) for line in _lines(left))), sorted((centre(line) for line in _lines(right)))
            few, many = sorted(ys, key=len)
            if sum(1 for y in few if any(abs(y - z) <= ALIGNED for z in many)) > MAX_ALIGNED * len(few):
                continue
            y0, y1 = min(w.y0 for w in inside), max(w.y1 for w in inside)
            above = max([w.y1 for w in words if w.y1 <= top + 0.001] or [0.0])
            below = min([w.y0 for w in words if w.y0 >= bottom - 0.001] or [y1 + 2 * _EDGE])
            found[(top, bottom, a, b)] = len(inside), _Panels((above + y0) / 2 if above else 0.0, (y1 + below) / 2, 0.0, (a + b) / 2, width)
    chosen: list[_Panels] = []
    for (_, _, a, b), (count, panel) in sorted(found.items(), key=lambda kv: (-kv[1][0], kv[0][2] - kv[0][3])):
        if all(panel.bottom <= c.top or panel.top >= c.bottom for c in chosen):
            chosen.append(panel)
    return sorted(chosen, key=lambda c: c.top)


def repair_pages(raw: bytes, pages: list[str]) -> list[str]:
    """`pages` are the pages of `pdftotext -layout` (ligatures already written as letters). Returns them with each page
    that has a doubled layer or two panels rewritten as its bands; every other page is the same string. Raises ValueError
    for a page whose repair is not certain."""
    try:
        xml_pages = _xml_pages(raw)
        bbox_pages = _bbox_pages(raw)
    except subprocess.CalledProcessError as e:  # pdftotext -layout read the file but its other tools cannot: the checks cannot run
        raise ValueError(f"poppler's pdftohtml or pdftotext -bbox cannot read the PDF ({e}), so a doubled text layer or two "
                         "panels cannot be ruled out: make the entry a stub") from None
    result = list(pages)
    refused: dict[int, ValueError] = {}
    for n, elements in enumerate(xml_pages, 1):
        try:
            bands = _doubled_bands(elements)
        except ValueError as e:
            refused[n] = e
            continue
        width, words = bbox_pages[n - 1] if n <= len(bbox_pages) else (0.0, [])
        panels = _panel_bands(width, words) if not bands else []
        if not bands and not panels:
            continue
        if len(xml_pages) != len(pages) or len(bbox_pages) != len(pages):
            raise ValueError(f"the PDF has {len(xml_pages)} pages for pdftohtml, {len(bbox_pages)} for the word boxes and "
                             f"{len(pages)} for pdftotext: a page cannot be matched to its text, make the entry a stub")
        # items: (top, bottom, kind, payload) in page order
        items = [(b.top, b.bottom, "lines", b.lines) for b in bands] + [(p.top, p.bottom, "panels", p) for p in panels]
        items.sort(key=lambda i: i[0])
        if any(items[i][1] > items[i + 1][0] for i in range(len(items) - 1)):
            raise ValueError(f"page {n}: two defects overlap, make the entry a stub")
        segments: list[str] = []
        y = 0.0
        for top, bottom, kind, payload in items + [(1_000_000.0, 1_000_000.0, "end", None)]:
            if top > y and (seg := _crop(raw, n, y, top, 0.0, width)):
                segments.append(seg)
            if kind == "lines":
                segments.append("\n".join(payload))
            elif kind == "panels":
                for x0, x1 in ((payload.left, payload.middle), (payload.middle, payload.right)):
                    if seg := _crop(raw, n, top, bottom, x0, x1):
                        segments.append(seg)
            y = bottom
        repaired = "\n".join(segments) + "\n"
        ghost_letters = _letters("".join(e.text for e in elements if e.invisible)) if bands else Counter()
        if _letters(repaired) != _letters(pages[n - 1]) - ghost_letters:
            raise ValueError(f"page {n}: the letters of the repaired page are not those of the page as pdftotext read it"
                             f"{', less the invisible copy' if bands else ''}: make the entry a stub")
        result[n - 1] = repaired
    if refused:
        if len(xml_pages) != len(pages):
            raise next(iter(refused.values()))
        for n, text in _ghost_free_pages(raw, pages, refused, xml_pages).items():
            result[n - 1] = text
    return result


# ---- running-text columns (opt-in, issue: Missouri's Code of State Regulations) -------------------------------------------------
# The panel rule above refuses columns of running text on purpose: they share one baseline grid and repeat no header. A source that
# prints its text that way may opt in here (the caller calls `read_running_columns`; `pdf_to_text`
# never does, so no document changes unless the caller says so). The page is read as columns only on proof.

class RunningFrame(NamedTuple):
    """Where a source's running header and footer end and begin, in whole points from the page top (y down). Measured over the
    held file, not guessed per page: every page is then checked against it (no word crosses either edge, and the header, body
    and footer are runs of the stored text), so a page that does not fit the frame is refused, never read."""
    header_bottom: int
    footer_top: int


class ColumnsRefusal(NamedTuple):
    page: int
    condition: str        # "frame", "gutter", "order", "letters", "runs" or "other rule": which condition failed
    reason: str


class ColumnsPage(NamedTuple):
    page: int
    header: str
    left: str
    right: str
    footer: str

    @property
    def text(self) -> str:
        return "\n".join(s for s in (self.header, self.left, self.right, self.footer) if s) + "\n"


def _raw_strip(raw: bytes, page: int, top: int, bottom: int) -> str:
    """`pdftotext -raw` (the order the text is stored in) over a full-width strip of one page, ligature glyphs as letters."""
    out = tool_text(subprocess.run(["pdftotext", "-raw", "-f", str(page), "-l", str(page), "-x", "0", "-y", str(top), "-W", "100000",
                          "-H", str(bottom - top), "-", "-"], input=raw, capture_output=True, check=True).stdout, "pdftotext")
    return re.sub(r"\s+", "", out.translate(str.maketrans(LIGATURES)))


def _spelled(words: list[_Word]) -> str:
    """The words of one column as they print, top to bottom (lines by `_lines`, each left to right), whitespace dropped."""
    return re.sub(r"\s+", "", "".join(w.text for line in _lines(words) for w in sorted(line, key=lambda w: w.x0))
                  .translate(str.maketrans(LIGATURES)))


def _gutters(body: list[_Word], width: float) -> list[float]:
    """The middle of every vertical strip in the middle four fifths of the page, at least GUTTER_MIN wide, that no word of the body
    touches and that has words on both sides."""
    spans: list[list[float]] = []
    for a, b in sorted((w.x0, w.x1) for w in body):
        if spans and a <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], b)
        else:
            spans.append([a, b])
    return [(spans[i][1] + spans[i + 1][0]) / 2 for i in range(len(spans) - 1)
            if spans[i + 1][0] - spans[i][1] >= GUTTER_MIN and 0.1 * width <= (spans[i][1] + spans[i + 1][0]) / 2 <= 0.9 * width]


def _read_columns_page(raw: bytes, n: int, width: float, words: list[_Word], elements: list[Element], layout: str,
                       frame: RunningFrame) -> ColumnsPage | ColumnsRefusal:
    no = lambda condition, reason: ColumnsRefusal(n, condition, f"page {n}: {reason}")
    try:
        defect = bool(_doubled_bands(elements)) or bool(_panel_bands(width, words))
    except ValueError:
        defect = True
    if defect:
        return no("other rule", "the doubled-layer or the two-panel rule applies to this page, which only that rule reads")
    for edge in frame:
        if any(w.y0 < edge < w.y1 for w in words):
            return no("frame", f"a word crosses the frame edge at {edge} points")
    header = [w for w in words if w.y1 <= frame.header_bottom]
    footer = [w for w in words if w.y0 >= frame.footer_top]
    body = [w for w in words if w.y1 > frame.header_bottom and w.y0 < frame.footer_top]
    gutters = _gutters(body, width)
    if len(gutters) != 1:
        return no("gutter", f"the body band has {len(gutters)} vertical strips of at least {GUTTER_MIN:g} points that no word "
                            "crosses in the middle four fifths of the page, not one gutter")
    g = gutters[0]
    left, right = [w for w in body if w.x1 <= g], [w for w in body if w.x0 >= g]
    if len(_lines(left)) < PANEL_LINES_MIN or len(_lines(right)) < PANEL_LINES_MIN:
        return no("gutter", f"a column of the body band has fewer than {PANEL_LINES_MIN} lines")
    geometry = _spelled(left) + _spelled(right)
    stored = _raw_strip(raw, n, frame.header_bottom, frame.footer_top)
    if geometry != stored:
        at = next((i for i, (a, b) in enumerate(zip(geometry, stored)) if a != b), min(len(geometry), len(stored)))
        return no("order", f"the left column then the right column by geometry ({len(geometry)} characters) is not the order the "
                           f"text is stored in ({len(stored)} characters): they first differ at character {at}, "
                           f"{geometry[at:at + 24]!r} against {stored[at:at + 24]!r}")
    runs = [_raw_strip(raw, n, 0, frame.header_bottom), stored, _raw_strip(raw, n, frame.footer_top, 100000)]
    whole = re.sub(r"\s+", "", tool_text(subprocess.run(["pdftotext", "-raw", "-f", str(n), "-l", str(n), "-", "-"], input=raw,
                                              capture_output=True, check=True).stdout, "pdftotext")
                   .translate(str.maketrans(LIGATURES)))
    if not any(whole == "".join(p) for p in itertools.permutations(runs)):
        return no("runs", "the header, the body band and the footer are not three whole runs of the stored text: a line of the "
                          "body is cut off by a frame edge, or the file stores them mixed")
    page = ColumnsPage(n, _crop(raw, n, 0, frame.header_bottom, 0.0, width), _crop(raw, n, frame.header_bottom, frame.footer_top, 0.0, g),
                       _crop(raw, n, frame.header_bottom, frame.footer_top, g, width), _crop(raw, n, frame.footer_top, 1_000_000.0, 0.0, width))
    if _letters(page.text) != _letters(layout):
        return no("letters", "the letters and digits read are not those of the page as pdftotext -layout prints it")
    return page


def read_running_columns(raw: bytes, frame: RunningFrame,
                         ligature_clearances: list[dict] | None = None) -> tuple[ColumnsPage | ColumnsRefusal, ...]:
    """The pages of `_read_running_columns`, after the two checks every PDF reader here runs (`ValueError` for the whole
    PDF, so the source becomes a stub): the text layer holds no replacement character (U+FFFD, a lost ligature; no mapping is
    proven for these files), and no wide single-letter glyph (`pdf_ligatures`) is left uncleared (`ligature_clearances`) for these bytes.
    The glyph check is not cached with the pages, because the clearances it reads can change."""
    pages = _read_running_columns(raw, frame)
    check_ligature_glyphs(raw, clearances=ligature_clearances)
    return pages


@functools.lru_cache(maxsize=8)
def _read_running_columns(raw: bytes, frame: RunningFrame) -> tuple[ColumnsPage | ColumnsRefusal, ...]:
    """Every page of the PDF, read as running-text columns (`ColumnsPage`) or refused (`ColumnsRefusal`, with the condition that
    failed). Conditions, all of which must hold: (frame) no word crosses the frame's edges;
    (gutter) the body band between them has exactly one vertical strip of at least GUTTER_MIN points, in the
    middle four fifths of the page, that no word crosses, and each column has at least PANEL_LINES_MIN lines; (order) the left column then the right column,
    read by geometry, spell character for character what `pdftotext -raw` gives for the band, the order the text is stored in;
    (runs) the stored text of the whole page is the header, the band and the footer, each whole and in some order; (letters) the
    letters and digits of the result are those of the page as `pdftotext -layout` prints it. A page the doubled-layer or
    panel rule reads is refused to that rule. The header and the footer are read across the page, each column with
    `pdftotext -layout` over its rectangle, so line breaks, hyphenation at a line's end and the gaps between paragraphs are as
    printed (as `pdf_to_text` reads a single-column PDF: nothing is joined or de-hyphenated)."""
    try:
        xml_pages = _xml_pages(raw)
        bbox_pages = _bbox_pages(raw)
        layout = tool_text(subprocess.run(["pdftotext", "-layout", "-", "-"], input=raw, capture_output=True,
                                check=True).stdout, "pdftotext").translate(str.maketrans(LIGATURES)).split("\f")
    except subprocess.CalledProcessError as e:
        raise ValueError(f"poppler cannot read the PDF ({e}): its columns cannot be proven") from None
    if len(layout) > 1 and not layout[-1].strip():
        layout.pop()
    restore_ligature_holes("\f".join(layout))           # refuses U+FFFD, as every other reader does
    if not (len(xml_pages) == len(bbox_pages) == len(layout)):
        raise ValueError(f"the PDF has {len(xml_pages)} pages for pdftohtml, {len(bbox_pages)} for the word boxes and {len(layout)} "
                         "for pdftotext: a page cannot be matched to its text")
    return tuple(_read_columns_page(raw, n, width, words, xml_pages[n - 1], layout[n - 1], frame)
                 for n, (width, words) in enumerate(bbox_pages, 1))


read_running_columns.cache_clear = _read_running_columns.cache_clear
