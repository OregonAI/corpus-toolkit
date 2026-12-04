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

    def test_a_retry_after_date_in_the_past_means_retry_now(self):
        when = datetime.datetime.fromtimestamp(WALL0 - 500, datetime.timezone.utc)
        p, site, _ = self._run([(429, {"Retry-After": email.utils.format_datetime(when,
                                                                                  usegmt=True)}),
                                (200, {})])
        p.get("https://a.example/1", site)
        self.assertEqual(self.clock.sleeps, [0.0])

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
        p, site, _ = self._run([(503, {"Retry-After": "4"}), (200, {})])
        self.assertEqual(p.get("https://a.example/1", site).status_code, 200)
        self.assertEqual(self.clock.sleeps, [4.0])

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
        self.assertEqual(self.clock.sleeps, [1.0, 1.0, 1.0])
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

    def test_a_429_slows_the_rest_of_the_host_down(self):
        p, site, _ = self._run([(429, {"Retry-After": "1"}), (200, {})], interval=1.0)
        p.get("https://a.example/1", site)
        site.script["a.example"] = [(200, {})]
        site.calls.clear()
        t0 = self.clock.t
        p.get("https://a.example/2", site)
        p.get("https://a.example/3", site)
        self.assertGreaterEqual(site.calls[1][0] - site.calls[0][0], 2.0)
        self.assertLessEqual(p.interval("a.example"), pacing.ADAPTIVE_INTERVAL_CAP)
        self.assertGreaterEqual(site.calls[0][0], t0)

    def test_the_slowdown_is_capped(self):
        p, site, _ = self._run([(429, {"Retry-After": "1"})], retries=40, budget=10_000)
        with self.assertRaises(pacing.RateLimited):
            p.get("https://a.example/1", site)
        self.assertEqual(p.interval("a.example"), pacing.ADAPTIVE_INTERVAL_CAP)

    def test_the_slowdown_stays_on_its_own_host(self):
        p, site, _ = self._run([(429, {"Retry-After": "1"}), (200, {})])
        p.get("https://a.example/1", site)
        self.assertEqual(p.interval("b.example"), 1.0)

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
        self.assertEqual(self.clock.sleeps, [3.0])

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
        self.assertNotIn("rate-limited", out + err)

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

    def test_limit_rotation_treats_a_rate_limited_source_as_attempted(self):
        self.group("multco", 3, baseline="current")
        self.group("other", 7, baseline="current")
        self.limited("multco")
        self.run_cli()
        recs = {r["id"]: r for r in json.loads(
            (self.root / "drift-state.json").read_text())["sources"]}
        self.assertIsNotNone(recs["multco-0"]["last_checked_at"])


class PacingAnnouncedTest(_DriftRun):
    def test_the_run_says_what_pacing_it_used(self):
        _need()
        self.group("a", 2, baseline="current")
        code, out, err = self.run_cli()
        self.assertIn("PACING:", out + err)
        self.assertIn("1s", out + err)


@pytest.mark.skipif(pacing is None, reason="pacing module absent")
def test_the_default_is_cheap_enough():
    """3,447 sources, ~800 on one host: the interval can add at most N x interval, and only
    where consecutive requests share a host and the response is faster than the interval."""
    bound = 3447 * pacing.DEFAULT_MIN_INTERVAL
    assert bound <= 3447 * 1.0
