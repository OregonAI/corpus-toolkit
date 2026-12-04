"""Per-host pacing and rate-limit handling for the drift detector (corpus-toolkit#224).

oregon-counties drift run 2026-12-02: the detector fetched sources one after another with no
pause, 20 Multnomah sources were answered and the remaining 776 on `multco.us` (plus 9 on
`ecode360.com`) were refused with 429. The run went red as a "systemic fetch failure" with
nothing wrong at the publisher.

WHAT THIS ADDS, AND WHAT IT DELIBERATELY DOES NOT DUPLICATE. `fetch.Fetcher` (the INGEST
fetcher, ADR-0016) already has a per-host `min_interval`, a 429 backoff and `Retry-After`
handling. The drift detector keeps its own transport on purpose (its User-Agent token is what
robots.txt is matched on; see `fetch.py`), so it never had any of it. This module is the drift
detector's equivalent, kept small: it wraps a `send(url) -> httpx.Response` callable and knows
nothing about HTTP clients, hashing or manifests. `Fetcher`'s own constants and 120 s
`Retry-After` ceiling are mirrored here, not shared, because the two fetchers' defaults differ
(2 s ingest interval, a long one-off crawl, versus a sweep of thousands of sources).

THE RULES.
  * A minimum interval between request STARTS to one host (so a slow response counts towards
    the gap). Hosts do not share an interval: each keeps its own last-request time. A host is
    its NORMALISED name (lower case, no trailing dot, IDNA), taken from the URL REQUESTED: a
    redirect is followed inside the HTTP client, so a 429 from a redirect target is blamed on,
    and paces, the host we asked. A `hosts:` override for a domain covers its subdomains; the
    most specific entry wins.
  * 429, and 503 that carries `Retry-After`, are "slow down", not "gone". `Retry-After` is
    honoured in seconds or HTTP-date form; with none (or an unreadable one) the wait backs off
    exponentially. A retry is NEVER sooner than the first backoff step or the host's current
    interval, so `Retry-After: 0` or a date in the past is not a burst. A `Retry-After` longer
    than `RETRY_AFTER_CAP` is not waited out and not truncated (retrying early is exactly what
    the host asked us not to do): the host is given up on for the run.
  * A throttled source raises its host's interval once (doubling, to a cap); each source that
    then answers cleanly halves it back toward the configured interval.
  * THE BOUND. Everything a run waits on one host beyond its configured interval (every retry
    wait, and every second of pacing above the configured interval) is charged to one
    `host_budget`. A wait that would pass the budget is not made: the host is EXHAUSTED and its
    remaining sources raise `RateLimited(skipped=True)` WITHOUT a request. So the waiting a run
    adds is at most, per host, `(requests - 1) x interval + host_budget` (response times not
    included): `worst_case_seconds` computes it and the run prints it.
  * Retries are bounded (`max_retries` per source). A host that asks for more than the cap, or
    leaves `GIVE_UP_AFTER` sources in a row out of retries, is also EXHAUSTED.
  * Anything else (404, 500, a bare 503) passes through to the caller untouched.
"""
from __future__ import annotations

import dataclasses
import datetime
import email.utils
import math
import time
import urllib.parse
from typing import Callable

DEFAULT_MIN_INTERVAL = 1.0      # seconds between request starts to one host
DEFAULT_MAX_RETRIES = 3         # retries per source after the first request
DEFAULT_HOST_BUDGET = 300.0     # seconds of Retry-After/backoff waiting per host per run
BACKOFF_BASE = 5.0              # first backoff when the host gives no Retry-After
BACKOFF_CAP = 60.0
RETRY_AFTER_CAP = 120.0         # the longest Retry-After we will sit out
ADAPTIVE_INTERVAL_CAP = 30.0    # the most a 429 slows a host's interval to
GIVE_UP_AFTER = 2               # sources in a row that run out of retries, then stop asking
MAX_CONFIGURED_INTERVAL = 3600.0

_KEYS = ("min_interval", "hosts", "max_retries", "host_budget")


def normalise_host(host: str) -> str:
    """Lower case, no trailing dot, IDNA (A-label) form: the one spelling a host is keyed by."""
    h = host.strip().lower().rstrip(".")
    try:
        return h.encode("idna").decode("ascii")
    except UnicodeError:
        return h


@dataclasses.dataclass(frozen=True)
class Pacing:
    min_interval: float = DEFAULT_MIN_INTERVAL
    hosts: dict = dataclasses.field(default_factory=dict)
    max_retries: int = DEFAULT_MAX_RETRIES
    host_budget: float = DEFAULT_HOST_BUDGET

    def __post_init__(self):
        object.__setattr__(self, "hosts", {normalise_host(h): v for h, v in self.hosts.items()})

    def interval_for(self, host: str) -> float:
        """The configured interval for `host`: the most specific `hosts:` entry that names it
        or a parent domain (`multco.us` covers `www.multco.us`), else `min_interval`."""
        labels = normalise_host(host).split(".")
        for i in range(len(labels)):
            hit = self.hosts.get(".".join(labels[i:]))
            if hit is not None:
                return hit
        return self.min_interval


def _seconds(value, where: str, *, cap: float = MAX_CONFIGURED_INTERVAL) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{where}: must be a number of seconds, got {value!r}")
    if not math.isfinite(value) or value < 0 or value > cap:
        raise ValueError(f"{where}: must be between 0 and {cap:g} seconds, got {value!r}")
    return float(value)


def validated_pacing(raw) -> Pacing:
    """Parse and CHECK `drift_pacing` from `_meta/corpus.yml`, loudly, at load.

    A misspelt key or a string where a number belongs would otherwise be a silent no-op, and
    a silent no-op here is a run that hammers a host while the config says it is paced.
    """
    if raw is None:
        return Pacing()
    if not isinstance(raw, dict):
        raise ValueError(f"drift_pacing must be a mapping ({', '.join(_KEYS)}), got "
                         f"{type(raw).__name__}: {raw!r}")
    unknown = sorted(str(k) for k in raw if k not in _KEYS)
    if unknown:
        raise ValueError(f"drift_pacing: unknown key(s) {', '.join(unknown)}; "
                         f"known keys are {', '.join(_KEYS)}")
    interval = (_seconds(raw["min_interval"], "drift_pacing.min_interval")
                if "min_interval" in raw else DEFAULT_MIN_INTERVAL)
    budget = (_seconds(raw["host_budget"], "drift_pacing.host_budget")
              if "host_budget" in raw else DEFAULT_HOST_BUDGET)
    retries = raw.get("max_retries", DEFAULT_MAX_RETRIES)
    if isinstance(retries, bool) or not isinstance(retries, int) or not 0 <= retries <= 20:
        raise ValueError(f"drift_pacing.max_retries: must be a whole number from 0 to 20, "
                         f"got {retries!r}")
    hosts_raw = raw.get("hosts", {})
    if hosts_raw is None:
        hosts_raw = {}
    if not isinstance(hosts_raw, dict):
        raise ValueError(f"drift_pacing.hosts: must be a mapping of hostname to seconds, got "
                         f"{type(hosts_raw).__name__}")
    hosts: dict[str, float] = {}
    for name, value in hosts_raw.items():
        key = normalise_host(str(name))
        if not isinstance(name, str) or not key or any(c in key for c in "/:@ ?#"):
            raise ValueError(f"drift_pacing.hosts: {name!r} must be a bare hostname "
                             f"(no scheme, port or path)")
        if key in hosts:
            raise ValueError(f"drift_pacing.hosts: {key} is listed twice (host names are "
                             f"compared lower-case, without a trailing dot, in IDNA form)")
        hosts[key] = _seconds(value, f"drift_pacing.hosts[{name}]")
    return Pacing(min_interval=interval, hosts=hosts, max_retries=retries, host_budget=budget)


def parse_retry_after(value, now_wall: float) -> float | None:
    """`Retry-After` as seconds from now, or None when absent or unreadable.

    Both RFC 9110 forms: delta-seconds and an HTTP-date (a past date means "now": 0).
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return None
        if when is None:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=datetime.timezone.utc)
        return max(0.0, when.timestamp() - now_wall)
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


class RateLimited(Exception):
    """A source could not be checked because its host throttled us (429, or 503 with
    `Retry-After`) past the retries, or because the host had already been given up on.

    NOT a plain fetch failure and NOT an HTTP status error: nothing was learned about the
    source. `skipped` is True when no request was made for it at all.
    """

    def __init__(self, host: str, status: int | None, retry_after: float | None = None,
                 *, skipped: bool = False):
        self.host, self.status, self.retry_after, self.skipped = host, status, retry_after, skipped
        what = "skipped without a request (host already refused us)" if skipped \
            else f"HTTP {status} after retries"
        ra = f", Retry-After: {retry_after:g}s" if retry_after is not None else ""
        super().__init__(f"rate-limited by {host}: {what}{ra}")


class _Host:
    __slots__ = ("last", "interval", "base", "spent", "strikes", "exhausted", "last_status",
                 "last_retry_after", "max_retry_after")

    def __init__(self, base):
        self.last = None
        self.base = base          # the configured interval; the interval decays back to it
        self.interval = base
        self.spent = 0.0          # waiting charged to host_budget
        self.strikes = 0
        self.exhausted = False
        self.last_status = None
        self.last_retry_after = None
        self.max_retry_after = None


def host_of(url: str) -> str:
    try:
        return normalise_host(urllib.parse.urlsplit(url).hostname or "")
    except ValueError:
        return ""


def worst_case_seconds(config: Pacing, host_counts: dict[str, int]) -> float:
    """The most waiting a run can ADD, from the config and the sources per host.

    Per host: `(requests - 1)` gaps of its configured interval, plus `host_budget` for all the
    retry waiting and slowdown it can cause. Response times are not included (they are the
    publisher's, not ours). Hosts are summed because the detector is sequential. Keys are
    normalised, so `A.example` and `a.example.` are one host.
    """
    merged: dict[str, int] = {}
    for host, n in host_counts.items():
        key = normalise_host(host)
        merged[key] = merged.get(key, 0) + n
    return float(sum(max(n - 1, 0) * config.interval_for(h) + config.host_budget
                     for h, n in merged.items()))


class HostPacer:
    """Sequential, single-threaded. `clock`, `sleep` and `wall` are injectable so tests run
    with no waiting; production leaves them alone."""

    def __init__(self, config: Pacing | None = None, *,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep,
                 wall: Callable[[], float] = time.time,
                 log: Callable[[str], None] | None = None):
        self.config = config or Pacing()
        self._clock, self._sleep, self._wall = clock, sleep, wall
        self._log = log or (lambda msg: print(msg, flush=True))
        self._hosts: dict[str, _Host] = {}

    def _host(self, host: str) -> _Host:
        host = normalise_host(host)
        st = self._hosts.get(host)
        if st is None:
            st = self._hosts[host] = _Host(self.config.interval_for(host))
        return st

    def interval(self, host: str) -> float:
        return self._host(host).interval

    def exhausted(self, host: str) -> bool:
        return self._host(host).exhausted

    def spent(self, host: str) -> float:
        return self._host(host).spent

    def retry_after_seen(self, host: str) -> float | None:
        return self._host(host).max_retry_after

    def _exhaust(self, host: str, st: _Host, why: str) -> None:
        st.exhausted = True
        self._log(f"    {host}: {why}; giving the host up for this run")

    def _pace(self, host: str, st: _Host) -> bool:
        """Sleep out the interval; False (and the host exhausted) when the part of the sleep
        above the configured interval would pass the host's waiting budget."""
        if st.last is not None:
            elapsed = self._clock() - st.last
            wait = st.interval - elapsed
            if wait > 0:
                extra = wait - max(0.0, st.base - elapsed)
                if extra > 0 and st.spent + extra > self.config.host_budget:
                    self._exhaust(host, st, f"waiting budget of "
                                            f"{self.config.host_budget:g}s spent")
                    return False
                self._sleep(wait)
                st.spent += max(extra, 0.0)
        st.last = self._clock()
        return True

    def get(self, url: str, send: Callable[[str], object]):
        """`send(url)` through this host's pacing; returns its response, or raises
        `RateLimited`. Anything that is not a 429 / 503-with-Retry-After is returned as is."""
        host = host_of(url)
        st = self._host(host)
        if st.exhausted:
            raise RateLimited(host, st.last_status, st.last_retry_after, skipped=True)
        attempt = 0
        throttled = False
        while True:
            if not self._pace(host, st):
                raise RateLimited(host, st.last_status, st.last_retry_after, skipped=True)
            resp = send(url)
            code = resp.status_code
            raw = resp.headers.get("Retry-After")
            if not (code == 429 or (code == 503 and raw is not None)):
                st.strikes = 0
                if not throttled:   # a clean source, not one that needed a retry
                    st.interval = max(st.base, st.interval / 2)
                return resp
            ra = parse_retry_after(raw, self._wall())
            st.last_status, st.last_retry_after = code, ra
            if ra is not None:
                st.max_retry_after = max(st.max_retry_after or 0.0, ra)
            self._log(f"    {code} from {host}; "
                      + (f"Retry-After: {raw.strip()}" if raw is not None and ra is not None
                         else f"Retry-After unreadable ({raw!r})" if raw is not None
                         else "no Retry-After"))
            if not throttled:   # once per source, however many retries it takes
                throttled = True
                st.interval = max(st.base, min(max(st.interval * 2, 1.0),
                                               ADAPTIVE_INTERVAL_CAP))
            if ra is not None and ra > RETRY_AFTER_CAP:
                self._exhaust(host, st, f"Retry-After {ra:g}s is over the "
                                        f"{RETRY_AFTER_CAP:g}s cap")
                raise RateLimited(host, code, ra)
            if attempt >= self.config.max_retries:
                st.strikes += 1
                if st.strikes >= GIVE_UP_AFTER:
                    self._exhaust(host, st, f"{st.strikes} sources in a row out of retries")
                raise RateLimited(host, code, ra)
            # Never sooner than the first backoff step or the host's own (just raised)
            # interval: `Retry-After: 0`, or a date already past, is not a licence to burst.
            step = ra if ra is not None else min(BACKOFF_BASE * 2 ** attempt, BACKOFF_CAP)
            wait = max(step, BACKOFF_BASE, st.interval)
            if st.spent + wait > self.config.host_budget:
                self._exhaust(host, st, f"waiting budget of "
                                        f"{self.config.host_budget:g}s spent")
                raise RateLimited(host, code, ra)
            self._sleep(wait)
            st.spent += wait
            st.last = None   # the wait already is the gap; do not pace on top of it
            attempt += 1
