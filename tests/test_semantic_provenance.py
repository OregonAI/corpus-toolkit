"""An embeddings index records what it was built from, and the server says whether it matches
the content it serves (corpus-toolkit#257, step 1 of #256).

Seams, all public: `build.build()` and `build.main()` (the console script), `build.check()`,
`config.load()`, `search.make(config)` / `SemanticIndex.status()`, `CorpusFramework.
corpus_overview()["semantic"]` and `health.check()`. No model and no network: the `hashing`
backend builds and queries locally.

THE FINGERPRINT DOES NOT MOVE. Every index in service was built with `corpus_fingerprint` as
it was, and a changed value would mark all of them stale on the day this ships. The golden
value below was measured on v1.40.2, before this change, on the fixture written here.
"""
import json
import logging
import threading

import pytest

np = pytest.importorskip("numpy")

from corpus_toolkit import config as config_mod  # noqa: E402
from corpus_toolkit.mcp import health  # noqa: E402
from corpus_toolkit.mcp.framework import CorpusFramework  # noqa: E402
from corpus_toolkit.semantic import build as build_mod  # noqa: E402
from corpus_toolkit.semantic import search as search_mod  # noqa: E402

LOGGER = "corpus_toolkit.semantic"

# corpus_fingerprint of the two documents below, measured on v1.40.2 before any change.
GOLDEN_FINGERPRINT = "6d49bda0ef731463f6389d819d4c29679621d9725bd93e8ad204493d55c1b1c5"

DOC_A = ('---\nid: doc-a\ntitle: A\ndoc_type: statute\n---\n\n## At a glance\n\nSummary of a.\n\n'
         '## Full text\n\nThe first   statute\ntext.\n')
DOC_B = '---\nid: doc-b\ntitle: B\ndoc_type: statute\n---\n\n## Full text\n\nSecond statute text.\n'

CORPUS_YML = """\
corpus:
  id: prov-test
  name: prov-test
  jurisdiction: test
  archetype: document
content_roots:
  - path: docs
    doc_type: statute
plugins:
  semantic_search_module: "corpus_toolkit.semantic.search"
{extra}"""


def make_corpus(root, extra=""):
    (root / "_meta").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "docs" / "a.md").write_text(DOC_A)
    (root / "docs" / "b.md").write_text(DOC_B)
    cfg = root / "_meta" / "corpus.yml"
    cfg.write_text(CORPUS_YML.format(extra=extra))
    return cfg


def name_in_corpus(cfg_path, *, backend=None, model=None):
    lines = ""
    if backend:
        lines += f'  semantic_backend: "{backend}"\n'
    if model:
        lines += f'  semantic_model: "{model}"\n'
    cfg_path.write_text(CORPUS_YML.format(extra=lines))


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("CORPUS_SEMANTIC_DIR", raising=False)
    monkeypatch.delenv("CORPUS_EMBEDDINGS_DIR", raising=False)
    monkeypatch.delenv("CORPUS_SEMANTIC_ENCODER_URL", raising=False)


@pytest.fixture
def corpus(tmp_path):
    return make_corpus(tmp_path)


def meta_of(cfg):
    return json.loads((cfg.parent / "embeddings" / "meta.json").read_text())


def write_meta(cfg, meta):
    (cfg.parent / "embeddings" / "meta.json").write_text(json.dumps(meta))


def built(cfg, **kw):
    assert build_mod.build(str(cfg), backend=kw.pop("backend", "hashing"), **kw) == 0


# ------------------------------------------------------------------ the fingerprint is frozen

def test_fingerprint_of_unchanged_content_keeps_its_value(corpus):
    paths = [corpus.parent.parent / "docs" / "a.md", corpus.parent.parent / "docs" / "b.md"]
    assert build_mod.corpus_fingerprint(paths) == GOLDEN_FINGERPRINT


# ----------------------------------------------------------------------- what meta.json says

def test_build_records_backend_model_revision_and_chunking(corpus):
    built(corpus)
    meta = meta_of(corpus)
    assert meta["backend"] == "hashing"
    assert meta["model"] == "hashing-ngram-v1"
    # The hashing backend has no hub revision; it is recorded as null, never invented.
    assert "model_revision" in meta and meta["model_revision"] is None
    assert meta["chunk_chars"] == build_mod.CHUNK_CHARS
    assert meta["chunk_overlap"] == build_mod.OVERLAP
    assert meta["fingerprint"] == GOLDEN_FINGERPRINT


def test_a_revision_the_backend_knows_is_recorded(corpus, monkeypatch):
    class Pinned:
        name, model, dim, revision = "hashing", "pinned-model", 8, "abc123def"

        def encode(self, texts):
            return np.ones((len(texts), 8), dtype=np.float32)

    monkeypatch.setattr(build_mod, "make_embedder", lambda *a, **k: Pinned())
    built(corpus)
    assert meta_of(corpus)["model_revision"] == "abc123def"


def test_revision_of_a_hub_snapshot_path():
    # The hub cache keeps a model at .../snapshots/<commit>; that directory name IS the
    # revision. Anything else is not known, and is None.
    from corpus_toolkit.semantic.embedders import revision_from_path
    sha = "a" * 40
    assert revision_from_path(f"/cache/models--org--m/snapshots/{sha}") == sha
    assert revision_from_path("/some/local/model") is None
    assert revision_from_path(None) is None


# ----------------------------------------------------------------- corpus.yml names the model

def test_corpus_yml_names_backend_and_model_and_the_build_reads_them(corpus):
    name_in_corpus(corpus, backend="hashing", model="named-in-yml")
    built(corpus, backend=None)
    assert meta_of(corpus)["model"] == "named-in-yml"


def test_flags_override_corpus_yml(corpus, monkeypatch):
    name_in_corpus(corpus, backend="hashing", model="named-in-yml")
    monkeypatch.setattr("sys.argv", ["build", "--config", str(corpus), "--backend",
                                     "hashing", "--model", "from-the-flag"])
    assert build_mod.main() == 0
    assert meta_of(corpus)["model"] == "from-the-flag"


def test_a_corpus_that_names_nothing_builds_as_before(corpus, monkeypatch):
    monkeypatch.setattr("sys.argv", ["build", "--config", str(corpus), "--backend", "hashing"])
    assert build_mod.main() == 0
    assert meta_of(corpus)["model"] == "hashing-ngram-v1"


def test_config_carries_the_named_backend_and_model(corpus):
    name_in_corpus(corpus, backend="model2vec", model="minishlab/potion-retrieval-32M")
    cfg = config_mod.load(corpus)
    assert cfg.semantic_backend == "model2vec"
    assert cfg.semantic_model == "minishlab/potion-retrieval-32M"
    name_in_corpus(corpus)
    cfg = config_mod.load(corpus)
    assert cfg.semantic_backend is None and cfg.semantic_model is None


@pytest.mark.parametrize("backend", ["auto", "word2vec", 7])
def test_an_unknown_backend_fails_at_load(corpus, backend):
    corpus.write_text(CORPUS_YML.format(extra=f"  semantic_backend: {backend!r}\n"))
    with pytest.raises(ValueError, match="semantic_backend"):
        config_mod.load(corpus)


def test_a_model_that_is_not_a_string_fails_at_load(corpus):
    corpus.write_text(CORPUS_YML.format(extra="  semantic_model: [a, b]\n"))
    with pytest.raises(ValueError, match="semantic_model"):
        config_mod.load(corpus)


# ------------------------------------------------------------------------------- --check

def test_check_passes_on_a_fresh_build(corpus, capsys):
    built(corpus)
    assert build_mod.check(str(corpus)) == 0


def test_check_fails_when_content_changed_and_says_content(corpus, capsys):
    built(corpus)
    (corpus.parent.parent / "docs" / "b.md").write_text(DOC_B.replace("Second", "Changed"))
    assert build_mod.check(str(corpus)) == 1
    assert "content" in capsys.readouterr().err


def test_check_fails_when_corpus_yml_names_another_model_and_says_model(corpus, capsys):
    built(corpus)
    name_in_corpus(corpus, model="another-model")
    assert build_mod.check(str(corpus)) == 1
    err = capsys.readouterr().err
    assert "model" in err and "another-model" in err and "hashing-ngram-v1" in err
    assert "content" not in err.replace("content fingerprint", "")  # not a content failure


def test_check_fails_when_corpus_yml_names_another_backend(corpus, capsys):
    built(corpus)
    name_in_corpus(corpus, backend="model2vec")
    assert build_mod.check(str(corpus)) == 1
    assert "backend" in capsys.readouterr().err


def test_check_passes_when_corpus_yml_names_what_was_built(corpus):
    name_in_corpus(corpus, backend="hashing", model="named-in-yml")
    built(corpus, backend=None)
    assert build_mod.check(str(corpus)) == 0


def test_check_fails_when_the_chunking_differs_from_the_toolkits(corpus, capsys):
    name_in_corpus(corpus, backend="hashing")
    built(corpus, backend=None)
    meta = meta_of(corpus)
    meta["chunk_chars"] = build_mod.CHUNK_CHARS // 2
    write_meta(corpus, meta)
    assert build_mod.check(str(corpus)) == 1
    assert "chunk" in capsys.readouterr().err


def test_a_corpus_that_names_nothing_is_checked_on_content_alone(corpus):
    built(corpus)
    name_in_corpus(corpus)                      # names nothing
    meta = meta_of(corpus)
    meta["model"], meta["chunk_chars"] = "something-else", 1
    write_meta(corpus, meta)
    assert build_mod.check(str(corpus)) == 0


def test_an_old_shape_meta_json_is_judged_on_content_alone(corpus, capsys):
    built(corpus)
    meta = meta_of(corpus)
    del meta["model_revision"]
    write_meta(corpus, meta)
    assert build_mod.check(str(corpus)) == 0
    name_in_corpus(corpus, backend="hashing", model="hashing-ngram-v1")
    assert build_mod.check(str(corpus)) == 0, "the named model matches; revision is absent"


# ------------------------------------------------------------------- the server's own check

def index_for(cfg_path):
    return search_mod.make(config_mod.load(cfg_path))


def settled(ix):
    assert ix.wait_for_freshness(10), "the freshness check did not finish"
    return ix.status()["index"]


def test_a_current_index_reports_current(corpus):
    built(corpus)
    assert settled(index_for(corpus)) == {"state": "current", "determined": "computed"}


def test_one_changed_document_makes_it_stale_with_both_fingerprint_prefixes(corpus):
    built(corpus)
    built_fp = meta_of(corpus)["fingerprint"]
    (corpus.parent.parent / "docs" / "b.md").write_text(DOC_B.replace("Second", "Changed"))
    got = settled(index_for(corpus))
    assert got["state"] == "stale"
    assert got["index_fingerprint"] == built_fp[:12]
    now = build_mod.corpus_fingerprint(
        list(__import__("corpus_toolkit.repo", fromlist=["x"]).content_files(
            config_mod.load(corpus))))
    assert got["content_fingerprint"] == now[:12] != got["index_fingerprint"]


def test_no_artifact_is_unknown_with_the_reason(corpus):
    got = settled(index_for(corpus))
    assert got["state"] == "unknown"
    assert "meta.json" in got["reason"]


def test_a_meta_without_a_fingerprint_is_unknown(corpus):
    built(corpus)
    meta = meta_of(corpus)
    del meta["fingerprint"]
    write_meta(corpus, meta)
    got = settled(index_for(corpus))
    assert got["state"] == "unknown" and "fingerprint" in got["reason"]


def test_an_old_shape_meta_loads_serves_and_is_current(corpus):
    built(corpus)
    meta = meta_of(corpus)
    del meta["model_revision"]
    write_meta(corpus, meta)
    ix = index_for(corpus)
    assert settled(ix) == {"state": "current", "determined": "computed"}
    assert ix.rank("statute", 5), "an old-shape artifact must still serve"


def test_state_is_checking_until_the_fingerprint_is_known(tmp_path):
    cfg = make_corpus(tmp_path)
    built(cfg)
    release = threading.Event()
    ix = search_mod.SemanticIndex(cfg.parent / "embeddings",
                                  content_fingerprint=lambda: release.wait(10) and
                                  meta_of(cfg)["fingerprint"])
    assert ix.status()["index"] == {"state": "checking"}
    release.set()
    assert settled(ix) == {"state": "current", "determined": "computed"}


def test_a_probe_that_raises_is_unknown_and_never_breaks_status(tmp_path):
    cfg = make_corpus(tmp_path)
    built(cfg)

    def boom():
        raise OSError("disk went away")

    ix = search_mod.SemanticIndex(cfg.parent / "embeddings", content_fingerprint=boom)
    got = settled(ix)
    assert got["state"] == "unknown" and "OSError" in got["reason"]


def test_a_stale_index_is_warned_once_and_still_serves(corpus, caplog):
    built(corpus)
    (corpus.parent.parent / "docs" / "b.md").write_text(DOC_B.replace("Second", "Changed"))
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        ix = index_for(corpus)
        assert settled(ix)["state"] == "stale"
        for _ in range(3):
            ix.status()
            assert ix.rank("statute", 5), "a stale index keeps serving"
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "stale" in r.message]
    assert len(warnings) == 1
    assert ix.status()["available"] is True


def test_corpus_overview_reports_the_state(corpus):
    built(corpus)
    fw = CorpusFramework(config_mod.load(corpus))
    assert fw._semantic.wait_for_freshness(10)
    assert fw.corpus_overview()["semantic"]["index"] == {"state": "current", "determined": "computed"}
    (corpus.parent.parent / "docs" / "b.md").write_text(DOC_B.replace("Second", "Changed"))
    fw2 = CorpusFramework(config_mod.load(corpus))
    assert fw2._semantic.wait_for_freshness(10)
    assert fw2.corpus_overview()["semantic"]["index"]["state"] == "stale"


def test_a_directly_built_index_reports_no_freshness(tmp_path):
    """No content probe, no claim: the module-level shims and corpus-supplied code keep the
    status() shape they had."""
    assert "index" not in search_mod.SemanticIndex(tmp_path).status()


def test_healthz_shows_the_state_without_failing_on_stale(corpus):
    built(corpus)
    (corpus.parent.parent / "docs" / "b.md").write_text(DOC_B.replace("Second", "Changed"))
    cfg = config_mod.load(corpus)
    ix = search_mod.make(cfg)
    assert ix.wait_for_freshness(10)
    ok, body = health.check(cfg, env={"MIN_DOCS": "0"}, semantic_status=ix.status)
    assert body["semantic_index"]["state"] == "stale"
    assert not any("stale" in f for f in body["failures"]), "warn, not fail"


# ------------------------------------------------- review fixes (corpus-toolkit#257)

def test_no_content_files_is_unknown_not_stale(corpus):
    """A server that sees no content (wrong content_roots, an image shipping no markdown)
    cannot say the index is stale: it has nothing to compare against."""
    built(corpus)
    for p in (corpus.parent.parent / "docs").glob("*.md"):
        p.unlink()
    ix = search_mod.make(config_mod.load(corpus))
    assert ix.wait_for_freshness(10)
    state = ix.status()["index"]
    assert state["state"] == "unknown"
    assert "no content files" in state["reason"]


def test_the_server_hands_its_live_index_state_to_healthz(corpus):
    """The wiring main() relies on: the built server exposes its framework, whose status
    reports the verdict. A rename on either side would leave healthz null forever."""
    from corpus_toolkit.mcp.server import build_server
    built(corpus)
    mcp = build_server(config_mod.load(corpus))
    fw = mcp.corpus_framework
    assert fw._semantic.wait_for_freshness(10)
    assert fw._semantic_status()["index"] == {"state": "current", "determined": "computed"}


def test_sentence_transformers_records_the_revision_after_the_model_loads(monkeypatch):
    """On a cold cache the revision only exists once the model has been fetched, so the
    lookup must come after the load (it read the cache before, and recorded null)."""
    import sys
    import types
    from corpus_toolkit.semantic import embedders
    downloaded = {"done": False}

    class FakeST:
        def __init__(self, model, device=None):
            downloaded["done"] = True

        def half(self):
            pass

        def get_embedding_dimension(self):
            return 4

    st = types.ModuleType("sentence_transformers")
    st.SentenceTransformer = FakeST
    torch = types.ModuleType("torch")
    torch.cuda = types.SimpleNamespace(is_available=lambda: False)
    monkeypatch.setitem(sys.modules, "sentence_transformers", st)
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setattr(embedders, "hub_revision",
                        lambda m: "abc123" if downloaded["done"] else None)
    assert embedders.SentenceTransformerEmbedder("some/model").revision == "abc123"
