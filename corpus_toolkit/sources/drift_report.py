"""DRIFT.md and drift-state.json — the rolling drift report, and the state it renders from
(ADR 0015).

    corpus-drift-report --config _meta/corpus.yml     # re-render DRIFT.md from the state files

WHY A FILE AND NOT A TICKET. Until v1.34.0 a drift run filed one GitHub issue per changed
source, one per group whose every compared source changed (ADR 0010) and one per source
whose fetch had failed past a threshold (ADR 0013), capped at 25 a run. Measured on
2026-09-02: 90 of the 172 open issues across the org were those tickets, 25 of them already
labelled `wontfix`, none of them read. The medium was the problem, not the claims — each
claim is still made here, in the same words, in a file a person opens when they are about
to re-ingest, which is the only time a drift report is wanted.

TWO FILES, ONE READING. `drift-state.json` is the machine state: one record per source the
platform knows about, carrying the LAST observation of that source and, for a changed one,
the date the change was first observed. `DRIFT.md` is rendered from it and from
`access-failures.json`, and is never the source of anything. A run rewrites both;
`corpus-drift-report` rewrites only the markdown, from the state as it stands.

ROLLING BY CONSTRUCTION. A source that changed stays `changed` in the state until its
baseline is refreshed (`corpus-detect-changes --record-baseline=refresh`) or it is
re-ingested and the manifest re-seeded, because the manifest still records the hash it
changed FROM. A source in a group this run was not told to check is HELD as last observed
(the rule `access-failures.json` already follows); a source retired from a group this run
did enumerate is pruned rather than kept asserting an observation nobody made.

WHAT THIS FILE DOES NOT KNOW. `source-outcomes.json` remains the per-run artifact with its
own contract (corpus-toolkit#160); `changed-sources.tsv` remains the four-column file
corpus repos read positionally. Neither is replaced. This module reads neither: the state
is built by `corpus-detect-changes` from the same in-memory outcomes those two are written
from, so the three cannot disagree about a run they all describe.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import date
from importlib import metadata
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit

from corpus_toolkit import config as config_mod

STATE_FILE = "drift-state.json"
REPORT_FILE = "DRIFT.md"
SCHEMA_VERSION = 1


class DriftRecord(NamedTuple):
    """The last observation of one source, as `drift-state.json` records it.

    `outcome` uses the vocabulary of `source-outcomes.json` (`changed`, `unchanged`,
    `no_baseline`, `fetch_failed`, `unreadable_json`, `watch_path_missing`,
    `archive_unreadable`, and `rate_limited` and `identical_page`, which only a run that had
    one writes) — the same strings, so a reader who learned one file has learned both. The one
    exception: a `changed` record whose source a later run could not check because of a
    throttle or a page many documents got stays `changed` (see `held_rate_limited_at` and
    `held_identical_page_at`), so the outcome here can say `changed` for a source
    `source-outcomes.json` says `rate_limited` or `identical_page`.

    `first_changed_at` is set the first run a source is observed `changed` against a given
    baseline and CARRIED while it stays changed against that same baseline; it is cleared
    the run it is observed anything else. That is the one fact the per-run artifacts cannot
    hold: they know a source changed this run, not since when.

    `seeded_at` names the run that wrote this source's first baseline; `accepted_at` names
    the run that refreshed a recorded baseline to the observed value, i.e. the operator
    accepting the change without re-ingesting.
    """
    group: str
    id: str
    url: str
    outcome: str
    had_baseline: bool
    observed_at: str          # ISO date of the run that made this observation
    first_changed_at: str | None
    old: str                  # baseline hash at observation ("" when none)
    new: str                  # observed hash ("" when the fetch did not complete)
    seeded_at: str | None
    accepted_at: str | None
    # ISO date of the last run that ATTEMPTED this source (compared it, failed to, or was
    # refused by its host). A skipped-without-request `rate_limited` source counts as attempted
    # too: the run reached it and its host had already said stop. Equal to `observed_at` for
    # every record a run replaces; a source a `--limit` run did not reach is HELD, so this is
    # the date it has waited since, and what `--limit` ranks on (corpus-toolkit#204). None = a
    # state file written before this field existed, which ranks on `observed_at` (the same date
    # by construction).
    last_checked_at: str | None = None
    # corpus-toolkit#224. Set (to that run's date) on a `changed` record whose source the run
    # could not re-check because its host throttled it: everything known (hashes,
    # `first_changed_at`, `observed_at`) is HELD from the earlier run, and DRIFT.md marks it
    # "not re-checked". Written to `drift-state.json` ONLY when set, so every other state file
    # is byte-identical to what v1.38.0 wrote. Cleared when a later run checks the source.
    held_rate_limited_at: str | None = None
    # The same, for a run in which the source's address returned one page that many documents
    # got (`identical_page`): the run did not see this source, so what was known is held.
    held_identical_page_at: str | None = None


HELD_BY = {"rate_limited": "held_rate_limited_at", "identical_page": "held_identical_page_at"}
"""Outcome that learned nothing about a source -> the field that says so on a held record."""


def _key(rec) -> tuple[str, str]:
    return (rec.group, rec.id)


def load_drift_state(root: Path) -> dict[tuple[str, str], DriftRecord]:
    """Last run's state, or `{}` — with a warning, never silently — when unreadable.

    Degrades the same way `access-failures.json` does and for the same reason: a state
    file that cannot be read must not abort the run that would repair it, but an operator
    must be told that every `first_changed_at` just reset to today.
    """
    path = root / STATE_FILE
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        out = {}
        for r in data.get("sources", []):
            rec = DriftRecord(r["group"], r["id"], r.get("url", ""), r["outcome"],
                              bool(r.get("had_baseline")), r["observed_at"],
                              r.get("first_changed_at"), r.get("old", ""), r.get("new", ""),
                              r.get("seeded_at"), r.get("accepted_at"),
                              r.get("last_checked_at"), r.get("held_rate_limited_at"),
                              r.get("held_identical_page_at"))
            out[_key(rec)] = rec
        return out
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"WARNING: {STATE_FILE} exists but could not be read ({e}) — starting from "
              f"empty state; every `first_changed_at` this run records will read as today.",
              file=sys.stderr)
        return {}


def update_drift_state(prior: dict[tuple[str, str], DriftRecord], outcomes, changed,
                       *, seeded: set, accepted: set, baselines: dict, checked_groups: set,
                       declared_groups: set, today: date, identical_pages: set = frozenset()
                       ) -> dict[tuple[str, str], DriftRecord]:
    """This run's state: last run's, with every in-scope observation replaced.

    `outcomes` are the run's `SourceOutcome`s (group, id, url, outcome, had_baseline);
    `changed` its `ChangedSource`s (group, id, url, old, new), used for the hashes.
    `seeded` and `accepted` are `(group, id)` keys the run wrote a baseline for, in seed
    and refresh mode respectively. `baselines` has every source in scope, with the hash its
    manifest recorded when the run began ("" = none). `identical_pages` are the hashes of the
    pages this run found to be the new version of no document.

    Three rules, all shared with `access-failures.json`:
    * an in-scope source is REPLACED by this run's observation;
    * a source in a group this run was told to check but that is no longer in scope was
      retired from the manifest and is PRUNED;
    * a source in a group this run did not check is HELD exactly as it was.
    """
    hashes = {(c.group, c.id): (c.old, c.new) for c in changed}
    today_s = today.isoformat()
    state = {}
    for k, rec in prior.items():
        if rec.group in checked_groups and k not in baselines:
            continue  # retired from a group this run enumerated
        if rec.group not in declared_groups and rec.group not in checked_groups:
            # the whole group is gone from the manifest: nothing can observe it again
            continue
        state[k] = rec
    for o in outcomes:
        k = (o.group, o.id)
        old, new = hashes.get(k, ("", ""))
        prev = prior.get(k)
        if (o.outcome in HELD_BY and prev is not None and prev.outcome == "changed"
                and prev.old == baselines[k] and prev.new not in identical_pages):
            # The host throttled us, or answered with a page that is not this document's, so
            # this run learned nothing: hold what an earlier run DID learn (that the source
            # differs from its baseline, since when, and the hashes) instead of overwriting it
            # with an empty record (corpus-toolkit#224). Not once that baseline has moved: the
            # corpus took a new version in, and the change that was recorded is over. Nor when
            # the change was to that very page, seen by too few sources to be known for it then.
            held = {**dict.fromkeys(HELD_BY.values()), HELD_BY[o.outcome]: today_s}
            if o.outcome == "identical_page":
                held["last_checked_at"] = today_s   # it was fetched: `--limit` moves on
            state[k] = prev._replace(**held)
            continue
        first_changed = None
        if o.outcome == "changed":
            first_changed = (prev.first_changed_at
                             if prev and prev.outcome == "changed" and prev.old == old
                             and prev.first_changed_at else today_s)
        rec = DriftRecord(o.group, o.id, o.url, o.outcome, o.had_baseline, today_s,
                          first_changed, old, new,
                          today_s if k in seeded else (prev.seeded_at if prev else None),
                          today_s if k in accepted else None, today_s)
        if k in accepted:
            # The operator accepted the observed value as the new baseline: from the
            # state's point of view the source now agrees with its manifest.
            rec = rec._replace(outcome="unchanged", first_changed_at=None, old=new)
        state[k] = rec
    return state


def _record_json(rec: DriftRecord) -> dict:
    out = rec._asdict()
    for field in HELD_BY.values():
        if out[field] is None:
            del out[field]   # written only when set, so every other state file keeps its bytes
    return out


def write_drift_state(root: Path, state: dict[tuple[str, str], DriftRecord],
                      last_run: dict) -> Path:
    path = root / STATE_FILE
    payload = {
        "schema_version": SCHEMA_VERSION,
        "generated_by": f"corpus-detect-changes {_toolkit_version()}",
        "last_run": last_run,
        "sources": [_record_json(r) for _, r in sorted(state.items())],
    }
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def load_last_run(root: Path) -> dict:
    path = root / STATE_FILE
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("last_run", {}) or {}
    except (OSError, ValueError):
        return {}


def _toolkit_version() -> str:
    try:
        return metadata.version("corpus-toolkit")
    except metadata.PackageNotFoundError:
        return "unknown"


# ------------------------------------------------------------------ rendering

def describe_limit(limit: dict, *, markdown: bool = False) -> str:
    """One-line description of a `--limit` run's `limit` block (from `_limit_report`).

    The single formatter for the console, the GitHub step summary, and (with
    `markdown=True`, which backticks the flag) DRIFT.md.
    """
    flag = f"--limit {limit['requested']}"
    if markdown:
        flag = f"`{flag}`"
    oldest = (f"{limit['unchecked_never_checked']} never checked"
              if limit["unchecked_never_checked"] else limit["oldest_unchecked_last_checked"])
    return (f"checked {limit['checked']} of {limit['enumerated']} selected source(s) "
            f"({flag}); {limit['unchecked']} not checked this run, "
            f"oldest last-checked left unchecked: {oldest}")


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    if not rows:
        return ["_none_", ""]
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    out += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return out + [""]


def render_drift_md(state: dict[tuple[str, str], DriftRecord], access: dict,
                    escalations: list, last_run: dict, *, escalate_runs: int,
                    escalate_days: int, today: date) -> str:
    """The report, from the state. Pure: same inputs, same bytes.

    Sections, in the order a reader about to re-ingest wants them:
    1. what the last run was and whether it could do its job (the verdict);
    2. every source whose upstream differs from the baseline this corpus mirrors, with the
       date that was first seen — the rolling core;
    3. groups where every compared source changed together (ADR 0010, correlation not
       cause);
    4. sources our fetches have been failing for, and which have crossed the ADR 0013
       threshold — a fact about our access, never about upstream;
    5. what this run seeded, accepted, or could not compare;
    6. the per-group tally.
    """
    recs = sorted(state.values(), key=lambda r: (r.group, r.id))
    changed = [r for r in recs if r.outcome == "changed"]
    failing = [r for r in recs if r.outcome == "fetch_failed"]
    limited = [r for r in recs if r.outcome == "rate_limited"]
    uncompared = [r for r in recs if r.outcome in
                 ("unreadable_json", "watch_path_missing", "archive_unreadable")]
    no_baseline = [r for r in recs if r.outcome == "no_baseline" and not r.seeded_at]
    lr = last_run or {}
    run_date = lr.get("date", "never")
    seeded_now = [r for r in recs if r.seeded_at == run_date]
    accepted_now = [r for r in recs if r.accepted_at == run_date]

    lines = [
        "# Drift report",
        "",
        f"**Generated by `corpus-detect-changes` — do not edit by hand.** Rendered "
        f"{today.isoformat()} from `{STATE_FILE}` and `access-failures.json`; re-render with "
        f"`corpus-drift-report --config _meta/corpus.yml`. This file replaces the "
        f"`Source changed:`, `Group drifted:` and `Access failure:` issues a run used to "
        f"file (corpus-toolkit ADR 0015). It states what a fetch observed and never why.",
        "",
        "## Last run",
        "",
    ]
    if not lr:
        lines += ["No drift run has written state yet.", ""]
    else:
        red = lr.get("red_reasons") or []
        verdict = ("**RED** — the run could not do its job: " + "; ".join(red)) if red \
            else ("green for the sources it checked — but it was a LIMITED run, not a full one"
                  if lr.get("limit") else "green — the run compared what it set out to compare")
        scope = ", ".join(lr.get("groups_in_scope") or []) or "(nothing in scope)"
        asked = lr.get("group_filter")
        t = lr.get("totals") or {}
        not_comparable_now = (t.get("unreadable_json", 0) + t.get("watch_path_missing", 0)
                              + t.get("archive_unreadable", 0))
        lines += [
            f"- **Date**: {run_date} · **toolkit**: {lr.get('toolkit_version', 'unknown')}",
            *([f"- **LIMITED RUN**: {describe_limit(lr['limit'], markdown=True)}. This was not a full "
               f"run: the sources it did not check are shown below as last recorded, "
               f"not as observed today."] if lr.get("limit") else []),
            f"- **Verdict**: {verdict}",
            f"- **Scope**: {scope}" + (f" (asked for: {', '.join(asked)})" if asked else ""),
            f"- **This run**: {t.get('total', 0)} in scope · {t.get('changed', 0)} changed · "
            f"{t.get('unchanged', 0)} unchanged · {t.get('seeded', 0)} seeded · "
            f"{t.get('accepted', 0)} baselines accepted · {t.get('fetch_failed', 0)} fetch "
            f"failed · {not_comparable_now} not comparable"
            + (f" · {t['rate_limited']} rate-limited" if t.get("rate_limited") else "")
            + (f" · {t['identical_page']} one page for many documents"
               if t.get("identical_page") else ""),
            *([f"- **Rate-limited, not checked**: " + ", ".join(
                f"{h}: {n}" for h, n in sorted(lr["rate_limited_hosts"].items()))
               + ". The host throttled the run (HTTP 429, or 503 with `Retry-After`) past "
                 "the retries, so these sources were not checked; nothing is known about "
                 "them."] if lr.get("rate_limited_hosts") else []),
            *([f"- **One page for many documents, not checked**: " + "; ".join(
                f"{p['sources']} sources got page `{p['page'][:12]}…`, such as {p['example']}"
                for p in lr["identical_pages"])
               + ". That page is the new version of none of them, so nothing is known about "
                 "whether they changed. They are listed under Access failures."]
              if lr.get("identical_pages") else []),
            "",
        ]
    lines += [
        f"## Changed since baseline ({len(changed)})",
        "",
        "Upstream serves something different from the hash this corpus's manifest records. "
        "A source stays here until it is re-ingested and re-seeded, or its baseline is "
        "accepted with `--record-baseline=refresh`. The date is when the change was first "
        "observed against the current baseline.",
        "",
    ]
    lines += _table(["group", "id", "since", "was", "now", "url"],
                    [[r.group, f"`{r.id}`",
                      (r.first_changed_at or r.observed_at)
                      + (f" (not re-checked {r.held_rate_limited_at}: host rate-limited the "
                         f"run)" if r.held_rate_limited_at else "")
                      + (f" (not re-checked {r.held_identical_page_at}: its address returned one "
                         f"page for many documents)" if r.held_identical_page_at else ""),
                      f"`{r.old[:12]}…`", f"`{r.new[:12]}…`", r.url] for r in changed])

    # ADR 0010: every compared source in the group changed. Computed over the state's
    # last observations, group by group. Compared = changed + unchanged, without the held records:
    # the run that held them compared nothing there, and it kept no `unchanged` record beside them.
    by_group: dict[str, dict] = {}
    for r in recs:
        g = by_group.setdefault(r.group, {"total": 0, "changed": 0, "unchanged": 0,
                                          "fetch_failed": 0, "no_baseline": 0, "other": 0})
        g["total"] += 1
        g[r.outcome if r.outcome in g else "other"] += 1
    # A group a `--limit` run cut is not assessed: its observations are a sample of it.
    cut = set((lr.get("limit") or {}).get("unchecked_groups") or [])
    held = Counter(r.group for r in recs if any(getattr(r, f) for f in HELD_BY.values()))
    together = [(g, c["changed"] - held[g], c["total"]) for g, c in sorted(by_group.items())
                if c["changed"] - held[g] > 1 and c["unchanged"] == 0 and g not in cut]
    lines += [
        f"## Groups whose every compared source changed ({len(together)})",
        "",
        "Correlation, not cause (ADR 0010): the sources changed together, and this report "
        "asserts nothing about why. A whole group moving at once has been a template edit, "
        "a set of URLs that stopped serving what they did, and a manifest whose baselines "
        "had never been recorded.",
        "",
    ]
    lines += _table(["group", "changed of compared", "in group"],
                    [[g, f"{n} of {n}", total] for g, n, total in together])
    if cut:
        lines += ["Groups **not assessed** because the last run's `--limit` left some of their "
                  "sources unchecked: " + ", ".join(f"`{g}`" for g in sorted(cut)) + ".", ""]

    esc_keys = {(e.group, e.id) for e in escalations}
    one_page = {_key(r) for r in recs if r.outcome == "identical_page" or r.held_identical_page_at}
    acc_rows = []
    for k, rec in sorted(access.items()):
        elapsed = (today - date.fromisoformat(rec.first_failed_at)).days
        acc_rows.append([rec.group, f"`{rec.id}`", rec.consecutive_failures,
                         f"{rec.first_failed_at} ({elapsed}d)",
                         ", ".join(filter(None, [
                             "**escalated**" if k in esc_keys else "",
                             "one page for many documents" if k in one_page else ""]))])
    lines += [
        f"## Access failures ({len(access)}, {len(escalations)} escalated)",
        "",
        f"Our fetches of these sources have been failing. A source is **escalated** after "
        f"{escalate_runs} consecutive failed runs or {escalate_days} elapsed days since the "
        f"streak began, whichever comes first (ADR 0013). This is a fact about our access: "
        f"the tool cannot tell a block from a page that moved, and does not guess."
        + (" Where the last column says \"one page for many documents\", the address did answer, "
           "with a page that is not its document; that counts as a failed fetch."
           if one_page & set(access) else ""),
        "",
    ]
    lines += _table(["group", "id", "consecutive failed runs", "failing since", ""], acc_rows)

    lines += [f"## Seeded this run ({len(seeded_now)})", "",
              "Sources that had no recorded baseline; the run recorded what upstream served "
              "so the next run can compare. They were not compared this run.", ""]
    lines += _table(["group", "id", "baseline now"],
                    [[r.group, f"`{r.id}`", f"`{r.new[:12]}…`"] for r in seeded_now])
    if accepted_now:
        lines += [f"## Baselines accepted this run ({len(accepted_now)})", "",
                  "The operator ran `--record-baseline=refresh`: the observed value is now "
                  "the baseline, without re-ingesting.", ""]
        lines += _table(["group", "id", "baseline now"],
                        [[r.group, f"`{r.id}`", f"`{r.old[:12]}…`"] for r in accepted_now])
    if uncompared or no_baseline:
        lines += [f"## Not comparable ({len(uncompared) + len(no_baseline)})", "",
                  "Fetched, but not compared: a `watch`-declared source whose body is not "
                  "JSON or lacks a declared path, a `zip`-format source whose archive did "
                  "not hold exactly one member, or a source still without a baseline.", ""]
        lines += _table(["group", "id", "why"],
                        [[r.group, f"`{r.id}`", r.outcome] for r in uncompared + no_baseline])
    if limited:
        # By HOST, derived from each record's url: a run that lost most of one publisher
        # should read as one line, not 776 rows (corpus-toolkit#224).
        by_host: dict[str, dict] = {}
        for r in limited:
            h = by_host.setdefault(urlsplit(r.url).hostname or "(unknown)",
                                   {"n": 0, "groups": set()})
            h["n"] += 1
            h["groups"].add(r.group)
        lines += [f"## Rate-limited ({len(limited)})", "",
                  "The host throttled the run (HTTP 429, or 503 with `Retry-After`) past the "
                  "retries, or had already refused it, so these sources were NOT checked on "
                  "their last run. That is a fact about our request rate, not about the "
                  "source: nothing is known about whether it changed, and it is not withdrawn. "
                  "Tune `drift_pacing:` in `_meta/corpus.yml`.", ""]
        lines += _table(["host", "sources", "groups"],
                        [[h, c["n"], ", ".join(sorted(c["groups"]))]
                         for h, c in sorted(by_host.items(), key=lambda kv: (-kv[1]["n"], kv[0]))])
    lines += ["## By group", ""]
    lines += _table(["group", "sources", "changed", "unchanged", "fetch failed", "no baseline", "other"],
                    [[g, c["total"], c["changed"], c["unchanged"], c["fetch_failed"],
                      c["no_baseline"], c["other"]] for g, c in sorted(by_group.items())])
    return "\n".join(lines).rstrip("\n") + "\n"


def write_report(root: Path, text: str) -> Path:
    path = root / REPORT_FILE
    path.write_text(text, encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True, help="path to _meta/corpus.yml")
    ap.add_argument("--check", action="store_true",
                    help="exit 1 if DRIFT.md differs from what the state files render to")
    args = ap.parse_args(argv)
    # Imported here: `changes` imports this module, and the thresholds live there.
    from corpus_toolkit.sources import changes
    config = config_mod.load(args.config)
    root = config.root
    state = load_drift_state(root)
    access = changes._load_access_failures(config)
    today = changes._utcnow_date()
    text = render_drift_md(state, access, changes._access_failure_escalations(access, today),
                           load_last_run(root), escalate_runs=changes.ACCESS_FAILURE_ESCALATE_RUNS,
                           escalate_days=changes.ACCESS_FAILURE_ESCALATE_DAYS, today=today)
    if args.check:
        current = (root / REPORT_FILE).read_text(encoding="utf-8") if (root / REPORT_FILE).exists() else ""
        # The render date line is the only thing that legitimately differs.
        strip = lambda s: "\n".join(l for l in s.splitlines() if not l.startswith("**Generated by"))
        if strip(current) != strip(text):
            print(f"{REPORT_FILE} is stale; re-run corpus-drift-report --config {args.config}",
                  file=sys.stderr)
            return 1
        print(f"{REPORT_FILE} is current")
        return 0
    write_report(root, text)
    print(f"wrote {REPORT_FILE}: {sum(1 for r in state.values() if r.outcome == 'changed')} "
          f"changed since baseline, {len(access)} access failure(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
