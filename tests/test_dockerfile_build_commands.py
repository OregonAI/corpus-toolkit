"""The release gate runs corpus-template's build-time commands (corpus-toolkit#100).

`release-gate.yml` checks the template out and runs `contract_smoke.py` against it — a
Python-level check that never executed the template's Dockerfile. That `RUN` is the one
artifact in the org describing how a corpus actually STARTS, and nothing ran it.

corpus-toolkit#75 deleted `CorpusFramework.ensure_index` after finding no caller in this
repo. The template's Dockerfile calls it. The gate went green, v1.25.0 and v1.26.0 shipped,
and every corpus image build failed until v1.26.1 — while a reconcile loop retried the
failing build every ten minutes and helped fill the deploy host's disk.

EXTRACT, DO NOT COPY. A hardcoded duplicate of that command in CI drifts from the Dockerfile
and then asserts nothing — the same species of bug this closes.

NARROW BEATS GENERAL, AND SILENCE IS THE ENEMY. This is not a Dockerfile parser. It
recognises the handful of step shapes the template actually uses and REFUSES anything else,
because a parser that silently matches nothing is exactly the green-that-asserts-nothing
being fixed here. A previous attempt at this issue ran two hours and produced nothing;
the recorded direction was to keep it narrow and make it report what it skipped.
"""
import importlib.util
import pathlib
import sys

import pytest

_GATE = pathlib.Path(__file__).resolve().parent.parent / ".github" / "scripts" / "contract_smoke.py"


def _gate_module():
    """Load the gate script by path — it lives in .github/scripts and is not importable."""
    spec = importlib.util.spec_from_file_location("contract_smoke", _GATE)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["contract_smoke"] = mod
    spec.loader.exec_module(mod)
    return mod


gate = _gate_module()


# The template's real Dockerfile shape, verbatim in structure: an apt-get chain with a
# cleanup, a pip install, and the three toolkit-facing steps chained with `&&`.
TEMPLATE_DOCKERFILE = """\
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git && \\
    rm -rf /var/lib/apt/lists/*
WORKDIR /repo
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN python3 -c "\\
from corpus_toolkit import config as config_mod; \\
from corpus_toolkit.mcp.framework import CorpusFramework; \\
CorpusFramework(config_mod.load('_meta/corpus.yml')).ensure_index()" \\
 && python3 -c "import corpus_toolkit.mcp.server" \\
 && corpus-mcp-serve --help >/dev/null
EXPOSE 8000
CMD ["corpus-mcp-serve"]
"""


def test_the_real_template_dockerfile_is_the_fixture(tmp_path):
    """BASELINE. If the template's Dockerfile stops looking like this fixture, every
    assertion below is testing a shape that no longer exists — which is the failure this
    whole issue is about, one level up."""
    # Resolved from the env var the gate job can set, then the two places a checkout
    # actually lands. The first version looked only in $HOME, which never exists on a
    # GitHub runner — so the alarm meant to fire when the template stops calling
    # `ensure_index` was DEAD in CI and green on the author's machine, which is how it got
    # written that way. The authoritative drift check is the gate step itself; this is the
    # fast one, and a fast check that cannot run is not a check.
    import os
    candidates = [os.environ.get("CORPUS_TEMPLATE"),
                  pathlib.Path(__file__).resolve().parent.parent.parent / "corpus-template",
                  pathlib.Path(__file__).resolve().parent.parent / "template",
                  pathlib.Path.home() / "corpus-template"]
    real = next((pathlib.Path(c) / "Dockerfile" for c in candidates
                 if c and (pathlib.Path(c) / "Dockerfile").is_file()), None)
    if real is None:
        pytest.skip("no corpus-template checkout found (set CORPUS_TEMPLATE to point at one)")

    run, skipped = gate.dockerfile_build_commands(real)

    assert any("ensure_index()" in c for c in run), (
        "the template no longer calls ensure_index at build time — if that is deliberate, "
        "this test and corpus-toolkit#100's premise both need revisiting")
    assert any("corpus_toolkit.mcp.server" in c for c in run)
    assert any(c.startswith("corpus-mcp-serve") for c in run)


def test_the_toolkit_facing_steps_are_extracted(tmp_path):
    d = tmp_path / "Dockerfile"
    d.write_text(TEMPLATE_DOCKERFILE)

    run, _skipped = gate.dockerfile_build_commands(d)

    assert len(run) == 3
    assert "ensure_index()" in run[0]
    assert run[1] == 'python3 -c "import corpus_toolkit.mcp.server"'
    assert run[2] == "corpus-mcp-serve --help >/dev/null"


def test_container_only_steps_are_skipped_and_reported(tmp_path):
    """Skipping silently is how a gate ends up asserting less than it appears to. The
    caller prints these, so an operator can see what the gate chose not to run."""
    d = tmp_path / "Dockerfile"
    d.write_text(TEMPLATE_DOCKERFILE)

    _run, skipped = gate.dockerfile_build_commands(d)

    assert any("apt-get update" in s for s in skipped)
    assert any("rm -rf /var/lib/apt/lists" in s for s in skipped)
    assert any("pip install" in s for s in skipped)


def test_an_unrecognised_step_fails_loudly(tmp_path):
    """THE POINT. A step this does not understand must stop the gate, not be dropped.

    If the template later chains something new into that RUN — a corpus-side build script,
    a new console script — the gate must say it does not know what to do rather than
    quietly skipping it and reporting success, which is precisely the class of green this
    issue exists to remove."""
    d = tmp_path / "Dockerfile"
    d.write_text(TEMPLATE_DOCKERFILE.replace(
        ' && corpus-mcp-serve --help >/dev/null',
        ' && ./scripts/build_graph.py --check'))

    with pytest.raises(Exception) as e:
        gate.dockerfile_build_commands(d)

    assert "build_graph" in str(e.value)


def test_a_dockerfile_with_no_toolkit_steps_fails_rather_than_passing_empty(tmp_path):
    """An extractor that finds nothing and reports success is the exact defect being fixed:
    the gate would go green having run no build command at all."""
    d = tmp_path / "Dockerfile"
    d.write_text("FROM python:3.12-slim\nWORKDIR /repo\nCOPY . .\nCMD [\"corpus-mcp-serve\"]\n")

    with pytest.raises(Exception) as e:
        gate.dockerfile_build_commands(d)

    assert "no toolkit" in str(e.value).lower() or "found no" in str(e.value).lower()


def test_line_continuations_join_the_way_a_shell_joins_them(tmp_path):
    """A MISPARSE IS THE TRAP THIS ISSUE WARNED ABOUT, and the first version hit it.

    A shell removes `\\<newline>` entirely — it does not insert a space and does not eat the
    whitespace around it. Replacing the continuation with a space instead put a leading
    space inside the `python3 -c` payload:

        python3 -c " from corpus_toolkit import ..."
                    ^ IndentationError

    The command then failed for a reason that had nothing to do with the toolkit, which
    would have read as "this release breaks the template" on every single run — a gate
    that cries wolf is worth as little as one that stays silent."""
    d = tmp_path / "Dockerfile"
    d.write_text(TEMPLATE_DOCKERFILE)

    run, _ = gate.dockerfile_build_commands(d)

    assert run[0].startswith('python3 -c "from corpus_toolkit'), run[0]
    assert '-c " ' not in run[0], "leading whitespace inside -c is an IndentationError"


def test_the_extracted_commands_actually_execute(tmp_path):
    """The end of the chain: extraction is only useful if what comes out RUNS.

    Asserted on the two steps that need no corpus on disk, so this stays a fast unit test;
    the `ensure_index()` step is covered end-to-end by the gate itself."""
    import subprocess
    d = tmp_path / "Dockerfile"
    d.write_text(TEMPLATE_DOCKERFILE)

    run, _ = gate.dockerfile_build_commands(d)
    for step in [c for c in run if "ensure_index" not in c]:
        proc = subprocess.run(step, shell=True, capture_output=True, text=True)
        assert proc.returncode == 0, f"{step!r} -> {proc.returncode}: {proc.stderr[:200]}"


# ---------- hardening found in review: silence is the enemy, three more ways in ----------

def test_a_step_that_swallows_its_own_failure_is_refused(tmp_path):
    """Recognition was PREFIX-only, so anything appended after a recognised prefix ran
    unexamined — including a tail that makes the step always succeed.

    Not hypothetical: `oregon-counties/Dockerfile` already ships
    `python3 -c "…" || echo "WARNING…"`, deliberately non-fatal there, and corpus
    Dockerfiles derive from this template. A gate that runs that shape prints
    `OK: 1 build command(s)` having asserted precisely nothing — the exact green
    corpus-toolkit#100 exists to remove, rebuilt inside its own fix."""
    d = tmp_path / "Dockerfile"
    d.write_text(TEMPLATE_DOCKERFILE.replace(
        ' && corpus-mcp-serve --help >/dev/null',
        ' || echo "WARNING: not warmed"'))

    with pytest.raises(Exception) as e:
        gate.dockerfile_build_commands(d)

    assert "||" in str(e.value) or "swallow" in str(e.value).lower()


@pytest.mark.parametrize("tail", ['; true', '& sleep 1', '# why: platform-deploy#2'])
def test_other_shell_tails_are_refused_too(tmp_path, tail):
    d = tmp_path / "Dockerfile"
    d.write_text(TEMPLATE_DOCKERFILE.replace(
        ' && corpus-mcp-serve --help >/dev/null', f' && corpus-mcp-serve --help {tail}'))

    with pytest.raises(Exception):
        gate.dockerfile_build_commands(d)


def test_a_comment_line_ending_in_a_backslash_does_not_eat_the_next_instruction(tmp_path):
    """Docker strips comments BEFORE processing continuations; joining first does not.

    These Dockerfiles carry long comment blocks directly above the toolkit `RUN` — including
    ones with embedded shell examples. A comment line ending in `\\` glued the `RUN` onto the
    comment and the whole instruction vanished, leaving `to_run` non-empty from the OTHER
    RUN so the emptiness guard never fired."""
    d = tmp_path / "Dockerfile"
    d.write_text(TEMPLATE_DOCKERFILE.replace(
        'RUN python3 -c "\\',
        '# see platform-deploy#2 — an image built green and crash-looped \\\nRUN python3 -c "\\'))

    run, _ = gate.dockerfile_build_commands(d)

    assert any("ensure_index()" in c for c in run), (
        "the toolkit RUN was swallowed by the comment above it")


def test_a_comment_inside_a_continued_run_does_not_truncate_the_chain(tmp_path):
    """Legal Docker, and it silently dropped every step after the comment."""
    d = tmp_path / "Dockerfile"
    d.write_text(TEMPLATE_DOCKERFILE.replace(
        ' && python3 -c "import corpus_toolkit.mcp.server" \\',
        '# why: the CMD runs `server`, so the build must import it \\\n'
        ' && python3 -c "import corpus_toolkit.mcp.server" \\'))

    run, _ = gate.dockerfile_build_commands(d)

    assert len(run) == 3, f"chain truncated at a comment: {run}"


def test_run_followed_by_a_tab_is_not_skipped_in_silence(tmp_path):
    """Docker accepts any whitespace after the instruction. Requiring a literal space made
    the gate blind to the step rather than refusing it — and a step this cannot SEE is worse
    than one it refuses, because nothing says so."""
    d = tmp_path / "Dockerfile"
    d.write_text('FROM python:3.12-slim\nRUN\tpython3 -c "import corpus_toolkit.mcp.server"\n')

    run, _ = gate.dockerfile_build_commands(d)

    assert run == ['python3 -c "import corpus_toolkit.mcp.server"']


# ---------------------------------------------------------------------------------------
# The template's image build now FETCHES a model and BUILDS an index (corpus-template#55,
# corpus-toolkit#256). The gate must run those lines for real: install what the build stage
# installs, give the absolute paths a writable home, and give a 129 MB download a real
# timeout. Nothing may be skipped without a name and a reason.

EMBEDDINGS_DOCKERFILE = """\
FROM python:3.12-slim AS embeddings
RUN apt-get update && apt-get install -y --no-install-recommends git && \\
    rm -rf /var/lib/apt/lists/*
WORKDIR /repo
COPY requirements.txt .
RUN pip install --no-cache-dir "$(sed -n 's/^\\(corpus-toolkit\\)\\[[^]]*\\] @/\\1[semantic-build] @/p' requirements.txt)"
COPY _meta/corpus.yml _meta/semantic-model.manifest.json _meta/
RUN corpus-fetch-semantic-model --dest /model
COPY . .
RUN corpus-build-semantic-index --config _meta/corpus.yml --model-path /model --out /embeddings

FROM python:3.12-slim
WORKDIR /repo
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
COPY --from=embeddings /embeddings /embeddings
RUN python3 -c "\\
import json; \\
from corpus_toolkit import config as config_mod, index; \\
n = json.load(open('/embeddings/meta.json'))['n_documents']; \\
assert n >= 0" \\
 && python3 -c "import corpus_toolkit.mcp.server" \\
 && corpus-mcp-serve --help >/dev/null
CMD ["corpus-mcp-serve"]
"""


def _embeddings_steps(tmp_path):
    d = tmp_path / "Dockerfile"
    d.write_text(EMBEDDINGS_DOCKERFILE)
    return gate.dockerfile_build_commands(d)


def test_the_fetch_and_build_steps_are_extracted_in_order(tmp_path):
    run, _ = _embeddings_steps(tmp_path)
    assert run[0] == "corpus-fetch-semantic-model --dest /model"
    assert run[1].startswith("corpus-build-semantic-index ") and "--out /embeddings" in run[1]


def test_absolute_output_paths_are_moved_under_a_scratch_root_everywhere(tmp_path):
    run, _ = _embeddings_steps(tmp_path)
    root = tmp_path / "image-root"

    moved, mapping = gate.move_absolute_paths_under(run, root)

    assert mapping == {"/model": str(root / "model"), "/embeddings": str(root / "embeddings")}
    assert moved[0] == f"corpus-fetch-semantic-model --dest {root}/model"
    assert f"--model-path {root}/model" in moved[1] and f"--out {root}/embeddings" in moved[1]
    payload = next(s for s in moved if "meta.json" in s)
    assert f"open('{root}/embeddings/meta.json')" in payload, \
        "the final stage's check reads the path the build stage wrote"
    joined = "\n".join(moved)
    assert " /model" not in joined and " /embeddings" not in joined and "'/embeddings" not in joined


def test_steps_with_no_absolute_output_path_are_left_alone(tmp_path):
    d = tmp_path / "Dockerfile"
    d.write_text(TEMPLATE_DOCKERFILE)
    run, _ = gate.dockerfile_build_commands(d)

    moved, mapping = gate.move_absolute_paths_under(run, tmp_path / "root")

    assert moved == run and mapping == {}


def test_a_path_that_only_looks_like_an_output_path_is_not_rewritten(tmp_path):
    steps = ["corpus-fetch-semantic-model --dest /model",
             "python3 -c \"import json; json.load(open('/embeddings-old/x')); print('a/model')\""]
    moved, _ = gate.move_absolute_paths_under(steps, tmp_path / "r")
    assert "/embeddings-old/x" in moved[1] and "a/model" in moved[1]


def test_the_download_step_gets_a_timeout_that_fits_129_mb_and_the_rest_keep_300():
    assert gate.step_timeout("corpus-fetch-semantic-model --dest /x") >= 900
    assert gate.step_timeout("corpus-build-semantic-index --out /x") == 300
    assert gate.step_timeout("corpus-mcp-serve --help >/dev/null") == 300


def _pyproject(tmp_path, extras):
    p = tmp_path / "pyproject.toml"
    body = "[project]\nname='x'\nversion='1'\n[project.optional-dependencies]\n"
    for k, v in extras.items():
        body += f"{k} = {v!r}\n".replace("'", '"')
    p.write_text(body)
    return p


def test_extras_the_build_stage_installs_are_found_in_the_skipped_pip_step(tmp_path):
    _, skipped = _embeddings_steps(tmp_path)
    assert gate.extras_named_by_pip_steps(skipped) == ["semantic-build"]


def test_a_build_stage_extra_whose_package_is_missing_fails_the_gate_by_name(
        tmp_path, monkeypatch):
    import importlib.metadata as md
    pp = _pyproject(tmp_path, {"semantic-build": ["numpy", "model2vec==0.8.2"]})
    real = md.version

    def version(name):
        if name == "model2vec":
            raise md.PackageNotFoundError(name)
        return real(name)

    monkeypatch.setattr(md, "version", version)
    with pytest.raises(gate.GateFailure, match=r"model2vec.*semantic-build|semantic-build.*model2vec"):
        gate.check_build_stage_extras(["semantic-build"], pp)


def test_a_build_stage_extra_installed_at_another_version_fails_the_gate(tmp_path, monkeypatch):
    import importlib.metadata as md
    pp = _pyproject(tmp_path, {"semantic-build": ["numpy", "model2vec==0.8.2"]})
    real = md.version
    monkeypatch.setattr(md, "version", lambda n: "0.1.0" if n == "model2vec" else real(n))
    with pytest.raises(gate.GateFailure, match="0.8.2"):
        gate.check_build_stage_extras(["semantic-build"], pp)


def test_a_build_stage_extra_the_toolkit_does_not_declare_fails_the_gate(tmp_path):
    pp = _pyproject(tmp_path, {"semantic": ["numpy"]})
    with pytest.raises(gate.GateFailure, match="semantic-build"):
        gate.check_build_stage_extras(["semantic-build"], pp)


def test_no_extra_named_checks_nothing_and_says_so(tmp_path):
    pp = _pyproject(tmp_path, {"semantic": ["numpy"]})
    assert gate.check_build_stage_extras([], pp) == []


def test_the_extras_check_works_on_a_python_without_tomllib(tmp_path, monkeypatch):
    """3.10 is in the test matrix and has no `tomllib`; the gate carries `tomli` for it. The
    first version of this check imported `tomllib` directly and failed every 3.10 leg."""
    try:
        import tomllib as real          # 3.11+: borrow the parser, then hide the module
    except ModuleNotFoundError:         # 3.10: the situation itself; tomli is in the test extra
        import tomli as real
    fake = type(sys)("tomli")
    fake.loads = real.loads
    monkeypatch.setitem(sys.modules, "tomllib", None)      # `import tomllib` now raises ImportError
    monkeypatch.setitem(sys.modules, "tomli", fake)
    pp = _pyproject(tmp_path, {"semantic": ["numpy"]})
    assert gate.check_build_stage_extras([], pp) == []
    with pytest.raises(gate.GateFailure, match="semantic-build"):
        gate.check_build_stage_extras(["semantic-build"], pp)


def test_the_release_gate_installs_the_extra_the_build_stage_uses():
    import yaml
    wf = yaml.safe_load((_GATE.parent.parent / "workflows" / "release-gate.yml").read_text())
    steps = wf["jobs"]["corpus-end-to-end"]["steps"]
    install = next(s for s in steps if "pip install" in str(s.get("run", "")))
    assert "semantic-build" in install["run"]
    assert wf["jobs"]["corpus-end-to-end"]["timeout-minutes"] >= 25, \
        "a 900 s download must fit inside the job"


def test_a_wrapped_fetch_step_still_gets_the_download_timeout():
    assert gate.step_timeout("cd x && corpus-fetch-semantic-model --dest /m") >= 900


def _run_template_build_commands(tmp_path, monkeypatch, dockerfile):
    """Drive `check_template_build_commands` on a scratch Dockerfile with every subprocess
    mocked; returns (commands run with their timeouts, extras checked, messages printed)."""
    import types
    dest = tmp_path / "corpus"
    dest.mkdir()
    (dest / "Dockerfile").write_text(dockerfile)
    calls, said, checked = [], [], []

    def fake_run(cmd, **kw):
        if "import corpus_toolkit,sys" in cmd:
            return types.SimpleNamespace(returncode=0, stdout=__import__(
                "corpus_toolkit").__file__ + "\n", stderr="")
        calls.append((cmd, kw.get("timeout")))
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    monkeypatch.setattr(gate, "say", said.append)
    monkeypatch.setattr(gate, "check_build_stage_extras",
                        lambda extras, pp: checked.append(list(extras)) or ["pkg==1"])
    gate.check_template_build_commands(dest, tmp_path / "template")
    return calls, checked, said


def test_the_gate_moves_paths_extends_the_fetch_timeout_and_checks_the_extras(
        tmp_path, monkeypatch):
    calls, checked, said = _run_template_build_commands(
        tmp_path, monkeypatch, EMBEDDINGS_DOCKERFILE)
    root = str(tmp_path / "image-root")
    assert checked == [["semantic-build"]], "the extras the pip step names are verified"
    fetch = next(c for c in calls if "corpus-fetch-semantic-model" in c[0])
    assert fetch[1] == 900 and f"--dest {root}/model" in fetch[0]
    build = next(c for c in calls if "corpus-build-semantic-index" in c[0])
    assert build[1] == 300 and f"--out {root}/embeddings" in build[0]
    assert not any(" /model" in c[0] or " /embeddings" in c[0] for c in calls)
    assert any("skipped" in m for m in said), "skipped steps are named with a reason"


def test_an_undeclared_extra_in_the_templates_pip_step_fails_the_gate(tmp_path, monkeypatch):
    import types
    dest = tmp_path / "corpus"
    dest.mkdir()
    (dest / "Dockerfile").write_text(
        EMBEDDINGS_DOCKERFILE.replace("semantic-build", "no-such-extra"))

    def fake_run(cmd, **kw):
        if "import corpus_toolkit,sys" in cmd:
            return types.SimpleNamespace(returncode=0, stdout=__import__(
                "corpus_toolkit").__file__ + "\n", stderr="")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    monkeypatch.setattr(gate, "say", lambda m: None)
    with pytest.raises(gate.GateFailure, match="no-such-extra"):
        gate.check_template_build_commands(dest, tmp_path / "template")
