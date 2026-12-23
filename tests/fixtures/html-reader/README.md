# HTML fixtures for tests/test_html_reader.py (corpus-toolkit#267)

Real bytes, moved unchanged from `OregonAI/states-career-technical-education` `tests/fixtures/shared/`. Each is a public
state publication: a whole committed snapshot, or a cut taken byte for byte from one. The paths below are that
repository's (`_meta/snapshots/<id>.html` is the snapshot of the source seeded under `<id>`).

`dol-portal-mn-a.html` is the committed snapshot of Minnesota's Perkins plan block a on the DOL WIOA State Plan Portal
(`_meta/snapshots/mn-perkins-plan-a.html`, fetched 2026-11-19), copied unchanged, for `tests/test_html_reader.py`.

Fixtures for `tests/test_html_reader.py` cut unchanged (byte for byte) from committed snapshots or from a state's fixture
that is itself a snapshot copy (#97):

- `ma-603-cmr-4-letters.html`, `ma-603-cmr-4-lists.html`: lists from 603 CMR 4.00 (`tests/fixtures/massachusetts/603cmr4-all.html`, identical to the withdrawn `ma-603-cmr-4.html` snapshot), `<ol type="a">` and `<ol type="i">`.
- `wa-sbctc-policy-4-20-10-list.html`: the first `<ol style="list-style-type: upper-alpha;">` of `_meta/snapshots/wa-sbctc-policy-4-20-10.html`.
- `mn-procedure-3-36-1-nested-none.html`: the nested lists under "Subpart C" of `_meta/snapshots/mn-procedure-3-36-1.html` (`<li style="list-style-type: none;">` wrappers).
- `mi-eo-2007-04-layout.html`: Michigan EO 2007-4 (`tests/fixtures/michigan/eo-2007-04.html`), a layout table that holds the whole order.
- `mi-eo-2000-07-no-charset.html`: `_meta/snapshots/mi-eo-2000-07.html`, no charset declared, Windows-1252 bytes.
- `sd-perkins-plan-b-image.html`: two paragraphs and the alt-less image between them from `_meta/snapshots/sd-perkins-plan-b.html`.
- `ar-car-6-pt-300-licence-table.html`, `ar-car-6-pt-300-table.html`, `ar-car-6-pt-368-table.html`: the first and the third `<table>` of `_meta/snapshots/ar-car-6-pt-300.html` and the one `<table>` of `ar-car-6-pt-368.html`, inside `<html><body>`, borderless Word-export data tables (#97).

Fixtures added for the table and list work of #97 (part 2), each cut unchanged (byte for byte) from a committed snapshot, one `<table>` and nothing around it:

- `ny-cte-guideline-self-study-one-cell-table.html`: the one `<table>` of `_meta/snapshots/ny-cte-guideline-self-study.html` (verbatim cut): one cell holding a paragraph and a lower-roman list.
- `ny-nycrr-100-4-c-contents-table.html`: the one `<table>` of `_meta/snapshots/ny-nycrr-100-4-c.html` (verbatim cut): a table of contents the page marks `summary="for layout only"`, lower-alpha lists in its cells, one item with `value="3"` and one with `value="6"`, a bulleted list nested in an item.
- `sd-doe-cte-teacher-certification-buttons-table.html`: the one `<table>` of `_meta/snapshots/sd-doe-cte-teacher-certification.html` (verbatim cut): seven cells the page writes with no `<tr>` of their own.
- `al-perkins-plan-c-corner-cell-table.html`: the second `<table>` of `_meta/snapshots/al-perkins-plan-c.html` (verbatim cut): a header row whose first cell is empty.
- `fl-perkins-plan-b-nested-list-cell-row.html`: one `<tr>` of `_meta/snapshots/fl-perkins-plan-b.html` (verbatim cut, wrapped in `<table>` and `</table>`): a cell holding a list with a nested item followed by two top-level items.

Fixture for the loose list text of #145, cut unchanged (lines 553-585, byte for byte) from the snapshot of the Massachusetts ACLS
Policy Memo #01-2020 (https://www.doe.mass.edu/news/news.aspx?id=25937), which lives in the history of `OregonAI/states-adult-education`
(`_meta/snapshots/ma-acls-policy-memo-01-2020.html` at 329a815):

- `ma-acls-policy-memo-01-2020-loose-list-text.html`: the three `<ul>` of the memo (and the paragraphs between them) whose `<b>Note:</b>` lines
  and text sit directly inside the list, outside any `<li>`; the last one has a malformed `</b>Note:</b>`.
