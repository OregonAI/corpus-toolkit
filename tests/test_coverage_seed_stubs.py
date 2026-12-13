"""corpus-toolkit#252: `coverage` also reports the stubs a corpus keeps only in its seed list.

A corpus whose rule is "a stub has no document file" records stubs as `stub: true` entries in
`_meta/sources/<jurisdiction>.yml`. The existing `stubs`/`stub_share` count stub DOCUMENT FILES
and keep that meaning; the seed list is reported in separate fields that say what they count.
"""
from pathlib import Path

from tests.test_backends import corpus, fw   # noqa: F401  (corpus is a fixture)
from tests.test_overview_jurisdictions import _commit
from tests.test_stub_documents import _add_stub


def _declare(root: Path, manifest: str | None = "_meta/sources", jurisdiction="x") -> None:
    yml = root / "_meta" / "corpus.yml"
    text = yml.read_text().replace("jurisdiction: oregon", f"jurisdiction: {jurisdiction}")
    if manifest:
        text += f'source_manifest_path: "{manifest}"\n'
    yml.write_text(text)


def _seed(root: Path, name: str, entries: list[str], head: str = "") -> None:
    d = root / "_meta" / "sources"
    d.mkdir(exist_ok=True)
    body = "".join(entries)
    (d / f"{name}.yml").write_text(head + "sources:\n" + body)


def _entry(id_, jur="x", *, stub=False, watch=False, reason="Blank form, left out by type.") -> str:
    s = f"- id: {id_}\n  jurisdiction: {jur}\n  url: https://example.invalid/{id_}\n"
    if stub:
        s += f"  stub: true\n  stub_reason: {reason!r}\n"
    if watch:
        s += "  watch_only: true\n"
    return s


def _issue_example(root: Path) -> None:
    """Three non-watch seed entries, one a stub; two document files; one watch page."""
    _declare(root)
    _seed(root, "x", [_entry("x-a"), _entry("x-b"), _entry("x-c", stub=True),
                      _entry("watch-x-index", watch=True)])
    _commit(root)


def test_the_issues_minimal_example_reports_the_seed_stub_share(corpus):
    _issue_example(corpus)
    x = fw(corpus).coverage("x")["jurisdictions"]["x"]
    # the existing fields still mean "stub document files" and are unchanged
    assert (x["documents"], x["stubs"], x["stub_share"]) == (2, 0, 0.0)
    assert x["seed"] == {"entries": 3, "stubs": 1, "stub_share": 1 / 3}


def test_a_watch_only_entry_is_neither_a_document_nor_a_stub(corpus):
    _declare(corpus)
    _seed(corpus, "x", [_entry("w1", watch=True), _entry("w2", stub=True, watch=True)])
    _commit(corpus)
    seed = fw(corpus).coverage("x")["jurisdictions"]["x"]["seed"]
    assert seed == {"entries": 0, "stubs": 0, "stub_share": None}


def test_stub_files_and_seed_stubs_are_never_added_together(corpus):
    _issue_example(corpus)
    _add_stub(corpus, "x-stub-file", jurisdiction="x")
    out = fw(corpus).coverage()
    x = out["jurisdictions"]["x"]
    assert x["stubs"] == 1 and x["seed"]["stubs"] == 1       # two measures, not 2
    assert out["totals"]["stubs"] == 1 and out["totals"]["seed_stubs"] == 1
    assert out["totals"]["seed_entries"] == 3


def test_the_seed_list_is_named_and_stub_reasons_are_not_categorised(corpus):
    _issue_example(corpus)
    out = fw(corpus).coverage()
    assert out["seed_list"] == {"measured": True, "source": "_meta/sources"}
    assert "reasons" not in str(out["jurisdictions"]["x"]["seed"])


def test_an_entry_maps_to_the_jurisdiction_it_names_not_its_file(corpus):
    _declare(corpus)
    _seed(corpus, "one-file", [_entry("a", "x"), _entry("b", "y", stub=True)])
    _commit(corpus)
    out = fw(corpus).coverage()
    assert out["jurisdictions"]["x"]["seed"] == {"entries": 1, "stubs": 0, "stub_share": 0.0}
    # y has a seed entry and no document: it is reported, not dropped
    assert out["seed_only"]["y"] == {"entries": 1, "stubs": 1, "stub_share": 1.0}
    assert "y" not in out["jurisdictions"]
    one = fw(corpus).coverage("y")["jurisdictions"]["y"]
    assert one["in_corpus"] is False and one["total"] == 0
    assert one["seed"] == {"entries": 1, "stubs": 1, "stub_share": 1.0}


def test_an_entry_without_a_jurisdiction_takes_its_groups_then_the_corpus(corpus):
    _declare(corpus)
    (corpus / "_meta" / "sources").mkdir()
    (corpus / "_meta" / "sources" / "g.yml").write_text(
        "jurisdiction: y\nsources:\n- id: a\n- id: b\n  stub: true\n  stub_reason: r\n")
    (corpus / "_meta" / "sources" / "h.yml").write_text("sources:\n- id: c\n")
    _commit(corpus)
    out = fw(corpus).coverage()
    assert out["seed_only"]["y"]["entries"] == 2
    assert out["jurisdictions"]["x"]["seed"]["entries"] == 1      # the corpus's own


def test_a_single_flat_manifest_file_is_read(corpus):
    _declare(corpus, manifest="_meta/source-manifest.yml")
    (corpus / "_meta" / "source-manifest.yml").write_text(
        "sources:\n" + _entry("a") + _entry("b", stub=True))
    _commit(corpus)
    assert fw(corpus).coverage("x")["jurisdictions"]["x"]["seed"]["stubs"] == 1


def test_no_seed_manifest_is_not_measured_never_zero(corpus):
    out = fw(corpus).coverage()
    assert out["seed_list"]["measured"] is False
    assert "does not exist" in out["seed_list"]["reason"]
    assert "seed" not in out["jurisdictions"]["oregon"]
    assert "seed_stubs" not in out["totals"] and "seed_only" not in out


def test_an_unreadable_seed_file_is_not_measured_and_names_the_file(corpus):
    _declare(corpus)
    _seed(corpus, "x", [_entry("a", stub=True)])
    (corpus / "_meta" / "sources" / "bad.yml").write_text("sources: [unclosed\n")
    _commit(corpus)
    out = fw(corpus).coverage("x")
    assert out["seed_list"]["measured"] is False and "bad.yml" in out["seed_list"]["reason"]
    assert "seed" not in out["jurisdictions"]["x"]
    assert out["jurisdictions"]["x"]["documents"] == 2        # the rest of coverage stands


def test_a_seed_schema_the_toolkit_does_not_recognise_is_not_measured(corpus):
    _declare(corpus)
    (corpus / "_meta" / "sources").mkdir()
    (corpus / "_meta" / "sources" / "x.yml").write_text("entries:\n- id: a\n  stub: true\n")
    _commit(corpus)
    out = fw(corpus).coverage("x")
    assert out["seed_list"]["measured"] is False
    assert "sources" in out["seed_list"]["reason"] and "x.yml" in out["seed_list"]["reason"]
    assert "seed" not in out["jurisdictions"]["x"]


def test_an_entry_that_is_not_a_mapping_is_not_measured(corpus):
    _declare(corpus)
    (corpus / "_meta" / "sources").mkdir()
    (corpus / "_meta" / "sources" / "x.yml").write_text("sources:\n- just-a-string\n")
    _commit(corpus)
    assert fw(corpus).coverage("x")["seed_list"]["measured"] is False


def test_seed_files_are_parsed_once_until_one_changes(corpus, monkeypatch):
    from corpus_toolkit import config as cfg
    _issue_example(corpus)
    f = fw(corpus)
    calls = []
    real = cfg.load_source_manifest_group_files
    monkeypatch.setattr(cfg, "load_source_manifest_group_files",
                        lambda c: calls.append(1) or real(c))
    f.coverage()
    f.coverage("x")
    assert len(calls) == 1
    p = corpus / "_meta" / "sources" / "x.yml"
    p.write_text(p.read_text() + _entry("x-d", stub=True))
    assert f.coverage("x")["jurisdictions"]["x"]["seed"]["stubs"] == 2
    assert len(calls) == 2


def test_a_new_seed_file_is_seen_without_a_restart(corpus):
    _issue_example(corpus)
    f = fw(corpus)
    assert f.coverage()["seed_list"]["measured"] is True
    _seed(corpus, "y", [_entry("y1", "y", stub=True)])
    assert "y" in f.coverage()["seed_only"]


def test_a_group_file_that_is_a_list_is_not_measured_and_names_the_file(corpus):
    _declare(corpus)
    _seed(corpus, "x", [_entry("a")])
    (corpus / "_meta" / "sources" / "listy.yml").write_text("- id: a\n  stub: true\n")
    _commit(corpus)
    out = fw(corpus).coverage("x")                     # must not raise
    assert out["seed_list"]["measured"] is False and "listy.yml" in out["seed_list"]["reason"]
    assert "seed" not in out["jurisdictions"]["x"]
    assert out["jurisdictions"]["x"]["documents"] == 2


def test_a_seed_directory_with_no_yml_file_is_not_said_to_be_missing(corpus):
    _declare(corpus)
    d = corpus / "_meta" / "sources"
    d.mkdir()
    (d / "README.md").write_text("notes\n")
    _commit(corpus)
    reason = fw(corpus).coverage("x")["seed_list"]["reason"]
    assert "does not exist" not in reason and "no *.yml" in reason


def test_an_entry_with_no_jurisdiction_anywhere_is_unspecified_not_a_blank_key(corpus):
    _declare(corpus)
    _seed(corpus, "x", [_entry("a", "x"), _entry("n", "x", stub=True)])
    (corpus / "_meta" / "sources" / "none.yml").write_text(
        "sources:\n- id: n1\n  url: https://example.invalid/n1\n  stub: true\n"
        "  stub_reason: 'Blank form.'\n")
    _commit(corpus)
    # no corpus-level jurisdiction for this reader: the entry names none and neither does its group
    f = fw(corpus)
    f.coverage()                                       # index the documents under jurisdiction x
    f.backend.config.jurisdiction = ""
    f.backend._seed._result = None                     # re-read the seed list under the new config
    out = f.coverage()
    assert "" not in out.get("seed_only", {})
    assert out["seed_unspecified"] == {"entries": 1, "stubs": 1, "stub_share": 1.0}
    assert out["totals"]["seed_entries"] == 3 and out["totals"]["seed_stubs"] == 2
