"""Semantic search recovers when the encoder comes up AFTER the corpus (corpus-toolkit#226).

WHAT HAPPENED. In a fresh Kubernetes deployment the corpora started ~20 minutes before the
shared encoder. `SemanticIndex` tried to load once, on the first query, failed to reach the
encoder, and cached that failure for the life of the process: every corpus served
keyword-only, with the encoder up and answering, until its pod was restarted. Nothing in
the logs or in `corpus_overview` said so. Compose hid it because the encoder is listed first
and usually wins the race.

These tests start a corpus with NO encoder listening, then bring a real HTTP encoder up on
that address, and assert what a caller can observe: `available()`, `corpus_overview()
["semantic"]`, `search_corpus` results, and the log. Time is moved by replacing the index's
clock, never by sleeping.
"""
import json
import logging
import socket
import subprocess
import textwrap
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

np = pytest.importorskip("numpy")

from corpus_toolkit.config import load as load_config  # noqa: E402
from corpus_toolkit.mcp.backends import FileBackend  # noqa: E402
from corpus_toolkit.mcp.framework import CorpusFramework  # noqa: E402
from corpus_toolkit.semantic import embedders as embedders_mod  # noqa: E402
from corpus_toolkit.semantic import search as search_mod  # noqa: E402

DIM = 8
MODEL = "test-encoder-v1"
LOGGER = "corpus_toolkit.semantic"


# ------------------------------------------------------------------ a real encoder service

class _Encoder:
    """The shared encoder's HTTP surface: GET /info, POST /encode. Every text encodes to
    the first basis vector, so the document whose row IS that vector ranks first."""

    def __init__(self, port: int):
        self.port = port
        self.server = None
        self.thread = None
        self.fail_queries = False    # True: /info and the dimension probe work, queries 500

    def start(self):
        enc = self

        class H(BaseHTTPRequestHandler):
            def _send(self, obj):
                body = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                self._send({"model": MODEL, "dim": DIM})

            def do_POST(self):  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                texts = json.loads(self.rfile.read(n))["texts"]
                if enc.fail_queries and texts != ["dimension probe"]:
                    self.send_response(500)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self._send({"vectors": [[1.0] + [0.0] * (DIM - 1) for _ in texts]})

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), H)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def encoder(monkeypatch):
    """An encoder address with NOTHING listening yet. `.start()` brings it up."""
    enc = _Encoder(_free_port())
    monkeypatch.setenv("CORPUS_SEMANTIC_ENCODER_URL", f"http://127.0.0.1:{enc.port}")
    yield enc
    enc.stop()


# ------------------------------------------------------------------ a corpus and its vectors

DOC = """---
schema_version: 1
id: {id}
title: "{title}"
doc_type: statute
citation: "{cite}"
authority_level: statute
issuing_body: "Test Body"
agency: statewide
source_url: "https://example.invalid/{id}"
source_format: html
retrieved: "2026-07-26"
source_sha256: "{sha}"
status: current
content_mode: verbatim
last_verified: "2026-07-26"
verified_by: "@test"
maintainer: "@test"
relationships: {{}}
tags: [t]
---

## At a glance

{glance}

## Full text

{body}
"""


def _write_artifact(d):
    """Two rows: ors-2.020 is the encoder's basis vector, so it is the semantic match."""
    d.mkdir(parents=True)
    vecs = np.zeros((2, DIM), dtype=np.int8)
    vecs[0, 1] = 127                      # ors-1.010
    vecs[1, 0] = 127                      # ors-2.020
    np.save(d / "vectors.i8.npy", vecs)
    (d / "chunks.jsonl").write_text(
        "\n".join(json.dumps({"doc_id": i, "ordinal": 0, "heading": None, "preview": ""})
                  for i in ("ors-1.010", "ors-2.020")) + "\n", encoding="utf-8")
    (d / "meta.json").write_text(json.dumps(
        {"backend": "sentence-transformers", "model": MODEL, "dim": DIM}))


@pytest.fixture
def artifact(tmp_path):
    d = tmp_path / "embeddings"
    _write_artifact(d)
    return d


@pytest.fixture
def corpus(tmp_path, artifact, monkeypatch):
    root = tmp_path / "corpus"
    (root / "statutes").mkdir(parents=True)
    (root / "_meta").mkdir()
    for d in [
        dict(id="ors-1.010", title="Water appropriation permits", cite="ORS 1.010",
             sha="a" * 64, glance="Permits for water.",
             body="A person may not appropriate water without a permit."),
        dict(id="ors-2.020", title="Records retention schedules", cite="ORS 2.020",
             sha="b" * 64, glance="Retention.",
             body="An agency keeps each record for the period the schedule sets."),
    ]:
        (root / "statutes" / f"{d['id']}.md").write_text(DOC.format(**d))
    (root / "_meta" / "corpus.yml").write_text(textwrap.dedent("""
        corpus:
          id: test-corpus
          name: Test Corpus
          jurisdiction: oregon
          archetype: document
        content_roots:
          - path: statutes
            doc_type: statute
        graph_path: _meta/graph.json
        plugins:
          semantic_search_module: "corpus_toolkit.semantic.search"
    """).strip() + "\n")
    (root / "_meta" / "graph.json").write_text(json.dumps({"nodes": [], "edges": []}))
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-qm", "c"], cwd=root, check=True)
    monkeypatch.setenv("CORPUS_SEMANTIC_DIR", str(artifact))
    return root


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _index(directory, clock):
    ix = search_mod.SemanticIndex(directory)
    ix._clock = clock
    return ix


def _warnings(caplog):
    return [r for r in caplog.records
            if r.name == LOGGER and r.levelno == logging.WARNING]


# ------------------------------------------------------------------------------ the index

def test_starts_without_an_encoder_then_recovers_when_one_comes_up(
        artifact, encoder, monkeypatch, caplog):
    """The incident, end to end: no encoder at first query, encoder up later, semantic
    search back WITHOUT a restart."""
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    monkeypatch.setenv("CORPUS_SEMANTIC_RETRY_SECONDS", "30")
    clock = _Clock()
    ix = _index(artifact, clock)

    assert ix.available() is False
    st = ix.status()
    assert st["available"] is False
    assert st["reason"].startswith("query encoder unavailable")
    assert st["encoder_model"] is None
    assert st["artifact_model"] == MODEL, "the vectors loaded; only the encoder is missing"

    encoder.start()
    # Not before the interval: a corpus with a dead encoder must not probe on every query.
    clock.t += 29
    assert ix.available() is False
    clock.t += 1
    assert ix.available() is True, "semantic search did not recover after the encoder came up"
    st = ix.status()
    assert st == {"available": True, "reason": None, "encoder_model": MODEL}
    assert ix.rank("anything", 2)[0] == "ors-2.020"

    assert len(_warnings(caplog)) == 1, "the fallback must be ONE warning, not one per retry"
    assert any(r.levelno == logging.INFO and "available again" in r.getMessage()
               for r in caplog.records if r.name == LOGGER)


def test_a_retry_reprobes_the_encoder_without_rereading_the_vectors(
        artifact, encoder, monkeypatch):
    monkeypatch.setenv("CORPUS_SEMANTIC_RETRY_SECONDS", "0")
    calls = []
    real = search_mod._load_artifact
    monkeypatch.setattr(search_mod, "_load_artifact",
                        lambda d: calls.append(d) or real(d))
    ix = _index(artifact, _Clock())

    assert not ix.available()
    assert not ix.available()
    encoder.start()
    assert ix.available()
    assert len(calls) == 1, f"the artifact was read {len(calls)} times; it loaded the first"


def test_a_missing_artifact_is_retried_too(tmp_path, encoder, monkeypatch):
    """A volume that mounts late is the same race as an encoder that starts late."""
    monkeypatch.setenv("CORPUS_SEMANTIC_RETRY_SECONDS", "0")
    encoder.start()
    d = tmp_path / "late-mount"
    ix = _index(d, _Clock())

    assert not ix.available()
    assert ix.status()["reason"].startswith("artifact could not be loaded")
    _write_artifact(d)
    assert ix.available()


def test_an_encoder_that_dies_mid_run_degrades_and_comes_back(
        artifact, encoder, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    monkeypatch.setenv("CORPUS_SEMANTIC_RETRY_SECONDS", "30")
    clock = _Clock()
    encoder.start()
    ix = _index(artifact, clock)
    assert ix.available()

    encoder.stop()
    assert ix.rank_chunks("anything", 2) == [], "a dead encoder must degrade, not raise"
    assert ix.last_query_failed() is True
    assert ix.rank("anything", 2) == []
    assert ix.available() is True, "two failed searches must not drop the encoder yet"
    assert ix.rank("anything", 2) == []
    assert ix.available() is False, "the third consecutive failure drops it"
    assert ix.status()["reason"].startswith("query encoder failed during a search")
    assert len(_warnings(caplog)) == 1

    encoder.start()
    clock.t += 30
    assert ix.available()
    assert ix.rank("anything", 2)[0] == "ors-2.020"


def test_the_warning_names_the_cause_but_status_does_not_leak_the_url(
        artifact, encoder, caplog):
    """The full exception (which carries the encoder's internal address) goes to the
    server log; the public tool response says only which stage failed and how."""
    caplog.set_level(logging.WARNING, logger=LOGGER)
    ix = _index(artifact, _Clock())
    assert not ix.available()

    (w,) = _warnings(caplog)
    assert "keyword-only" in w.getMessage() and str(artifact) in w.getMessage()
    assert str(encoder.port) not in json.dumps(ix.status())


@pytest.mark.parametrize("raw, want", [
    (None, 30.0), ("", 30.0), ("5", 5.0), ("0", 0.0), ("-1", 30.0), ("soon", 30.0)])
def test_retry_interval_parsing_never_raises(monkeypatch, raw, want):
    if raw is None:
        monkeypatch.delenv("CORPUS_SEMANTIC_RETRY_SECONDS", raising=False)
    else:
        monkeypatch.setenv("CORPUS_SEMANTIC_RETRY_SECONDS", raw)
    assert search_mod.retry_seconds() == want


def test_the_info_probe_uses_the_short_timeout(monkeypatch):
    """The retry runs inside a search, so a hung encoder must cost seconds, not 30."""
    seen = []

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"model": MODEL, "dim": DIM}).encode()

    monkeypatch.setattr(embedders_mod.urllib.request, "urlopen",
                        lambda req, timeout: seen.append(timeout) or _Resp())
    monkeypatch.setenv("CORPUS_SEMANTIC_ENCODER_URL", "http://encoder.invalid")
    monkeypatch.setenv("CORPUS_SEMANTIC_PROBE_TIMEOUT", "2")
    emb = embedders_mod.make_embedder("sentence-transformers", DIM, MODEL)
    assert seen == [2.0]
    assert emb.timeout == 30.0, "the /encode timeout is unchanged"


def test_the_load_time_dimension_probe_uses_the_short_timeout_too(monkeypatch):
    """A load attempt is /info AND a one-text /encode. An encoder that answers /info but
    hangs on /encode (warming up) must cost the searching request the probe timeout for
    both, not 5 s + 30 s. A real query encode keeps the long timeout."""
    seen = []

    class _Resp:
        def __init__(self, req):
            self.req = req

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            if self.req.data is None:
                return json.dumps({"model": MODEL, "dim": DIM}).encode()
            n = len(json.loads(self.req.data)["texts"])
            return json.dumps({"vectors": [[1.0] + [0.0] * (DIM - 1)] * n}).encode()

    monkeypatch.setattr(embedders_mod.urllib.request, "urlopen",
                        lambda req, timeout: seen.append((req.full_url, timeout)) or _Resp(req))
    monkeypatch.setenv("CORPUS_SEMANTIC_ENCODER_URL", "http://encoder.invalid")
    monkeypatch.setenv("CORPUS_SEMANTIC_PROBE_TIMEOUT", "2")
    emb = search_mod._connect_embedder(
        {"backend": "sentence-transformers", "model": MODEL, "dim": DIM})
    assert seen == [("http://encoder.invalid/info", 2.0),
                    ("http://encoder.invalid/encode", 2.0)]
    emb.encode(["a real query"])
    assert seen[-1] == ("http://encoder.invalid/encode", 30.0)


# ------------------------------------------------------- deterministic failures, backoff

def _write_mismatched_artifact(d):
    _write_artifact(d)
    np.save(d / "vectors.i8.npy", np.zeros((3, DIM), dtype=np.int8))   # 3 rows, 2 chunks


def test_a_deterministic_artifact_failure_is_not_retried(tmp_path, encoder, monkeypatch, caplog):
    """'vectors/chunks length mismatch' cannot heal. Retrying re-reads the whole matrix and
    re-parses chunks.jsonl for nothing (hundreds of MB on the largest corpus)."""
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    monkeypatch.setenv("CORPUS_SEMANTIC_RETRY_SECONDS", "0")
    encoder.start()
    d = tmp_path / "stale"
    _write_mismatched_artifact(d)
    calls = []
    real = search_mod._load_artifact
    monkeypatch.setattr(search_mod, "_load_artifact", lambda x: calls.append(x) or real(x))
    clock = _Clock()
    ix = _index(d, clock)

    for _ in range(5):
        assert ix.available() is False
        clock.t += 3600
    assert len(calls) == 1, f"a deterministic failure was retried {len(calls) - 1} times"
    st = ix.status()
    assert st["reason"] == "artifact could not be loaded (ValueError; not retried)"
    assert st["retrying"] is False
    (w,) = _warnings(caplog)
    assert "NOT retried" in w.getMessage()


def test_an_encoder_serving_another_model_is_not_reprobed(artifact, encoder, monkeypatch):
    monkeypatch.setenv("CORPUS_SEMANTIC_RETRY_SECONDS", "0")
    encoder.start()
    meta = json.loads((artifact / "meta.json").read_text())
    meta["model"] = "some-other-model"
    (artifact / "meta.json").write_text(json.dumps(meta))
    probes = []
    real = search_mod._connect_embedder
    monkeypatch.setattr(search_mod, "_connect_embedder", lambda m: probes.append(1) or real(m))
    clock = _Clock()
    ix = _index(artifact, clock)
    for _ in range(4):
        assert ix.available() is False
        clock.t += 3600
    assert len(probes) == 1
    assert ix.status()["reason"] == "query encoder unavailable (ValueError; not retried)"


def test_transient_failures_back_off_exponentially_to_a_ceiling(artifact, encoder, monkeypatch):
    monkeypatch.setenv("CORPUS_SEMANTIC_RETRY_SECONDS", "30")
    clock = _Clock()
    ix = _index(artifact, clock)
    waits = []
    for _ in range(6):
        assert ix.available() is False
        waits.append(ix._retry_at - clock.t)
        clock.t = ix._retry_at
    assert waits == [30, 60, 120, 240, 300, 300]
    assert ix.status()["retrying"] is True

    encoder.start()
    assert ix.available() is True
    assert ix._failures == 0, "recovery resets the backoff"


def test_a_retry_in_progress_does_not_stall_concurrent_searches(artifact, monkeypatch):
    """Only the first load blocks other callers. While one request retries (holding the
    lock across network I/O), another must answer keyword-only at once, not queue."""
    monkeypatch.setenv("CORPUS_SEMANTIC_RETRY_SECONDS", "0")
    ix = _index(artifact, _Clock())
    assert ix.available() is False          # first load: encoder unreachable
    assert ix._lock.acquire()               # another request is mid-retry
    try:
        done = threading.Event()
        result = []
        t = threading.Thread(target=lambda: (result.append(ix.rank("q", 2)), done.set()))
        t.start()
        assert done.wait(2), "a search queued behind a retry in progress"
        assert result == [[]]
    finally:
        ix._lock.release()


# ------------------------------------------------------- corpus_overview and search_corpus

def test_corpus_overview_reports_semantic_and_follows_recovery(corpus, encoder, monkeypatch):
    monkeypatch.setenv("CORPUS_SEMANTIC_RETRY_SECONDS", "0")
    calls = []
    real = search_mod._load_artifact
    monkeypatch.setattr(search_mod, "_load_artifact", lambda d: calls.append(d) or real(d))
    fw = CorpusFramework(load_config(str(corpus / "_meta" / "corpus.yml")))

    # corpus_overview never loads or probes: it is the cheap front door a gateway fans out
    # under a deadline.
    # `index` (does the index match the content, #257) is its own block with its own tests
    # in test_semantic_provenance.py; it moves once, checking -> a verdict, so it is taken
    # out here to keep this test about the load state.
    # Settled first, so the stability assertions below compare the whole block, `index`
    # included: it changes once, and only before this wait returns.
    assert fw._semantic.wait_for_freshness(10)

    def overview_semantic():
        sem = dict(fw.corpus_overview()["semantic"])
        assert "index" in sem
        sem.pop("index")
        return sem

    sem = overview_semantic()
    assert sem == {"available": False, "encoder_model": None,
                   "reason": "not loaded yet (loads on the first search)"}
    assert calls == [], "corpus_overview loaded the artifact"

    # Keyword-only meanwhile: the semantic match has no keyword overlap, so it is absent.
    hits = fw.backend.search("public records", mode="hybrid")
    assert "ors-2.020" not in [h["id"] for h in hits]
    sem = overview_semantic()
    assert sem["available"] is False
    assert sem["reason"].startswith("query encoder unavailable")
    assert sem["retrying"] is True
    assert overview_semantic() == sem and \
        fw.corpus_overview()["semantic"] == fw.corpus_overview()["semantic"], \
        "the semantic block must not change between calls (parity tooling diffs it)"

    encoder.start()
    hits = fw.backend.search("public records", mode="hybrid")
    sem = overview_semantic()
    assert sem == {"available": True, "reason": None, "encoder_model": MODEL}
    hits = fw.backend.search("public records", mode="hybrid")
    assert [h["id"] for h in hits][:1] == ["ors-2.020"], \
        "the semantic-only match must come back once the encoder is up"
    assert "semantic match" in hits[0]["snippet"]


def test_corpus_overview_without_a_semantic_module(tmp_path):
    root = tmp_path / "plain"
    (root / "_meta").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "_meta" / "corpus.yml").write_text(textwrap.dedent("""
        corpus:
          id: plain
          name: plain
          jurisdiction: test
          archetype: document
        content_roots:
          - path: docs
            doc_type: statute
    """).strip() + "\n")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    sem = CorpusFramework(load_config(str(root / "_meta" / "corpus.yml"))) \
        .corpus_overview()["semantic"]
    assert sem["available"] is False
    assert "no semantic_search_module" in sem["reason"]


def test_a_legacy_module_without_status_is_reported_from_available(corpus):
    fw = CorpusFramework(load_config(str(corpus / "_meta" / "corpus.yml")))

    class _Old:
        def available(self):
            return False

        def rank(self, q, w):
            return []

    fw._semantic = _Old()
    assert fw.corpus_overview()["semantic"] == {
        "available": False, "encoder_model": None,
        "reason": "semantic module reports unavailable"}


def test_a_legacy_module_whose_available_raises_does_not_break_corpus_overview(corpus):
    """corpus_overview is the mandatory front door; a custom module's failure must cost it
    the `semantic` field, never the call."""
    fw = CorpusFramework(load_config(str(corpus / "_meta" / "corpus.yml")))

    class _Raises:
        def available(self):
            raise RuntimeError("lazy load blew up")

        def rank(self, q, w):
            return []

    fw._semantic = _Raises()
    assert fw.corpus_overview()["semantic"] == {
        "available": False, "encoder_model": None,
        "reason": "semantic module available() raised RuntimeError"}


def test_semantic_mode_falls_back_to_keyword_when_the_encoder_fails_mid_search(corpus):
    """available() said yes, then the ranker had nothing: serve the keyword ranking, as
    the up-front degrade does, rather than [] for words that are in the corpus."""
    class _DiesOnRank:
        def __init__(self):
            self.up = True

        def available(self):
            return self.up

        def rank(self, query, want):
            self.up = False
            return []

    be = FileBackend(load_config(str(corpus / "_meta" / "corpus.yml")), _DiesOnRank())
    hits = be.search("permit", mode="semantic")
    assert [h["id"] for h in hits] == ["ors-1.010"]


def test_semantic_mode_falls_back_with_the_real_index_and_no_retry_delay(corpus, encoder,
                                                                        monkeypatch):
    """The fallback must not depend on a retry being 'not due yet'. With
    CORPUS_SEMANTIC_RETRY_SECONDS=0 and an encoder that answers its probes but fails
    queries (flapping), asking available() again would re-probe, succeed, and leave
    mode="semantic" answering []. The index's own failure flag does not care."""
    monkeypatch.setenv("CORPUS_SEMANTIC_RETRY_SECONDS", "0")
    encoder.start()
    be = FileBackend(load_config(str(corpus / "_meta" / "corpus.yml")),
                     search_mod.SemanticIndex(corpus.parent / "embeddings"))
    assert be.search("permit", mode="semantic")[0]["id"] == "ors-2.020"   # semantic works

    encoder.fail_queries = True
    for _ in range(4):        # past ENCODER_FAILURES_TO_DROP, so drop + re-probe happen too
        hits = be.search("permit", mode="semantic")
        assert [h["id"] for h in hits] == ["ors-1.010"], "mode=semantic answered [] or junk"


def test_a_failure_on_a_stale_encoder_does_not_drop_a_fresh_one(artifact, encoder, monkeypatch):
    monkeypatch.setenv("CORPUS_SEMANTIC_RETRY_SECONDS", "0")
    encoder.start()
    ix = _index(artifact, _Clock())
    assert ix.available()
    stale = ix._index
    ix._index = None                         # another thread dropped it ...
    assert ix.available()                    # ... and a retry reloaded it
    fresh = ix._index
    assert fresh is not stale
    for _ in range(ix.ENCODER_FAILURES_TO_DROP):
        ix._encoder_failed(stale, TimeoutError("late report from an old search"))
    assert ix._index is fresh
