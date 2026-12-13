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
