"""`CORPUS_EMBEDDINGS_DIR`: keep the embeddings artifact outside the repo tree
(corpus-toolkit#227).

The FTS cache key is `HEAD` + a hash of `git status --porcelain`. Deployments mounted the
artifact read-only over `<repo>/_meta/embeddings`, which HIDES the files a corpus tracks
there (`projection.2d.json`). So the serving container's `git status` never matched the
one the image was built with, and the baked `fts.db` was thrown away and rebuilt on every
fresh start — ~13 minutes on the largest corpus, with the instance not Ready throughout.

The fix is a path, not a new cache key: one variable both halves read, so the artifact can
be mounted somewhere that is not inside the working tree. These tests pin the mechanism
end to end against a real git repo — the "done when" of the issue is that the baked index
is reused, so that is what is measured (fts.db's mtime is unchanged), not merely that a
path resolves.
"""
import json
import subprocess
import textwrap
from pathlib import Path

import pytest

from corpus_toolkit import repo
from corpus_toolkit.config import load as load_config
from corpus_toolkit.mcp.framework import CorpusFramework
from corpus_toolkit.semantic import build as build_mod
from corpus_toolkit.semantic import search as search_mod

np = pytest.importorskip("numpy")

ENV = "CORPUS_EMBEDDINGS_DIR"
LEGACY = "CORPUS_SEMANTIC_DIR"

DOC = """---
schema_version: 1
id: {id}
title: "{title}"
doc_type: statute
citation: "{id}"
authority_level: statute
issuing_body: "Test Body"
agency: statewide
source_url: "https://example.invalid/{id}"
source_format: html
retrieved: "2026-07-26"
source_sha256: "{sha}"
status: current
content_mode: verbatim
last_verified: "2026-07-26"
verified_by: "@test"
tags: ["ors"]
---

## At a glance

{glance}

## Full text

{body}
"""

DOCS = [
    dict(id="ors-1.010", title="Definitions for water rights", sha="a" * 64,
         glance="Defines terms used for water appropriation.",
         body="A person may not appropriate water without a permit issued by the department."),
    dict(id="ors-2.020", title="Permit application fees", sha="b" * 64,
         glance="Sets the fee schedule.",
         body="The fee for a permit application is $250 payable at the time of filing."),
]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.delenv(LEGACY, raising=False)
    monkeypatch.setattr(search_mod, "_WARNED", set())


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def corpus(tmp_path: Path) -> Path:
    """A corpus laid out like the ones that hit this: semantic search enabled, the built
    artifact gitignored, and a TRACKED file living beside it in `_meta/embeddings/`."""
    root = tmp_path / "repo"
    (root / "statutes").mkdir(parents=True)
    (root / "_meta" / "embeddings").mkdir(parents=True)
    for d in DOCS:
        (root / "statutes" / f"{d['id']}.md").write_text(DOC.format(**d))
    (root / "_meta" / "corpus.yml").write_text(textwrap.dedent("""
        corpus:
          id: test-corpus
          name: Test Corpus
          jurisdiction: oregon
          archetype: document
        content_roots:
          - path: statutes
            doc_type: statute
        graph_path: _meta/graph.json
        plugins:
          semantic_search_module: "corpus_toolkit.semantic.search"
    """).strip() + "\n")
    (root / "_meta" / "graph.json").write_text(json.dumps({"nodes": [], "edges": []}))
    (root / "_meta" / "embeddings" / "projection.2d.json").write_text(
        json.dumps({"points": [[0.0, 0.0], [1.0, 1.0]]}))
    (root / ".gitignore").write_text(
        "_meta/.cache/\n"
        "_meta/embeddings/vectors.i8.npy\n"
        "_meta/embeddings/chunks.jsonl\n"
        "_meta/embeddings/meta.json\n")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "corpus")
    return root


def _cfg_path(root: Path) -> str:
    return str(root / "_meta" / "corpus.yml")


def _framework(root: Path) -> CorpusFramework:
    return CorpusFramework(load_config(_cfg_path(root)))


def _bake(root: Path):
    """What the image build does: build the FTS index, return (state, fts.db mtime_ns)."""
    f = _framework(root)
    f.backend.ensure_index().close()
    db = f.backend._db_path
    assert db.exists()
    return repo.repo_state(root, ttl_seconds=0), db.stat().st_mtime_ns


# ------------------------------------------------------------------------- the reader

def test_the_new_variable_wins_over_the_config(monkeypatch):
    monkeypatch.setenv(ENV, "/embeddings")

    class Cfg:
        root = Path("/srv/oregon-audits")

    assert search_mod.artifact_dir(Cfg()) == Path("/embeddings")


def test_the_new_variable_wins_over_the_old_one(monkeypatch, capsys):
    """Both set and disagreeing is an operator mistake; the newer, two-sided name wins and
    the disagreement is said out loud rather than resolved silently."""
    monkeypatch.setenv(ENV, "/embeddings")
    monkeypatch.setenv(LEGACY, "/mnt/vectors")

    assert search_mod.artifact_dir() == Path("/embeddings")
    assert "disagree" in capsys.readouterr().err


def test_both_set_to_the_same_absolute_path_is_silent(monkeypatch, capsys, tmp_path):
    """The rollback-safe transition form: both names, one absolute path. An older toolkit
    reads the old name and finds the same artifact, so there is nothing to warn about."""
    monkeypatch.setenv(ENV, str(tmp_path / "embeddings"))
    monkeypatch.setenv(LEGACY, str(tmp_path / "embeddings"))

    class Cfg:
        root = tmp_path / "repo"

    assert search_mod.artifact_dir(Cfg()) == tmp_path / "embeddings"
    assert capsys.readouterr().err == ""


def test_equal_relative_values_that_name_two_places_are_reported(monkeypatch, capsys,
                                                                  tmp_path):
    """Equal STRINGS are not equal paths: the new name is root-relative and the old one
    cwd-relative. The warning names both resolved directories, so the operator can see why
    they disagree, and it is printed once, not on every call."""
    root, cwd = tmp_path / "repo", tmp_path / "elsewhere"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv(ENV, "vectors")
    monkeypatch.setenv(LEGACY, "vectors")

    class Cfg:
        pass
    Cfg.root = root

    assert search_mod.artifact_dir(Cfg()) == root / "vectors"
    err = capsys.readouterr().err
    assert str(root / "vectors") in err and str(cwd / "vectors") in err
    assert "Unset" not in err

    search_mod.artifact_dir(Cfg())
    assert capsys.readouterr().err == "", "the same disagreement was reported twice"


def test_different_strings_naming_one_place_are_not_reported(monkeypatch, capsys,
                                                             tmp_path):
    root = tmp_path / "repo"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(ENV, "vectors")              # root-relative: repo/vectors
    monkeypatch.setenv(LEGACY, "repo/vectors")      # cwd-relative: the same directory

    class Cfg:
        pass
    Cfg.root = root

    assert search_mod.artifact_dir(Cfg()) == root / "vectors"
    assert capsys.readouterr().err == ""


def test_without_a_config_a_relative_new_variable_is_cwd_relative(monkeypatch, tmp_path):
    """The module-level shims have no corpus root, so the only base they have is the cwd.
    Pinned so the docs can say so rather than claim root-relative everywhere."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(ENV, "vectors")

    assert Path(search_mod.artifact_dir()).resolve() == (tmp_path / "vectors").resolve()


def test_the_old_variable_alone_still_works_unchanged(monkeypatch):
    """Backward compatibility: a deployment setting only CORPUS_SEMANTIC_DIR must not move,
    including a relative value, which it has always taken as given."""
    monkeypatch.setenv(LEGACY, "rel/vectors")

    class Cfg:
        root = Path("/srv/oregon-audits")

    assert search_mod.artifact_dir(Cfg()) == Path("rel/vectors")


def test_a_relative_new_variable_resolves_against_the_corpus_root(monkeypatch):
    """The builder resolves it against the root (as it resolves `--out`), so the reader
    must too, or one setting would name two places."""
    monkeypatch.setenv(ENV, "vectors")

    class Cfg:
        root = Path("/srv/oregon-audits")

    assert search_mod.artifact_dir(Cfg()) == Path("/srv/oregon-audits/vectors")


def test_with_nothing_set_the_default_is_unchanged():
    class Cfg:
        root = Path("/srv/oregon-audits")

    assert search_mod.artifact_dir(Cfg()) == Path("/srv/oregon-audits/_meta/embeddings")
    assert search_mod.artifact_dir() == Path.cwd() / "_meta" / "embeddings"


# ------------------------------------------------------------------------ the builder

def test_the_builder_ignores_the_new_serve_time_variable(corpus, tmp_path, monkeypatch,
                                                       capsys):
    """CORPUS_EMBEDDINGS_DIR is set for SERVING, typically in the image or a shared pod env.
    A build job or `--check` that inherits it must not write to or check the serving mount
    (read-only or ephemeral) while the publish step reads `_meta/embeddings`. It keeps the
    default, and says that the variable points elsewhere."""
    ext = tmp_path / "mnt" / "embeddings"
    monkeypatch.setenv(ENV, str(ext))

    assert build_mod.build(_cfg_path(corpus), backend="hashing", dim=64) == 0

    assert (corpus / "_meta" / "embeddings" / "meta.json").is_file()
    assert not ext.exists()
    assert "not used by the builder" in capsys.readouterr().err
    assert build_mod.check(_cfg_path(corpus)) == 0
    assert "embeddings current" in capsys.readouterr().out


def test_out_is_how_a_build_goes_elsewhere(corpus, tmp_path, monkeypatch):
    monkeypatch.setenv(ENV, str(tmp_path / "ignored"))

    assert build_mod.build(_cfg_path(corpus), backend="hashing", dim=64,
                           out=str(tmp_path / "explicit")) == 0

    assert (tmp_path / "explicit" / "meta.json").is_file()
    assert not (tmp_path / "ignored").exists()


def test_the_builder_ignores_the_old_serve_time_variable(corpus, tmp_path, monkeypatch):
    """CORPUS_SEMANTIC_DIR was only ever read at serve time. A build in an environment that
    happens to carry it must keep writing to the default, as it always has."""
    monkeypatch.setenv(LEGACY, str(tmp_path / "serve-only"))

    assert build_mod.build(_cfg_path(corpus), backend="hashing", dim=64) == 0

    assert (corpus / "_meta" / "embeddings" / "meta.json").is_file()
    assert not (tmp_path / "serve-only").exists()


# ------------------------------------------------------------- the issue, end to end

def test_mounting_over_the_tracked_path_is_what_invalidated_the_baked_index(corpus, tmp_path):
    """The failure this issue is about, reproduced so the fix below is measured against it.
    A read-only mount over `_meta/embeddings` hides `projection.2d.json`; git reports it
    deleted, and the baked index no longer matches."""
    build_state, _ = _bake(corpus)

    hidden = tmp_path / "hidden"
    (corpus / "_meta" / "embeddings").rename(hidden)    # what the mount does to git's view
    (corpus / "_meta" / "embeddings").mkdir()
    try:
        assert repo.repo_state(corpus, ttl_seconds=0) != build_state
        current, reason = _framework(corpus).backend.index_status(
            repo.repo_state(corpus, ttl_seconds=0))
        assert not current, reason
    finally:
        (corpus / "_meta" / "embeddings").rmdir()
        hidden.rename(corpus / "_meta" / "embeddings")


def test_embeddings_outside_the_tree_reuse_the_baked_index(corpus, tmp_path, monkeypatch):
    """The issue's "done when", in two parts that prove different things.

    1. Cache reuse. With the artifact outside the tree, `git status` at runtime equals
       build time and the server serves from the baked fts.db (mtime unchanged). This part
       is a property of WHERE the artifact lives, not of toolkit code: it passes on the
       pre-fix toolkit too, as long as nothing is mounted over `_meta/embeddings`. It is
       measured here against `test_mounting_over_the_tracked_path_...`, which shows the
       old mount location breaking it.
    2. What the fix adds. Mounting outside the tree used to cost semantic search, because
       the reader looked only in `_meta/embeddings` (or CORPUS_SEMANTIC_DIR). Without the
       variable the same tree serves no semantic search; with it the reader loads the
       out-of-tree artifact. That contrast fails on the pre-fix code."""
    build_state, baked_mtime = _bake(corpus)

    ext = tmp_path / "mnt" / "embeddings"                # the out-of-tree mount
    assert build_mod.build(_cfg_path(corpus), backend="hashing", dim=64,
                           out=str(ext)) == 0
    monkeypatch.setenv(ENV, str(ext))

    # The runtime container: same tree, artifact mounted elsewhere.
    assert repo.repo_state(corpus, ttl_seconds=0) == build_state
    assert (corpus / "_meta" / "embeddings" / "projection.2d.json").is_file()

    f = _framework(corpus)
    current, reason = f.backend.index_status()
    assert current, reason

    f.backend.ensure_index().close()
    hits = f.search_corpus("permit")
    assert {h["id"] for h in hits} >= {"ors-1.010", "ors-2.020"}
    assert f.backend._db_path.stat().st_mtime_ns == baked_mtime, (
        "the baked fts.db was rebuilt even though the working tree is unchanged")

    sem = f._semantic
    assert sem._dir == ext
    assert sem.available(), "semantic search did not load the artifact from the mount"

    # The contrast: the in-tree directory holds only the tracked file, so without the
    # variable there is nothing to load. This is what the out-of-tree mount cost before.
    assert sorted(p.name for p in (corpus / "_meta" / "embeddings").iterdir()) == [
        "projection.2d.json"]
    monkeypatch.delenv(ENV)
    assert not _framework(corpus)._semantic.available()
