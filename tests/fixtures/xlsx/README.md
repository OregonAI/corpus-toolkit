# Excel fixtures for tests/test_xlsx_to_text.py (corpus-toolkit#239)

Real workbooks, copied byte for byte. Each is a public state publication, fetched on 2026-12-05
through the toolkit Fetcher by a corpus and committed there as `_meta/snapshots/<name>`. The
publisher and address are as recorded in that corpus's source seed file (`_meta/sources/<state>.yml`).

| file | publisher | address | what it tests |
|---|---|---|---|
| `ky-valid-industry-certifications-2026-27.xlsx` | Kentucky Department of Education, Office of Career and Technical Education | https://education.ky.gov/CTE/cter/Documents/26-27_Valid_Industry_Certification_List.xlsx | dates in Excel's built-in number format 14, shown as `m/d/yyyy` |
| `nj-ivc-list.xlsx` | New Jersey Department of Education (NJDOE), Office of Career Readiness | https://www.nj.gov/education/cte/secondary/docs/IVC_List.xlsx | zero-padded `000000` CIP codes; a hidden second sheet, mirrored last |
| `ia-irc-list-by-tier.xlsx` | Iowa Department of Education | https://educate.iowa.gov/media/12816/download?inline | the `m\-yyyy` date format (36 cells) |

Corpus: states-career-technical-education.
