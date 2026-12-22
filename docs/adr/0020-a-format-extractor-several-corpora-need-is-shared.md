# ADR-0020 — A format extractor that several corpora need is shared; cleanup stays local

**Status:** accepted · **Date:** 2026-11-19 · decided by the owner · amended 2026-12-05 (third extractor, moved early) and 2026-12-22 (the PDF and HTML readers) · amends [ADR-0016](0016-ingest-primitives-are-shared-orchestration-is-local.md) (the "Local, in the corpus" list: "how to turn bytes into text")

## Context

ADR-0016 kept "how to turn bytes into text (PDF cleanup, page furniture, HTML slicing)" local
to each corpus. That covered per-source cleanup well. It also, read literally, covered
reading a file format at all. Practice already differed: `corpus_toolkit.html_to_text` was a
shared extractor, and PDF text is `pdftotext -layout` everywhere through the toolkit's
snapshot and hash code.

Word files broke the literal reading. `OregonAI/states-government-it` wrote a pandoc-based
reader (`src/ingest_docx.py`, 184 lines at 63fe68a). `OregonAI/states-career-technical-education`
needed the same reader for state Perkins plans and copied it verbatim, so one file was kept in
two repos with a header telling readers to change it in the first one. Four known defects
were fixed in neither. corpus-toolkit#219 asked for one shared reader, and the owner approved
it.

## Decision

1. **A reader for a file format moves into the toolkit once a second corpus needs it.** It
   is a pure function from bytes to text, plus a structured form where consumers need one.
   `html_to_text`, `docx_to_text` (`docx_to_text()` and `docx_blocks()`, corpus-toolkit#219) and
   `xlsx_to_text` (corpus-toolkit#239, see the amendment below) are the three. The first corpus may
   keep its own reader until a second one needs it.
2. **What stays local is unchanged in every other respect.** Per-source cleanup (page
   furniture, a state's statute page layout, slicing a section out of a chapter page), which
   extractor a corpus calls for which source, what the body says, and identity checks stay
   in the corpus, as ADR-0016 says.
3. **A shared extractor's output is public surface.** A change to the text it produces for
   unchanged input re-derives documents in every corpus that adopted it. So that change
   lists the affected files in CHANGELOG.md and MIGRATION.md, as #219 did for its 8 of 52
   Word files.
4. **A shared extractor does not by itself enter the drift hash.** `content_hash` and the
   Fetcher keep hashing a Word file's raw bytes. Routing a format through an extractor in
   the hash would re-baseline every source of that format on the platform, and would make
   drift runs need the extractor's tools (pandoc). That would be its own decision.

## Consequences

- A corpus that adopts a shared reader deletes its copy and re-derives the documents the
  shared reader reads differently. states-government-it and states-career-technical-education
  do this after the release that ships #219.
- A new external tool requirement comes with the reader (pandoc ≥ 3.11 for Word). It is
  checked with a clear error (at call time for pandoc; `xlsx_to_text`'s `openpyxl` is a Python
  import, so it is reported when the module is imported), and installed in the toolkit's own CI so the
  reader's tests run there.
- ADR-0016's list of shared primitives gains "format extractors once two corpora need them".
  Its boundary for everything else stands.

## Amendment, 2026-12-05 — `xlsx_to_text`, the third shared extractor, moved before a second corpus

`corpus_toolkit.xlsx_to_text.xlsx_to_text(raw)` reads an Excel workbook (corpus-toolkit#239). The
rule in point 1 says a reader moves "once a second corpus needs it". **This one moved earlier, at
the owner's request on 2026-12-05, with one adopting corpus so far**
(`states-career-technical-education`, whose reader had been reviewed and checked over 18 real
workbooks). That is an exception to the rule as written, not a new rule: point 1 still says a
second corpus, and the next reader waits for one unless the owner asks again.

- It follows points 2 to 4 unchanged. Cleanup and the corpus's own conversion-notes wording stay in
  the corpus; the module exports the two marker-line prefixes (`HIDDEN_SHEET_PREFIX`,
  `HIDDEN_SKIPPED_PREFIX`) so a corpus can find hidden content in the text without copying
  strings. Its output is public surface (point 3).
- `content_hash` and the Fetcher do not call it (point 4): a workbook's drift hash stays its raw
  bytes, and `fetch.UNSUPPORTED` still names `xlsx`, as it still names `docx`.
- Its external requirement is the `xlsx` extra (`openpyxl==3.1.5`, exactly the tested version). A
  missing extra fails at import of the module, not at call time as pandoc does (openpyxl is a Python
  import), with a message naming the extra. The toolkit's CI installs the extra so
  the reader's tests run there; the template does not depend on it.

## Amendment, 2026-12-22 — the PDF and HTML readers

`states-adult-education` became the second corpus to need the readers `states-career-technical-education` wrote: it held
byte copies, and a fix had to be carried by hand. The owner narrowed the move to format readers (corpus-toolkit#267).
The extractors point 1 names are now also:

- `corpus_toolkit.pdf_to_text.pdf_to_text()`, with `corpus_toolkit.pdf_pages` (page repairs, and the opt-in
  `read_running_columns()`) and `corpus_toolkit.pdf_ligatures` (`check_ligature_glyphs()`);
- `corpus_toolkit.html_reader` (`decode()`, `parse()`, `render()`): the tree reader. `html_to_text` stays as it is, for
  verification and the drift hash.

Points 2 to 4 apply unchanged. The contract, the refusals included, is in `docs/format-readers.md`: for these readers
a change to which inputs are refused is a change of output (point 3). Data keyed to one corpus's documents (ligature
clearances, proven mappings, restored snapshots) stays in the corpus and is passed in. A reader of one source rather
than a format (the DOL WIOA portal, the Oregon ORS and OAR readers) stays local under point 2. `content_hash` and the
Fetcher call none of them (point 4). Their external requirements are the `pdf` extra (`pypdf==7.2.0`), which fails at
import as `xlsx` does, and poppler-utils, which fails at call time as pandoc does.

states-career-technical-education and states-adult-education adopt after the release that ships them;
states-government-it adopts last.

