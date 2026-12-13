# Semantic search

Optional vector search over a prebuilt embeddings artifact, fused with the FTS5 keyword
index. Any corpus can enable it; none has to.

Undocumented until now — roughly 730 LOC across two releases (v1.17.0, v1.18.0) with no
entry in the README contents table, nothing in `docs/`, and no mention in
`reference-architecture.md` (corpus-toolkit#41).

## Enabling it

```yaml
# _meta/corpus.yml
plugins:
  semantic_search_module: "corpus_toolkit.semantic.search"
```

Seven corpora share this one module rather than seven copies drifting apart.
`plugins.load_module` looks for `<root>/corpus_toolkit/semantic/search.py` first and falls
back to `importlib.import_module`, so an installed-package path resolves with no per-repo
shim.

Install the extra, then build:

```bash
pip install "corpus-toolkit[semantic]"
corpus-build-semantic-index --config _meta/corpus.yml --backend sentence-transformers
corpus-build-semantic-index --config _meta/corpus.yml --check
```

## The artifact

Three files in `_meta/embeddings/`, written together or not at all:

| file | contents |
|---|---|
| `vectors.i8.npy` | int8 `[n_chunks, dim]`, each row L2-normalized × 127 |
| `chunks.jsonl` | one object per **row**, in row order: `{doc_id, heading, ordinal, preview}` |
| `meta.json` | `{backend, model, model_revision, dim, granularity, n_chunks, fingerprint, chunk_chars, chunk_overlap, …}` |

**Row → doc_id is positional**: row *i* is line *i* of `chunks.jsonl`. The only integrity
check is a length comparison at load, so a partially-written pair is not detectable.

**It is built, not committed.** Mount it at runtime. A corpus that commits it gains a large
binary that goes stale silently against its own content.

**Mount it outside the repo tree** and set `CORPUS_EMBEDDINGS_DIR` to the mount point
(corpus-toolkit#227). While any corpus may run a toolkit older than the one that added it
(a rollback, or a pin behind the others), set `CORPUS_SEMANTIC_DIR` to the same absolute
path too: older readers know only that name, and without it they find no artifact and
serve keyword-only without saying so. Mounting over `_meta/embeddings` hides any file the corpus tracks
there (`projection.2d.json`); git then reports it deleted, the FTS cache key (`HEAD` +
`git status --porcelain`) stops matching the image's, and the baked `fts.db` is rebuilt
on every start.

| who | where it looks, in order |
|---|---|
| reader (`semantic.search`) | `CORPUS_EMBEDDINGS_DIR`, `CORPUS_SEMANTIC_DIR` (older), `<root>/_meta/embeddings` |
| builder (`corpus-build-semantic-index`, `--check`) | `--out`, `<root>/_meta/embeddings` (reads neither variable) |

Use absolute paths. A relative `CORPUS_EMBEDDINGS_DIR` resolves against the corpus root
(against the cwd from the module-level shims, which have no config); a relative
`CORPUS_SEMANTIC_DIR` resolves against the cwd. Both variables are serve-time settings: a
build job that inherits them still writes to `--out` or `_meta/embeddings`.

## What an index was built from, and whether it still matches (corpus-toolkit#257)

`meta.json` says how the index was made: `backend`, `model`, `model_revision` (the hub commit when the backend can know
it, `null` otherwise, never guessed) and the chunking (`chunk_chars`, `chunk_overlap`). `fingerprint` is the hash of the
content only, and its value for unchanged content is frozen; the other fields are compared one by one.

A corpus can name its backend and model, so the build is not a matter of remembering flags:

```yaml
plugins:
  semantic_backend: "model2vec"                     # hashing | model2vec | sentence-transformers (not auto)
  semantic_model: "minishlab/potion-retrieval-32M"
```

Precedence is `--backend` / `--model`, then these keys, then the defaults (`auto`, each backend's own model). A model named
in `corpus.yml` is not handed to a different backend named by `--backend`.

`corpus-build-semantic-index --check` exits 1 and says which when the content differs, or, for a corpus that names a
backend or a model, when the artifact's backend or model differs from it, or its chunking from this toolkit's. A corpus that
names neither is checked on content alone.

**At start the server asks the same question of the content it serves.** `make(config)` starts a one-off check on a
background thread: it recomputes the content fingerprint and compares it with `meta.json`. The result is
`corpus_overview().semantic.index`, and `semantic_index` in `/healthz`:

| `index.state` | meaning |
|---|---|
| `checking` | the check has not finished; nothing waits for it |
| `current` | the index was built from the content being served |
| `stale` | it was not; `content_fingerprint` and `index_fingerprint` (12 characters each) say how it differs. One WARNING is logged |
| `unknown` | it could not be determined; `reason` says why (no `meta.json`, no fingerprint recorded, the content could not be read) |

A stale index is still served, and `/healthz` still passes (warn, not fail: the owner's decision is pending in #256). An
index from before #257 carries the same fingerprint and is judged on it.

**What it costs.** The check hashes every document's embeddable text, once per process start. Measured on the largest corpus
(executive-regulatory-frameworks, 83,975 documents, a warm desktop, two runs): listing the files 0.5 s, `corpus_fingerprint` 88.0 s and 87.6 s, single-threaded. It runs on a thread
that shares the interpreter with request handling, so it takes a share of one core for that long after every start, and
`index` reads `checking` for that long. If that is too much to run at every start, record the content fingerprint when the image
is built and compare that instead (a constant-time read at start); that is not built here.

## Three sharp edges

### 1. Failure degrades to keyword-only — retried, logged, and reported

Every load error is swallowed and `available()` returns `False`, at which point
`search_corpus` serves keyword-only **with nothing in the search response saying so**. A
missing mount looks like working search with slightly worse results.

Until corpus-toolkit#226 that failure was also **permanent**: the first failed load was
cached for the life of the process, so a corpus that started before its encoder served
keyword-only until restarted, even once the encoder answered. Now:

- **Retried, if it can heal.** A transient failure (encoder unreachable, artifact not
  mounted yet) is retried by the first query after `CORPUS_SEMANTIC_RETRY_SECONDS` (default
  `30`), doubling per consecutive failure up to 300 s. A deterministic one — `vectors/chunks
  length mismatch`, a dim mismatch, the encoder serving another model, numpy or
  sentence-transformers missing — is **not** retried: it needs a rebuild or redeploy, and
  retrying would re-read the whole matrix each time. The vectors are kept once they load, so
  a retry is one `/info` and one one-text `/encode`, both on the short
  `CORPUS_SEMANTIC_PROBE_TIMEOUT` (default `5` s), because it runs inside a search. While one
  request retries, concurrent ones serve keyword-only rather than wait for it. A search
  whose encode fails is served from the keyword ranking (in every mode, `semantic`
  included); after three consecutive failed searches the encoder is dropped and re-probed
  after the interval, so one slow `/encode` does not turn semantic off pod-wide.
- **Logged.** One `WARNING` on the `corpus_toolkit.semantic` logger when an outage starts
  (directory, stage, full cause); `INFO` when it ends. Retries in between log at `DEBUG`.
- **Reported.** `corpus_overview` returns `semantic: {available, reason, encoder_model}`
  (see the interface contract). It is the cached state — the overview never loads or
  probes — so before the first search it says `not loaded yet`.

Corpora that enable this should still assert `available()` in their healthcheck rather than
trusting that a green container means semantic search is running. `GET <path>/healthz`
(`docs/mcp-interface-contract.md`) checks the artifact and the encoder's model/dim, but it
does not load the index, so it does not replace that assertion.

### 2. Pin `--backend` for production builds

`auto` reads the **build** host's GPU, not the serve host's. A rebuild on a GPU workstation
has already produced, once, an artifact the 2-core deploy host could not serve.

### 3. Section selection is per-corpus, and the default is wrong for some corpora

The original implementation took `## At a glance` plus `## Full text`, falling back to
`## Key provisions` — a correct description of one corpus and wrong for others.
**oregon-budget has no `## Full text` section anywhere**; its documents are generated
tables under `## Spending by band`, `## Largest vendors` and so on. Run unchanged there, it
would have embedded 1,761 glance paragraphs and silently indexed none of the actual
content.

So selection is config, with a whole-body fallback, and `--check` reports how much text
each document contributed — an empty corpus is visible rather than merely quiet.

```yaml
plugins:
  semantic_body_headings: ["At a glance", "Spending by band", "Largest vendors"]
```

## The plugin contract

Two functions, duck-typed by `corpus_toolkit.mcp.backends` at query time:

```python
def available() -> bool: ...
def rank(query: str, want: int) -> list[str]: ...   # -> doc_ids
def status() -> dict: ...   # optional: {available, reason, encoder_model}, for corpus_overview
def last_query_failed() -> bool: ...   # optional: this thread's last rank() could not run
```

What the backend does with them, which constrains what `rank` may do:

- it is called with a **pool** size, `max(limit * 4, 40)` — not the caller's limit;
- it must **not** apply `doc_type`/`issuing_body` filters, which the backend applies after;
- results are fused with BM25 by **reciprocal rank**, so only the ORDER matters — scores are
  never compared across the two retrievers, because BM25 and cosine are not on one scale.

## Relationship to `### ` subsections and chunk paging

Distinct mechanisms that are easy to conflate. Chunks here are an **embedding** unit,
recomputed deterministically by the same chunker the index was built with (no offsets are
stored, so nothing can drift). `### ` subsections are an **addressing** unit in the document
text, served by `get_document(part=…)` since v1.21.0. A search hit may name a `chunk:N`
ordinal for retrieval; a human-meaningful heading comes from the subsection list.
