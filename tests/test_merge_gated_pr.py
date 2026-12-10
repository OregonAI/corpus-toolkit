"""A private repo's green bump PR is merged by the workflow itself, gated on its own checks
(ADR-0014, amended; corpus-toolkit#245).

Seam: `merge_gated_pr.run(gh, repo, branch, ...)`, with a fake `gh` that stands in for the
GitHub REST endpoints and the two writes (enable auto-merge, squash-merge). What it catches:
the merge decision (green merges; pending, red or no checks never do) and the error text on a
permission failure. What it does not catch: that the real token has the permissions the
message names; only a real release proves that.

Measured on v1.40.1 (run 48479950362): the leg for corpus-chat and corpus-gateway died on
`GraphQL: Resource not accessible by personal access token (...statusCheckRollup...)`, and
the states-career-technical-education bump PR was merged 4 seconds after it opened, ten
seconds BEFORE its first check started (merged 05:30:30, first check 05:30:40): ungated.
"""
import importlib.util
import pathlib

import pytest

_spec = importlib.util.spec_from_file_location(
    "merge_gated_pr",
    pathlib.Path(__file__).resolve().parent.parent / ".github" / "scripts" / "merge_gated_pr.py")
mp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mp)

REPO = "OregonAI/corpus-chat"
BRANCH = "toolkit-pin-v1.40.1"
SHA = "a" * 40


class FakeGh:
    """`runs` and `statuses` are lists of snapshots, one consumed per poll (the last repeats)."""

    def __init__(self, runs=(), statuses=(), auto_merge_error=None, errors=None, sha=SHA,
                 base="main", closed=False, runs_total=None):
        self.runs = list(runs) or [[]]
        self.statuses = list(statuses) or [[]]
        self.auto_merge_error = auto_merge_error
        self.errors = errors or {}
        self.sha = sha
        self.base = base
        self.closed = closed  # the PR is closed: only a lookup that asks for state=all sees it
        self.runs_total = runs_total
        self.auto_calls = []
        self.merged = []
        self.deleted = []
        self.polls = 0

    def pr(self, sha):
        return {"number": 31, "node_id": "PR_node", "head": {"sha": sha}, "base": {"ref": self.base}}

    def _snap(self, seq):
        return seq[min(self.polls, len(seq) - 1)]

    def get(self, path):
        for needle, err in self.errors.items():
            if needle in path:
                raise err
        if path == f"repos/{REPO}":
            return {"default_branch": "main"}
        if "/pulls?" in path:
            if self.closed and "state=open" in path:
                return []
            return [self.pr(self.sha)]
        if path.endswith("/check-runs?per_page=100"):
            runs = self._snap(self.runs)
            total = len(runs) if self.runs_total is None else self.runs_total
            return {"total_count": total, "check_runs": runs}
        if path.endswith("/status?per_page=100"):
            self.polls += 1  # statuses are read second in each poll
            sts = self._snap(self.statuses)
            return {"state": "pending", "total_count": len(sts), "statuses": sts}
        raise AssertionError(f"unexpected GET {path}")

    def enable_auto_merge(self, node_id, sha):
        self.auto_calls.append(node_id)
        self.auto_shas = getattr(self, "auto_shas", []) + [sha]
        if self.auto_merge_error:
            raise self.auto_merge_error

    def squash_merge(self, repo, number, sha):
        self.merged.append((repo, number, sha))

    def delete_branch(self, repo, branch):
        self.deleted.append((repo, branch))


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def go(gh, **kw):
    c = Clock()
    args = dict(register_wait=60, watch_timeout=300, interval=10, sleep=c.sleep, clock=c.now)
    args.update(kw)
    args.setdefault("expect_sha", SHA)
    return mp.run(gh, REPO, BRANCH, **args)


def cr(name="pytest", status="completed", conclusion="success"):
    return {"name": name, "status": status, "conclusion": conclusion}


NO_AUTO = mp.ApiError(422, "Auto merge is not allowed for this repository (enablePullRequestAutoMerge)")


def test_auto_merge_accepted_means_nothing_more_to_do():
    gh = FakeGh()
    assert go(gh) == 0
    assert gh.auto_calls == ["PR_node"] and gh.merged == []


def test_auto_merge_refused_and_checks_green_merges_the_pr_at_the_head_it_checked():
    gh = FakeGh(auto_merge_error=NO_AUTO, runs=[[cr()]])
    assert go(gh) == 0
    assert gh.merged == [(REPO, 31, SHA)]
    assert gh.deleted == [(REPO, BRANCH)]


def test_skipped_and_neutral_checks_count_as_passing():
    gh = FakeGh(auto_merge_error=NO_AUTO, runs=[[cr(), cr("live", conclusion="skipped"), cr("n", conclusion="neutral")]])
    assert go(gh) == 0 and len(gh.merged) == 1


def test_a_failed_check_is_never_merged():
    gh = FakeGh(auto_merge_error=NO_AUTO, runs=[[cr(), cr("lint", conclusion="failure")]])
    assert go(gh) == 0
    assert gh.merged == []


@pytest.mark.parametrize("conclusion", ["cancelled", "timed_out", "action_required", "stale", "startup_failure"])
def test_every_non_passing_conclusion_blocks_the_merge(conclusion):
    gh = FakeGh(auto_merge_error=NO_AUTO, runs=[[cr(conclusion=conclusion)]])
    go(gh)
    assert gh.merged == []


def test_a_failing_commit_status_blocks_the_merge():
    gh = FakeGh(auto_merge_error=NO_AUTO, runs=[[cr()]], statuses=[[{"context": "ci/x", "state": "failure"}]])
    go(gh)
    assert gh.merged == []


def test_a_green_commit_status_alone_gates_a_repo_that_uses_statuses():
    gh = FakeGh(auto_merge_error=NO_AUTO, statuses=[[{"context": "ci/x", "state": "success"}]])
    assert go(gh) == 0 and len(gh.merged) == 1


def test_pending_checks_wait_then_merge_once_green():
    gh = FakeGh(auto_merge_error=NO_AUTO, runs=[[cr(status="in_progress", conclusion=None)], [cr()]])
    assert go(gh) == 0
    assert len(gh.merged) == 1 and gh.polls >= 3


def test_checks_that_never_finish_time_out_without_merging(capsys):
    gh = FakeGh(auto_merge_error=NO_AUTO, runs=[[cr(status="in_progress", conclusion=None)]])
    assert go(gh) == 0
    assert gh.merged == []
    assert "did not finish" in capsys.readouterr().out


def test_green_must_hold_across_two_polls_so_a_late_registering_check_is_not_skipped():
    """One job's check goes green before the workflow's other jobs have registered."""
    gh = FakeGh(auto_merge_error=NO_AUTO, runs=[[cr("fast")], [cr("fast"), cr("slow", "in_progress", None)], [cr("fast"), cr("slow")]])
    assert go(gh) == 0
    assert gh.merged == [(REPO, 31, SHA)]
    assert gh.polls >= 4


def test_no_checks_at_all_is_not_merged_and_is_reported(capsys):
    gh = FakeGh(auto_merge_error=NO_AUTO)
    assert go(gh) == 0
    assert gh.merged == []
    out = capsys.readouterr().out
    assert "no checks" in out and "merge by hand" in out and "#31" in out


def test_checks_that_register_late_are_still_gated():
    gh = FakeGh(auto_merge_error=NO_AUTO, runs=[[], [], [cr()]])
    assert go(gh) == 0 and len(gh.merged) == 1


def test_a_head_that_moved_while_waiting_is_not_merged(capsys):
    class Moving(FakeGh):
        def get(self, path):
            if "/pulls?" in path and self.polls >= 1:
                return [self.pr("b" * 40)]
            return super().get(path)
    gh = Moving(auto_merge_error=NO_AUTO, runs=[[cr(status="in_progress", conclusion=None)], [cr()]])
    assert go(gh) == 0
    assert gh.merged == []
    assert "moved" in capsys.readouterr().out


@pytest.mark.parametrize("status", [403, 404])
def test_unreadable_checks_fail_the_leg_naming_the_permission_and_merge_nothing(status, capsys):
    err = mp.ApiError(status, "Resource not accessible by personal access token")
    gh = FakeGh(auto_merge_error=NO_AUTO, errors={"/check-runs": err})
    assert go(gh) == 1
    assert gh.merged == []
    out = capsys.readouterr().out
    assert "::error::" in out
    assert "Checks: Read" in out and "Commit statuses: Read" in out and REPO in out
    assert "repository list" in out or "Repository access" in out


def test_unreadable_commit_statuses_name_their_permission_too(capsys):
    err = mp.ApiError(403, "Resource not accessible by personal access token")
    gh = FakeGh(auto_merge_error=NO_AUTO, runs=[[cr()]], errors={"/status": err})
    assert go(gh) == 1 and gh.merged == []
    assert "Commit statuses: Read" in capsys.readouterr().out


def test_a_server_error_while_reading_checks_fails_loudly_and_merges_nothing(capsys):
    gh = FakeGh(auto_merge_error=NO_AUTO, errors={"/check-runs": mp.ApiError(502, "Bad Gateway")})
    assert go(gh) == 1 and gh.merged == []
    assert "::error::" in capsys.readouterr().out


def test_a_pr_that_cannot_be_found_fails_the_leg():
    gh = FakeGh(auto_merge_error=NO_AUTO)
    gh.get = lambda path: []
    assert go(gh) == 1 and gh.merged == []


def test_a_clean_status_refusal_is_not_a_license_to_merge_without_checks():
    """`gh pr merge --auto` merges at once when GitHub says the PR is already clean; that is
    how a bump PR merged before its first check started. Here the refusal is just a refusal."""
    gh = FakeGh(auto_merge_error=mp.ApiError(422, "Pull request is in clean status"))
    assert go(gh) == 0
    assert gh.merged == []


def test_a_failed_merge_call_fails_the_leg(capsys):
    class Boom(FakeGh):
        def squash_merge(self, repo, number, sha):
            raise mp.ApiError(405, "Pull Request is not mergeable")
    gh = Boom(auto_merge_error=NO_AUTO, runs=[[cr()]])
    assert go(gh) == 1
    assert "::error::" in capsys.readouterr().out


def test_a_failed_branch_delete_is_only_a_notice_and_the_merge_stands(capsys):
    class NoDelete(FakeGh):
        def delete_branch(self, repo, branch):
            raise mp.ApiError(422, "Reference does not exist")
    gh = NoDelete(auto_merge_error=NO_AUTO, runs=[[cr()]])
    assert go(gh) == 0 and len(gh.merged) == 1
    assert "not deleted" in capsys.readouterr().out


def test_a_pending_commit_status_blocks_the_merge_even_beside_green_check_runs(capsys):
    gh = FakeGh(auto_merge_error=NO_AUTO, runs=[[cr()]], statuses=[[{"context": "ci/x", "state": "pending"}]])
    assert go(gh) == 0
    assert gh.merged == [] and "did not finish" in capsys.readouterr().out


def test_a_failing_commit_status_is_reported_red_at_once_not_as_a_timeout(capsys):
    gh = FakeGh(auto_merge_error=NO_AUTO, runs=[[cr()]], statuses=[[{"context": "ci/x", "state": "error"}]])
    assert go(gh) == 0
    out = capsys.readouterr().out
    assert gh.merged == [] and "a check failed" in out and "did not finish" not in out


def test_more_than_a_hundred_checks_fail_the_leg_and_merge_nothing(capsys):
    gh = FakeGh(auto_merge_error=NO_AUTO, runs=[[cr()] * 100], runs_total=101)
    assert go(gh) == 1
    assert gh.merged == [] and "more than 100 checks" in capsys.readouterr().out


def test_a_closed_pr_is_not_found_so_nothing_is_merged(capsys):
    gh = FakeGh(auto_merge_error=NO_AUTO, runs=[[cr()]], closed=True)
    assert go(gh) == 1
    assert gh.merged == [] and gh.auto_calls == [] and "no open PR" in capsys.readouterr().out


def test_a_pr_closed_while_waiting_says_so_and_merges_nothing(capsys):
    class Closing(FakeGh):
        def get(self, path):
            if "/pulls?" in path and self.polls >= 1:
                return []
            return super().get(path)
    gh = Closing(auto_merge_error=NO_AUTO, runs=[[cr(status="in_progress", conclusion=None)], [cr()]])
    assert go(gh) == 0 and gh.merged == []
    out = capsys.readouterr().out
    assert "no longer open" in out and "moved" not in out


def test_a_pr_whose_head_is_not_the_commit_this_run_pushed_is_left_open(capsys):
    """Someone pushed to the bump branch after the workflow did: it is not the bump."""
    gh = FakeGh(auto_merge_error=None, runs=[[cr()]], sha="c" * 40)
    assert go(gh, expect_sha=SHA) == 0
    assert gh.merged == [] and gh.auto_calls == []
    out = capsys.readouterr().out
    assert "::warning::" in out and "left open" in out and "#31" in out


def test_a_pr_not_based_on_the_default_branch_is_left_open(capsys):
    gh = FakeGh(auto_merge_error=NO_AUTO, runs=[[cr()]], base="release")
    assert go(gh) == 0
    assert gh.merged == [] and gh.auto_calls == []
    out = capsys.readouterr().out
    assert "::warning::" in out and "default branch" in out and "left open" in out


def test_auto_merge_is_requested_for_the_checked_commit_only():
    gh = FakeGh(runs=[[cr()]])
    assert go(gh) == 0 and gh.auto_calls == ["PR_node"] and gh.auto_shas == [SHA]


def test_the_real_gh_auto_merge_mutation_carries_the_expected_head_oid(monkeypatch):
    calls = _patched_run(monkeypatch, _Proc())
    mp.Gh().enable_auto_merge("PR_node", SHA)
    argv = calls[0]
    assert "expectedHeadOid: $sha" in argv[argv.index("graphql") + 2] and f"sha={SHA}" in argv and "id=PR_node" in argv


# --- The drift workflow's use of the same gate (corpus-toolkit#249) ---------------------------
# Seam: the same `run()`, with the labels a second caller supplies, and a PR head that GitHub
# has not yet moved to the commit this run force-pushed (an EXISTING drift PR being updated).

DRIFT = dict(subject="drift PR", token="DRIFT_BOT_TOKEN", grant_hint="grant them on the org secret")


def test_the_pin_wording_is_the_default(capsys):
    gh = FakeGh(auto_merge_error=NO_AUTO, errors={"/check-runs": mp.ApiError(403, "no")})
    assert go(gh) == 1
    out = capsys.readouterr().out
    assert "The pin token needs" in out and "provision-pin-token.sh" in out


def test_unreadable_checks_name_the_callers_token_and_grant(capsys):
    gh = FakeGh(auto_merge_error=NO_AUTO, errors={"/check-runs": mp.ApiError(404, "Not Found")})
    assert go(gh, **DRIFT) == 1 and gh.merged == []
    out = capsys.readouterr().out
    assert "The DRIFT_BOT_TOKEN needs" in out and "Checks: Read" in out and "Commit statuses: Read" in out
    assert "pin token" not in out and "provision-pin-token" not in out
    assert "org secret" in out


def test_a_drift_pr_with_no_checks_is_left_open_and_says_what_it_is(capsys):
    gh = FakeGh(auto_merge_error=NO_AUTO)
    assert go(gh, **DRIFT) == 0 and gh.merged == []
    out = capsys.readouterr().out
    assert "::warning::" in out and "nothing proves the drift PR" in out and "#31" in out


def test_a_foreign_head_is_called_by_the_callers_subject(capsys):
    gh = FakeGh(runs=[[cr()]], sha="c" * 40)
    assert go(gh, head_wait=0, **DRIFT) == 0 and gh.merged == [] and gh.auto_calls == []
    assert "is not the drift PR this run pushed" in capsys.readouterr().out


class LaggingGh(FakeGh):
    """The PR still shows its old head for the first `lag` lookups after a force-push."""

    def __init__(self, lag, **kw):
        super().__init__(**kw)
        self.lag, self.lookups = lag, 0

    def get(self, path):
        if "/pulls?" in path and "state=open" in path:
            self.lookups += 1
            return [self.pr("b" * 40 if self.lookups <= self.lag else self.sha)]
        return super().get(path)


def test_an_updated_pr_whose_head_lags_the_push_is_waited_for_not_abandoned():
    gh = LaggingGh(2, auto_merge_error=NO_AUTO, runs=[[cr()]])
    assert go(gh, head_wait=30, head_interval=5, **DRIFT) == 0
    assert gh.merged == [("OregonAI/corpus-chat", 31, SHA)]


def test_a_head_that_never_catches_up_is_left_open(capsys):
    gh = LaggingGh(10**6, auto_merge_error=NO_AUTO, runs=[[cr()]])
    assert go(gh, head_wait=30, head_interval=5, **DRIFT) == 0
    assert gh.merged == [] and gh.auto_calls == []
    assert "is not the drift PR this run pushed" in capsys.readouterr().out


def test_a_lagging_head_never_makes_a_foreign_commit_mergeable():
    """The wait only re-reads; the merge is still pinned to the expected commit."""
    gh = LaggingGh(0, auto_merge_error=NO_AUTO, runs=[[cr()]], sha="c" * 40)
    assert go(gh, head_wait=30, head_interval=5, **DRIFT) == 0 and gh.merged == []


class _Proc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def _patched_run(monkeypatch, *procs):
    calls = []
    queue = list(procs)

    def fake_run(argv, **kw):
        calls.append(argv)
        return queue.pop(0)
    monkeypatch.setattr(mp.subprocess, "run", fake_run)
    return calls


def test_the_real_gh_merge_call_pins_the_sha_and_squashes(monkeypatch):
    calls = _patched_run(monkeypatch, _Proc())
    mp.Gh().squash_merge(REPO, 31, SHA)
    assert calls == [["gh", "api", "-X", "PUT", f"repos/{REPO}/pulls/31/merge",
                      "-f", "merge_method=squash", "-f", f"sha={SHA}"]]


def test_the_real_gh_deletes_the_branch_by_ref(monkeypatch):
    calls = _patched_run(monkeypatch, _Proc())
    mp.Gh().delete_branch(REPO, BRANCH)
    assert calls == [["gh", "api", "-X", "DELETE", f"repos/{REPO}/git/refs/heads/{BRANCH}"]]


def test_the_real_gh_reads_the_http_code_from_stderr(monkeypatch):
    _patched_run(monkeypatch, _Proc(1, "", "gh: Not Found (HTTP 404)\n"), _Proc(1, "", "gh: boom"))
    with pytest.raises(mp.ApiError) as e:
        mp.Gh().get(f"repos/{REPO}/commits/{SHA}/check-runs")
    assert e.value.status == 404 and "Not Found" in e.value.message
    with pytest.raises(mp.ApiError) as e:
        mp.Gh().get("repos/x")
    assert e.value.status == 0


# --- Review fixes: the pin path is unchanged by default (S1) ---------------------------------

def test_a_pin_style_call_leaves_a_lagging_head_open_at_once():
    gh = LaggingGh(2, auto_merge_error=NO_AUTO, runs=[[cr()]])
    c = Clock()
    assert mp.run(gh, REPO, BRANCH, expect_sha=SHA, sleep=c.sleep, clock=c.now) == 0
    assert gh.lookups == 1 and c.t == 0 and gh.merged == [] and gh.auto_calls == []


def test_a_drift_style_call_waits_for_the_head():
    gh = LaggingGh(2, auto_merge_error=NO_AUTO, runs=[[cr()]])
    assert go(gh, head_wait=30, head_interval=5) == 0 and gh.merged == [("OregonAI/corpus-chat", 31, SHA)]


def test_the_command_line_default_is_no_head_wait_and_the_flag_sets_it(monkeypatch):
    seen = []
    monkeypatch.setattr(mp, "run", lambda *a, **k: seen.append(k) or 0)
    base = ["--repo", REPO, "--branch", BRANCH, "--expect-sha", SHA]
    assert mp.main(base) == 0 and mp.main(base + ["--head-wait", "30"]) == 0
    assert [k["head_wait"] for k in seen] == [0, 30]


def test_the_pin_path_unreadable_message_is_word_for_word_what_it_was(capsys):
    gh = FakeGh(auto_merge_error=NO_AUTO, errors={"/check-runs": mp.ApiError(403, "no")})
    assert go(gh) == 1
    assert capsys.readouterr().out.strip().endswith(
        "Nothing was merged; grant the access (scripts/provision-pin-token.sh) and re-run this leg, "
        "or merge the PR by hand.")
