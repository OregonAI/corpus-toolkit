"""Build the embeddings artifact for any corpus.

  python3 -m corpus_toolkit.semantic.build --config _meta/corpus.yml \
      --backend sentence-transformers
  python3 -m corpus_toolkit.semantic.build --config _meta/corpus.yml --check

Generalised from oregon-policy-repo/src/build_embeddings.py, which was reachable by one
corpus and hardcoded that corpus's paths and headings.

WHAT HAD TO BE GENERALISED, and why it is not cosmetic. The original took `## At a glance`
plus `## Full text`, falling back to `## Key provisions`. That is a correct description of
one corpus and wrong for others: **oregon-budget has no `## Full text` section anywhere** --
its documents are generated tables under `## Spending by band`, `## Largest vendors` and so
on. Run unchanged there, it would have embedded 1,761 glance paragraphs and silently
indexed none of the actual content. Section selection is therefore per-corpus config with a
whole-body fallback, and `--check` reports how much text each document contributed so an
empty corpus is visible rather than merely quiet.

PIN --backend FOR PRODUCTION BUILDS. `auto` reads the BUILD host's GPU, not the serve
host's; a rebuild on a GPU workstation already produced, once, an artifact the 2-core deploy
host could not serve.

The artifact is three files in `_meta/embeddings/`:

    vectors.i8.npy   int8 [n_chunks, dim], each row L2-normalized x 127
    chunks.jsonl     one object per ROW, in row order: {doc_id, heading, ordinal, preview}
    meta.json        {backend, model, model_revision, dim, granularity, n_chunks,
                      fingerprint, chunk_chars, chunk_overlap, ...}

WHAT AN INDEX SAYS IT WAS BUILT FROM (corpus-toolkit#257). `meta.json` records the backend,
the model id, the model's revision (the hub commit, when the backend can know it; null
otherwise, never guessed) and the chunking. `fingerprint` is the CONTENT hash and nothing
else: its value for unchanged content is the one every index in service was built with, so
it is frozen. The provenance fields are compared one by one, never folded into it.

WHICH BACKEND AND MODEL. `plugins.semantic_backend` and `plugins.semantic_model` in
`_meta/corpus.yml` name them for the corpus; `--backend` / `--model` override, and a corpus
that names nothing builds with the defaults it always had. `--check` exits non-zero when the
content differs, or -- only for a corpus that names a backend or a model -- when the artifact
was built with another backend or model, or with other chunking than this toolkit uses. An
artifact from before these fields existed has no revision and is judged on what it does
carry; one with no `fingerprint` at all is a failure, as before.

PINNING THE MODEL AND SAVING THE START-UP HASH (corpus-toolkit#256). `plugins.semantic_model_
revision` names the commit the model must be at: a build whose loaded model is at another one,
or at one it cannot name, writes nothing, and `--check` fails an index that does not record it.
`--model-path DIR` loads the weights from a directory (what `corpus-fetch-semantic-model` fills
and verified against its manifest); the index still records the model's real id and revision.
A whole-corpus build in a git checkout that is clean, or dirty only by unstaged deletions of
tracked non-content files (an image built from a `.dockerignore`d context), also records
`content_state` and `content_listing` (`content_record`), so a server serving that same tree
trusts `fingerprint` instead of re-hashing 84,000 documents at every start. The fingerprint
itself is unchanged.

Row -> doc_id is POSITIONAL: row i is line i of chunks.jsonl. The only integrity check is a
length comparison at load, so the two files must be written together or not at all.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath

from .. import config as config_mod
from ..repo import (NON_CONTENT_NAMES, content_files, extract_fulltext, parse_frontmatter,
                    repo_state)
from .embedders import make_embedder

CHUNK_CHARS = 3200      # ~800 tokens
OVERLAP = 200
BATCH = 256             # outer encode/report granularity; the embedder batches internally

# Tried in order; the first present wins for the "body" unit. `## Full text` is the
# platform's verbatim-source convention and is right wherever it exists.
DEFAULT_BODY_HEADINGS = ["Full text", "Key provisions"]
GLANCE_HEADING = "At a glance"


def _section(body: str, heading: str):
    m = re.search(rf"^## {re.escape(heading)}\s*$(.*?)(?=^## |\Z)", body, re.M | re.S)
    return m.group(1).strip() if m else None


def _strip_frontmatter(text: str) -> str:
    parts = text.split("---", 2)
    return parts[2] if len(parts) >= 3 else text


def doc_units(path: Path, body_headings: list[str] | None = None,
              whole_body_fallback: bool = True):
    """(doc_id, title, [(heading, text), ...]) -- the embeddable units of one document."""
    fm, body = parse_frontmatter(path)
    units = []
    if fm.get("content_mode") == "stub":
        # A stub holds a disclaimer and a reason, no text (corpus-toolkit#213). The
        # whole-body fallback below would otherwise embed that, and a stub must never come
        # back as a passage.
        return fm["id"], fm.get("title", ""), units
    glance = _section(body, GLANCE_HEADING)
    if glance:
        units.append((GLANCE_HEADING, glance))

    main = extract_fulltext(body)
    if not main:
        for h in (body_headings or DEFAULT_BODY_HEADINGS):
            main = _section(body, h)
            if main:
                units.append((h, main))
                break
    else:
        units.append(("Full text", main))

    # A DOCUMENT WITH NO RECOGNISED SECTION IS NOT AN EMPTY DOCUMENT. Corpora of generated
    # tables carry their content under headings no shared list can enumerate. Falling back
    # to the whole body embeds what is actually there; the alternative is a corpus that
    # indexes its own summaries and reports success.
    if len(units) <= 1 and whole_body_fallback:
        rest = _strip_frontmatter(path.read_text(encoding="utf-8", errors="replace"))
        rest = re.sub(rf"^## {re.escape(GLANCE_HEADING)}\s*$.*?(?=^## |\Z)", "", rest,
                      flags=re.M | re.S).strip()
        if rest:
            units.append(("Body", rest))
    return fm["id"], fm.get("title", ""), units


def chunk_text(text: str, size: int = CHUNK_CHARS, overlap: int = OVERLAP):
    """Split on paragraph boundaries into <= size-char chunks with light overlap."""
    text = text.strip()
    if len(text) <= size:
        return [text] if text else []
    chunks, i = [], 0
    while i < len(text):
        end = min(i + size, len(text))
        if end < len(text):
            brk = text.rfind("\n\n", i + size // 2, end)
            if brk == -1:
                brk = text.rfind(". ", i + size // 2, end)
            if brk != -1:
                end = brk + 1
        chunks.append(text[i:end].strip())
        if end >= len(text):
            break
        i = max(end - overlap, i + 1)
    return [c for c in chunks if c]


def iter_chunks(paths, body_headings=None):
    for p in paths:
        doc_id, title, units = doc_units(p, body_headings)
        ordinal = 0
        for heading, text in units:
            for ch in chunk_text(text):
                yield doc_id, heading, ordinal, title, ch
                ordinal += 1


def corpus_fingerprint(paths, body_headings=None) -> str:
    """Hash of (doc_id + embeddable text). Changes when the content changes, not on
    unrelated commits -- so --check can detect staleness without re-embedding.

    It does not cover the MODEL or the chunking, and its value for unchanged content must
    never move (every index in service carries it). Those are recorded beside it in
    meta.json and compared by `provenance_mismatches`.
    """
    h = hashlib.sha256()
    for p in sorted(paths):
        doc_id, _title, units = doc_units(p, body_headings)
        h.update(doc_id.encode())
        for heading, text in units:
            h.update(heading.encode())
            h.update(re.sub(r"\s+", " ", text).strip().encode())
    return h.hexdigest()


def quantize_int8(vecs):
    import numpy as np
    return np.clip(np.rint(vecs * 127.0), -127, 127).astype(np.int8)


def _body_headings(cfg):
    plugins = getattr(cfg, "raw", {}).get("plugins") if hasattr(cfg, "raw") else None
    if isinstance(plugins, dict):
        bh = plugins.get("semantic_body_headings")
        if isinstance(bh, list) and bh:
            return bh
    return None


def content_fingerprint(cfg) -> str:
    """`corpus_fingerprint` of everything this corpus serves, by the rules the builder uses.
    The serve side calls this to ask whether its index matches its content."""
    return corpus_fingerprint(list(content_files(cfg)), _body_headings(cfg))


def _would_be_content(cfg, rel: str) -> bool:
    """(Not `repo._is_content_path`, which asks the same of an existing Path under another
    rule: this one must answer for a file that is gone.) Would `content_files` yield (or have yielded) this root-relative path? The same
    rule, applied to a path that may no longer exist, and conservative: the corpus's own
    config counts too, because its headings decide what gets hashed."""
    pure = PurePosixPath(rel)
    try:
        if (cfg.root / rel).resolve() == Path(cfg.config_path).resolve():
            return True
    except OSError:
        return True
    if not pure.name.endswith(".md") or pure.name.startswith("_") or pure.name in NON_CONTENT_NAMES:
        return False
    for d in cfg.content_dirs:
        d = PurePosixPath(d.replace("\\", "/"))
        if d.parts in ((), (".",)) or pure.parts[:len(d.parts)] == d.parts:
            return True
    return False


def _dirty_only_by_missing_non_content(cfg, status_z: str, toplevel: Path | None = None) -> bool:
    """True when every entry of `git status --porcelain -z` is an unstaged deletion of a
    tracked file that is not content. That is the whole shape of a docker build context whose
    .dockerignore drops tracked snapshots and CI files; anything else (a modification, an
    untracked or staged path, a rename, a deleted content file) is a difference in content or
    in how the tree got here, and is not vouched for.

    Porcelain paths are relative to the repository root, which is above the corpus root when
    the corpus lives in a subdirectory; `toplevel` (the repository root) lets them be read
    against the corpus root. A path outside the corpus root is not content of this corpus."""
    base = (toplevel or cfg.root).resolve()
    root = cfg.root.resolve()
    for entry in (e for e in status_z.split("\0") if e):
        if not entry.startswith(" D "):
            return False
        try:
            rel = (base / entry[3:]).relative_to(root).as_posix()
        except ValueError:
            continue
        if _would_be_content(cfg, rel):
            return False
    return True


def content_record(cfg) -> dict | None:
    """What a build writes into `meta.json` so a server can skip re-hashing the content
    (corpus-toolkit#256), or None when nothing can be vouched for.

    The record is two strings and is tied to the same notion of "this content" that the
    full-text cache uses (`ensure_index` keys on `repo_state`: HEAD plus the digest of `git
    status`):

      content_state    `repo_state(root)`, taken only when `git status` lists nothing or
                       lists nothing but unstaged deletions of tracked files that are not
                       content. A clean tree is HEAD's bytes. A tree missing tracked
                       NON-content files (what a .dockerignore makes of every real corpus
                       image) holds HEAD's bytes in every content file too: a modified
                       content file would be listed as modified, an added one as untracked,
                       a deleted one as deleted, and the first two refuse the record here.
                       The state digests the status, so at serve time the same deletions
                       give the same state and ANY other dirty set (one more or one fewer
                       entry, a content file touched) gives another, which hashes instead.
                       Any other dirty entry is refused: the status names a modified path,
                       not its bytes, so a file edited again after the build would look the
                       same.
      content_listing  digest of every content file's path and size, for what git does not
                       list: a file the corpus's .gitignore hides. Size, not mtime: an
                       ignored file edited to the same size goes unseen (documented), and an
                       mtime would not survive the copy between image stages.

    The server trusts the recorded fingerprint only when BOTH equal what it sees now; any
    difference, or a record that was never written, sends it back to hashing. An image never
    differs (the build stage and the served tree are copies of one context); a dev checkout
    whose files changed does. Never raises: no git, no commit, a git that errors (it answers
    with the empty HEAD), a dirty tree of any other shape all give None, because a record
    that cannot be checked is a claim.
    """
    try:
        state = repo_state(cfg.root, ttl_seconds=0)
        head, _, _digest = state.partition(":")
        if not head:
            return None
        # `repo_state` ignores git's exit codes: a `status` that failed (an unreadable index)
        # prints nothing and so looks clean. Ask again, parseably, and require success.
        st = subprocess.run(["git", "status", "--porcelain", "-z"], cwd=cfg.root,
                            capture_output=True, text=True)
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cfg.root,
                             capture_output=True, text=True)
        if st.returncode != 0 or top.returncode != 0 or not _dirty_only_by_missing_non_content(
                cfg, st.stdout, Path(top.stdout.strip())):
            return None
        h = hashlib.sha256()
        for p in content_files(cfg):
            h.update(p.relative_to(cfg.root).as_posix().encode())
            h.update(b"\0")
            h.update(str(p.stat().st_size).encode())
            h.update(b"\n")
        return {"content_state": state, "content_listing": h.hexdigest()}
    except Exception:                                          # noqa: BLE001
        return None


def _paths_and_dir(config_path: str, out: str | None = None):
    """(config, content paths, artifact dir, body headings).

    `out` exists because `_meta/embeddings/` is not always free. oregon-legislature already
    keeps a DIFFERENT artifact there -- a measure-level index built by its own
    src/build_measure_embeddings.py and consumed by its topic map, with `granularity:
    measure` and `rows.jsonl` instead of `chunks.jsonl`. Writing a chunk-level search index
    to the same path would overwrite it, and the topic map's staleness check keys on a
    fingerprint that would still match, so the damage would not surface until someone looked
    at the map.

    Precedence: `--out`, then `_meta/embeddings`. NEITHER serving variable is read here,
    not `CORPUS_SEMANTIC_DIR` and not `CORPUS_EMBEDDINGS_DIR` (corpus-toolkit#227). Both
    tell the READER where a mounted artifact is, and the natural way to set them is in the
    image or a shared pod env. A build job or a CI `--check` that inherited that env would
    then write to (or check) the serving mount, which is read-only or ephemeral, while the
    publish step still read the stale `_meta/embeddings`. So a build goes where `--out`
    says or to the default, whatever the environment; a set `CORPUS_EMBEDDINGS_DIR` that
    points elsewhere is only reported, so the operator can see the two differ.
    """
    cfg = config_mod.load(config_path)
    body_headings = _body_headings(cfg)
    d = Path(out) if out else cfg.root / "_meta" / "embeddings"
    if not d.is_absolute():
        d = cfg.root / d
    env = os.environ.get("CORPUS_EMBEDDINGS_DIR")
    if env:
        served = Path(env) if Path(env).is_absolute() else cfg.root / env
        if os.path.abspath(served) != os.path.abspath(d):
            print(f"note: CORPUS_EMBEDDINGS_DIR={env} is a serve-time setting and is not "
                  f"used by the builder; using {d}. Pass --out to build elsewhere.",
                  file=sys.stderr)
    return cfg, list(content_files(cfg)), d, body_headings


def resolve_backend_and_model(cfg, backend=None, model=None):
    """(backend, model) for a build: the flag, else what corpus.yml names, else the default.

    A model named in corpus.yml belongs to the backend named there. When `--backend` asks
    for a different one, the corpus's model is not carried over to it: `potion-retrieval-32M`
    handed to `sentence-transformers` would be a different thing, silently."""
    named_backend = getattr(cfg, "semantic_backend", None)
    named_model = getattr(cfg, "semantic_model", None)
    chosen = backend or named_backend or "auto"
    if model is None and (backend is None or backend == named_backend):
        model = named_model
    return chosen, model


def pinned_revision(cfg, backend, model) -> str | None:
    """The revision this build must load, or None when it is not pinned (or the pin is not
    this build's to apply).

    `plugins.semantic_model_revision` is a revision OF the model corpus.yml names. When a flag
    has replaced the model or the backend the pin is about something else, and applying it
    would refuse every build; it is dropped with a note rather than silently."""
    want = getattr(cfg, "semantic_model_revision", None)
    if not want:
        return None
    if model == cfg.semantic_model and cfg.semantic_backend in (None, backend):
        return want
    print(f"note: corpus.yml pins the revision of {cfg.semantic_model!r}; this build uses "
          f"{backend}/{model}, so the revision pin is not applied", file=sys.stderr)
    return None


def build(config_path: str, backend=None, limit=None, dim=384, model=None,
          out=None, model_path=None) -> int:
    import numpy as np
    cfg, paths, emb_dir, body_headings = _paths_and_dir(config_path, out)
    if limit:
        paths = paths[:limit]
    backend, model = resolve_backend_and_model(cfg, backend, model)
    if model_path and not Path(model_path).is_dir():
        print(f"--model-path {model_path} is not a directory; nothing was built (it would "
              f"otherwise load the model from the hub, which is what the path is for "
              f"avoiding).", file=sys.stderr)
        return 1
    emb = make_embedder(backend, dim, model, model_path)
    pin = pinned_revision(cfg, backend, model)
    if pin and getattr(emb, "revision", None) != pin:
        got = getattr(emb, "revision", None)
        print(f"refusing to write an index: corpus.yml pins {model or getattr(emb, 'model', None)!r} "
              f"at revision {pin}, but the model this build loaded "
              + (f"is at {got}" if got else "has a revision that cannot be determined")
              + ". Nothing was written.", file=sys.stderr)
        return 1
    # What the server may later trust instead of re-hashing the content. Taken before and
    # after the encoding: content that moved during the build is not vouched for. A --limit
    # build hashes a subset, which the server's whole-content hash would not equal.
    record_before = None if limit else content_record(cfg)

    ids, headings, ordinals, texts, previews = [], [], [], [], []
    for doc_id, heading, ordinal, title, chunk in iter_chunks(paths, body_headings):
        ids.append(doc_id)
        headings.append(heading)
        ordinals.append(ordinal)
        # Title-prefixed so a chunk deep in a long document still carries the document's
        # own identity for retrieval, not just its local text.
        texts.append(f"{title}\n\n{chunk}" if title else chunk)
        previews.append(chunk[:160])
    n = len(texts)
    if not n:
        print(f"no embeddable text found in {len(paths)} document(s) -- check the "
              f"corpus's headings", file=sys.stderr)
        return 1

    print(f"embedding {n} chunks across {len(set(ids))} documents ({emb.name}) …",
          flush=True)
    out = np.empty((n, emb.dim), dtype=np.int8)
    t0 = time.time()
    for start in range(0, n, BATCH):
        batch = texts[start:start + BATCH]
        out[start:start + len(batch)] = quantize_int8(emb.encode(batch))
        done = start + len(batch)
        if done % (BATCH * 4) == 0 or done == n:
            rate = done / max(time.time() - t0, 1e-6)
            print(f"  {done}/{n} ({done*100//n}%) · {rate:.1f} chunks/s · "
                  f"ETA {(n - done) / max(rate, 1e-6) / 60:.0f} min", flush=True)

    # After the encoding and BEFORE anything is written: an artifact directory inside the
    # tree that git does not ignore would make the tree dirty from here on.
    record = record_before if record_before and content_record(cfg) == record_before else None
    emb_dir.mkdir(parents=True, exist_ok=True)
    np.save(emb_dir / "vectors.i8.npy", out)
    with (emb_dir / "chunks.jsonl").open("w", encoding="utf-8") as f:
        for i in range(n):
            f.write(json.dumps({"doc_id": ids[i], "heading": headings[i],
                                "ordinal": ordinals[i], "preview": previews[i]}) + "\n")
    (emb_dir / "meta.json").write_text(json.dumps({
        "backend": emb.name,
        "model": getattr(emb, "model", None),
        # The hub commit the model was loaded at, when the backend can know it; null when it
        # cannot (hashing, a local directory without the fetch command's marker, a remote encoder).
        # Never invented.
        "model_revision": getattr(emb, "revision", None),
        "dim": int(emb.dim),
        "granularity": "chunk",
        "n_chunks": n,
        "n_documents": len(set(ids)),
        "fingerprint": corpus_fingerprint(paths, body_headings),
        **(record or {}),
        "chunk_chars": CHUNK_CHARS,
        "chunk_overlap": OVERLAP,
        "note": ("one int8 vector per CHUNK (title-prefixed, paragraph-chunked with "
                 "overlap). Multiple chunks share a doc_id; the serve side dedupes to "
                 "each document's best-scoring chunk."),
    }, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {emb_dir}: {n} chunks x {emb.dim} dims "
          f"({out.nbytes / 1e6:.0f} MB int8)")
    return 0


def check(config_path: str, out=None) -> int:
    """Is the artifact current for this corpus's content? Offline, no model needed."""
    cfg, paths, emb_dir, body_headings = _paths_and_dir(config_path, out)
    meta_p = emb_dir / "meta.json"
    if not meta_p.is_file():
        # SOFT PASS. The artifact is gitignored and absent from every fresh clone and from
        # CI, so a hard failure here would make the check unrunnable exactly where it runs.
        print(f"{meta_p} absent — nothing to check (artifact is built out of band)")
        return 0
    meta = json.loads(meta_p.read_text())
    want = corpus_fingerprint(paths, body_headings)
    if meta.get("fingerprint") != want:
        print(f"embeddings are stale: content fingerprint {want[:12]}… but the artifact "
              f"was built from {str(meta.get('fingerprint'))[:12]}… — rebuild with "
              f"`python3 -m corpus_toolkit.semantic.build --config {config_path} "
              f"--backend {meta.get('backend')}`", file=sys.stderr)
        return 1
    problems = provenance_mismatches(cfg, meta)
    if problems:
        print("embeddings were built from something other than this corpus now names: "
              + "; ".join(problems) + f" — rebuild with `python3 -m corpus_toolkit.semantic"
              f".build --config {config_path}`", file=sys.stderr)
        return 1
    print(f"embeddings current: {meta.get('n_chunks')} chunks, "
          f"{meta.get('backend')}/{meta.get('model')} dim {meta.get('dim')}")
    return 0


def provenance_mismatches(cfg, meta: dict) -> list[str]:
    """How the artifact differs from what corpus.yml names. Empty when the corpus names no
    backend and no model (it has asked for nothing to be checked), and for any field the
    artifact does not record (an index from before the field existed).

    Chunking is not nameable; it is compared with the chunking THIS toolkit would build
    with, because the serve side re-chunks documents with the same code to page a hit
    (`FileBackend`), and an index chunked differently addresses other text."""
    want_backend = getattr(cfg, "semantic_backend", None)
    want_model = getattr(cfg, "semantic_model", None)
    if not (want_backend or want_model):
        return []
    out = []
    if want_backend and meta.get("backend") not in (None, want_backend):
        out.append(f"backend is {meta['backend']!r} but corpus.yml names {want_backend!r}")
    if want_model and meta.get("model") not in (None, want_model):
        out.append(f"model is {meta['model']!r} but corpus.yml names {want_model!r}")
    want_rev = getattr(cfg, "semantic_model_revision", None)
    if want_rev and meta.get("model_revision") != want_rev:
        got = meta.get("model_revision")
        out.append(f"model_revision is {got!r} but corpus.yml pins {want_rev!r}"
                   + ("" if got else " (the index records no revision, so it cannot be shown "
                                     "to be built from it)"))
    for key, now in (("chunk_chars", CHUNK_CHARS), ("chunk_overlap", OVERLAP)):
        if meta.get(key) not in (None, now):
            out.append(f"{key} (chunking) is {meta[key]!r} but this toolkit uses {now!r}")
    return out


def build_arg_parser() -> argparse.ArgumentParser:
    """The console script's parser, reachable without running a build (the recipe in
    docs/semantic.md is tested against it)."""
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="_meta/corpus.yml")
    ap.add_argument("--backend", default=None,
                    help="default: plugins.semantic_backend in corpus.yml, else auto",
                    choices=["auto", "hashing", "model2vec", "sentence-transformers"])
    ap.add_argument("--model", help="default: plugins.semantic_model in corpus.yml")
    ap.add_argument("--model-path", help="a directory holding the model's weights, such as one "
                    "`corpus-fetch-semantic-model` filled: where to load them from, not which "
                    "model (the id recorded in the index stays the model's)")
    ap.add_argument("--dim", type=int, default=384, help="hashing backend only")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--out", help="artifact directory (default _meta/embeddings; the "
                                  "serve-time CORPUS_EMBEDDINGS_DIR is not read); use "
                                  "when that path already holds a different artifact")
    return ap


def main() -> int:
    a = build_arg_parser().parse_args()
    if a.check:
        return check(a.config, a.out)
    return build(a.config, a.backend, a.limit, a.dim, a.model, a.out, a.model_path)


if __name__ == "__main__":
    sys.exit(main())
