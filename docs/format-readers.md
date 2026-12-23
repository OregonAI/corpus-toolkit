# The shared format readers: PDF and HTML

`corpus_toolkit.pdf_to_text`, `pdf_pages`, `pdf_ligatures` and `html_reader` (corpus-toolkit#267,
[ADR-0020](adr/0020-a-format-extractor-several-corpora-need-is-shared.md)). Bytes in; text out, or a `ValueError`
refusal. They were written in states-career-technical-education, and the measurements below are the ones made there.
Issue numbers of the form `#103` in this file and in those modules' history are that repository's.

**The output is public surface** (ADR-0020 point 3). A change to the text a reader produces for unchanged input, or to
which inputs it refuses, re-derives documents in every corpus that adopted it, so it lists the affected files in
CHANGELOG.md and MIGRATION.md. A fix to one of these reaches every source that uses it: re-derive them all and compare
with the committed text.

They are not what verification and the drift hash read a file as (`corpus_toolkit.repo`, `html_to_text`): those
functions are unchanged and call none of these.

## What a caller installs

`corpus-toolkit[pdf]` (`pypdf==7.2.0`) and poppler-utils (`pdftotext`, `pdftohtml`) for the three PDF modules.
Without the extra the import fails naming it; without poppler a read raises `pdf_to_text.PdfReaderError`, a
`ValueError` that names the tool. That one says nothing about the PDF, so a caller that turns a refusal into a stub
should let it through as an error. `html_reader` needs neither.

## What a caller passes

The toolkit holds nothing keyed to one corpus's documents. What a corpus knows about a file is an argument:

| argument | of | what it is |
|---|---|---|
| `no_text_pages` | `pdf_to_text` | pages looked at and found to be a figure, a blank or a scanned form |
| `ligature_holes` | `pdf_to_text` | each word holding U+FFFD, to the word proven from the PDF |
| `ligature_glyphs` | `pdf_to_text` (`proven` of `check_ligature_glyphs`) | `{(font, code): {page: uses}}`, a wide glyph proven from the PDF |
| `ligature_clearances` | `pdf_to_text`, `read_running_columns` (`clearances` of `check_ligature_glyphs`) | the corpus's clearance records; none passed clears nothing |
| `frame` | `read_running_columns` | where the source's running header ends and its footer begins |

A clearance record has `name`, `date` (ISO), `evidence`, `pdf_sha256`, `glyphs`, `uses` and optionally `snapshots`.
The reader validates every record passed in, on every call (`ValueError` naming the field), whether it came from `pdf_ligatures.load_clearances(path)`
(a YAML file with a `clearances:` list; a file that is not there holds none) or was built by the caller. Refusal
messages name `_meta/ligature-clearances.yml`, where the corpora keep theirs.

## `pdf_to_text(raw, no_text_pages=(), ligature_holes=None, ligature_glyphs=None, ligature_clearances=None)`

`pdftotext -layout`, with form feeds and trailing space removed, runs of blank lines collapsed and ligature glyphs
(U+FB00 to U+FB06) written as their letters. Page headers, footers and column layout are kept: removing furniture per
document would be editing the instrument. It raises `ValueError` for a page with no words that is not listed in
`no_text_pages` (and for a listed page that has text), for a U+FFFD that `ligature_holes` does not name, for a wide
single-letter glyph neither proven nor cleared, for a page whose repair is not certain, and for a text of fewer than
`MIN_PDF_WORDS` (30) words.

Bytes poppler cannot open (an empty body, an HTML error page saved as `.pdf`, a corrupt file) are a refusal too: any
poppler run that fails raises an error that is both a `ValueError` and a `subprocess.CalledProcessError`, from
`pdf_to_text`, `pdf_pages.pdftohtml_xml` and the rest.

**Poppler output is decoded strictly** (`tool_text`): `pdftotext` and `pdftohtml` write U+FFFD themselves as valid
UTF-8, which is kept for the refusal or the proven mapping; bytes that are not UTF-8 are refused, never turned into
U+FFFD.

## Page repairs (`pdf_pages`, applied by `pdf_to_text`)

Pages `pdftotext -layout` cannot read in order are repaired: a text layer doubled by an invisible copy (a font with opacity 0 whose text the visible text beside it spells letter for letter) is read once, in the visible copy's own words; a page where invisible text lies over words inside table cells (not whole copied lines, so that rule refuses it) is read with the invisible (alpha 0) text taken out of the file, only when each invisible element's letters, in order, are a run of the visible text of its lines, the visible elements are unchanged by the removal and the letters equal the page's less the invisible copy (rule 3 of its docstring; otherwise the page stays refused); two panels side by side (a gutter, six lines on each side, a repeated header, independent baselines) are read one panel after the other. A page that shows either defect and fails the check raises `ValueError`, so the source stays a stub; every other page is left exactly as `pdftotext -layout` printed it. Columns of running text that share one baseline grid are not read by these two rules (the panel rule refuses them on purpose); a caller may opt in to the running-text columns rule below.

**The panel rule is deliberately narrow:** over all 604 distinct PDFs (17,992 pages) that states-career-technical-education held when the rule was written it fires on exactly one page, South Carolina's two lists, and every other page is a near miss that must stay whole. A near miss is a page that passes the gutter test but not the others: 288 pages in 80 files have a gutter, six lines a side and independent baselines but no header (two or more DISTINCT words) repeated at the top of both sides (contents pages, message-and-board spreads, tables); 9 pages share a header-like top but sit on a common baseline grid (a table with one row per line). The worst case held is page 80 of the Missouri state plan, a six-column indicator table whose halves both start "Column Column Column" (one word repeated is a table's header, not two panels') and which only the baseline test kept whole by 0.28 against 0.25; it is a regression fixture (`tests/fixtures/pdf/mo-state-plan-page-80.pdf`) tested with the baseline limit loosened, so the header test is proven on its own. Loosen no threshold without re-running the sweep over every PDF an adopting corpus holds and listing where it fires. **Reading cost:** every `pdf_to_text` call now runs `pdftohtml -xml`, `pdftotext -bbox` and a Python scan of every page besides `pdftotext -layout`, about six times the old cost (measured over the 604 distinct held PDFs, seconds summed over four workers: layout 20.5, pdftohtml 33.2, bbox 29.8, rules 62.7, so 146 against 20.5; the review's CPU-second measure was 23.9, 39.1, 35.8, 70.7). A prefilter (scan for panels only when a layout line has an internal run of eight or more spaces) would remove most of it and is not done.

A corpus reader that cuts its own pages from `pdftotext -layout` and does not want repairs can call
`repair_pages(raw, pages)` and refuse the PDF if any page comes back changed.

## Running-text columns (opt-in)

**Running-text columns (opt-in; `pdf_pages.read_running_columns(raw, frame, ligature_clearances=None)`).** True two-column running text (Missouri's Code of State Regulations chapters, InDesign files whose columns share one baseline grid) is read as the running header across the page, the left column top to bottom, the right column top to bottom, and the footer across the page, and ONLY when all of these hold for the page: (frame) no word crosses the caller's `RunningFrame` edges (`header_bottom`, `footer_top`, whole points measured over the held file: Missouri's are 72 and 751, in the free strips between the header at 59.9 and the first body line at 82.7, and the last body line at 749.0 and the footer at 753.2); (gutter) the body band between them has exactly one vertical strip of at least 8 points, in the middle four fifths of the page, that no word crosses, with at least 6 lines in each column; (order) the left column then the right column, read by geometry (`pdftotext -bbox` words, lines by height), spell character for character what `pdftotext -raw` gives for the same band, which is the order the text is stored in the file; (runs) the stored text of the whole page is the header, the band and the footer, each whole and in some order, so no frame edge cut a line of the body; (letters) the result has the letters and digits of the page as `pdftotext -layout` prints it. A page that fails any of these is REFUSED (`ColumnsRefusal`, with the condition and the first character where the two orders differ), never guessed, and a source whose part holds a refused page stays a stub; a page the panel or doubled-layer rule reads is refused to that rule. Line breaks, hyphenation at a line's end and paragraph gaps are as `pdftotext -layout` prints each column (as for a single-column PDF: nothing is joined or de-hyphenated). It runs the same two refusals as every other PDF reader, for the whole PDF (`ValueError`, so the entry becomes a stub): a replacement character (U+FFFD) in the text layer, and a wide single-letter glyph (`pdf_ligatures.check_ligature_glyphs`) not cleared for these bytes; the glyph check runs on every call, outside the page cache, because the clearances can change. It is opt-in: `pdf_to_text` never calls it, so no document changes unless the caller does. Held proof (Missouri's Code of State Regulations): Chapter 200 (18 pages) reads 13 pages, refuses pages 1 and 7 to 9 for the gutter and page 2 for the order; Chapter 400 (66 pages) reads 58, refuses pages 2 to 4 for the order (contents, stored row by row) and pages 1, 18, 19, 22 and 66 for the gutter.

## The ligature-glyph check (`pdf_ligatures.check_ligature_glyphs`)

The reader refuses a ligature glyph the font reads as ONE letter, so the text silently lacks the second ("Commitee" for "Committee", the District of Columbia plan's "tt" glyph 0x01A9). **The rule:** a glyph code of any font that is DRAWN in a content stream (pages and the form XObjects they draw), that the font's ToUnicode map reads as one of `t f i l h`, and whose advance width is at least 1.3 times that of the NARROWEST code the PDF draws for the same letter in the same font (its plain glyph; a code nothing draws is never the reference, because a scan's or OCR's font holds many codes per letter, widths from the recogniser, and the narrowest is often never drawn; the most-drawn code is not the reference either, because a table of place names can draw a "tt" ligature more often than the plain "t", as the New York allocations stub's bold face does, 21 against 13; fonts of the same name and code table count as one), makes the reader REFUSE the PDF (`ValueError`, so the source becomes a stub) unless (a) the caller passes a proof of that glyph, which the PDF must still show exactly (the caller
then rewrites the words it proved), or (b) the caller passes a clearance recorded for these exact bytes (a changed
file, or a rule that now finds more or fewer, voids it). A proof that names a glyph the PDF does not draw is refused.
The proof lets the PDF be read and does not rewrite anything. A PDF pypdf cannot read is refused too.

**Blind spots (such a PDF passes unexamined):** a font with no plain glyph of the letter to compare with, a font that draws the ligature and never the plain letter (nothing to compare it with), a font with no ToUnicode map, a Type 3 font, a composite font whose encoding is not Identity-H or Identity-V, a ligature mapped to a letter outside `t f i l h` (a capital: "Th" read as "T"; the rule would flag no more of the PDFs it was measured on with capitals included, but its clearances would grow) to nothing, or to fewer letters than it prints without being one letter ("ffi" mapped to "ff": the map names two letters, so the glyph is not watched), a ligature narrower than 1.3 times its letter's plain glyph, and a glyph whose width the font does not give; it reads dictionaries and content streams, not glyph outlines. A page's text can also be wrong in ways it never sees (a text layer from a scan's OCR).

## The HTML reader (`html_reader`)

The HTML tree reader: `decode` and `parse` for bytes, `parse_text` for a page or cut that is already text, `find`,
`find_all`, `line` (a markup fragment or node as one line of words), `render` with its `skip`, `trim`, `glue`, `marker`
("" writes no marker; `dot_bullets` writes `• ` for a bullet) and `link` options; a table row is one line, its cells
joined by ` | `, and an empty first or last cell leaves its pipe with no space outside it (`| b`, `a |`); bytes the
charset cannot decode raise `UndecodableBytes`, never U+FFFD.

**What the reader writes that is not literal page bytes,** each a rule of the markup and nothing else: a list item's marker is what a browser shows for it, from the `type` attribute of its `ol` or the `list-style-type` of its `style` (`a.`, `i.`, `A.`, `I.`, none for `none`), counted from `start` and from an item's own `value` (read only when it is plain digits, which is stricter than a browser: `value="3."` or `"3a"` is ignored here and a browser reads 3; no held page has one) (so `c.` for a third item); these markers are what the browser shows, not bytes of the page; the stylesheet and class names are not read, so a caller whose page styles a list only that way passes `marker`. A table is read as the blocks in its cells, not as rows, only when the markup says so: `role="presentation"` or `none`, a `summary` that says "for layout", "layout only" or "layout table", one cell in every row with no `th` and no `caption`, or (`border="0"`, no `th`) a cell spanning columns that holds three paragraphs or more. Where none of these holds the table stays rows, however much it looks like layout (a bordered table of contents with no `summary` is rows); a list in a cell of a table that stays rows is written inline with its markers and its indentation (a nested item is set off by more spaces than a top-level one; the cell is not flattened, so the nesting stays readable). Caution: a one-column table is read as blocks, so a one-column table of multi-line records (`name<br>street` in each row) would lose the line that ends one record and starts the next; none is held (every multi-row one-cell table with multi-line cells is a box or wrapper), so give such a page its own rule. Text set directly inside a `ul` or `ol`, outside any `li`, is kept in source order between the items on either side, and one that follows a loose inline element reads on that element's line (`<b>Note:</b> loose text here.` is `Note: loose text here.`); text directly inside a `table`, `tbody` or `tr` is still dropped (no read page has it). A `td` or `th` with no `tr` before it is read in an implied row, as a browser reads it.
