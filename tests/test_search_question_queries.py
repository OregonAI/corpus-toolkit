"""The keyword leg answers plain-language questions.

`search_corpus` used to match a document only if it held EVERY word of the query, so a
question ("what is the fee for a permit application to appropriate water") found nothing.
Now documents holding all of the (stop-word-filtered) words still come first, in the order
they always had, and when they do not fill the limit the list is extended with documents
holding SOME of the words, ranked by bm25. These tests observe only `search_corpus`.
"""
from tests.test_backends import DOC, corpus, fw   # noqa: F401  (corpus is a fixture)
from tests.test_overview_jurisdictions import _commit

QUESTION = "what is the fee for a permit application to appropriate water"


def _add(root, **kw):
    d = dict(title="T", doc_type="statute", citation="ORS 9.9", sha="c" * 64, tag="ors",
             glance="g", body="b")
    stub = kw.pop("stub", False)
    d.update(kw)
    text = DOC.format(**d)
    if stub:
        text = text.replace("content_mode: verbatim",
                            "content_mode: stub\nstub_reason: not public", 1)
    (root / "statutes" / f"{d['id']}.md").write_text(text)
    _commit(root)


def _ids(hits):
    return [h["id"] for h in hits]


def test_a_question_finds_documents_that_hold_only_some_of_its_words(corpus):
    hits = fw(corpus).search_corpus(QUESTION, mode="keyword", limit=5)
    assert set(_ids(hits)) == {"ors-1.010", "ors-2.020"}


def test_partial_hits_say_how_many_words_matched_and_full_hits_stay_unchanged(corpus):
    hits = fw(corpus).search_corpus(QUESTION, mode="keyword", limit=5)
    assert hits
    for h in hits:
        assert h["terms_matched"] < h["terms_total"]
        assert h["terms_total"] >= 4
    full = fw(corpus).search_corpus("permit fee", mode="keyword", limit=5)
    assert _ids(full)[0] == "ors-2.020"
    assert "terms_matched" not in full[0]
    assert (full[1]["terms_matched"], full[1]["terms_total"]) == (1, 2)


def test_documents_with_every_word_come_first_whatever_the_partial_scores(corpus):
    _add(corpus, id="ors-5.050", title="Noise", body="permit " * 60)
    _add(corpus, id="ors-6.060", title="Long",
         body="The fee is set by rule. " + "Unrelated filler text about boards. " * 40
              + "A permit is required.")
    hits = fw(corpus).search_corpus("permit fee", mode="keyword", limit=10)
    ids = _ids(hits)
    assert ids.index("ors-2.020") < ids.index("ors-5.050")
    assert ids.index("ors-6.060") < ids.index("ors-5.050")
    assert "terms_matched" not in hits[ids.index("ors-6.060")]
    assert hits[ids.index("ors-5.050")]["terms_matched"] == 1


def test_when_all_term_hits_fill_the_limit_nothing_partial_is_added(corpus):
    _add(corpus, id="ors-5.050", title="Noise", body="permit " * 60)
    hits = fw(corpus).search_corpus("permit fee", mode="keyword", limit=1)
    assert _ids(hits) == ["ors-2.020"]
    assert set(hits[0]) == {"id", "title", "citation", "doc_type", "issuing_body",
                            "path", "snippet"}


def test_a_citation_puts_the_document_holding_all_of_it_first(corpus):
    _add(corpus, id="ors-7.070", title="Other", citation="ORS 7.070",
         body="See section 2 and 020 elsewhere.")
    hits = fw(corpus).search_corpus("ORS 2.020", mode="keyword", limit=5)
    assert _ids(hits)[0] == "ors-2.020"
    assert "terms_matched" not in hits[0]


def test_a_query_of_only_stop_words_still_searches(corpus):
    hits = fw(corpus).search_corpus("a person may not", mode="keyword", limit=5)
    assert "ors-1.010" in _ids(hits)
    only = fw(corpus).search_corpus("the of and", mode="keyword", limit=5)
    assert only and all(isinstance(h["id"], str) for h in only)


def test_stop_words_do_not_make_a_document_match(corpus):
    # "the" is in every body; with the stop words dropped it cannot be what matched.
    hits = fw(corpus).search_corpus("the zebra", mode="keyword", limit=5)
    assert hits == []


def test_stubs_and_filters_apply_to_the_extended_list_too(corpus):
    _add(corpus, id="ors-8.080", title="Stub permit", body="permit water fee application", stub=True)
    hits = fw(corpus).search_corpus(QUESTION, mode="keyword", limit=10,
                                    tags=["ors"], doc_type="statute")
    assert "ors-8.080" not in _ids(hits)
    assert _ids(hits)
    none = fw(corpus).search_corpus(QUESTION, mode="keyword", doc_type="rule")
    assert all(h.get("no_hits") for h in none)


def test_query_text_cannot_inject_fts_operators(corpus):
    # Operators are inert text: "OR"/"NOT"/"NEAR" are just words, so with no stop-word
    # help a document must hold some of the real words to appear, and nothing raises.
    hits = fw(corpus).search_corpus('water OR permit NOT fee NEAR(a b) "x', mode="keyword")
    assert hits and all("id" in h for h in hits)
    assert "ors-2.020" in _ids(hits)
    hits = fw(corpus).search_corpus("permit* fee:", mode="keyword")
    assert _ids(hits)[0] == "ors-2.020"
    assert fw(corpus).search_corpus("zebra* NEAR", mode="keyword") == []


class _FakeSemantic:
    """A semantic leg that ranks fixed ids, best first."""
    def __init__(self, ids):
        self.ids = ids

    def available(self):
        return True

    def rank(self, query, want):
        return list(self.ids)[:want]


def _hybrid(root, ids):
    from corpus_toolkit.mcp.backends import FileBackend
    from tests.test_backends import load_config
    return FileBackend(load_config(str(root / "_meta" / "corpus.yml")), _FakeSemantic(ids))


def test_hybrid_all_word_hits_that_fill_the_limit_stay_first(corpus):
    be = _hybrid(corpus, ["ors-1.010"])
    for q in ("ORS 2.020", "permit fee"):
        assert [h["id"] for h in be.search(q, limit=1)] == ["ors-2.020"], q


def test_hybrid_partial_hits_appear_only_when_all_word_hits_fall_short(corpus):
    be = _hybrid(corpus, ["ors-1.010", "ors-2.020"])
    ids = [h["id"] for h in be.search("permit fee", limit=2)]
    assert ids[0] == "ors-2.020" and set(ids) == {"ors-1.010", "ors-2.020"}


def test_a_hit_holding_all_non_stop_words_but_not_the_stop_words_carries_no_keys(corpus):
    # "what" is in no document: tier 1 finds nothing, tier 2 (non-stop words) finds it.
    hits = fw(corpus).search_corpus("what permit fee", mode="keyword", limit=5)
    assert _ids(hits)[0] == "ors-2.020"
    assert "terms_matched" not in hits[0]
    assert all(h["terms_matched"] < h["terms_total"] for h in hits[1:])


def test_a_partial_hit_reports_how_many_of_the_words_it_holds(corpus):
    _add(corpus, id="ors-5.050", title="Two", body="permit fee water")
    hits = fw(corpus).search_corpus("permit fee water zebra", mode="keyword", limit=10)
    got = {h["id"]: h.get("terms_matched") for h in hits}
    assert got["ors-5.050"] == 3
    assert hits[_ids(hits).index("ors-5.050")]["terms_total"] == 4
    assert got["ors-2.020"] == 2 or got["ors-2.020"] == 1
    assert _ids(hits).index("ors-5.050") < _ids(hits).index("ors-1.010")
