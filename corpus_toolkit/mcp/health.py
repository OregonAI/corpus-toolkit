"""`GET <path>/healthz` for `corpus-mcp-serve --http` (corpus-toolkit#228).

WHY THIS EXISTS. Every corpus's container healthcheck was a shell chain of five or six
separate `python3 -c` processes -- an HTTP probe of the MCP endpoint, an FTS document count,
an embeddings-artifact check, an encoder `/info` fetch, a model/dim comparison that imports
numpy -- copied verbatim into every compose file and manifest. Nine corpora probed every
30 s is ~50 interpreter starts a minute on 2-core nodes, and nine copies of the rules. This
module is those rules, answered in-process by the server that is already running, so a
probe is one HTTP GET (Kubernetes `httpGet`, Compose `curl -f`).

THE RULES ARE THE CHAIN'S, ONE FOR ONE. Do not loosen one here without changing every
deployment's expectations, because a healthcheck that cannot fail is worse than none:

  chain step                                    here
  --------------------------------------------  -------------------------------------------
  GET <path> answers 400/405/406                implicit: this route is served by the same
                                                app, mounted next to the verified MCP path
  `select count(*) from docs` >= floor          `fts_docs >= fts_min_docs`, the floor from
                                                the MIN_DOCS env var. The chains hard-code
                                                each corpus's floor inline, so a deployment
                                                switching to this route must ADD MIN_DOCS
                                                with that number; unset is a failure, not
                                                a default
  meta.json + vectors.i8.npy exist, n_chunks>0  same, read from `semantic.search.artifact_dir`
                                                (CORPUS_SEMANTIC_DIR honoured, as at serve)
  encoder /info fetched, `|| true`              unreachable (no URL, connection error, HTTP
                                                error, timeout) is NOT a failure
  model == meta.model and dim == meta.dim       reachable encoder with a different model or
                                                dim IS a failure; so is a reachable encoder
                                                whose /info is not parseable JSON, which
                                                crashed the chain's json.loads and failed it

TWO DELIBERATE SCOPE RULES, both of which leave every deployed corpus on the chain's rules:

  * The embeddings and encoder checks apply when the corpus declares
    `plugins.semantic_search_module`. A corpus without one has no artifact to require, and
    the chain was only ever copied into corpora that have one.
  * The FTS check applies to the built-in file backend. A corpus with
    `plugins.retrieval_module` has no `fts.db` to count.

`?deep=0` is a liveness answer: 200 if the process can serve a request at all, nothing read
from disk or network, answered on the event loop. Use it for a liveness probe, the full
check for readiness/startup. The full check is refused (403) to requests that arrive
through a forwarding proxy; see mount().

Never raises out of `check()`: every error becomes a named failure in the body, because a
probe that throws reports a 500 whose cause is in a log nobody is reading.
"""
from __future__ import annotations

import json
import os
import sqlite3
import urllib.request
from pathlib import Path

MIN_DOCS_ENV = "MIN_DOCS"
ENCODER_URL_ENV = "CORPUS_SEMANTIC_ENCODER_URL"
# The chain's own value; a probe's whole budget is bounded by the orchestrator's timeout.
ENCODER_TIMEOUT_SECONDS = 3.0


def healthz_path(mcp_path: str) -> str:
    """`/oregon-audits/mcp` -> `/oregon-audits/mcp/healthz`. Under the MCP mount rather than
    at the root, so a path-routing proxy that forwards `<prefix>/mcp...` to this corpus
    reaches it without a second route."""
    return mcp_path.rstrip("/") + "/healthz"


def _min_docs(env, *, required: bool) -> tuple[int | None, str | None]:
    raw = env.get(MIN_DOCS_ENV)
    if raw is None or raw.strip() == "":
        if not required:
            return None, None
        # Not defaulted either. The chains this replaces hard-code each corpus's floor
        # inline (`n >= 200`, `n >= 50000`), and no deployment sets MIN_DOCS today; a
        # default of 1 would quietly drop the truncated-index guard to "any document" on
        # the first deployment that switched its probe without also adding the env var.
        return None, (f"{MIN_DOCS_ENV} is unset; set it to this corpus's document floor "
                      f"(the `n >= N` in its old healthcheck chain)")
    try:
        value = int(raw)
    except ValueError:
        # Not defaulted. A typo'd floor that silently became 1 would turn the one check
        # that catches an empty or truncated index into a check that passes on 1 document.
        return None, f"{MIN_DOCS_ENV}={raw!r} is not an integer"
    return value, None


def _fts(config) -> tuple[int | None, str | None, str | None]:
    """(doc count, head the index was built at, error)."""
    db = Path(config.root) / "_meta" / ".cache" / "fts.db"
    if not db.is_file():
        return None, None, f"no FTS index at {db}"
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            n = con.execute("SELECT count(*) FROM docs").fetchone()[0]
            head = None
            try:
                row = con.execute("SELECT v FROM meta WHERE k = 'state'").fetchone()
                # repo_state() is "<HEAD sha>:<status hash>"; the sha is what identifies
                # the content the index serves. Read from the index rather than shelling
                # out to git, which is the per-probe process cost this module removes.
                head = (row[0].split(":", 1)[0] or None) if row and row[0] else None
            except sqlite3.Error:
                pass
        finally:
            con.close()
    except sqlite3.Error as e:
        return None, None, f"FTS index unreadable: {type(e).__name__}: {e}"
    return int(n), head, None


def _embeddings(config) -> tuple[dict, dict | None, str | None]:
    """(report, meta.json contents or None, error)."""
    from corpus_toolkit.semantic.search import artifact_dir

    d = artifact_dir(config)
    meta_p, vecs_p = d / "meta.json", d / "vectors.i8.npy"
    report = {"n_chunks": 0, "model": None, "dim": None}
    if not meta_p.is_file():
        return report, None, f"no embeddings meta.json at {meta_p}"
    try:
        meta = json.loads(meta_p.read_text())
    except (OSError, ValueError) as e:
        return report, None, f"embeddings meta.json unreadable: {type(e).__name__}: {e}"
    if not isinstance(meta, dict):
        return report, None, "embeddings meta.json is not a JSON object"
    report = {"n_chunks": meta.get("n_chunks", 0), "model": meta.get("model"),
              "dim": meta.get("dim")}
    if not vecs_p.is_file():
        return report, meta, f"no embeddings vectors at {vecs_p}"
    # The chain's `meta.get('n_chunks', 0) > 0`: a missing key is 0, and anything that is
    # not a number (a string "5", null) raised TypeError there and failed. Not int()'d here,
    # which would pass "5".
    n_chunks = meta.get("n_chunks", 0)
    if not isinstance(n_chunks, (int, float)):
        return report, meta, f"embeddings meta.json n_chunks is {n_chunks!r}, not a number"
    if n_chunks <= 0:
        return report, meta, "embeddings artifact holds no chunks (n_chunks <= 0)"
    return report, meta, None


def _encoder(meta: dict | None, env) -> tuple[dict, str | None]:
    """(report, error). Only a REACHABLE encoder can fail this check."""
    url = (env.get(ENCODER_URL_ENV) or "").strip()
    report = {"reachable": False, "model_match": None}
    if not url:
        return report, None
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/info",
                                    timeout=ENCODER_TIMEOUT_SECONDS) as r:
            raw = r.read()
    except Exception:                                          # noqa: BLE001
        # The chain's `|| true`. The encoder is shared and restarts independently; a corpus
        # pulled from rotation every time it does would take keyword search down with it.
        return report, None
    report["reachable"] = True
    if meta is None:
        # Nothing to compare against; the embeddings check has already failed and says why.
        return report, None
    try:
        info = json.loads(raw)
        match = (info.get("model") == meta.get("model")
                 and int(info.get("dim", 0)) == int(meta.get("dim", 0)))
    except Exception as e:                                     # noqa: BLE001
        report["model_match"] = False
        return report, f"encoder /info is not a usable answer: {type(e).__name__}: {e}"
    report["model_match"] = match
    if not match:
        return report, (f"encoder serves model {info.get('model')!r} dim {info.get('dim')!r} "
                        f"but the artifact was built with {meta.get('model')!r} dim "
                        f"{meta.get('dim')!r}")
    return report, None


def _index_state(semantic_status) -> dict | None:
    if not callable(semantic_status):
        return None
    try:
        idx = semantic_status().get("index")
    except Exception:                                          # noqa: BLE001
        return None
    return dict(idx) if isinstance(idx, dict) else None


def check(config, *, deep: bool = True, env=None,
          semantic_status=None) -> tuple[bool, dict]:
    """Run the health rules. Returns (healthy, JSON-able body).

    `semantic_status` is the running index's `status()` (a callable); its `index` block, whether
    the index matches the content served (corpus-toolkit#257), is reported as `semantic_index`.
    It is information, never a failure: a stale index is still served, and the owner has not
    decided whether stale should fail the probe. Absent (the module-level callers, a corpus
    with its own semantic module) it is null."""
    env = os.environ if env is None else env
    if not deep:
        return True, {"ok": True, "deep": False}

    failures: list[str] = []
    body: dict = {"ok": False, "deep": True}

    file_backend = not getattr(config, "retrieval_module", None)
    min_docs, err = _min_docs(env, required=file_backend)
    body["fts_min_docs"] = min_docs
    if err:
        failures.append(err)

    if not file_backend:
        body["fts_docs"] = None
        body["head"] = None
    else:
        n, head, err = _fts(config)
        body["fts_docs"], body["head"] = n, head
        if err:
            failures.append(err)
        elif min_docs is not None and n < min_docs:
            failures.append(f"FTS index holds {n} documents, below {MIN_DOCS_ENV}={min_docs}")

    if getattr(config, "semantic_search_module", None):
        body["semantic"] = "on"
        body["semantic_index"] = _index_state(semantic_status)
        report, meta, err = _embeddings(config)
        body["embeddings"] = report
        if err:
            failures.append(err)
        enc, err = _encoder(meta, env)
        body["encoder"] = enc
        if err:
            failures.append(err)
    else:
        body["semantic"] = "off"
        body["semantic_index"] = None
        body["embeddings"] = None
        body["encoder"] = None

    body["failures"] = failures
    body["ok"] = not failures
    return body["ok"], body


# Headers a forwarding proxy adds and a kubelet/compose probe never sends. cloudflared adds
# Cf-Connecting-Ip and X-Forwarded-For to every request it forwards, and a client on the far
# side cannot remove a header the proxy adds, so their presence marks the request as having
# come through the tunnel rather than from the pod network.
PROXY_HEADERS = ("forwarded", "x-forwarded-for", "x-real-ip", "cf-connecting-ip", "cf-ray")


def proxied(headers) -> bool:
    return any(h in headers for h in PROXY_HEADERS)


def mount(app, config, mcp_path: str, semantic_status=None) -> str:
    """Add the healthz route to a built streamable-HTTP app; returns the path it is at.

    Added as a route on the app itself, not through the MCP SDK, so it sits outside the
    SDK's transport security: an orchestrator probe arrives with the pod IP as its Host
    header, which the DNS-rebinding allow-list would answer with 421.

    THE DEEP CHECK IS NOT ANSWERED THROUGH A PROXY. The route is under the MCP mount, so a
    path-routing tunnel that forwards `<prefix>/mcp...` makes it reachable from the
    internet, unauthenticated, from the moment this version ships -- whether or not any
    probe uses it. The deep check runs a sqlite count and an encoder fetch of up to
    ENCODER_TIMEOUT_SECONDS against the encoder every corpus shares, and its failures name
    container paths. So a request carrying a forwarding header (PROXY_HEADERS) gets 403 for
    the deep check; `?deep=0` is answered to anyone, because it reads nothing.

    AN ASYNC ENDPOINT. `?deep=0` and the proxy refusal are answered on the event loop
    without a threadpool worker, so a liveness probe never queues behind deep checks that
    are holding workers on a slow encoder. Only the deep check goes to the threadpool,
    because it does blocking I/O that must not stall the loop serving MCP traffic."""
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    async def healthz(request):
        deep = request.query_params.get("deep", "1").strip().lower() not in ("0", "false", "no")
        if not deep:
            ok, body = check(config, deep=False)
            return JSONResponse(body, status_code=200)
        if proxied(request.headers):
            return JSONResponse(
                {"ok": None, "deep": True,
                 "error": "the deep check is answered only to direct (unproxied) callers; "
                          "use ?deep=0 for a liveness answer"},
                status_code=403)
        ok, body = await run_in_threadpool(check, config, deep=True,
                                           semantic_status=semantic_status)
        return JSONResponse(body, status_code=200 if ok else 503)

    path = healthz_path(mcp_path)
    app.router.routes.append(Route(path, healthz, methods=["GET"]))
    return path
