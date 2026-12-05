"""The snapshot recorder, the baseline recorder and the document writer, on a real corpus on
disk (ADR-0016). Together they are what an ingester calls after `Fetcher.get`."""
import textwrap
from pathlib import Path

import pytest
import yaml

from corpus_toolkit import config as config_mod
from corpus_toolkit import documents
from corpus_toolkit.repo import content_hash, hash_snapshot, parse_frontmatter
from corpus_toolkit.sources import manifest, snapshots

CORPUS_YML = """\
schema_version: 1
corpus:
  id: test-corpus
  name: Test Corpus
  jurisdiction: oregon
  archetype: document
content_roots:
  - path: "documents"
    doc_type: rule
source_manifest_path: _meta/sources
snapshot_dir: _meta/snapshots
disclaimer_marker: "NON-AUTHORITATIVE"
"""

GROUP_YML = """\
# Curated by hand -- comments and quoting are part of the review record.
group: rules
sources:
  - id: rule-a
    url: https://example.gov/a        # the canonical page
    format: html
    sha256: ''
  - id: rule-b
    url: https://example.gov/b
    format: html
    sha256: "0000000000000000000000000000000000000000000000000000000000000000"
"""

HTML_A = b"<html><body><p>" + b"Rule A text. " * 40 + b"</p></body></html>"


@pytest.fixture
def corpus(tmp_path):
    (tmp_path / "_meta" / "sources").mkdir(parents=True)
    (tmp_path / "documents").mkdir()
    (tmp_path / "_meta" / "corpus.yml").write_text(CORPUS_YML)
    (tmp_path / "_meta" / "sources" / "rules.yml").write_text(GROUP_YML)
    return config_mod.load(tmp_path / "_meta" / "corpus.yml")


# ---------------------------------------------------------------- record_baseline ------

def test_record_baseline_edits_one_line_and_nothing_else(corpus):
    path = corpus.source_manifest_path / "rules.yml"
    before = path.read_text()
    written = manifest.record_baseline(corpus, "rule-a", "a" * 64)
    assert written == path
    after = path.read_text()
    changed = [(o, n) for o, n in zip(before.splitlines(), after.splitlines()) if o != n]
    assert changed == [("    sha256: ''", f'    sha256: "{"a" * 64}"')]
    assert "# the canonical page" in after and after.startswith("# Curated by hand")
    assert yaml.safe_load(after)["sources"][1]["sha256"] == "0" * 64


def test_record_baseline_is_a_no_op_when_already_current(corpus):
    path = corpus.source_manifest_path / "rules.yml"
    before = path.read_bytes()
    assert manifest.record_baseline(corpus, "rule-b", "0" * 64) is None
    assert path.read_bytes() == before


def test_record_baseline_refuses_an_undeclared_or_duplicated_id(corpus):
    with pytest.raises(manifest.UndeclaredSource):
        manifest.record_baseline(corpus, "nope", "a" * 64)
    path = corpus.source_manifest_path / "rules.yml"
    path.write_text(path.read_text() + "  - id: rule-a\n    url: https://example.gov/dup\n")
    before = path.read_bytes()
    with pytest.raises(manifest.BaselineRefused, match="declared 2 times"):
        manifest.record_baseline(corpus, "rule-a", "a" * 64)
    assert path.read_bytes() == before


def test_record_baseline_keeps_crlf_endings(corpus):
    path = corpus.source_manifest_path / "rules.yml"
    path.write_bytes(GROUP_YML.replace("\n", "\r\n").encode())
    manifest.record_baseline(corpus, "rule-a", "b" * 64)
    data = path.read_bytes()
    assert b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")


def test_changes_still_exposes_the_editor_under_its_old_names():
    from corpus_toolkit.sources import changes
    assert changes._rewrite_sha256 is manifest.rewrite_sha256
    assert changes._plan_sha_edits is manifest.plan_sha_edits
    assert changes._rewrite_problem is manifest.rewrite_problem


# ---------------------------------------------------------------- record_snapshot ------

def test_record_snapshot_writes_both_files_hashes_both_ways_and_moves_the_baseline(corpus):
    text = "Rule A text. " * 40
    snap = snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", text)
    assert snap.fresh is True
    assert snap.raw_path == corpus.snapshot_dir / "rule-a.html" and snap.raw_path.read_bytes() == HTML_A
    assert snap.text_path == corpus.snapshot_dir / "rule-a.txt" and snap.text_path.read_text() == text
    assert snap.sha256 == hash_snapshot("rule-a", "html", corpus.snapshot_dir)
    assert snap.content_hash == content_hash(HTML_A, "html", corpus.volatile_patterns)
    assert snap.baseline == "written"
    group = yaml.safe_load((corpus.source_manifest_path / "rules.yml").read_text())
    assert group["sources"][0]["sha256"] == snap.content_hash


def test_record_snapshot_over_unchanged_bytes_is_not_fresh_and_leaves_the_text_alone(corpus):
    snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", "first extraction " * 20)
    again = snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", "a DIFFERENT extractor " * 20)
    assert again.fresh is False
    assert again.text_path.read_text().startswith("first extraction")   # committed text wins
    assert again.baseline == "current"


def test_record_snapshot_for_a_source_the_manifest_does_not_declare(corpus):
    # html, not pdf: the baseline hash of a PDF runs pdftotext, which CI runners lack.
    page = b"<html><body><p>" + b"Orphan text. " * 30 + b"</p></body></html>"
    snap = snapshots.record_snapshot(corpus, "orphan", page, "html")
    assert snap.baseline == "undeclared" and snap.text_path is None
    assert (corpus.snapshot_dir / "orphan.html").is_file()
    assert snapshots.record_snapshot(corpus, "orphan", page, "html",
                                     baseline=False).baseline == "skipped"


def test_scan_with_committed_ocr_text_does_not_make_the_two_hashes_agree(corpus):
    """corpus-toolkit#175: `content_hash()`'s docstring used to claim the drift baseline
    and `hash_snapshot()` "agree only for image-only scans" -- true only by coincidence for
    a corpus that leaves scanned documents textless. This is the counter-example: the
    fetched bytes are image-only (no real text for `content_hash` to extract, so it falls
    back to a raw-byte hash of `raw`), but the corpus commits substantial OCR text -- over
    the 200-normalized-char floor, the oregon-kpm shape -- so `hash_snapshot` takes the
    TEXT path and hashes that instead. Image-only and yet the two disagree: the actual
    condition is "both fall back to raw bytes", not "the source is a scan"."""
    scan_raw = b"<html><body><img src=\"page-1.png\" alt=\"\"/></body></html>"  # no real text
    ocr_text = "Recognized statutory text promoted from OCR. " * 10             # > 200 chars
    assert len(ocr_text) >= 200

    snap = snapshots.record_snapshot(corpus, "orphan-scan", scan_raw, "html", ocr_text,
                                     baseline=False)

    assert snap.content_hash == content_hash(scan_raw, "html")   # raw-byte fallback, as claimed
    assert snap.sha256 != snap.content_hash                      # but hash_snapshot took the text path


def test_retrieved_date_advances_only_on_a_real_fetch(tmp_path):
    doc = tmp_path / "d.md"
    doc.write_text("---\nid: d\nretrieved: '2026-01-15'\n---\n\nbody\n")
    assert snapshots.retrieved_date(True, doc, today="2026-09-04") == "2026-09-04"
    assert snapshots.retrieved_date(False, doc, today="2026-09-04") == "2026-01-15"
    snap = tmp_path / "s.pdf"
    snap.write_bytes(b"x")
    assert snapshots.retrieved_date(False, tmp_path / "missing.md", snap) == \
        __import__("time").strftime("%Y-%m-%d", __import__("time").localtime(snap.stat().st_mtime))


# ---------------------------------------------------------------- write_document -------

def good_frontmatter(**over):
    fm = {
        "id": "rule-a", "title": "Rule A", "doc_type": "rule", "citation": "OAR 000-000-0000",
        "issuing_body": "Test Body", "source_url": "https://example.gov/a",
        "source_format": "html", "status": "current", "maintainer": "tests",
        "retrieved": "2026-09-04", "source_sha256": "a" * 64, "content_mode": "verbatim",
        "authority_level": "administrative-rule",
    }
    fm.update(over)
    return fm


BODY = "\n# Rule A\n\nNON-AUTHORITATIVE mirror.\n\nText.\n"


def test_write_document_orders_keys_fills_platform_defaults_and_round_trips(corpus):
    path = corpus.root / "documents" / "rule-a.md"
    documents.write_document(corpus, path, good_frontmatter(zzz_custom="kept last"), BODY)
    text = path.read_text()
    assert text.startswith("---\nschema_version: 1\ncorpus: test-corpus\njurisdiction: oregon\nid: rule-a\n")
    keys = list(parse_frontmatter(path)[0])
    order = documents.canonical_order()
    known = [k for k in keys if k in order]
    assert known == sorted(known, key=order.index)           # platform order
    assert keys[-1] == "zzz_custom"                           # unknown keys follow
    fm, body = parse_frontmatter(path)
    assert fm["last_verified"] == "" and fm["verified_by"] == ""
    assert fm["retrieved"] == "2026-09-04"                    # a string, not a date
    assert body.strip() == BODY.strip()


def test_write_document_refuses_before_writing_and_names_every_finding(corpus):
    path = corpus.root / "documents" / "rule-a.md"
    bad = good_frontmatter(id="other-id", doc_type="statute")
    del bad["title"]
    with pytest.raises(documents.DocumentError) as ei:
        documents.write_document(corpus, path, bad, "no marker here")
    msgs = ei.value.findings
    assert any("'title' is a required property" in m for m in msgs)
    assert any("id 'other-id' != filename stem 'rule-a'" in m for m in msgs)
    assert any("NON-AUTHORITATIVE" in m for m in msgs)
    assert any("doc_type 'statute' does not belong under 'documents/'" in m for m in msgs)
    assert not path.exists()


def test_write_document_honours_corpus_declared_doc_types(tmp_path):
    (tmp_path / "_meta").mkdir()
    (tmp_path / "docs").mkdir()
    (tmp_path / "_meta" / "corpus.yml").write_text(textwrap.dedent("""\
        schema_version: 1
        corpus: {id: test-two, name: T, jurisdiction: oregon, archetype: document}
        content_roots:
          - path: "docs"
            doc_type: county_policy
        schema:
          doc_types:
            - name: county_policy
              verbatim: true
        disclaimer_marker: "NON-AUTHORITATIVE"
        """))
    cfg = config_mod.load(tmp_path / "_meta" / "corpus.yml")
    assert cfg.extra_doc_types == {"county_policy": True}
    path = tmp_path / "docs" / "rule-a.md"
    with pytest.raises(documents.DocumentError):          # the shared enum alone refuses it
        documents.write_document(None, path, good_frontmatter(doc_type="county_policy",
                                                              corpus="test-two", jurisdiction="oregon"), BODY)
    documents.write_document(cfg, path, good_frontmatter(doc_type="county_policy"), BODY)
    assert parse_frontmatter(path)[0]["doc_type"] == "county_policy"


def test_render_document_is_pure_and_dates_become_quoted_strings():
    import datetime
    text = documents.render_document({"id": "x", "retrieved": datetime.date(2026, 9, 4)}, "b")
    assert "retrieved: '2026-09-04'\n" in text
    assert text.endswith("---\n\nb\n")
    assert yaml.safe_load(text.split("---")[1])["retrieved"] == "2026-09-04"


# ------------------------------------------- re-fetch then record (corpus-toolkit#236) ------

def _fetcher(bodies):
    import httpx
    from corpus_toolkit.sources.fetch import Fetcher
    it = iter(bodies)
    return Fetcher(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=next(it))),
                   sleep=lambda s: None, min_interval=0, log=lambda m: None)


def test_refetch_of_changed_bytes_leaves_text_and_source_sha256_describing_the_new_bytes(corpus):
    from corpus_toolkit.repo import normalize_ws
    import hashlib
    html_b = HTML_A.replace(b"Rule A", b"Rule B")
    f = _fetcher([HTML_A, html_b])
    dest = corpus.snapshot_dir / "rule-a.html"
    url = "https://example.gov/a"
    body, _ = f.snapshot(url, dest)
    snapshots.record_snapshot(corpus, "rule-a", body, "html", "Rule A text. " * 40)
    new_text = "Rule B text. " * 40
    body, fresh = f.snapshot(url, dest, refetch=True)
    assert body == html_b and fresh is True
    snap = snapshots.record_snapshot(corpus, "rule-a", body, "html", new_text)
    assert snap.text_path.read_text() == new_text
    assert snap.sha256 == hashlib.sha256(normalize_ws(new_text).encode()).hexdigest()


def test_refetch_of_changed_bytes_with_no_new_text_does_not_hash_the_old_text(corpus):
    import hashlib
    html_b = HTML_A.replace(b"Rule A", b"Rule B")
    f = _fetcher([HTML_A, html_b])
    dest = corpus.snapshot_dir / "rule-a.html"
    body, _ = f.snapshot("https://example.gov/a", dest)
    snapshots.record_snapshot(corpus, "rule-a", body, "html", "Rule A text. " * 40)
    body, _ = f.snapshot("https://example.gov/a", dest, refetch=True)
    snap = snapshots.record_snapshot(corpus, "rule-a", body, "html")
    assert not (corpus.snapshot_dir / "rule-a.txt").exists()
    assert snap.sha256 == hashlib.sha256(html_b).hexdigest()


def test_refetch_of_identical_bytes_keeps_the_committed_text(corpus):
    f = _fetcher([HTML_A, HTML_A])
    dest = corpus.snapshot_dir / "rule-a.html"
    body, _ = f.snapshot("https://example.gov/a", dest)
    snapshots.record_snapshot(corpus, "rule-a", body, "html", "first extraction " * 20)
    body, _ = f.snapshot("https://example.gov/a", dest, refetch=True)
    snap = snapshots.record_snapshot(corpus, "rule-a", body, "html", "other extractor " * 20)
    assert snap.text_path.read_text().startswith("first extraction")


def test_refetch_with_no_raw_file_on_disk_keeps_the_committed_text(corpus):
    # A corpus that does not keep raw files (or a fresh checkout) has a committed .txt and
    # nothing at `dest`. The Fetcher cannot see that anything changed, so it must not delete.
    f = _fetcher([HTML_A])
    dest = corpus.snapshot_dir / "rule-a.html"
    txt = corpus.snapshot_dir / "rule-a.txt"
    txt.parent.mkdir(parents=True, exist_ok=True)
    txt.write_text("committed text " * 20)
    assert not dest.exists()
    body, fresh = f.snapshot("https://example.gov/a", dest, refetch=True)
    assert fresh is True and body == HTML_A
    assert txt.exists()
    assert txt.read_text() == "committed text " * 20


# ------- record_snapshot told what the caller knew before the fetch (corpus-toolkit#241) ------

HTML_B = HTML_A.replace(b"Rule A", b"Rule B")
OLD_TEXT = "Rule A text. " * 40
NEW_TEXT = "Rule B text. " * 40


def test_refetch_through_the_fetcher_reports_fresh_and_writes_the_new_text(corpus):
    # Shape A: the previous raw file is on disk, the Fetcher replaces it, record_snapshot is
    # handed what the Fetcher knew.
    f = _fetcher([HTML_A, HTML_B])
    dest = corpus.snapshot_dir / "rule-a.html"
    got = f.snapshot("https://example.gov/a", dest)
    snapshots.record_snapshot(corpus, "rule-a", got[0], "html", OLD_TEXT)
    got = f.snapshot("https://example.gov/a", dest, refetch=True)
    snap = snapshots.record_snapshot(corpus, "rule-a", got[0], "html", NEW_TEXT,
                                     previous_content_hash=got.previous_content_hash)
    assert snap.fresh is True
    assert snap.text_path.read_text() == NEW_TEXT


def test_refetch_through_the_fetcher_over_identical_bytes_is_not_fresh(corpus):
    f = _fetcher([HTML_A, HTML_A])
    dest = corpus.snapshot_dir / "rule-a.html"
    got = f.snapshot("https://example.gov/a", dest)
    snapshots.record_snapshot(corpus, "rule-a", got[0], "html", OLD_TEXT)
    got = f.snapshot("https://example.gov/a", dest, refetch=True)
    snap = snapshots.record_snapshot(corpus, "rule-a", got[0], "html", NEW_TEXT,
                                     previous_content_hash=got.previous_content_hash)
    assert snap.fresh is False
    assert snap.text_path.read_text() == OLD_TEXT


def test_hash_only_corpus_refetch_of_changed_bytes_is_fresh_and_drops_the_stale_text(corpus):
    # Shape B: a committed .txt and a recorded hash, no raw file on disk. The corpus passes the
    # baseline its manifest already holds.
    first = snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", OLD_TEXT)
    (corpus.snapshot_dir / "rule-a.html").unlink()
    snap = snapshots.record_snapshot(corpus, "rule-a", HTML_B, "html", NEW_TEXT,
                                     previous_content_hash=first.content_hash)
    assert snap.fresh is True
    assert snap.text_path.read_text() == NEW_TEXT


def test_hash_only_corpus_with_no_new_text_does_not_keep_the_stale_text(corpus):
    import hashlib
    first = snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", OLD_TEXT)
    (corpus.snapshot_dir / "rule-a.html").unlink()
    snap = snapshots.record_snapshot(corpus, "rule-a", HTML_B, "html",
                                     previous_content_hash=first.content_hash)
    assert snap.fresh is True
    assert not (corpus.snapshot_dir / "rule-a.txt").exists()
    assert snap.sha256 == hashlib.sha256(HTML_B).hexdigest()


def test_hash_only_corpus_over_unchanged_bytes_is_not_fresh_and_keeps_its_text(corpus):
    first = snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", OLD_TEXT)
    (corpus.snapshot_dir / "rule-a.html").unlink()
    snap = snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", "other extractor " * 20,
                                     previous_content_hash=first.content_hash)
    assert snap.fresh is False
    assert snap.text_path.read_text() == OLD_TEXT
    assert snap.raw_path.read_bytes() == HTML_A      # the raw file is still written


def test_a_hook_that_writes_the_raw_file_itself_is_fresh_when_the_bytes_changed(corpus):
    # Shape C: the hook writes dest, then the shared flow calls record_snapshot with the
    # baseline recorded before the fetch.
    first = snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", OLD_TEXT)
    dest = corpus.snapshot_dir / "rule-a.html"
    dest.write_bytes(HTML_B)                           # the hook's own write
    snap = snapshots.record_snapshot(corpus, "rule-a", HTML_B, "html", NEW_TEXT,
                                     previous_content_hash=first.content_hash)
    assert snap.fresh is True
    assert snap.text_path.read_text() == NEW_TEXT


def test_without_previous_content_hash_record_snapshot_behaves_as_before(corpus):
    snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", OLD_TEXT)
    (corpus.snapshot_dir / "rule-a.html").write_bytes(HTML_B)
    snap = snapshots.record_snapshot(corpus, "rule-a", HTML_B, "html", NEW_TEXT)
    assert snap.fresh is False
    assert snap.text_path.read_text() == OLD_TEXT


def test_a_first_fetch_is_fresh_with_or_without_previous_content_hash(corpus):
    assert snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", OLD_TEXT).fresh is True
    assert snapshots.record_snapshot(corpus, "rule-b", HTML_A, "html", OLD_TEXT,
                                     previous_content_hash="").fresh is True


def test_an_unrecorded_previous_hash_is_the_same_as_none(corpus):
    snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", OLD_TEXT)
    snap = snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", NEW_TEXT,
                                     previous_content_hash="")
    assert snap.fresh is False and snap.text_path.read_text() == OLD_TEXT


def test_a_previous_hash_that_is_not_a_sha256_fails_loudly(corpus):
    with pytest.raises(ValueError, match="previous_content_hash"):
        snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", OLD_TEXT,
                                  previous_content_hash="not-a-hash")
    assert not (corpus.snapshot_dir / "rule-a.html").exists()      # nothing written


def test_fetcher_snapshot_still_unpacks_as_two_values_and_exposes_what_it_replaced(corpus):
    f = _fetcher([HTML_A, HTML_B, HTML_B])
    dest = corpus.snapshot_dir / "rule-a.html"
    first = f.snapshot("https://example.gov/a", dest)
    assert first.previous_content_hash is None               # nothing was on disk
    body, fresh = first
    assert (body, fresh) == (HTML_A, True)
    second = f.snapshot("https://example.gov/a", dest, refetch=True)
    assert second.previous_content_hash == content_hash(HTML_A, "html")
    assert second.previous_content_hash != content_hash(HTML_B, "html")
    cached = f.snapshot("https://example.gov/a", dest)
    assert cached[1] is False
    assert cached.previous_content_hash == content_hash(HTML_B, "html")


# ----------------------- the wrong kind of hash fails loudly (review of corpus-toolkit#241) -----

def test_the_plain_sha256_of_unchanged_bytes_is_refused_not_read_as_a_change(corpus):
    import hashlib
    snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", OLD_TEXT)
    with pytest.raises(ValueError, match="plain sha256"):
        snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", OLD_TEXT,
                                  previous_content_hash=hashlib.sha256(HTML_A).hexdigest())


def test_the_source_sha256_of_the_text_is_refused_and_named(corpus):
    # The corpus's text is its own extraction (a heading added), so source_sha256 and the
    # detector's content_hash are different values here, as they are in a real corpus.
    text = "Extracted by the corpus. " + OLD_TEXT
    first = snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", text)
    assert first.sha256 != first.content_hash
    with pytest.raises(ValueError, match="source_sha256") as exc:
        snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", text,
                                  previous_content_hash=first.sha256)
    assert "content_hash" in str(exc.value)            # and it says which one is wanted


def test_a_text_whose_hash_is_the_detector_hash_is_not_mistaken_for_the_wrong_kind(corpus):
    # OLD_TEXT is exactly what the detector extracts from HTML_A, so the two hashes coincide
    # and the value is right whichever name it goes by.
    first = snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", OLD_TEXT)
    assert first.sha256 == first.content_hash
    snap = snapshots.record_snapshot(corpus, "rule-a", HTML_B, "html", NEW_TEXT,
                                     previous_content_hash=first.sha256)
    assert snap.fresh is True


def test_a_wrong_kind_of_hash_writes_nothing(corpus):
    import hashlib
    with pytest.raises(ValueError):
        snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", OLD_TEXT,
                                  previous_content_hash=hashlib.sha256(HTML_A).hexdigest())
    assert not (corpus.snapshot_dir / "rule-a.html").exists()


def test_a_hash_of_some_other_document_is_still_just_a_change(corpus):
    # Only the two known wrong kinds are refused; any other well-formed hash is a prior state.
    snap = snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", OLD_TEXT,
                                     previous_content_hash="a" * 64)
    assert snap.fresh is True


def test_a_format_whose_content_hash_is_the_plain_sha256_is_not_refused(corpus):
    import hashlib
    raw = b'{"a": 1}'
    assert content_hash(raw, "json") == hashlib.sha256(raw).hexdigest()
    snap = snapshots.record_snapshot(corpus, "rule-j", raw, "json",
                                     previous_content_hash=hashlib.sha256(raw).hexdigest())
    assert snap.fresh is False


def test_uppercase_hex_is_refused_as_not_lowercase(corpus):
    with pytest.raises(ValueError, match="lowercase"):
        snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", OLD_TEXT,
                                  previous_content_hash="A" * 64)


# --------------------------------- the two mutants the first review found alive ----------------

def test_no_new_text_and_a_matching_hash_keeps_the_committed_text(corpus):
    first = snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html", OLD_TEXT)
    (corpus.snapshot_dir / "rule-a.html").unlink()
    snap = snapshots.record_snapshot(corpus, "rule-a", HTML_A, "html",
                                     previous_content_hash=first.content_hash)
    assert snap.fresh is False
    assert (corpus.snapshot_dir / "rule-a.txt").read_text() == OLD_TEXT
    assert snap.sha256 == first.sha256


def test_the_fetchers_hash_uses_the_corpus_volatile_patterns(corpus):
    import dataclasses
    import re
    import httpx
    from corpus_toolkit.sources.fetch import Fetcher
    cfg = dataclasses.replace(corpus, volatile_patterns=[re.compile(rb"token-[0-9]+")])
    old = HTML_A.replace(b"Rule A text. ", b"token-111 Rule A text. ", 1)
    new = HTML_A.replace(b"Rule A text. ", b"token-222 Rule A text. ", 1)
    bodies = iter([old, new])
    f = Fetcher(cfg, transport=httpx.MockTransport(
        lambda req: httpx.Response(200, content=next(bodies))),
        sleep=lambda s: None, min_interval=0, log=lambda m: None)
    dest = cfg.snapshot_dir / "rule-a.html"
    got = f.snapshot("https://example.gov/a", dest)
    snapshots.record_snapshot(cfg, "rule-a", got[0], "html", OLD_TEXT)
    got = f.snapshot("https://example.gov/a", dest, refetch=True)
    snap = snapshots.record_snapshot(cfg, "rule-a", got[0], "html", NEW_TEXT,
                                     previous_content_hash=got.previous_content_hash)
    assert got.previous_content_hash == snap.content_hash     # same hash, same patterns
    assert snap.fresh is False                                # only the volatile token moved


# -------------------------------- a Fetch survives copy, deepcopy and pickle -------------------

@pytest.mark.parametrize("how", ["copy", "deepcopy", "pickle"])
def test_a_fetch_survives_copy_deepcopy_and_pickle(corpus, how):
    import copy
    import pickle
    f = _fetcher([HTML_A, HTML_B])
    dest = corpus.snapshot_dir / "rule-a.html"
    f.snapshot("https://example.gov/a", dest)
    got = f.snapshot("https://example.gov/a", dest, refetch=True)
    twin = {"copy": copy.copy, "deepcopy": copy.deepcopy,
            "pickle": lambda x: pickle.loads(pickle.dumps(x))}[how](got)
    assert tuple(twin) == (HTML_B, True)
    assert twin.previous_content_hash == content_hash(HTML_A, "html")
