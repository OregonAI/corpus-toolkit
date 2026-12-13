"""The Dockerfile recipe in docs/semantic.md is tested, not trusted (corpus-toolkit#256).

A recipe in prose rots the day a flag is renamed. This reads the fenced `dockerfile` block of
the section "Building the index in the image build", checks every line that names one of our
console scripts against that script's own parser, checks the stage layout (what reaches the
final image and what must not), and then RUNS the recipe's two commands, in order, against a
stub hub: fetch the pinned model, build the index from it into the directory the recipe names,
and have the server judge it from the record.
"""
import json
import re
import shlex
import shutil
import sys
import types
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")

from corpus_toolkit import config as config_mod  # noqa: E402
from corpus_toolkit.semantic import build as build_mod  # noqa: E402
from corpus_toolkit.semantic import fetch_model  # noqa: E402
from corpus_toolkit.semantic import search as search_mod  # noqa: E402

from test_semantic_fetch_model import MODEL, SHA, Hub  # noqa: E402
from test_semantic_image_build import CORPUS_YML, make_corpus  # noqa: E402

DOC = Path(__file__).resolve().parent.parent / "docs" / "semantic.md"


def recipe_text() -> str:
    text = DOC.read_text(encoding="utf-8")
    section = text.split("## Building the index in the image build", 1)
    assert len(section) == 2, "docs/semantic.md has no 'Building the index in the image build'"
    blocks = re.findall(r"```dockerfile\n(.*?)```", section[1].split("\n## ", 1)[0], re.S)
    assert len(blocks) == 1, "the section holds exactly one fenced dockerfile block"
    return blocks[0]


def logical_lines(dockerfile: str):
    """Dockerfile instructions with `\\` continuations joined and comments dropped."""
    out, cur = [], ""
    for raw in dockerfile.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        cur += line[:-1].rstrip() + " " if line.endswith("\\") else line
        if not line.endswith("\\"):
            out.append(cur.strip())
            cur = ""
    return out


def stages(dockerfile: str):
    st = []
    for line in logical_lines(dockerfile):
        if line.upper().startswith("FROM "):
            st.append({"from": line, "lines": []})
        else:
            st[-1]["lines"].append(line)
    return st


def commands(stage, script):
    """argv (after the script name) of every `script ...` in the stage's RUN lines."""
    found = []
    for line in stage["lines"]:
        if not line.upper().startswith("RUN "):
            continue
        for part in re.split(r"&&|;", line[4:]):
            argv = shlex.split(part)
            if argv and argv[0] == script:
                found.append(argv[1:])
    return found


def test_the_recipe_has_a_build_stage_and_a_final_stage():
    st = stages(recipe_text())
    assert len(st) == 2 and " AS embeddings" in st[0]["from"]


def test_every_command_of_ours_in_the_recipe_is_accepted_by_its_own_parser():
    build_stage = stages(recipe_text())[0]
    fetch = commands(build_stage, "corpus-fetch-semantic-model")
    build = commands(build_stage, "corpus-build-semantic-index")
    assert len(fetch) == 1 and len(build) == 1
    fetch_model.build_arg_parser().parse_args(fetch[0])
    build_mod.build_arg_parser().parse_args(build[0])


def test_the_build_loads_the_model_from_where_the_fetch_put_it_and_writes_where_the_image_reads():
    st = stages(recipe_text())
    fetch = fetch_model.build_arg_parser().parse_args(
        commands(st[0], "corpus-fetch-semantic-model")[0])
    build = build_mod.build_arg_parser().parse_args(
        commands(st[0], "corpus-build-semantic-index")[0])
    assert build.model_path == fetch.dest
    env = " ".join(line for line in st[1]["lines"] if line.upper().startswith("ENV "))
    assert f"CORPUS_EMBEDDINGS_DIR={build.out}" in env
    assert f"CORPUS_SEMANTIC_DIR={build.out}" in env, "older readers know only that name"
    assert any(line.startswith("COPY --from=embeddings ") and line.split()[2] == build.out
               for line in st[1]["lines"])


def test_the_model_is_fetched_before_the_whole_tree_is_copied():
    """A layer that follows `COPY . .` re-runs on every content change: the ~131 MB fetch must
    sit before it, fed only the two files it reads."""
    lines = stages(recipe_text())[0]["lines"]
    fetch_at = next(i for i, l in enumerate(lines)
                    if l.startswith("RUN ") and "corpus-fetch-semantic-model" in l)
    all_at = next(i for i, l in enumerate(lines) if l.split()[:3] == ["COPY", ".", "."])
    assert fetch_at < all_at
    before = "\n".join(l for l in lines[:fetch_at] if l.startswith("COPY "))
    assert "corpus.yml" in before and "semantic-model.manifest.json" in before


def test_the_build_stage_installs_the_extra_the_toolkit_declares():
    build_stage = stages(recipe_text())[0]
    extras = set()
    for line in build_stage["lines"]:
        extras |= {e.strip() for m in re.findall(r"corpus-toolkit\[([^\]]*)\]", line)
                   for e in m.split(",")}
    try:
        import tomllib
    except ModuleNotFoundError:
        import tomli as tomllib
    declared = tomllib.loads((DOC.parent.parent / "pyproject.toml").read_text()
                             )["project"]["optional-dependencies"]
    assert "semantic-build" in extras and extras <= set(declared)


def test_nothing_of_the_build_reaches_the_final_image():
    final = stages(recipe_text())[1]
    text = "\n".join(final["lines"])
    assert "model2vec" not in text and "semantic-build" not in text
    for line in final["lines"]:
        if line.startswith("COPY --from="):
            assert line.split()[1] == "--from=embeddings" and line.split()[2] == "/embeddings", \
                "the only thing taken from the build stage is the index"
    assert "/model" not in text.replace("/model.", "")


def test_the_recipe_says_in_words_what_must_not_be_copied():
    section = DOC.read_text(encoding="utf-8").split(
        "## Building the index in the image build", 1)[1].split("\n## ", 1)[0]
    after = section.split("What must not reach the final image", 1)
    assert len(after) == 2
    for named in ("/model", "model2vec", "requirements"):
        assert named in after[1], f"{named} is not named as something to keep out"


def test_running_the_recipes_two_commands_builds_an_index_the_server_vouches_for_by_record(
        tmp_path, monkeypatch):
    for v in ("CORPUS_SEMANTIC_DIR", "CORPUS_EMBEDDINGS_DIR", "CORPUS_SEMANTIC_ENCODER_URL",
              "CORPUS_SEMANTIC_MODEL_PATH"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(fetch_model, "MIN_INTERVAL", 0.0)
    hub = Hub()
    try:
        # A corpus that has adopted the release: it names the model and its commit, and keeps
        # the manifest the first-time step wrote.
        cfg = make_corpus(tmp_path / "corpus")
        cfg.write_text(CORPUS_YML.format(extra=(
            f'  semantic_backend: "model2vec"\n  semantic_model: "{MODEL}"\n'
            f'  semantic_model_revision: "{SHA}"\n')))
        manifest = cfg.parent / fetch_model.DEFAULT_MANIFEST_NAME
        assert fetch_model.main(["--config", str(cfg), "--endpoint", hub.url,
                                 "--dest", str(tmp_path / "first"), "--write-manifest"]) == 0
        assert manifest.is_file()
        shutil.rmtree(tmp_path / "first")
        from test_semantic_image_build import git
        git(cfg.parent.parent, "add", "-A")
        git(cfg.parent.parent, "commit", "-q", "-m", "adopt")

        loaded = []

        class StaticModel:
            @classmethod
            def from_pretrained(cls, ref, *a, **k):
                loaded.append(ref)
                return cls()

            def encode(self, texts):
                return np.ones((len(texts), 8), dtype=np.float32)

        fake = types.ModuleType("model2vec")
        fake.StaticModel = StaticModel
        monkeypatch.setitem(sys.modules, "model2vec", fake)

        build_stage = stages(recipe_text())[0]
        fetch_argv = commands(build_stage, "corpus-fetch-semantic-model")[0]
        build_argv = commands(build_stage, "corpus-build-semantic-index")[0]
        model_dir, out = tmp_path / "model", tmp_path / "embeddings"

        def swap(argv, **flags):
            argv = list(argv)
            for flag, value in flags.items():
                argv[argv.index(flag) + 1] = str(value)
            return argv

        monkeypatch.chdir(cfg.parent.parent)
        assert fetch_model.main(swap(fetch_argv, **{"--dest": model_dir}) +
                                ["--endpoint", hub.url]) == 0
        monkeypatch.setattr(sys, "argv", ["corpus-build-semantic-index"] + swap(
            build_argv, **{"--model-path": model_dir, "--out": out}))
        assert build_mod.main() == 0
        assert loaded == [str(model_dir)], "the model came from the fetched directory"
        meta = json.loads((out / "meta.json").read_text())
        assert meta["model"] == MODEL and meta["model_revision"] == SHA
        assert meta["content_state"], "the build stage recorded the content it hashed"

        monkeypatch.setenv("CORPUS_EMBEDDINGS_DIR", str(out))
        monkeypatch.setitem(sys.modules, "model2vec", None)
        monkeypatch.setattr(build_mod, "content_fingerprint",
                            lambda c: (_ for _ in ()).throw(AssertionError("recomputed")))
        ix = search_mod.make(config_mod.load(cfg))
        assert ix.wait_for_freshness(30)
        assert ix.status()["index"] == {"state": "current", "determined": "recorded"}
        assert build_mod.check(str(cfg), str(out)) == 0
    finally:
        hub.close()
