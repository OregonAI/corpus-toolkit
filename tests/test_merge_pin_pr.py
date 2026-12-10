"""A private repo's green bump PR is merged by the workflow itself, gated on its own checks
(ADR-0014, amended; corpus-toolkit#245).

Seam: `merge_pin_pr.run(gh, repo, branch, ...)`, with a fake `gh` that stands in for the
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
    "merge_pin_pr",
    pathlib.Path(__file__).resolve().parent.parent / ".github" / "scripts" / "merge_pin_pr.py")
mp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mp)

REPO = "OregonAI/corpus-chat"
BRANCH = "toolkit-pin-v1.40.1"
SHA = "a" * 40




class FakeGh:
    """`runs` and `statuses` are lists of snapshots, one consumed per poll (the last repeats)."""

    def __init__(self, runs=(), statuses=(), auto_merge_error=None, errors=None, sha=SHA):
        self.runs = list(runs) or [[]]
        self.statuses = list(statuses) or [[]]
        self.auto_merge_error = auto_merge_error
        self.errors = errors or {}
        self.sha = sha
        self.auto_calls = []
        self.merged = []
        self.polls = 0

    def _snap(self, seq):
        return seq[min(self.polls, len(seq) - 1)]

    def get(self, path):
        for needle, err in self.errors.items():
            if needle in path:
                raise err
        if "/pulls?" in path:
            return [{"number": 31, "node_id": "PR_node", "head": {"sha": self.sha}}]
        if path.endswith("/check-runs?per_page=100"):
            runs = self._snap(self.runs)
            return {"total_count": len(runs), "check_runs": runs}
        if path.endswith("/status?per_page=100"):
            self.polls += 1  # statuses are read second in each poll
            sts = self._snap(self.statuses)
            return {"state": "pending", "total_count": len(sts), "statuses": sts}
        raise AssertionError(f"unexpected GET {path}")

    def enable_auto_merge(self, node_id):
        self.auto_calls.append(node_id)
        if self.auto_merge_error:
            raise self.auto_merge_error

    def squash_merge(self, repo, number, sha):
        self.merged.append((repo, number, sha))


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
    assert "no checks" in out and "merge by hand" in out


def test_checks_that_register_late_are_still_gated():
    gh = FakeGh(auto_merge_error=NO_AUTO, runs=[[], [], [cr()]])
    assert go(gh) == 0 and len(gh.merged) == 1


def test_a_head_that_moved_while_waiting_is_not_merged(capsys):
    class Moving(FakeGh):
        def get(self, path):
            if "/pulls?" in path and self.polls >= 1:
                return [{"number": 31, "node_id": "PR_node", "head": {"sha": "b" * 40}}]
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
