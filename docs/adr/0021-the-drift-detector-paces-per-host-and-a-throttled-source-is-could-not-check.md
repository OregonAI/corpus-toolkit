# ADR-0021 — The drift detector paces per host, and a throttled source is "could not check"

**Status:** proposed, **AWAITING OWNER CONFIRMATION** · **Date:** 2026-12-03 · extends [ADR-0013](0013-a-persistent-access-failure-escalates-on-runs-or-days.md) (what a streak counts) · decided during an unattended build (corpus-toolkit#224); the defaults below are the owner's to change.

## Context

oregon-counties drift run 46878032771 (2026-12-02): the first 19 Multnomah sources fetched, the 20th changed, and every later one was refused. The log has 785 `429 Too Many Requests` lines, 776 on `multco.us` and 9 on `ecode360.com`. That was over the 20% systemic line, so the run went red with nothing wrong at the publisher (6 of 6 URLs answered 200 from another network the next day). The detector's `changes.fetch` requested sources back to back, with no interval, no 429 handling and no `Retry-After` reading. The ingest fetcher (`fetch.Fetcher`) already had all three, and ADR-0016 / `fetch.py` keep the detector's transport separate on purpose, so none of it reached the detector.

Two things were wrong. The detector provoked the throttle. And it then reported the throttle as `fetch_failed`, so the run summary said "systemic fetch failure (an outage or a block)", which is not what happened.

## Decision

**Pacing.** `corpus_toolkit.sources.pacing.HostPacer` wraps the detector's HTTP call. Request starts to one host are at least `min_interval` apart (default **1 s**), per host: each host keeps its own last-request time. Overridable in `_meta/corpus.yml`:

```yaml
drift_pacing:
  min_interval: 1.0          # seconds between request starts to one host
  hosts: {multco.us: 3.0}    # per-host override; 0 turns pacing off for that host
  max_retries: 3             # retries per source after a 429
  host_budget: 300           # seconds of waiting per host per run
```

Validated at load like the repo's other config (unknown keys, non-numbers, negatives, bools and malformed host names fail by name).

**429, and 503 carrying `Retry-After`,** are retried at most `max_retries` times. `Retry-After` is honoured in seconds and HTTP-date form. With none, the wait backs off 5, 10, 20, 40, 60 s (capped). A retry is **never sooner than the first backoff step (5 s) or the host's current interval**, so `Retry-After: 0` or a date already past cannot make the retries burst. A `Retry-After` longer than 120 s is neither truncated nor waited out (retrying early is what the host asked us not to do): the host is given up on for the run. A bare 503, a 500 and every other status are unchanged. `Retry-After` is logged when present.

**The slowdown, and the bound on it.** A throttled source doubles its host's interval once (not once per retry; cap 30 s); each source that then answers cleanly halves it back toward the configured interval. Every second a run waits on one host **beyond its configured interval**, whether a retry wait or pacing at the raised interval, is charged to one `host_budget` (default 300 s). A wait that would pass the budget is not made: the host is exhausted. A host is also exhausted when it asks for more than the cap or two sources in a row run out of retries. This is the simplest mechanism that bounds the run: one counter per host, no separate run-level clock. Per host a run adds at most `(sources - 1) x interval + host_budget`; hosts are summed because the detector is sequential. The run prints that figure for its own scope on the `PACING:` line.

**Hosts.** Names are compared lower-case, without a trailing dot, in IDNA form, taken from the URL the manifest names. A `hosts:` entry for a domain also covers its subdomains (`multco.us` paces `www.multco.us`); the most specific entry wins. A redirect is followed inside the HTTP client, so a 429 from a redirect target is blamed on, and paces, the host we asked; the target's own interval is not applied.

**Exhausted host.** Its remaining sources are not requested.

**Outcome.** A source the host still refuses, or that was skipped, is outcome `rate_limited`: could not check. Never `changed`, never gone, never `fetch_failed`, and never baselined or seeded. A source recorded `changed` by an earlier run keeps that record (hashes, `first_changed_at`, `observed_at`, `last_checked_at`) and gains `held_rate_limited_at`; DRIFT.md keeps it in the changed list marked "not re-checked". Nothing known is lost because a host throttled. (`fetch_failed` still overwrites a prior `changed` record, as before; that is the same loss and is not changed here.) Every other `rate_limited` source is replaced by an empty `rate_limited` record, and its `last_checked_at` advances: the run reached it, so `--limit` rotation moves on rather than re-picking the throttled sources first. The run prints and annotates `rate-limited by <host>: N source(s) (longest Retry-After: Ns)`; `source-outcomes.json` gains a `rate_limited` count in `totals` and per group, `drift-state.json` records the outcome and `last_run.rate_limited_hosts`, and `DRIFT.md` gets a by-host section. The new keys appear only on a run that had a rate-limited source, so every other run writes the same bytes as before, and a v1.38.0 state file loads unchanged.

**The red line.** Rate-limited sources **count toward the 20% line together with fetch failures**: a run that left more than 20% of its sources unchecked is not clean, whoever's fault it is. What changes is the reason: it reads "rate-limited by multco.us: 776 source(s) ... over 20% of the run could not be checked", and "systemic fetch failure" is printed only when real failures alone are over 20% (in which case the throttle is not blamed for the 20%). Below 20% the run stays green with a `::warning`. `--strict` fails on a rate-limited source, as it does on any fetch that did not complete, with its own reason ("rate-limited under --strict"), not "a fetch failed".

**Access-failure streaks** (ADR-0013) are **held** for a rate-limited source: neither advanced nor cleared. The run learned nothing about the source, so escalating it for our request rate would be wrong, and clearing a real streak would forget it.

## Consequences

* A run costs more wall time: sources are fetched in manifest order, one at a time, so the interval is paid wherever consecutive sources share a host and the response came back faster than the interval. Bound, per host, `(sources - 1) x interval + host_budget` (response times not included). With the defaults and the September checkouts: oregon-counties, 3,447 sources on 32 hosts, 3,415 s of gaps + 32 x 300 s = 13,015 s (217 min); executive-regulatory-frameworks, 8,105 sources on 7 hosts (6,614 on `secure.sos.state.or.us`), 8,098 s + 7 x 300 s = 10,198 s (170 min). The gap term is a ceiling: it is paid only between consecutive same-host sources. A corpus can lower `min_interval`, or raise it per host. The reusable workflow sets no `timeout-minutes`, so GitHub's 360 min applies; the bound plus the publishers' response time must stay under it, and a job that hits it loses the run's state.
* The detector is single-threaded, so one host's wait also delays the next source on another host. Interleaving hosts, or a small worker pool, would remove nearly all of the added time; it is not done here.
* Pacing is by the host of the URL the manifest names; see **Hosts** above for redirects.
* A stubborn host costs at most `host_budget` seconds of waiting beyond its interval plus a few requests, then nothing.
* A corpus sees this only after a release and the `v1` tag moves.
* `changes.fetch` can now raise `pacing.RateLimited`, a plain `Exception` and not an `httpx.HTTPError`. Whether it should subclass the latter is open.
* Open for the owner: the default interval; whether a host that throttles every run but stays under 20% should escalate (today its sources are held, never escalated by this change); giving a host up when `Retry-After` exceeds the cap; `--strict` failing on throttles.
* Reversible: stop calling `pacing.HostPacer` from `changes.fetch` and the outcome vanishes; nothing recorded becomes unreadable.
