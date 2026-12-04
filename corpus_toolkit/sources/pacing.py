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
    the gap). Hosts do not share an interval: each keeps its own last-request time.
  * 429, and 503 that carries `Retry-After`, are "slow down", not "gone". `Retry-After` is
    honoured in seconds or HTTP-date form; with none (or an unreadable one) the wait backs off
    exponentially. A `Retry-After` longer than `RETRY_AFTER_CAP` is not waited out and not
    truncated (retrying early is exactly what the host asked us not to do): the host is given
    up on for the run.
  * Retries are bounded (`max_retries` per source) and so is the total time spent waiting on
    one host (`host_budget`). A host that spends its budget, asks for more than the cap, or
    leaves `GIVE_UP_AFTER` sources in a row out of retries is EXHAUSTED: its remaining sources
    raise `RateLimited(skipped=True)` WITHOUT a request.
  * Every 429 doubles that host's interval for the rest of the run (to a cap), so the next
    sources are not each sent into the same wall.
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


@dataclasses.dataclass(frozen=True)
class Pacing:
    min_interval: float = DEFAULT_MIN_INTERVAL
    hosts: dict = dataclasses.field(default_factory=dict)
    max_retries: int = DEFAULT_MAX_RETRIES
    host_budget: float = DEFAULT_HOST_BUDGET

    def interval_for(self, host: str) -> float:
        return self.hosts.get(host.lower(), self.min_interval)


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
        key = str(name).strip().lower()
        if not isinstance(name, str) or not key or any(c in key for c in "/:@ ?#"):
            raise ValueError(f"drift_pacing.hosts: {name!r} must be a bare hostname "
                             f"(no scheme, port or path)")
        if key in hosts:
            raise ValueError(f"drift_pacing.hosts: {key} is listed twice (host names are "
                             f"case-insensitive)")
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
    __slots__ = ("last", "interval", "spent", "strikes", "exhausted", "last_status",
                 "last_retry_after", "max_retry_after")

    def __init__(self, interval):
        self.last = None
        self.interval = interval
        self.spent = 0.0
        self.strikes = 0
        self.exhausted = False
        self.last_status = None
        self.last_retry_after = None
        self.max_retry_after = None


def host_of(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower()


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
        st = self._hosts.get(host)
        if st is None:
            st = self._hosts[host] = _Host(self.config.interval_for(host))
        return st

    def interval(self, host: str) -> float:
        return self._host(host.lower()).interval

    def exhausted(self, host: str) -> bool:
        return self._host(host.lower()).exhausted

    def retry_after_seen(self, host: str) -> float | None:
        return self._host(host.lower()).max_retry_after

    def _pace(self, st: _Host) -> None:
        if st.last is not None:
            wait = st.interval - (self._clock() - st.last)
            if wait > 0:
                self._sleep(wait)
        st.last = self._clock()

    def get(self, url: str, send: Callable[[str], object]):
        """`send(url)` through this host's pacing; returns its response, or raises
        `RateLimited`. Anything that is not a 429 / 503-with-Retry-After is returned as is."""
        host = host_of(url)
        st = self._host(host)
        if st.exhausted:
            raise RateLimited(host, st.last_status, st.last_retry_after, skipped=True)
        attempt = 0
        while True:
            self._pace(st)
            resp = send(url)
            code = resp.status_code
            raw = resp.headers.get("Retry-After")
            if not (code == 429 or (code == 503 and raw is not None)):
                st.strikes = 0
                return resp
            ra = parse_retry_after(raw, self._wall())
            st.last_status, st.last_retry_after = code, ra
            if ra is not None:
                st.max_retry_after = max(st.max_retry_after or 0.0, ra)
            self._log(f"    {code} from {host}; "
                      + (f"Retry-After: {raw.strip()}" if raw is not None and ra is not None
                         else f"Retry-After unreadable ({raw!r})" if raw is not None
                         else "no Retry-After"))
            st.interval = min(max(st.interval * 2, st.interval, 1.0), ADAPTIVE_INTERVAL_CAP)
            if ra is not None and ra > RETRY_AFTER_CAP:
                st.exhausted = True
                self._log(f"    {host}: Retry-After {ra:g}s is over the {RETRY_AFTER_CAP:g}s "
                          f"cap; giving the host up for this run")
                raise RateLimited(host, code, ra)
            if attempt >= self.config.max_retries:
                st.strikes += 1
                if st.strikes >= GIVE_UP_AFTER:
                    st.exhausted = True
                    self._log(f"    {host}: {st.strikes} sources in a row out of retries; "
                              f"giving the host up for this run")
                raise RateLimited(host, code, ra)
            wait = ra if ra is not None else min(BACKOFF_BASE * 2 ** attempt, BACKOFF_CAP)
            if st.spent + wait > self.config.host_budget:
                st.exhausted = True
                self._log(f"    {host}: waiting budget of {self.config.host_budget:g}s spent; "
                          f"giving the host up for this run")
                raise RateLimited(host, code, ra)
            self._sleep(wait)
            st.spent += wait
            st.last = None   # the wait already is the gap; do not pace on top of it
            attempt += 1
