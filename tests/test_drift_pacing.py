"""Per-host pacing and rate-limit handling for the drift detector (corpus-toolkit#224).

oregon-counties drift run 2026-12-02: 20 Multnomah sources fetched, then 776 on `multco.us`
(and 9 on `ecode360.com`) were refused with 429, which turned the run red as a "systemic fetch
failure" with nothing wrong at the publisher. Everything here runs with a fake transport and a
fake clock: nothing sleeps, nothing touches the network.
"""
import datetime
import email.utils
import io
import json
import math
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_drift_reporting import _DriftRun  # noqa: E402 -- tests/ has no __init__

from corpus_toolkit import config as config_mod  # noqa: E402
from corpus_toolkit.sources import changes  # noqa: E402

try:  # each test then fails by itself, rather than the whole module failing to collect
    from corpus_toolkit.sources import pacing  # noqa: E402
except ImportError:  # pragma: no cover -- the pre-change tree
    pacing = None

WALL0 = 1_800_000_000.0  # an arbitrary fixed wall-clock instant


class FakeClock:
    """Monotonic clock whose `sleep` advances it, so waits are visible and free."""

    def __init__(self):
        self.t = 0.0
        self.sleeps: list[float] = []

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds

    def wall(self):
        return WALL0 + self.t


class FakeSite:
    """A scripted transport: `script[host]` is a list of responses, the last one repeats."""

    def __init__(self, clock, script, latency=0.0):
        self.clock, self.script, self.latency = clock, script, latency
        self.calls: list[tuple[float, str]] = []  # (clock at request, url)

    def __call__(self, url):
        host = httpx.URL(url).host
        self.calls.append((self.clock.t, url))
        self.clock.t += self.latency
        seq = self.script.get(host, [(200, {})])
        n = sum(1 for _, u in self.calls if httpx.URL(u).host == host)
        status, headers = seq[min(n, len(seq)) - 1]
        return httpx.Response(status, headers=headers, content=b"body")

    def hosts(self):
        return [httpx.URL(u).host for _, u in self.calls]


def make(clock, *, interval=1.0, hosts=None, retries=3, budget=300.0):
    cfg = pacing.Pacing(min_interval=interval, hosts=hosts or {}, max_retries=retries,
                        host_budget=budget)
    logs: list[str] = []
    p = pacing.HostPacer(cfg, clock=clock.now, sleep=clock.sleep, wall=clock.wall,
                         log=logs.append)
    return p, logs


def _need():
    assert pacing is not None, "corpus_toolkit.sources.pacing does not exist"


class PacingTest(unittest.TestCase):
    def setUp(self):
        _need()
        self.clock = FakeClock()

    def test_same_host_requests_are_at_least_the_interval_apart(self):
        site = FakeSite(self.clock, {}, latency=0.25)
        p, _ = make(self.clock, interval=1.0)
        for i in range(4):
            p.get(f"https://a.example/{i}", site)
        starts = [t for t, _ in site.calls]
        self.assertEqual(starts, [0.0, 1.0, 2.0, 3.0])  # latency counts toward the gap

    def test_a_slow_response_is_not_paid_for_twice(self):
        site = FakeSite(self.clock, {}, latency=3.0)
        p, _ = make(self.clock, interval=1.0)
        p.get("https://a.example/1", site)
        p.get("https://a.example/2", site)
        self.assertEqual(self.clock.sleeps, [])  # 3s response already exceeded the 1s gap

    def test_different_hosts_do_not_wait_on_each_other(self):
        site = FakeSite(self.clock, {})
        p, _ = make(self.clock, interval=5.0)
        for url in ("https://a.example/1", "https://b.example/1", "https://c.example/1"):
            p.get(url, site)
        self.assertEqual(self.clock.sleeps, [])
        # ... and a host's interval runs from ITS last request, not the last request overall
        p.get("https://a.example/2", site)
        self.assertEqual(self.clock.sleeps, [5.0])

    def test_interleaved_hosts_each_keep_their_own_gap(self):
        site = FakeSite(self.clock, {}, latency=1.0)
        p, _ = make(self.clock, interval=3.0)
        for url in ("https://a.example/1", "https://b.example/1",
                    "https://a.example/2", "https://b.example/2"):
            p.get(url, site)
        starts = {u: t for t, u in site.calls}
        self.assertEqual(starts["https://a.example/1"], 0.0)
        self.assertEqual(starts["https://b.example/1"], 1.0)   # no wait for a.example
        self.assertEqual(starts["https://a.example/2"], 3.0)   # its own 3s since t=0
        self.assertEqual(starts["https://b.example/2"], 4.0)   # its own 3s since t=1

    def test_per_host_override_beats_the_default_and_zero_disables(self):
        site = FakeSite(self.clock, {})
        p, _ = make(self.clock, interval=1.0, hosts={"slow.example": 10.0, "free.example": 0.0})
        for _ in range(2):
            p.get("https://slow.example/x", site)
        self.assertEqual(self.clock.sleeps, [10.0])
        for _ in range(3):
            p.get("https://free.example/x", site)
        self.assertEqual(self.clock.sleeps, [10.0])
        for _ in range(2):
            p.get("https://other.example/x", site)
        self.assertEqual(self.clock.sleeps, [10.0, 1.0])

    def test_host_matching_ignores_case_and_port(self):
        site = FakeSite(self.clock, {})
        p, _ = make(self.clock, interval=1.0, hosts={"slow.example": 10.0})
        p.get("https://SLOW.example:8443/a", site)
        p.get("https://slow.example/b", site)
        self.assertEqual(self.clock.sleeps, [10.0])

    def test_an_override_for_a_domain_covers_its_subdomains(self):
        # the documented example: `multco.us: 3.0` must pace www.multco.us (697 sources)
        cfg = pacing.Pacing(hosts={"multco.us": 3.0})
        self.assertEqual(cfg.interval_for("www.multco.us"), 3.0)
        self.assertEqual(cfg.interval_for("a.b.multco.us"), 3.0)
        self.assertEqual(cfg.interval_for("multco.us"), 3.0)
        self.assertEqual(cfg.interval_for("notmulco.us"), cfg.min_interval)  # label boundary
        self.assertEqual(cfg.interval_for("multco.us.evil.example"), cfg.min_interval)

    def test_the_most_specific_override_wins(self):
        cfg = pacing.Pacing(hosts={"multco.us": 3.0, "www.multco.us": 0.5, "us": 9.0})
        self.assertEqual(cfg.interval_for("www.multco.us"), 0.5)
        self.assertEqual(cfg.interval_for("api.multco.us"), 3.0)
        self.assertEqual(cfg.interval_for("example.us"), 9.0)

    def test_hosts_are_normalised_trailing_dot_case_and_idna(self):
        self.assertEqual(pacing.normalise_host("Example.GOV."), "example.gov")
        self.assertEqual(pacing.normalise_host("b\u00fccher.example"), "xn--bcher-kva.example")
        self.assertEqual(pacing.host_of("https://B\u00fccher.example:8443/x"),
                         "xn--bcher-kva.example")
        cfg = pacing.Pacing(hosts={"b\u00fccher.example": 4.0})
        self.assertEqual(cfg.interval_for("xn--bcher-kva.example."), 4.0)

    def test_a_trailing_dot_url_is_the_same_host_for_pacing(self):
        site = FakeSite(self.clock, {})
        p, _ = make(self.clock, interval=2.0)
        p.get("https://a.example./1", site)
        p.get("https://a.example/2", site)
        self.assertEqual(self.clock.sleeps, [2.0])

    def test_pacing_state_follows_the_host_that_was_requested_not_a_redirect_target(self):
        # `send` follows redirects inside the client, so the pacer never sees the target host:
        # a 429 from the target is blamed on, and exhausts, the host we asked.
        def send(url):
            return httpx.Response(429, headers={"Retry-After": "1"},
                                  request=httpx.Request("GET", "https://target.example/final"))
        p, _ = make(self.clock, retries=0)
        with self.assertRaises(pacing.RateLimited) as cm:
            p.get("https://www.multco.test/old", send)
        self.assertEqual(cm.exception.host, "www.multco.test")
        self.assertEqual(p.interval("target.example"), 1.0)   # untouched

    def test_a_run_with_no_429_is_only_paced(self):
        site = FakeSite(self.clock, {})
        p, logs = make(self.clock)
        resp = p.get("https://a.example/1", site)
        self.assertEqual((resp.status_code, resp.content), (200, b"body"))
        self.assertEqual(logs, [])
        self.assertEqual(len(site.calls), 1)

    def test_other_statuses_pass_through_untouched(self):
        for status, headers in ((404, {}), (500, {}), (503, {}), (403, {})):
            site = FakeSite(FakeClock(), {"a.example": [(status, headers)]})
            p, _ = make(self.clock)
            self.assertEqual(p.get("https://a.example/1", site).status_code, status)
            self.assertEqual(len(site.calls), 1, f"{status} must not be retried")


class RetryTest(unittest.TestCase):
    def setUp(self):
        _need()
        self.clock = FakeClock()

    def _run(self, script, **kw):
        site = FakeSite(self.clock, {"a.example": script})
        p, logs = make(self.clock, **kw)
        return p, site, logs

    def test_retry_after_seconds_is_honoured(self):
        p, site, _ = self._run([(429, {"Retry-After": "7"}), (200, {})])
        self.assertEqual(p.get("https://a.example/1", site).status_code, 200)
        self.assertEqual(self.clock.sleeps, [7.0])
        self.assertEqual(len(site.calls), 2)

    def test_retry_after_http_date_is_honoured(self):
        when = datetime.datetime.fromtimestamp(WALL0 + 30, datetime.timezone.utc)
        p, site, _ = self._run([(429, {"Retry-After": email.utils.format_datetime(when,
                                                                                  usegmt=True)}),
                                (200, {})])
        p.get("https://a.example/1", site)
        self.assertEqual(self.clock.sleeps, [30.0])

    def test_a_retry_after_date_in_the_past_is_not_an_instant_retry(self):
        when = datetime.datetime.fromtimestamp(WALL0 - 500, datetime.timezone.utc)
        p, site, _ = self._run([(429, {"Retry-After": email.utils.format_datetime(when,
                                                                                  usegmt=True)}),
                                (200, {})])
        p.get("https://a.example/1", site)
        self.assertEqual(self.clock.sleeps, [pacing.BACKOFF_BASE])

    def test_retry_after_zero_is_not_an_instant_retry_either(self):
        # `Retry-After: 0` from a host that just said slow down: every retry used to fire at
        # t=0, four requests back to back. A retry is never sooner than the first backoff step.
        p, site, _ = self._run([(429, {"Retry-After": "0"})], retries=3)
        with self.assertRaises(pacing.RateLimited):
            p.get("https://a.example/1", site)
        self.assertEqual(len(site.calls), 4)
        gaps = [b[0] - a[0] for a, b in zip(site.calls, site.calls[1:])]
        self.assertTrue(all(g >= pacing.BACKOFF_BASE for g in gaps), gaps)

    def test_a_retry_is_never_sooner_than_the_hosts_current_interval(self):
        p, site, _ = self._run([(429, {"Retry-After": "1"}), (200, {})], interval=10.0)
        p.get("https://a.example/1", site)
        # the 429 doubled the interval to 20 s: the retry waits at least that, not 1 s
        self.assertGreaterEqual(self.clock.sleeps[0], 20.0)

    def test_unparseable_retry_after_falls_back_to_backoff(self):
        for junk in ("soon", "", "-5", "nan", "inf"):
            self.clock = FakeClock()
            p, site, _ = self._run([(429, {"Retry-After": junk}), (200, {})])
            p.get("https://a.example/1", site)
            self.assertEqual(self.clock.sleeps, [pacing.BACKOFF_BASE], junk)

    def test_backoff_is_exponential_and_capped(self):
        p, site, _ = self._run([(429, {})], retries=8, budget=10_000)
        with self.assertRaises(pacing.RateLimited):
            p.get("https://a.example/1", site)
        b, cap = pacing.BACKOFF_BASE, pacing.BACKOFF_CAP
        want = [min(b * 2 ** i, cap) for i in range(8)]
        self.assertEqual(self.clock.sleeps, want)
        self.assertEqual(max(want), cap)
        self.assertLess(want[0], want[-1])

    def test_503_with_retry_after_is_retried_like_a_429(self):
        p, site, _ = self._run([(503, {"Retry-After": "9"}), (200, {})])
        self.assertEqual(p.get("https://a.example/1", site).status_code, 200)
        self.assertEqual(self.clock.sleeps, [9.0])

    def test_retry_after_longer_than_the_cap_gives_the_host_up_without_waiting(self):
        p, site, _ = self._run([(429, {"Retry-After": str(int(pacing.RETRY_AFTER_CAP) + 1)})])
        with self.assertRaises(pacing.RateLimited) as cm:
            p.get("https://a.example/1", site)
        self.assertEqual(self.clock.sleeps, [])
        self.assertEqual(cm.exception.retry_after, pacing.RETRY_AFTER_CAP + 1)
        self.assertEqual(len(site.calls), 1)
        self.assertTrue(p.exhausted("a.example"))

    def test_retries_are_bounded(self):
        p, site, _ = self._run([(429, {"Retry-After": "1"})], retries=3)
        with self.assertRaises(pacing.RateLimited) as cm:
            p.get("https://a.example/1", site)
        self.assertEqual(len(site.calls), 4)  # the first try plus three retries
        self.assertEqual(self.clock.sleeps, [pacing.BACKOFF_BASE] * 3)
        self.assertEqual((cm.exception.host, cm.exception.status, cm.exception.skipped),
                         ("a.example", 429, False))

    def test_zero_retries_means_one_request(self):
        p, site, _ = self._run([(429, {})], retries=0)
        with self.assertRaises(pacing.RateLimited):
            p.get("https://a.example/1", site)
        self.assertEqual((len(site.calls), self.clock.sleeps), (1, []))

    def test_host_budget_caps_total_waiting_and_exhausts_the_host(self):
        p, site, _ = self._run([(429, {"Retry-After": "40"})], retries=10, budget=100)
        with self.assertRaises(pacing.RateLimited) as cm:
            p.get("https://a.example/1", site)
        self.assertEqual(self.clock.sleeps, [40.0, 40.0])  # a third 40s would pass 100
        self.assertLessEqual(sum(self.clock.sleeps), 100)
        self.assertFalse(cm.exception.skipped)
        self.assertTrue(p.exhausted("a.example"))

    def test_budget_is_per_host(self):
        site = FakeSite(self.clock, {"a.example": [(429, {"Retry-After": "40"})]})
        p, _ = make(self.clock, retries=10, budget=100)
        with self.assertRaises(pacing.RateLimited):
            p.get("https://a.example/1", site)
        self.assertEqual(p.get("https://b.example/1", site).status_code, 200)
        self.assertFalse(p.exhausted("b.example"))

    def test_an_exhausted_host_is_skipped_without_a_request(self):
        p, site, _ = self._run([(429, {"Retry-After": "40"})], retries=10, budget=100)
        with self.assertRaises(pacing.RateLimited):
            p.get("https://a.example/1", site)
        before = (len(site.calls), list(self.clock.sleeps), self.clock.t)
        for i in range(5):
            with self.assertRaises(pacing.RateLimited) as cm:
                p.get(f"https://a.example/next-{i}", site)
            self.assertTrue(cm.exception.skipped)
            self.assertEqual(cm.exception.host, "a.example")
        self.assertEqual((len(site.calls), list(self.clock.sleeps), self.clock.t), before)

    def test_two_sources_in_a_row_out_of_retries_exhaust_the_host(self):
        p, site, _ = self._run([(429, {"Retry-After": "1"})], retries=1, budget=10_000)
        for i in range(pacing.GIVE_UP_AFTER):
            self.assertFalse(p.exhausted("a.example"))
            with self.assertRaises(pacing.RateLimited) as cm:
                p.get(f"https://a.example/{i}", site)
            self.assertFalse(cm.exception.skipped)
        self.assertTrue(p.exhausted("a.example"))
        calls = len(site.calls)
        with self.assertRaises(pacing.RateLimited) as cm:
            p.get("https://a.example/later", site)
        self.assertTrue(cm.exception.skipped)
        self.assertEqual(len(site.calls), calls)

    def test_a_success_resets_the_streak(self):
        # a.example: 429 429 (source 1 out of retries) / 200 (source 2) / 429 429 (source 3 out)
        p, site, _ = self._run([(429, {"Retry-After": "1"}), (429, {"Retry-After": "1"}),
                                (200, {}), (429, {"Retry-After": "1"}),
                                (429, {"Retry-After": "1"})], retries=1)
        with self.assertRaises(pacing.RateLimited):
            p.get("https://a.example/1", site)
        self.assertEqual(p.get("https://a.example/2", site).status_code, 200)
        with self.assertRaises(pacing.RateLimited):
            p.get("https://a.example/3", site)
        self.assertFalse(p.exhausted("a.example"))

    def test_a_throttled_source_slows_the_next_one_down(self):
        p, site, _ = self._run([(429, {"Retry-After": "1"}), (200, {})], interval=1.0)
        p.get("https://a.example/1", site)       # 429, then its retry answers
        site.script["a.example"] = [(200, {})]
        site.calls.clear()
        p.get("https://a.example/2", site)
        p.get("https://a.example/3", site)
        # the interval was doubled by source 1, so source 2 started >= 2 s after the retry
        self.assertGreaterEqual(p.spent("a.example"), 0.0)
        self.assertGreaterEqual(self.clock.sleeps[-2], 2.0 - 1e-9)

    def test_the_slowdown_is_applied_once_per_source_not_once_per_retry(self):
        p, site, _ = self._run([(429, {"Retry-After": "1"})], retries=3, budget=10_000)
        with self.assertRaises(pacing.RateLimited):
            p.get("https://a.example/1", site)   # four 429s for ONE source
        self.assertEqual(p.interval("a.example"), 2.0)

    def test_the_raised_interval_decays_back_after_clean_responses(self):
        p, site, _ = self._run([(429, {"Retry-After": "1"}), (200, {})], interval=1.0)
        p.get("https://a.example/1", site)
        site.script["a.example"] = [(200, {})]
        seen = []
        for i in range(2, 8):
            p.get(f"https://a.example/{i}", site)
            seen.append(p.interval("a.example"))
        self.assertEqual(seen[-1], 1.0)             # back to the configured interval
        self.assertEqual(seen, sorted(seen, reverse=True))

    def test_decay_never_goes_below_the_configured_interval_of_that_host(self):
        p, site, _ = self._run([(200, {})], interval=1.0, hosts={"a.example": 3.0})
        for i in range(5):
            p.get(f"https://a.example/{i}", site)
        self.assertEqual(p.interval("a.example"), 3.0)

    def test_the_slowdown_is_capped(self):
        # every source throttled once, then answered: no clean response to decay on
        p, site, _ = self._run([(429, {"Retry-After": "1"}), (200, {})] * 10,
                               retries=3, budget=100_000)
        for i in range(9):
            site.script["a.example"] = [(429, {"Retry-After": "1"}), (200, {})]
            site.calls.clear()
            p.get(f"https://a.example/{i}", site)
        self.assertEqual(p.interval("a.example"), pacing.ADAPTIVE_INTERVAL_CAP)

    def test_the_slowdown_stays_on_its_own_host(self):
        p, site, _ = self._run([(429, {"Retry-After": "1"}), (200, {})])
        p.get("https://a.example/1", site)
        self.assertEqual(p.interval("b.example"), 1.0)

    def test_waiting_above_the_configured_interval_is_charged_to_the_host_budget(self):
        # 10 s interval, 25 s budget. Source 0 is throttled once: its retry waits 20 s (the
        # doubled interval) and charges 20. Source 1 would then wait 20 s instead of 10: the
        # extra 10 s takes the host past 25, so it is skipped WITHOUT a request instead.
        p, site, _ = self._run([(429, {"Retry-After": "1"}), (200, {}), (200, {})],
                               interval=10.0, budget=25.0)
        p.get("https://a.example/0", site)
        calls = len(site.calls)
        with self.assertRaises(pacing.RateLimited) as cm:
            p.get("https://a.example/1", site)
        self.assertTrue(cm.exception.skipped)
        self.assertEqual(len(site.calls), calls)
        self.assertTrue(p.exhausted("a.example"))
        self.assertLessEqual(p.spent("a.example"), 25.0)

    def test_the_budget_counts_every_second_waited_beyond_the_interval(self):
        # Exact accounting: what the pacer says it spent is what the clock moved beyond the
        # configured gaps (one per source), retries and slowdown together.
        p, site, _ = self._run([(200, {})], interval=1.0, budget=10_000.0)
        for i in range(100):
            if i % 10 == 3:
                site.script["a.example"] = [(429, {"Retry-After": "1"}), (200, {})]
                site.calls.clear()
            else:
                site.script["a.example"] = [(200, {})]
            p.get(f"https://a.example/{i}", site)
        beyond = self.clock.t - 99 * 1.0
        self.assertGreater(beyond, 0)
        self.assertAlmostEqual(p.spent("a.example"), beyond)

    def test_a_spent_budget_skips_the_rest_of_the_host_without_a_request(self):
        p, site, _ = self._run([(429, {"Retry-After": "20"}), (200, {})] * 50,
                               interval=1.0, budget=45.0, retries=3)
        outcomes = []
        for i in range(30):
            site.script["a.example"] = [(429, {"Retry-After": "20"}), (200, {})]
            site.calls.clear()
            n = 0
            try:
                p.get(f"https://a.example/{i}", site)
                outcomes.append("ok")
            except pacing.RateLimited as e:
                outcomes.append("skipped" if e.skipped and len(site.calls) == n else "limited")
        self.assertIn("skipped", outcomes)
        self.assertEqual(outcomes[outcomes.index("skipped"):],
                         ["skipped"] * (len(outcomes) - outcomes.index("skipped")))
        self.assertLessEqual(sum(self.clock.sleeps) - 29 * 1.0, 45.0 + 1e-9)

    def test_retry_after_is_logged_and_remembered(self):
        p, site, logs = self._run([(429, {"Retry-After": "7"}), (200, {})])
        p.get("https://a.example/1", site)
        joined = "\n".join(logs)
        self.assertIn("429", joined)
        self.assertIn("a.example", joined)
        self.assertIn("Retry-After: 7", joined)
        self.assertEqual(p.retry_after_seen("a.example"), 7.0)

    def test_a_429_with_no_retry_after_logs_that_it_sent_none(self):
        p, site, logs = self._run([(429, {}), (200, {})])
        p.get("https://a.example/1", site)
        self.assertIn("no Retry-After", "\n".join(logs))
        self.assertIsNone(p.retry_after_seen("a.example"))


class WorstCaseTest(unittest.TestCase):
    def setUp(self):
        _need()

    def test_the_bound_is_computable_from_the_config_and_the_host_counts(self):
        cfg = pacing.Pacing(min_interval=1.0, hosts={"www.multco.us": 3.0}, host_budget=300.0)
        counts = {"www.multco.us": 697, "other.example": 11, "single.example": 1}
        want = (696 * 3.0 + 300) + (10 * 1.0 + 300) + (0 * 1.0 + 300)
        self.assertEqual(pacing.worst_case_seconds(cfg, counts), want)

    def test_hosts_that_differ_only_by_form_are_one_host(self):
        cfg = pacing.Pacing(min_interval=1.0, host_budget=100.0)
        self.assertEqual(pacing.worst_case_seconds(cfg, {"A.example": 5, "a.example.": 5}),
                         9 * 1.0 + 100)

    def test_a_real_scripted_run_never_exceeds_the_bound(self):
        clock = FakeClock()
        site = FakeSite(clock, {"a.example": [(429, {"Retry-After": "30"}), (200, {})] * 200})
        cfg = pacing.Pacing(min_interval=1.0, host_budget=120.0, max_retries=3)
        p = pacing.HostPacer(cfg, clock=clock.now, sleep=clock.sleep, wall=clock.wall,
                             log=lambda m: None)
        n = 60
        for i in range(n):
            try:
                p.get(f"https://a.example/{i}", site)
            except pacing.RateLimited:
                pass
        self.assertLessEqual(clock.t, pacing.worst_case_seconds(cfg, {"a.example": n}) + 1e-9)


class ParseRetryAfterTest(unittest.TestCase):
    def setUp(self):
        _need()

    def test_forms(self):
        parse = pacing.parse_retry_after
        self.assertEqual(parse("120", WALL0), 120.0)
        self.assertEqual(parse(" 3 ", WALL0), 3.0)
        self.assertEqual(parse("0", WALL0), 0.0)
        self.assertEqual(parse("1.5", WALL0), 1.5)
        self.assertIsNone(parse(None, WALL0))
        for junk in ("", "tomorrow", "-1", "nan", "inf", "Wed, 99 Foo 2026"):
            self.assertIsNone(parse(junk, WALL0), junk)
        d = email.utils.format_datetime(
            datetime.datetime.fromtimestamp(WALL0 + 90, datetime.timezone.utc), usegmt=True)
        self.assertEqual(parse(d, WALL0), 90.0)

    def test_an_http_date_without_a_zone_is_read_as_gmt(self):
        d = "Wed, 21 Oct 2026 07:28:00"
        base = datetime.datetime(2026, 10, 21, 7, 27, 0, tzinfo=datetime.timezone.utc).timestamp()
        self.assertEqual(pacing.parse_retry_after(d, base), 60.0)


class ConfigValidationTest(unittest.TestCase):
    def setUp(self):
        _need()

    def test_default_when_absent(self):
        p = pacing.validated_pacing(None)
        self.assertEqual((p.min_interval, p.hosts, p.max_retries, p.host_budget),
                         (pacing.DEFAULT_MIN_INTERVAL, {}, pacing.DEFAULT_MAX_RETRIES,
                          pacing.DEFAULT_HOST_BUDGET))

    def test_accepts_every_key(self):
        p = pacing.validated_pacing({"min_interval": 2, "max_retries": 5, "host_budget": 60,
                                     "hosts": {"WWW.Multco.US": 4.5, "ecode360.com": 0}})
        self.assertEqual((p.min_interval, p.max_retries, p.host_budget), (2.0, 5, 60.0))
        self.assertEqual(p.hosts, {"www.multco.us": 4.5, "ecode360.com": 0.0})
        self.assertEqual(p.interval_for("www.multco.us"), 4.5)
        self.assertEqual(p.interval_for("example.gov"), 2.0)

    def test_rejects_bad_shapes_by_name(self):
        bad = [
            ("a string", "slowly", "drift_pacing"),
            ("a list", [1], "drift_pacing"),
            ("unknown key", {"min_intervall": 1}, "min_intervall"),
            ("negative interval", {"min_interval": -1}, "min_interval"),
            ("bool interval", {"min_interval": True}, "min_interval"),
            ("string interval", {"min_interval": "1s"}, "min_interval"),
            ("nan interval", {"min_interval": math.nan}, "min_interval"),
            ("inf interval", {"min_interval": math.inf}, "min_interval"),
            ("huge interval", {"min_interval": 99999}, "min_interval"),
            ("float retries", {"max_retries": 1.5}, "max_retries"),
            ("negative retries", {"max_retries": -1}, "max_retries"),
            ("bool retries", {"max_retries": True}, "max_retries"),
            ("negative budget", {"host_budget": -1}, "host_budget"),
            ("hosts a list", {"hosts": ["a.example"]}, "hosts"),
            ("host with scheme", {"hosts": {"https://a.example": 1}}, "https://a.example"),
            ("host with path", {"hosts": {"a.example/x": 1}}, "a.example/x"),
            ("host with port", {"hosts": {"a.example:80": 1}}, "a.example:80"),
            ("empty host", {"hosts": {"": 1}}, "hosts"),
            ("host interval bad", {"hosts": {"a.example": "fast"}}, "a.example"),
            ("host interval negative", {"hosts": {"a.example": -2}}, "a.example"),
            ("duplicate hosts by case", {"hosts": {"A.example": 1, "a.example": 2}}, "a.example"),
        ]
        for label, raw, needle in bad:
            with self.subTest(label):
                with self.assertRaises(ValueError) as cm:
                    pacing.validated_pacing(raw)
                self.assertIn(needle, str(cm.exception))

    def test_host_keys_are_normalised_and_duplicates_after_normalising_are_rejected(self):
        got = pacing.validated_pacing({"hosts": {"Multco.US.": 3}})
        self.assertEqual(got.hosts, {"multco.us": 3.0})
        with self.assertRaises(ValueError):
            pacing.validated_pacing({"hosts": {"multco.us": 3, "MULTCO.US.": 4}})

    def test_loaded_from_corpus_yml(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        (root / "_meta").mkdir()
        cfg = root / "_meta" / "corpus.yml"
        base = "schema_version: 1\ncorpus:\n  id: t\n  name: T\n  jurisdiction: oregon\n" \
               "  archetype: document\ncontent_roots: []\n"
        cfg.write_text(base)
        self.assertEqual(config_mod.load(cfg).drift_pacing, pacing.Pacing())
        cfg.write_text(base + "drift_pacing:\n  min_interval: 3\n  hosts:\n    multco.us: 8\n")
        loaded = config_mod.load(cfg).drift_pacing
        self.assertEqual((loaded.min_interval, loaded.hosts), (3.0, {"multco.us": 8.0}))
        cfg.write_text(base + "drift_pacing:\n  min_interval: -3\n")
        with self.assertRaises(ValueError):
            config_mod.load(cfg)


class ChangesFetchTest(unittest.TestCase):
    """`changes.fetch` goes through the pacer and a real httpx client over a mock transport."""

    def setUp(self):
        _need()
        self.clock = FakeClock()
        self.seen: list[str] = []
        self.addCleanup(setattr, changes, "_client", None)
        self.addCleanup(setattr, changes, "_pacer", None)

    def _install(self, handler, **kw):
        changes._client = httpx.Client(transport=httpx.MockTransport(handler),
                                       follow_redirects=True)
        p, self.logs = make(self.clock, **kw)
        changes._pacer = p
        return p

    def test_429_then_200_returns_the_body(self):
        answers = iter([httpx.Response(429, headers={"Retry-After": "3"}),
                        httpx.Response(200, content=b"<html>ok</html>")])
        self._install(lambda req: next(answers))
        self.assertEqual(changes.fetch("https://a.example/x"), b"<html>ok</html>")
        self.assertEqual(self.clock.sleeps, [pacing.BACKOFF_BASE])  # 3 s is under the floor

    def test_a_404_is_still_an_http_error_not_a_rate_limit(self):
        self._install(lambda req: httpx.Response(404))
        with self.assertRaises(httpx.HTTPStatusError):
            changes.fetch("https://a.example/x")

    def test_persistent_429_raises_rate_limited_which_is_not_a_plain_failure(self):
        self._install(lambda req: httpx.Response(429), retries=1)
        with self.assertRaises(pacing.RateLimited) as cm:
            changes.fetch("https://a.example/x")
        self.assertNotIsInstance(cm.exception, httpx.HTTPStatusError)

    def test_pacing_is_configured_from_the_corpus(self):
        changes.configure_pacing(pacing.Pacing(min_interval=0.0, hosts={"x.example": 9.0}))
        self.assertEqual(changes._get_pacer().interval("x.example"), 9.0)
        self.assertEqual(changes._get_pacer().interval("y.example"), 0.0)


class RateLimitedRunTest(_DriftRun):
    """A source `fetch` reports as rate-limited is "could not check", never changed or gone."""

    def setUp(self):
        _need()
        super().setUp()

    def limited(self, group, ids=None, host="multco.test", skipped=True, retry_after=None):
        """Make the sources of `group` (all, or just `ids`) raise RateLimited."""
        for url in list(self.bodies):
            sid = url.rsplit("/", 2)[1] + "-" + url.rsplit("/", 1)[1]
            if sid.startswith(group + "-") and (ids is None or sid in ids):
                self.bodies[url] = pacing.RateLimited(host, 429, retry_after, skipped=skipped)

    def outcomes(self):
        return json.loads((self.root / "source-outcomes.json").read_text())

    def test_reported_as_rate_limited_not_fetch_failed(self):
        self.group("multco", 3, baseline="current")
        self.group("other", 7, baseline="current")
        self.limited("multco")
        code, out, err = self.run_cli()
        o = self.outcomes()
        self.assertEqual(o["totals"]["rate_limited"], 3)
        self.assertEqual(o["totals"]["fetch_failed"], 0)
        self.assertEqual(o["totals"]["unchanged"], 7)
        self.assertEqual(o["groups"]["multco"]["rate_limited"], 3)
        self.assertEqual({s["outcome"] for s in o["sources"] if s["group"] == "multco"},
                         {"rate_limited"})
        self.assertIn("rate-limited by multco.test: 3 source(s)", out + err)
        self.assertNotIn("FETCH FAILED", out)
        self.assertNotIn("SYSTEMIC", err)
        self.assertEqual(self.changed_tsv(), "")  # never "changed"

    def changed_tsv(self):
        return (self.root / "changed-sources.tsv").read_text()

    def test_over_twenty_percent_unchecked_is_red_and_says_rate_limited(self):
        # The 2026-12-02 shape: most of one host unchecked.
        self.group("multco", 8, baseline="current")
        self.group("other", 2, baseline="current")
        self.limited("multco")
        code, out, err = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn("rate-limited by multco.test: 8 source(s)", err)
        self.assertNotIn("systemic fetch failure", err)   # not mislabelled as an outage
        reasons = json.loads((self.root / "drift-state.json").read_text())["last_run"]["red_reasons"]
        self.assertTrue(any("rate-limited by multco.test: 8" in r for r in reasons), reasons)

    def test_under_twenty_percent_is_green_with_a_warning(self):
        self.group("multco", 1, baseline="current")
        self.group("other", 9, baseline="current")
        self.limited("multco")
        with mock.patch.object(changes, "_annotate") as ann:
            code, out, err = self.run_cli()
        self.assertEqual(code, 0)
        self.assertIn("rate-limited by multco.test: 1 source(s)", err)
        self.assertTrue(any("ate-limited" in str(c) for c in ann.call_args_list))

    def test_failures_and_rate_limits_both_count_toward_the_red_line(self):
        self.group("multco", 1, baseline="current")
        self.group("dead", 1, baseline="current")
        self.group("other", 8, baseline="current")
        self.limited("multco")
        self.bodies["https://example.gov/dead/0"] = RuntimeError("boom")
        code, out, err = self.run_cli()          # 1 + 1 of 10 = 20%, not MORE than 20%
        self.assertEqual(code, 0)
        self.group("dead", 2, baseline="current")
        self.bodies["https://example.gov/dead/0"] = RuntimeError("boom")
        self.bodies["https://example.gov/dead/1"] = RuntimeError("boom")
        self.group("multco", 1, baseline="current")
        self.limited("multco")
        code, out, err = self.run_cli()          # 2 + 1 of 11 > 20%
        self.assertEqual(code, 1)
        self.assertIn("rate-limited by multco.test: 1 source(s)", err)
        self.assertIn("2 fetch failure", out)

    def test_a_real_systemic_failure_is_still_called_systemic(self):
        self.group("dead", 5, baseline="current")
        for i in range(5):
            self.bodies[f"https://example.gov/dead/{i}"] = RuntimeError("boom")
        code, out, err = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn("systemic fetch failure", json.dumps(
            json.loads((self.root / "drift-state.json").read_text())["last_run"]["red_reasons"]))
        self.assertNotIn("rate-limited", err)

    def test_summary_names_every_host_and_retry_after(self):
        self.group("multco", 4, baseline="current")
        self.group("ecode", 2, baseline="current")
        self.group("other", 14, baseline="current")
        self.limited("multco", host="multco.us", retry_after=3600.0)
        self.limited("ecode", host="ecode360.com")
        code, out, err = self.run_cli()
        self.assertIn("rate-limited by multco.us: 4 source(s)", err)
        self.assertIn("rate-limited by ecode360.com: 2 source(s)", err)
        self.assertIn("Retry-After: 3600", err)
        hosts = json.loads((self.root / "drift-state.json").read_text())["last_run"]
        self.assertEqual(hosts["rate_limited_hosts"], {"ecode360.com": 2, "multco.us": 4})
        self.assertEqual(hosts["totals"]["rate_limited"], 6)

    def test_strict_fails_on_a_rate_limited_source(self):
        self.group("multco", 1, baseline="current")
        self.group("other", 9, baseline="current")
        self.limited("multco")
        self.assertEqual(self.run_cli("--strict")[0], 1)

    def reasons(self):
        return json.loads((self.root / "drift-state.json").read_text())["last_run"]["red_reasons"]

    def test_strict_with_only_a_throttle_says_so_not_that_a_fetch_failed(self):
        self.group("multco", 1, baseline="current")
        self.group("other", 9, baseline="current")
        self.limited("multco")
        code, out, err = self.run_cli("--strict")
        self.assertEqual(code, 1)
        text = " | ".join(self.reasons())
        self.assertIn("rate-limited", text)
        self.assertNotIn("a fetch failed", text)
        self.assertNotIn("a fetch failed", out + err)

    def test_strict_with_a_real_failure_still_says_a_fetch_failed(self):
        self.group("dead", 1, baseline="current")
        self.group("other", 9, baseline="current")
        self.bodies["https://example.gov/dead/0"] = RuntimeError("boom")
        self.run_cli("--strict")
        self.assertIn("a fetch failed under --strict", " | ".join(self.reasons()))

    def test_real_failures_alone_over_twenty_percent_do_not_blame_the_throttle_for_it(self):
        self.group("dead", 5, baseline="current")
        self.group("multco", 1, baseline="current")
        self.group("other", 4, baseline="current")
        for i in range(5):
            self.bodies[f"https://example.gov/dead/{i}"] = RuntimeError("boom")
        self.limited("multco")
        code, out, err = self.run_cli()           # 5 of 10 failed; 1 more was throttled
        self.assertEqual(code, 1)
        text = " | ".join(self.reasons())
        self.assertIn("systemic fetch failure", text)
        self.assertNotIn("over 20% of the run could not be checked", text)
        self.assertIn("rate-limited by multco.test: 1 source(s)", err)   # still said, as a fact

    def test_access_failure_streak_is_held_not_advanced_or_cleared(self):
        self.group("multco", 3, baseline="current")
        self.group("other", 17, baseline="current")
        (self.root / "access-failures.json").write_text(json.dumps({
            "schema_version": 1, "sources": [
                {"group": "multco", "id": "multco-0", "consecutive_failures": 1,
                 "first_failed_at": "2026-11-01"}]}))
        self.limited("multco")
        self.run_cli()
        got = {(r["group"], r["id"]): r["consecutive_failures"] for r in json.loads(
            (self.root / "access-failures.json").read_text())["sources"]}
        self.assertEqual(got, {("multco", "multco-0"): 1})   # no new streaks either

    def test_a_rate_limited_source_is_not_seeded_or_baselined(self):
        self.group("multco", 2, baseline=None)
        self.group("other", 18, baseline="current")
        self.limited("multco")
        code, out, err = self.run_cli()
        text = (self.root / "_meta" / "sources" / "multco.yml").read_text()
        self.assertNotIn("sha256: \"sha256", text)
        self.assertEqual(text.count('sha256: ""'), 2)       # still unseeded

    def test_drift_state_and_drift_md_say_rate_limited(self):
        self.group("multco", 3, baseline="current")
        self.group("other", 17, baseline="current")
        self.limited("multco")
        self.run_cli()
        recs = {r["id"]: r for r in json.loads(
            (self.root / "drift-state.json").read_text())["sources"]}
        self.assertEqual(recs["multco-0"]["outcome"], "rate_limited")
        md = (self.root / "DRIFT.md").read_text()
        self.assertIn("Rate-limited", md)
        self.assertIn("example.gov", md)       # the table is by host, derived from the url
        self.assertIn("3 rate-limited", md)

    def test_the_drift_md_render_check_still_passes(self):
        from corpus_toolkit.sources import drift_report
        self.group("multco", 3, baseline="current")
        self.group("other", 17, baseline="current")
        self.limited("multco")
        self.run_cli()
        with mock.patch.object(sys, "stderr", io.StringIO()), \
             mock.patch.object(sys, "stdout", io.StringIO()):
            self.assertEqual(drift_report.main(
                ["--config", str(self.root / "_meta" / "corpus.yml"), "--check"]), 0)

    def test_a_run_with_no_rate_limit_writes_no_new_keys(self):
        self.group("a", 4, baseline="current")
        code, out, err = self.run_cli()
        o = self.outcomes()
        self.assertNotIn("rate_limited", o["totals"])
        self.assertNotIn("rate_limited", o["groups"]["a"])
        state = json.loads((self.root / "drift-state.json").read_text())
        self.assertNotIn("rate_limited", state["last_run"]["totals"])
        self.assertNotIn("rate_limited_hosts", state["last_run"])
        self.assertNotIn("Rate-limited", (self.root / "DRIFT.md").read_text())
        self.assertNotIn("rate-limited", "".join(  # the PACING: line explains the mechanism
            l for l in (out + err).splitlines() if not l.startswith("PACING:")))

    def test_a_v1_38_0_state_file_still_loads_and_a_rate_limited_record_round_trips(self):
        self.group("multco", 2, baseline="current")
        self.group("other", 8, baseline="current")
        old = {"schema_version": 1, "generated_by": "corpus-detect-changes 1.38.0",
               "last_run": {"date": "2026-11-01", "totals": {"total": 10}},
               "sources": [{"group": "multco", "id": "multco-0", "url": "https://example.gov/multco/0",
                            "outcome": "unchanged", "had_baseline": True,
                            "observed_at": "2026-11-01", "first_changed_at": None,
                            "old": "x", "new": "x", "seeded_at": None, "accepted_at": None,
                            "last_checked_at": "2026-11-01"}]}
        (self.root / "drift-state.json").write_text(json.dumps(old))
        self.limited("multco")
        code, out, err = self.run_cli()
        self.assertNotIn("could not be read", err)
        recs = {r["id"]: r for r in json.loads(
            (self.root / "drift-state.json").read_text())["sources"]}
        self.assertEqual(recs["multco-0"]["outcome"], "rate_limited")
        # and a file that already holds a rate_limited record loads on the next run
        self.bodies = {u: b for u, b in self.bodies.items()}
        self.group("multco", 2, baseline="current")
        code, out, err = self.run_cli()
        self.assertNotIn("could not be read", err)
        recs = {r["id"]: r for r in json.loads(
            (self.root / "drift-state.json").read_text())["sources"]}
        self.assertEqual(recs["multco-0"]["outcome"], "unchanged")


class PacingAnnouncedTest(_DriftRun):
    def test_the_run_says_what_pacing_it_used(self):
        _need()
        self.group("a", 2, baseline="current")
        code, out, err = self.run_cli()
        self.assertIn("PACING:", out + err)
        self.assertIn("1s", out + err)


class ScriptedRun(_DriftRun):
    """A WHOLE detector run (`main`) over a real manifest, through the real `fetch`, the real
    pacer and a real httpx client on a scripted transport and a fake clock. Only the network
    and time are faked, so the 429 -> pacer -> RateLimited -> outcome -> state-file chain is
    exercised end to end."""

    def setUp(self):
        _need()
        super().setUp()
        self.clock = FakeClock()
        self.script: dict[str, list] = {}     # url -> [(status, headers)], last one repeats
        self.requests: list[str] = []
        self.addCleanup(setattr, changes, "_client", None)
        self.addCleanup(setattr, changes, "_pacer", None)

    def rehost(self, group, host):
        """Move a group's sources to `host` (the manifest and the scripted bodies)."""
        f = self.root / "_meta" / "sources" / f"{group}.yml"
        f.write_text(f.read_text().replace(f"example.gov/{group}/", f"{host}/{group}/"))
        for url in [u for u in self.bodies if u.startswith(f"https://example.gov/{group}/")]:
            self.bodies[url.replace("example.gov", host)] = self.bodies.pop(url)

    def corpus_yml(self, extra):
        (self.root / "_meta" / "corpus.yml").write_text(
            (self.root / "_meta" / "corpus.yml").read_text() + extra)

    def _handle(self, request):
        url = str(request.url)
        self.requests.append(url)
        n = self.requests.count(url)
        seq = self.script.get(url)
        if seq:
            status, headers = seq[min(n, len(seq)) - 1]
            if status != 200:
                return httpx.Response(status, headers=headers)
        return httpx.Response(200, content=self.bodies[url])

    def run_cli(self, *argv):
        client = httpx.Client(transport=httpx.MockTransport(self._handle),
                              follow_redirects=True)   # main() resets changes._client
        real = pacing.HostPacer
        pacer = lambda cfg: real(cfg, clock=self.clock.now, sleep=self.clock.sleep,
                                 wall=self.clock.wall)
        args = ["corpus-detect-changes", "--config", str(self.root / "_meta" / "corpus.yml"),
                *argv]
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", args), \
             mock.patch.object(changes, "_http_client", lambda: client), \
             mock.patch.object(changes.pacing, "HostPacer", pacer), \
             redirect_stdout(out), redirect_stderr(err):
            try:
                changes.main()
                code = 0
            except SystemExit as e:
                code = e.code or 0
        return code, out.getvalue(), err.getvalue()

    def read(self, name):
        return json.loads((self.root / name).read_text())

    def count(self, host):
        return sum(1 for u in self.requests if f"//{host}/" in u)


class ThrottledRunTest(ScriptedRun):
    def test_throttle_retry_recover_leaves_no_trace_in_the_state_files(self):
        self.group("a", 6, baseline="current")
        self.script["https://example.gov/a/2"] = [(429, {"Retry-After": "7"}), (200, {})]
        code, out, err = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual(self.count("example.gov"), 7)             # six sources + one retry
        self.assertIn(7.0, self.clock.sleeps)                      # waited as told
        self.assertIn("429 from example.gov", out)
        o = self.read("source-outcomes.json")
        self.assertEqual((o["totals"]["unchanged"], o["totals"]["fetch_failed"]), (6, 0))
        self.assertNotIn("rate_limited", o["totals"])
        state = self.read("drift-state.json")
        self.assertEqual({r["outcome"] for r in state["sources"]}, {"unchanged"})
        self.assertNotIn("rate_limited_hosts", state["last_run"])
        self.assertEqual(state["last_run"]["red_reasons"], [])

    def test_throttle_exhaust_skips_the_rest_of_the_host_and_names_it(self):
        self.group("m", 10, baseline="current")
        self.group("o", 10, baseline="current")
        self.rehost("m", "multco.test")
        self.rehost("o", "other.test")
        for i in range(10):
            self.script[f"https://multco.test/m/{i}"] = [(429, {"Retry-After": "1"})]
        code, out, err = self.run_cli()
        # two sources spent their retries (4 requests each), the other eight were never asked
        self.assertEqual(self.count("multco.test"), 2 * (1 + 3))
        self.assertEqual(self.count("other.test"), 10)
        o = self.read("source-outcomes.json")
        self.assertEqual((o["totals"]["rate_limited"], o["totals"]["unchanged"],
                          o["totals"]["fetch_failed"]), (10, 10, 0))
        self.assertEqual(o["groups"]["m"]["rate_limited"], 10)
        self.assertEqual(code, 1)                                   # 50% unchecked is red
        self.assertIn("rate-limited by multco.test: 10 source(s)", err)
        state = self.read("drift-state.json")
        self.assertEqual(state["last_run"]["rate_limited_hosts"], {"multco.test": 10})
        self.assertEqual({r["outcome"] for r in state["sources"] if r["group"] == "m"},
                         {"rate_limited"})
        md = (self.root / "DRIFT.md").read_text()
        self.assertIn("multco.test", md)
        self.assertEqual((self.root / "changed-sources.tsv").read_text(), "")

    def test_one_transient_429_cannot_make_a_big_host_cost_more_than_the_budget(self):
        # the blocker: one throttled source used to leave the host at 16-30 s per request
        # for the rest of the run. 200 sources, one 429 early, default config.
        self.group("big", 200, baseline="current")
        self.script["https://example.gov/big/3"] = [(429, {"Retry-After": "1"}), (200, {})]
        code, out, err = self.run_cli()
        self.assertEqual(code, 0)
        cfg = pacing.Pacing()
        bound = pacing.worst_case_seconds(cfg, {"example.gov": 200})
        self.assertLessEqual(self.clock.t, bound)
        # and it is nowhere near the 16 s x 196 it used to be: the interval decayed
        self.assertLess(self.clock.t, 199 * cfg.min_interval + 60)

    def test_a_host_that_keeps_throttling_stops_at_the_budget_not_at_the_job_timeout(self):
        self.corpus_yml("drift_pacing:\n  host_budget: 60\n  max_retries: 3\n")
        self.group("big", 120, baseline="current")
        for i in range(0, 120, 2):      # every other source throttled once, then answered
            self.script[f"https://example.gov/big/{i}"] = [(429, {"Retry-After": "20"}),
                                                          (200, {})]
        code, out, err = self.run_cli()
        cfg = config_mod.load(self.root / "_meta" / "corpus.yml").drift_pacing
        self.assertLessEqual(self.clock.t, pacing.worst_case_seconds(cfg, {"example.gov": 120}))
        o = self.read("source-outcomes.json")
        self.assertGreater(o["totals"]["rate_limited"], 0)            # the budget ran out
        self.assertEqual(o["totals"]["fetch_failed"], 0)
        # once spent, the rest of the host was skipped WITHOUT a request
        self.assertLess(self.count("example.gov"), 120 + 60 // 20 + 3)
        sources = o["sources"]
        first = next(i for i, x in enumerate(sources) if x["outcome"] == "rate_limited")
        self.assertTrue(all(x["outcome"] == "rate_limited" for x in sources[first:]))
        self.assertEqual(code, 1)

    def test_the_pacing_line_prints_the_worst_case(self):
        self.corpus_yml("drift_pacing:\n  min_interval: 2\n  host_budget: 100\n")
        self.group("a", 11, baseline="current")
        code, out, err = self.run_cli()
        line = next(l for l in out.splitlines() if l.startswith("PACING:"))
        # 10 gaps x 2 s + 100 s budget = 120 s = 2 min, from the config and the manifest
        self.assertIn("120s", line)
        self.assertIn("Worst case", line)

    def test_a_redirect_is_paced_and_blamed_on_the_host_requested(self):
        self.group("a", 4, baseline="current")
        self.rehost("a", "www.multco.test")

        def handler(request):
            self.requests.append(str(request.url))
            if request.url.host == "www.multco.test":
                return httpx.Response(301, headers={"Location": "https://multco.test/x"})
            return httpx.Response(429, headers={"Retry-After": "1"})
        self._handle = handler
        code, out, err = self.run_cli()
        self.assertIn("rate-limited by www.multco.test", err)    # the host we asked
        self.assertNotIn("rate-limited by multco.test", err)

    def test_the_documented_override_slows_the_subdomain(self):
        self.corpus_yml("drift_pacing:\n  min_interval: 0\n  hosts:\n    multco.test: 4\n")
        self.group("a", 3, baseline="current")
        self.rehost("a", "www.multco.test")
        self.run_cli()
        self.assertEqual(self.clock.sleeps, [4.0, 4.0])


class HeldRecordTest(ScriptedRun):
    def _changed_run(self):
        self.group("g", 5, baseline="a" * 64)          # baseline differs from the body: changed
        self.group("ok", 15, baseline="current")
        self.run_cli()
        state = self.read("drift-state.json")
        for r in state["sources"]:
            if r["outcome"] == "changed":
                r["first_changed_at"] = "2026-11-01"   # an earlier run saw it first
        (self.root / "drift-state.json").write_text(json.dumps(state))
        return {r["id"]: r for r in state["sources"]}

    def test_a_changed_source_that_is_throttled_later_keeps_what_was_known(self):
        before = self._changed_run()
        self.assertEqual(before["g-1"]["outcome"], "changed")
        self.script["https://example.gov/g/1"] = [(429, {})]
        self.script["https://example.gov/g/3"] = [(429, {})]
        self.requests.clear()
        code, out, err = self.run_cli()
        after = {r["id"]: r for r in self.read("drift-state.json")["sources"]}
        for sid in ("g-1", "g-3"):
            self.assertEqual(after[sid]["outcome"], "changed")
            for k in ("old", "new", "first_changed_at", "observed_at", "last_checked_at"):
                self.assertEqual(after[sid][k], before[sid][k], (sid, k))
            self.assertTrue(after[sid]["held_rate_limited_at"])
        self.assertEqual(after["g-0"]["outcome"], "changed")      # checked normally this run
        self.assertNotIn("held_rate_limited_at", after["g-0"])
        md = (self.root / "DRIFT.md").read_text()
        row = next(l for l in md.splitlines() if "`g-1`" in l and "2026-11-01" in l)
        self.assertIn("not re-checked", row)
        self.assertNotIn("not re-checked", next(l for l in md.splitlines() if "`g-0`" in l))
        # this run's own artifacts still say it could not check them
        o = self.read("source-outcomes.json")
        self.assertEqual(o["totals"]["rate_limited"], 2)
        self.assertEqual(o["totals"]["changed"], 3)
        self.assertNotIn("g-1", (self.root / "changed-sources.tsv").read_text())

    def test_a_later_clean_check_replaces_the_held_record(self):
        self._changed_run()
        self.script["https://example.gov/g/2"] = [(429, {})]
        self.run_cli()
        self.script.clear()
        self.run_cli()
        after = {r["id"]: r for r in self.read("drift-state.json")["sources"]}
        self.assertEqual(after["g-2"]["outcome"], "changed")
        self.assertNotIn("held_rate_limited_at", after["g-2"])
        self.assertEqual(after["g-2"]["first_changed_at"], "2026-11-01")

    def test_a_source_that_was_unchanged_is_simply_replaced_by_rate_limited(self):
        self.group("a", 10, baseline="current")
        self.run_cli()
        self.script["https://example.gov/a/1"] = [(429, {})]
        self.run_cli()
        after = {r["id"]: r for r in self.read("drift-state.json")["sources"]}
        self.assertEqual(after["a-1"]["outcome"], "rate_limited")

    def test_limit_rotation_moves_on_from_a_throttled_source(self):
        # `--limit 3`: a throttled source counts as attempted (its last_checked_at advances),
        # so the next run picks the sources that have waited longest rather than the same ones.
        self.group("a", 6, baseline="current")
        for i in range(6):
            self.script[f"https://example.gov/a/{i}"] = [(429, {})]
        self.run_cli("--limit", "3")
        first = {r["id"] for r in self.read("drift-state.json")["sources"]}
        self.script.clear()
        self.requests.clear()
        self.run_cli("--limit", "3")
        second = {u.rsplit("/", 1)[1] for u in self.requests}
        self.assertEqual(len(first), 3)
        self.assertTrue(second.isdisjoint({i.split("-")[1] for i in first}), (first, second))
