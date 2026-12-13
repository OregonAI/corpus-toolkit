"""The `semantic_search_module` plugin: vector search over a prebuilt embeddings artifact.

Declare it in a corpus's `_meta/corpus.yml`:

    plugins:
      semantic_search_module: "corpus_toolkit.semantic.search"

`plugins.load_module` looks for `<root>/corpus_toolkit/semantic/search.py` first and falls
back to `importlib.import_module`, so an installed-package path resolves without a per-repo
shim file. Seven corpora share this module rather than seven copies drifting apart.

THE CONTRACT. `CorpusFramework` calls `make(config)` when the loaded module exposes it and
uses the returned object; otherwise it duck-types the MODULE itself, which is what a
corpus-supplied semantic module written before `make` existed looks like. Either way the
query surface is these methods, and only the first two are required:

    available() -> bool
    rank(query, want) -> [doc_id]
    rank_chunks(query, want) -> [{doc_id, ordinal, heading, preview, score}]
    status() -> {available, reason, encoder_model, index?, ...}   (for corpus_overview)
    last_query_failed() -> bool    (this thread's last rank/rank_chunks could not run)

Note what `corpus_toolkit.mcp.backends` does with them: `rank` is called with a POOL size
(max(limit*4, 40)), not the caller's limit; it must not apply doc_type/issuing_body filters,
which the backend applies afterwards; and its results are fused with BM25 by reciprocal
rank, so only the ORDER matters, never the scores.

WHY `make(config)` (corpus-toolkit#74). The seam used to pass no corpus at all, so this
module had nothing to resolve paths against and nowhere to keep per-corpus state, and
reached for two side channels instead: `artifact_dir()` read `Path.cwd()`, and the loaded
index lived in a MODULE GLOBAL. Two consequences, both silent:

  * a server started outside the repo root found no artifact and served keyword-only;
  * two corpora in one process shared whichever index loaded first, because
    `load_module` hands them the same installed module object.

The builder never had this problem — `semantic/build.py` writes to `cfg.root/_meta/
embeddings` and takes an explicit `--out`. The two halves of one artifact simply disagreed
about where it lives, and only the reader could be wrong without saying so.

FAILURE DEGRADES, BUT IS NO LONGER SILENT OR PERMANENT (corpus-toolkit#226). Every load
error is still swallowed -- `available()` returns False and search_corpus serves keyword-only
rather than failing -- but three things changed:

  * A TRANSIENT failed load is RETRIED. It used to be cached for the life of the process,
    so a corpus that started before its encoder served keyword-only until someone restarted
    it, even with the encoder answering. Now the next query after
    `CORPUS_SEMANTIC_RETRY_SECONDS` (default 30, doubling per consecutive failure up to
    MAX_RETRY_SECONDS) tries again. Only the failed half is retried: an artifact that loaded
    is kept, and only the encoder is re-probed. A deterministic failure (a mismatch, a
    missing library) is not retried; see `_is_deterministic`.
  * The fallback is LOGGED, once per outage, as a WARNING on the `corpus_toolkit.semantic`
    logger, and recovery is logged at INFO.
  * The state is REPORTED: `status()` -> {available, reason, encoder_model}, which
    `corpus_overview` returns under `semantic`.

Corpora that enable this should still assert `available()` in their healthcheck rather than
trusting that a green container means semantic search is running.

DOES THE INDEX MATCH THE CONTENT? (corpus-toolkit#257.) An index is built apart from the
content it indexes, and nothing used to compare the two: documents added after the build were
found by keyword only, with no signal. `make(config)` now starts a one-off check on a
background thread, which recomputes the content fingerprint with the builder's own rules and
compares it with the `fingerprint` in `meta.json`. `status()["index"]` is `checking` while it
runs, then `current`, `stale` (both fingerprint prefixes) or `unknown` (with a reason, e.g. no
`meta.json`, or none recorded). `stale` is a WARNING, logged once. It NEVER stops the index
serving and never delays a request or startup: the thread is a daemon and no request waits on
it. An artifact from before #257 has the same `fingerprint` and is judged on it.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from pathlib import Path

from .embedders import make_embedder

log = logging.getLogger("corpus_toolkit.semantic")

# How long a failed load waits before the next query tries again (corpus-toolkit#226).
RETRY_ENV = "CORPUS_SEMANTIC_RETRY_SECONDS"
DEFAULT_RETRY_SECONDS = 30.0
# Each consecutive transient failure doubles the wait, up to this ceiling (or the base
# interval, if an operator set that higher). An encoder down for 20 minutes is probed about
# eight times, not forty.
MAX_RETRY_SECONDS = 300.0

# A load error of one of these types is DETERMINISTIC: the same inputs fail the same way on
# every attempt, so a retry re-does the expensive part (np.load of the matrix, a parse of
# chunks.jsonl, a local model load) for nothing. "vectors/chunks length mismatch", a dim
# mismatch, the remote encoder serving another model, and a missing numpy or
# sentence-transformers all land here. They are not retried; fixing one needs a rebuild or
# a redeploy, which restarts the process anyway -- the pre-#226 behaviour for exactly these.
# json.JSONDecodeError is a ValueError but is NOT on this list: a proxy answering /info
# with an HTML page while the encoder warms up is transient.
_DETERMINISTIC = (ValueError, KeyError, ImportError)


def _is_deterministic(e: BaseException) -> bool:
    return isinstance(e, _DETERMINISTIC) and not isinstance(e, json.JSONDecodeError)


def retry_seconds() -> float:
    """The retry interval, from the environment. A value that does not parse, or is
    negative, falls back to the default rather than disabling retries or raising out of a
    search."""
    raw = os.environ.get(RETRY_ENV)
    try:
        v = float(raw) if raw not in (None, "") else DEFAULT_RETRY_SECONDS
    except ValueError:
        return DEFAULT_RETRY_SECONDS
    return v if v >= 0 else DEFAULT_RETRY_SECONDS


# The operator's answer to "where is the artifact", in precedence order. The first is the
# name both halves read (corpus-toolkit#227); the second is the reader-only name it
# supersedes, still honoured so that no deployment setting it changes behaviour.
EMBEDDINGS_DIR_ENV = "CORPUS_EMBEDDINGS_DIR"
LEGACY_SEMANTIC_DIR_ENV = "CORPUS_SEMANTIC_DIR"


# Disagreement warnings already printed, so `artifact_dir()` (called on every load and by
# every module-level shim) says it once per distinct setting rather than on every call.
_WARNED: set = set()


def env_embeddings_dir(root=None) -> Path | None:
    """The artifact directory an operator set in the environment, or None.

    A relative `CORPUS_EMBEDDINGS_DIR` resolves against the corpus root when there is one
    (corpus-toolkit#74: a server started outside the repo root must still find it), and
    against the cwd when there is none, i.e. from the module-level shims.
    `CORPUS_SEMANTIC_DIR` keeps its historical reading (taken as given, relative to the cwd)
    because a deployment that sets it must not move. The two readings of a RELATIVE value
    therefore differ whenever cwd != root, which is why the docs ask for absolute paths.

    WHY THE NEW NAME EXISTS (corpus-toolkit#227). Deployments mounted the artifact over
    `<repo>/_meta/embeddings`, which hides the files a corpus TRACKS there (e.g.
    `projection.2d.json`). The FTS cache is keyed on `git status --porcelain`, so the
    serving container never matched the state the image was built in, and threw away its
    baked `fts.db` to rebuild it on every start (~13 minutes on the largest corpus).
    Mounting at a path outside the repo tree and pointing this variable at it leaves the
    working tree exactly as it was built.

    KEEP THE OLD NAME SET DURING THE TRANSITION. No toolkit before this one reads
    `CORPUS_EMBEDDINGS_DIR`. A deployment that sets only the new name and is rolled back
    to an older pin (or serves a corpus still pinned behind) looks in `_meta/embeddings`,
    finds no artifact, and silently serves keyword-only. Setting BOTH to the same absolute
    path is the safe form, and it is silent here: only a real disagreement is reported.
    """
    env = os.environ.get(EMBEDDINGS_DIR_ENV)
    legacy = os.environ.get(LEGACY_SEMANTIC_DIR_ENV)
    if env:
        p = Path(env)
        if not p.is_absolute() and root is not None:
            p = Path(root) / p
        # Compare what each name actually points at, not the strings: the old name is
        # cwd-relative and the new one root-relative, so equal relative strings can name
        # two directories, and different strings can name one.
        if legacy:
            new_abs = Path(os.path.abspath(p))
            old_abs = Path(os.path.abspath(legacy))
            key = (str(new_abs), str(old_abs))
            if new_abs != old_abs and key not in _WARNED:
                _WARNED.add(key)
                print(f"[semantic] {EMBEDDINGS_DIR_ENV} and {LEGACY_SEMANTIC_DIR_ENV} disagree: "
                      f"{EMBEDDINGS_DIR_ENV}={env} resolves to {new_abs} but "
                      f"{LEGACY_SEMANTIC_DIR_ENV}={legacy} resolves to {old_abs}; using "
                      f"{new_abs}. A toolkit older than this one reads only "
                      f"{LEGACY_SEMANTIC_DIR_ENV}, so a rollback would serve from {old_abs}. "
                      f"Set both to the same absolute path.", file=sys.stderr)
        return p
    if legacy:
        return Path(legacy)
    return None


def artifact_dir(config=None) -> Path:
    """Where this corpus's vectors live.

    Precedence, and the order is deliberate:

      1. `CORPUS_EMBEDDINGS_DIR`, then the older `CORPUS_SEMANTIC_DIR` — an operator's
         explicit answer, e.g. a volume mounted OUTSIDE the repo tree so that it hides no
         tracked file (corpus-toolkit#227; see `env_embeddings_dir`). It wins over
         everything so that no existing deployment changes behaviour.
      2. `config.root/_meta/embeddings` — the same path `semantic/build.py` writes to.
         This is the one that was missing: the reader used to guess where the writer had
         already been told to go.
      3. `<cwd>/_meta/embeddings` — the historical default, still correct in the
         containers (WORKDIR is the repo root) and when running from a checkout. Reached
         only by the module-level shims, which have no config to consult.

    Note that a corpus building with `--out` (oregon-legislature keeps a different
    artifact at the default path) still has to tell the reader at serve time. The builder
    reads neither variable: a setting made for serving must not move where a build job
    writes or checks (corpus-toolkit#227).
    """
    root = getattr(config, "root", None)
    env = env_embeddings_dir(root)
    if env is not None:
        return env
    if root is not None:
        return Path(root) / "_meta" / "embeddings"
    return Path.cwd() / "_meta" / "embeddings"


def _load_artifact(directory: Path):
    """The vectors half of an index: (np, vecs, doc_ids, meta, rows). Raises on failure.

    Split from the encoder half (corpus-toolkit#226) so a retry after an encoder outage
    re-probes the encoder and does not re-read a matrix that already loaded.
    """
    # The model backends hit huggingface.co to check the model revision on every load
    # unless told not to; the serve side only ever uses a model already cached or
    # mounted locally.
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    import numpy as np
    d = Path(directory)
    meta = json.loads((d / "meta.json").read_text())
    vecs = np.load(d / "vectors.i8.npy")
    # Full row metadata, not just doc_id: heading/ordinal/preview were computed at
    # build time and then discarded by the serve path for a year — rank_chunks()
    # exists to stop throwing them away (the five biggest federal documents are 92%
    # of that corpus's chunks and used to collapse to five bare doc ids).
    rows = [json.loads(line)
            for line in (d / "chunks.jsonl").read_text(encoding="utf-8").splitlines()
            if line]
    doc_ids = [r["doc_id"] for r in rows]
    if vecs.shape[0] != len(doc_ids):
        raise ValueError("vectors/chunks length mismatch")

    # CONVERT ONCE, NOT PER QUERY. The artifact is int8 on disk and rank() used to do
    # `vecs.astype(np.float32) @ q`, rebuilding an 825 MiB float32 copy on EVERY call.
    # Measured on 211,102 x 1024:
    #
    #   astype(f32) @ q per query   277-301 ms
    #   f32 resident @ q              9.2 ms      <- 30x, +825 MiB RSS
    #   f16 resident @ q            443.2 ms      SLOWER than doing nothing
    #   int16 dot                   209.4 ms
    #
    # float16 is not a memory/speed tradeoff, it is a loss: numpy has no float16 GEMM
    # so it upcasts internally, paying the conversion anyway on a layout BLAS likes
    # less. Recorded because it is the obvious next idea and it is wrong. Blocked
    # matmul was measured too and does not help -- the cost is memory bandwidth, not
    # allocation.
    #
    # CORPUS_SEMANTIC_LOW_MEMORY=1 keeps int8 resident and pays per query instead.
    vecs = prepare_vectors(np, vecs)
    return (np, vecs, doc_ids, meta, rows)


def _connect_embedder(meta: dict):
    """The query-encoder half of an index, checked against the artifact. Raises on
    failure -- an unreachable encoder service, a model-id mismatch, a dim mismatch."""
    # The artifact records the model by HUB ID, which sentence-transformers resolves
    # against the HF cache. In a container the weights are volume-mounted at a path
    # with no cache and no network, so the hub id would fail to resolve.
    # CORPUS_SEMANTIC_MODEL_PATH overrides it with a local directory.
    #
    # A SUBSTITUTION OF LOCATION ONLY, never of model: query vectors must come from the
    # same model as the artifact or the scores are meaningless rather than merely
    # worse. The dim probe below is the backstop.
    #
    # The path is handed over beside the model id and never in its place, so the encoder
    # still records and reports the model's real id (a remote encoder, which loads nothing,
    # is still checked against the artifact's id, not against a directory name).
    local = os.environ.get("CORPUS_SEMANTIC_MODEL_PATH")
    path = local if (local and meta["backend"] in ("sentence-transformers", "model2vec")
                     and Path(local).is_dir()) else None
    embedder = make_embedder(meta["backend"], meta["dim"], meta.get("model"), path,
                             serving=True)

    # A dim mismatch means the query encoder and the vectors disagree, which produces
    # confident nonsense rather than an error. Fail closed to keyword-only instead.
    #
    # The probe runs inside a search when this is a retry, so a remote encoder gets the
    # same short timeout as its /info probe: one that answers /info but hangs on /encode
    # (still warming up, CPU-starved) must cost seconds, not the 30 s /encode default.
    probe_timeout = getattr(embedder, "probe_timeout", None)
    probe = (embedder.encode(["dimension probe"], timeout=probe_timeout)
             if probe_timeout else embedder.encode(["dimension probe"]))[0]
    if len(probe) != meta["dim"]:
        raise ValueError(
            f"query encoder produces dim {len(probe)} but the artifact is dim "
            f"{meta['dim']} -- refusing to serve semantic search on mismatched vectors")
    return embedder


def _load_index(directory: Path):
    """Open one artifact directory, or None if it cannot serve. Never raises.

    The one-shot form, kept for callers outside SemanticIndex; the index itself loads the
    two halves separately so it can retry the one that failed."""
    try:
        np, vecs, doc_ids, meta, rows = _load_artifact(directory)
        return (np, vecs, doc_ids, _connect_embedder(meta), meta, rows)
    except Exception as e:
        print(f"semantic search unavailable ({directory}): {type(e).__name__}: {e}",
              file=sys.stderr)
        return None


def prepare_vectors(np, vecs):
    """int8 artifact -> the resident form rank() multiplies against.

    Extracted so selftest() can reach it. Inline in the loader it could not be tested at
    all -- the loader needs the artifact, which is gitignored and absent from CI. A
    selftest that asserts the maths but cannot see whether the loader still converts is a
    guard that passes with the optimisation deleted; that happened on the first draft.
    """
    if os.environ.get("CORPUS_SEMANTIC_LOW_MEMORY") == "1":
        print("semantic: low-memory mode, ~280 ms/query", file=sys.stderr)
        return vecs
    return np.ascontiguousarray(vecs, dtype=np.float32)


class SemanticIndex:
    """One corpus's vectors, loaded lazily on first query, and retried when that fails.

    Lazy because construction happens at server startup, where a corpus that has no
    artifact must not pay a load attempt, and because the failure it would report is only
    actionable once someone searches.

    RETRIED, NOT CACHED FOREVER (corpus-toolkit#226). A failed load used to be remembered
    for the life of the process. In a fresh Kubernetes deployment the corpora started
    before the shared encoder, and every one of them served keyword-only -- with the
    encoder up and answering -- until it was restarted. Now a TRANSIENT failure (encoder
    unreachable, artifact not mounted yet) is remembered for `retry_seconds()`, doubling
    on each consecutive failure up to MAX_RETRY_SECONDS, and the first query after that
    tries again. A DETERMINISTIC failure (`_is_deterministic`: a mismatch, a missing
    library) is not retried at all. The artifact half is kept once it loads, so a retry
    costs one encoder round trip (/info plus a one-text /encode, both on the short probe
    timeout), not a re-read of the matrix.

    A retry happens on the request path, so it must not stall OTHER requests: while one
    request is retrying, concurrent ones do not wait on the lock -- they serve keyword-only,
    as they would have a moment earlier. Only the very first load blocks concurrent callers,
    as it always did. `status()` never loads or probes; it reports the cached state.

    AN ENCODER THAT FAILS DURING A SEARCH degrades that search to keyword-only, and
    `last_query_failed()` tells the caller so without asking `available()` again. One
    failure does not drop the encoder: it is dropped (and re-probed after the interval)
    after ENCODER_FAILURES_TO_DROP consecutive failed searches, so one slow /encode under
    load does not turn semantic search off for the whole pod.

    STILL SWALLOWED -- the caller must degrade to keyword rather than 500 -- but not
    silent: the first failure of an outage is a WARNING naming the directory and the full
    cause, and `status()` reports it to `corpus_overview`. The reason in `status()` names
    only the stage and exception type: the full message can carry the encoder's internal
    URL, which belongs in the server's log, not in a public tool response.
    """

    # Injected so tests can move time forward without sleeping.
    _clock = staticmethod(time.monotonic)

    # Consecutive failed searches before a loaded encoder is dropped and re-probed.
    ENCODER_FAILURES_TO_DROP = 3

    def __init__(self, directory, content_fingerprint=None, content_record=None):
        self._dir = Path(directory)
        self._index = "unset"        # "unset" -> not tried; None -> unavailable; tuple -> loaded
        self._artifact = None        # (np, vecs, doc_ids, meta, rows) once that half loads
        self._reason: str | None = None
        self._retry_at = 0.0
        self._failures = 0           # consecutive failed load attempts, for the backoff
        self._search_failures = 0    # consecutive failed searches on the loaded encoder
        self._warned = False
        self._lock = threading.Lock()
        self._tls = threading.local()
        # Does the index match the content this server serves? (corpus-toolkit#257.) Only
        # asked when the caller supplies `content_fingerprint`, a callable returning the
        # content's fingerprint; `make(config)` does. Answered on a thread of its own so
        # that neither startup nor a request waits for it: `checking` until it finishes.
        #
        # `content_record`, when also supplied, is a callable returning what the builder
        # recorded about the content it hashed (`build.content_record`) as the server sees
        # it now, or None. Equal to the artifact's record, it stands in for the hash.
        self._content_fp = content_fingerprint
        self._content_record = content_record
        self._fresh: dict | None = None
        self._fresh_done = threading.Event()
        if callable(content_fingerprint):
            self._fresh = {"state": "checking"}
            threading.Thread(target=self._check_freshness, name="semantic-freshness",
                             daemon=True).start()

    def _check_freshness(self) -> None:
        """Compare the artifact's recorded content fingerprint with the content's, once.

        Never raises, never stops the index serving: `stale` is a WARNING in the log and a
        field in `status()`, because a stale index is better than none (owner decision
        pending in #256: warn, not fail). It reads `meta.json` itself rather than waiting
        for the artifact to load, so the answer exists before the first search.

        The `unknown` reasons name the stage, not the path or the message, as `status()`
        does everywhere: they are served to unauthenticated callers."""
        try:
            try:
                meta = json.loads((self._dir / "meta.json").read_text())
            except FileNotFoundError:
                self._set_fresh("unknown", reason="the artifact has no meta.json")
                return
            except (OSError, ValueError) as e:
                self._set_fresh("unknown", reason=f"meta.json unreadable ({type(e).__name__})")
                return
            built = meta.get("fingerprint") if isinstance(meta, dict) else None
            if not isinstance(built, str) or not built:
                self._set_fresh("unknown", reason="meta.json records no content fingerprint")
                return
            if self._recorded_content_matches(meta):
                self._set_fresh("current", determined="recorded")
                return
            try:
                now = self._content_fp()
            except NoContentFiles:
                self._set_fresh("unknown", reason="no content files found to compare against")
                return
            except Exception as e:                              # noqa: BLE001
                self._set_fresh("unknown", reason="content fingerprint could not be computed "
                                                  f"({type(e).__name__})")
                log.info("semantic freshness check (%s) could not run: %s: %s",
                         self._dir, type(e).__name__, e)
                return
            if now == built:
                self._set_fresh("current", determined="computed")
                return
            self._set_fresh("stale", determined="computed", content_fingerprint=now[:12],
                            index_fingerprint=built[:12])
            log.warning("semantic index is STALE (%s): it was built from content %s but this "
                        "server serves content %s -- still serving it; documents added or "
                        "changed since are found by keyword search only until it is rebuilt",
                        self._dir, built[:12], now[:12])
        finally:
            self._fresh_done.set()

    def _recorded_content_matches(self, meta: dict) -> bool:
        """Is the fingerprint `meta.json` recorded provably the fingerprint of the content
        served now? True only when the builder recorded which content it hashed and the
        server sees exactly that (`build.content_record`: a checkout at the same commit that is
        clean or missing the same tracked non-content files, the same content files). Any
        doubt is False, which means hashing: this
        never raises and never turns a missing or different record into an answer."""
        if not callable(self._content_record):
            return False
        try:
            rec = self._content_record()
        except Exception as e:                                   # noqa: BLE001
            log.info("semantic freshness: the content record could not be read (%s: %s); "
                     "hashing the content", type(e).__name__, e)
            return False
        want = {k: meta.get(k) for k in ("content_state", "content_listing")}
        if not rec or not all(isinstance(v, str) and v for v in want.values()):
            log.info("semantic freshness: no usable content record (%s); hashing the content",
                     "the index records none" if not all(want.values()) else
                     "this is not a git checkout that can be vouched for")
            return False
        if any(rec.get(k) != v for k, v in want.items()):
            log.info("semantic freshness: the content differs from the one the index "
                     "recorded; hashing the content")
            return False
        return True

    def _set_fresh(self, state: str, **detail) -> None:
        self._fresh = {"state": state, **detail}

    def wait_for_freshness(self, timeout: float | None = None) -> bool:
        """Block until the freshness check has finished (True), or `timeout` passes (False).
        For tests and for a build or deploy script; nothing on the serving path calls it."""
        return self._fresh_done.wait(timeout)

    def _due(self) -> bool:
        return self._index == "unset" or (
            self._index is None and self._clock() >= self._retry_at)

    def _loaded(self):
        idx = self._index
        if isinstance(idx, tuple):
            return idx
        if not self._due():
            return None
        # The first load blocks concurrent callers, as it always has. A RETRY does not: if
        # another request is already retrying, this one serves keyword-only now instead of
        # queueing behind that request's network I/O.
        if not self._lock.acquire(blocking=idx == "unset"):
            return None
        try:
            if self._due():
                self._index = self._attempt()
        finally:
            self._lock.release()
        idx = self._index
        return idx if isinstance(idx, tuple) else None

    def _attempt(self):
        """One load attempt. Returns the index tuple or None; never raises."""
        stage = "artifact could not be loaded"
        try:
            if self._artifact is None:
                self._artifact = _load_artifact(self._dir)
            np, vecs, doc_ids, meta, rows = self._artifact
            stage = "query encoder unavailable"
            embedder = _connect_embedder(meta)
        except Exception as e:
            self._fail(stage, e)
            return None
        if self._warned:
            log.info("semantic search available again (%s): encoder model %s",
                     self._dir, getattr(embedder, "model", None))
        self._reason = None
        self._warned = False
        self._failures = 0
        self._search_failures = 0
        return (np, vecs, doc_ids, embedder, meta, rows)

    def _fail(self, stage: str, e: BaseException, *, transient: bool = False) -> None:
        """Record a failed load. `transient=True` forces a retry whatever the type: an
        encoder that passed its probes and then failed a search has proved it can work."""
        self._failures += 1
        if not transient and _is_deterministic(e):
            self._reason = f"{stage} ({type(e).__name__}; not retried)"
            self._retry_at = float("inf")
            # Always a WARNING: this is the last line this process will log about it.
            log.warning("semantic search unavailable (%s): %s: %s: %s -- serving "
                        "keyword-only; this failure is deterministic and is NOT retried "
                        "-- fix the artifact or encoder and restart", self._dir, stage,
                        type(e).__name__, e)
            self._warned = True
            return
        base = retry_seconds()
        interval = min(base * 2 ** min(self._failures - 1, 16), max(base, MAX_RETRY_SECONDS))
        self._reason = f"{stage} ({type(e).__name__})"
        self._retry_at = self._clock() + interval
        if not self._warned:
            # ONE WARNING PER OUTAGE. A retry that logged every time would bury the one
            # line that says when it started; recovery is logged at INFO and the next
            # outage warns again.
            log.warning("semantic search unavailable (%s): %s: %s: %s -- serving "
                        "keyword-only, retrying in %gs and backing off", self._dir,
                        stage, type(e).__name__, e, interval)
            self._warned = True
        else:
            log.debug("semantic search still unavailable (%s): %s: %s -- next try in %gs",
                      self._dir, type(e).__name__, e, interval)

    def _encoder_failed(self, idx, e: BaseException) -> None:
        """The encoder answered at load and failed mid-search. Count it; after
        ENCODER_FAILURES_TO_DROP in a row, drop the encoder (keep the vectors) so it is
        re-probed after the interval. One slow /encode under load fails only its own search.

        `idx` is the index the failing search used. If another thread has already replaced
        it (dropped it, or reloaded it successfully), this failure is about a stale encoder
        and must not drop the new one."""
        if not self._lock.acquire(blocking=False):
            return                   # a retry is in progress, so idx is not current anyway
        try:
            if self._index is not idx:
                return
            self._search_failures += 1
            if self._search_failures < self.ENCODER_FAILURES_TO_DROP:
                log.info("semantic search: query encoder failed a search (%s), %d of %d "
                         "before it is dropped: %s: %s", self._dir, self._search_failures,
                         self.ENCODER_FAILURES_TO_DROP, type(e).__name__, e)
                return
            self._index = None
            self._fail("query encoder failed during a search", e, transient=True)
        finally:
            self._lock.release()

    def last_query_failed(self) -> bool:
        """Whether this thread's most recent rank()/rank_chunks() produced no ranking
        because semantic search could not run (unavailable, or the encoder failed).

        The search layer reads this to fall back to the keyword ranking. Asking
        `available()` again instead would re-probe whenever a retry is due -- immediately,
        with CORPUS_SEMANTIC_RETRY_SECONDS=0 -- and a flapping encoder that answered that
        probe would leave mode="semantic" returning [] for words that are in the corpus."""
        return getattr(self._tls, "failed", False)

    def available(self) -> bool:
        return self._loaded() is not None

    def status(self) -> dict:
        """What `corpus_overview` reports under `semantic`: the CACHED state. Never loads
        the artifact or probes the encoder -- corpus_overview is the cheap, constant-time
        front door a gateway fans out under a deadline, and must not pay a matrix load or
        depend on encoder health. Nor does it carry anything that changes from one call to
        the next (no countdown), so the response stays comparable across calls.

        Before the first search `available` is False with reason "not loaded yet"; the
        first search loads, and the next overview reports what happened.

        `index` (only when a content probe was supplied, as `make(config)` does) says whether
        the index matches the content served: `{"state": "checking"}` while the one-off check
        runs, then `current`, `stale` (with `content_fingerprint` and `index_fingerprint`, 12
        characters each) or `unknown` (with a `reason`); `current` and `stale` also say how it was
        determined: `determined` is `recorded` (the builder recorded which content it hashed and
        this server serves exactly that, so nothing was hashed) or `computed`. It changes once,
        when the check finishes. It is independent of `available`: a stale index is still served."""
        out = self._load_status()
        if self._fresh is not None:
            out["index"] = dict(self._fresh)
        return out

    def _load_status(self) -> dict:
        idx = self._index
        if isinstance(idx, tuple):
            embedder, meta = idx[3], idx[4]
            return {"available": True, "reason": None,
                    "encoder_model": getattr(embedder, "model", None) or meta.get("model")}
        if idx == "unset":
            return {"available": False, "encoder_model": None,
                    "reason": "not loaded yet (loads on the first search)"}
        out = {"available": False, "reason": self._reason or "not loaded",
               "encoder_model": None, "retrying": self._retry_at != float("inf")}
        if self._artifact is not None:
            out["artifact_model"] = self._artifact[3].get("model")
        return out

    def rank_chunks(self, query: str, want: int) -> list[dict]:
        """Best chunk per document, WITH the chunk's identity — [{doc_id, ordinal, heading,
        preview, score}] in similarity order. rank() keeps its bare-ids contract; this is
        the richer sibling the MCP search layer attaches to hits so an agent landing on a
        900 KB statute learns WHERE in it the match lives."""
        self._tls.failed = True
        idx = self._loaded()
        if not idx:
            return []
        np, vecs, doc_ids, embedder, _meta, rows = idx
        try:
            scores = self._scores(np, vecs, embedder, query)
        except Exception as e:
            self._encoder_failed(idx, e)
            return []
        self._tls.failed = False
        self._search_failures = 0
        best: dict[str, dict] = {}
        for i in np.argsort(-scores):
            d = doc_ids[i]
            if d not in best:
                r = rows[int(i)]
                best[d] = {"doc_id": d, "ordinal": r.get("ordinal"),
                           "heading": r.get("heading"), "preview": r.get("preview"),
                           "score": float(scores[i])}
                if len(best) >= want:
                    break
        return sorted(best.values(), key=lambda h: -h["score"])

    def rank(self, query: str, want: int) -> list:
        """Doc ids by best-chunk cosine similarity (empty when the index is unavailable).

        Many chunks share a doc_id; the first hit in similarity order is that document's
        best chunk, so iterating argsort and keeping first-seen gives best-chunk-per-
        document.
        """
        self._tls.failed = True
        idx = self._loaded()
        if not idx:
            return []
        np, vecs, doc_ids, embedder, _meta, _rows = idx
        try:
            scores = self._scores(np, vecs, embedder, query)
        except Exception as e:
            self._encoder_failed(idx, e)
            return []
        self._tls.failed = False
        self._search_failures = 0
        best: dict[str, float] = {}
        for i in np.argsort(-scores):
            d = doc_ids[i]
            if d not in best:
                best[d] = float(scores[i])
                if len(best) >= want:
                    break
        return sorted(best, key=lambda d: -best[d])

    @staticmethod
    def _scores(np, vecs, embedder, query: str):
        # Already float32 unless low-memory mode kept int8, where the astype is the
        # deliberate cost. Both paths are cosine: rows are L2-normalized and the int8 form
        # is scaled by 127, which cancels in the ranking.
        q = embedder.encode([query])[0].astype(np.float32)
        return (vecs @ q) if vecs.dtype == np.float32 else (vecs.astype(np.float32) @ q)


class NoContentFiles(Exception):
    """The content fingerprint was asked of a corpus whose content roots hold no documents."""


def make(config) -> SemanticIndex:
    """The seam `CorpusFramework` prefers: one index per CORPUS, path from its config.

    It also starts the freshness check (corpus-toolkit#257) on a background thread: the
    content fingerprint is computed from the corpus's own files by the builder's rules.

    Every call starts that thread, short-lived scripts (benches, smoke checks) included; it
    is a daemon, so it never holds a process open, but on a very large corpus it burns CPU
    for about a minute and a half. Such scripts should build `SemanticIndex(directory)`
    directly, which asks no freshness question."""
    from ..repo import content_files
    from .build import content_fingerprint

    def fingerprint():
        # Nothing to hash is not a stale index: say `unknown`, not a mismatch.
        if next(iter(content_files(config)), None) is None:
            raise NoContentFiles()
        return content_fingerprint(config)

    from .build import content_record
    return SemanticIndex(artifact_dir(config), content_fingerprint=fingerprint,
                         content_record=lambda: content_record(config))


# --------------------------------------------------------- module-level compatibility

# The pre-#74 surface. Kept so that nothing in any corpus's `_meta/corpus.yml` changes and
# so a caller holding the module itself still works; it resolves its directory from the
# environment or the cwd, because it has no config to ask.
_DEFAULT: SemanticIndex | None = None


def _default() -> SemanticIndex:
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = SemanticIndex(artifact_dir())
    return _DEFAULT


def available() -> bool:
    return _default().available()


def rank(query: str, want: int) -> list:
    return _default().rank(query, want)


def rank_chunks(query: str, want: int) -> list[dict]:
    return _default().rank_chunks(query, want)


def status() -> dict:
    return _default().status()


def last_query_failed() -> bool:
    return _default().last_query_failed()


# --------------------------------------------------------------------------- selftest

def selftest() -> int:
    """Prove the convert-once optimisation is behaviour-preserving, on synthetic vectors.

    Runs without the artifact, which is gitignored and absent from a fresh clone -- so this
    is checkable in CI, where the real index will never exist.

    The property that matters is NOT that float32 is faster. It is that converting once at
    load cannot change what the corpus returns. int8*127 and its float32 copy differ by a
    positive scale factor, which cannot reorder a ranking -- but "cannot" is worth
    asserting, because if it were ever false every answer the semantic arm gives would
    change and nothing would report it.
    """
    import numpy as np
    fails = []
    rng = np.random.default_rng(11)
    N, D = 4000, 128
    v = rng.standard_normal((N, D), dtype=np.float32)
    v /= np.linalg.norm(v, axis=1, keepdims=True)
    vi8 = np.round(v * 127).astype(np.int8)
    f32 = np.ascontiguousarray(vi8, dtype=np.float32)

    # 1. Identical ranking, both paths, over several queries.
    for k in range(8):
        q = rng.standard_normal(D).astype(np.float32)
        q /= np.linalg.norm(q)
        old = np.argsort(-(vi8.astype(np.float32) @ q))[:100]
        new = np.argsort(-(f32 @ q))[:100]
        if not np.array_equal(old, new):
            fails.append(f"query {k}: converting at load reordered the top 100")

    # 2. rank() must work whichever dtype the index holds, because low-memory mode keeps
    #    int8. A dtype check that only ever saw float32 would let the fallback rot.
    class _E:
        def encode(self, xs):
            r = rng.standard_normal((len(xs), D)).astype(np.float32)
            return r / np.linalg.norm(r, axis=1, keepdims=True)

    def _fixture(mat):
        """A SemanticIndex over pre-loaded synthetic vectors, bypassing the artifact."""
        ix = SemanticIndex("/nonexistent")
        ids = [f"doc-{i // 4}" for i in range(N)]          # 4 chunks per document
        rows = [{"doc_id": d, "ordinal": i % 4, "heading": None, "preview": ""}
                for i, d in enumerate(ids)]
        ix._index = (np, mat, ids, _E(), {"dim": D}, rows)
        return ix

    for label, mat in (("float32 (default)", f32), ("int8 (low-memory)", vi8)):
        got = _fixture(mat).rank("anything", 5)
        if len(got) != 5:
            fails.append(f"{label}: rank() returned {len(got)} docs, want 5")
        if len(set(got)) != len(got):
            fails.append(f"{label}: rank() returned a duplicate doc_id")

    # 3. UNAVAILABLE MUST BE SURVIVABLE, not an exception. backends.py calls
    #    self._semantic.rank(...) with no guard, so a raise here would take down
    #    search_corpus for a corpus whose only fault is a missing mount -- turning a
    #    silent degrade into an outage.
    dead = SemanticIndex("/nonexistent")
    dead._index = None
    dead._retry_at = float("inf")        # failed, and not due a retry within this test
    if dead.rank("anything", 5) != []:
        fails.append("rank() with no index must return [], not results")
    if dead.rank_chunks("anything", 5) != []:
        fails.append("rank_chunks() with no index must return [], not results")
    if dead.available() is not False:
        fails.append("available() must be False when the index failed to load")

    # 4. THE LOADER MUST ACTUALLY CONVERT. The checks above assert the maths and the dtype
    #    fallback; none notices if prepare_vectors() stops converting, which IS the bug.
    #    The first draft of this selftest passed with the optimisation reverted.
    os.environ.pop("CORPUS_SEMANTIC_LOW_MEMORY", None)
    if prepare_vectors(np, vi8).dtype != np.float32:
        fails.append("prepare_vectors() left the matrix int8 by default -- every query "
                     "pays the ~280 ms conversion again")
    os.environ["CORPUS_SEMANTIC_LOW_MEMORY"] = "1"
    try:
        if prepare_vectors(np, vi8).dtype != np.int8:
            fails.append("CORPUS_SEMANTIC_LOW_MEMORY=1 still converted; the memory opt-out "
                         "does nothing and a small host pays 825 MiB anyway")
    finally:
        os.environ.pop("CORPUS_SEMANTIC_LOW_MEMORY", None)

    # 5. THE ARTIFACT DIRECTORY COMES FROM THE CORPUS, not the process's cwd
    #    (corpus-toolkit#74). Without this the module resolves paths against wherever it
    #    happens to be running, and a server started one directory up serves keyword-only
    #    while reporting healthy.
    class _Cfg:
        root = Path("/srv/some-corpus")

    # Both operator variables are saved and put back, so a selftest run inside a configured
    # container neither fails on the operator's setting nor leaves it cleared.
    saved = {k: os.environ.pop(k, None)
             for k in (EMBEDDINGS_DIR_ENV, LEGACY_SEMANTIC_DIR_ENV)}
    try:
        if artifact_dir(_Cfg()) != Path("/srv/some-corpus/_meta/embeddings"):
            fails.append("artifact_dir(config) did not resolve against config.root")
        if artifact_dir() != Path.cwd() / "_meta" / "embeddings":
            fails.append("artifact_dir() without a config must keep the historical cwd "
                         "default")
        os.environ[LEGACY_SEMANTIC_DIR_ENV] = "/mnt/vectors"
        if artifact_dir(_Cfg()) != Path("/mnt/vectors"):
            fails.append("CORPUS_SEMANTIC_DIR must win over the config — an operator's "
                         "explicit mount is the most specific answer")
        # 6. CORPUS_EMBEDDINGS_DIR (corpus-toolkit#227): the out-of-tree mount that keeps
        #    the baked FTS index valid. It must beat both the config and the older name.
        os.environ[EMBEDDINGS_DIR_ENV] = "/embeddings"
        if artifact_dir(_Cfg()) != Path("/embeddings"):
            fails.append("CORPUS_EMBEDDINGS_DIR must win over CORPUS_SEMANTIC_DIR and the "
                         "config")
        os.environ.pop(LEGACY_SEMANTIC_DIR_ENV)
        os.environ[EMBEDDINGS_DIR_ENV] = "vectors"
        if artifact_dir(_Cfg()) != Path("/srv/some-corpus/vectors"):
            fails.append("a relative CORPUS_EMBEDDINGS_DIR must resolve against the corpus "
                         "root, not the cwd")
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    total = 8 + 4 + 3 + 2 + 5
    for f in fails:
        print(f"FAIL {f}")
    print(f"semantic search selftest: {total - len(fails)}/{total} passed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(selftest())
