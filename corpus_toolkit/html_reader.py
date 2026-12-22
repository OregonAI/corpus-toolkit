"""The HTML tree reader (corpus-toolkit#267, ADR-0020): HTML to a forgiving tree (`parse`), a tree to lines
(`render`), and the finders (`find`, `find_all`). One line per block (paragraph, heading, list item, table row); a
list item opens with `- ` in a bullet list and `n. ` in a numbered one; a table row is one line, its cells joined by
` | ` (an empty last cell leaves the last pipe and no space after it). What differs between sources is
passed in: `skip` (nodes the caller does not read), `trim` (a rewrite of each line), `marker` (a rewrite of a
list item's marker, for a page whose stylesheet prints it differently; an empty string writes no marker), `link` (text written after a link) and `glue` (Minnesota's Revisor
markup, whose number labels and headnotes are glued to the paragraph that follows). `parse` takes a page's bytes
and `decode`s them; `parse_text` takes a page, or a cut of one, that is already text and decodes nothing; bytes
that their charset cannot decode raise `UndecodableBytes` and are never replaced.

The output is public surface (ADR-0020 point 3): the full contract is in docs/format-readers.md. This is not
`corpus_toolkit.html_to_text`, the coarser tag stripper that verification and the drift hash use; neither calls the
other. Standard library only."""
from __future__ import annotations

import codecs
import re
from dataclasses import dataclass
from html.parser import HTMLParser

VOID = {"br", "img", "hr", "meta", "link", "input", "col", "source", "wbr", "area", "base", "embed", "param", "track"}
SKIP = {"script", "style", "head", "title", "noscript", "template", "svg", "scribe-shadow", "iframe", "select"}
BLOCK = {"p", "div", "section", "header", "footer", "main", "article", "aside", "nav", "blockquote", "figure",
         "figcaption", "h1", "h2", "h3", "h4", "h5", "h6", "dl", "dt", "dd", "pre", "address", "details", "summary"}
TABLE_PARTS = {"thead", "tbody", "tfoot"}
BREAKS = {"br", "ul", "ol", "li", "table", "tr", "td", "th", "caption"}


class Node:
    __slots__ = ("tag", "attrs", "children")

    def __init__(self, tag, attrs):
        self.tag, self.attrs, self.children = tag, dict(attrs), []

    @property
    def classes(self) -> set:
        return set((self.attrs.get("class") or "").split())

    def text(self, skip=lambda n: False) -> str:
        out = []
        for c in self.children:
            if isinstance(c, str):
                out.append(c)
            elif c.tag not in SKIP and not skip(c):
                gap = " " if c.tag in BLOCK | BREAKS else ""
                out.append(gap + c.text(skip) + gap)
        return " ".join("".join(out).split())


class TreeBuilder(HTMLParser):
    """A forgiving tree: a stray end tag is ignored, an end tag closes everything open inside it, and a new <p>, <li>,
    <td>, <th> or <tr> closes the open one of its kind (HTML's implied end tags). A <td> or <th> with no row open gets
    an implied <tr>, as in a browser. A fragment (a cut out of a page) parses too: what is still open at the end is
    closed there."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {})
        self.stack = [self.root]

    def _close_open(self, tag, boundary):
        for i in range(len(self.stack) - 1, 0, -1):
            t = self.stack[i].tag
            if t == tag:
                del self.stack[i:]
                return
            if t in boundary:
                return

    def handle_starttag(self, tag, attrs):
        if tag == "li":
            self._close_open("li", {"ul", "ol"})
        elif tag in ("td", "th"):
            self._close_open("td", {"table", "tr"})
            self._close_open("th", {"table", "tr"})
        elif tag == "tr":
            self._close_open("tr", {"table"})
        elif tag == "p" or tag in BLOCK | {"ul", "ol", "table"}:
            if self.stack[-1].tag == "p":
                self.stack.pop()
        if tag in ("td", "th") and self.stack[-1].tag in ("table", "thead", "tbody", "tfoot"):
            row = Node("tr", {})                       # a cell with no row open: the browser opens one for it
            self.stack[-1].children.append(row)
            self.stack.append(row)
        node = Node(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        node = Node(tag, attrs)
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


_BROWSER_LABELS = {"iso-8859-1": "cp1252", "iso8859-1": "cp1252", "latin1": "cp1252", "latin-1": "cp1252", "l1": "cp1252",
                   "us-ascii": "cp1252", "ascii": "cp1252"}   # the WHATWG Encoding Standard reads these as windows-1252


class UndecodableBytes(ValueError):
    """A byte the page's charset cannot decode. The corpus mirrors a page verbatim, so the bytes are not guessed at and
    not replaced (a replacement character would record that a source character was lost): the reader stops."""


def _strict(raw: bytes, start: int, charset: str) -> str:
    try:
        return raw[start:].decode(charset)
    except UnicodeDecodeError as e:
        raise UndecodableBytes(f"byte 0x{raw[start + e.start]:02x} at offset {start + e.start} cannot be decoded as "
                               f"{'windows-1252' if charset == 'cp1252' else charset}") from None


def decode(raw: bytes) -> str:
    """The page's text: UTF-8 when the bytes start with its byte order mark (the mark is dropped and wins over any
    declaration); else in the charset the page declares in its first 4096 bytes, where iso-8859-1, latin1 and us-ascii
    are read as windows-1252, as browsers read them; else UTF-8; else (bytes that are not UTF-8 and a page that says
    nothing, as browsers read it) Windows-1252. A byte the charset cannot decode raises `UndecodableBytes`, naming the
    byte and its offset: it is never replaced."""
    if raw.startswith(b"\xef\xbb\xbf"):
        return _strict(raw, 3, "utf-8")
    m = re.search(rb"charset=[\"']?([\w-]+)", raw[:4096])
    if m:
        label = m.group(1).decode().lower()
        charset = _BROWSER_LABELS.get(label, label)
        try:
            codecs.lookup(charset)
        except LookupError:                            # a name Python does not know
            pass
        else:
            return _strict(raw, 0, charset)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return _strict(raw, 0, "cp1252")


def parse_text(page: str) -> Node:
    """The tree of a page (or a cut of one) that is already text: nothing is decoded."""
    tb = TreeBuilder()
    tb.feed(page)
    tb.close()
    return tb.root


def parse(raw: bytes) -> Node:
    return parse_text(decode(raw))


def find(node, pred):
    """The first node, in document order, for which `pred` is true."""
    for c in node.children:
        if isinstance(c, Node):
            if pred(c):
                return c
            if (found := find(c, pred)) is not None:
                return found
    return None


def find_all(node, pred):
    out = []
    for c in node.children:
        if isinstance(c, Node):
            if pred(c):
                out.append(c)
            out.extend(find_all(c, pred))
    return out


def list_start(value) -> int:
    """The number of a numbered list's first item: its `start` attribute (the DOL portal writes each item as its own
    `<ol start="n">`), or 1 when there is none or it is not a whole number."""
    m = re.fullmatch(r"-?\d+", (value or "").strip())
    return int(m.group()) if m else 1


_CSS_LIST_STYLE = re.compile(r"(?:^|;)\s*list-style(?:-type)?\s*:[^;]*?\b(none|decimal|(?:lower|upper)-(?:alpha|latin|roman))\b", flags=re.I)
_TYPE_STYLE = {"1": "decimal", "a": "lower-alpha", "A": "upper-alpha", "i": "lower-roman", "I": "upper-roman"}
_ROMAN = (("m", 1000), ("cm", 900), ("d", 500), ("cd", 400), ("c", 100), ("xc", 90), ("l", 50), ("xl", 40),
          ("x", 10), ("ix", 9), ("v", 5), ("iv", 4), ("i", 1))


def list_style(node) -> str | None:
    """How a list or item numbers itself, as the page declares it: the CSS `list-style-type` of its `style` attribute
    (`none`, `decimal`, `lower-alpha`, `upper-alpha`, `lower-latin`, `upper-latin`, `lower-roman`, `upper-roman`) or,
    for an `ol`, its `type` attribute (`1`, `a`, `A`, `i`, `I`). None when the page declares none (the browser's
    default: decimal in an `ol`, a bullet in a `ul`). A style set in a stylesheet or by class name is not read."""
    if m := _CSS_LIST_STYLE.search(node.attrs.get("style") or ""):
        return m.group(1).lower().replace("latin", "alpha")
    if node.tag == "ol":
        return _TYPE_STYLE.get((node.attrs.get("type") or "").strip())
    return None


def ordinal(number: int, style: str) -> str:
    """`number` as a list counter in a CSS counter style: `decimal` (also the fallback), `lower-alpha` and `upper-alpha`
    (`a` to `z`, then `aa`, `ab`), `lower-roman` and `upper-roman`. A number below 1 is written in decimal, as CSS does."""
    if number < 1 or style not in ("lower-alpha", "upper-alpha", "lower-roman", "upper-roman"):
        return str(number)
    out, n = "", number
    if style.endswith("alpha"):
        while n:
            n, r = divmod(n - 1, 26)
            out = chr(97 + r) + out
    else:
        for sym, value in _ROMAN:
            while n >= value:
                out, n = out + sym, n - value
    return out.upper() if style.startswith("upper") else out


def dot_bullets(lst, text) -> str:
    """A `marker` for a state whose documents print a bulleted item with a dot (`\u2022 `) rather than the reader's `- `; a
    numbered or lettered item keeps its own marker."""
    return "\u2022 " if text == "- " else text


_MIN_LAYOUT_PARAGRAPHS = 3


_LAYOUT_SUMMARY = re.compile(r"for layout|layout only|layout table", re.I)


def is_layout_table(t) -> bool:
    """True for a table that lays out the page rather than holding data: one the page marks `role="presentation"` or
    `role="none"`, one whose `summary` says "for layout", "layout only" or "layout table", one with a single cell in
    every row and no header cell (`th`) or caption (a box or a column of blocks: no cell is read against another, so a
    paragraph or list item in it stays a line), or a `border="0"` table with no header cell (`th`) of its own in which
    a cell that spans columns (`colspan` 2 or more) holds `_MIN_LAYOUT_PARAGRAPHS` paragraphs or more of its own
    (Michigan's executive-order pages set the whole order in such a cell). A data table's cells hold a line or a few,
    whatever their width (Arkansas's licence tables, exported from Word, are borderless and set each cell's text in
    `<p>`s, up to four in a cell), so those stay rows. What is in a table nested in this one is that table's."""
    if (t.attrs.get("role") or "").strip().lower() in ("presentation", "none"):
        return True

    def own(n, tag):                                   # elements of `tag` in `n`, not counting nested tables
        return [x for c in n.children if isinstance(c, Node) and c.tag != "table"
                for x in ([c] if c.tag == tag else []) + own(c, tag)]
    if _LAYOUT_SUMMARY.search(t.attrs.get("summary") or ""):                  # summary="for layout only"
        return True
    rows = own(t, "tr")
    if (rows and not own(t, "th") and not own(t, "caption")
            and all(len(own(r, "td")) == 1 for r in rows)):       # one cell in every row: nothing to relate
        return True
    if (t.attrs.get("border") or "").strip() != "0":
        return False
    spanning = [c for c in own(t, "td") if list_start(c.attrs.get("colspan")) >= 2]
    return not own(t, "th") and any(len(own(c, "p")) >= _MIN_LAYOUT_PARAGRAPHS for c in spanning)


@dataclass(frozen=True)
class Glue:
    """Minnesota's Revisor markup: an element of class `labels` (`Subp. 2.`, `A.`, `(1)`), a `headnote`, or a heading
    inside a `parents` element is glued to the paragraph that follows; a node of a class in `skip_classes` (the
    permalink anchors) is not text."""
    labels: frozenset = frozenset()
    parents: frozenset = frozenset()
    headnote: str = "headnote"
    skip_classes: frozenset = frozenset({"permalink"})


class Writer:
    """Renders a tree to lines, one per block (paragraph, heading, list item, table row). `skip(node)` drops a
    node and what is in it. A list item's marker is written at the start of its first line (`- ` in a bullet
    list, `n. ` in a numbered one); a table row is one line, its cells joined by ` | `. `trim(line)` rewrites
    each line of the main writer before its marker is added (a table cell is not trimmed). `glue` (a `Glue`)
    is for pages that set a label and its text in separate elements. `marker(list_node, text)` may return another
    marker for a list item whose page prints it differently (the reader's own is `text`: `a. `, `1. `, `- `); it
    returns "" for no marker at all.
    `link(a)` returns text to write after a link's own text (its address, for a state that keeps them), or None."""

    def __init__(self, skip=lambda n: False, trim=lambda line: line, glue: Glue | None = None,
                 marker=lambda lst, text: text, link=lambda a: None):
        self.skip, self.trim, self.glue_cfg, self.lines, self.cur = skip, trim, glue, [], []
        self.rewrite_marker, self.link = marker, link
        self.glue, self.marker, self.depth = False, None, 0

    def flush(self):
        line = self.trim(" ".join("".join(self.cur).split()))
        self.cur = []
        if line:
            if self.marker:
                line = self.marker + line
                self.marker = None
            self.lines.append("  " * max(self.depth - 1, 0) + line)
        self.glue = False

    def _dropped(self, c) -> bool:
        return (c.tag in SKIP or bool(self.glue_cfg and self.glue_cfg.skip_classes & c.classes) or self.skip(c))

    def walk(self, node):
        for c in node.children:
            if isinstance(c, str):
                self.cur.append(c)
            elif self._dropped(c):
                continue
            else:
                self.element(c, node)

    def _is_label(self, n, parent) -> bool:
        g = self.glue_cfg
        return bool(g and n.tag in ("h2", "h3", "h4", "h5", "h6")
                    and (n.classes & g.labels or g.headnote in n.classes
                         or (parent is not None and parent.classes & g.parents)))

    def element(self, n, parent=None):
        tag = n.tag
        if tag == "br":
            self.flush()
        elif tag == "img":
            alt = n.attrs.get("alt")
            if alt is None or alt.strip():           # no alt attribute at all: disclose the picture; `alt=""` is decorative
                self.flush()
                self.cur.append("[Image: " + alt.strip() + "]" if alt is not None else "[Image]")
                self.flush()
        elif tag == "a" and (after := self.link(n)):
            self.walk(n)
            self.cur.append(after)
        elif tag == "table":
            self.flush()
            self.table(n)
        elif tag in ("ul", "ol"):
            self.flush()
            self.depth += 1
            counter = list_start(n.attrs.get("start")) - 1 if tag == "ol" else 0
            for li in n.children:
                if isinstance(li, Node) and li.tag == "li" and not self.skip(li):
                    counter += 1
                    if tag == "ol" and re.fullmatch(r"-?\d+", (li.attrs.get("value") or "").strip()):
                        counter = int(li.attrs["value"])          # the item's own number; the items after it go on from it
                    self.flush()
                    style = list_style(li) or list_style(n)
                    self.marker = (None if style == "none" else self.rewrite_marker(
                        n, f"{ordinal(counter, style)}. " if tag == "ol" else "- "))
                    self.walk(li)
                    self.flush()
                    self.marker = None
                elif isinstance(li, Node) and li.tag not in SKIP and not self.skip(li):
                    self.element(li, n)
                elif isinstance(li, str) and (li.strip() or self.cur):     # text set directly in the list: kept in place, and joined to a loose inline element before it
                    self.cur.append(li)
            self.depth -= 1
            self.flush()
        elif tag == "li":                              # a list item outside any list: a bullet
            self.flush()
            self.marker = "- "
            self.walk(n)
            self.flush()
        elif self._is_label(n, parent):
            if self.glue:
                self.cur.append(" ")
            else:
                self.flush()
            self.walk(n)
            self.glue = True
        elif tag == "p" and self.glue:
            self.cur.append(" ")
            self.glue = False
            self.walk(n)
            self.flush()
        elif tag in BLOCK:
            self.flush()
            self.walk(n)
            self.flush()
        elif tag == "span" and self.glue_cfg and self.glue_cfg.headnote in n.classes:
            self.cur.append(" ")
            self.walk(n)
        else:
            self.walk(n)

    def table(self, t):
        if is_layout_table(t):
            return self.layout_table(t)
        for part in t.children:
            if not isinstance(part, Node) or part.tag in SKIP or self.skip(part):
                continue
            if part.tag == "caption":
                self.flush()
                self.walk(part)
                self.flush()
            elif part.tag == "tr":
                self.row(part)
            elif part.tag in TABLE_PARTS:
                for tr in part.children:
                    if isinstance(tr, Node) and tr.tag == "tr" and not self.skip(tr):
                        self.row(tr)

    def layout_table(self, t):
        """A layout table holds the page, not data: each cell is read as the blocks inside it, in order."""
        rows = [c for c in t.children if isinstance(c, Node) and c.tag == "tr"]
        for part in t.children:
            if isinstance(part, Node) and part.tag in TABLE_PARTS:
                rows += [c for c in part.children if isinstance(c, Node) and c.tag == "tr"]
        for tr in rows:
            if self.skip(tr):
                continue
            for cell in tr.children:
                if isinstance(cell, Node) and cell.tag in ("td", "th") and not self.skip(cell):
                    self.flush()
                    self.walk(cell)
                    self.flush()

    def row(self, tr):
        cells = []
        for cell in tr.children:
            if isinstance(cell, Node) and cell.tag in ("td", "th") and not self.skip(cell):
                w = Writer(self.skip, glue=self.glue_cfg, marker=self.rewrite_marker, link=self.link)
                w.walk(cell)
                w.flush()
                cells.append(" ".join(w.lines))
        if any(cells):
            # an empty first or last cell: no space outside its pipe (`| b`, `a |`)
            self.lines.append(" | ".join(cells).removeprefix(" ").removesuffix(" "))


def render(node, skip=lambda n: False, trim=lambda line: line, glue: Glue | None = None,
           marker=lambda lst, text: text, link=lambda a: None) -> list[str]:
    w = Writer(skip, trim, glue, marker, link)
    w.walk(node)
    w.flush()
    return w.lines


def line(part) -> str:
    """A cut of a page (a markup fragment, or a node already parsed) as one line: its words, read by the tree reader,
    joined by single spaces."""
    node = parse_text(part) if isinstance(part, str) else part
    return " ".join(" ".join(render(node)).split())
