# PDF fixtures for tests/test_pdf_*.py (corpus-toolkit#267)

Real bytes, moved unchanged from `OregonAI/states-career-technical-education` (`tests/fixtures/pdf-pages/`). Each is a public
state publication, or one page cut from one, fetched by that corpus. The test that uses a file says which document and page it
is and how it was cut (`pdfseparate` verbatim, or re-saved with Ghostscript to shed shared resources).

`sc-nontraditional-programs.pdf` is the one whole document: South Carolina's "Nontraditional CTE Programs" list, one page, that
corpus's `_meta/snapshots/sc-scde-perkins-v-nontraditional-programs.pdf` (fetched 2026-12-04), for the two-panel rule.
