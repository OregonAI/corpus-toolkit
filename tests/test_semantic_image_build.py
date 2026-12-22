"""Everything a corpus image build needs to build and trust its own embeddings index
(corpus-toolkit#256, the second piece after #257).

Seams, all public: `build.build()` / `build.main()` / `build.check()`, `config.load()`,
`search.make(config)` / `SemanticIndex.status()`, `embedders.make_embedder()`, the
`corpus-fetch-semantic-model` command (`fetch_model.main(argv)`) and pyproject's extras. No
model and no network: the `hashing` backend builds locally and the fetch tests talk to a
stub HTTP server on 127.0.0.1.
"""
import json
import subprocess

import pytest

np = pytest.importorskip("numpy")

from corpus_toolkit import config as config_mod  # noqa: E402
from corpus_toolkit.semantic import build as build_mod  # noqa: E402
from corpus_toolkit.semantic import search as search_mod  # noqa: E402

DOC_A = ('---\nid: doc-a\ntitle: A\ndoc_type: statute\n---\n\n## At a glance\n\nSummary of a.\n\n'
         '## Full text\n\nThe first   statute\ntext.\n')
DOC_B = '---\nid: doc-b\ntitle: B\ndoc_type: statute\n---\n\n## Full text\n\nSecond statute text.\n'

CORPUS_YML = """\
corpus:
  id: image-test
  name: image-test
  jurisdiction: test
  archetype: document
content_roots:
  - path: docs
    doc_type: statute
plugins:
  semantic_search_module: "corpus_toolkit.semantic.search"
{extra}"""

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]


def git(root, *args):
    subprocess.run([*GIT, *args], cwd=root, check=True, capture_output=True)


def make_corpus(root, extra="", *, repo=True):
    (root / "_meta").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "docs" / "a.md").write_text(DOC_A)
    (root / "docs" / "b.md").write_text(DOC_B)
    cfg = root / "_meta" / "corpus.yml"
    cfg.write_text(CORPUS_YML.format(extra=extra))
    # The built artifact is not tracked, as in every corpus (docs/semantic.md).
    (root / ".gitignore").write_text("_meta/embeddings/\n_meta/.cache/\n")
    if repo:
        git(root, "init", "-q", "-b", "main")
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "content")
    return cfg


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for v in ("CORPUS_SEMANTIC_DIR", "CORPUS_EMBEDDINGS_DIR", "CORPUS_SEMANTIC_ENCODER_URL",
              "CORPUS_SEMANTIC_MODEL_PATH"):
        monkeypatch.delenv(v, raising=False)


@pytest.fixture
def corpus(tmp_path):
    return make_corpus(tmp_path)


def root_of(cfg):
    return cfg.parent.parent


def meta_of(cfg, d=None):
    return json.loads(((d or cfg.parent / "embeddings") / "meta.json").read_text())


def built(cfg, **kw):
    assert build_mod.build(str(cfg), backend=kw.pop("backend", "hashing"), **kw) == 0


def verdict(cfg):
    ix = search_mod.make(config_mod.load(cfg))
    assert ix.wait_for_freshness(30), "the freshness check did not finish"
    return ix.status()["index"]


@pytest.fixture
def no_recompute(monkeypatch):
    """Fail loudly if the server hashes the content: the point of the record."""
    def boom(*a, **k):
        raise AssertionError("the content fingerprint was recomputed")
    monkeypatch.setattr(build_mod, "content_fingerprint", boom)


# ------------------------------------------------------------------- 1. fast freshness

def test_the_build_records_which_content_it_hashed(corpus):
    built(corpus)
    meta = meta_of(corpus)
    assert meta["content_state"] and meta["content_listing"]
    assert meta["fingerprint"], "the fingerprint is recorded as before"


def test_a_clean_checkout_is_judged_by_the_record_without_hashing_the_content(
        corpus, no_recompute):
    built(corpus)
    assert verdict(corpus) == {"state": "current", "determined": "recorded"}


def test_an_edited_file_falls_back_to_recomputing_and_says_stale(corpus):
    built(corpus)
    (root_of(corpus) / "docs" / "b.md").write_text(DOC_B.replace("Second", "Changed"))
    got = verdict(corpus)
    assert got["state"] == "stale" and got["determined"] == "computed"


def test_a_committed_change_falls_back_to_recomputing_and_says_stale(corpus):
    built(corpus)
    (root_of(corpus) / "docs" / "b.md").write_text(DOC_B.replace("Second", "Changed"))
    git(root_of(corpus), "commit", "-q", "-am", "edit")
    got = verdict(corpus)
    assert got["state"] == "stale" and got["determined"] == "computed"


def test_a_change_outside_the_content_still_recomputes_and_is_current(corpus):
    """HEAD moved but the embeddable text did not: the record cannot vouch, the hash can."""
    built(corpus)
    (root_of(corpus) / "README.md").write_text("hello\n")
    git(root_of(corpus), "add", "-A")
    git(root_of(corpus), "commit", "-q", "-m", "readme")
    assert verdict(corpus) == {"state": "current", "determined": "computed"}


def test_a_dirty_tree_at_build_time_records_nothing(corpus):
    """`git status` lists a modified path, not its bytes: a file edited again after the build
    would look the same. Only a clean tree can be vouched for."""
    (root_of(corpus) / "docs" / "b.md").write_text(DOC_B.replace("Second", "Edited"))
    built(corpus)
    assert "content_state" not in meta_of(corpus)
    got = verdict(corpus)
    assert got["determined"] == "computed" and got["state"] == "current"


def test_a_directory_that_is_not_a_git_checkout_records_nothing(tmp_path):
    cfg = make_corpus(tmp_path, repo=False)
    built(cfg)
    assert "content_state" not in meta_of(cfg)
    assert verdict(cfg) == {"state": "current", "determined": "computed"}


def test_a_git_that_cannot_read_its_index_records_nothing(corpus):
    """`rev-parse` still answers with a truncated index while `status` fails and prints
    nothing, which reads as a clean tree. A status that did not succeed vouches for nothing."""
    (root_of(corpus) / ".git" / "index").write_bytes(b"garbage")
    built(corpus)
    assert "content_state" not in meta_of(corpus)
    assert build_mod.content_record(config_mod.load(corpus)) is None


def test_a_limited_build_records_nothing(corpus):
    """The record says the fingerprint is the whole content's; a --limit one hashes a subset."""
    built(corpus, limit=1)
    assert "content_state" not in meta_of(corpus)
    assert verdict(corpus)["state"] == "stale"


def test_an_index_from_before_the_record_is_computed_and_still_loads(corpus):
    built(corpus)
    meta = meta_of(corpus)
    for k in ("content_state", "content_listing"):
        del meta[k]
    (corpus.parent / "embeddings" / "meta.json").write_text(json.dumps(meta))
    assert verdict(corpus) == {"state": "current", "determined": "computed"}
    ix = search_mod.make(config_mod.load(corpus))
    assert ix.rank("statute", 5)


def test_an_untracked_content_file_added_after_the_build_is_not_vouched_for(corpus):
    built(corpus)
    (root_of(corpus) / "docs" / "c.md").write_text(
        '---\nid: doc-c\ntitle: C\ndoc_type: statute\n---\n\n## Full text\n\nThird.\n')
    got = verdict(corpus)
    assert got["state"] == "stale" and got["determined"] == "computed"


def test_an_ignored_content_file_added_after_the_build_is_not_vouched_for(corpus):
    """git status does not list an ignored file; the recorded file listing does."""
    (root_of(corpus) / ".gitignore").write_text("_meta/embeddings/\n_meta/.cache/\ndocs/c.md\n")
    git(root_of(corpus), "commit", "-q", "-am", "ignore c")
    built(corpus)
    (root_of(corpus) / "docs" / "c.md").write_text(
        '---\nid: doc-c\ntitle: C\ndoc_type: statute\n---\n\n## Full text\n\nThird.\n')
    got = verdict(corpus)
    assert got["state"] == "stale" and got["determined"] == "computed"


def test_a_record_does_not_change_the_fingerprint(corpus):
    built(corpus)
    paths = [root_of(corpus) / "docs" / "a.md", root_of(corpus) / "docs" / "b.md"]
    assert meta_of(corpus)["fingerprint"] == build_mod.corpus_fingerprint(paths)


def test_check_still_judges_on_the_fingerprint(corpus, capsys):
    built(corpus)
    (root_of(corpus) / "docs" / "b.md").write_text(DOC_B.replace("Second", "Changed"))
    assert build_mod.check(str(corpus)) == 1


# ------------------------------------------------------- 5. an index in its own directory

def test_an_index_in_its_own_directory_reports_what_one_in_meta_embeddings_does(
        tmp_path, monkeypatch, no_recompute):
    """The largest corpus ships its index outside the corpus image: built with --out, served
    through CORPUS_EMBEDDINGS_DIR. Same freshness, same provenance, same record."""
    cfg = make_corpus(tmp_path / "c")
    built(cfg)
    inside = verdict(cfg)
    inside_meta = meta_of(cfg)
    out = tmp_path / "elsewhere"
    built(cfg, out=str(out))
    monkeypatch.setenv("CORPUS_EMBEDDINGS_DIR", str(out))
    assert search_mod.artifact_dir(config_mod.load(cfg)) == out
    outside = verdict(cfg)
    assert outside == inside == {"state": "current", "determined": "recorded"}
    assert meta_of(cfg, out) == inside_meta
    ix = search_mod.make(config_mod.load(cfg))
    assert ix.rank("statute", 5), "the separate directory serves"


def test_a_stale_index_in_its_own_directory_is_stale(tmp_path, monkeypatch):
    cfg = make_corpus(tmp_path / "c")
    out = tmp_path / "elsewhere"
    built(cfg, out=str(out))
    (root_of(cfg) / "docs" / "b.md").write_text(DOC_B.replace("Second", "Changed"))
    monkeypatch.setenv("CORPUS_EMBEDDINGS_DIR", str(out))
    assert verdict(cfg)["state"] == "stale"


# ------------------------------------------------------------------ 2. a pinned model revision

REV = "a" * 40
OTHER_REV = "b" * 40


class PinnedStub:
    """An embedder that knows the revision it loaded, as the model2vec backend does."""
    name, dim = "model2vec", 8

    def __init__(self, model="org/model", revision=REV):
        self.model, self.revision = model, revision

    def encode(self, texts):
        return np.ones((len(texts), 8), dtype=np.float32)


def name_pin(cfg, *, backend="model2vec", model="org/model", revision=REV):
    lines = f'  semantic_backend: "{backend}"\n  semantic_model: "{model}"\n'
    if revision is not None:
        lines += f'  semantic_model_revision: "{revision}"\n'
    cfg.write_text(CORPUS_YML.format(extra=lines))


def loads(monkeypatch, **kw):
    monkeypatch.setattr(build_mod, "make_embedder", lambda *a, **k: PinnedStub(**kw))


def test_config_carries_the_named_revision(corpus):
    name_pin(corpus)
    assert config_mod.load(corpus).semantic_model_revision == REV
    name_pin(corpus, revision=None)
    assert config_mod.load(corpus).semantic_model_revision is None


@pytest.mark.parametrize("bad", ["main", "abc123", "A" * 40, "g" * 40, "a" * 41, 7, ["a"]])
def test_a_revision_that_is_not_a_full_commit_hash_fails_at_load(corpus, bad):
    corpus.write_text(CORPUS_YML.format(
        extra=f'  semantic_model: "org/model"\n  semantic_model_revision: {bad!r}\n'))
    with pytest.raises(ValueError, match="semantic_model_revision"):
        config_mod.load(corpus)


def test_a_revision_without_a_model_fails_at_load(corpus):
    corpus.write_text(CORPUS_YML.format(extra=f'  semantic_model_revision: "{REV}"\n'))
    with pytest.raises(ValueError, match="semantic_model_revision.*semantic_model"):
        config_mod.load(corpus)


def test_the_build_writes_an_index_when_the_loaded_model_is_at_the_named_revision(
        corpus, monkeypatch):
    name_pin(corpus)
    loads(monkeypatch)
    built(corpus, backend=None)
    assert meta_of(corpus)["model_revision"] == REV


def test_the_build_refuses_a_model_at_another_revision_and_writes_nothing(
        corpus, monkeypatch, capsys):
    name_pin(corpus)
    loads(monkeypatch, revision=OTHER_REV)
    assert build_mod.build(str(corpus)) == 1
    err = capsys.readouterr().err
    assert REV in err and OTHER_REV in err
    assert not (corpus.parent / "embeddings").exists()


def test_the_build_refuses_a_model_whose_revision_cannot_be_determined(
        corpus, monkeypatch, capsys):
    name_pin(corpus)
    loads(monkeypatch, revision=None)
    assert build_mod.build(str(corpus)) == 1
    assert "cannot be determined" in capsys.readouterr().err
    assert not (corpus.parent / "embeddings").exists()


def test_a_corpus_that_names_no_revision_builds_whatever_revision_loads(corpus, monkeypatch):
    name_pin(corpus, revision=None)
    loads(monkeypatch, revision=None)
    built(corpus, backend=None)
    assert meta_of(corpus)["model_revision"] is None


def test_the_pin_is_not_applied_to_a_model_a_flag_replaced(corpus, monkeypatch, capsys):
    """The revision belongs to the model it was named with, as the model does to its backend."""
    name_pin(corpus)
    loads(monkeypatch, model="org/other", revision=OTHER_REV)
    built(corpus, backend=None, model="org/other")
    assert meta_of(corpus)["model"] == "org/other"
    assert "revision" in capsys.readouterr().err


def test_check_reports_a_revision_mismatch_like_the_other_provenance_fields(
        corpus, monkeypatch, capsys):
    name_pin(corpus)
    loads(monkeypatch)
    built(corpus, backend=None)
    assert build_mod.check(str(corpus)) == 0
    name_pin(corpus, revision=OTHER_REV)
    assert build_mod.check(str(corpus)) == 1
    err = capsys.readouterr().err
    assert "model_revision" in err and REV in err and OTHER_REV in err


@pytest.mark.parametrize("drop", ["null", "absent"])
def test_check_fails_a_pinned_corpus_whose_index_records_no_revision(
        corpus, monkeypatch, capsys, drop):
    """A pin asks for proof. An index that cannot say which revision made it does not give it."""
    name_pin(corpus, revision=None)
    loads(monkeypatch, revision=None)
    built(corpus, backend=None)
    meta = meta_of(corpus)
    if drop == "absent":
        del meta["model_revision"]
    (corpus.parent / "embeddings" / "meta.json").write_text(json.dumps(meta))
    assert build_mod.check(str(corpus)) == 0, "nothing is pinned yet"
    name_pin(corpus)
    assert build_mod.check(str(corpus)) == 1
    assert "model_revision" in capsys.readouterr().err


# ------------------------------------ 3b. loading the model from a directory, keeping its id

import sys  # noqa: E402
import types  # noqa: E402

from corpus_toolkit.semantic import embedders  # noqa: E402

MODEL_ID = "org/model"


def fake_model2vec(monkeypatch, loaded):
    """A `model2vec` module whose StaticModel records what it was asked to load."""
    class StaticModel:
        @classmethod
        def from_pretrained(cls, ref, *a, **k):
            loaded.append(ref)
            return cls()

        def encode(self, texts):
            return np.ones((len(texts), 8), dtype=np.float32)

    mod = types.ModuleType("model2vec")
    mod.StaticModel = StaticModel
    monkeypatch.setitem(sys.modules, "model2vec", mod)


def model_dir(tmp_path, *, model=MODEL_ID, revision=REV):
    d = tmp_path / "model"
    d.mkdir()
    (d / "model.safetensors").write_bytes(b"weights")
    if revision is not None:
        (d / embedders.MODEL_MARKER).write_text(json.dumps({"model": model,
                                                            "revision": revision}))
    return d


def test_model2vec_loads_a_directory_and_still_reports_the_models_real_id(
        tmp_path, monkeypatch):
    loaded = []
    fake_model2vec(monkeypatch, loaded)
    d = model_dir(tmp_path)
    e = embedders.make_embedder("model2vec", 384, MODEL_ID, path=str(d))
    assert loaded == [str(d)], "the weights come from the directory, not the hub"
    assert e.model == MODEL_ID, "the id recorded and reported is the model's, not a path"
    assert e.revision == REV, "the revision is the one the fetch verified into that directory"


def test_a_directory_fetched_for_another_model_gives_no_revision(tmp_path, monkeypatch):
    fake_model2vec(monkeypatch, [])
    d = model_dir(tmp_path, model="org/another")
    assert embedders.make_embedder("model2vec", 384, MODEL_ID, path=str(d)).revision is None


def test_a_directory_with_no_marker_gives_no_revision(tmp_path, monkeypatch):
    fake_model2vec(monkeypatch, [])
    d = model_dir(tmp_path, revision=None)
    assert embedders.make_embedder("model2vec", 384, MODEL_ID, path=str(d)).revision is None


def test_the_build_loads_the_model_from_a_directory_and_records_the_real_id_and_revision(
        corpus, tmp_path, monkeypatch):
    fake_model2vec(monkeypatch, loaded := [])
    d = model_dir(tmp_path)
    name_pin(corpus)
    assert build_mod.build(str(corpus), model_path=str(d)) == 0
    assert loaded == [str(d)]
    meta = meta_of(corpus)
    assert meta["model"] == MODEL_ID and meta["model_revision"] == REV
    assert build_mod.check(str(corpus)) == 0


def test_the_build_refuses_a_model_directory_that_does_not_exist(corpus, tmp_path, capsys):
    name_pin(corpus)
    assert build_mod.build(str(corpus), model_path=str(tmp_path / "nope")) == 1
    assert "nope" in capsys.readouterr().err
    assert not (corpus.parent / "embeddings").exists()


def test_the_model_path_flag_reaches_the_build(corpus, tmp_path, monkeypatch):
    fake_model2vec(monkeypatch, loaded := [])
    d = model_dir(tmp_path)
    name_pin(corpus)
    monkeypatch.setattr("sys.argv", ["build", "--config", str(corpus), "--model-path", str(d)])
    assert build_mod.main() == 0
    assert loaded == [str(d)]


def test_the_serve_side_loads_the_directory_for_a_model2vec_index_and_reports_the_id(
        corpus, tmp_path, monkeypatch):
    fake_model2vec(monkeypatch, loaded := [])
    d = model_dir(tmp_path)
    name_pin(corpus)
    assert build_mod.build(str(corpus), model_path=str(d)) == 0
    loaded.clear()
    monkeypatch.setenv("CORPUS_SEMANTIC_MODEL_PATH", str(d))
    ix = search_mod.SemanticIndex(corpus.parent / "embeddings")
    assert ix.available()
    assert loaded == [str(d)]
    assert ix.status()["encoder_model"] == MODEL_ID


def test_a_model_path_does_not_break_the_remote_encoders_model_check(
        corpus, tmp_path, monkeypatch):
    """CORPUS_SEMANTIC_MODEL_PATH is a location, never a model: with an encoder URL set the
    artifact's model id is still what the encoder is checked against."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class H(BaseHTTPRequestHandler):
        def _send(self, obj):
            body = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            self._send({"model": MODEL_ID, "dim": 8})

        def do_POST(self):  # noqa: N802
            n = int(self.headers.get("Content-Length") or 0)
            texts = json.loads(self.rfile.read(n))["texts"]
            self._send({"vectors": [[1.0] * 8 for _ in texts]})

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        built(corpus)
        meta = meta_of(corpus)
        meta.update(backend="sentence-transformers", model=MODEL_ID, dim=8)
        vecs = np.ones((meta["n_chunks"], 8), dtype=np.int8)
        np.save(corpus.parent / "embeddings" / "vectors.i8.npy", vecs)
        (corpus.parent / "embeddings" / "meta.json").write_text(json.dumps(meta))
        monkeypatch.setenv("CORPUS_SEMANTIC_ENCODER_URL", f"http://127.0.0.1:{srv.server_port}")
        monkeypatch.setenv("CORPUS_SEMANTIC_MODEL_PATH", str(model_dir(tmp_path)))
        ix = search_mod.SemanticIndex(corpus.parent / "embeddings")
        assert ix.available(), ix.status()
        assert ix.status()["encoder_model"] == MODEL_ID
    finally:
        srv.shutdown()
        srv.server_close()


def test_sentence_transformers_loads_a_directory_and_still_reports_the_models_real_id(
        tmp_path, monkeypatch):
    loaded = []

    class FakeST:
        def __init__(self, ref, device=None):
            loaded.append(ref)

        def get_embedding_dimension(self):
            return 4

    st = types.ModuleType("sentence_transformers")
    st.SentenceTransformer = FakeST
    torch = types.ModuleType("torch")
    torch.cuda = types.SimpleNamespace(is_available=lambda: False)
    monkeypatch.setitem(sys.modules, "sentence_transformers", st)
    monkeypatch.setitem(sys.modules, "torch", torch)
    d = model_dir(tmp_path)
    e = embedders.make_embedder("sentence-transformers", 384, MODEL_ID, path=str(d))
    assert loaded == [str(d)] and e.model == MODEL_ID and e.revision == REV


# ------------------------------------------------------------------------------- 4. the extra

def _extras():
    from pathlib import Path
    try:
        import tomllib
    except ModuleNotFoundError:               # 3.10
        import tomli as tomllib
    return tomllib.loads((Path(__file__).resolve().parent.parent / "pyproject.toml")
                         .read_text())["project"]["optional-dependencies"]


def test_an_extra_builds_with_the_static_backend_at_exactly_the_tested_versions():
    extra = _extras()["semantic-build"]
    assert "numpy" in extra
    pins = [r for r in extra if r.startswith("model2vec")]
    assert len(pins) == 1 and pins[0].startswith("model2vec=="), \
        "exactly what was tested, as the comments on the other extras require"


def test_the_static_backend_extra_keeps_out_the_tokenizers_release_model2vec_cannot_use():
    """tokenizers 1.0.0 dropped `Tokenizer.get_vocab`, which model2vec 0.8.2 calls when it loads a model, and model2vec
    itself sets no upper bound: without one here every image build that makes an index fails."""
    assert "tokenizers<1" in _extras()["semantic-build"]


def test_the_extra_the_template_installs_is_unchanged_and_needs_no_model2vec():
    """Serving, with queries encoded elsewhere, must not need the static backend."""
    assert _extras()["semantic"] == ["numpy"]


def test_serving_never_imports_model2vec_when_the_encoder_is_remote():
    import subprocess as sp
    import sys as _sys
    code = ("import sys; import corpus_toolkit.semantic.search as s, "
            "corpus_toolkit.semantic.build, corpus_toolkit.semantic.fetch_model; "
            "assert 'model2vec' not in sys.modules")
    sp.run([_sys.executable, "-c", code], check=True)


# ------------------------- a static-model index served through the shared encoder (no model2vec)

def _encoder(model, dim=8):
    """A shared encoder service: GET /info, POST /encode."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class H(BaseHTTPRequestHandler):
        def _send(self, obj):
            body = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            self._send({"model": model, "dim": dim})

        def do_POST(self):  # noqa: N802
            n = int(self.headers.get("Content-Length") or 0)
            texts = json.loads(self.rfile.read(n))["texts"]
            self._send({"vectors": [[1.0] * dim for _ in texts]})

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01},
                     daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


def model2vec_artifact(corpus, monkeypatch):
    """An index built with the (faked) static backend, then the fake removed: serving must
    not need the package."""
    name_pin(corpus)
    loads(monkeypatch)
    built(corpus, backend=None)
    monkeypatch.delitem(sys.modules, "model2vec", raising=False)
    monkeypatch.setitem(sys.modules, "model2vec", None)        # `import model2vec` fails


def test_a_static_model_index_is_served_through_the_shared_encoder_without_model2vec(
        corpus, monkeypatch):
    model2vec_artifact(corpus, monkeypatch)
    srv, url = _encoder(MODEL_ID)
    try:
        monkeypatch.setenv("CORPUS_SEMANTIC_ENCODER_URL", url)
        ix = search_mod.SemanticIndex(corpus.parent / "embeddings")
        assert ix.available(), ix.status()
        assert ix.status()["encoder_model"] == MODEL_ID
        assert ix.rank("statute", 5)
    finally:
        srv.shutdown()
        srv.server_close()


def test_an_encoder_serving_another_model_leaves_a_static_index_to_load_in_process_as_before(
        corpus, monkeypatch):
    model2vec_artifact(corpus, monkeypatch)
    fake_model2vec(monkeypatch, loaded := [])                  # the package is installed here
    srv, url = _encoder("org/bge-something-else")
    try:
        monkeypatch.setenv("CORPUS_SEMANTIC_ENCODER_URL", url)
        ix = search_mod.SemanticIndex(corpus.parent / "embeddings")
        assert ix.available(), ix.status()
        assert loaded == [MODEL_ID], "a corpus that sets the URL for another model is unchanged"
    finally:
        srv.shutdown()
        srv.server_close()


def test_an_encoder_that_names_no_model_is_not_taken_for_the_artifacts_model(
        corpus, monkeypatch):
    model2vec_artifact(corpus, monkeypatch)
    fake_model2vec(monkeypatch, loaded := [])
    srv, url = _encoder(None)
    try:
        monkeypatch.setenv("CORPUS_SEMANTIC_ENCODER_URL", url)
        ix = search_mod.SemanticIndex(corpus.parent / "embeddings")
        assert ix.available(), ix.status()
        assert loaded == [MODEL_ID], "an unnamed model is not 'exactly this model'"
    finally:
        srv.shutdown()
        srv.server_close()


def test_an_unreachable_encoder_leaves_a_static_index_to_load_in_process_as_before(
        corpus, monkeypatch):
    """A corpus that adopts the release and changes nothing behaves as after #258: a static
    index with the URL set loaded in-process then, and still does when the encoder is down."""
    model2vec_artifact(corpus, monkeypatch)
    fake_model2vec(monkeypatch, loaded := [])
    monkeypatch.setenv("CORPUS_SEMANTIC_ENCODER_URL", "http://127.0.0.1:9")
    ix = search_mod.SemanticIndex(corpus.parent / "embeddings")
    assert ix.available(), ix.status()
    assert loaded == [MODEL_ID]


def test_an_unreachable_encoder_and_no_model2vec_is_a_retried_outage(corpus, monkeypatch):
    """The lean serving image: nothing to fall back to, so it reports and retries."""
    model2vec_artifact(corpus, monkeypatch)
    monkeypatch.setitem(sys.modules, "model2vec", None)        # `import model2vec` fails
    monkeypatch.setenv("CORPUS_SEMANTIC_ENCODER_URL", "http://127.0.0.1:9")
    ix = search_mod.SemanticIndex(corpus.parent / "embeddings")
    assert not ix.available()
    assert ix.status()["retrying"] is True


def test_the_build_never_encodes_through_a_remote_encoder_for_the_static_backend(
        corpus, monkeypatch):
    """The URL is a serve-time setting; a build that inherited it must still load the model
    it was told to (and could not then pin a revision)."""
    fake_model2vec(monkeypatch, loaded := [])
    name_pin(corpus, revision=None)
    monkeypatch.setenv("CORPUS_SEMANTIC_ENCODER_URL", "http://127.0.0.1:9")
    built(corpus, backend=None)
    assert loaded == [MODEL_ID]


# ------------------------------- 6. an image's tree is dirty by missing tracked files (#256)
#
# Every real corpus image is built from a context whose .dockerignore drops thousands of
# TRACKED files (snapshots, .github), so `git status` there lists deletions and is never
# empty. The record must still apply, and must never be trusted wrongly.

NON_CONTENT = ["_meta/snapshots/s1.html", "_meta/snapshots/s2.html", ".github/ci.yml",
               "docs/_index.md", "docs/notes.json"]


def image_like(cfg, drop=tuple(NON_CONTENT)):
    """Track extra non-content files, commit, then delete `drop` from the work tree, as a
    docker context that excludes them does. The checkout keeps its .git."""
    root = root_of(cfg)
    for rel in NON_CONTENT:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"tracked {rel}\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "non-content files")
    for rel in drop:
        (root / rel).unlink()
    return root


def test_a_tree_dirty_only_by_missing_non_content_files_is_recorded_and_trusted(
        corpus, no_recompute):
    image_like(corpus)
    built(corpus)
    assert meta_of(corpus)["content_state"], "recorded although git status lists deletions"
    assert verdict(corpus) == {"state": "current", "determined": "recorded"}


def test_the_same_deletions_at_build_and_serve_are_trusted_through_a_copy(
        tmp_path, monkeypatch, no_recompute):
    """The final image stage is a second copy of the same context: a different directory,
    the same files missing."""
    import shutil
    corpus = make_corpus(tmp_path / "first-stage")
    image_like(corpus)
    built(corpus, out=str(tmp_path / "idx"))
    copy = tmp_path / "second-stage"
    shutil.copytree(root_of(corpus), copy)
    monkeypatch.setenv("CORPUS_EMBEDDINGS_DIR", str(tmp_path / "idx"))
    assert verdict(copy / "_meta" / "corpus.yml") == {
        "state": "current", "determined": "recorded"}


def test_a_content_file_modified_after_the_record_falls_back_and_says_stale(corpus):
    root = image_like(corpus)
    built(corpus)
    (root / "docs" / "b.md").write_text(DOC_B.replace("Second", "Changed"))
    got = verdict(corpus)
    assert got["state"] == "stale" and got["determined"] == "computed"


def test_a_content_file_deleted_after_the_record_falls_back_and_says_stale(corpus):
    root = image_like(corpus)
    built(corpus)
    (root / "docs" / "b.md").unlink()
    got = verdict(corpus)
    assert got["state"] == "stale" and got["determined"] == "computed"


def test_an_untracked_content_file_added_after_the_record_falls_back(corpus):
    root = image_like(corpus)
    built(corpus)
    (root / "docs" / "c.md").write_text(
        '---\nid: doc-c\ntitle: C\ndoc_type: statute\n---\n\n## Full text\n\nThird.\n')
    got = verdict(corpus)
    assert got["state"] == "stale" and got["determined"] == "computed"


def test_a_different_set_of_deleted_files_at_serve_falls_back_to_computing(corpus):
    root = image_like(corpus)
    built(corpus)
    (root / "_meta/snapshots/s1.html").write_text("restored\n")     # one fewer deletion
    got = verdict(corpus)
    assert got == {"state": "current", "determined": "computed"}
    (root / "_meta/snapshots/s1.html").unlink()
    (root / "README.md").write_text("untracked and not content\n")  # one more dirty entry
    assert verdict(corpus) == {"state": "current", "determined": "computed"}


def test_a_content_file_deleted_at_build_time_records_nothing(corpus):
    """A deleted content file is content that is not being served: not a non-content deletion."""
    root = image_like(corpus)
    (root / "docs" / "b.md").unlink()
    built(corpus)
    assert "content_state" not in meta_of(corpus)


def test_a_content_file_modified_at_build_time_records_nothing(corpus):
    root = image_like(corpus)
    (root / "docs" / "b.md").write_text(DOC_B.replace("Second", "Edited"))
    built(corpus)
    assert "content_state" not in meta_of(corpus)


def test_an_untracked_file_at_build_time_records_nothing(corpus):
    image_like(corpus)
    (root_of(corpus) / "stray.txt").write_text("not tracked\n")
    built(corpus)
    assert "content_state" not in meta_of(corpus)


def test_a_staged_deletion_at_build_time_records_nothing(corpus):
    """Only an unstaged deletion of a tracked file is the shape a docker context makes."""
    root = image_like(corpus, drop=())
    git(root, "rm", "-q", "_meta/snapshots/s1.html")
    built(corpus)
    assert "content_state" not in meta_of(corpus)


def test_a_deleted_corpus_config_at_build_time_records_nothing(corpus):
    """The config's headings decide what is hashed; a corpus that lost it is not vouched for."""
    cfg = config_mod.load(corpus)
    image_like(corpus)
    assert build_mod.content_record(cfg) is not None
    corpus.unlink()
    assert build_mod.content_record(cfg) is None


def test_a_git_that_cannot_be_run_records_nothing(corpus, monkeypatch):
    image_like(corpus)
    monkeypatch.setenv("PATH", "/nonexistent")
    assert build_mod.content_record(config_mod.load(corpus)) is None


def test_a_git_status_that_fails_on_a_dirty_tree_records_nothing(corpus):
    image_like(corpus)
    (root_of(corpus) / ".git" / "index").write_bytes(b"garbage")
    assert build_mod.content_record(config_mod.load(corpus)) is None


def test_a_limited_build_in_a_dirty_tree_records_nothing(corpus):
    image_like(corpus)
    built(corpus, limit=1)
    assert "content_state" not in meta_of(corpus)


def _corpus_in_subdirectory(tmp_path):
    """A corpus whose root is a subdirectory of its git repository: porcelain paths are
    relative to the repository root, not to the corpus root."""
    repo = tmp_path / "repo"
    cfg = make_corpus(repo / "corpus", repo=False)
    (repo / "corpus" / "_meta" / "snapshots").mkdir()
    (repo / "corpus" / "_meta" / "snapshots" / "s1.html").write_text("tracked\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "content")
    return repo, cfg


def test_a_corpus_in_a_repository_subdirectory_is_recorded_when_only_non_content_is_missing(
        tmp_path):
    repo, cfg = _corpus_in_subdirectory(tmp_path)
    (repo / "corpus" / "_meta" / "snapshots" / "s1.html").unlink()
    assert build_mod.content_record(config_mod.load(cfg)) is not None


def test_a_deleted_content_file_is_refused_when_the_corpus_is_in_a_repository_subdirectory(
        tmp_path):
    repo, cfg = _corpus_in_subdirectory(tmp_path)
    (repo / "corpus" / "_meta" / "snapshots" / "s1.html").unlink()
    (repo / "corpus" / "docs" / "b.md").unlink()
    assert build_mod.content_record(config_mod.load(cfg)) is None
