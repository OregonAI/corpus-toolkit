"""Seam: corpus_toolkit.html_reader, the HTML tree reader (`parse`, `parse_text`, `find`, `render`; corpus-toolkit#267,
ADR-0020). The fixtures in tests/fixtures/html-reader/ are real bytes, see its README. Issue numbers below written without
a repository (#97, #145) are states-career-technical-education's."""
from pathlib import Path

import pytest

from corpus_toolkit import html_reader

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "html-reader"
PAGE = (FIXTURES / "dol-portal-mn-a.html").read_bytes()


def answer_lines(raw=PAGE, **options):
    tree = html_reader.parse(raw)
    answer = html_reader.find(tree, lambda n: "plan-answer__value" in n.classes)
    return html_reader.render(answer, **options)


def test_a_bulleted_item_is_one_line_opening_with_a_dash():
    assert "- Collaboration with PELSB to implement the Tiered Licensing System" in answer_lines()


def test_a_paragraph_is_one_line_and_the_page_furniture_is_not_text():
    lines = answer_lines()
    assert any(line.startswith("As the eligible agency for the administration of Career and Technical Education in the "
                               "state, Minnesota State Colleges and Universities, or Minnesota State, works closely")
               for line in lines)
    assert not any("<" in line or "plan-answer" in line for line in lines)


def test_skip_drops_a_node_and_what_is_in_it():
    lines = answer_lines(skip=lambda n: n.tag == "ul")
    assert "- Collaboration with PELSB to implement the Tiered Licensing System" not in lines
    assert "- Data research reporting and analysis support for local school districts" not in lines


def test_trim_rewrites_each_line_before_its_marker_is_added():
    lines = answer_lines(trim=lambda line: line.replace("Collaboration with", "Working with"))
    assert "- Working with PELSB to implement the Tiered Licensing System" in lines


def test_a_numbered_item_in_a_list_that_starts_at_n_is_numbered_n():
    """The portal writes each item as its own `<ol start="2">`; the committed document printed it as "1."."""
    lines = answer_lines()
    assert ("2. State Leadership: the secondary/postsecondary split of state leadership funds will be distributed as "
            "42% secondary and 58% postsecondary.") in lines
    assert not any(line.startswith("1. State Leadership") for line in lines)


def test_a_list_without_a_start_is_numbered_from_one_and_each_item_counts_on():
    raw = b'<ol><li>first</li><li>second</li></ol><ol start="5"><li>fifth</li><li>sixth</li></ol>'
    lines = html_reader.render(html_reader.parse(raw))
    assert lines == ["1. first", "2. second", "5. fifth", "6. sixth"]


def test_a_start_that_is_not_a_whole_number_is_ignored():
    lines = html_reader.render(html_reader.parse(b'<ol start="two"><li>a</li><li>b</li></ol>'))
    assert lines == ["1. a", "2. b"]


# ---- ordered lists numbered the way the page numbers them (issue #97) --------------------------------------------
# Fixtures are cut unchanged from committed snapshot bytes (tests/fixtures/shared/README.md).

def render_fixture(name, **options):
    return html_reader.render(html_reader.parse((FIXTURES / name).read_bytes()), **options)


def test_an_ol_of_type_a_keeps_the_letters_the_page_prints():
    lines = render_fixture("ma-603-cmr-4-letters.html")
    assert lines[0].startswith("a. Seeks resources from business, industry, colleagues")
    assert [l[:3] for l in lines[:3]] == ["a. ", "b. ", "c. "]
    assert next(l for l in lines if l.startswith("s. ")).startswith("s. ")      # the nineteenth item is the letter s


def test_an_ol_of_type_i_keeps_the_roman_numerals_and_a_plain_ol_around_it_stays_numbered():
    lines = [l.strip() for l in render_fixture("ma-603-cmr-4-lists.html")]
    assert "i. Three college degree credits in English." in lines
    assert "ii. Three college degree credits in mathematics." in lines
    assert "iv. Nine college degree credits in coursework, which may include courses related to the vocational technical education subject, additional English, mathematics, or science courses." in lines
    assert "2. One of the following:" in lines
    assert "1. Possession of a bachelor's degree; or" in lines


def test_a_css_list_style_type_on_an_ol_sets_its_markers_like_the_type_attribute():
    lines = render_fixture("wa-sbctc-policy-4-20-10-list.html")
    assert [l[:3] for l in lines[:2]] == ["A. ", "B. "]


def test_an_item_the_page_styles_with_no_marker_is_written_without_one():
    raw = b'<ol><li style="list-style-type: none;">Authority.</li><li>Criteria.</li></ol>'
    assert html_reader.render(html_reader.parse(raw)) == ["Authority.", "2. Criteria."]       # it still counts, as in a browser


def test_the_wrapper_items_of_a_nested_list_styled_none_add_no_marker_of_their_own():
    lines = render_fixture("mn-procedure-3-36-1-nested-none.html")
    assert lines[0].strip().startswith("1. Authority. The system office determines")
    assert not any(l.strip().startswith("1. 1.") for l in lines)


def test_list_markers_continue_in_letters_and_roman_numerals_past_the_first_dozen():
    assert [html_reader.ordinal(n, "lower-alpha") for n in (1, 26, 27, 52, 53)] == ["a", "z", "aa", "az", "ba"]
    assert [html_reader.ordinal(n, "lower-roman") for n in (1, 4, 9, 14, 40, 1994)] == ["i", "iv", "ix", "xiv", "xl", "mcmxciv"]
    assert [html_reader.ordinal(n, "upper-roman") for n in (3, 19)] == ["III", "XIX"]
    assert html_reader.ordinal(0, "lower-alpha") == "0"                                       # CSS falls back to decimal


# ---- layout tables ------------------------------------------------------------------------------------------------

def test_a_borderless_table_with_no_header_cell_is_page_layout_and_its_paragraphs_stay_paragraphs():
    """Michigan's EO 2007-4 page sets the whole order in the cell of a `border=0` table: every paragraph is a line."""
    lines = render_fixture("mi-eo-2007-04-layout.html")
    assert len(lines) > 20
    assert max(len(l) for l in lines) < 2000
    assert "ADMINISTRATIVE OVERSIGHT OF CAREER AND TECHNICAL EDUCATION PROGRAMS" in lines
    assert not any(l.startswith("|") or " | " in l for l in lines)


def test_a_table_with_a_header_cell_is_data_and_stays_one_line_per_row():
    raw = b'<table border="0"><tr><th>Year</th><th>Rate</th></tr><tr><td>2024</td><td><p>5</p><p>%</p></td></tr></table>'
    assert html_reader.render(html_reader.parse(raw)) == ["Year | Rate", "2024 | 5 %"]


def test_a_table_row_whose_last_cell_is_empty_ends_at_the_last_pipe_with_no_trailing_space():
    """The cells are joined by ' | ', so an empty last cell used to leave `x | ` with a space at the line's end."""
    raw = b"<table><tr><td>x</td><td></td></tr><tr><td>a</td><td></td><td>c</td></tr><tr><td></td><td>b</td></tr></table>"
    lines = html_reader.render(html_reader.parse(raw))
    assert lines == ["x |", "a |  | c", "| b"]
    assert all(line == line.rstrip() for line in lines)


def test_a_table_the_page_marks_as_presentation_is_layout_whatever_its_border():
    raw = b'<table role="presentation" border="1"><tr><td><p>one</p><p>two</p></td></tr></table>'
    assert html_reader.render(html_reader.parse(raw)) == ["one", "two"]


def test_a_table_nested_in_a_layout_table_cell_is_read_once():
    raw = b'<table border="0"><tbody><tr><td colspan="2"><p>before</p><p>and</p><p>after</p><table border="1"><tr><th>H</th></tr><tr><td>v</td></tr></table></td></tr></tbody></table>'
    assert html_reader.render(html_reader.parse(raw)) == ["before", "and", "after", "H", "v"]


# ---- images ---------------------------------------------------------------------------------------------------------

def test_an_image_with_no_alt_attribute_is_disclosed_where_it_sits_in_the_text():
    """South Dakota's block b holds its CTE Vision Framework as a picture with no alt attribute."""
    lines = render_fixture("sd-perkins-plan-b-image.html")
    assert lines[0] == "The state’s vision for CTE is"
    assert lines[1] == "[Image]"
    assert lines[2].startswith("Through this vision and goals")


def test_an_image_the_page_marks_decorative_with_an_empty_alt_is_not_text():
    assert html_reader.render(html_reader.parse(b'<p>a</p><img src="x.png" alt=""><p>b</p>')) == ["a", "b"]
    assert html_reader.render(html_reader.parse(b'<p>a</p><img src="x.png" alt="A chart"><p>b</p>')) == ["a", "[Image: A chart]", "b"]


def test_a_borderless_word_export_licence_table_with_paragraphs_in_its_cells_is_data():
    """Arkansas's licence table (ar-car-6-pt-300) has `border=0` and no header cell, and sets each cell's text in `<p>`s,
    four in the STEM row's licence cell: it is a table of rows."""
    lines = render_fixture("ar-car-6-pt-300-licence-table.html")
    assert lines[0] == "Program Area | License/Permit | Type"
    assert lines[4] == ("STEM | 575 Drafting & Design (7-12) 606 Pre-Engineering (7-12) 624 Biomedical (7-12) "
                        "627 Aviation Flight Technology (7-12) | Approved Technical Permits")


def test_a_borderless_data_table_with_column_spanning_title_cells_is_still_data():
    """ar-car-6-pt-300's action table has four `colspan` cells with 29 paragraphs in all, among rows of two cells."""
    lines = render_fixture("ar-car-6-pt-300-table.html")
    assert "CTSOs maintain membership requirements as defined by national or state bylaws and are active | Conditional Approval" in lines
    assert "Meets all Division of Career and Technical Education policies and standards | FULL APPROVAL" in lines


def test_a_borderless_table_of_degree_equivalents_is_data():
    """ar-car-6-pt-368's equivalence table: `border=0`, no header cell, paragraphs in every cell."""
    assert render_fixture("ar-car-6-pt-368-table.html")[1] == "Associate Degree+ 3.5 years | = Bachelor's Degree"


# ---- character sets -------------------------------------------------------------------------------------------------

def test_a_page_that_declares_no_charset_and_is_not_utf8_is_read_as_windows_1252():
    """Michigan's EO 2000-7 page declares no charset and holds Windows-1252 bytes (curly quotes)."""
    raw = (FIXTURES / "mi-eo-2000-07-no-charset.html").read_bytes()
    assert b"charset" not in raw[:4096].lower()
    text = " ".join(html_reader.render(html_reader.parse(raw)))
    assert "�" not in text


def test_a_page_that_declares_windows_1252_is_read_as_windows_1252():
    assert html_reader.render(html_reader.parse(b'<meta charset="windows-1252"><p>it\x92s</p>')) == ["it’s"]


def test_a_utf8_page_with_no_declaration_is_read_as_utf8():
    assert html_reader.render(html_reader.parse("<p>it’s</p>".encode("utf-8"))) == ["it’s"]


def test_a_page_that_declares_iso_8859_1_is_read_as_windows_1252_as_browsers_do():
    """Browsers read the labels iso-8859-1, latin1 and us-ascii as windows-1252, so 0x92 is a curly quote, not a control."""
    for label in ("iso-8859-1", "ISO-8859-1", "latin1", "us-ascii"):
        raw = b'<meta http-equiv="Content-Type" content="text/html; charset=' + label.encode() + b'"><p>it\x92s \xe9</p>'
        assert html_reader.render(html_reader.parse(raw)) == ["it’s é"], label


def test_a_utf8_byte_order_mark_wins_over_a_declared_iso_8859_1():
    raw = b'\xef\xbb\xbf<meta charset="iso-8859-1"><p>it\xe2\x80\x99s</p>'
    assert html_reader.render(html_reader.parse(raw)) == ["it’s"]


def test_a_state_may_rewrite_the_marker_of_a_list_item_it_knows_the_page_prints_differently():
    """`marker(list_node, text)` gets the marker the reader would write (`a. `, `1. `, `- `) and the list it belongs to, and
    returns the one to write: Hawaii's UHCC pages print a list of class `paren-lower-alpha` as (a), (b)."""
    raw = b'<ol class="paren-lower-alpha" type="a"><li>one</li><li>two</li></ol><ol><li>three</li></ol><ul><li>four</li></ul>'

    def parenthesised(lst, text):
        return f"({text[:-2]}) " if "paren-lower-alpha" in lst.classes else text
    assert html_reader.render(html_reader.parse(raw), marker=parenthesised) == ["(a) one", "(b) two", "1. three", "- four"]
    assert html_reader.render(html_reader.parse(raw)) == ["a. one", "b. two", "1. three", "- four"]


def test_a_state_may_have_each_links_target_written_after_its_text():
    """`link(a)` returns the text to write after a link's own text (or None for none): Kansas's Board of Regents pages
    keep each link's address, in brackets, where the page prints the link."""
    raw = (b'<p>See <a href="/rules/88-29a-1">the rule</a> and <a href="#top">the top</a>.</p>'
           b'<table><tr><td><a href="https://example.test/x">form</a></td><td>plain</td></tr></table>')

    def target(a):
        href = a.attrs.get("href") or ""
        return f" [{href}]" if href and not href.startswith("#") else None
    assert html_reader.render(html_reader.parse(raw), link=target) == [
        "See the rule [/rules/88-29a-1] and the top.", "form [https://example.test/x] | plain"]
    assert html_reader.render(html_reader.parse(raw)) == ["See the rule and the top.", "form | plain"]


def test_text_already_decoded_is_read_as_it_is_and_not_decoded_again():
    """`parse_text` takes a page (or a cut of one) that is already text; a charset it happens to declare is not applied."""
    page = '<html><head><meta charset="iso-8859-1"></head><body><p>café ’</p></body></html>'
    assert html_reader.render(html_reader.parse_text(page)) == ["café ’"]


def test_a_byte_the_declared_charset_cannot_decode_is_an_error_naming_the_charset_and_the_offset():
    """The corpus mirrors verbatim: a replacement character would record that a source character was lost."""
    raw = b'<html><head><meta charset="utf-8"></head><body><p>caf\xe9</p></body></html>'
    with pytest.raises(html_reader.UndecodableBytes) as err:
        html_reader.decode(raw)
    assert "utf-8" in str(err.value) and f"offset {raw.index(b'caf') + 3}" in str(err.value)


def test_a_byte_windows_1252_leaves_undefined_is_an_error_not_a_replacement_character():
    raw = b"<p>no charset, not utf-8: \x81</p>"
    with pytest.raises(html_reader.UndecodableBytes) as err:
        html_reader.decode(raw)
    assert "windows-1252" in str(err.value) and "offset 26" in str(err.value)


def test_a_byte_order_mark_page_with_a_bad_byte_is_an_error_at_the_offset_in_the_whole_file():
    raw = b"\xef\xbb\xbf<p>caf\xe9</p>"
    with pytest.raises(html_reader.UndecodableBytes) as err:
        html_reader.decode(raw)
    assert "offset 9" in str(err.value)


def test_windows_1252_text_with_no_declaration_still_decodes():
    assert html_reader.decode(b"<p>caf\xe9 \x92</p>") == "<p>café ’</p>"


def test_a_marker_rewrite_that_returns_an_empty_string_writes_no_marker():
    """The `marker` contract: return the text to write, or "" to write none (the item is its text alone)."""
    page = "<ol><li>one</li><li>two</li></ol><ul><li>three</li></ul>"
    assert html_reader.render(html_reader.parse_text(page), marker=lambda lst, text: "") == ["one", "two", "three"]


def test_dot_bullets_writes_a_bulleted_item_with_a_dot_and_leaves_a_numbered_one_alone():
    """Colorado's, Idaho's and Delaware's documents print `• ` where the reader's own marker is `- ` (issue #108)."""
    page = "<ul><li>one<ol><li>two</li></ol></li></ul>"
    assert html_reader.render(html_reader.parse_text(page), marker=html_reader.dot_bullets) == ["• one", "  1. two"]


# ---- a table with one cell in every row holds blocks, not data (issue #97) ------------------------------------------

def test_a_table_with_one_cell_in_each_row_and_no_header_cell_is_read_as_the_blocks_inside_it():
    """New York's self-study guideline sets a paragraph and a lower-roman list in the single cell of a bordered table
    (its snapshot): the paragraph and each item are lines, as outside the table."""
    lines = render_fixture("ny-cte-guideline-self-study-one-cell-table.html")
    assert len(lines) == 7
    assert lines[0].startswith("CR 100.5 (d)(6)(iv)(a)(2) a certification that the board of education")
    assert lines[1].startswith("i. a technical and academic curriculum that achieves the commencement level")
    assert lines[6].startswith("vi. an assurance that data on student progress and performance")
    assert not any(" | " in l for l in lines)


def test_a_table_with_a_header_cell_or_a_second_column_is_still_one_line_per_row():
    one_column_with_header = b"<table><tr><th>Head</th></tr><tr><td><p>a</p><p>b</p></td></tr></table>"
    assert html_reader.render(html_reader.parse(one_column_with_header)) == ["Head", "a b"]
    two_columns = b"<table><tr><td>k</td><td><p>a</p><p>b</p></td></tr></table>"
    assert html_reader.render(html_reader.parse(two_columns)) == ["k | a b"]


# ---- cells the page writes with no row of their own (issue #97) -----------------------------------------------------

def test_a_cell_written_with_no_tr_of_its_own_is_read_in_a_row_of_its_own_as_a_browser_reads_it():
    """South Dakota's certification page (its snapshot) lists its link buttons
    as cells of one table; seven of them follow a `</tr>` or an unclosed `<tr>` with a bare `<td>`, and the reader dropped
    their words."""
    lines = render_fixture("sd-doe-cte-teacher-certification-buttons-table.html")
    assert lines == ["Educator Portal Log-in", "CTE Methods Options", "Administrator Approval Form for State Mentoring",
                     "Application Options", "and Instructions", "Mentoring", "Options",
                     "SDIS/Adolescent Psychology Course Options", "CTE Experience", "Verification EPV2",
                     "CTE Alternative Certification", "Intent to Employ", "CTE Alternative Certification",
                     "Annual Progress Report", "CTE Instructor Permit", "Intent to Employ", "CTE Instructor Permit",
                     "Renewal Recommendations"]


def test_cells_that_follow_each_other_without_a_tr_share_the_implied_row():
    raw = b"<table><td>a</td><td>b</td><tr><td>c</td></tr></table>"
    assert html_reader.render(html_reader.parse(raw)) == ["a | b", "c"]


# ---- a table the page says is for layout; an item with a value (issue #97) -----------------------------------------

def test_a_table_whose_summary_says_it_is_for_layout_is_read_as_the_blocks_in_its_cells():
    """New York's 8 NYCRR 100.4(c) page sets its table of contents in a table with `summary="for layout only"`; the
    second cell's list opens at `value="3"`, so its items are c., d. and e., the letters the page shows."""
    lines = render_fixture("ny-nycrr-100-4-c-contents-table.html")
    assert lines[:3] == ["a. Definitions:", "  - Technology education", "  - Home and career skills"]
    assert lines[3] == "b. Program requirements for students in grades five and six"
    assert lines[4:7] == ["c. Unit of study requirements in grades seven and eight",
                          "d. Grade 8 acceleration for diploma credit",
                          "e. Assessment requirements in grades seven and eight"]
    assert not any(" | " in l for l in lines)


def test_a_table_with_two_columns_and_no_layout_signal_stays_data_when_its_cells_hold_lists():
    raw = b"<table><tr><td><ul><li>a</li><li>b</li></ul></td><td>c</td></tr></table>"
    assert html_reader.render(html_reader.parse(raw)) == ["- a - b | c"]


def test_an_item_with_a_value_is_numbered_by_it_and_the_items_after_it_go_on_from_there():
    raw = b'<ol type="a"><li>x</li><li value="4">y</li><li>z</li></ol><ol><li value="oops">k</li></ol><ul><li value="9">u</li></ul>'
    assert html_reader.render(html_reader.parse(raw)) == ["a. x", "d. y", "e. z", "1. k", "- u"]


# ---- an empty first cell ----------------------------------------------------------------------------------------------

def test_a_row_whose_first_cell_is_empty_starts_at_the_first_pipe_with_no_space_before_it():
    """Alabama's block c has a header row whose corner cell is empty (`<th>&nbsp;</th>`)."""
    lines = render_fixture("al-perkins-plan-c-corner-cell-table.html")
    assert lines[0] == "| Description"
    raw = b"<table><tr><td></td><td></td><td>c</td></tr><tr><td> </td><td>b</td></tr></table>"
    assert html_reader.render(html_reader.parse(raw)) == ["|  | c", "| b"]


# ---- a list in a table cell ------------------------------------------------------------------------------------------

def test_a_nested_item_in_a_table_cell_stays_distinguishable_from_a_top_level_one():
    """Florida's plan block b: an item with a sub-item, then two more top-level items, all in one cell. The cell is one
    line; the nested item keeps the indentation that sets it off (three spaces), a top-level one has one space."""
    cell = render_fixture("fl-perkins-plan-b-nested-list-cell-row.html")[0].split(" | ", 1)[1]
    assert "process and method for:   - Evaluating existing efforts" in cell
    assert "those efforts. - Evaluating whether the agency has underrepresented" in cell
    assert "in the professions. - Provide a summary description" in cell


def test_a_summary_that_only_mentions_layout_does_not_make_a_data_table_layout():
    raw = b'<table summary="page layout of fees by county"><tr><td>a</td><td>b</td></tr><tr><td>c</td><td>d</td></tr></table>'
    assert html_reader.render(html_reader.parse(raw)) == ["a | b", "c | d"]
    raw = raw.replace(b"page layout of fees by county", b"layout table")
    assert html_reader.render(html_reader.parse(raw)) == ["a", "b", "c", "d"]


def test_line_reads_a_markup_fragment_or_a_node_as_one_line_of_its_words():
    """#116 review: the one shared way to read a cut of a page as one line (states had five private copies)."""
    line, parse_text = html_reader.line, html_reader.parse_text
    assert line('<b>a</b>\n  <i title="x>y">b</i>\xa0c<br>d') == "a b c d"
    node = parse_text("<p>one <b>two</b></p>")
    assert line(node) == "one two"


MEMO = (FIXTURES / "ma-acls-policy-memo-01-2020-loose-list-text.html").read_bytes()


def memo_lines():
    return html_reader.render(html_reader.parse(MEMO))


def test_text_set_directly_in_a_list_is_kept_between_its_items():
    """#145: `<ul><li>One.</li><b>Note:</b> loose text here.<li>Two.</li></ul>` lost "loose text here."."""
    lines = html_reader.render(html_reader.parse_text("<ul><li>One.</li><b>Note:</b> loose text here.<li>Two.</li></ul>"))
    assert lines == ["- One.", "Note: loose text here.", "- Two."]


def test_loose_text_with_no_element_before_it_is_its_own_line_between_items():
    lines = html_reader.render(html_reader.parse_text("<ol><li>One.</li>loose text<li>Two.</li></ol>"))
    assert lines == ["1. One.", "loose text", "2. Two."]


def test_blank_space_between_items_is_not_a_line():
    lines = html_reader.render(html_reader.parse_text("<ul>\n <li>One.</li>\n <li>Two.</li>\n</ul>"))
    assert lines == ["- One.", "- Two."]


def test_loose_inline_elements_and_text_between_items_join_into_one_line():
    lines = html_reader.render(html_reader.parse_text("<ul><li>a</li><b>X</b> <i>Y</i><li>b</li></ul>"))
    assert lines == ["- a", "X Y", "- b"]


def test_a_malformed_closing_tag_before_the_note_still_reads_as_the_notes_words():
    lines = html_reader.render(html_reader.parse_text("<ul><li>One.</li></b>Note:</b> What HAS NOT changed: x. \n</ul>"))
    assert lines == ["- One.", "Note: What HAS NOT changed: x."]


def test_the_known_memo_keeps_the_passages_it_lost_in_source_order():
    text = "\n".join(memo_lines())
    passages = [
        "Note: ACLS recommends entering attendance every day during class.",
        "Note: ACLS recommends enrolling students before they start classes to ensure that teachers can enter students' attendance in up-to-date rosters on their first day of class.",
        "Note: In FY21 and going forward, programs will submit all sheets in the workbook.",
        "Program specialists will log desk review submissions, review them for accuracy, identify areas of concern (e.g., low enrollment), and contact programs if necessary.)",
        "Note: What HAS changed: ABE students at levels 3 (GLE 4-5.9), 4 (GLE 6-8.9), and 5 (GLE 9-10.9) must be pre- and post-tested tested with either the MAPT-CCR for Reading or MAPT-CCR for Math.",
        "However, programs are encouraged to pre- and post-test students at these levels in both reading and math to increase the likelihood of measurable skill gains (MSG) outcomes.",
        "Note: What HAS NOT changed: Students enrolled in STAR classes must be pre- and post-tested in reading.",
    ]
    at = -1
    for passage in passages:
        found = text.find(passage)
        assert found > at, passage
        at = found


def test_the_known_memos_malformed_note_reads_on_the_line_of_the_text_before_it():
    """A browser lays `</b>Note:</b>` out inline after the text before it, so the memo reads it on that line."""
    assert any("measurable skill gains (MSG) outcomes. Note: What HAS NOT changed: Students enrolled in STAR classes must be pre- and post-tested in reading." in l for l in memo_lines())
