"""Fetch a model at a named revision into a directory, and verify every file against a checksum
manifest kept in the corpus repo (corpus-toolkit#256). The console script is
`corpus-fetch-semantic-model`.

    # once, by a person, to create the manifest (an explicit flag, never the default):
    corpus-fetch-semantic-model --dest /model --revision main --write-manifest

    # in every image build (a pinned commit and the manifest; nothing is trusted from the network):
    corpus-fetch-semantic-model --dest /model
    corpus-build-semantic-index --config _meta/corpus.yml --model-path /model

WHY. An image build that downloads "the model" gets whatever the hub serves that day, and the
index it builds records a revision nobody chose. Here the corpus names a commit
(`plugins.semantic_model_revision`) and keeps a manifest of every file's sha256 and size
(`_meta/semantic-model.manifest.json`); a run that cannot reproduce those bytes fails and
leaves no unverified file in place. The build then loads the model from that directory
(`--model-path`, or `CORPUS_SEMANTIC_MODEL_PATH` when serving), and the index still records the
model's real id and the revision this command verified, read back from the marker file it
writes (`corpus-model.json`).

THE TWO MODES.
  verify (default)  Needs the manifest and a commit (never a branch or tag: it moves). It asks
                    the hub for each file BY COMMIT, with no listing, so which files exist is
                    the manifest's statement and not the network's. A file that is already
                    in place and matches is not fetched again; one that does not match is
                    replaced; a file in the directory the manifest does not list is an error.
  --write-manifest  Lists the files at the revision (a branch is resolved to its commit and
                    the commit is what is recorded), downloads them, checks each against the
                    checksum the hub itself states for it where it states one, and writes the
                    manifest. It refuses to overwrite one: re-pinning is a decision, made by
                    deleting the file in a reviewed change.

HOW IT FETCHES, which is the same discipline as the rest of the toolkit's fetching (AGENTS.md):
the conventional crawler identity (`Mozilla/5.0 (compatible; OregonAI-CivicCorpus/<version>;
+https://github.com/OregonAI/<repo>)`), no credentials and no cookies, one request at a time
paced like every other fetch here, 429 waited out (`Retry-After` if the host gives one, else
the toolkit's backoff schedule), 5xx and dropped connections retried, a transfer cut short
RESUMED from the bytes already on disk (a `.part` file and a `Range` request; a host that
ignores the range restarts the file), a corrupt result fetched again once from scratch. A
401/403 and a bot challenge are recorded as a refusal and are never retried or worked around;
a 404 is a fact about the model, not the network. Standard library for the transfer; only the
identity string and the schedule are shared with `corpus_toolkit.sources.fetch`. robots.txt is
not consulted: this is a named file at a named revision of a model repository, not a crawl.

The hub's endpoints: `GET /api/models/<id>/revision/<rev>?blobs=true` (the listing, with sizes
and the sha256 of large files) and `GET /<id>/resolve/<commit>/<path>` (a file).
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import http.client
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from ..sources.fetch import BACKOFF, MIN_INTERVAL, TIMEOUT, _retry_after, default_user_agent
from .embedders import MODEL_MARKER

DEFAULT_ENDPOINT = "https://huggingface.co"
DEFAULT_MANIFEST_NAME = "semantic-model.manifest.json"
CHUNK = 1 << 20
_COMMIT = re.compile(r"[0-9a-f]{40}")
_SHA256 = re.compile(r"[0-9a-f]{64}")

_sleep = time.sleep
_now = time.monotonic
_last_request: float | None = None


class FetchModelError(Exception):
    """A failure to report and exit 1 on; never retried."""


class _Retryable(Exception):
    def __init__(self, why: str, retry_after: float | None = None, progress: bool = False):
        super().__init__(why)
        self.retry_after, self.progress = retry_after, progress


# ----------------------------------------------------------------------------- the transport

def _pace() -> None:
    """One request at a time, MIN_INTERVAL apart (the toolkit's per-host interval)."""
    global _last_request
    if MIN_INTERVAL > 0 and _last_request is not None:
        wait = MIN_INTERVAL - (_now() - _last_request)
        if wait > 0:
            _sleep(wait)
    _last_request = _now()


def _open(url: str, ua: str, start: int = 0):
    """An open response for `url` (from byte `start` when it is > 0), or a classified failure."""
    _pace()
    headers = {"User-Agent": ua, "Accept-Encoding": "identity"}
    if start:
        headers["Range"] = f"bytes={start}-"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        return urllib.request.urlopen(req, timeout=TIMEOUT)
    except urllib.error.HTTPError as e:
        code, h = e.code, e.headers
        e.close()
        if h.get("cf-mitigated", "") == "challenge" or (code == 307 and not h.get("Location")):
            raise FetchModelError(f"{url}: HTTP {code}, a bot challenge. Recorded as a refusal; "
                                  f"not retried and not worked around") from None
        if code == 429:
            raise _Retryable("HTTP 429", _retry_after(h)) from None
        if code in (500, 502, 503, 504):
            raise _Retryable(f"HTTP {code}") from None
        if code == 416:
            # Nothing on disk changes on a 416, so it is not progress: it counts against the
            # schedule, and `_download` drops the partial file so the next try starts at 0.
            raise _Retryable("HTTP 416 (range not satisfiable)") from None
        if code in (401, 403):
            raise FetchModelError(f"{url}: HTTP {code}, refused. Recorded; not retried") from None
        raise FetchModelError(f"{url}: HTTP {code}") from None
    except urllib.error.URLError as e:
        if isinstance(e.reason, ssl.SSLCertVerificationError):
            raise FetchModelError(f"{url}: TLS verification failed ({e.reason}); not retried") \
                from None
        raise _Retryable(f"{type(e.reason).__name__}: {e.reason}") from None
    except (OSError, http.client.HTTPException) as e:
        raise _Retryable(f"{type(e).__name__}: {e}") from None


def _with_retries(label: str, attempt):
    """Run `attempt()` until it returns, waiting out a `_Retryable` with the schedule (or the
    host's own `Retry-After`). An attempt that moved bytes onto disk starts the schedule over:
    a flaky link that keeps making progress is not a host that is down."""
    n = 0
    while True:
        try:
            return attempt()
        except _Retryable as e:
            if e.progress:
                n = 0
            if n >= len(BACKOFF):
                raise FetchModelError(f"{label}: {e} (gave up after {n + 1} attempt"
                                      f"{'s' if n else ''})") from None
            _sleep(e.retry_after or BACKOFF[n])
            n += 1


def _get_json(url: str, ua: str):
    def attempt():
        with _open(url, ua) as r:
            try:
                return json.loads(r.read())
            except (OSError, http.client.HTTPException) as e:
                raise _Retryable(f"{type(e).__name__}: {e}") from None
            except ValueError as e:
                raise FetchModelError(f"{url}: not JSON ({e})") from None
    return _with_retries(url, attempt)


def _download(url: str, ua: str, part: Path, size: int | None) -> None:
    """Fill `part` with the body of `url`, resuming what is already there."""
    part.parent.mkdir(parents=True, exist_ok=True)

    def attempt():
        have = part.stat().st_size if part.exists() else 0
        if size is not None and have > size:
            part.unlink()
            have = 0
        if size is not None and have == size:
            return
        try:
            resp = _open(url, ua, have)
        except _Retryable as e:
            if have and "416" in str(e):
                part.unlink(missing_ok=True)
            raise
        with resp:
            if have and resp.status == 206:
                m = re.match(r"bytes (\d+)-", resp.headers.get("Content-Range", ""))
                if not m or int(m.group(1)) != have:
                    part.unlink()
                    raise _Retryable("the host answered a range with another range",
                                     progress=True)
            elif have:
                have = 0            # a 200: the host ignored the range, so it sends it all
            length = resp.headers.get("Content-Length")
            want = int(length) if length and length.isdigit() else None
            got = 0
            try:
                with part.open("ab" if have else "wb") as f:
                    while True:
                        chunk = resp.read(CHUNK)
                        if not chunk:
                            break
                        f.write(chunk)
                        got += len(chunk)
            except (OSError, http.client.HTTPException) as e:
                raise _Retryable(f"{type(e).__name__}: {e}", progress=got > 0) from None
            if want is not None and got < want:
                raise _Retryable(f"the transfer stopped after {got} of {want} bytes",
                                 progress=got > 0)
    _with_retries(url, attempt)


def _digest(path: Path) -> tuple[str, int]:
    h, n = hashlib.sha256(), 0
    with path.open("rb") as f:
        while True:
            b = f.read(CHUNK)
            if not b:
                return h.hexdigest(), n
            h.update(b)
            n += len(b)


# ----------------------------------------------------------------------------- the manifest

def _safe_name(name) -> str:
    """A file name the manifest or the hub may name: a relative path of plain components, never
    one that leaves the directory or collides with the marker. Raises FetchModelError."""
    ok = (isinstance(name, str) and name and "\\" not in name and "\0" not in name
          and not name.startswith("/")
          and all(p not in ("", ".", "..") for p in name.split("/"))
          and name != MODEL_MARKER and not name.endswith(".part"))
    if not ok:
        raise FetchModelError(f"{name!r} is not a file name this command will write")
    return name


def load_manifest(path: Path) -> dict:
    try:
        m = json.loads(path.read_text(encoding="utf-8"))
        files = m["files"]
        assert isinstance(m["model"], str) and _COMMIT.fullmatch(m["revision"])
        assert isinstance(files, dict) and files
    except (OSError, ValueError, KeyError, AssertionError, TypeError) as e:
        raise FetchModelError(f"{path}: not a manifest this command wrote "
                              f"({type(e).__name__}: {e})") from None
    for name, ent in files.items():
        _safe_name(name)
        if not (isinstance(ent, dict) and isinstance(ent.get("sha256"), str)
                and _SHA256.fullmatch(ent["sha256"])
                and isinstance(ent.get("size"), int) and ent["size"] >= 0):
            raise FetchModelError(f"{path}: the entry for {name!r} has no valid sha256 and size")
    return m


def _write_manifest(path: Path, model: str, revision: str, files: dict) -> None:
    text = json.dumps({"model": model, "revision": revision, "files": files},
                      indent=1, sort_keys=True) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    if path.exists():
        tmp.unlink()
        raise FetchModelError(f"{path} appeared while this ran; not overwriting it")
    os.replace(tmp, path)


def _write_marker(dest: Path, manifest: Path, model: str, revision: str) -> None:
    (dest / MODEL_MARKER).write_text(json.dumps({
        "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
        "model": model, "revision": revision}, indent=1, sort_keys=True) + "\n",
        encoding="utf-8")


# --------------------------------------------------------------------------------- the modes

def _file_url(endpoint: str, model: str, commit: str, name: str) -> str:
    return (f"{endpoint}/{urllib.parse.quote(model, safe='/')}/resolve/{commit}/"
            f"{urllib.parse.quote(name)}")


def _fetch_verified(url: str, ua: str, final: Path, size: int | None,
                    sha: str | None) -> tuple[str, int]:
    """Download `url` to `final` and return (sha256, size), having checked what is known
    (`size`, `sha`). A mismatch discards the file and is fetched again once from scratch; a
    second mismatch is an error. Nothing unverified is left at `final`."""
    part = final.with_name(final.name + ".part")
    problem = ""
    for _ in range(2):
        _download(url, ua, part, size)
        got_sha, got_size = _digest(part)
        problem = ("" if (size is None or got_size == size) and (sha is None or got_sha == sha)
                   else (f"size {got_size} != {size}" if size is not None and got_size != size
                         else f"sha256 {got_sha} != {sha}"))
        if not problem:
            os.replace(part, final)
            return got_sha, got_size
        part.unlink(missing_ok=True)
    raise FetchModelError(f"{final.name}: the bytes the host served do not match what was "
                          f"expected ({problem}), twice. Nothing was left in place")


def _verify(a, model: str, revision: str, manifest_path: Path, dest: Path, ua: str) -> int:
    if not _COMMIT.fullmatch(revision):
        raise FetchModelError(f"revision {revision!r} is not a commit. A branch or tag moves, so "
                              f"a pinned fetch refuses it; give the 40-character commit (the "
                              f"manifest records it)")
    if not manifest_path.is_file():
        raise FetchModelError(f"{manifest_path} does not exist. Create it once, on purpose, "
                              f"with --write-manifest, and commit it with the corpus")
    m = load_manifest(manifest_path)
    if m["model"] != model or m["revision"] != revision:
        raise FetchModelError(f"the manifest {manifest_path} is for {m['model']} at "
                              f"{m['revision']}, not {model} at {revision}; refusing")
    files = m["files"]
    (dest / MODEL_MARKER).unlink(missing_ok=True)       # a failed run must not read as verified
    if dest.is_dir():
        known = set(files) | {f + ".part" for f in files}
        extra = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*")
                       if p.is_file() and p.relative_to(dest).as_posix() not in known)
        if extra:
            raise FetchModelError(f"{dest} holds files the manifest does not list: "
                                  f"{', '.join(extra)}")
    dest.mkdir(parents=True, exist_ok=True)
    fetched = 0
    for name, ent in sorted(files.items()):
        final = dest / name
        if final.is_file() and _digest(final) == (ent["sha256"], ent["size"]):
            continue
        final.unlink(missing_ok=True)
        print(f"fetching {name} ({ent['size']} bytes)", flush=True)
        _fetch_verified(_file_url(a.endpoint, model, revision, name), ua, final,
                        ent["size"], ent["sha256"])
        fetched += 1
    _write_marker(dest, manifest_path, model, revision)
    print(f"{model} at {revision}: {len(files)} files verified against {manifest_path} "
          f"({fetched} fetched) in {dest}")
    return 0


def _write(a, model: str, revision: str, manifest_path: Path, dest: Path, ua: str) -> int:
    if manifest_path.exists():
        raise FetchModelError(f"{manifest_path} already exists. --write-manifest never "
                              f"overwrites one: re-pinning is a decision, so remove it in a "
                              f"reviewed change first")
    quoted = urllib.parse.quote(model, safe="/")
    listing = _get_json(f"{a.endpoint}/api/models/{quoted}/revision/"
                        f"{urllib.parse.quote(revision)}?blobs=true", ua)
    commit = listing.get("sha") if isinstance(listing, dict) else None
    if not (isinstance(commit, str) and _COMMIT.fullmatch(commit)):
        raise FetchModelError("the hub's answer names no commit for that revision")
    if _COMMIT.fullmatch(revision) and commit != revision:
        raise FetchModelError(f"asked for {revision}, the hub answered {commit}")
    if commit != revision:
        print(f"{revision} resolves to commit {commit}")
    siblings = listing.get("siblings")
    if not (isinstance(siblings, list) and siblings):
        raise FetchModelError("the hub lists no files for that revision")
    siblings = sorted(siblings, key=lambda s: str(s.get("rfilename")))
    if a.include:
        names = [str(s.get("rfilename")) for s in siblings]
        unmatched = [p for p in a.include if not fnmatch.filter(names, p)]
        if unmatched:
            raise FetchModelError(f"--include {', '.join(unmatched)} matches no file the hub "
                                  f"lists at {commit} (it lists: {', '.join(names)})")
        siblings = [s for s in siblings
                    if any(fnmatch.fnmatchcase(str(s.get("rfilename")), p) for p in a.include)]
    (dest / MODEL_MARKER).unlink(missing_ok=True)
    dest.mkdir(parents=True, exist_ok=True)
    files = {}
    for s in siblings:
        name = _safe_name(s.get("rfilename"))
        size = s.get("size") if isinstance(s.get("size"), int) else None
        lfs = s.get("lfs") if isinstance(s.get("lfs"), dict) else {}
        sha = lfs.get("sha256") if isinstance(lfs.get("sha256"), str) else None
        print(f"fetching {name}" + (f" ({size} bytes)" if size is not None else ""), flush=True)
        (dest / name).unlink(missing_ok=True)
        got_sha, got_size = _fetch_verified(_file_url(a.endpoint, model, commit, name), ua,
                                            dest / name, size, sha)
        files[name] = {"sha256": got_sha, "size": got_size}
    _write_manifest(manifest_path, model, commit, files)
    _write_marker(dest, manifest_path, model, commit)
    print(f"wrote {manifest_path}: {model} at {commit}, {len(files)} files. Name the commit as "
          f"plugins.semantic_model_revision in corpus.yml and commit the manifest.")
    return 0


# ------------------------------------------------------------------------------------ the CLI

def build_arg_parser() -> argparse.ArgumentParser:
    """The console script's parser, reachable without fetching (the recipe in
    docs/semantic.md is tested against it)."""
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dest", required=True, help="directory to fill; load the model from it "
                    "with `corpus-build-semantic-index --model-path` / CORPUS_SEMANTIC_MODEL_PATH")
    ap.add_argument("--config", default="_meta/corpus.yml",
                    help="read plugins.semantic_model and plugins.semantic_model_revision "
                    "from here (default _meta/corpus.yml)")
    ap.add_argument("--model", help="model id; default plugins.semantic_model")
    ap.add_argument("--revision", help="the commit to fetch; default "
                    "plugins.semantic_model_revision. With --write-manifest a branch or tag is "
                    "accepted and resolved to its commit")
    ap.add_argument("--manifest", help=f"checksum manifest (default _meta/{DEFAULT_MANIFEST_NAME} "
                    "beside the corpus.yml)")
    ap.add_argument("--include", action="append", metavar="PATTERN",
                    help="with --write-manifest: fetch and record only the files matching this "
                    "pattern (repeatable; `*` crosses folders). A model repository carries files "
                    "no loader reads, such as a second copy of the weights as ONNX; the manifest "
                    "then says which are needed. Default: every file")
    ap.add_argument("--write-manifest", action="store_true",
                    help="create the manifest from what the hub serves, once. Never the "
                    "default; refuses to overwrite one")
    ap.add_argument("--endpoint", default=DEFAULT_ENDPOINT, help=argparse.SUPPRESS)
    return ap


def main(argv=None) -> int:
    ap = build_arg_parser()
    a = ap.parse_args(argv)
    if a.include and not a.write_manifest:
        ap.error("--include only applies with --write-manifest; a pinned fetch takes its file "
                 "list from the manifest")
    a.endpoint = a.endpoint.rstrip("/")
    global _last_request
    _last_request = None
    try:
        cfg = None
        cfg_path = Path(a.config)
        if cfg_path.is_file():
            from .. import config as config_mod
            cfg = config_mod.load(str(cfg_path))
        model = a.model or (cfg.semantic_model if cfg else None)
        revision = a.revision or (cfg.semantic_model_revision if cfg else None)
        if not model:
            raise FetchModelError("no model: pass --model or name plugins.semantic_model in "
                                  f"{a.config}")
        if not revision:
            raise FetchModelError("no revision: pass --revision or name "
                                  f"plugins.semantic_model_revision in {a.config}")
        manifest = Path(a.manifest) if a.manifest else (
            (cfg.root if cfg else Path.cwd()) / "_meta" / DEFAULT_MANIFEST_NAME)
        ua = default_user_agent(cfg)
        run = _write if a.write_manifest else _verify
        return run(a, model, revision, manifest, Path(a.dest), ua)
    except FetchModelError as e:
        print(f"corpus-fetch-semantic-model: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
