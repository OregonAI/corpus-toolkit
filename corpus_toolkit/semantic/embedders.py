"""Embedding backends, shared by the build side and the serve side.

THE BUILD AND SERVE SIDES MUST AGREE, and this module is how. `make_embedder` is called
once by the builder to encode the corpus and again by the query path to encode a query;
querying vectors with a different model than built them does not degrade gracefully, it
returns confident nonsense. The artifact records `backend` and `model` in meta.json and
the serve side reconstructs from those rather than from its own defaults.

Ported from oregon-policy-repo/src/build_embeddings.py, which was the only implementation
and was reachable by exactly one corpus.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

DEFAULT_M2V = "minishlab/potion-retrieval-32M"     # static, CPU-fast
DEFAULT_MODEL = "BAAI/bge-m3"                       # transformer, 1024-dim

# The backends a corpus can NAME in corpus.yml (`plugins.semantic_backend`). `auto` is a
# build-time convenience that reads the build host's GPU, so it is deliberately not one.
NAMEABLE_BACKENDS = ("hashing", "model2vec", "sentence-transformers")


def revision_from_path(path) -> str | None:
    """The commit a hub-cache model directory is at, or None when that is not knowable.

    The Hugging Face cache keeps a model at `.../models--org--name/snapshots/<commit>`; the
    directory name IS the revision. A local directory a model was loaded from has no such
    component and no revision we can state, so it is None -- recorded as null in meta.json,
    never guessed.
    """
    if not path:
        return None
    parts = str(path).replace("\\", "/").rstrip("/").split("/")
    if len(parts) >= 2 and parts[-2] == "snapshots" and parts[-1]:
        return parts[-1]
    return None


# Written by `corpus-fetch-semantic-model` into a directory it has verified against its checksum
# manifest: which model, at which commit, the directory holds. Read back by the embedders so a
# model loaded from that directory still reports its real id and revision (a path is a
# location, never an identity).
MODEL_MARKER = "corpus-model.json"


def revision_from_dir(path, model: str | None) -> str | None:
    """The revision a fetched model directory was verified at, or None. Only when the marker
    says the directory holds `model`; a directory fetched for another model, a missing or
    unreadable marker, a value that is not a full commit hash are all None, never a guess."""
    try:
        got = json.loads((Path(path) / MODEL_MARKER).read_text(encoding="utf-8"))
        rev = got.get("revision")
        if got.get("model") == model and isinstance(rev, str) and re.fullmatch(r"[0-9a-f]{40}", rev):
            return rev
    except (OSError, ValueError, AttributeError):
        pass
    return None


def hub_revision(model: str | None) -> str | None:
    """The revision of `model` as the local hub cache holds it, or None. Offline, never
    raises: a missing huggingface_hub, an uncached model and a local path all give None."""
    if not model:
        return None
    try:
        from huggingface_hub import snapshot_download
        return revision_from_path(snapshot_download(model, local_files_only=True))
    except Exception:                                          # noqa: BLE001
        return None


class HashingEmbedder:
    """Deterministic stdlib+numpy fallback. Hashes 3-5-char n-grams into `dim` buckets
    with sub-linear tf weighting, then L2-normalizes. Reproducible and dependency-light,
    but NOT semantic -- it exists so CI can exercise the code path without a model."""
    name = "hashing"

    def __init__(self, dim=384, model="hashing-ngram-v1"):
        self.dim = dim
        self.model = model or "hashing-ngram-v1"

    def encode(self, texts):
        import numpy as np
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for r, t in enumerate(texts):
            t = re.sub(r"\s+", " ", t.lower())
            for n in (3, 4, 5):
                for i in range(len(t) - n + 1):
                    g = t[i:i + n]
                    b = int.from_bytes(
                        hashlib.blake2b(g.encode(), digest_size=4).digest(),
                        "little") % self.dim
                    out[r, b] += 1.0
            row = out[r]
            nz = row > 0
            row[nz] = 1.0 + np.log(row[nz])          # sub-linear tf
            out[r] = row / (float(np.linalg.norm(row)) or 1.0)
        return out


class Model2VecEmbedder:
    """Static (model2vec) embeddings -- token-vector lookup + pooling, NO transformer
    forward pass, so it runs ~10,000 texts/sec on CPU. Lower retrieval quality than a
    transformer, but it needs no GPU to build and little RAM to serve."""
    name = "model2vec"

    def __init__(self, model=DEFAULT_M2V, path=None):
        import numpy as np
        from model2vec import StaticModel
        self.model = model or DEFAULT_M2V
        # `path` is where the weights are, `model` is what they are: a directory the weights
        # were fetched into is a location only, and the id and revision stay the model's.
        self._m = StaticModel.from_pretrained(str(path) if path else self.model)
        self.revision = (revision_from_dir(path, self.model) if path
                         else hub_revision(self.model))
        self.dim = int(self._m.encode(["probe"]).shape[1])
        self._np = np

    def encode(self, texts):
        np = self._np
        v = self._m.encode(list(texts)).astype("float32")
        n = np.linalg.norm(v, axis=1, keepdims=True)
        n[n == 0] = 1.0
        return v / n


class SentenceTransformerEmbedder:
    """Transformer backend -- higher quality, and what the platform builds with.

    Device-aware: CUDA + fp16 + a larger batch when a GPU is present, fp32/CPU with a
    conservative batch otherwise. max_seq_length is left at the model's own default,
    because chunking already bounds every input and sentence-transformers pads to the
    longest row in a batch rather than to the ceiling.

    RAM IS THE REASON THIS CLASS IS NOT INSTANTIATED PER CORPUS IN PRODUCTION. Measured
    on the deploy host, one loaded bge-m3 plus its vectors is ~2,993 MiB RSS, of which
    ~2,163 MiB is the model. Seven corpora each holding their own copy is ~14.8 GiB
    against a 14.1 GiB host. See RemoteEmbedder.
    """
    name = "sentence-transformers"

    def __init__(self, model=DEFAULT_MODEL, path=None):
        import torch
        from sentence_transformers import SentenceTransformer
        self.model = model or DEFAULT_MODEL
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        self._m = SentenceTransformer(str(path) if path else self.model, device=self.device)
        # After the load, not before: the lookup reads the local cache, which on a cold
        # host (a fresh image or CI build) only holds the model once it has been fetched.
        self.revision = (revision_from_dir(path, self.model) if path
                         else hub_revision(self.model))
        if self.device == "cuda":
            self._m.half()
        get_dim = getattr(self._m, "get_embedding_dimension", None) or \
            self._m.get_sentence_embedding_dimension
        self.dim = get_dim()
        self.batch_size = 64 if self.device == "cuda" else 32

    def encode(self, texts):
        return self._m.encode(list(texts), batch_size=self.batch_size,
                              normalize_embeddings=True,
                              show_progress_bar=False).astype("float32")


class RemoteEmbedder:
    """Encode via a shared encoder service instead of loading the model in-process.

    WHY THIS EXISTS. The model is identical in every corpus; only the vectors differ. A
    per-container SentenceTransformerEmbedder duplicates ~2.16 GiB of weights per corpus,
    which is what confined semantic search to a single corpus on a 14 GiB host. One
    encoder serving N corpora costs the model once and leaves each corpus holding only
    its own matrix -- measured 14.8 GiB down to ~3.7 GiB across seven corpora.

    It also removes a cold-start cliff: the first semantic query against a freshly
    restarted container took 18.5 s on 2 cores, almost all of it loading weights. A warm
    shared encoder pays that once for the stack.

    The service is asked for its model id and dim at construction, and BOTH are checked
    against the artifact by the caller. A remote encoder quietly running a different
    model than the vectors were built with is the one failure this must not have.

    The `/info` probe, and the serve side's one-text dimension probe that follows it, have
    their own SHORT timeout (`probe_timeout`, default 5 s, env
    `CORPUS_SEMANTIC_PROBE_TIMEOUT`). Construction is retried by the serve side when the
    encoder is down (corpus-toolkit#226), and that retry happens inside a search: an encoder
    that accepts the connection and never answers must cost that search seconds, not the
    30 s an `/encode` of a long batch is allowed.
    """
    name = "remote"

    def __init__(self, url: str, model: str | None = None, timeout: float = 30.0,
                 probe_timeout: float = 5.0):
        self.url = url.rstrip("/")
        self.timeout = timeout
        self.probe_timeout = min(timeout, probe_timeout)
        info = self._call("/info", None, timeout=self.probe_timeout)
        self.model = info.get("model")
        self.dim = int(info["dim"])
        if model and self.model and model != self.model:
            # A plain ValueError, because its type name is what status() reports; the flag
            # tells make_embedder this one means "another model", not "unreadable answer".
            err = ValueError(
                f"encoder at {self.url} serves {self.model!r} but this artifact was "
                f"built with {model!r} -- refusing to encode queries with a different "
                "model than the vectors")
            err.model_mismatch = True
            raise err

    def _call(self, path: str, payload, timeout: float | None = None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            self.url + path, data=data,
            headers={"Content-Type": "application/json"},
            method="POST" if data else "GET")
        with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
            return json.loads(r.read())

    def encode(self, texts, timeout: float | None = None):
        """`timeout` overrides the 30 s default for one call; the serve side's load-time
        dimension probe passes `probe_timeout`, because it runs inside a search too."""
        import numpy as np
        out = self._call("/encode", {"texts": list(texts)}, timeout=timeout)
        return np.asarray(out["vectors"], dtype=np.float32)


def _probe_timeout() -> float:
    """CORPUS_SEMANTIC_PROBE_TIMEOUT in seconds; anything unparseable or non-positive is
    the default, never an error raised out of a load attempt."""
    try:
        v = float(os.environ.get("CORPUS_SEMANTIC_PROBE_TIMEOUT") or 5.0)
    except ValueError:
        return 5.0
    return v if v > 0 else 5.0


def _importable(name: str) -> bool:
    if name in sys.modules:
        return sys.modules[name] is not None
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def make_embedder(backend, dim, model=None, path=None, serving=False):
    """Build the embedder for a backend. `model` is honoured so the serve side
    reconstructs the SAME model the artifact was built with. `path` is a directory holding
    that model's weights (a location only, never a different model); the hashing backend and
    a remote encoder have no weights to load and ignore it.

    `serving` is the query side asking. For the static backend it means: when
    CORPUS_SEMANTIC_ENCODER_URL is set and that encoder serves exactly this model, encode
    queries there, so the serving container needs neither the model nor the model2vec package
    (corpus-toolkit#256). An encoder serving another model leaves the static model to load
    in-process, as it always did; an encoder that cannot be reached does the same (a corpus that
    changes nothing behaves as before; an image without the package fails the load and the serve
    side retries it). A BUILD never encodes
    through the encoder for this backend: the URL is a serve-time setting."""
    if backend == "hashing":
        return HashingEmbedder(dim=dim, model=model or "hashing-ngram-v1")
    if backend == "model2vec":
        url = os.environ.get("CORPUS_SEMANTIC_ENCODER_URL") if serving else None
        if url:
            try:
                remote = RemoteEmbedder(url, model or DEFAULT_M2V, probe_timeout=_probe_timeout())
                if remote.model:
                    return remote
                # "Serves exactly this model" needs the encoder to say which one it serves.
                err = ValueError(f"encoder at {remote.url} does not name its model")
                err.model_mismatch = True
                raise err
            except Exception as e:                             # noqa: BLE001
                # Another model, or an encoder that cannot be reached or understood: where the
                # package is installed the static model loads in-process, as it did before the
                # encoder could serve it. A lean image has no package to fall back to, so the
                # encoder's failure stands and the serve side retries it as an outage.
                if not getattr(e, "model_mismatch", False) and not _importable("model2vec"):
                    raise
        return Model2VecEmbedder(model, path)
    if backend == "sentence-transformers":
        # A shared encoder replaces the in-process model when one is configured. The
        # artifact still says `sentence-transformers`, because the BACKEND is unchanged --
        # only where the weights live moves.
        url = os.environ.get("CORPUS_SEMANTIC_ENCODER_URL")
        if url:
            return RemoteEmbedder(url, model, probe_timeout=_probe_timeout())
        return SentenceTransformerEmbedder(model, path)
    # auto: prefer the transformer when a GPU is available, else the static model.
    #
    # PIN THE BACKEND FOR PRODUCTION BUILDS. This auto-selection reads the BUILD host's
    # GPU, not the serve host's, and that mismatch already caused one outage: a rebuild on
    # a GPU workstation silently produced an artifact the 2-core deploy host could not
    # serve.
    try:
        import torch
        gpu = torch.cuda.is_available()
    except ImportError:
        gpu = False
    ctors = [lambda: SentenceTransformerEmbedder(model, path),
             lambda: Model2VecEmbedder(model, path)]
    if not gpu:
        ctors.reverse()
    for ctor in ctors:
        try:
            return ctor()
        except Exception:
            continue
    print("note: no embedding model available; using the hashing fallback (no semantic "
          "quality).", file=sys.stderr)
    return HashingEmbedder(dim=dim)
