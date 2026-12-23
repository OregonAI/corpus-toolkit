"""A ligature glyph whose Unicode map names fewer letters than it prints, found in the PDF's fonts and content streams.

Some fonts map the glyph for "tt" (or "ff", "fi", ...) to ONE letter in their ToUnicode map, so `pdftotext` writes "Commitee" for
"Committee" and nothing in the text shows it: no replacement character, no private-use code. The tell is the glyph's width: it
is about two letters wide and carries one. The rule, over the pages a reader reads:

  a glyph code that IS DRAWN in a content stream, that the font's ToUnicode map reads as one of `t f i l h`, and whose advance
  width is at least 1.3 times that of the NARROWEST code the PDF draws for the same letter in the same font (the font's plain
  glyph; a code nothing draws is never the reference),

means the text may be silently missing a ligature's second letter, and the reader REFUSES the PDF (the source becomes a stub)
unless the caller supplies a PROVEN mapping for that glyph (`proven`: the font name and code with the number of uses on each
page, which the caller proved from the PDF and which the PDF must still show exactly; the caller restores the words) or
passes a CLEARANCE recorded for these exact bytes (`clearances`: named, dated, with the evidence that the wide glyphs
were examined and decode to intact words, and how many glyphs and uses were examined). The records are the corpus's own (the
corpora keep them in `_meta/ligature-clearances.yml`, which `load_clearances(path)` reads); validating one is done here, and the
toolkit reads none unless it is handed over.

Why the narrowest DRAWN code: a scanned or OCR'd PDF (Acrobat Paper Capture, ClearScan, a scanner's recognition) gives each measured
glyph its own code and width, so a font may hold eleven codes for "t" of which the narrowest is never drawn; against that code
ordinary letters would all read as wide. The reference is not the most-drawn code: a table of place names can draw a "tt"
ligature more often than the plain "t" (the New York allocations stub's bold face: 21 against 13).

Blind spots (a PDF that has them passes unexamined): a font with no plain glyph for the letter to compare with, a font that draws the
ligature and never the plain letter, a font with no
ToUnicode map, a Type 3 font, a composite font whose encoding is not Identity-H or Identity-V, a ligature mapped to a letter
outside `t f i l h` (a capital: "Th" read as "T"), to nothing, or to two letters of a three-letter glyph ("ffi" read as "ff"), and a glyph whose width the font does not give. The check reads font dictionaries and content
streams with pypdf; it does not read glyph outlines. A PDF pypdf cannot read is refused.

Needs the `pdf` extra (`corpus-toolkit[pdf]`, corpus-toolkit#267). The full contract is in docs/format-readers.md."""
from __future__ import annotations

import datetime
import hashlib
import io
import logging
import re
from pathlib import Path
from typing import NamedTuple

import yaml

try:
    from pypdf import PdfReader
    from pypdf.generic import ContentStream
except ImportError as exc:      # the extra is optional: say which one to install
    raise ImportError("corpus_toolkit.pdf_ligatures needs pypdf: install the extra, "
                      "`pip install 'corpus-toolkit[pdf]'`") from exc

logging.getLogger("pypdf").setLevel(logging.ERROR)     # it warns about every repaired cross-reference of a PDF that poppler reads without a word

LETTERS = frozenset("tfilh")
WIDE = 1.3                  # times the plain glyph's advance width


class WideGlyph(NamedTuple):
    """A used glyph code that carries one letter and is wide: `pages` is {page number: times drawn}."""
    font: str
    code: int
    letter: str
    width: float
    plain: float
    pages: dict[int, int]

    @property
    def uses(self) -> int:
        return sum(self.pages.values())

    @property
    def ratio(self) -> float:
        return self.width / self.plain


def _unicode(hex_: str) -> str:
    raw = bytes.fromhex(hex_)
    return ((b"\0" + raw) if len(raw) % 2 else raw).decode("utf-16-be", "replace")


def _to_unicode_map(data: bytes) -> dict[int, str]:
    """{code: text} of a ToUnicode CMap (`bfchar` and `bfrange`, both forms of a range's destination)."""
    s = data.decode("latin1")
    out: dict[int, str] = {}
    for block in re.findall(r"beginbfchar(.*?)endbfchar", s, re.S):
        for src, dst in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]*)>", block):
            out[int(src, 16)] = _unicode(dst) if dst else ""
    for block in re.findall(r"beginbfrange(.*?)endbfrange", s, re.S):
        for m in re.finditer(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(<[0-9A-Fa-f]*>|\[[^\]]*\])", block):
            lo, hi, dst = int(m.group(1), 16), int(m.group(2), 16), m.group(3)
            if hi - lo > 0xFFFF:
                continue
            if dst[0] == "<":
                base = _unicode(dst[1:-1])
                for i in range(hi - lo + 1):
                    out[lo + i] = (base[:-1] + chr(ord(base[-1]) + i)) if base else ""
            else:
                for i, item in enumerate(re.findall(r"<([0-9A-Fa-f]*)>", dst)):
                    out[lo + i] = _unicode(item) if item else ""
    return out


def _composite_widths(descendant) -> tuple[dict[int, float], float]:
    widths: dict[int, float] = {}
    array = descendant.get("/W")
    if array is not None:
        array = [x.get_object() for x in array.get_object()]
        i = 0
        while i + 1 < len(array):
            first, second = array[i], array[i + 1]
            if isinstance(second, list):
                for k, w in enumerate(second):
                    widths[int(first) + k] = float(w.get_object())
                i += 2
            elif i + 2 < len(array):
                for k in range(int(first), int(second) + 1):
                    widths[k] = float(array[i + 2])
                i += 3
            else:
                break
    return widths, float(descendant.get("/DW", 1000))


class _Font(NamedTuple):
    key: object                   # what counts and references are per: the font's name and its code table, see `_font`
    name: str
    size: int                     # bytes per code
    letters: dict[int, tuple[str, float]]          # code -> (letter, advance width), only the codes that read as t f i l h


def _font(obj) -> _Font | None:
    """The codes of one font dictionary that read as one of `t f i l h` with their widths, or None when the font cannot be
    judged (see the blind spots). Font dictionaries of the same name with the same code table are ONE font (`key`): a producer
    may write a page's font again on every page, and the code drawn most often has to be counted over all of them."""
    obj = obj.get_object()
    subtype = obj.get("/Subtype")
    tu = obj.get("/ToUnicode")
    if tu is None or subtype not in ("/Type0", "/TrueType", "/Type1", "/MMType1"):
        return None
    cmap = _to_unicode_map(tu.get_object().get_data())
    name = str(obj.get("/BaseFont", "")).lstrip("/")
    if subtype == "/Type0":
        encoding = obj.get("/Encoding")
        if not isinstance(encoding, str) or not encoding.startswith("/Identity"):
            return None
        widths, default = _composite_widths(obj["/DescendantFonts"].get_object()[0].get_object())
        width = lambda code: widths.get(code, default)
        size = 2
    else:
        first = int(obj.get("/FirstChar", 0))
        array = obj.get("/Widths")
        if array is None:
            return None
        array = [float(w.get_object()) for w in array.get_object()]
        width = lambda code: array[code - first] if 0 <= code - first < len(array) else None
        size = 1
    letters = {code: (text, w) for code, text in cmap.items() if text in LETTERS and (w := width(code))}
    narrowest: dict[str, float] = {}
    for text, w in letters.values():
        narrowest[text] = min(narrowest.get(text, w), w)
    if not any(w >= WIDE * narrowest[text] for text, w in letters.values()):
        return None            # the reference is at least the narrowest code, so no code can be wide against it: pages are not parsed
    return _Font((name, size, tuple(sorted(letters.items()))), name, size, letters) if letters else None


def _wide(font: _Font, drawn: dict[int, dict[int, int]]) -> dict[int, tuple[str, float, float]]:
    """The drawn codes of `font` that are wide against their letter's reference: {code: (letter, width, reference width)}.
    `drawn` is {code: {page: uses}}. The reference of a letter is the NARROWEST code the PDF draws for it, however often each
    is drawn (a code nothing draws is never the reference)."""
    reference: dict[str, float] = {}
    for code in drawn:
        letter, w = font.letters[code]
        reference[letter] = min(reference.get(letter, w), w)
    return {code: (letter, w, reference[letter]) for code, (letter, w) in font.letters.items()
            if code in drawn and w >= WIDE * reference[letter]}


def wide_glyph_uses(raw: bytes) -> list[WideGlyph]:
    """Every used wide single-letter glyph of the PDF, see the module docstring. ValueError when pypdf cannot read the file."""
    def attempt(data: bytes):
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            reader.decrypt("")
        return reader, list(reader.pages)

    try:
        try:
            reader, pages = attempt(raw)
        except Exception:                                   # a PDF with a trailer but no cross-reference table or startxref (poppler reads it; pypdf then scans for the objects)
            reader, pages = attempt(raw + b"\nstartxref\n0\n%%EOF\n")
    except Exception as e:                                  # pypdf raises many kinds; every one means "not examined"
        raise ValueError(f"the PDF cannot be read by pypdf ({type(e).__name__}: {e}): its fonts were not examined for a "
                         "ligature glyph that reads as one letter, make the entry a stub") from None
    cache: dict = {}                                        # font object id -> _Font | None

    def font_of(ref) -> _Font | None:
        key = (ref.idnum, ref.generation) if hasattr(ref, "idnum") else id(ref)
        if key not in cache:
            cache[key] = _font(ref)
        return cache[key]

    def fonts_in(resources) -> dict[str, _Font]:
        res = resources.get_object() if resources is not None else {}
        fonts = res.get("/Font")
        return {name: f for name, ref in (fonts.get_object().items() if fonts is not None else ()) if (f := font_of(ref))}

    def xobjects_in(resources) -> dict:
        res = resources.get_object() if resources is not None else {}
        xo = res.get("/XObject")
        return {name: x for name, x in (xo.get_object().items() if xo is not None else ())}

    drawn: dict[object, dict[int, dict[int, int]]] = {}     # font key -> {code -> {page: uses}}, every code that reads as t f i l h
    fonts_seen: dict[object, _Font] = {}

    def has_watched(resources, depth=0, trail=()) -> bool:
        if fonts_in(resources):
            return True
        if depth > 8:
            return False
        for ref in xobjects_in(resources).values():
            x = ref.get_object()
            key = (ref.idnum, ref.generation) if hasattr(ref, "idnum") else id(ref)
            if x.get("/Subtype") == "/Form" and key not in trail and has_watched(x.get("/Resources", resources), depth + 1, trail + (key,)):
                return True
        return False

    def walk(stream_obj, resources, number, depth=0, trail=(), current: _Font | None = None):
        """`current` is the font the caller had selected: a form XObject that draws without its own `Tf` uses it."""
        fonts = fonts_in(resources)
        xobjects = xobjects_in(resources)
        stack: list = []
        for operands, op in ContentStream(stream_obj, reader).operations:
            if op == b"q":
                stack.append(current)
            elif op == b"Q":
                current = stack.pop() if stack else current
            elif op == b"Tf":
                current = fonts.get(operands[0])
            elif op == b"Do" and depth < 8 and operands[0] in xobjects:
                ref = xobjects[operands[0]]
                x = ref.get_object()
                key = (ref.idnum, ref.generation) if hasattr(ref, "idnum") else id(ref)
                if x.get("/Subtype") == "/Form" and key not in trail:
                    walk(x, x.get("/Resources", resources), number, depth + 1, trail + (key,), current)
            elif current is not None and op in (b"Tj", b"TJ", b"'", b'"'):
                shown = {b"Tj": lambda o: [o[0]], b"'": lambda o: [o[0]], b'"': lambda o: [o[2]],
                         b"TJ": lambda o: [x for x in o[0] if not isinstance(x, (int, float))]}[op](operands)
                for s in shown:
                    data = getattr(s, "original_bytes", None) or bytes(s)
                    for i in range(0, len(data) - current.size + 1, current.size):
                        code = int.from_bytes(data[i:i + current.size], "big")
                        if code in current.letters:
                            slot = drawn.setdefault(current.key, {}).setdefault(code, {})
                            slot[number] = slot.get(number, 0) + 1
                            fonts_seen[current.key] = current

    for number, page in enumerate(pages, 1):
        try:
            node, resources = page, None
            while node is not None and resources is None:            # resources are inherited from the page tree
                resources = node.get("/Resources")
                parent = node.get("/Parent")
                node = parent.get_object() if parent is not None else None
            if resources is None or not has_watched(resources):
                continue
            contents = page.get_contents()
            if contents is not None:
                walk(contents, resources, number)
        except Exception as e:
            raise ValueError(f"page {number} of the PDF cannot be read by pypdf ({type(e).__name__}: {e}): its fonts were not "
                             "examined for a ligature glyph that reads as one letter, make the entry a stub") from None
    counts: dict[tuple[str, int], dict[int, int]] = {}
    info: dict[tuple[str, int], tuple[str, float, float]] = {}
    for key, codes in drawn.items():
        font = fonts_seen[key]
        for code, detail in _wide(font, codes).items():
            slot = counts.setdefault((font.name, code), {})
            for page, n in codes[code].items():
                slot[page] = slot.get(page, 0) + n
            info.setdefault((font.name, code), detail)
    return [WideGlyph(name, code, *info[(name, code)], pages_) for (name, code), pages_ in sorted(counts.items())]


# ---- the check --------------------------------------------------------------------------------------------------------

def load_clearances(path: Path) -> list[dict]:
    """The clearances a corpus records in the YAML file at `path` (under `clearances:`), each validated (see
    `_validated`). A file that is not there holds none."""
    if not path.exists():
        return []
    records = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("clearances") or []
    return _validated(records, path.name)


def _validated(records: list[dict], source: str) -> list[dict]:
    """`records`, each validated: a name, an ISO date, the evidence, the sha256
    of the PDF, and how many glyphs (distinct font and code) and uses the rule finds in it, all of which were examined. The
    glyph set is a function of the bytes, so a count that no longer matches (a changed rule, a changed file) voids the
    record. `source` names where they came from in a refusal."""
    for rec in records:
        if not isinstance(rec, dict):
            raise ValueError(f"{source}: a clearance is not a record of named fields: {rec!r} (pass the list under "
                             "`clearances:`, as `load_clearances` returns it)")
        for field in ("name", "date", "evidence", "pdf_sha256", "glyphs", "uses"):
            if not rec.get(field) or (isinstance(rec[field], str) and not rec[field].strip()):
                raise ValueError(f"{source}: a clearance ({rec.get('name', '?')}) has no {field}")
        for field in ("name", "evidence"):
            if not isinstance(rec[field], str):
                raise ValueError(f"{source}: clearance {rec['name']}: {field} must be text")
        if not re.fullmatch(r"[0-9a-f]{64}", str(rec["pdf_sha256"])):
            raise ValueError(f"{source}: clearance {rec['name']}: pdf_sha256 is not a sha256 (64 lowercase hex digits)")
        for field in ("glyphs", "uses"):
            if type(rec[field]) is not int or rec[field] < 1:
                raise ValueError(f"{source}: clearance {rec['name']}: {field} must be a whole number of at least 1")
        snaps = rec.get("snapshots", [])
        if not isinstance(snaps, list) or not all(isinstance(x, str) and x for x in snaps):
            raise ValueError(f"{source}: clearance {rec['name']}: snapshots must be a list of snapshot names")
        if not isinstance(rec["date"], datetime.date):
            try:
                datetime.date.fromisoformat(str(rec["date"]))
            except ValueError:
                raise ValueError(f"{source}: clearance {rec['name']}: date {rec['date']!r} is not an ISO date") from None
    return records


def _cleared(raw: bytes, found: list[WideGlyph], clearances: list[dict]) -> bool:
    sha = hashlib.sha256(raw).hexdigest()
    return any(rec["pdf_sha256"] == sha and rec["glyphs"] == len(found) and rec["uses"] == sum(g.uses for g in found)
               for rec in clearances)


def check_ligature_glyphs(raw: bytes, proven: dict[tuple[str, int], dict[int, int]] | None = None,
                          clearances: list[dict] | None = None) -> None:
    """ValueError (so the source becomes a stub) when the PDF draws a wide single-letter glyph that is neither proven by the
    caller (`proven[(font, code)] == {page: uses}`, exactly what the PDF shows) nor covered by a clearance recorded for
    these bytes (all the glyphs the rule finds that the caller did not prove, in count). `clearances` are the caller's records
    (see `load_clearances`), each validated here on every call, whether or not the PDF needs one; None or none passed clears
    nothing."""
    clearances = _validated(list(clearances or ()), "ligature clearances")
    proven = proven or {}
    open_ = []
    found = wide_glyph_uses(raw)
    never = sorted(set(proven) - {(g.font, g.code) for g in found})
    if never:
        raise ValueError(f"the caller's proof names {never[0][0]} glyph 0x{never[0][1]:04X}, which this PDF never draws as a wide "
                         "single-letter glyph: the proof is for another file or the file has changed, make the entry a stub "
                         "until it is made again")
    for g in found:
        if (g.font, g.code) in proven:
            if proven[(g.font, g.code)] != g.pages:
                raise ValueError(f"the caller's proof for {g.font} glyph 0x{g.code:04X} is for {proven[(g.font, g.code)]} "
                                 f"(page: uses) but this PDF draws it {g.pages}: the proof does not cover this file, make the "
                                 "entry a stub until it is made again")
        else:
            open_.append(g)
    if not open_ or _cleared(raw, open_, clearances):
        return
    g = open_[0]
    where = ", ".join(f"page {p} x{n}" for p, n in sorted(g.pages.items())[:6])
    more = f" (and {len(open_) - 1} more glyph{'s' if len(open_) > 2 else ''})" if len(open_) > 1 else ""
    raise ValueError(f"PDF font {g.font} glyph code 0x{g.code:04X} reads as {g.letter!r} but is {g.ratio:.2f} times as wide as "
                     f"the font's plain {g.letter!r} and is drawn {g.uses} use{'s' if g.uses != 1 else ''} ({where}){more}: it may "
                     "be a ligature whose second letter the text layer lacks (\"Commitee\" for \"Committee\"). Prove what it "
                     "stands for from the PDF and pass the mapping, or record a clearance in _meta/ligature-clearances.yml; "
                     "until then make the entry a stub")
