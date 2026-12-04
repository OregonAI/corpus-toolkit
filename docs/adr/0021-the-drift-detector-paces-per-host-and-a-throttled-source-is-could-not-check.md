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

**429, and 503 carrying `Retry-After`,** are retried at most `max_retries` times. `Retry-After` is honoured in seconds and HTTP-date form. With none, the wait backs off 5, 10, 20, 40, 60 s (capped). A `Retry-After` longer than 120 s is neither truncated nor waited out (retrying early is what the host asked us not to do): the host is given up on for the run. Total waiting per host is bounded by `host_budget`, and a host that leaves two sources in a row out of retries is also given up on. Every 429 doubles that host's interval for the rest of the run (cap 30 s). A bare 503, a 500 and every other status are unchanged. `Retry-After` is logged when present.

**Exhausted host.** Its remaining sources are not requested.

**Outcome.** A source the host still refuses, or that was skipped, is outcome `rate_limited`: could not check. Never `changed`, never gone, never `fetch_failed`, and never baselined or seeded. The run prints and annotates `rate-limited by <host>: N source(s) (longest Retry-After: Ns)`; `source-outcomes.json` gains a `rate_limited` count in `totals` and per group, `drift-state.json` records the outcome and `last_run.rate_limited_hosts`, and `DRIFT.md` gets a by-host section. The new keys appear only on a run that had a rate-limited source, so every other run writes the same bytes as before, and a v1.38.0 state file loads unchanged.

**The red line.** Rate-limited sources **count toward the 20% line together with fetch failures**: a run that left more than 20% of its sources unchecked is not clean, whoever's fault it is. What changes is the reason: it reads "rate-limited by multco.us: 776 source(s) ... over 20% of the run could not be checked", and "systemic fetch failure" is printed only when real failures alone are over 20%. Below 20% the run stays green with a `::warning`. `--strict` fails on a rate-limited source, as it does on any fetch that did not complete.

**Access-failure streaks** (ADR-0013) are **held** for a rate-limited source: neither advanced nor cleared. The run learned nothing about the source, so escalating it for our request rate would be wrong, and clearing a real streak would forget it.

## Consequences

* A run costs more wall time: sources are fetched in manifest order, one at a time, so the interval is paid wherever consecutive sources share a host and the response came back faster than the interval. Bound: at most N x `min_interval`. For 3,447 sources at 1 s, at most 57 min; with ~0.4 s responses and the largest host (~800 sources) consecutive, about 8 min on that host. A corpus can lower `min_interval`, or raise it per host.
* The detector is single-threaded, so one host's wait also delays the next source on another host. Interleaving hosts, or a small worker pool, would remove nearly all of the added time; it is not done here.
* Pacing is by the request URL's host. A redirect to another host (multco.us <-> www.multco.us) is followed inside the HTTP client and is not paced separately.
* A stubborn host costs at most `host_budget` seconds of waiting plus a few requests, then nothing.
* A corpus sees this only after a release and the `v1` tag moves.
* Reversible: drop `drift_pacing.py` use from `changes.fetch` and the outcome vanishes; nothing recorded becomes unreadable.
