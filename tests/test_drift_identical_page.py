"""One page that comes back for many different documents is the new version of none of them.

executive-regulatory-frameworks, 2026-12-06: the state's rules site answered 5,165 different rules with
one identical page and HTTP 200. The run called all 5,165 changed. A document's page is compared with
that document's own baseline, so only the whole run can see that the page belongs to nobody.
"""
import json
import sys
import textwrap
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
from test_drift_reporting import _DriftRun  # noqa: E402 -- tests/ has no __init__

from corpus_toolkit.sources import changes  # noqa: E402

PAGE = b"<html><body><p>The requested page is not available right now.</p></body></html>"


def block_page(number):
    """As the state's site serves it: a new number for every request, written as if it were a tag."""
    return (b"<!doctype html><html><head><title>Support ID</title></head><body><p>Our security service, "
            b"which protects our customers and systems, has found a problem that keeps us from completing "
            b"your request.</p><p>Your support ID is: <%d>.</p><p>If you have come to this page in error, "
            b"please send us the number above.</p></body></html>" % number)


class IdenticalPageRun(_DriftRun):
    def serve_page(self, group, ids, body=PAGE):
        for i in ids:
            self.bodies[f"https://example.gov/{group}/{i}"] = body

    def read(self, name):
        return json.loads((self.root / name).read_text())

    def outcomes(self):
        return {s["id"]: s["outcome"] for s in self.read("source-outcomes.json")["sources"]}

    def state(self):
        return {r["id"]: r for r in self.read("drift-state.json")["sources"]}

    def manifest(self, group):
        return (self.root / "_meta" / "sources" / f"{group}.yml").read_text()


class WhatTheRunSaysTest(IdenticalPageRun):
    def test_ten_documents_that_all_return_one_page_were_not_checked_and_did_not_change(self):
        self.group("oar", 10, baseline="current")
        self.group("ok", 10, baseline="current")
        self.serve_page("oar", range(10))
        code, out, err = self.run_cli()
        self.assertEqual({self.outcomes()[f"oar-{i}"] for i in range(10)}, {"identical_page"})
        self.assertEqual({self.outcomes()[f"ok-{i}"] for i in range(10)}, {"unchanged"})
        self.assertEqual((self.root / "changed-sources.tsv").read_text(), "")
        self.assertIn("0 changed", out)
        totals = self.read("source-outcomes.json")["totals"]
        self.assertEqual((totals["identical_page"], totals["changed"], totals["unchanged"]), (10, 0, 10))

    def test_nine_documents_that_return_one_page_are_ordinary_drift(self):
        # the most addresses that hold one document today is nine
        self.group("oar", 9, baseline="current")
        self.group("ok", 11, baseline="current")
        self.serve_page("oar", range(9))
        self.run_cli()
        self.assertEqual({self.outcomes()[f"oar-{i}"] for i in range(9)}, {"changed"})
        self.assertNotIn("identical_page", self.read("source-outcomes.json")["totals"])

    def test_one_document_under_many_addresses_that_changes_is_ordinary_drift(self):
        self.group("das", 12, baseline="a" * 64)       # twelve addresses, one recorded document
        self.group("ok", 8, baseline="current")
        self.serve_page("das", range(12), b"<html><body><p>The 2027 edition.</p></body></html>")
        self.run_cli()
        self.assertEqual({self.outcomes()[f"das-{i}"] for i in range(12)}, {"changed"})

    def write_group(self, name, sources):
        rows = "".join(textwrap.indent(textwrap.dedent(row), "  ") for row in sources)
        (self.root / "_meta" / "sources" / f"{name}.yml").write_text("sources:\n" + rows)

    def test_many_sources_that_cite_one_address_are_one_document(self):
        # page anchors of one file; the baselines differ because they were recorded at different times
        self.write_group("code", [f"""\
            - id: "code-{i}"
              url: "https://example.gov/code.html#page={i}"
              format: html
              sha256: "{i:064x}"
            """ for i in range(1, 13)])
        self.bodies.update({f"https://example.gov/code.html#page={i}": PAGE for i in range(1, 13)})
        self.run_cli()
        self.assertEqual(set(self.outcomes().values()), {"changed"})

    def test_the_source_whose_own_document_is_that_page_is_unchanged(self):
        self.group("retired", 10, baseline="current")
        self.group("home", 1, baseline="current", start=50)      # a body no other source has
        self.group("ok", 9, baseline="current")
        self.serve_page("retired", range(10), self.bodies["https://example.gov/home/50"])
        self.run_cli()
        self.assertEqual(self.outcomes()["home-50"], "unchanged")
        self.assertEqual(self.outcomes()["retired-3"], "identical_page")

    def test_watched_values_that_agree_are_not_an_identical_page(self):
        self.write_group("api", [f"""\
            - id: "api-{i}"
              url: "https://example.gov/api/{i}.json"
              format: json
              watch: ["status"]
              sha256: "{i:064x}"
            """ for i in range(1, 13)])
        self.bodies.update({f"https://example.gov/api/{i}.json": b'{"status": "open", "n": %d}' % i
                            for i in range(1, 13)})
        self.run_cli()
        self.assertEqual(set(self.outcomes().values()), {"changed"})

    def test_the_group_line_and_the_group_finding_do_not_count_them(self):
        # twelve sources in one group: ten got the page, the other two really changed
        self.group("oar", 12, baseline="current")
        self.group("ok", 40, baseline="current")
        self.serve_page("oar", range(10))
        for i in (10, 11):
            self.bodies[f"https://example.gov/oar/{i}"] = b"<html><body><p>Amended rule %d.</p></body></html>" % i
        code, out, err = self.run_cli()
        self.assertIn("oar 2/12 [10 not compared]", out)
        self.assertIn("EVERY compared source changed: oar (2 of 2)", out)      # compared: two, not twelve
        groups = self.read("source-outcomes.json")["groups"]
        self.assertEqual((groups["oar"]["identical_page"], groups["oar"]["changed"]), (10, 2))

    def test_a_block_page_with_a_number_per_request_is_one_page_also_where_a_pdf_should_be(self):
        # six rules and six reports; by its raw bytes the page is a new one each time
        self.write_group("reports", [f"""\
            - id: "reports-{i}"
              url: "https://example.gov/reports/{i}.pdf"
              format: pdf
              sha256: "{f"{i:064x}" if i < 5 else ""}"
            """ for i in range(6)])
        self.group("oar", 6, baseline="current")
        self.group("ok", 60, baseline="current")
        self.bodies.update({f"https://example.gov/reports/{i}.pdf": block_page(7000 + i) for i in range(6)})
        self.bodies.update({f"https://example.gov/oar/{i}": block_page(8000 + i) for i in range(6)})
        before = self.manifest("reports")
        self.run_cli()
        self.assertEqual({v for k, v in self.outcomes().items() if not k.startswith("ok-")}, {"identical_page"})
        self.assertEqual(self.manifest("reports"), before)               # reports-5 was not seeded with it

    def test_an_entry_that_stands_twice_in_the_manifest_is_counted_twice(self):
        # as every other count of a run does: 11 of 52 entries is over 20%, 10 of 52 is not
        rows = [f"""\
            - id: "oar-{i}"
              url: "https://example.gov/oar/{i}"
              format: html
              sha256: "{i:064x}"
            """ for i in [*range(1, 11), 1]]
        self.write_group("oar", rows)
        self.group("ok", 41, baseline="current")
        self.serve_page("oar", range(1, 11))
        code, out, err = self.run_cli()
        self.assertEqual(code, 1)
        self.assertEqual(self.read("source-outcomes.json")["totals"]["identical_page"], 11)
        self.assertEqual(self.read("drift-state.json")["last_run"]["totals"]["identical_page"], 11)


class NeverABaselineTest(IdenticalPageRun):
    def test_a_source_without_a_baseline_is_not_seeded_with_that_page(self):
        self.group("new", 10, baseline=None)
        self.group("ok", 40, baseline="current")
        self.serve_page("new", range(10))
        before = self.manifest("new")
        self.run_cli()
        self.assertEqual(self.manifest("new"), before)
        self.assertEqual(self.outcomes()["new-0"], "identical_page")
        self.assertIsNone(self.state()["new-0"]["seeded_at"])
        self.assertNotIn("Seeded this run (10)", (self.root / "DRIFT.md").read_text())

    def test_the_recorder_counts_it_as_not_compared(self):
        self.group("new", 10, baseline=None)
        self.group("ok", 40, baseline="current")
        self.serve_page("new", range(10))
        code, out, err = self.run_cli()
        self.assertIn("0 baseline(s) written (0 seeded, 0 accepted), 40 already current, "
                      "0 left alone, 10 skipped (not compared).", out)

    def test_the_next_good_run_seeds_it(self):
        self.group("new", 10, baseline=None)
        self.group("ok", 40, baseline="current")
        good = {u: b for u, b in self.bodies.items()}
        self.serve_page("new", range(10))
        self.run_cli()
        self.bodies.update(good)
        self.run_cli()
        self.assertTrue(self.state()["new-0"]["seeded_at"])
        self.assertNotIn('sha256: ""', self.manifest("new"))

    def test_nine_new_addresses_of_one_document_are_seeded(self):
        self.group("new", 9, baseline=None)
        self.serve_page("new", range(9))
        self.run_cli()
        self.assertNotIn('sha256: ""', self.manifest("new"))

    def test_refresh_does_not_accept_that_page_for_a_document(self):
        self.group("oar", 10, baseline="current")
        self.group("real", 1, baseline="b" * 64)
        self.group("ok", 40, baseline="current")
        self.serve_page("oar", range(10))
        before = self.manifest("oar")
        self.run_cli("--record-baseline", "refresh")
        self.assertEqual(self.manifest("oar"), before)
        self.assertNotIn("b" * 64, self.manifest("real"))      # a real change is still accepted


class VerdictTest(IdenticalPageRun):
    def reasons(self):
        return self.read("drift-state.json")["last_run"]["red_reasons"]

    def test_over_twenty_percent_is_red_and_says_what_came_back(self):
        # the 2026-12-06 shape: most of one site
        self.group("oar", 12, baseline="current")
        self.group("ok", 8, baseline="current")
        self.serve_page("oar", range(12))
        code, out, err = self.run_cli()
        self.assertEqual(code, 1)
        [reason] = self.reasons()
        self.assertIn("one page for 12 source(s)", reason)
        self.assertIn("https://example.gov/oar/0", reason)          # an address to open and look at
        self.assertIn("over 20% of the run could not be checked", reason)
        self.assertNotIn("systemic fetch failure", err)             # nothing failed to answer
        self.assertIn("12 not compared (12 one page for many documents)", out)

    def test_under_twenty_percent_is_green_with_a_warning(self):
        self.group("oar", 10, baseline="current")
        self.group("ok", 40, baseline="current")
        self.serve_page("oar", range(10))
        with mock.patch.object(changes, "_annotate") as ann:
            code, out, err = self.run_cli()
        self.assertEqual((code, self.reasons()), (0, []))
        self.assertTrue(any("one page for 10 source(s)" in str(c) for c in ann.call_args_list))

    def test_it_counts_toward_the_red_line_together_with_the_failed_fetches(self):
        self.group("oar", 10, baseline="current")
        self.group("dead", 2, baseline="current")
        self.group("ok", 48, baseline="current")
        self.serve_page("oar", range(10))
        self.bodies["https://example.gov/dead/0"] = RuntimeError("boom")
        self.bodies["https://example.gov/dead/1"] = RuntimeError("boom")
        self.assertEqual(self.run_cli()[0], 0)                      # 12 of 60 is not over 20%
        self.group("dead", 3, baseline="current")
        for i in range(3):
            self.bodies[f"https://example.gov/dead/{i}"] = RuntimeError("boom")
        self.group("ok", 47, baseline="current")
        self.assertEqual(self.run_cli()[0], 1)                      # 13 of 60 is
        self.assertIn("one page for 10 source(s)", " | ".join(self.reasons()))

    def test_failures_that_are_over_the_line_alone_are_not_blamed_on_the_page(self):
        self.group("oar", 10, baseline="current")
        self.group("dead", 20, baseline="current")
        self.group("ok", 30, baseline="current")
        self.serve_page("oar", range(10))
        for i in range(20):
            self.bodies[f"https://example.gov/dead/{i}"] = RuntimeError("boom")
        self.run_cli()
        [reason] = self.reasons()
        self.assertIn("systemic fetch failure", reason)

    def test_strict_is_red_and_does_not_say_a_fetch_failed(self):
        self.group("oar", 10, baseline="current")
        self.group("ok", 40, baseline="current")
        self.serve_page("oar", range(10))
        self.assertEqual(self.run_cli("--strict")[0], 1)
        [reason] = self.reasons()
        self.assertIn("one page for many documents under --strict", reason)
        self.assertNotIn("a fetch failed", reason)


class WhatTheRunRemembersTest(IdenticalPageRun):
    def access(self):
        return {r["id"]: r["consecutive_failures"] for r in self.read("access-failures.json")["sources"]}

    def date(self, sid, **fields):
        """Date the state's record of one source back, as an earlier run would have left it."""
        data = self.read("drift-state.json")
        for r in data["sources"]:
            if r["id"] == sid:
                r.update(fields)
        (self.root / "drift-state.json").write_text(json.dumps(data))

    def test_a_change_an_earlier_run_saw_is_kept_and_marked_not_rechecked(self):
        self.group("oar", 10, baseline="current")
        self.group("ok", 40, baseline="current")
        self.bodies["https://example.gov/oar/3"] = b"<html><body><p>Amended rule text.</p></body></html>"
        self.run_cli()
        self.date("oar-3", first_changed_at="2026-11-05")
        before = self.state()["oar-3"]
        self.serve_page("oar", range(10))
        self.run_cli()
        after = self.state()["oar-3"]
        for k in ("outcome", "old", "new", "first_changed_at", "observed_at"):
            self.assertEqual(after[k], before[k], k)
        self.assertTrue(after["held_identical_page_at"])
        row = next(l for l in (self.root / "DRIFT.md").read_text().splitlines()
                   if "`oar-3`" in l and "2026-11-05" in l)
        self.assertIn("not re-checked", row)

    def test_a_group_that_got_one_page_did_not_all_change_together(self):
        # The page takes the place of every unchanged record, and the changed ones are held.
        # Counting the held ones says "2 of 2 changed together" of a run that compared none.
        self.group("oar", 12, baseline="current")
        self.group("ok", 40, baseline="current")
        for i in (3, 4):
            self.bodies[f"https://example.gov/oar/{i}"] = b"<html><body>Amended %d.</body></html>" % i
        self.run_cli()
        self.serve_page("oar", range(12))
        self.run_cli()
        self.assertEqual(self.state()["oar-3"]["outcome"], "changed")        # held
        self.assertIn("## Groups whose every compared source changed (0)",
                      (self.root / "DRIFT.md").read_text())

    def test_a_change_the_corpus_has_taken_in_is_not_held(self):
        # The corpus ingests the new version between the two runs, so its baseline moves. Holding the
        # old record would go on listing a source that agrees with the publisher as changed.
        self.group("oar", 10, baseline="current")
        self.group("ok", 40, baseline="current")
        self.bodies["https://example.gov/oar/3"] = b"<html><body><p>Amended rule text.</p></body></html>"
        self.run_cli()
        was = self.state()["oar-3"]
        manifest = self.root / "_meta" / "sources" / "oar.yml"
        manifest.write_text(manifest.read_text().replace(was["old"], was["new"]))
        self.serve_page("oar", range(10))
        self.run_cli()
        after = self.state()["oar-3"]
        self.assertEqual((after["outcome"], after["first_changed_at"]), ("identical_page", None))

    def test_a_change_to_that_very_page_is_not_held(self):
        # nine got it, which is ordinary drift; then twelve did, and the page belongs to none of them
        self.group("oar", 12, baseline="current")
        self.group("ok", 60, baseline="current")
        self.serve_page("oar", range(9))
        self.run_cli()
        self.assertEqual(self.state()["oar-0"]["outcome"], "changed")
        self.serve_page("oar", range(12))
        self.run_cli()
        self.assertEqual({self.state()[f"oar-{i}"]["outcome"] for i in range(12)}, {"identical_page"})
        self.assertIn("## Changed since baseline (0)", (self.root / "DRIFT.md").read_text())

    def test_a_limited_run_still_gets_to_every_source(self):
        # the ten that keep an earlier change were fetched too, so they go to the back of the queue
        self.group("a", 10, baseline="current")
        self.group("b", 30, baseline="current")
        for i in range(10):
            self.bodies[f"https://example.gov/a/{i}"] = b"<html><body>Amended %d.</body></html>" % i
        self.run_cli()
        for sid in self.state():
            self.date(sid, last_checked_at="2026-10-05" if sid.startswith("a-") else "2026-11-05")
        self.serve_page("a", range(10))
        reached = set()
        for _ in range(4):
            self.run_cli("--limit", "10")
            reached |= set(self.outcomes())
        self.assertEqual(len(reached), 40)

    def test_a_good_run_clears_the_mark(self):
        self.group("oar", 10, baseline="current")
        self.group("ok", 40, baseline="current")
        amended = b"<html><body><p>Amended rule text.</p></body></html>"
        self.bodies["https://example.gov/oar/3"] = amended
        good = dict(self.bodies)
        self.run_cli()
        self.serve_page("oar", range(10))
        self.run_cli()
        self.bodies.update(good)
        self.run_cli()
        self.assertEqual(self.state()["oar-3"]["outcome"], "changed")
        self.assertNotIn("held_identical_page_at", self.state()["oar-3"])
        self.assertEqual(self.access(), {})

    def test_it_is_a_failed_check_so_a_second_run_escalates_it(self):
        self.group("oar", 10, baseline="current")
        self.group("ok", 40, baseline="current")
        self.serve_page("oar", range(10))
        self.run_cli()
        self.assertEqual(self.access()["oar-0"], 1)
        code, out, err = self.run_cli()
        self.assertEqual(self.access()["oar-0"], 2)
        self.assertIn("10 access failure(s) past", err)
        row = next(l for l in (self.root / "DRIFT.md").read_text().splitlines()
                   if "`oar-0`" in l)
        self.assertIn("**escalated**", row)
        self.assertIn("one page for many documents", row)
        self.assertIn("that counts as a failed fetch", (self.root / "DRIFT.md").read_text())

    def test_the_report_names_the_page_and_an_address_to_open(self):
        self.group("oar", 10, baseline="current")
        self.group("ok", 40, baseline="current")
        self.serve_page("oar", range(10))
        self.run_cli()
        [page] = self.read("drift-state.json")["last_run"]["identical_pages"]
        self.assertEqual((page["sources"], page["example"]), (10, "https://example.gov/oar/0"))
        md = (self.root / "DRIFT.md").read_text()
        self.assertIn("10 one page for many documents", md)
        self.assertIn("https://example.gov/oar/0", md)

    def test_a_run_without_such_a_page_writes_none_of_it(self):
        self.group("oar", 9, baseline="current")
        self.group("ok", 40, baseline="current")
        self.serve_page("oar", range(9))
        self.run_cli()
        for name in ("source-outcomes.json", "drift-state.json", "access-failures.json", "DRIFT.md"):
            text = (self.root / name).read_text()
            self.assertNotIn("identical_page", text, name)
            self.assertNotIn("one page for", text, name)


if __name__ == "__main__":
    unittest.main()
