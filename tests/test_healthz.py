"""`GET <path>/healthz` (corpus-toolkit#228): the compose healthcheck chain's rules, in-process.

One test per way the chain could fail, one per way it deliberately could NOT (an unreachable
encoder), and a real-socket test of the mounted route, because the route's two load-bearing
properties -- where it is mounted and that the SDK's Host allow-list does not 421 a probe --
are behaviours a direct call to `check()` cannot see.
"""
import http.server
import json
import socket
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from corpus_toolkit.mcp import health

MODEL, DIM = "BAAI/bge-m3", 1024


def _corpus(tmp_path, *, docs=10, semantic=True, n_chunks=5, vectors=True,
            meta=True, retrieval_module=None):
    """A corpus root with the on-disk shape the chain reads, and a config pointing at it."""
    cache = tmp_path / "_meta" / ".cache"
    cache.mkdir(parents=True)
    con = sqlite3.connect(cache / "fts.db")
    con.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
    con.execute("INSERT INTO meta VALUES ('state', 'abc123:deadbeef')")
    con.execute("CREATE TABLE docs (id TEXT)")
    con.executemany("INSERT INTO docs VALUES (?)", [(str(i),) for i in range(docs)])
    con.commit()
    con.close()
    emb = tmp_path / "_meta" / "embeddings"
    emb.mkdir(parents=True)
    if meta:
        (emb / "meta.json").write_text(json.dumps(
            {"n_chunks": n_chunks, "model": MODEL, "dim": DIM, "backend": "remote"}))
    if vectors:
        (emb / "vectors.i8.npy").write_bytes(b"\x93NUMPY")
    return SimpleNamespace(
        root=tmp_path,
        semantic_search_module="corpus_toolkit.semantic.search" if semantic else None,
        retrieval_module=retrieval_module)


@pytest.fixture(autouse=True)
def _no_semantic_dir_override(monkeypatch):
    # artifact_dir() honours CORPUS_SEMANTIC_DIR first; a developer's shell must not
    # point these tests at a real artifact.
    monkeypatch.delenv("CORPUS_SEMANTIC_DIR", raising=False)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def encoder():
    """A stand-in encoder whose /info answer each test sets. Yields (url, set_answer)."""
    answer = {"body": json.dumps({"model": MODEL, "dim": DIM}).encode(), "status": 200}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(answer["status"] if self.path == "/info" else 404)
            self.end_headers()
            if self.path == "/info":
                self.wfile.write(answer["body"])

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def set_answer(body, status=200):
        answer["body"] = body if isinstance(body, bytes) else json.dumps(body).encode()
        answer["status"] = status

    yield f"http://127.0.0.1:{srv.server_address[1]}", set_answer
    srv.shutdown()


# ------------------------------------------------------------------------- passing cases

def test_healthy_corpus_reports_every_field(tmp_path, encoder):
    url, _ = encoder
    ok, body = health.check(_corpus(tmp_path, docs=10),
                            env={"MIN_DOCS": "10", "CORPUS_SEMANTIC_ENCODER_URL": url})
    assert ok, body
    assert body["failures"] == []
    assert body["fts_docs"] == 10 and body["fts_min_docs"] == 10
    assert body["head"] == "abc123"
    assert body["embeddings"] == {"n_chunks": 5, "model": MODEL, "dim": DIM}
    assert body["encoder"] == {"reachable": True, "model_match": True}
    assert body["semantic"] == "on"


def test_encoder_url_unset_is_not_a_failure(tmp_path):
    """The chain fetched an empty URL, failed, and `|| true` swallowed it."""
    ok, body = health.check(_corpus(tmp_path), env={"MIN_DOCS": "1"})
    assert ok, body
    assert body["encoder"] == {"reachable": False, "model_match": None}


def test_encoder_unreachable_is_not_a_failure(tmp_path):
    ok, body = health.check(_corpus(tmp_path), env={
        "MIN_DOCS": "1", "CORPUS_SEMANTIC_ENCODER_URL": f"http://127.0.0.1:{_free_port()}"})
    assert ok, body
    assert body["encoder"]["reachable"] is False


def test_encoder_http_error_counts_as_unreachable(tmp_path, encoder):
    """urlopen raises on a 5xx, which the chain's `|| true` swallowed."""
    url, set_answer = encoder
    set_answer(b"down", status=503)
    ok, body = health.check(_corpus(tmp_path),
                            env={"MIN_DOCS": "1", "CORPUS_SEMANTIC_ENCODER_URL": url})
    assert ok, body
    assert body["encoder"]["reachable"] is False


def test_semantic_off_skips_embeddings_and_encoder(tmp_path):
    cfg = _corpus(tmp_path, semantic=False, meta=False, vectors=False)
    ok, body = health.check(cfg, env={"MIN_DOCS": "1"})
    assert ok, body
    assert body["semantic"] == "off"
    assert body["embeddings"] is None and body["encoder"] is None


def test_non_file_backend_skips_the_fts_count(tmp_path):
    cfg = _corpus(tmp_path, docs=0, retrieval_module="src.api:Backend")
    ok, body = health.check(cfg, env={"MIN_DOCS": "500"})
    assert ok, body
    assert body["fts_docs"] is None


def test_shallow_check_reads_nothing(tmp_path):
    """?deep=0 must answer even when everything the deep check reads is missing."""
    cfg = SimpleNamespace(root=tmp_path / "does-not-exist",
                          semantic_search_module="x", retrieval_module=None)
    assert health.check(cfg, deep=False, env={}) == (True, {"ok": True, "deep": False})


# ------------------------------------------------------------------------- failure modes

def _fails(cfg, env, needle):
    ok, body = health.check(cfg, env=env)
    assert not ok, body
    assert body["ok"] is False
    assert any(needle in f for f in body["failures"]), body["failures"]
    return body


def test_below_min_docs_fails(tmp_path):
    _fails(_corpus(tmp_path, docs=9), {"MIN_DOCS": "10"}, "below MIN_DOCS=10")


def test_empty_index_fails_at_the_lowest_floor(tmp_path):
    body = _fails(_corpus(tmp_path, docs=0), {"MIN_DOCS": "1"}, "below MIN_DOCS=1")
    assert body["fts_min_docs"] == 1


def test_unset_min_docs_fails_on_the_file_backend(tmp_path):
    """The chains hard-code each corpus's floor (`n >= 200`); no deployment sets MIN_DOCS.
    Defaulting it would silently drop the truncated-index guard on the first deployment
    that switched its probe without adding the variable. A healthy index still fails."""
    body = _fails(_corpus(tmp_path, docs=10), {}, "MIN_DOCS is unset")
    assert body["fts_min_docs"] is None
    assert body["fts_docs"] == 10


def test_unset_min_docs_is_fine_without_the_file_backend(tmp_path):
    """No fts.db to count, so no floor to require."""
    cfg = _corpus(tmp_path, retrieval_module="src.api:Backend")
    ok, body = health.check(cfg, env={})
    assert ok, body
    assert body["fts_min_docs"] is None


def test_unparseable_min_docs_fails_rather_than_defaulting(tmp_path):
    _fails(_corpus(tmp_path, docs=10), {"MIN_DOCS": "5O000"}, "not an integer")


def test_missing_fts_index_fails(tmp_path):
    cfg = _corpus(tmp_path)
    (tmp_path / "_meta" / ".cache" / "fts.db").unlink()
    _fails(cfg, {}, "no FTS index")


def test_corrupt_fts_index_fails(tmp_path):
    cfg = _corpus(tmp_path)
    (tmp_path / "_meta" / ".cache" / "fts.db").write_bytes(b"not a sqlite file" * 100)
    _fails(cfg, {}, "FTS index unreadable")


def test_missing_embeddings_meta_fails(tmp_path):
    _fails(_corpus(tmp_path, meta=False), {}, "no embeddings meta.json")


def test_missing_embeddings_vectors_fails(tmp_path):
    _fails(_corpus(tmp_path, vectors=False), {}, "no embeddings vectors")


def test_zero_chunks_fails(tmp_path):
    _fails(_corpus(tmp_path, n_chunks=0), {}, "no chunks")


def test_unreadable_embeddings_meta_fails(tmp_path):
    cfg = _corpus(tmp_path)
    (tmp_path / "_meta" / "embeddings" / "meta.json").write_text("{not json")
    _fails(cfg, {}, "meta.json unreadable")


def test_embeddings_meta_that_is_not_an_object_fails(tmp_path):
    """Valid JSON, wrong shape: the chain's `.get` raised AttributeError and failed."""
    cfg = _corpus(tmp_path)
    (tmp_path / "_meta" / "embeddings" / "meta.json").write_text("[1, 2, 3]")
    _fails(cfg, {"MIN_DOCS": "1"}, "not a JSON object")


@pytest.mark.parametrize("n_chunks", ["5", None, [5]])
def test_non_numeric_n_chunks_fails_as_in_the_chain(tmp_path, n_chunks):
    """The chain compared `n_chunks > 0`, which raises TypeError on a string or null, so
    "5" failed there and must fail here (int("5") would have passed it)."""
    _fails(_corpus(tmp_path, n_chunks=n_chunks), {"MIN_DOCS": "1"}, "not a number")


def test_missing_n_chunks_key_fails(tmp_path):
    """`.get('n_chunks', 0)`: a meta.json without the key holds no chunks."""
    cfg = _corpus(tmp_path)
    (tmp_path / "_meta" / "embeddings" / "meta.json").write_text(
        json.dumps({"model": MODEL, "dim": DIM}))
    _fails(cfg, {"MIN_DOCS": "1"}, "no chunks")


def test_embeddings_failure_with_a_reachable_encoder_reports_only_that_failure(
        tmp_path, encoder):
    """meta.json missing, encoder up: there is nothing to compare the encoder against, so
    it is reported reachable with model_match None and only the embeddings failure listed."""
    url, _ = encoder
    body = _fails(_corpus(tmp_path, meta=False),
                  {"MIN_DOCS": "1", "CORPUS_SEMANTIC_ENCODER_URL": url},
                  "no embeddings meta.json")
    assert body["encoder"] == {"reachable": True, "model_match": None}
    assert len(body["failures"]) == 1, body["failures"]


def test_semantic_dir_override_is_honoured(tmp_path, monkeypatch):
    """The artifact is read where the serve side reads it, so a volume mounted elsewhere
    via CORPUS_SEMANTIC_DIR is checked rather than the empty default path."""
    cfg = _corpus(tmp_path)
    monkeypatch.setenv("CORPUS_SEMANTIC_DIR", str(tmp_path / "elsewhere"))
    _fails(cfg, {}, "elsewhere")


def test_reachable_encoder_with_wrong_model_fails(tmp_path, encoder):
    url, set_answer = encoder
    set_answer({"model": "some/other-model", "dim": DIM})
    body = _fails(_corpus(tmp_path), {"CORPUS_SEMANTIC_ENCODER_URL": url}, "some/other-model")
    assert body["encoder"] == {"reachable": True, "model_match": False}


def test_reachable_encoder_with_wrong_dim_fails(tmp_path, encoder):
    url, set_answer = encoder
    set_answer({"model": MODEL, "dim": 768})
    body = _fails(_corpus(tmp_path), {"CORPUS_SEMANTIC_ENCODER_URL": url}, "dim 768")
    assert body["encoder"]["model_match"] is False


def test_reachable_encoder_with_unparseable_info_fails(tmp_path, encoder):
    """The chain wrote the bytes, then json.loads crashed and exited 1."""
    url, set_answer = encoder
    set_answer(b"<html>proxy error</html>")
    _fails(_corpus(tmp_path), {"CORPUS_SEMANTIC_ENCODER_URL": url}, "not a usable answer")


# ------------------------------------------------------------------------- the served route

def test_healthz_path_sits_under_the_mcp_mount():
    assert health.healthz_path("/oregon-audits/mcp") == "/oregon-audits/mcp/healthz"
    assert health.healthz_path("/mcp/") == "/mcp/healthz"


def _get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_mounted_route_answers_200_then_503_and_ignores_the_host_allow_list(tmp_path,
                                                                          monkeypatch):
    """Real server, real socket. A probe from the orchestrator carries the pod IP as Host,
    which the SDK's DNS-rebinding allow-list would 421; the healthz route must not sit
    behind it. And the MCP route must still be where it was."""
    import uvicorn

    from corpus_toolkit.mcp import sdk

    monkeypatch.setenv("MIN_DOCS", "1")
    cfg = _corpus(tmp_path, docs=3)
    security = sdk.TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1:*"], allowed_origins=["http://127.0.0.1:*"])
    port = _free_port()
    kw = sdk.http_kwargs(host="127.0.0.1", port=port, path="/c/mcp",
                         transport_security=security)
    app = sdk.build_http_app(sdk.Server("test"), kw)
    path = health.mount(app, cfg, "/c/mcp")
    assert path == "/c/mcp/healthz"
    assert "/c/mcp" in [getattr(r, "path", None) for r in app.routes]

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        base = f"http://127.0.0.1:{port}{path}"
        foreign_host = {"Host": "10.1.2.3:8000"}
        # Proof the allow-list is live on this app, so the 200 below means something.
        req = urllib.request.Request(f"http://127.0.0.1:{port}/c/mcp", headers=foreign_host)
        with pytest.raises(urllib.error.HTTPError) as rejected:
            urllib.request.urlopen(req, timeout=10)
        assert rejected.value.code == 421

        status, body = _get(base, foreign_host)
        assert status == 200, body
        assert body["fts_docs"] == 3

        (tmp_path / "_meta" / "embeddings" / "vectors.i8.npy").unlink()
        status, body = _get(base, foreign_host)
        assert status == 503, body
        assert any("no embeddings vectors" in f for f in body["failures"])

        status, body = _get(base + "?deep=0", foreign_host)
        assert status == 200 and body == {"ok": True, "deep": False}
    finally:
        server.should_exit = True


# ------------------------------------------------------------------------- through main()

CORPUS_YML = """\
corpus:
  id: "t"
  name: "T"
  jurisdiction: "oregon"
  archetype: "document"
  schema_version: 1
  contract_version: 1
content_roots:
  - path: "docs"
    doc_type: doc
disclaimer_marker: "NON-AUTHORITATIVE"
"""


def test_corpus_mcp_serve_main_serves_healthz_through_the_cors_wrap(tmp_path, monkeypatch):
    """The user-facing claim: `corpus-mcp-serve --http` itself answers GET <path>/healthz.

    Driven through `server.main()` with only the final `run_http_app` replaced, and the
    route probed INSIDE that replacement, on the exact object main() hands over to be
    served. So the test fails if main() stops mounting the route, mounts it on an app
    other than the one served, or mounts it only after serving has begun (in production
    run_http_app never returns, so anything after it never happens). --allowed-origin is
    set so the CORS-wrapped app is the one under test."""
    import uvicorn

    from corpus_toolkit.mcp import sdk, server

    # A real corpus: main() builds its own FTS index from it, so the count is the server's.
    (tmp_path / "_meta").mkdir()
    (tmp_path / "_meta" / "corpus.yml").write_text(CORPUS_YML)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "alpha.md").write_text(
        "---\nschema_version: 1\ncorpus: t\nid: alpha\ntitle: Alpha\ndoc_type: doc\n---\n\n"
        "NON-AUTHORITATIVE test document.\n")
    monkeypatch.setenv("MIN_DOCS", "1")
    port = _free_port()
    origin = "https://claude.ai"
    monkeypatch.setattr("sys.argv", [
        "corpus-mcp-serve", "--config", str(tmp_path / "_meta" / "corpus.yml"), "--http",
        "--host", "127.0.0.1", "--port", str(port), "--path", "/t/mcp",
        "--allowed-origin", origin])

    seen = {}

    def run_and_probe(mcp, served, kwargs):
        uv = uvicorn.Server(uvicorn.Config(served, host="127.0.0.1", port=port,
                                           log_level="error"))
        threading.Thread(target=uv.run, daemon=True).start()
        for _ in range(100):
            if uv.started:
                break
            time.sleep(0.05)
        try:
            base = f"http://127.0.0.1:{port}/t/mcp/healthz"
            req = urllib.request.Request(base, headers={"Origin": origin})
            with urllib.request.urlopen(req, timeout=10) as r:
                seen["status"], seen["body"] = r.status, json.loads(r.read())
                seen["acao"] = r.headers.get("access-control-allow-origin")
            seen["shallow"] = _get(base + "?deep=0")
        finally:
            uv.should_exit = True

    monkeypatch.setattr(sdk, "run_http_app", run_and_probe)
    server.main()

    assert seen.get("status") == 200, seen
    assert seen["body"]["ok"] is True and seen["body"]["fts_docs"] == 1
    assert seen["acao"] == origin, "the probed app was not the CORS-wrapped one main() serves"
    assert seen["shallow"] == (200, {"ok": True, "deep": False})


# ------------------------------------------------------------------------- exposure, liveness

def _serve_mounted(app, port):
    import uvicorn
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            return server
        time.sleep(0.05)
    raise RuntimeError("server did not start")


@pytest.fixture
def mounted(tmp_path, monkeypatch):
    """A built app with the route mounted, on a real socket. Yields the healthz URL."""
    from corpus_toolkit.mcp import sdk

    monkeypatch.setenv("MIN_DOCS", "1")
    cfg = _corpus(tmp_path, docs=3, semantic=False)
    port = _free_port()
    app = sdk.build_http_app(sdk.Server("test"),
                             sdk.http_kwargs(host="127.0.0.1", port=port, path="/c/mcp",
                                             transport_security=None))

    def serve():
        path = health.mount(app, cfg, "/c/mcp")
        return _serve_mounted(app, port), f"http://127.0.0.1:{port}{path}"

    servers = []

    def start():
        srv, url = serve()
        servers.append(srv)
        return url

    yield start
    for s in servers:
        s.should_exit = True


@pytest.mark.parametrize("header", [
    {"X-Forwarded-For": "203.0.113.7"},
    {"Cf-Connecting-Ip": "203.0.113.7"},
    {"Forwarded": "for=203.0.113.7"},
    {"X-Real-Ip": "203.0.113.7"},
    {"Cf-Ray": "abc-SEA"},
])
def test_deep_check_is_refused_through_a_proxy_and_leaks_nothing(mounted, header):
    """A tunnel forwarding <prefix>/mcp... reaches this route. A proxied deep request must
    not run the sqlite/encoder work nor see container paths; liveness is still answered."""
    url = mounted()
    status, body = _get(url, header)
    assert status == 403, body
    assert "fts_docs" not in body and "failures" not in body
    assert "/" not in json.dumps({k: v for k, v in body.items() if k != "error"})
    assert _get(url + "?deep=0", header) == (200, {"ok": True, "deep": False})
    # And the same route still answers the deep check to a direct caller.
    status, body = _get(url)
    assert status == 200 and body["fts_docs"] == 3


def test_liveness_does_not_wait_for_a_threadpool_worker(mounted, monkeypatch):
    """?deep=0 must answer while every deep check is stuck (encoder blackholed, workers
    exhausted). Simulated by making the threadpool hand-off never return: a deep request
    then hangs, and a liveness request must still be answered at once."""
    import asyncio

    import starlette.concurrency

    async def never(*a, **k):
        await asyncio.Event().wait()

    monkeypatch.setattr(starlette.concurrency, "run_in_threadpool", never)
    url = mounted()
    stuck = threading.Thread(target=lambda: _get_quiet(url), daemon=True)
    stuck.start()
    time.sleep(0.2)
    assert stuck.is_alive(), "the deep check did not go through the threadpool hand-off"
    t0 = time.monotonic()
    assert _get(url + "?deep=0") == (200, {"ok": True, "deep": False})
    assert time.monotonic() - t0 < 2


def _get_quiet(url):
    try:
        urllib.request.urlopen(url, timeout=5).read()
    except Exception:                                          # noqa: BLE001
        pass
