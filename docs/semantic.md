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
| `meta.json` | `{backend, model, model_revision, dim, granularity, n_chunks, fingerprint, content_state?, content_listing?, chunk_chars, chunk_overlap, …}` |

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
| model weights, serve side | `CORPUS_SEMANTIC_MODEL_PATH` (a directory) for the `model2vec` and `sentence-transformers` backends, else the hub cache |
| model weights, build side | `--model-path` (a directory; reads no variable), else the hub cache |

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
  semantic_model_revision: "6fc8051fab2a1e0ee76689cf08c853792ac285e7"   # optional: the model's commit
```

Precedence is `--backend` / `--model`, then these keys, then the defaults (`auto`, each backend's own model). A model named
in `corpus.yml` is not handed to a different backend named by `--backend`, and the revision belongs to the model it was named with (a
build that replaces the model by flag prints a note and does not apply it).

`corpus-build-semantic-index --check` exits 1 and says which when the content differs, or, for a corpus that names a
backend or a model, when the artifact's backend or model differs from it, or its chunking from this toolkit's, and, for a corpus that names `semantic_model_revision`, when the artifact does not record
that revision (an index that records none cannot be shown to be built from it). A corpus that names neither is checked on content alone.

**At start the server asks the same question of the content it serves.** `make(config)` starts a one-off check on a
background thread: it recomputes the content fingerprint and compares it with `meta.json`. The result is
`corpus_overview().semantic.index`, and `semantic_index` in `/healthz`:

| `index.state` | meaning |
|---|---|
| `checking` | the check has not finished; nothing waits for it |
| `current` | the index was built from the content being served; `determined` says `recorded` or `computed` (below) |
| `stale` | it was not; `content_fingerprint` and `index_fingerprint` (12 characters each) say how it differs, and `determined` is `computed`. One WARNING is logged |
| `unknown` | it could not be determined; `reason` says why (no `meta.json`, no fingerprint recorded, the content could not be read) |

A stale index is still served, and `/healthz` still passes (warn, not fail: the owner's decision is pending in #256). An
index from before #257 carries the same fingerprint and is judged on it.

**What it costs, and how an image avoids it.** Hashing every document's embeddable text takes, on the largest corpus
(executive-regulatory-frameworks, 83,975 documents, a warm desktop), about 88 s of one thread after every start, during which `index` reads
`checking`. A build therefore records, in `meta.json`, which content it hashed: `content_state` (`repo_state`, the git HEAD plus a digest
of `git status`, the same key the full-text cache `ensure_index` uses to decide its cache is valid) and `content_listing` (a digest of every
content file's path and size). The server trusts the recorded `fingerprint` instead of hashing **only when both equal what it sees now**, and says
so (`determined: "recorded"`). The record never changes `fingerprint` and `--check` does not use it: it always hashes.

**Which trees are trusted and which are not.** `git status` names a modified path, not its bytes, so a tree is vouched for only
when its status cannot hide a content change. The build writes the record from a whole-corpus build (not `--limit`), when the content did not move
during the build, and only when `git status --porcelain -z` succeeds and is one of:

* **empty** (a clean checkout): the tracked tree is HEAD's, byte for byte;
* **nothing but unstaged deletions (` D`) of tracked files that are not content**, the shape of every real corpus image: its `.dockerignore` drops
  thousands of tracked files (`_meta/snapshots`, `.github`; measured 4,715 and 3,688 in two corpora) so status is never empty there. "Content" is exactly what
  the fingerprint reads: the files `content_files` yields (a `*.md` under a content root, not starting with `_`, not `CHANGELOG.md`) and, because its headings decide
  what is hashed, `corpus.yml`. A content file that is modified would be listed as modified, an added one as untracked and a deleted one as a deleted *content* path, so
  none of them can sit inside this shape without being seen.

`content_state` is `repo_state`: HEAD plus a digest of that same status text, the key the full-text cache already uses. At serve the same deletions give
the same digest, so the record applies; anything else is a different state and the server **hashes instead**:

| tree at build | tree at serve | result |
|---|---|---|
| clean | the same commit, clean | `recorded` |
| missing tracked non-content files | the same files missing (a second copy of the same context) | `recorded` |
| clean or missing non-content files | a content file modified, deleted, or an untracked or ignored one added | `computed`; `stale` when the text differs |
| missing non-content files | a different set missing (one restored, one more removed, any other untracked file) | `computed`; `current` if the text is the same |
| any content file modified, deleted or untracked; a staged change; a rename; the deleted `corpus.yml` | any | nothing recorded, `computed` |
| `git` missing, not a checkout, or `git status` failing | any | nothing recorded or nothing trusted, `computed` |
| a `--limit` build | any | nothing recorded, `computed` |

A corpus whose root is a subdirectory of its repository is read the same way: `git status` paths are relative to the repository root, so they are resolved against it before being compared with the corpus's content roots.

The documented limit stays: `content_listing` is a digest of every content file's path and size, not its bytes or mtime (an mtime would not survive the
copy between image stages), so a **git-ignored** content file edited to the same size goes unseen by the record. Keep such files out of the tree or rebuild. A tracked file cannot do this: its edit is a ` M`
entry and changes the state.

**The two image stages must see the same status.** Both copy one context (`COPY . .`) and the final stage runs steps of its own, so any step that writes
into the repo tree between the copy and the serve would change the status. In the recipe below none does: the fetch writes `/model`, pip writes under
`site-packages`, the index goes to `/embeddings` (outside the tree), and `ensure_index` writes `_meta/.cache`, which the template's `.gitignore` lists. A corpus that does
not ignore what a build step writes into the tree gets a different status at serve, which falls back to hashing (slower, never wrong). Measured on states-government-it's image
(tracked deletions 4,715, toolkit built from this branch): `semantic_index` was `current`, `determined: "recorded"` about 1 s after the container started; with one word of one
document changed it was `stale`, `determined: "computed"` after about 8.6 s (that corpus has 2,331 documents; the cost scales to about 90 s on the largest).
Measured on that corpus (a host checkout, not a container start; index built to a scratch `--out` with the hashing backend, one thread, start to `current`): 89.7 s and 91.4 s without the record, 2.3 s and 2.5 s with it (what remains is `git status` over 84k files, the file listing and loading the config).

## Building the index in the image build (corpus-toolkit#256)

The index is built where the corpus image is built, from the content that image holds, so it cannot
drift from it and nothing is built by hand, uploaded or mounted. The pieces, each public surface:

| piece | what it is |
|---|---|
| `plugins.semantic_model_revision` | the commit of `semantic_model` an index must be built with (40 lowercase hex characters; a branch or tag is refused at load because it moves; needs `semantic_model`). A build whose loaded model is at another revision, or at one it cannot name, **writes nothing**; `--check` fails an index that does not record it |
| `_meta/semantic-model.manifest.json` | every file of the model, with its sha256 and size, kept in the corpus repo and reviewed like any pin |
| `corpus-fetch-semantic-model` | fetches the model at the pinned commit into a directory and verifies every file against the manifest |
| `corpus-build-semantic-index --model-path DIR` | loads the model from that directory; the index still records the model's real id and the revision the fetch verified |
| `corpus-toolkit[semantic-build]` | numpy plus `model2vec==0.8.2` and `tokenizers<1` (model2vec 0.8.2 cannot load a model with 1.0.0), for the build stage only |
| `content_state`, `content_listing` in `meta.json` | what the build hashed, so the server need not (below) |

**Once, by a person**, to create the manifest (an explicit flag, never the default; it refuses to overwrite one):

```bash
pip install "corpus-toolkit[semantic-build]"
corpus-fetch-semantic-model --dest /tmp/model --model minishlab/potion-retrieval-32M --revision main \
  --write-manifest --include config.json --include model.safetensors --include modules.json \
  --include tokenizer.json --include tokenizer_config.json
```

It resolves `main` to its commit, downloads, checks each large file against the sha256 the hub itself
states for it, writes `_meta/semantic-model.manifest.json` and prints the commit. Put that commit in
`corpus.yml` as `semantic_model_revision` (with `semantic_backend: "model2vec"` and `semantic_model`) and commit the manifest.
`--include` keeps the manifest to what the loader reads: the repository also holds a second copy of the weights as
ONNX (129 MB) that nothing here uses.

**Every image build** then runs, from a depth-1 clone as the template says (git is a runtime dependency; the
content record below needs it):

```dockerfile
# Stage 1: the index. Only /embeddings leaves this stage.
FROM python:3.12-slim AS embeddings
RUN apt-get update && apt-get install -y --no-install-recommends git && \
    rm -rf /var/lib/apt/lists/*
WORKDIR /repo
RUN pip install --no-cache-dir "corpus-toolkit[semantic-build] @ git+https://github.com/OregonAI/corpus-toolkit@vX.Y.Z"
# The fetch needs only corpus.yml and the manifest, so it is cached until one of them changes
# (about 131 MB from huggingface.co otherwise on every content change).
COPY _meta/corpus.yml _meta/semantic-model.manifest.json _meta/
RUN corpus-fetch-semantic-model --dest /model
COPY . .
RUN corpus-build-semantic-index --config _meta/corpus.yml --model-path /model --out /embeddings

# Stage 2: the corpus image, as the template builds it, plus the index.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git && \
    rm -rf /var/lib/apt/lists/*
WORKDIR /repo
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
COPY --from=embeddings /embeddings /embeddings
ENV CORPUS_EMBEDDINGS_DIR=/embeddings CORPUS_SEMANTIC_DIR=/embeddings
RUN python3 -c "from corpus_toolkit import config as config_mod; from corpus_toolkit.mcp.framework import CorpusFramework; CorpusFramework(config_mod.load('_meta/corpus.yml')).ensure_index()"
```

The `vX.Y.Z` is the same tag as `requirements.txt`'s, and it is a second place to move it (propagate-pin does not know
this line). A corpus can instead keep a `requirements-embeddings.txt` holding the one `corpus-toolkit[semantic-build] @ git+…` line
and `pip install -r` it; either way the stage-1 install must name the tag the corpus runs.

**What must not reach the final image.** Take exactly one thing from stage 1, `/embeddings`:

* `/model`, the fetched weights (about 131 MB): never `COPY --from=embeddings /model` and never `COPY --from=embeddings /repo`. Queries are encoded by
  the shared encoder (`CORPUS_SEMANTIC_ENCODER_URL`, below), not in the corpus process.
* `model2vec` and its dependencies, which stage 1's `pip install` brought: the final image installs `requirements.txt`
  (`[mcp,semantic]`, numpy only) and never `semantic-build`. A test pins that serving imports no `model2vec`.
* Any `*.part` file or the manifest's download cache: `corpus-fetch-semantic-model` writes only into `--dest`.

**The index goes outside the repo tree** (`--out /embeddings`), for the reason the mount section above gives: an index inside
the tree that `.gitignore` does not list makes `git status` dirty, which both rebuilds the baked `fts.db` on every start and
voids the content record. The template's `.gitignore` does not list `_meta/embeddings/`.

**Queries.** A static-model index is served through the shared encoder when `CORPUS_SEMANTIC_ENCODER_URL` is set and that
encoder serves exactly the model the index records (`RemoteEmbedder` checks `/info`); the serving container then needs neither the weights nor
`model2vec`. An encoder serving another model leaves the model to load in-process, as before this release; an unreachable one does the same where `model2vec` is installed, and is an
outage the server retries (above) only in an image without it. Without the URL a `model2vec` index loads the model in the serving process, from the hub cache or, with
`CORPUS_SEMANTIC_MODEL_PATH` set to a directory, from that directory (`model2vec` and `sentence-transformers`; the id the server
reports is still the model's).

**A large index as its own image.** The same stage serves it: add `FROM scratch AS index` / `COPY --from=embeddings /embeddings /embeddings`
and `docker build --target index`. The corpus image then carries no `/embeddings`; the cluster mounts the index image read-only and
sets `CORPUS_EMBEDDINGS_DIR` (and `CORPUS_SEMANTIC_DIR`) to the mount point. The build is the same `--out`; the server judges it exactly as one in
`_meta/embeddings` (a test builds with `--out` and serves through `CORPUS_EMBEDDINGS_DIR`, same freshness, same provenance).

**How the fetch behaves** (the toolkit's fetching rules, AGENTS.md): the crawler identity, no credentials, requests paced like
every other fetch here, `Retry-After` honoured on a 429, 5xx and dropped connections retried on the backoff schedule, a cut-short
transfer resumed from a `.part` file, a corrupt file fetched again once from scratch, a 401/403 or bot challenge recorded as a
refusal and never retried or worked around. A pinned run asks for each file by commit and takes the file list from the manifest, so the hub cannot add
one; a file in `--dest` the manifest does not list is an error. robots.txt is not consulted (a named file of a model repository is
not a crawl). The only way to get unpinned bytes is `--write-manifest`, which a person runs once.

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
- the BM25 list it is fused with is no longer empty for a question: the keyword leg lists documents holding all
  the query's words first, then documents holding some of them (`terms_matched` / `terms_total` on the hit), so
  both lists are populated for most questions;
- results are fused with BM25 by **reciprocal rank**, so only the ORDER matters — scores are
  never compared across the two retrievers, because BM25 and cosine are not on one scale.

## Relationship to `### ` subsections and chunk paging

Distinct mechanisms that are easy to conflate. Chunks here are an **embedding** unit,
recomputed deterministically by the same chunker the index was built with (no offsets are
stored, so nothing can drift). `### ` subsections are an **addressing** unit in the document
text, served by `get_document(part=…)` since v1.21.0. A search hit may name a `chunk:N`
ordinal for retrieval; a human-meaningful heading comes from the subsection list.
