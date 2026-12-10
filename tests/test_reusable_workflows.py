"""The two-track pin shape, held in the workflow files themselves (ADR-0014).

These parse the YAML the corpora and the release process actually run. They exist because
the shape has drifted silently before: `toolkit-ref` was required and every corpus copied
the `uses:` tag into it; the release gate ran on every `v*` tag, which would have included
the floating `v1` the gate itself moves — and deleted it.
"""
import pathlib
import re

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
WF = ROOT / ".github" / "workflows"


def _is_reusable_with_toolkit_ref(path):
    on = yaml.safe_load(path.read_text())
    on = on.get(True, on.get("on")) or {}
    call = on.get("workflow_call") if isinstance(on, dict) else None
    return bool(call) and "toolkit-ref" in (call.get("inputs") or {})


# Discovered, not listed. The hand-written list this replaced named four workflows and
# missed publish-index, which kept `required: true` through ADR-0014 and failed every
# caller at startup on the `@v1` float (corpus-template, 2026-09-03 onward).
REUSABLE = sorted(p.stem for p in WF.glob("*.yml") if _is_reusable_with_toolkit_ref(p))


def _load(name):
    d = yaml.safe_load((WF / f"{name}.yml").read_text())
    # PyYAML reads the bare key `on:` as boolean True.
    d["on"] = d.pop(True) if True in d else d.get("on")
    return d


def _steps(d):
    for job in d["jobs"].values():
        for step in job.get("steps", []):
            yield step


def test_discovery_finds_every_reusable_workflow_with_the_input():
    assert {"validate-frontmatter", "verify-provenance", "check-links",
            "detect-upstream-changes", "publish-index"} <= set(REUSABLE)


def test_toolkit_ref_is_optional_in_every_reusable_workflow():
    for name in REUSABLE:
        inp = _load(name)["on"]["workflow_call"]["inputs"]["toolkit-ref"]
        assert inp.get("required") is False, f"{name}: toolkit-ref must not be required"
        assert inp.get("default", "") == "", f"{name}: the default is the workflow's own commit, not a tag"


def test_the_toolkit_checkout_falls_back_to_the_workflows_own_commit():
    for name in REUSABLE:
        checkouts = [s for s in _steps(_load(name))
                     if str(s.get("uses", "")).startswith("actions/checkout")
                     and (s.get("with") or {}).get("repository") == "OregonAI/corpus-toolkit"]
        assert len(checkouts) == 1, f"{name}: expected exactly one toolkit checkout"
        ref = checkouts[0]["with"]["ref"]
        assert "github.job_workflow_sha" in ref and "inputs.toolkit-ref" in ref, \
            f"{name}: ref must be `inputs.toolkit-ref || github.job_workflow_sha`, got {ref!r}"


def _github_glob_to_regex(pattern: str) -> re.Pattern:
    """The subset of GitHub's filter-pattern syntax these workflows use."""
    out = ""
    for ch in pattern:
        out += {"*": ".*", "?": ".", ".": r"\."}.get(ch, ch)
    return re.compile("^" + out + "$")


def test_release_gate_ignores_the_floating_major_tag():
    tags = _load("release-gate")["on"]["push"]["tags"]
    regexes = [_github_glob_to_regex(t) for t in tags]
    assert any(r.match("v1.33.0") for r in regexes), "a release tag must trigger the gate"
    assert not any(r.match("v1") for r in regexes), \
        "the floating `v1` the gate moves must not re-trigger it (version-matches-tag would delete it)"
    assert not any(r.match("v2") for r in regexes)


def test_release_gate_has_the_canary_and_advances_the_major_tag_only_after_it():
    jobs = _load("release-gate")["jobs"]
    assert "plan" in jobs and "canary" in jobs and "advance-major-tag" in jobs
    assert "fromJSON(needs.plan.outputs.canary)" in str(jobs["canary"]["strategy"]["matrix"]["repo"])
    assert set(jobs["advance-major-tag"]["needs"]) >= {"corpus-end-to-end", "version-matches-tag", "canary"}
    assert "needs.canary.result == 'success'" in jobs["advance-major-tag"]["if"]
    assert "canary" in jobs["unpublish-a-failed-tag"]["needs"], "a red canary unpublishes the tag"
    unpub_if = jobs["unpublish-a-failed-tag"]["if"]
    assert "cancelled" in unpub_if and "failure" in unpub_if, \
        "a canary leg killed by its own timeout is `cancelled`, not `failure`, and must still unpublish"
    assert jobs["canary"]["timeout-minutes"] >= 60, \
        "ERF's full provenance alone is 27-29 min (measured 2026-09-01..03); 30 cancelled the leg"
    run = jobs["advance-major-tag"]["steps"][-1]["run"]
    assert "refs/tags/$MAJOR" in run and "--force" in run


def test_held_corpora_are_reported_not_blocking():
    canary = _load("release-gate")["jobs"]["canary"]
    gates = [s for s in canary["steps"] if str(s.get("run", "")).startswith("corpus-")]
    assert len(gates) == 3, "frontmatter, provenance, relationships — the three the reusable workflows run"
    for s in gates:
        assert "steps.track.outputs.state != 'floating'" in str(s.get("continue-on-error")), s["name"]


def test_propagate_pin_runs_after_the_gate_not_on_the_tag():
    d = _load("propagate-pin")
    assert "push" not in d["on"], "a tag push must not fan out before the gate has passed"
    assert d["on"]["workflow_run"]["workflows"] == ["release-gate"]
    plan_if = d["jobs"]["plan"]["if"]
    assert "vars.PROPAGATE_PINS == 'true'" in plan_if
    assert "workflow_run.conclusion == 'success'" in plan_if
    assert "fromJSON(needs.plan.outputs.pins)" in str(d["jobs"]["propagate"]["strategy"]["matrix"]["repo"])


def test_propagate_pin_requests_auto_merge_and_refuses_over_a_stale_pr():
    steps = list(_steps(_load("propagate-pin")))
    runs = "\n".join(str(s.get("run", "")) for s in steps)
    assert "merge_gated_pr.py" in runs
    assert "gh pr merge" not in runs and "gh pr checks" not in runs, \
        "gh pr merge --auto merges an un-checked clean PR at once; gh pr checks needs statusCheckRollup (#245)"
    assert "toolkit-pin-" in runs and "still has a bump PR open from an earlier release" in runs


def test_the_drift_workflow_files_nothing_and_merges_its_own_pr():
    """ADR 0015: no `issues: write`, no `--open-issues`, a `groups` input, auto-merge."""
    d = _load("detect-upstream-changes")
    inputs = d["on"]["workflow_call"]["inputs"]
    assert "groups" in inputs and inputs["groups"].get("default", "") == ""
    job = d["jobs"]["detect"]
    assert "issues" not in job["permissions"], "the run files no issues; the permission must go with it"
    assert job["permissions"].get("pull-requests") == "write"
    runs = "\n".join(str(s.get("run", "")) for s in job["steps"])
    assert "--open-issues" not in runs
    assert "--group" in runs and 'refs/heads/${BRANCH}' in runs and "merge_gated_pr.py" in runs
    assert "DRIFT.md" in runs and "drift-state.json" in runs and "git add -u" in runs


def _drift_pr_step():
    job = _load("detect-upstream-changes")["jobs"]["detect"]
    return next(s for s in job["steps"] if "drift PR" in s.get("name", ""))


def test_the_drift_workflow_never_calls_gh_pr_merge():
    """#249: `gh pr merge --auto` merges at once, without requesting auto-merge, when GitHub
    reports the PR clean or unstable, which a PR is in the seconds before its first check
    starts. The drift PR goes through the same gated script as the pin PR."""
    text = (WF / "detect-upstream-changes.yml").read_text()
    assert "gh pr merge" not in text and "gh pr checks" not in text
    assert "is declined" not in text, "the comment must not describe what the CLI does not do"


def test_the_drift_pr_is_merged_through_the_gated_script_from_the_toolkit_checkout():
    """The reusable workflow has the toolkit at `.toolkit` (its second checkout), not the
    caller's own tree; the script is reached there, once, for a created AND an updated PR,
    pinned to the commit this run pushed."""
    run = _drift_pr_step()["run"]
    path = ".toolkit/.github/scripts/merge_gated_pr.py"
    assert run.count("merge_gated_pr.py") == 1 and f"python3 {path}" in run
    assert (ROOT / path.removeprefix(".toolkit/")).is_file()
    for want in ('--repo "$GITHUB_REPOSITORY"', '--branch "$BRANCH"', '--expect-sha "$PUSHED_SHA"',
                 "--token DRIFT_BOT_TOKEN"):
        assert want in run, want
    assert 'PUSHED_SHA="$(git rev-parse HEAD)"' in run
    assert run.index("git push --force") < run.index('PUSHED_SHA=') < run.index("merge_gated_pr.py")
    # One call after both paths: the update path must not `exit 0` before it.
    assert run.index("merge_gated_pr.py") > run.index("gh pr create")
    assert "exit 0\n          else" not in run
    toolkit_checkout = [s for s in _load("detect-upstream-changes")["jobs"]["detect"]["steps"]
                        if (s.get("with") or {}).get("repository") == "OregonAI/corpus-toolkit"]
    assert toolkit_checkout[0]["with"]["path"] == ".toolkit"


def test_a_drift_pr_opened_with_the_builtin_token_is_not_waited_on():
    """No DRIFT_BOT_TOKEN: the PR runs no CI, so there is nothing to gate on and the gate
    would only wait out its register window. It stays open with the existing warning."""
    run = _drift_pr_step()["run"]
    assert 'if [ "$HAVE_BOT_TOKEN" != "true" ]; then' in run
    before_call = run[:run.index("merge_gated_pr.py")]
    assert before_call.count("exit 0") >= 2  # nothing-to-commit, and the built-in-token path
    block = run[run.index('if [ "$HAVE_BOT_TOKEN" != "true" ]; then\n  echo "::warning::PR opened'):]
    block = block[:block.index("\nfi")]
    assert [ln.strip() for ln in block.splitlines()][-1] == "exit 0", "the exit must be its own live line"


def test_the_drift_call_waits_for_a_lagging_head_and_names_where_the_token_may_live():
    run = _drift_pr_step()["run"]
    assert "--head-wait 30" in run
    hint = run[run.index("--grant-hint"):]
    assert "DRIFT_BOT_TOKEN" in hint and "org secret" in hint and "repo secret" in hint


def test_the_drift_workflow_takes_a_bot_token_and_fails_when_it_cannot_open_the_pr():
    """Measured 2026-09-03: four first runs pushed their state and warned that no PR could be
    opened, green. A PR the built-in token opens also runs no CI. So: a declared secret, used
    for the checkout, the push and the PR; and a red step when the PR does not exist."""
    d = _load("detect-upstream-changes")
    assert "DRIFT_BOT_TOKEN" in d["on"]["workflow_call"].get("secrets", {})
    job = d["jobs"]["detect"]
    first_checkout = job["steps"][0]
    assert "DRIFT_BOT_TOKEN" in str(first_checkout.get("with", {}).get("token", ""))
    pr_step = next(s for s in job["steps"] if "drift PR" in s.get("name", ""))
    assert "DRIFT_BOT_TOKEN" in str(pr_step["env"]["GITHUB_TOKEN"])
    assert "exit 1" in pr_step["run"] and "could not open the drift PR" not in pr_step["run"], \
        "a PR that could not be opened must fail the step, not warn"


def test_the_rolling_drift_state_is_committed_regardless_of_gitignore():
    """oregon-collective-bargaining ignores source-outcomes.json; `git add` refused it and the
    whole commit step died under `set -e` on the first v1.34.0 run. The rolling files must
    land with -f; the per-run artifact may be skipped, out loud."""
    job = _load("detect-upstream-changes")["jobs"]["detect"]
    run = next(s for s in job["steps"] if "drift PR" in s.get("name", ""))["run"]
    assert 'for f in DRIFT.md drift-state.json access-failures.json; do' in run and 'git add -f "$f"' in run
    assert "gitignored here; not committed" in run


def test_advancing_v1_pushes_with_a_token_that_may_touch_workflow_files():
    """v1.34.1: every gate green, `v1` refused — GITHUB_TOKEN cannot update a ref onto a commit
    that changed .github/workflows/*. The checkout the push runs from must use the PAT."""
    job = _load("release-gate")["jobs"]["advance-major-tag"]
    tok = str(job["steps"][0].get("with", {}).get("token", ""))
    assert "DRIFT_BOT_TOKEN" in tok and "CORPUS_PIN_TOKEN" in tok, "prefer the org-wide bot token, then the PAT"


def test_the_drift_pr_lookup_asks_for_an_open_pr_not_a_branch_name():
    """`gh pr view <branch>` returns the last PR for that branch, merged or not; after one
    merged chore/drift PR the next run created none (oregon-audits, 2026-09-03)."""
    job = _load("detect-upstream-changes")["jobs"]["detect"]
    run = next(s for s in job["steps"] if "drift PR" in s.get("name", ""))["run"]
    assert 'gh pr view "$BRANCH"' not in run
    assert 'gh pr list --head "$BRANCH" --state open' in run



def _detect_step_script():
    d = _load("detect-upstream-changes")
    step = next(s for s in d["jobs"]["detect"]["steps"] if s.get("id") == "detect")
    return d, step


def test_the_drift_workflow_takes_an_optional_limit_input_and_passes_it_through():
    """corpus-toolkit#204: `limit` is public surface every corpus can call. Empty (the
    default) must leave the command line exactly as it was; a number becomes `--limit N`."""
    import os
    import subprocess
    d, step = _detect_step_script()
    spec = d["on"]["workflow_call"]["inputs"]["limit"]
    assert spec.get("default", "") == "" and spec.get("required", False) is False
    assert spec["type"] == "string"
    assert step["env"]["LIMIT"] == "${{ inputs.limit }}"
    # Run the step's own script with the CLI replaced by a function that prints its argv.
    script = step["run"].replace("corpus-detect-changes", "echo ARGV")
    for groups, limit, want in [("", "", "ARGV --config _meta/corpus.yml"),
                                ("", " 2000 ", "ARGV --config _meta/corpus.yml --limit 2000"),
                                ("oar\n", "50", "ARGV --config _meta/corpus.yml --group oar --limit 50")]:
        out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True,
                             env={**os.environ, "GROUPS": groups, "LIMIT": limit}).stdout.strip()
        assert out == want


def test_publish_index_uploads_and_deploys_in_separate_jobs():
    """#225: `deploy-pages` lists the run's artifacts once and does not retry. In the same job
    as the upload it sometimes looked before the artifact was visible ("No artifacts named
    github-pages", actions/deploy-pages#458). The deploy must be its own job, after the upload."""
    jobs = _load("publish-index")["jobs"]

    def uses(job, action):
        return any(str(s.get("uses", "")).startswith(action) for s in job.get("steps", []))

    uploaders = [n for n, j in jobs.items() if uses(j, "actions/upload-pages-artifact")]
    deployers = [n for n, j in jobs.items() if uses(j, "actions/deploy-pages")]
    assert len(uploaders) == 1 and len(deployers) == 1
    assert uploaders != deployers, "upload and deploy must not share a job"
    deploy = jobs[deployers[0]]
    needs = deploy.get("needs")
    assert uploaders[0] in ([needs] if isinstance(needs, str) else needs or [])
    # The Pages environment and its write permissions belong to the deploy job only.
    assert deploy["environment"]["name"] == "github-pages"
    assert deploy["permissions"] == {"pages": "write", "id-token": "write"}
    assert jobs[uploaders[0]]["permissions"] == {"contents": "read"}
    assert "environment" not in jobs[uploaders[0]]
