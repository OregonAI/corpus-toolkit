#!/usr/bin/env python3
"""Merge a bot-opened PR once its own checks have passed (ADR-0014 and ADR-0015, amended).

Two callers: propagate-pin (the serving-pin bump PR) and detect-upstream-changes (the
`chore/drift` PR). Both force-push a branch, open or update its PR, then call this once.

  python3 merge_gated_pr.py --repo OregonAI/corpus-chat --branch toolkit-pin-v1.40.1 \\
      --expect-sha <the commit this run pushed>

The wording defaults to the pin caller's; the drift caller passes `--subject "drift PR"
--token DRIFT_BOT_TOKEN --grant-hint "..."` so a message names what it is about.

Where a repo allows auto-merge and protects `main`, GitHub merges the PR on green and this
script is done after one call. Where it cannot (private repos on the current plan, or a PR
no rule protects), THIS SCRIPT is the gate: it reads the PR's checks and squash-merges only
if every one passed.

WHY NOT `gh pr merge --auto` AND `gh pr checks --watch`. Both go through GraphQL
`statusCheckRollup`, which the pin token could not read in private repos (v1.40.0 and
v1.40.1: "Resource not accessible by personal access token"), and `gh pr merge --auto`
merges AT ONCE, without requesting auto-merge, when GitHub reports the PR clean or unstable
(gh's `isImmediatelyMergeable`; unstable includes a failing non-required check), which a PR
can be in the seconds before its first check has started. On v1.40.1 that merged a bump PR
4 seconds after it opened and 10 seconds before its first check started. So: auto-merge is
requested through the GraphQL mutation directly (for the checked commit, `expectedHeadOid`),
where "clean status" is an error and not a merge; and checks are read from the REST
check-runs and commit-status endpoints, where a missing permission is a clear 403/404 on a
named endpoint.

THE RULES. A PR with no checks at all is never merged (an ungated bump is not proof of
anything). A red or unfinished check leaves the PR open. Green must hold on two polls in a
row, because a workflow's jobs register their checks one by one and the first job going
green says nothing about the rest. The merge is pinned to the head commit that was checked.
Only the PR this run opened is merged: its head must be `--expect-sha` (the commit the workflow pushed) and its base the
repository's default branch; anything else is left open for a human.
A check that cannot be READ fails the leg and merges nothing.

An UPDATED PR (the branch already had an open PR, which the force-push moved): GitHub may
show the old head for a moment, so a head that is not `--expect-sha` is re-read for up to
`--head-wait` seconds (default 0: the pin caller does not wait; the drift caller passes 30) before the PR is called foreign. The merge stays pinned to the commit.

PERMISSIONS the token needs on the target repo (fine-grained PAT): Contents and Pull
requests read/write (already required), plus Checks: Read and Commit statuses: Read, and
the repo in the token's repository list.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time

PASSING = {"success", "neutral", "skipped"}
STATUS_FAILING = {"failure", "error"}

AUTO_MERGE_MUTATION = (
    "mutation($id: ID!, $sha: GitObjectID!) { enablePullRequestAutoMerge(input: {pullRequestId: $id, "
    "expectedHeadOid: $sha, mergeMethod: SQUASH}) { clientMutationId } }"
)


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.message = message


class Gh:
    """The real GitHub: the `gh` CLI, authenticated by GH_TOKEN or GITHUB_TOKEN."""

    @staticmethod
    def _call(args: list[str]) -> str:
        p = subprocess.run(["gh", *args], capture_output=True, text=True)
        if p.returncode != 0:
            text = (p.stderr or p.stdout).strip()
            m = re.search(r"HTTP (\d{3})", text)
            raise ApiError(int(m.group(1)) if m else 0, text)
        return p.stdout

    def get(self, path: str):
        return json.loads(self._call(["api", path]))

    def enable_auto_merge(self, node_id: str, sha: str) -> None:
        self._call(["api", "graphql", "-f", f"query={AUTO_MERGE_MUTATION}", "-f", f"id={node_id}",
                    "-f", f"sha={sha}"])

    def squash_merge(self, repo: str, number: int, sha: str) -> None:
        self._call(["api", "-X", "PUT", f"repos/{repo}/pulls/{number}/merge",
                    "-f", "merge_method=squash", "-f", f"sha={sha}"])

    def delete_branch(self, repo: str, branch: str) -> None:
        self._call(["api", "-X", "DELETE", f"repos/{repo}/git/refs/heads/{branch}"])


def classify(runs: list[dict], statuses: list[dict]) -> str:
    """'none' | 'red' | 'pending' | 'green' over check runs and commit statuses."""
    if not runs and not statuses:
        return "none"
    pending = False
    for r in runs:
        if r.get("status") != "completed":
            pending = True
        elif r.get("conclusion") not in PASSING:
            return "red"
    for s in statuses:
        state = s.get("state")
        if state in STATUS_FAILING:
            return "red"
        if state != "success":
            pending = True
    return "pending" if pending else "green"


PIN_GRANT = "(scripts/provision-pin-token.sh)"


def _unreadable(repo: str, endpoint: str, err: ApiError, token: str = "pin token",
                grant_hint: str = PIN_GRANT) -> str:
    return (
        f"::error::{repo}: could not read the PR's checks ({endpoint}: {err}). The {token} "
        f"needs 'Checks: Read' and 'Commit statuses: Read' on {repo}, and {repo} in the token's "
        "repository list (Repository access: only select repositories). GitHub answers 404, "
        "not 403, for a private repo outside the list. Nothing was merged; grant the access "
        f"{grant_hint} and re-run this leg, or merge the PR by hand."
    )


def run(gh, repo: str, branch: str, *, expect_sha: str, register_wait: float = 120, watch_timeout: float = 900,
        interval: float = 20, sleep=time.sleep, clock=time.monotonic, subject: str = "bump",
        token: str = "pin token", grant_hint: str = PIN_GRANT, head_wait: float = 0,
        head_interval: float = 5) -> int:
    """0 = merged, auto-merge requested, or left open for a human on purpose; 1 = the leg fails."""
    owner = repo.split("/")[0]

    def find_pr():
        prs = gh.get(f"repos/{repo}/pulls?head={owner}:{branch}&state=open")
        return prs[0] if prs else None

    try:
        pr = find_pr()
    except ApiError as e:
        print(f"::error::{repo}: could not look up the PR for {branch}: {e}")
        return 1
    if pr is None:
        print(f"::error::{repo}: no open PR for {branch}")
        return 1
    number, sha = pr["number"], pr["head"]["sha"]
    head_start = clock()
    while sha != expect_sha and clock() - head_start < head_wait:
        sleep(head_interval)
        try:
            pr = find_pr()
        except ApiError as e:
            print(f"::error::{repo}: could not look up the PR for {branch}: {e}")
            return 1
        if pr is None:
            print(f"::warning::{repo}: PR #{number} is no longer open — nothing merged")
            return 0
        number, sha = pr["number"], pr["head"]["sha"]
    try:
        default_branch = gh.get(f"repos/{repo}")["default_branch"]
    except ApiError as e:
        print(f"::error::{repo}: could not read the repository's default branch: {e}")
        return 1
    if sha != expect_sha or pr["base"]["ref"] != default_branch:
        print(f"::warning::{repo}: PR #{number} is not the {subject} this run pushed (head {sha[:9]}, "
              f"expected {expect_sha[:9]}; base {pr['base']['ref']}, default branch {default_branch}) "
              "— not merging; PR left open")
        return 0

    try:
        gh.enable_auto_merge(pr["node_id"], sha)
        print(f"{repo}: auto-merge requested for #{number}")
        return 0
    except ApiError as e:
        print(f"::notice::{repo}: auto-merge unavailable ({e.message}); waiting for the PR's checks")

    start = clock()
    green_polls = 0
    seen_any = False
    while True:
        endpoint = "pulls"
        try:
            now_pr = find_pr()
            if now_pr is None:
                print(f"::warning::{repo}: PR #{number} is no longer open — nothing merged")
                return 0
            if now_pr["head"]["sha"] != sha:
                print(f"::warning::{repo}: the PR's head moved while waiting — not merging; PR left open")
                return 0
            endpoint = "check-runs"
            runs = gh.get(f"repos/{repo}/commits/{sha}/check-runs?per_page=100")
            endpoint = "commit status"
            status = gh.get(f"repos/{repo}/commits/{sha}/status?per_page=100")
        except ApiError as e:
            if e.status in (401, 403, 404) and endpoint != "pulls":
                print(_unreadable(repo, endpoint, e, token, grant_hint))
            else:
                print(f"::error::{repo}: reading the PR's checks failed ({endpoint}: {e}); nothing merged")
            return 1
        if runs.get("total_count", 0) > len(runs.get("check_runs", [])) or \
                status.get("total_count", 0) > len(status.get("statuses", [])):
            print(f"::error::{repo}: more than 100 checks; not reading them all, nothing merged")
            return 1

        verdict = classify(runs.get("check_runs", []), status.get("statuses", []))
        seen_any = seen_any or verdict != "none"
        if verdict == "red":
            print(f"::warning::{repo}: a check failed — PR #{number} left open")
            return 0
        green_polls = green_polls + 1 if verdict == "green" else 0
        if green_polls >= 2:
            break
        waited = clock() - start
        if not seen_any and waited >= register_wait:
            print(f"::warning::{repo}: PR #{number} has no checks, so nothing proves the {subject} — merge by hand")
            return 0
        if seen_any and waited >= watch_timeout:
            print(f"::warning::{repo}: checks did not finish in {int(watch_timeout)}s — PR #{number} left open")
            return 0
        sleep(interval)

    try:
        gh.squash_merge(repo, number, sha)
    except ApiError as e:
        print(f"::error::{repo}: merging PR #{number} failed: {e}")
        return 1
    print(f"{repo}: merged #{number} (every check passed at {sha[:9]})")
    try:
        gh.delete_branch(repo, branch)
    except ApiError as e:
        print(f"::notice::{repo}: merged, but the branch {branch} was not deleted ({e})")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", required=True, help="OWNER/NAME")
    ap.add_argument("--branch", required=True)
    ap.add_argument("--expect-sha", required=True,
                    help="the commit this run pushed; any other PR head is left open")
    ap.add_argument("--subject", default="bump", help="what the PR is, for messages (default: bump)")
    ap.add_argument("--token", default="pin token", help="name of the token, for the permission message")
    ap.add_argument("--grant-hint", default=PIN_GRANT, help="where the grant is made, for the permission message")
    ap.add_argument("--head-wait", type=float, default=0,
                    help="seconds to re-read a PR head that is not --expect-sha (default 0: none)")
    ap.add_argument("--register-wait", type=float, default=120)
    ap.add_argument("--watch-timeout", type=float, default=900)
    ap.add_argument("--interval", type=float, default=20)
    a = ap.parse_args(argv)
    return run(Gh(), a.repo, a.branch, expect_sha=a.expect_sha, register_wait=a.register_wait,
               watch_timeout=a.watch_timeout, interval=a.interval, subject=a.subject, token=a.token,
               grant_hint=a.grant_hint, head_wait=a.head_wait)


if __name__ == "__main__":
    sys.exit(main())
