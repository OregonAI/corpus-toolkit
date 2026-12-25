# Changelog

Release notes for `corpus-toolkit`, the shared platform every OregonAI corpus pins.

## Unreleased

## v1.42.1 — 2026-12-24

### Fixed — one page returned for many different documents is "could not check", not a change

On 2026-12-06 the state's rules site answered 5,165 different rules of executive-regulatory-frameworks with one
identical page and HTTP 200, and `corpus-detect-changes` called every one of them changed. A source is compared only
with its own baseline, so nothing in the run could see that the page belonged to none of them. A run that reached its end
would have recorded 5,165 changes and been green, and a source with no baseline would have been seeded with that page.

- **New outcome `identical_page`**: ten or more different documents that return one page in one run were not checked.
  Never `changed`, never in `changed-sources.tsv`, never seeded and never accepted by `--record-baseline=refresh`. A
  document is counted once: sources that cite one address, and addresses that recorded one baseline, are one document.
- The run says so (a `::warning::` with the number, the page's hash and an address to open), counts them toward the 20% red
  line together with failed fetches and throttles, and gives that as the reason. `--strict` fails on one.
- `DRIFT.md` names the page under "Last run" and lists the sources under "Access failures": a second such run in a row, or
  14 days, escalates them (ADR-0013). A source an earlier run saw changed keeps that record, marked "not re-checked", unless
  the change was to that very page.
- **Two corrections to held records, for a throttle as well.** They no longer count toward "Groups whose every compared
  source changed": the run that held them compared nothing there (it would have said "438 of 438"). And a record is not held
  once the manifest's baseline has moved: the corpus has taken a new version in, so the recorded change is over.
- Ten, because today at most nine addresses are recorded with one document (19,344 sources with a recorded hash in 11
  corpora), and in the 23 other drift runs from October to December that saw a change, at most two sources moved to the same
  new page.
- The block page the same site shows today carries a support number per request. It is covered, also where a PDF should be,
  because that number is written as if it were a tag, which normalization removes.
- Not covered: a page whose visible text differs per request, a page that fewer than ten documents got, and `watch` sources.

A run without such a page and without a throttled source writes the same bytes as before.

### Changed — the corpora manifest lists `states-adult-education`

The repo existed in the org and pins the toolkit, but was missing from `corpora.yml`, so propagate-pin's preflight stopped
v1.42.0 before opening any bump PR. It is now a live, public corpus on the CI track: a propagate-pin target, and one more
canary leg in the release gate (eleven, was ten). `CORPUS_PIN_TOKEN` must have write access to it.

## v1.42.0 — 2026-12-22

### Added — the PDF and HTML format readers are shared: `pdf_to_text`, `pdf_pages`, `pdf_ligatures`, `html_reader` (part of corpus-toolkit#267)

The readers that states-career-technical-education wrote (and states-adult-education copied) now live in the toolkit
(ADR-0020): `corpus_toolkit.pdf_to_text.pdf_to_text` (`pdftotext -layout` with its refusals),
`corpus_toolkit.pdf_pages` (doubled text layers and two-panel pages repaired; running-text columns, opt-in),
`corpus_toolkit.pdf_ligatures` (the ligature glyph a font reads as one letter) and `corpus_toolkit.html_reader` (the
HTML tree reader). The PDF modules need the new extra `corpus-toolkit[pdf]` (`pypdf==7.2.0`, exactly the tested
version) and poppler-utils; a missing one is reported by name. `html_reader` needs neither.

**Their output is public surface** (ADR-0020 point 3). The contract is in the new `docs/format-readers.md`. Nothing
keyed to a corpus came along: what a corpus knows about one of its files, ligature clearances included, is an argument.
**The text and the refusals are the same as the originals'**, measured over every held snapshot of
states-career-technical-education: `pdf_to_text` over 607 distinct PDFs (860 files) gave 591 the same text and 16 the
same refusal, 0 different; the HTML reader over 782 distinct pages (881 files) gave 782 the same, 0 different.
One exception type differs on purpose: bytes poppler cannot open (an empty body, an HTML error page saved as `.pdf`)
raised only `subprocess.CalledProcessError` in the originals; the error is now a `ValueError` as well, as the contract
says, and still a `CalledProcessError`. No
existing function changes, and `content_hash`, verification and `html_to_text` call none of the new modules. See
MIGRATION.md before adopting: the clearances are no longer read from a file by default.

The toolkit's `tests.yml` now installs poppler-utils and the `pdf` extra so the readers' tests run in CI.

### Fixed — the `semantic-build` extra installs a `tokenizers` that model2vec can use

tokenizers 1.0.0 (2026-12-15) removed `Tokenizer.get_vocab`, which `model2vec==0.8.2` calls when it loads a model, so a fresh
install of `corpus-toolkit[semantic-build]` could not build an index: `corpus-build-semantic-index` ended in an
`AttributeError`, and the release gate failed at the template's own build commands. The extra now also names `tokenizers<1`.
A corpus gets this by moving its toolkit pin. Images already built are not affected.

## v1.41.0 — 2026-12-13

### Added — `coverage` also reports the stubs a corpus keeps only in its seed list (corpus-toolkit#252)

A corpus whose rule is "a stub has no document file" keeps its stubs as `stub: true` entries in its seed list, and
`coverage` counted only stub document files, so it said `stubs: 0, stub_share: 0.0` for a jurisdiction whose seed list is
a third stubbed. `stubs` and `stub_share` keep their meaning. New fields report the seed list: per jurisdiction `seed:
{entries, stubs, stub_share}` (entries that are not `watch_only`, and those among them with `stub: true`), `seed_only` (and `seed_unspecified` for entries naming no jurisdiction) for a
jurisdiction with seed entries and no document, `totals.seed_entries` / `totals.seed_stubs`, and `seed_list: {measured,
source | reason}`. A corpus with no seed manifest, a file that does not parse or a layout the toolkit does not read gets
`seed_list.measured: false` with the reason and no `seed` fields at all, never a zero. The two measures are never added
together, and no breakdown by `stub_reason` is made: it is free text. The seed files are parsed once and cached on their
size and mtime. Additive; contract v1. Measured on `states-career-technical-education` (51 seed files): `coverage` for
Oregon, Washington, Wisconsin and Minnesota reports 1/85, 3/50, 42/123 and 8/81 seed stubs, equal to a direct count of
the seed files.

### Changed — the keyword leg of `search_corpus` answers plain-language questions instead of requiring every word

`search_corpus` matched a document only if it held EVERY word of the query, so a question ("what is the fee for a permit
application to appropriate water") returned nothing and a hybrid search was effectively the semantic leg alone. The
all-words query still runs first and its hits keep their bm25 order. When they do not fill `limit`, the list is extended
with documents holding every word that is not a common English function word (a fixed list of articles, prepositions,
pronouns, auxiliaries and wh-words; `may`, `shall`, `must`, `not`, `no`, `any`, `all` stay), then with documents holding
some of those words, ranked by bm25. A hit that does not hold all of them carries `terms_matched` and `terms_total`; one
that does carries neither key. The extension runs only when the all-words hits number fewer than the `limit` the
caller asked for, also under `hybrid` (whose larger internal pool does not widen it), so a search whose all-words
result fills the limit takes the same keyword candidates as before. A query of
only stop words searches them. Stubs, filters and the quoting of query text are unchanged; `search` is the only reader of
the FTS index, so `resolve_citation`, `coverage` and the counts are untouched. Additive, contract v1; no rebuild, no
config key. See MIGRATION.md for what a corpus's tests should expect.

Measured on the two corpora with a labelled question set (top 5, question as typed), the unmodified code against this
change: the keyword leg alone went from 8/87 to 66/87 (a Minnesota/Oregon/Washington/Wisconsin career-and-technical-education
corpus) and from 12/76 to 57/76 (states-government-it); the hybrid leg went from 66/87 to 75/87 and stayed at 70/76. The
keyword leg's `_fts_rows` p50 / p95 went from 1.4 / 3.9 ms to 5.1 / 14.9 ms on the larger corpus (about 3.5x; the question
fallback reads more rows, and it is still milliseconds).

### Added — an embeddings index records what it was built from, the server says whether it matches the content, and corpus.yml names the model (corpus-toolkit#257, step 1 of #256)

`meta.json` gains `model_revision`: the Hugging Face commit the model was loaded at, when the backend can know it (the
`model2vec` and `sentence-transformers` backends read it from the local hub cache), and `null` when it cannot (the
`hashing` backend, a model loaded from a local directory that is not a `corpus-fetch-semantic-model` result, which carries its verified revision in a `corpus-model.json` marker), never a guess. `backend`, `model`, `chunk_chars` and
`chunk_overlap` were already recorded. `fingerprint` is unchanged and still covers content only: its value for unchanged
content is frozen (a test pins it to the v1.40.2 value), because every index in service carries it.

`plugins.semantic_backend` (`hashing`, `model2vec` or `sentence-transformers`; not `auto`) and `plugins.semantic_model`
in `_meta/corpus.yml` name the backend and model for the corpus. `corpus-build-semantic-index` reads them, `--backend` /
`--model` override them, and a corpus that names neither builds exactly as before (the flag's default is now "from
corpus.yml, else `auto`", which is the old behaviour when nothing is named). A bad value fails at `config.load`.
`--check` exits 1, saying which, when the content fingerprint differs, **or**, for a corpus that names a backend or a model,
when the artifact was built with another backend or model or with other chunking than this toolkit uses. A corpus that names
nothing is checked on content alone, as before; an artifact without `model_revision` is judged on what it does carry.

At start the server checks, on a background thread, whether the index matches the content it serves: `corpus_overview().
semantic.index` is `{"state": "checking"}`, then `current`, `stale` (with `content_fingerprint` and `index_fingerprint`, 12
characters each) or `unknown` (with a `reason`). `stale` is logged once as a WARNING. It never stops the index serving and no
request or startup waits for it. `GET <path>/healthz` reports the same under `semantic_index` and does not fail on `stale`
(warn or fail is an owner decision pending in #256). Unless the build recorded the content it hashed (below), the check recomputes `corpus_fingerprint` over the whole corpus: see
`docs/semantic.md` for what that costs on the largest one.

### Fixed — the recorded content state is judged against the corpus root when the corpus is in a repository subdirectory (corpus-toolkit#256)

`git status` paths are relative to the repository root; `build.content_record` read them as corpus-root paths, so in a corpus kept in a subdirectory a deleted content file was not recognised as content. It is now (the record was never trusted wrongly, because the status digest is inside `content_state`).

### Changed — the release gate runs the template's model fetch and index build (corpus-toolkit#256, third piece)

`contract_smoke.py`'s step "the template's own Dockerfile build commands" now runs the template's `corpus-fetch-semantic-model` and
`corpus-build-semantic-index` lines and the final stage's document-count check, which it could not before (it would have turned the gate red the day
corpus-template#55 merged: no `model2vec`, `/model` and `/embeddings` at the runner's root, a 300 s step limit for a 129 MB download). The workflow installs
`.[mcp,test,semantic-build]`; the gate reads the extras the template's skipped `pip install` step names and fails, naming the extra, when one is undeclared
or its package is not installed at the pinned version; every absolute directory a step passes as `--dest`, `--out` or `--model-path` is moved, in every
step, under a scratch directory beside the scratch corpus (and each move is printed); the fetch step has a 900 s limit, every other step still 300 s, and the
job 30 minutes (15 before). Nothing is skipped without being printed with its reason. The gate's only added network use is the one pinned model fetch, with the
fetch's own retry rules; it passes against the template's current `main` Dockerfile (no such steps) and the prepared one.

### Added — everything a corpus image build needs to build and trust its own embeddings index (corpus-toolkit#256, second piece after #257)

**A server that can prove its index is current no longer hashes the content at start.** `corpus_fingerprint` over the largest
corpus (83,975 documents) takes about 88 s of one thread after every start (measured again: 89.7 s and 91.4 s). The build now
records, beside the unchanged `fingerprint`, `content_state` (`repo_state`: git HEAD plus a digest of `git status`, the key the full-text
cache `ensure_index` already uses) and `content_listing` (a digest of every content file's path and size) in `meta.json`. The start-up check trusts the
recorded fingerprint only when both equal what the server sees now; otherwise it hashes exactly as before. The record is written only from a git checkout that is
**clean, or dirty only by unstaged deletions of tracked files that are not content** (what every real image is: its `.dockerignore` drops thousands of tracked
snapshot and CI files, so `git status` is never empty there), a whole-corpus (not `--limit`) build, and content that did not move during the build. A
modified, added, untracked, staged or renamed path, a deleted content file or the deleted `corpus.yml` is refused, because `git status` names a modified path, not its bytes.
`content_state` digests the status, so the same deletions at serve give the same state and any other dirty set gives another, which hashes.
So an image (copies of the one context it was built from) is judged from the record and a dev checkout whose files changed recomputes. `corpus_overview().semantic.index`
gains `determined`: `recorded` or `computed` on `current` and `stale` (the `index` block is itself unreleased since #257, so no released shape changes).
Measured on that corpus with an index built to a scratch `--out` (hashing backend), start to `current`: 89.7 s and 91.4 s before (two runs), 2.3 s and 2.5 s after (two runs).
An index without the two fields loads and is judged as before; `--check` still always hashes.
The first version of this record (a clean tree only) never applied in a real image: states-government-it's image lists 4,715 tracked deletions and
states-career-technical-education's 3,688, so `determined` was `computed` in both. Measured on the first of them, built and run as a container
(toolkit built from this branch): `current`, `determined: "recorded"`, about 1 s from container start; the same image with one word of one document changed:
`stale`, `determined: "computed"`, about 8.6 s.

**`plugins.semantic_model_revision`** in `_meta/corpus.yml`: the commit (40 lowercase hex characters; a branch or tag is refused at load; needs `semantic_model`)
the index must be built with. When named, `corpus-build-semantic-index` writes nothing if the model it loaded is at another revision or at one it cannot name, and
`--check` reports `model_revision` like the other provenance fields, failing an index that records none. A `--model` / `--backend` flag that replaces what corpus.yml
names also replaces the pin, with a note. New: `CorpusConfig.semantic_model_revision`.

**`corpus-fetch-semantic-model`** (new console script, `corpus_toolkit.semantic.fetch_model:main`): fetches a model2vec model at a named revision into a
directory and verifies every file against a checksum manifest kept in the corpus repo (`_meta/semantic-model.manifest.json`: model, commit, and each
file's sha256 and size). A pinned run asks for each file by commit, takes the file list from the manifest and fails on a file it does not list or
that does not match. `--write-manifest` (explicit, never the default, never overwrites) creates the manifest from what the hub serves, resolving a branch to its
commit and checking large files against the sha256 the hub states; `--include` limits it to the files a loader reads (the repository carries a second copy of the weights as ONNX). Standard
library for the transfer, with the toolkit's fetching rules: the crawler identity, no credentials, paced requests, `Retry-After` and the backoff schedule,
resume from a `.part` file, one refetch of a corrupt file, a 401/403 or bot challenge recorded as a refusal and never retried. It leaves `corpus-model.json` in the directory (`embedders.MODEL_MARKER`),
which the embedders read the verified revision from.

**Loading a model from a directory without losing its identity.** `corpus-build-semantic-index --model-path DIR` and `CORPUS_SEMANTIC_MODEL_PATH` (now also for the
`model2vec` backend, as it already was for `sentence-transformers`) load the weights from a directory while the index records, and the server reports, the
model's real id and revision. `make_embedder(..., path=None, serving=False)`, `Model2VecEmbedder(model, path)`, `SentenceTransformerEmbedder(model, path)`. **Fixed on the way:**
the path used to be passed as the model, so a `sentence-transformers` index served from a directory reported the path as `encoder_model`, and with
`CORPUS_SEMANTIC_ENCODER_URL` also set the remote encoder's model-id check compared the artifact's id with the path and refused it.

**A static-model index is served through the shared encoder when one is configured.** With `CORPUS_SEMANTIC_ENCODER_URL` set, a `model2vec` artifact now encodes queries at that encoder when it
serves exactly the artifact's model, so the serving image needs neither the weights nor `model2vec` (before, only `sentence-transformers` artifacts could use it and
a `model2vec` one always loaded in-process). An encoder serving another model leaves the in-process load as before; an unreachable one does the same where `model2vec` is installed, and is a retried outage only in an image without it. A build never encodes remotely for this backend.

**`corpus-toolkit[semantic-build]`**: `numpy` and `model2vec==0.8.2` (exactly the version tested), for an image's build stage. The `semantic` extra the template installs is unchanged
(`numpy`), and a test pins that serving, building and fetching never import `model2vec` at import time.

**The recipe** (`docs/semantic.md`, "Building the index in the image build") gives the Dockerfile lines for the fetch, the build and the content record, and what must not reach the final
image; a test checks every command in it against its own parser, the stage layout, and runs the two commands end to end. An index built with `--out` and served through
`CORPUS_EMBEDDINGS_DIR` is proven, by a test, to report the same freshness and provenance as one in `_meta/embeddings`.

## v1.40.2 — 2026-12-11

### Changed — the corpora manifest lists `states-career-technical-education` as public and on the CI track

The owner made the repo public on 2026-12-11. Its manifest entry is now `visibility: public`, `ci_track: true`, so
the release gate's canary clones and validates it like every other live corpus (ten canary legs, was nine).
Nothing else changes: it was already a propagate-pin target.

### Fixed — the Word and Excel readers no longer write a space before the pipe of a row whose first cell is empty (corpus-toolkit#251)

`docx_to_text` and `xlsx_to_text` joined a table row's cells with `" | "`, so a row whose first cell was
empty came out as ` | b`, with a leading space; the HTML readers in the corpora write `| b`. Both readers now
write `| b`. Measured on v1.40.1 and unchanged: an empty last cell leaves no stray space (the Excel reader drops
trailing empty cells, and the Word reader strips each line's end, so `a | b |` ends at its pipe), and an empty
middle cell keeps its place (`a |  | c` stays distinguishable from `a | c`; `|  | c` for an empty first and middle
cell). `docx_blocks` and `docx_to_text` now agree on where a row starts, so its blocks change the same way. A row whose
last cell is empty still ends with a trailing space in the blocks (`x | y | `), where `docx_to_text` strips it: that is
unchanged here.
No other reader in the toolkit writes table rows from a document (`status.py` and `sources/drift_report.py`
write the toolkit's own report tables, which have no empty first cell by construction); `corpus_toolkit/_table_row.py`
holds the one join both readers use. Across the repo's fixtures, the text of the ten Word files and three
workbooks is byte-identical except for those rows (one in `or-perkins-plan-app-h.docx`, two in the Iowa and
three in the Kentucky workbook), proved by digests measured on v1.40.1. **A corpus that takes this release
must regenerate** the documents it mirrored from Word and Excel files: see `MIGRATION.md`.

### Fixed — propagate-pin gates a private repo's bump PR over REST, and never merges an unchecked one (corpus-toolkit#245)

On v1.40.0 the legs for corpus-chat, corpus-gateway and states-career-technical-education died, and on v1.40.1 those for corpus-chat and corpus-gateway died again, on `GraphQL: Resource not
accessible by personal access token (...statusCheckRollup...)`: the step that waits for a private repo's
own checks read them with `gh pr view --json statusCheckRollup` and `gh pr checks`, and the pin token
cannot. The one private leg that "worked" on v1.40.1 (states-career-technical-education) was worse than a
failure: its bump PR merged 4 seconds after it opened and 10 seconds before its first check started,
because `gh pr merge --auto` merges at once, without requesting auto-merge, when GitHub reports the PR clean or unstable, which can be the state of a PR whose first check has not started.
The wait-and-merge logic is now `.github/scripts/merge_gated_pr.py`: auto-merge is requested through the
GraphQL mutation (where "clean status" is an error, not a merge), and otherwise the checks are read from
the REST check-runs and commit-status endpoints, green must hold on two polls, and the merge is pinned
to the head that was checked. Only the PR the run pushed is merged: its head must be the pushed commit
(`--expect-sha`) and its base the default branch. No checks, or a red or unfinished one, still leaves the PR open. A check
it cannot read now fails the leg and names what to grant: `Checks: Read` and `Commit statuses: Read` on
that repo, and the repo in the token's list. REST does not remove the need for those permissions; it makes
their absence legible. Owner action to take effect: grant them (`scripts/provision-pin-token.sh` lists them).

### Fixed — the drift workflow merges its PR through the same gate and never ahead of its checks (corpus-toolkit#249)

`detect-upstream-changes` ended with two `gh pr merge --auto --squash` calls, the call #245 found merging a
pin PR 10 seconds before its first check started: gh does not request auto-merge when GitHub reports the PR
clean or unstable, it merges. A drift PR in a repository without required checks could land with no gate
having run (no such merge has been observed). The workflow's comment that the request "is declined and the
PR waits" described what the CLI does not do. Both calls are replaced by one call to
`.toolkit/.github/scripts/merge_gated_pr.py` (the script from #245, renamed from `merge_pin_pr.py`, which
`propagate-pin` now calls under the new name; its behaviour is unchanged apart from the `expectedHeadOid` pin on its auto-merge request: `--head-wait` defaults to 0 and its messages are word for word as before), reached through the toolkit checkout
the reusable workflow already makes, for a created and an updated `chore/drift` PR alike, pinned to the
commit the run pushed. A drift PR with **no checks** is left open with a warning, as a pin PR is. A PR opened
with the built-in token (no `DRIFT_BOT_TOKEN`) is left open with the existing warning and is not waited on. The script
gained `--subject`, `--token` and `--grant-hint` (message wording only) and `--head-wait` (default 0, so the pin path
is unchanged; the drift workflow passes 30): a force-pushed, already-open PR may show its old head for a moment, and a
head that is not the pushed commit is re-read before the PR is called foreign. The auto-merge request now also carries
`expectedHeadOid`, so GitHub's own merge is pinned to the checked commit for both callers. Owner action to take effect on private corpora: the token behind `DRIFT_BOT_TOKEN` (the org secret, or a repo secret of
the same name, which a private repo on the Free plan needs) must have `Checks: Read` and `Commit statuses: Read` on that
corpus. If it cannot read them the step stays RED and says what to grant: that is the supervisor's choice following the
review (a missing permission is a permanent misconfiguration, not an inconclusive observation of upstream, so it is
not the 2026-11-18 green-plus-warning case); the owner may change it to a warning. The job's own
`permissions:` block is unchanged on purpose: adding `checks: read` would make a caller whose own permissions omit it fail to start.

## v1.40.1 — 2026-12-05

### Fixed — `record_snapshot` no longer refuses a valid `previous_content_hash` (corpus-toolkit#246)

v1.40.0 raised `ValueError` when `previous_content_hash` differed from the new bytes' `content_hash`
and equalled either the plain sha256 of the new bytes or the `source_sha256` of the `text` given.
Both values are what a genuine `content_hash` can equal. For HTML, and for a PDF whenever the
detector's extraction and the corpus's normalise to the same string, `content_hash` and `source_sha256`
hash the same text, so when the detector hash moved and the text did not (a `volatile_patterns` change,
a markup change the extraction ignores) a correct baseline raised. The plain sha256 is equally
reachable: a baseline recorded under a raw-hashed format or an extraction under 200 characters, then the
same bytes hashed over their text (a format change, a changed extractor). The commonest route is
`volatile_patterns` added for a page whose text is under 200 characters: the fallback hashes the
pattern-normalised bytes, so the same bytes hash differently once the pattern exists, and the old
baseline, the plain sha256 of those bytes, is genuine. The issue's premise, that the plain-sha256
comparison cannot coincide with a differing `content_hash`, was disproved by that case (a short page
with a pattern added; the test builds it). The check is removed; a
well-formed hash is read as the previous state and a differing one is a change. Only a value that is not
64 lowercase hex digits still raises. What is lost: a caller that passes `source_sha256` or a plain
sha256 by mistake no longer gets an error and reads every such source as changed (`fresh` True, so
`retrieved` advances); the value to pass is the manifest `sha256` or `Snapshot.content_hash`.
`MIGRATION.md` also corrects two statements in the #241 entry (body from a fresh extraction; "no worse
than before") and gives a one-off self-test for passing the right value.

## v1.40.0 — 2026-12-05

### Added — `record_snapshot(..., previous_content_hash=)`: `fresh` and the stale `.txt` judged from what the caller held before the fetch (corpus-toolkit#241)

After a changed-bytes re-fetch through `Fetcher.snapshot`, `record_snapshot(...).fresh` was False,
because the Fetcher had already written the new bytes and `record_snapshot` found them equal to the
disk. ADR-0016 makes that flag the one that may advance `retrieved`, so `retrieved` stayed put and
anything written only when `fresh` (extracted text, OCR sidecars) kept describing the old bytes. A
caller that hands bytes straight to `record_snapshot` for a corpus that keeps no raw files had the
opposite fault: no raw on disk, so `fresh` was True on every run. (Through the Fetcher, which writes
the raw file first, it was False.)

- `record_snapshot(config, source_id, raw, fmt, text=None, *, baseline=True, previous_content_hash=None)`.
  `previous_content_hash` is the `content_hash` (the manifest's `sha256`, `Snapshot.content_hash`) of the
  bytes the caller held before this fetch. Given, `fresh` follows that hash, not the bytes: it is True
  exactly when the new bytes' `content_hash` differs from it, whatever is on disk, so a change the
  detector hash ignores (markup, PDF metadata, a `volatile_patterns` token) reads False. A change rewrites
  the `.txt` from `text`, or deletes it when `text` is None (so `hash_snapshot` falls back to the new
  raw bytes); a match leaves a committed `.txt` alone and `fresh` False. `None` or `""` is today's
  behaviour, byte for byte. A value that is not 64 lowercase hex digits raises `ValueError` before any
  file is written, and so does a value that is not `content_hash` but the plain sha256 of the new bytes
  or the `source_sha256` of the `text` given (the message names which).
- `Fetcher.snapshot` still returns `(body, fresh)` and unpacks as before, and copies and pickles; the
  result also has `.previous_content_hash`, the `content_hash` of what was at `dest` before the call
  (None when nothing was there), hashed only when read.
- Unchanged: `content_hash`, `hash_snapshot`, what either covers, and the #236 deletion in
  `Fetcher.snapshot`, which still protects a caller that adopts nothing.

> **CORRECTION (corpus-toolkit#246).** The kind check was withdrawn: a genuine `content_hash` can
> equal either the plain sha256 of the new bytes or the `source_sha256` of the `text`. See the
> Unreleased entry.

A corpus that does nothing sees no difference from the previous release. See MIGRATION.

**Limit.** The manifest `sha256` is "what you held" only if nothing moved it after the last ingest.
`corpus-detect-changes` seeds an empty baseline on every run, and `--record-baseline=refresh` replaces a
recorded one; either leaves a baseline that already equals the new bytes, so a real change then reads as
unchanged. A source seeded or refreshed since its last ingest must be re-ingested once WITHOUT
`previous_content_hash` (and, where a raw file is kept, with its `.txt` deleted first so it is
rewritten) to bring text and baseline back together.

### Fixed — `Fetcher.snapshot(refetch=True)` no longer leaves the old extracted `.txt` behind (corpus-toolkit#236)

A re-fetch wrote the new raw bytes to `<id>.<fmt>` before `record_snapshot` compared them, so
`record_snapshot` saw "unchanged" and kept the committed `<id>.txt`; the document got the new
text while `source_sha256` (`hash_snapshot`, which reads the `.txt`) hashed the old one.
Reproduced with a changed second response through a real `Fetcher` and `record_snapshot`.
`Fetcher.snapshot` now deletes the sibling `<id>.txt` when it replaces an existing `dest` with
different bytes; identical bytes keep it, and with no `dest` on disk nothing is deleted.

**What this covers, and what it does not.** It covers a caller that re-fetches through
`Fetcher.snapshot` with the previous raw file still on disk. It does not cover a corpus that
keeps no raw files on disk (hash-only snapshots, or a fresh checkout): the Fetcher sees no
previous bytes, so a committed `.txt` stays. It does not cover a corpus whose own fetch hook
writes the raw file itself and never calls `Fetcher.snapshot`. Both must keep dropping
`<id>.txt` themselves when their fetch was fresh and the bytes changed.

The `fresh` flag and the two uncovered shapes are addressed by the entry below (#241).

### Added — `corpus_toolkit.xlsx_to_text`, a shared Excel (.xlsx) reader (corpus-toolkit#239)

`states-career-technical-education` carried a reviewed Excel reader (checked over 18 real
workbooks); it moves here, ahead of ADR-0020's "second corpus" rule, at the owner's request
(ADR-0020, amended 2026-12-05). The text it produces is the corpus reader's text: both readers
were run over the 18 workbooks and the output compared, identical for all 18.

- `xlsx_to_text(raw: bytes) -> str`. Each sheet in workbook order under a line naming it; each row
  that has text is one line, cells joined by ` | `; a merged cell is written once; a formula is read
  as the result the workbook cached, and a formula with none is refused; line breaks inside a cell
  become one space. Dates are written as the cell's number format shows them where that can be
  rendered exactly (Excel's built-in, locale-dependent formats 14 and 22 as en-US `m/d/yyyy` and `m/d/yyyy h:mm`, for every workbook, plain `m`/`d`/`y` formats
  such as `m\-yyyy`), otherwise as ISO; zero-padded formats (`000000`) keep their zeros; percent,
  decimals, thousands separators and `$` are applied; any other number format is written as General would.
- A hidden sheet that holds text follows the visible sheets under `Sheet (hidden in the workbook):
  <name>`; hidden rows and columns are skipped, and a closing line counts those that held text.
  `HIDDEN_SHEET_PREFIX` and `HIDDEN_SKIPPED_PREFIX` are exported; the "N rows, M columns" text after the second is
  stable public surface.
- Macro workbooks, password-protected (OLE) files, bytes that are not a workbook and a workbook with
  no text in any visible sheet raise `XlsxReaderError`, a `ValueError`.
- **New optional extra `xlsx`** (`openpyxl==3.1.5`, exactly what was tested). Importing the module
  without it raises an `ImportError` naming `corpus-toolkit[xlsx]`. The template does not depend on it;
  the tests job installs it so the tests run in CI.
- The Fetcher and `content_hash` do not call it, and `fetch.UNSUPPORTED` still names `xlsx`: a
  workbook's drift hash stays its raw bytes (ADR-0020 point 4). Only comments in `fetch.py` and
  `repo.py` that said xlsx had no extractor changed.
- Fixtures: three real workbooks in `tests/fixtures/xlsx/` (Kentucky, New Jersey, Iowa), with a README.

### Changed — `propagate-pin` merges a private repo's green bump itself (ADR-0014, amended)

Private repos on this plan get neither branch protection nor auto-merge, so `gh pr merge --auto`
was declined and the bump waited for a human (v1.39.0: corpus-chat#29, green). Now the job waits
for the PR's own checks (up to 15 minutes) and squash-merges only if every one passed. A PR with
no checks, or a red or unfinished check, is left open with a warning. The job timeout is 40 minutes.
Public corpora are unchanged: they keep requesting auto-merge against their required checks.

## v1.39.0 — 2026-12-04

### Added — the drift detector paces itself per host and treats a 429 as "could not check" (corpus-toolkit#224, ADR-0021)

oregon-counties' 2026-12-02 run had 776 Multnomah sources refused with 429 after the first 20 and
went red as a "systemic fetch failure". The detector had no interval, no 429 handling and no
`Retry-After` reading (the ingest `Fetcher` had them; the detector's transport is separate on purpose).

- **`drift_pacing:` in `_meta/corpus.yml`** (all keys optional, validated at load): `min_interval`
  (default 1 s between request starts to one host), `hosts` (per-host override, 0 = off; a domain
  also covers its subdomains, most specific wins, names compared lower-case, without a trailing dot,
  in IDNA form), `max_retries` (default 3), `host_budget` (default 300 s). **Every drift run is
  slower by this interval** wherever consecutive sources share a host.
- **The added waiting is bounded, and the run prints the bound.** All waiting on one host beyond its
  configured interval (retries, backoff and any slowdown) is charged to `host_budget`; a wait that
  would pass it is not made, and the host's remaining sources are skipped without a request as
  rate-limited. Per host the most a run adds is `(sources - 1) x interval + host_budget`. With the
  defaults, from the September checkouts: oregon-counties (3,447 sources, 32 hosts) at most 13,015 s
  (217 min), executive-regulatory-frameworks (8,105 sources, 7 hosts, 6,614 on one) at most 10,198 s
  (170 min); neither includes the publishers' response time. The `PACING:` line prints the figure
  for the sources in scope.
- **429, and 503 with `Retry-After`, are retried**: `Retry-After` in seconds or HTTP-date, else
  5/10/20/40/60 s backoff. A retry is never sooner than 5 s or the host's current interval (a
  `Retry-After: 0`, or a past date, is not a burst); a `Retry-After` over 120 s gives the host up
  for the run. A throttled source doubles its host's interval once (cap 30 s) and each clean source
  halves it back toward the configured one. A host that spends its budget, or leaves two sources in
  a row out of retries, is skipped without further requests. `Retry-After` is logged.
- **New outcome `rate_limited`**: a source the host refused (or that was skipped) is "could not
  check", never `changed`, gone or `fetch_failed`, and is not seeded or baselined. A source that was
  `changed` keeps its prior record (hashes, `first_changed_at`) and is marked "not re-checked" in
  DRIFT.md. The run says `rate-limited by <host>: N source(s)` in the log, a `::warning` and
  `last_run.red_reasons`; failures and throttles together over 20% of the run are red (named as
  rate-limiting; "systemic fetch failure" only when real failures alone pass 20%), and `--strict`
  fails on a throttle with its own reason. Its access-failure streak is held. `source-outcomes.json`
  (`totals`, per group), `drift-state.json` (`last_run.totals.rate_limited`,
  `last_run.rate_limited_hosts`, `sources[].held_rate_limited_at`) and `DRIFT.md` carry it **only on
  a run that had one**: other runs write the same bytes as before, and a v1.38.0 state file loads
  unchanged. A consumer that switches on `outcome` should expect the new value.
- Every run prints a `PACING:` line naming what it used and its worst case. `changes.fetch` called
  outside `main` is paced with the defaults and can raise `pacing.RateLimited` (a plain `Exception`,
  not an `httpx.HTTPError`).

### Added — `CORPUS_EMBEDDINGS_DIR`, so the embeddings mount hides no tracked file (corpus-toolkit#227)

Deployments mounted the embeddings artifact over `<repo>/_meta/embeddings`, which hides the files a
corpus tracks there (`projection.2d.json`). The FTS cache key includes `git status --porcelain`, so
the serving container never matched the image it was built from, and threw away the baked
`fts.db` to rebuild it on every start (about 13 minutes on executive-regulatory-frameworks, not
Ready throughout). `CORPUS_EMBEDDINGS_DIR` lets the artifact live outside the repo tree.

- **Reader**: `semantic.search.artifact_dir()` checks `CORPUS_EMBEDDINGS_DIR`, then
  `CORPUS_SEMANTIC_DIR` (unchanged, including taking a relative value as given), then
  `<root>/_meta/embeddings`. Both set and resolving to different directories: the new one wins
  and stderr names both resolved paths, once. A relative `CORPUS_EMBEDDINGS_DIR` resolves
  against the corpus root (the cwd from the config-less shims). New helper
  `semantic.search.env_embeddings_dir(root)`.
- **Builder**: unchanged. `corpus-build-semantic-index` and `--check` use `--out`, else
  `_meta/embeddings`, and read neither variable, so a build job that inherits the serving env
  does not write to the serving mount. A note on stderr says so when `CORPUS_EMBEDDINGS_DIR` is
  set and points elsewhere.
- **Rollout**: set `CORPUS_SEMANTIC_DIR` to the same absolute path as well, until no corpus can
  run an older toolkit. Older readers know only that name and would otherwise serve
  keyword-only, silently. See MIGRATION.md.
- **`selftest()`** checks the new precedence and now restores both variables instead of
  clearing `CORPUS_SEMANTIC_DIR`.
- Additive; with neither variable set nothing moves. The FTS cache key is unchanged.

### Fixed — semantic search recovers when the encoder starts after the corpus (corpus-toolkit#226)

A corpus whose first semantic load failed (the shared encoder not up yet, the artifact not
mounted yet) cached that failure for the life of the process and served keyword-only until
restarted, with nothing in the logs or in `corpus_overview` saying so. Found when a fresh
Kubernetes deployment started the corpora before the encoder.

- **Retried, when retrying can help**: a transient failure (encoder unreachable, artifact
  not mounted yet) is retried by the first query after `CORPUS_SEMANTIC_RETRY_SECONDS`
  (default 30), doubling per consecutive failure up to 300 s. A deterministic one
  (`vectors/chunks length mismatch`, a dim or model-id mismatch, a missing library) is not
  retried, so a stale artifact still costs one failed load, as before. The vectors are kept
  once they load, so a retry is one `/info` and one one-text `/encode`, both on
  `CORPUS_SEMANTIC_PROBE_TIMEOUT` (default 5 s). While one request retries, concurrent
  requests serve keyword-only instead of waiting on it. A search whose encode fails is
  served from the keyword ranking in every mode (it used to raise); three consecutive
  failed searches drop the encoder until it is re-probed. The search layer learns of the
  failure from the module's optional `last_query_failed()`, not by asking `available()`
  again.
- **Logged**: one `WARNING` per outage on the `corpus_toolkit.semantic` logger, `INFO` on
  recovery.
- **Reported**: `corpus_overview` gains `semantic: {available, reason, encoder_model}`
  (plus `retrying` and `artifact_model` while unavailable). It reports cached state and
  never loads the artifact or probes the encoder, so the overview stays cheap; before the
  first search it says `not loaded yet`. Additive; the contract stays v1, but parity
  tooling that diffs `corpus_overview` across builds sees the new key.

### Added — `GET <path>/healthz` on `corpus-mcp-serve --http` (corpus-toolkit#228)

Each corpus's healthcheck was a chain of five or six `python3 -c` processes (MCP probe, FTS
count, embeddings artifact, encoder `/info`, model/dim comparison importing numpy), copied into
every deployment. The server now answers the same rules itself at `--path` + `/healthz`
(`/oregon-audits/mcp/healthz`): 200 or 503 with a JSON body naming `fts_docs`, `fts_min_docs`,
`head`, `embeddings`, `encoder`, `semantic` and the `failures`. The floor is `MIN_DOCS` from the
environment. No deployment sets it today (each chain hard-codes its floor inline, e.g.
`n >= 200`), so switching a probe to this route means adding `MIN_DOCS` with that number; on
the file backend an unset or non-integer `MIN_DOCS` is a failure, never a default. An
unreachable encoder is still not a failure; a reachable one with a different model or dim still
is. `?deep=0` is a liveness answer that reads nothing and needs no threadpool worker. The
route is reachable through any tunnel that forwards `<prefix>/mcp...` as soon as this version
runs, so the deep check is refused (403) to requests carrying a forwarding header
(`X-Forwarded-For`, `Cf-Connecting-Ip`, ...): no sqlite or encoder work and no container
paths for callers from outside the pod network. The embeddings and encoder checks apply
to corpora declaring `plugins.semantic_search_module`, the FTS check to the file backend.
Probes move to it when a deployment switches. **Rollback coupling:** the route exists only
in images built on this version or later. Switch a deployment's probes (and add `MIN_DOCS`)
only after its toolkit pin is at or above this version everywhere it can be promoted, and
before rolling its image back below this version, revert the probes to the old chain first;
otherwise every startup/readiness probe 404s and the rollback takes the corpus offline. Rules
table in `docs/mcp-interface-contract.md` and `corpus_toolkit/mcp/health.py`.

### Fixed — `publish-index` uploads and deploys in two jobs, so the deploy stops missing its artifact

`actions/deploy-pages` lists the run's artifacts once and does not retry. As a step of the
same job as `upload-pages-artifact` it sometimes looked a fraction of a second after the upload
finished, got `Found 0 artifact(s)` and failed with "No artifacts named "github-pages" were
found for this workflow run" (actions/deploy-pages#458). states-government-it's weekly publish
failed that way on 2026-11-23 and 2026-11-30 with nothing changed on its side (#225,
states-government-it#70). The reusable workflow now has a `build` job (through the upload,
`contents: read`) and a `publish` job that `needs: build` and carries the `github-pages`
environment, the `pages` concurrency group and `pages: write` / `id-token: write`. Callers
change nothing: they already grant all three permissions. A corpus with its own inline
`pages.yml` that uploads and deploys in one job has the same weakness and needs the same split.

## v1.38.0 — 2026-11-19

### Changed — the corpora manifest lists `states-career-technical-education`

The repository joined the org on 2026-11-19, and propagate-pin's preflight fails on any org
repository missing from `corpora.yml` (ADR-0008), as v1.37.0 did. It is entered as a live
corpus that pins the toolkit and is **private** during its pilot. A private repo cannot be a
canary leg, so `ci_track` is false until it goes public, although it calls the reusable
workflows. **`CORPUS_PIN_TOKEN` must have write access to it** or the preflight fails on that
repo (`scripts/provision-pin-token.sh`). CONTEXT.md now says ten live corpora.

### Added — `corpus-detect-changes --limit N`, a run that can be bounded (corpus-toolkit#204)

A drift run re-fetched every selected source or none, so a corpus too large for one job (or one
politeness budget) had no way to spread itself over several. `--limit N` checks at most N sources
across the selected groups, **least recently checked first**.

- **`last_checked_at` in `drift-state.json`**: a new field on every source record, the ISO date of
  the last run that fetched it (compared it, or failed to). Additive; a file written before this
  field loads fine and ranks on each record's `observed_at` (the same date by construction), so the
  first limited run after a corpus moves its pin rotates by the age its state already records. Every run records it, with or without `--limit`.
- **Order**: never-checked first (no record), then the oldest `last_checked_at`, ties
  by group then source id. The same state picks the same sources. Repeated runs rotate through
  all of them only if each run's `drift-state.json` is committed (or merged) before the next run
  starts, because the rotation reads it: a run whose state is discarded leaves the next run
  choosing the same sources again. Without `--limit` every output is unchanged except for the new field.
- **Sources not checked are untouched**: no outcome, not in any total or group tally, not counted
  unchanged or failed, their `drift-state.json` record and any `access-failures.json` streak held
  exactly (neither advanced nor cleared), not pruned as retired, and an unseeded one stays
  unseeded. `source-outcomes.json`'s `totals` and `sources` describe the sources checked.
- **A limited run says so in every report it can**, only when the limit actually left sources
  unchecked (a limit that covers everything is an ordinary run): a `LIMITED RUN: checked 2 of 4
  ... oldest last-checked left unchecked: <date>` line beside the totals, a `::warning`
  annotation under Actions, a `limit` block in `source-outcomes.json` and in `drift-state.json`'s
  `last_run` (`requested`, `checked`, `enumerated`, `unchecked`, `unchecked_never_checked`,
  `oldest_unchecked_last_checked`, null when any were never checked, and `unchecked_groups`), and a
  **LIMITED RUN** line in DRIFT.md's "Last run" whose verdict no longer reads as a full green
  run. `corpus-drift-report` re-renders it from the state. The block carries counts and groups,
  not source ids.
- **Two files carry no limit signal: `changed-sources.tsv` and `access-failures.json`.** Both
  describe the CHECKED sources only, and the tsv's fixed four columns cannot hold a marker. A
  corpus that reads the tsv alone (executive-regulatory-frameworks' bulletin report does) and
  adopts `--limit` would report every unchecked source as compared and held still; it must read
  `source-outcomes.json`'s `limit` block. `sources` in that file is likewise the checked sources
  only on a limited run.
- **A group the limit cut gets no whole-group finding (ADR 0010).** Its checked sources are a
  sample, so the console line is not printed and DRIFT.md lists the group under "not assessed"
  (`limit.unchecked_groups`) instead of in the table.
- **Rotation needs `drift-state.json` committed between runs.** A job that never commits it
  (ERF's bulletin report) would pick the same N sources every time.
- **`--check-robots` ignores `--limit`** (it reports hosts, not fetches) and prints a note saying
  so. **`--record-baseline` combines with it**: seeding and `refresh` apply to the sources
  checked, and only those, exactly as `--group` already scopes them.
- `--limit` must be a positive integer; `0`, negatives and non-integers exit 2.
- **`detect-upstream-changes.yml` gains an optional `limit` input** that passes `--limit`; empty
  (the default) is today's behaviour, so no caller changes.

### Added — `corpus_toolkit.docx_to_text`, a shared Word (.docx) reader (corpus-toolkit#219)

The toolkit had no reader for Word files; `states-government-it` wrote one
(`src/ingest_docx.py` at 63fe68a) and `states-career-technical-education` copied it. It is now a
shared module beside `html_to_text` ([ADR-0020](docs/adr/0020-a-format-extractor-several-corpora-need-is-shared.md),
amending ADR-0016: a reader for a file format moves to the toolkit once a second corpus needs it),
with the same layout as the sibling's: pandoc's JSON syntax
tree rendered here, one line per paragraph, heading, list item and table row (cells joined by
` | `), a blank line between blocks, footnotes after the body.

- `docx_to_text(raw, min_words=30) -> str`, the body text of a Word file; `docx_blocks(raw) ->
  list[Block]`, the same reading with its structure kept: `Block(kind, text, level)` with `kind`
  one of `title`, `heading` (with `level`, 1 for Heading 1), `paragraph`, `list_item`,
  `table_row`, `code`, `note`. A consumer cuts on headings from the blocks. **The default text
  carries no `#` markers**: the toolkit chunks documents on `### ` headings and a marker the reader
  invented would mis-chunk them. Also `render_pandoc_ast`, `same_words`, `prepare`,
  `pandoc_version`, `PANDOC_MIN_VERSION`, and `DocxReaderError` (a `ValueError`, as the sibling
  raised).
- **Needs pandoc >= 3.11 on PATH.** An older or missing pandoc raises `DocxReaderError` naming the
  requirement; Ubuntu 24.04's 3.1.3 drops text from some Word files (the sibling's CI measured a
  cover page). The reader is not called by anything in the toolkit yet, so installing pandoc is
  only required where a corpus calls it. `.github/workflows/tests.yml` installs the checksum-pinned
  pandoc 3.11 release, and the reader's tests fail (not skip) when `CI` is set and pandoc is
  missing.
- **Default text differs from the sibling reader in three ways, all fixes from #219's list; for every
  other Word file it is the same text** (a test runs both readers, the sibling frozen in
  `tests/docx_sibling_reference.py`, over real files). Corpora that adopt the reader re-derive
  these documents; see MIGRATION.md for the files measured:
  1. A `Title`-style (also `Subtitle`, `Author`, `Date`, `Abstract`) paragraph is read where it
     stands instead of being moved into metadata and dropped. pandoc also keeps only the last of
     several Title paragraphs, so a two-line title lost its first line.
  2. Text boxes are kept: every paragraph of every text box, once, right after the paragraph that
     holds the box (pandoc dropped every box inside a group shape, where captions and photo
     credits live).
  3. A floating shape between two runs of a word no longer cuts the word in two paragraphs
     ("2024 – 202" / "8" on the Oregon plan's cover).

  The fourth defect, flattened heading levels, is fixed in `docx_blocks` and changes no text.
- The Fetcher and `content_hash` do not call it. `Fetcher` fetches and sniffs, it does not extract
  text, and `content_hash` hashes a `docx`'s raw bytes: routing that through the reader would
  re-baseline every `docx` source and make the drift run need pandoc. `fetch.UNSUPPORTED` still
  names `docx`; corpora that read Word files subtract it, as `states-government-it` does.

### Fixed — `sniff` tells xlsx and pptx from docx (corpus-toolkit#220)

`sources.fetch.sniff` returned `docx` for any ZIP carrying `word/` or `[Content_Types]` in its
first 4000 bytes, and every OOXML file has the latter, so a workbook or a deck was reported as
Word. It now reads the package's part names: `word/` is `docx`, `xl/` is `xlsx`, `ppt/` is
`pptx`; a ZIP naming none of them falls through to the declared format (a `[Content_Types]`
ZIP alone is no longer `docx`).

- `sniff` still never raises: a package whose zip directory `zipfile` refuses with something other
  than `BadZipFile` (`NotImplementedError` for an unsupported 'version needed', `UnicodeDecodeError`
  for a UTF-8-flagged name that is not UTF-8) falls back to the head scan, as a truncated one does.
  `docx_to_text` likewise raises `DocxReaderError`, not `NotImplementedError`, for such a file.
- `fetch.UNSUPPORTED` gains `pptx`. Corpora that refuse `UNSUPPORTED` formats at ingest
  (states-government-it, states-career-technical-education, oregon-counties) now refuse a
  deck with their existing "not a format this corpus can read" error instead of handing it to
  an extractor. Those two state corpora allow `docx` and refuse `xlsx`; a workbook that used
  to be sniffed `docx` is now refused as `xlsx`.
- `repo.ZIP_MEMBER_FORMATS` (and so the drift detector's URL vocabulary) gains `pptx`: a
  `.pptx` url or zip member hashes its raw bytes like `.xlsx`/`.docx`, instead of being run
  through the HTML extractor. A source whose url ends `.pptx` and declares no `format:` may
  see its baseline re-hash once.

## v1.37.1 — 2026-11-11

### Fixed — the corpora manifest matches the org again, so `propagate-pin` can run

`propagate-pin`'s preflight failed after v1.37.0 because two repositories existed in the org
and were missing from `corpora.yml` (ADR-0008): `SessionGateway` and `hearing-transcripts`.
Both are added as consumer-tier entries that neither call the reusable workflows nor pin the
toolkit. `states-government-it` (renamed from `states-it-governance`, public since
2026-11-11) is added as the ninth live corpus: a canary target and a pin target.
`CORPUS_PIN_TOKEN` must have write access to it or the preflight fails on that repo.

## v1.37.0 — 2026-11-11

### Changed — the default User-Agent is the conventional crawler form (ADR-0019)

**Every corpus's outgoing User-Agent changes on the next release**, for the ingest Fetcher
and the drift detector. A host that allow-listed or block-listed the old exact string will
behave differently, and publishers' logs will show a new agent.

- Fetcher default: `Mozilla/5.0 (compatible; OregonAI-CivicCorpus/<version>; +https://github.com/OregonAI/<repo>)`
  (was `OregonAI-CivicCorpus/<version> (+https://github.com/OregonAI/<repo>; public-records archival)`).
  Measured 2026-11-11: colorado.gov's shared firewall answers the old form 403 and this one
  200. It names the project, version and repository and is not a browser string (no
  `Chrome/`, `Safari/`, `AppleWebKit`, `Gecko`, platform tokens, no browser headers). A
  caller-supplied `user_agent=` is unchanged.
- Drift detector header: `Mozilla/5.0 (compatible; corpus-toolkit-change-detector/<version>; +https://github.com/OregonAI/corpus-toolkit)`
  (was `corpus-toolkit-change-detector`).
- robots.txt is matched on the product token, never the header: new `robots.product_token()`
  (`OregonAI-CivicCorpus` / `corpus-toolkit-change-detector`; any other string, including a caller's own crawler-form agent, unchanged).
  Directive matching for the detector is exactly as before; a host that refused the old
  header on robots.txt itself may now return a real verdict instead of "no robots.txt".
- `remote.USER_AGENT` (sibling-index fetch) is unchanged.
- Corpora whose tests assert the old prefix (`ua.startswith("OregonAI-CivicCorpus/")`) must
  match `OregonAI-CivicCorpus/` anywhere in the string, or the full crawler form. Known case:
  `states-it-governance` `tests/test_ingest_california_statute.py` (pinned at v1.36.4); update
  it in that repo's pin-bump PR.

### Added — opt-in curl transport for challenged hosts, and a public ranged get (ADR-0018, awaiting owner confirmation)

`www.cdt.ca.gov` answers the ingest Fetcher (httpx, HTTP/2) 403 with `cf-mitigated: challenge`
and system curl 8.5, sending the identical User-Agent, 200 (measured 2026-11-11): the host
scores the Python client's connection, not our identity.

- **`Fetcher(curl_on_challenge=True)`.** Off by default; nothing changes for a corpus that does
  not pass it. A `Challenge` from the Python client is repeated through the system `curl` with
  the same honest User-Agent (remembered per host). Interval, 429 backoff, `Refused` /
  `Challenge` classification (a host that challenges curl too is still `Challenge`), robots,
  TLS chain supplements (`tls.ca_bundle`: system roots plus the host's supplement),
  binary bodies, final URL and status all hold. `timeout` keeps httpx's meaning, per step:
  curl gets `--connect-timeout` and `--speed-limit 1 --speed-time <timeout>` (abort when no data
  arrives for `timeout` seconds), so a long PDF that keeps arriving is not cut at `timeout`;
  a one-hour total cap stops only a host that trickles forever. Each curl request has its own
  scratch files, so a Fetcher shared across threads cannot return one URL's body for another. No browser User-Agent or headers,
  no impersonation library, no cookies, no challenge solving; `-q` keeps `~/.curlrc` out.
  Missing `curl` raises `CurlUnavailable` at construction. Feature-detect from an older
  toolkit with `"curl_on_challenge" in inspect.signature(Fetcher.__init__).parameters`.
- **`Fetcher.get_range(url, start, end=None)`** and **`Fetcher.get_response(url, byte_range)`**.
  A byte range (negative `start` = last N bytes) and the full `httpx.Response` (for
  `Content-Range`), with the same guarantees, so a corpus need not use `client()` for a ranged
  read. `Fetched` is unchanged.

### Added — stub documents and a `coverage` tool (corpus-toolkit#213)

Some instruments are known to exist but are not public, or their official source refuses a
fetch. A **stub** records that: `content_mode: stub`, frontmatter, the disclaimer and a
one-line `stub_reason`, with no text and no snapshot. Before this there was no way to
represent one (a `policy` with no snapshot failed the schema and the provenance gate).

- **Schema.** `stub` is a new `content_mode`; it requires `stub_reason` and forbids
  `source_sha256`, `snapshot_id` and `snapshot_policy`. For a stub only, `retrieved`,
  `authority_level` and the external_reference `summary` rule are not applied. Every rule
  for a non-stub document is unchanged.
- **Provenance gate** (`corpus-verify-provenance`). A stub needs no snapshot, and is refused
  if it holds text: a `## Full text` section, a `[VERBATIM]` block, or a body over 1000
  characters. The exemption is keyed on `content_mode: stub` alone.
- **Never a passage.** Excluded from keyword search, semantic candidates, `compare` and the
  semantic build. `get_document` answers for it with `stub: true`, `stub_reason` and a
  `note`; `resolve_citation` resolves it with `stub: true` and a note. `corpus_overview`
  counts it under `content_mode.stub`. `health()` no longer treats a bodiless stub as an
  empty-index fault. No index schema change; no rebuild.
- **`coverage(jurisdiction?)`**, a new optional tool (registered when the backend implements
  `coverage()`; name reserved): documents and stubs, with `stub_share`, per jurisdiction and
  per tag, an explicit `in_corpus: false` zero for a jurisdiction not held, and documents with
  no jurisdiction under `unspecified`. The release-gate smoke now requires and round-trips it.

Backward compatible: no existing tool, parameter, response or validation result changes for a
corpus with no stub; the eight live corpora gain two optional tools, `compare` (#212) and
`coverage`, on every file-backed server, whether or not they hold a second jurisdiction.
Before upgrading, grep each corpus's `tools_module` for tool names `compare` and `coverage`:
both are reserved, so a module that registers either now refuses to start.
`docs/mcp-interface-contract.md` documents the change (contract stays v1), as do
`docs/provenance-schema-v1.md`, `docs/verification-loop.md` and CONTEXT.md ("Stub").

**The representation is the owner's call.** A stub as a document with `content_mode: stub`
(rather than a new `status`, or a seed-list-only record read by `coverage`) was decided
provisionally during an unattended build; ADR-0017 records the reasoning and is marked
awaiting the owner's confirmation. Also added the missing ADR-0016 row to the ADR index.

### Added — `compare` tool: one query per jurisdiction, results grouped (corpus-toolkit#212)

For a corpus whose documents carry different jurisdictions (states-it-governance), a merged
`search_corpus` ranking lets a jurisdiction with more text crowd out one with less, and the
caller cannot tell "no hits" from "outranked". `compare(query, jurisdictions, doc_type?,
issuing_body?, tags?, limit_per_jurisdiction?, mode?)` runs the search separately per
jurisdiction (it is `search_corpus` with the #211 `jurisdiction` filter, once each) and
returns `groups`, one per jurisdiction in request order, each with its top `hits`. A
jurisdiction with no match is an explicit empty group, and `in_corpus` (`true` / `false` /
`null` for could-not-check) separates "held but nothing matched" from "no document carries
this jurisdiction", so an empty group is never the only word.

It is an OPTIONAL tool, not a core one, on the pattern of `documents_by_agency`: registered
when the backend's `search` names `jurisdiction`, on any archetype; the name `compare` is
added to the reserved set (a corpus `tools_module` that registers its own `compare` now
refuses to start, as for the other reserved names). The framework method refuses, with
`error`, an empty jurisdiction list or a backend that cannot filter by jurisdiction.

Backward compatible: no existing tool, parameter, response or ranking changes, and no index
rebuild. `docs/mcp-interface-contract.md` documents the tool and the reserved name; the
contract stays v1. The release-gate smoke (`.github/scripts/contract_smoke.py`) now requires
and round-trips `compare` on the file-backed template corpus.

### Added — `search_corpus` filters on `jurisdiction` and `tags` (corpus-toolkit#211)

`search_corpus` filtered on `doc_type` and `issuing_body` only; `tags` were searchable text,
not a filter, and there was no jurisdiction filter. Two optional parameters are added:
`jurisdiction` (exact match on a document's own jurisdiction, else the corpus's declared
one, the same value `corpus_overview` counts) and `tags` (a list; the document must carry
every tag, each matched as a whole tag, so `air` does not match `air-quality`). They are
applied to the keyword SQL and to each semantic candidate before fusion, so they hold in
`hybrid`, `keyword` and `semantic` mode and when the semantic artifact is absent. When a
filter is set the semantic ranker is asked for every document in the index (never fewer than
200, instead of 40), because a selective filter applied after the ranker's cut would
otherwise leave an empty answer: a fixed pool does not prevent that, since more than 200
documents of one jurisdiction can outrank the only one of another. The semantic module scores
every chunk regardless, so the larger cut costs only the sort. A filtered search
with no matches returns one `no_hits` record carrying `filters`, as the `issuing_body` filter
does.

A custom retrieval backend whose `search` does not name `jurisdiction`/`tags` is never handed
them (`**kwargs` does not count); a filtered search against it returns one `no_hits` record
with `filters_unsupported` rather than an unfiltered answer read as a filtered one.

Backward compatible: with neither parameter the call, the hit shape and the ranking are
unchanged. The FTS index gains a `doc_tags` table under the same `SCHEMA_VERSION` 5 that
#210 already moved (unreleased), so no further rebuild. `docs/mcp-interface-contract.md`
documents the parameters; the contract stays v1.

### Added — `corpus_overview` reports the jurisdictions the documents carry (corpus-toolkit#210)

`corpus.yml` declares one `jurisdiction`, but a document may carry its own in frontmatter
(a corpus such as states-it-governance holds several states' instruments) and nothing read
it. `corpus_overview` now adds `jurisdictions`: `{jurisdiction: document count}`, largest
first, each document counted under its own `jurisdiction` or, absent that, the corpus's
declared one. Documents with neither are counted in `jurisdiction_unspecified` (present only
when non-zero) rather than filed under an invented name. The existing `jurisdiction` field is
unchanged, and so is every other field.

Backward compatible: single-jurisdiction corpora gain one additive field
(`{"<declared>": N}`) and nothing else. The FTS index `SCHEMA_VERSION` moves 4 to 5 for the
new `jurisdiction` column, so each deployed index rebuilds once on first start (the same cost
as the 3 to 4 bump); no indexed value changes. `docs/mcp-interface-contract.md` documents the
new field; the contract stays v1. The server description still names the declared value only.

### Added — a `LICENSE` file: MIT

The repository is public and had no license file, so nobody outside it had
permission to use, copy or adapt the code, whatever the intent. The corpus repositories
already license their tooling MIT (the second half of their split `LICENSE`); this adds the
same text here, with the same copyright line. There is no CC0 half because the toolkit holds
no corpus content. `pyproject.toml` is unchanged: setuptools picks up `LICENSE` on its own,
and no build metadata moves.

### Added — `scripts/bench_serving_overhead.py`, a local benchmark for the serving path's per-call overhead

corpus-toolkit#207's acceptance criteria asked for a local benchmark proving the
before/after per-call cost of the three fixes below, on a fixture corpus, warm, called
sequentially — not just the call-count tests. Measured on this worktree (N=200, small
fixture: 50 documents, 3000 graph edges, a 500-document sibling index) against the same
fixture on `origin/main`:

| hot path | before | after (back-to-back) |
|---|---:|---:|
| `ensure_index()` (`repo_state` x2 git) | 2.13 ms/call | 0.11 ms/call |
| `resolve_citation()` (sibling index) | 4.23 ms/call | 0.88 ms/call |
| `corpus_overview()` (graph edge count) | 2.53 ms/call | 1.03 ms/call |

The "after" column is the best case: all N calls land inside one `ensure_index()` TTL
window, so only the first pays the `git` cost. That is not the production traffic shape —
sequential agent/MCP tool calls are usually spaced further apart than the 2s default —
so the benchmark also runs a spaced case (a sleep longer than the TTL between calls) for
`ensure_index()`: every one of those calls pays the ~114 ms `git` cost again, same as
`origin/main`. The 2s window is now also tunable per deployment via
`CORPUS_TOOLKIT_REPO_STATE_TTL_SECONDS` (see the `repo_state()` entry below), so an
operator whose checkout only changes on deploy can widen it well past what a benchmark's
back-to-back burst would ever need.

Production numbers (ERF's 75k-file corpus and ~7 MiB sibling index) get re-measured by an
operator after release, per the issue's own acceptance criteria.

### Fixed — `corpus_overview` no longer re-sums the whole graph's edge count on every call

Nothing breaks: `graph_edges` is byte-for-byte the same value, computed once instead of
summed on every call. corpus-toolkit#207. `corpus_overview` (`corpus_toolkit/mcp/
framework.py`) read `sum(len(v) for d in self.graph()[1].values() for v in d.values())`
on every call — O(E) over the whole graph — even though the graph dict it walked was
already memoized by `self.graph()`. The edge count is now computed once, in `graph()`
itself, next to the dict it describes, and cached in `_graph_edge_count` alongside
`_graph_cache`: whatever invalidates one invalidates both, so they can never disagree.

### Fixed — a sibling corpus's index is no longer re-parsed on every cross-corpus resolution

Nothing breaks: `load_sibling_index`'s resolution order, TTL/refetch and stale-cache
fallback are all unchanged; only a re-read of the SAME unchanged file is skipped.
corpus-toolkit#207. `_resolve_in_sibling` (`corpus_toolkit/mcp/framework.py`) calls
`load_sibling_index` (`corpus_toolkit/remote.py`) on every call with no in-process memo,
so a warm server re-reads and `json.loads`s the cached index file on every single
resolution — ERF's sibling index is ~7 MiB. `_read_json` now memoizes the parsed payload
keyed on the file's path, with the mtime/size stat tuple stored alongside it: an unchanged
file is served from memory, and a rewritten one (a refetch landing, or a sibling rebuilding
its own local index) replaces that same slot on the very next call, not after some
staleness window. One entry per path — an earlier draft keyed the memo on the full
(path, mtime, size) tuple, which left every superseded payload alive for the life of the
process (an unbounded leak on a long-lived server refetching on a TTL); fixed before
release.

### Fixed — `ensure_index()` no longer shells out to `git` twice on every tool call

Nothing breaks: `repo_state()`'s return value and meaning are unchanged, and a commit or
an uncommitted working-tree edit still invalidates the FTS cache — just within a short
window (default 2s) instead of instantly. Production measurements on
corpus-toolkit#207 (filed against executive-regulatory-frameworks#76) found a keyword-only
search — no vector arm, no ANN — missing a 1s p95 budget on every mode. `repo_state()`
(`corpus_toolkit/repo.py`) runs `git rev-parse HEAD` and `git status --porcelain` on every
`ensure_index()` call (`corpus_toolkit/mcp/backends.py`), i.e. on every file-backed tool
call a warm server serves — about 114ms measured on a 75k-file corpus, paid again on each
request for information that changes on a commit cadence, not a per-request one.
`repo_state()` now memoizes its result per corpus root for `DEFAULT_REPO_STATE_TTL_SECONDS`
(2.0s; pass `ttl_seconds=0` to force a live recompute), so a burst of calls inside the
window costs one pair of subprocess spawns instead of one pair each.

This TTL only removes the `git` cost for calls landing within the window of each other;
sequential production calls spaced further apart than that still pay it every time, same
as before this change — the benchmark's spaced `ensure_index()` case above shows exactly
that. The window is a hard-coded constant no longer: set the
`CORPUS_TOOLKIT_REPO_STATE_TTL_SECONDS` env var (read fresh on every call, not frozen at
import time) to tune it per deployment — a production checkout that only changes on
deploy can set this far above 2s without a code change. An unparseable or negative value
falls back to the 2.0s default.

## v1.36.4 — 2026-09-28

### Fixed — `publish-index` no longer requires `toolkit-ref`, so a caller on `@v1` can start

Nothing breaks: a caller that still passes `toolkit-ref` gets exactly what it asked for.
ADR-0014 made `toolkit-ref` optional in every reusable workflow, defaulting to the
workflow's own commit (`github.job_workflow_sha`), and corpora dropped the input when they
moved to `@v1`. `publish-index.yml` was missed: it kept `required: true` with no default,
so GitHub rejected the call before any job existed. corpus-template's `publish-index` has
been a `startup_failure` on every run since 2026-09-03, and so is the copy in any corpus
instantiated from the template since then. It now takes the same optional input and falls
back to its own commit, like the other reusable workflows. `tests/test_reusable_workflows.py`
held this shape for a hand-written list of four workflows that did not name
`publish-index`; it now discovers every reusable workflow that declares the input, and
fails on the old file.

## v1.36.3 — 2026-09-13

### Fixed — `resolve_citation`'s no-hits note now says when the sibling's index it consulted is stale

Nothing breaks: `note` grows extra prose only when a matched sibling's cached index is
stale AND nothing resolved; an ordinary fresh no-hits note is byte-for-byte unchanged, and
no key is added, removed or renamed. `resolve_citation` (`corpus_toolkit/mcp/framework.py`)
appended a staleness qualifier to `note` in exactly one branch — the one where something
already resolved. The no-hits branch — most citations into a sparse sibling, and now the
DOMINANT path once `executive-regulatory-frameworks#400` registers a `federal-usc` scheme
(65 of 66 U.S.C. sections resolve to no hits there) — never looked at
`sibling_status["stale"]` at all, so a day-old cached copy of a sibling's index (served
because the sibling's GitHub Pages briefly 502s, per `remote.py`'s own "prefers a STALE
cache over nothing" contract) read exactly like a fresh, honest miss: `sibling_index_stale:
true` was still set on the response, but `note` — the field an LLM caller actually reads —
said nothing about it. "Could not refresh" read as "checked and absent". `note` now says
the sibling's index is STALE and that a no-hits answer from it is not confirmed absence,
whenever `sibling_status["stale"]` is true; a fresh, successfully-loaded index answering
honestly stays unqualified. Two smaller variants flagged alongside this in
corpus-toolkit#201 were investigated and NOT reproduced: `remote.py`'s `_valid()` already
rejects any `documents` value that is not a `dict` (a renamed key, a JSON array) at load
time, on every path `load_sibling_index` returns through, so neither a false confident
absence nor an uncaught `AttributeError` can reach `resolve_citation` today — pinned by a
new test using the exact array shape the issue described (corpus-toolkit#201).

This file exists because `docs/reference-architecture.md` mandates a CHANGELOG in the repo
anatomy every corpus must follow, and `repo.py` hardcodes `CHANGELOG.md` into
`NON_CONTENT_NAMES` on the assumption it exists — while the toolkit itself had none
(corpus-toolkit#41). The de-facto changelog was `git log`, which is good prose but not
something a downstream can read when deciding whether to move a pin across 27 tags.

**Entries before v1.19.0 are back-filled from tag messages and merge commits.** They are
accurate about what shipped and deliberately terse; `MIGRATION.md` carries the upgrade
notes and the reasoning, and remains the file to read before moving a pin.

The audience is a corpus deciding whether a bump is safe, so each entry leads with whether
it can break you.

## v1.36.2 — 2026-09-10

### Fixed — `content_hash()` can now hash a zip-wrapped source

Nothing to do unless a source's `url` ends `.zip` or declares `format: zip` — measured via
`gh api search/code -f q='".zip" org:OregonAI extension:yml'` (and again for
`extension:yaml`, 0 hits): federal-reference's manifest is the only one across the org's
repos with a `.zip` hit, today. `_format_for` had no zip branch, so such a source was hashed
as html/binary over the ARCHIVE bytes, not its content. OLRC's per-title USLM release points
(e.g.
`.../xml_usc20@119-103.zip`, first used today by federal-reference's ADR-0006 work) are the
first zip-wrapped source on the platform — and the corpus's own ingestion caches the
DECOMPRESSED member, so a baseline seeded from that hash could never be reproduced by a later
`corpus-detect-changes` run against the same URL, reporting `changed` forever.
`content_hash(raw, "zip")` now unzips (exactly one member — every known zip source on the
platform has one) and hashes the decompressed bytes as whatever format the member's own
filename implies, matching what a corpus that caches the unzipped content computes on its
own ingestion. A zip holding zero or more than one member is refused rather than guessed at,
surfacing as `corpus-detect-changes`'s own `archive_unreadable` outcome — a fact about the
archive's contents, kept out of `failed`/`access-failures.json` because the bytes did
arrive. Bytes that are not a zip at all (an error or login page served at a `.zip` url) fall
back to `format: html` instead of raising, the same inference every other unrecognised
extension already gets. Every existing format hashes byte-for-byte as before
(corpus-toolkit#199).

## v1.36.1 — 2026-09-05

### Fixed — a declared volatile pattern now applies to the under-200-character byte fallback too

`content_hash` strips `volatile_patterns` before extracting text, but when the extracted text
was under 200 characters it fell back to hashing the ORIGINAL bytes, so a page that never took
the text path -- a records viewer shell with a few words of chrome and a per-request ASP.NET
`__VIEWSTATE` -- could not be made stable by any pattern. oregon-audits reported 191 of 244
sources changed on every run for exactly this reason (oregon-audits#47). The fallback now
hashes the pattern-stripped bytes. A corpus that declares no patterns hashes exactly what it
did before.

## v1.36.0 — 2026-09-04

### Added — the ingest primitives every corpus was writing itself (ADR-0016)

Nothing breaks: four new modules, no existing name changes. Nine corpora had written nine
fetchers (one that handled 429s and bot challenges, eight that did not), nine frontmatter
assemblers that learned from CI what they had forgotten, and two of nine that moved the drift
baseline at ingest while seven left the next run to report every fresh document as changed.

- `corpus_toolkit.sources.fetch.Fetcher` — oregon-counties' proven fetcher, lifted: HTTP/2,
  one honest User-Agent (`OregonAI-CivicCorpus/<version> (+repo; public-records archival)`),
  per-host `min_interval`, 429 backoff honouring `Retry-After`, `Refused` / `Challenge`
  raised instead of error bodies, TLS chain supplements (ADR-0012), robots.txt reported and
  enforced only with `enforce_robots=True`. `sniff()` reads the format from magic bytes.
- `corpus_toolkit.sources.snapshots.record_snapshot` — raw + `.txt` under `snapshot_dir`,
  `hash_snapshot` for `source_sha256`, `content_hash` for the drift baseline, a `fresh` flag;
  `retrieved_date()` advances only on a real fetch.
- `corpus_toolkit.sources.manifest.record_baseline` — the one writer of a source's manifest
  `sha256`, extracted from the drift detector (same line-level editor, same two verifiers);
  ingest now moves the baseline through it. The detector imports it back unchanged.
- `corpus_toolkit.documents.write_document` — frontmatter in the schema's key order, corpus
  defaults, `last_verified`/`verified_by` written empty, validated against the schema and the
  corpus's doc_types before anything touches disk; every finding at once as `DocumentError`.

The drift detector keeps its own transport (its hour-long sweep has no per-host interval).
Adoption is on touch: the template's example ingester, oregon-counties and
oregon-collective-bargaining first; other scripts when next edited (MIGRATION.md).

## v1.35.0 — 2026-09-04

### Added — the client seam has its public name, `corpus_toolkit.mcp.sdk` (ADR-0006, implemented)

ADR-0006 decided on 2026-08-12 that the module every client imports — `Server`,
`call_tool`, `open_client_streams`, `result_is_error`, the both-majors compat layer — should
stop being a private name, and nothing moved. `corpus_toolkit/mcp/_sdk.py` is now
`corpus_toolkit/mcp/sdk.py`; `_sdk` remains importable and is the same module object (a
`sys.modules` alias, not a re-export list), so every existing `from corpus_toolkit.mcp import
_sdk` keeps working unchanged and patching one name patches the other. Nothing breaks. New
code should import `corpus_toolkit.mcp.sdk`; corpus-gateway and corpus-chat switch in their
next bump.

### Added — `corpus_toolkit.crosswalk`: the `basis: exact` name rule, once

`norm_variants` / `names_agree` — the normalisation that decides whether an agency crosswalk
entry may claim `basis: exact` — existed as a verbatim 45-line block in oregon-kpm,
oregon-audits and oregon-budget, kept identical by convention and a comment asking for a
parity gate that was never wired (oregon-budget#44). It is now one module; the function
bodies are the copies' bodies byte for byte, so importing it changes no answer and the
three copies can be deleted.

### Added — `template-gates.yml`: the gates every template-shaped corpus owes, as one reusable job

corpus-template's `generated` job (graph `--check`, STATUS.md `--check`) and its llms.txt
stub guard were forked by hand into each corpus's ci.yml, and by 2026-09 STATUS.md `--check`
was missing from two of seven and the llms.txt guard survived in one. The three gates are
now one reusable workflow a corpus calls as a single job on `@v1`. Inputs `graph-check` and
`status-check` let a corpus that genuinely does not owe a gate say so visibly; corpus-
specific checks stay in the corpus's own job. Adoption is opt-in per corpus and adds one
required check, `template-gates / gates`.

## v1.34.3 — 2026-09-04

### Fixed — after one merged drift PR, the next run created none

The step asked `gh pr view chore/drift` whether a PR existed; that resolves the most recent
PR for the branch name whether or not it is open, so the run after a merged `chore/drift`
"updated" a closed PR and opened nothing — state on the branch, green step above it
(oregon-audits, the first run under a real `DRIFT_BOT_TOKEN`). The lookup is now
`gh pr list --head chore/drift --state open`.

### Changed — advancing `v1` prefers the org-wide `DRIFT_BOT_TOKEN`

v1.34.2's gate was green on every leg and `advance-major-tag` still failed: `CORPUS_PIN_TOKEN`
is scoped to the twelve repos propagate-pin writes to, not to corpus-toolkit, so it cannot
move a tag here. One org secret, `DRIFT_BOT_TOKEN` (contents, pull-requests and workflows
write on every OregonAI repo), now serves both the drift workflow's PR and the gate's tag
push. Until it exists, a release that touches a reusable workflow is proven by the gate and
its `v1` is moved by hand — which is how v1.34.2 reached `v1`.

## v1.34.2 — 2026-09-03

### Fixed — advancing `v1` uses the PAT, because a release that changes a reusable workflow cannot be pushed by the built-in token

v1.34.1 passed every gate and `v1` did not move: `refusing to allow a GitHub App to create
or update workflow .github/workflows/detect-upstream-changes.yml without workflows
permission`. The advance job now pushes from a checkout authenticated with
`CORPUS_PIN_TOKEN`, which already carries that scope for propagate-pin. v1.34.1 remains a
valid tag; nothing pins it, and this release supersedes it.

### Fixed — the drift commit step no longer dies on a gitignored per-run artifact

oregon-collective-bargaining's `.gitignore` covers `source-outcomes.json`; `git add` refused
it with a hint and the step, under `set -e`, exited before committing anything — the whole
first drift run's state lost. `DRIFT.md`, `drift-state.json` and `access-failures.json` are
now added with `-f` (a corpus that ignores the rolling state has switched the feature off,
and v1.32.0's notes already said so); `source-outcomes.json` and `STATUS.md` respect an
ignore rule and say so in the log.

## v1.34.1 — 2026-09-03

### Fixed — the drift PR needs a bot token, and a PR that could not be opened is now a red step (ADR 0015 follow-up)

**Action required if you call `detect-upstream-changes.yml`: add `secrets: inherit` to the
calling job, and define one org secret, `DRIFT_BOT_TOKEN`, with contents and pull-requests
write on the corpora.** Measured on the first v1.34.0 runs: with the built-in token
`gh pr create` fails — "GitHub Actions is not permitted to create or approve pull requests"
— and even where that setting is on, a PR the built-in token opens triggers no workflow
runs, so required checks never report and auto-merge never fires. Four corpora ran green
with their whole first drift state stranded on `chore/drift`; the same path is why no
`chore/status-md` PR ever existed after v1.30.0. The step now fails, naming the remedy,
instead of warning; the checkout, push and PR use `DRIFT_BOT_TOKEN` when present.

## v1.34.0 — 2026-09-03

### Changed — a drift run files no issues: DRIFT.md, drift-state.json, auto-seeding, a self-merging PR (ADR 0015)

**Can break you only if you pass `--open-issues` yourself** — the flag is gone and argparse
exits 2. The reusable workflow never passes it now. Measured 2026-09-02: 90 of the org's
172 open issues were the tickets this used to file; none was read. The claims of ADR 0010
(a group changed together) and ADR 0013 (our fetches have been failing) stand, as sections
of one rolling report per corpus.

- New `corpus_toolkit/sources/drift_report.py` and `corpus-drift-report`: `DRIFT.md`
  rendered from `drift-state.json` — every source whose upstream differs from its baseline
  and since when, whole-group changes, access-failure streaks with the ADR 0013 threshold
  marked **escalated**, what the run seeded or accepted, a per-group tally, and the run's
  verdict. Held/pruned by the rules `access-failures.json` already follows. Not
  `--check`-gated: it records observations.
- `corpus-detect-changes`: seeds unseeded sources on the run that fetches them
  (`--record-baseline` bare is a synonym for the default; `refresh` still accepts drift);
  `RunVerdict` is the one source of a red exit (systemic, nothing checked, refused rewrite,
  watch failures, `--strict`); `capped`/`inert`/`unchecked_baseline` are gone; deleted
  `_file_once`, `_open_issue`, `_open_group_finding`, `_open_access_failure_issue`, the two
  label helpers, `MAX_ISSUES_PER_RUN`, `_tickets_in_spend_order`. 550 fewer lines.
  `--github-output` gains `seeded=`.
- `detect-upstream-changes.yml`: `groups:` input; commits everything the run wrote on
  `chore/drift` and requests auto-merge; `issues: write` dropped.
- Release gate: `contract_smoke.py` gains a drift leg — two locally served sources, seed,
  change one, detect exactly that one, re-render the report from state, `--check`.

## v1.33.0 — 2026-09-03

### Changed — the CI track floats on `@v1`, `toolkit-ref` is optional, and propagate-pin moves only requirements.txt (ADR-0014)

**Action recommended, once, per corpus: point every `uses: OregonAI/corpus-toolkit/...@vX.Y.Z`
at `@v1`, delete the `toolkit-ref:` lines, and make your own `generated:` job `pip install
-r requirements.txt` instead of checking the toolkit out a second time.** Until you do,
nothing breaks: `toolkit-ref` still works when given, and a corpus still on exact tags is
simply reported as *held* by the release gate's new canary. Once you do, you never open a
pin-bump PR for a workflow file again — 154 of the 616 PRs merged across the org in the
seven weeks to 2026-09-02 were exactly that.

- The four reusable workflows: `toolkit-ref` is `required: false`; the toolkit checkout
  falls back to `github.job_workflow_sha`, the workflow's own commit, so the workflow file
  and the code it runs cannot drift.
- `release-gate.yml`: new `plan` and `canary` jobs clone every live public corpus (from the
  manifest) and run full frontmatter, full provenance and the relationship check on the
  candidate; new `advance-major-tag` job moves `v1` to a release only after every gate
  including the canary is green. Held corpora are reported, not blocking. The trigger is
  now exact release tags only, so the moving `v1` cannot re-trigger the gate and be deleted
  by `version-matches-tag`.
- `propagate-pin.yml`: runs on `workflow_run` after a green release-gate, not on the tag;
  matrix generated from the manifest and the manifest checked against the org; bumps
  `requirements*.txt` only; requests `gh pr merge --auto`; goes red for a bump PR still
  open from an earlier release rather than opening a second. Gated on the repository
  variable `PROPAGATE_PINS == 'true'` (a manual dispatch ignores the variable). Its token
  no longer needs `workflows: write`.
- `bump_pins.py`: scans requirements files only. Workflow-file pins are the CI track and
  are deliberately never rewritten — an exact `uses:` tag is a corpus holding itself back.

### Added — the corpora manifest, `corpus_toolkit/schemas/corpora.yml`, and `corpus-manifest` (ADR-0008)

The one machine-readable list of the org's repos: tier, visibility, status, whether the
repo is on the CI track, whether it pins the toolkit. `corpus-manifest --canary-matrix`,
`--pin-matrix`, `--names`, `--json`, and `--ci-track-state <checkout>` (floating / held /
mixed / none, read from a corpus's own workflow files). Ships in the package. Validated on
load — a private repo cannot be on the CI track, a retired repo is neither canaried nor
bumped — and checked against the org by propagate-pin's preflight.

## v1.32.0 — 2026-09-02

### Added — `access-failures.json` and `Access failure:` escalation issues for a source whose FETCH has been failing across runs, not its content (corpus-toolkit#166)

**Action recommended, not required, and only if you call the reusable
`detect-upstream-changes.yml` workflow: take the new revision, or this feature does
nothing for you.** `FETCH FAILED` already prints on every run; nothing accumulated it
across runs, so a source failing its thirtieth run in a row read exactly like one failing
its first (executive-regulatory-frameworks#140: 45 sources, 22 days, zero detection, all
comfortably under the 20% systemic guard). A source now escalates — one `Access failure:`
issue, labeled `access-failure` and never `source-change`, opened once — on **2
consecutive failed runs, or 14 elapsed days since the first of those failures, whichever
comes first**. The ticket states only the two counts it measured, never a claim about
what happened upstream: this tool cannot tell a block from a 404 from a document that
moved, and does not guess.

State lives in `access-failures.json` at the corpus root, written unconditionally beside
`source-outcomes.json` (corpus-toolkit#160) on every run that reaches the fetch loop.
**It must be committed back between runs or the feature is inert** — written into the
runner's own working tree and discarded with it, every run reloads empty state, and
neither arm can ever fire. The reusable workflow's STATUS.md step now carries it along
into the same PR; a corpus with its own CI must add the equivalent commit step itself, the
same adoption work `STATUS.md` already required.

**New way to exit 1**: a run whose issue budget (`MAX_ISSUES_PER_RUN`, still 25) is spent
on access-failure escalations before drift is capped exactly the way a drift-only run
already was (corpus-toolkit#67, #69) — escalations share the budget and are spent last,
so a corpus's drift reporting is never worse off for this existing, but a corpus already
carrying access failures past the cap will now see runs go red for that reason alone.
Escalations do not clear themselves the way drift tickets eventually do; an already-open
escalation still spends a budget slot every run until it is fixed or the source is
retired, so a corpus over the cap on adoption should expect to stay capped until it works
the backlog down, not just on the run that first crosses it.

## v1.31.1 — 2026-08-28

### Fixed — the link check works again for a corpus that declared no chain supplement (corpus-toolkit#173)

**A v1.31.0 regression. If you pinned v1.31.0 and your CI runs `check-links`, it is red;
this is the fix.** v1.31.0 added the optional `chain-supplements:` input and, with it, an
unconditional `SSL_CERT_FILE` handed to lychee — pointing at a bundle that only got built
when the input was set. **An env var set to the empty string is still set**, so every corpus
that had not opted in received `SSL_CERT_FILE=''` and lychee refused to build an HTTP client
at all:

```
[WARN] Error loading CA root certificate: failed to read PEM from file:
       No such file or directory (os error 2) at ''
Error: Failed to create request client
  2: unexpected error: No CA certificates were loaded from the system
```

Seven corpora went red on the v1.31.0 pin PR, none of which had asked for the feature. An
opt-in input must be inert for a corpus that does not set it, and this one was not.

The bundle is now built on every run: a byte-copy of the runner's own CA file, with
supplements appended only when `chain-supplements: true`. Same certificates, one code path.
No corpus needs to change anything except the pin.

## v1.31.0 — 2026-08-28

### Added — `source-outcomes.json`, a companion drift artifact naming what happened to every in-scope source (corpus-toolkit#160)

**No action required, and `changed-sources.tsv` is unaffected — same name, same four
columns, same rows, same order, byte-identical for the same inputs, now pinned by test.**
The tsv lists only what changed. A source that was fetched and held still, one whose
fetch failed, and one outside this run's `--group` scope are all equally absent from it —
so a run in which EVERY fetch failed writes the same empty file a run with no drift does.
Both stdout, and every corpus repo that reads the tsv, told those two runs apart by
inference or not at all.

`source-outcomes.json`, written beside the tsv at the corpus root on every run that
reaches the fetch loop — including a wholly-failed one, which is the run it matters most
for — records one outcome per in-scope source: `changed`, `unchanged`, `no_baseline`
(fetched, but the manifest recorded no `sha256:` to compare against — ADR 0010's "an
uncompared source is not a changed source" now applies to this artifact exactly as it
already applies to tickets and group findings), `fetch_failed`, `unreadable_json`, or
`watch_path_missing`. Six strings, not five and not seven: collapsing any two of the
first three recreates the bug this file exists to fix one level in. Alongside the
per-source list, it carries the run-level facts that previously existed only on stdout —
which groups were in scope, the per-group breakdown, the totals, and `mode` — which names
a `--record-baseline` run, since that one writes the artifact BEFORE it seeds and so reports
every source `no_baseline` at the moment it is about to stop being true.

**`groups` is the artifact's own tally**, counted off the same per-source records as
`totals`. It is deliberately NOT the log's numbers: the log's `drift by group
(changed/checked)` counts an unseeded source as *changed*, and shipping that dict verbatim
put two readings of the word `changed` in one file — 2 by one path and 4 by the other on a
run with two unseeded sources. The printed pair stays recoverable exactly, as
`(changed + no_baseline, checked)`, and a test asserts it so the two cannot drift apart.

JSON, not a fifth tsv column: run-level facts have nowhere to live in a column, and a
column only works if the tsv starts listing every source, at which point its name means
the opposite of its contents. The reasoning is recorded in full on corpus-toolkit#160's
triage comment.

Documented in `corpus_toolkit/sources/changes.py`'s module docstring, where the existing
artifact already was, including the new file's stability guarantee: the top-level shape
and the six outcome strings are the contract, additive fields are not breaking, and a
breaking change bumps `schema_version`.

### Added — `documents_by_agency` reports `attribution.can_answer` and narrows `total` to `null` for a corpus that attributes nothing (corpus-toolkit#158, ADR-0011)

**This can break a consumer that does arithmetic on `total`.** `total` is now `null`, not a
number, for a corpus that attributes nothing — a narrowing of a field the MCP interface
contract describes as "the number of matches". Read `attribution.can_answer` first.
`can_answer` itself is additive and stays contract v1. A corpus that attributes no document to any issuing body — measured on the
platform: oregon-budget, oregon-legislature, federal-reference — answered a clean,
confident `total: 0` for every slug that exists, indistinguishable from a corpus that
attributes normally and genuinely holds nothing for that one agency. `can_answer: true |
false | "unknown"` names the difference, computed from the corpus's own coverage counts
(`documents_with_no_issuing_body >= documents_in_corpus`), never from `basis` prose. `total`
is withheld (`null`) only when `can_answer` is `false`; a corpus that attributes some
documents and holds none for one slug still answers `can_answer: true, total: 0` — that
finding is unchanged. The registration gate is unchanged: every corpus keeps advertising
the tool.

### Added — `suspended` names a temporary loss of force in the document `status` enum (corpus-toolkit#159)

**Additive — no committed document changes its value.** The five original `status` values mix
two axes: which version of the text this is (current, superseded, proposed, draft), and
force, where only `repealed` spoke — a *permanent* loss of it. Oregon suspends
administrative rules with an end date the rule's own text prints, and a corpus holding one
had to pick `repealed` (claims a permanence the text disproves), `current` (claims force
the publisher just withdrew), or `superseded` (claims a replacement that does not exist) —
three wrong answers.

`suspended` means in force until recently, out of force now, expected to return. It travels
wherever `status` already did without any structural change: the published index's row
already carries `status` as an opaque string in its 4th element, and a sibling's not-current
rendering already surfaces anything but `current` by name — both confirmed by test, not
changed. Modelling force as its own field, separate from the version axis, was considered
and deliberately not done here; the enum already mixes the two axes and this does not make
that worse.

### Added — a corpus may supply an intermediate a server fails to serve (ADR 0012, executive-regulatory-frameworks#140)

**Opt-in, and does nothing until a corpus declares one.** Some government hosts send their
leaf certificate without the intermediate that links it to a root. Browsers paper over it;
strict clients do not, and a source that cannot be fetched is a source that is never
compared — while the run still reports `success`. ERF sat at 45 unmonitored DHS/OHA sources
for three weeks that way, at 3.3% of the run and so under the 20% systemic guard.

Drop the missing intermediate at `_meta/tls-chain/<host>.pem` and `corpus-detect-changes`
mounts it for **that host only**. Verification is not relaxed anywhere: measured, a supplement
is not a trust anchor, because OpenSSL still requires the path to terminate at a self-signed
certificate the system already trusts.

```
python, system store only                        CERTIFICATE_VERIFY_FAILED
python, system store + the intermediate          HTTP 200, chain verified
python, that intermediate ALONE, no root         REFUSED
```

Five refusals keep it narrow: a **private key** in a supplement fails the run outright (a
corpus adopting this punches a hole in a `*.pem` gitignore rule that exists to keep tunnel
credentials out, so this is the other half of that hole), a **self-signed** certificate is rejected (that
would be a new trust anchor), the **filename is the host** and is mounted on `https://<host>`
alone, a certificate within **30 days of expiry** is rejected before it can fail a fetch, and
every run **prints which supplements it loaded**. `tls.supplement_still_needed()` re-checks
the host without its supplement so the exception can be retired when the server is fixed —
and answers `None`, never "fixed", when the request failed for any other reason.

The `check-links` reusable workflow gains **`chain-supplements: true`**, which appends those
same PEMs to the runner's CA bundle and points lychee at it. Whether lychee honours
`SSL_CERT_FILE` is **not assumed** — it depends on its TLS backend — so a corpus turning this
on should drop its `exclude-urls` entry in the same PR and let the run answer.

## v1.30.0 — 2026-08-25

### Fixed — the change detector speaks HTTP/2, so hosts that refuse HTTP/1.1 can be watched (corpus-toolkit#162)

**This can turn a red corpus green, and adds a dependency.** `corpus-detect-changes` fetched
with `urllib`, which speaks only HTTP/1.1, and a growing number of government hosts refuse
HTTP/1.1 outright. With the **same** User-Agent:

```
curl --http2    -> 200
curl --http1.1  -> 403
python urllib   -> 403
```

54 sources in `oregon-counties` could never be seeded because of it — `lake.county.codes`
(all 14), `www.codepublishing.com`, and six other county groups — while **that repo's own
ingest reached the same hosts fine**. The mirror held the documents and could not watch them
for change.

`httpx[http2]` is now a **runtime dependency** rather than an extra: a detector that cannot
fetch is not optional. It is bounded (`>=0.27,<1.0`) for the reason the existing extras
already record. httpx negotiates via ALPN, so a host that only speaks HTTP/1.1 is
unaffected — this **adds** a protocol rather than requiring one.

**Nothing here widens the header set or spoofs a browser.** The User-Agent is unchanged and
still identifies us; only the protocol version moves. `oregon-counties/src/fetch.py` records
what the wrong diagnosis cost — a county was marked `unavailable` for four tranches on the
belief that our *identity* was refused, and a headless browser was reached for before anyone
checked the protocol.

### Fixed — a scheduled run fails for findings, not for a protected branch (corpus-toolkit#161)

**This unblocks every corpus whose default branch requires a PR review.** The drift workflow
regenerated `STATUS.md` and pushed it straight to the default branch. Where that branch is
protected the push is declined —

```
remote: error: GH006: Protected branch update failed for refs/heads/main
 ! [remote rejected] main -> main (protected branch hook declined)
```

— and the whole run went red, burying the drift report the job exists to deliver.
`oregon-budget` and `oregon-legislature` had been red for this every week since 2026-08-10;
`federal-reference` and `corpus-template` since 08-03.

Ignoring the rejection would be worse: `STATUS.md` would silently stop updating. It now
opens a **PR**, on a stable branch, so a run that finds nothing new updates the existing PR
rather than filing another. **The job needs `pull-requests: write`** — a corpus that pins
this and restricts workflow permissions must grant it, or the step reports that it could not
open the PR and names the branch carrying the change.

### Fixed — a transient network error is no longer reported as a broken link (corpus-toolkit#161)

`check-links` ran lychee with no retries, so one reset connection over tens of thousands of
links turned the weekly check red — on a host that answers 200 when asked again.
`max-retries` (3) and `retry-wait-time` (2s) are new inputs **with defaults**, so no consumer
has to change to get the fix, and either can be turned down for a corpus that wants the old
strictness.

## v1.29.0 — 2026-08-22

### Fixed — an unseeded source no longer files a `Source changed:` ticket, and the run says which ones it could not check (corpus-toolkit#145)

**This changes what a drift run files and can turn a green run red.** A source with
`sha256: ""` compares unequal to everything, so it reported CHANGED on every run and filed
`Source changed: <id>` with an **empty previous hash** — a drift report about a comparison
that never happened. It also entered the issue budget: in an ERF-shaped reconstruction a
152-source unseeded group sat ahead of `oar` in the smallest-group-first spend order and
competed for slots with genuine drift, so a corpus mid-seeding could push real findings out
of a capped run. ADR 0010's rule — *an uncompared source is not a changed source* — was
enforced for the group drift finding and not for the individual tickets; that asymmetry was
the defect. The wholly-unseeded run was already refused by the `inert` guard, but that guard
is all-or-nothing: one seeded source anywhere switched it off for the whole corpus.

An unseeded source now files **no** ticket and spends **no** slot. It is still counted, still
marked `[N unseeded]` in the per-group breakdown, and still written to `changed-sources.tsv`
with an empty `old` column.

**Removing the ticket without adding a voice would have been the same rule broken the other
way** — could-not-check reported as nothing-to-report — so a partly-seeded run now:

- **names the unseeded ids** on stderr, not only a count, beside `--record-baseline`;
- emits a CI annotation, because the previous version of this notice sat unread in a
  3,900-line log (corpus-toolkit#67);
- **exits non-zero**, like a missing watched path and for the same reason: the bytes
  arrived, the comparison did not happen, and it will not happen on any future run until
  somebody seeds it. Deliberately not narrowed to "unseeded was the only finding" — gating
  the signal on whether some *other* source drifted would make it appear and disappear for
  unrelated reasons. `--record-baseline` runs are exempt; that run is the remedy.
- sets `changed=false` in `--github-output` when nothing with a baseline drifted, so an
  unseeded source cannot fire downstream work.

**If your corpus is mid-seeding, its drift workflow will now fail until the baselines are
recorded** — `corpus-detect-changes --config _meta/corpus.yml --record-baseline`, review the
manifest diff, commit. That is the corpus-toolkit#68 remedy, and the failure is the tool
saying the check has not been running rather than reporting that it has.

The wholly-unseeded refusal, its annotation and its wording are unchanged. `inert` stays a
separate concept: it diagnoses the **run** ("this detected seeding, not drift") where the new
filter states a fact about one **source**. The group drift finding is untouched, and this
does not address the duplicate tickets a bulk-drifting group still files (ADR 0010 is
explicit that it does not).

Two private helpers of `corpus_toolkit.sources.changes` changed shape — `_issue_order` is
now `_tickets_in_spend_order` and no longer takes the per-group tally, and
`_drifting_groups_in_spend_order` lost the same parameter. Both are underscore-private to
that CLI module and nothing outside it calls them, but AGENTS.md treats anything a corpus
repo can reach as public surface, so it is named here rather than left silent.

### Internal — the suite now asserts WHERE `corpus_toolkit` was imported from (corpus-toolkit#152)

**Nothing here changes anything a corpus can observe**: test-only, no runtime behaviour, no
schema, no MCP contract, no version.

`#146` settled that the *metadata* answering `importlib.metadata` belongs to this checkout.
Nothing asserted that the *code* does, and `import` and `importlib.metadata` search
`sys.path` independently — so a site-packages copy shadowing this checkout produced a
`USER_AGENT` built somewhere else while metadata and `pyproject.toml` agreed perfectly, and
every assertion in the file stayed green. Measured before the guard existed: a tree holding
these tests with the package resolved from a different checkout reported `9 passed, 2
skipped`.

`test_the_distribution_is_the_one_in_this_checkout` had become a duplicate of the first
assertion in `test_user_agent_names_the_version_this_source_declares` — two tests, one fact,
identical failure messages — because the identity question it was named for now happens
before the comparison. It is renamed to `test_the_code_under_test_is_the_one_in_this_checkout`
and given the assertion its name always promised.

**Deliberately not behind `in_tree_distribution`'s skip.** Import provenance does not depend
on install metadata, and gating it there would make it inert in exactly the environment where
a shadowing import is most likely — a worktree, where that guard skips. A worktree imports
its own source, so the ungated check passes there; that was measured in both a worktree and
the main checkout before it was written.

### Internal — `test_user_agent.py` no longer fails in a git worktree (corpus-toolkit#146)

**Nothing here changes anything a corpus can observe**, and no bump is involved: test-only,
no runtime behaviour, no schema, no MCP contract, no version.

Recorded because the failure mode wastes an agent's afternoon and then survives into a PR
description. Two of these tests failed in **every fresh `git worktree`** and passed in the
main checkout. `importlib.metadata` resolves against `sys.path`, and `*.egg-info/` is
gitignored, so a worktree has no metadata of its own and resolution falls through to a stale
user-site install — leaving the assertion comparing this tree's code against an unrelated
install's metadata. Both tests already skipped when *nothing* answered; the condition asked
**"is corpus-toolkit installed?"** where the question is **"is the installed distribution
THIS tree's?"**. The skip reason now names the resolved path of the metadata that answered
and the tree it came from.

**A stale install of this checkout still fails**, which is what these tests are for; CI
installs editable from the checkout root, so nothing is skipped there.

### Fixed — an unreadable curated profiles file now reaches CI and the operator, not only the caller (corpus-toolkit#150)

**This can break a corpus's CI, and only one that is already broken.** A corpus that
declares `plugins.issuing_body_profiles` and points it at a file the toolkit cannot read
now **fails `corpus-validate-frontmatter`**. A corpus that declares no overlay, or declares
one that reads, is unaffected — and nothing about this is checked at load, so the server
still starts either way.

corpus-toolkit#143 (below) made an unreadable overlay *reportable*, and gave the report one
reader: `issuing_body_profile`'s per-call `curated_warning`. The registry beside it has
three — a validator error, a startup line on stderr, and the per-call notes. So a malformed
overlay merged through a green CI, deployed, and served every issuing body with a silently
empty curated block until somebody read one tool response closely.

The fault now reaches the same three surfaces the registry's does:

* `corpus-validate-frontmatter` — an **error**, so CI refuses it. Declaring the key is
  optional; a file you declared and cannot read is a config defect, which is exactly the
  rule `plugins.issuing_body_registry` has followed since corpus-toolkit#129.
* `corpus-mcp-serve` — **one stderr warning at startup**, said to the operator because the
  per-call note only ever reaches the agent. A warning and not a refusal: the overlay is
  the optional half of one tool's answer, so the corpus loses its curated notes and keeps
  every other question.
* `issuing_body_profile`'s `curated_warning` — unchanged.

All three read `CorpusConfig.issuing_body_profiles_fault`, which already declared the
sentence; the callers choose severity and nothing else. **If this turns your CI red**, open
the file the finding names — it names the overlay and `plugins.issuing_body_profiles`,
never the registry's file or key — or drop the key if the overlay is gone.

### Fixed — a curated `issuing_body_profiles` file that cannot be read no longer raises out of `issuing_body_profile` (corpus-toolkit#143)

**This can only turn a failed tool call into an answer.** `issuing_body_profile` reads two
files. The issuing-body registry goes through `read_issuing_body_registry`
(corpus-toolkit#136, above), so a registry a corpus cannot read comes back as one reported
condition. The **curated profiles file two lines later was parsed inline** and raised
whatever the file raised: `ParserError` from a mistyped line, `PermissionError` or
`UnicodeDecodeError` from `read_text()`, and `AttributeError` from `.get("profiles", {})`
on a document that parses to a list or a string. The `is_file()` in front of it guarded
only *absence* — the one failure mode that never raised.

The curated block is by construction the **optional** half of this tool's answer: a corpus
declaring no profiles file serves `curated: {}` quite happily. So the whole registry
identity, holdings and attribution answer was being lost to a file whose absence would have
cost nothing, and an agent got a failed tool call instead of a finding.

**It is now read once, through the config, the same four ways the registry is** — gone,
unopenable, unparseable, or shaped like something other than a profiles file
(`corpus_toolkit.config.read_issuing_body_profiles` / `ProfilesRead`, and
`CorpusConfig.issuing_body_profiles_read`). The "could not be read: `<type>`: `<detail>`"
wording is now shared by both readers rather than spelled twice.

**The answer states the limit and serves what the registry knows.** The response is the
normal success response — `curated: {}`, and the registry entry, `in_repo` and
`attribution` all served, because they come from files that read fine — plus a new
**`curated_warning`** naming `plugins.issuing_body_profiles`, the file and the reason, and
saying that `curated` is empty because the overlay could not be read and **not** because
this corpus curates nothing for that body. Reporting "could not check" as "is not there" is
the collapse this platform files bugs about, and an unreadable overlay must never degrade
into "that body is not registered".

**The fault sentence is declared once, in `config.py`, as
`CorpusConfig.issuing_body_profiles_fault`, and is not the registry's.** Different key,
different file, different fix; an operator sent to the registry by it would find nothing
wrong there.

**One behaviour change worth naming: a declared profiles file that is not there is now a
fault rather than a silence.** It used to fall through `is_file()` and serve `curated: {}`,
which reported a path nobody created as a fact about the body. This matches what the
registry reader has always done with a declared file that is gone. A corpus that declares
**no** `plugins.issuing_body_profiles` key is unaffected and carries no warning — that is a
choice, not a fault. Of the eight live corpora only `executive-regulatory-frameworks`
declares the key, and its file is present and reads.

`curated_warning` is additive and absent for every corpus whose overlay reads, so this
stays contract v1.

### Fixed — an address literal is not a name, so `http://127.0.0.1:8000` passed the front-door gate (corpus-toolkit#138)

**This can turn a corpus red that was green.** `corpus-validate-frontmatter` refused a
`corpus.authoritative_source` under a name RFC 2606 reserves, and an address literal is not
a name — so `http://localhost:8000/` failed and `http://127.0.0.1:8000/` and
`http://[::1]/official` passed. Two spellings of the same dead pointer, treated
differently, and the address spelling is the worse one: it *resolves*, on the agent's own
machine, to whatever is listening there.

**Every IP address literal is now refused, loopback or not**, under its own rule and its own
message. `0.0.0.0` and `::` are the wildcard a server binds to rather than an address a
client connects to; `192.168.*`, `10.*`, `172.16-31.*`, `169.254.*` and `fc00::/7` resolve
on the *reader's* network, which is worse than dead because they can answer, wrongly, and
differently for every reader; and a routable literal like `8.8.8.8` names no publisher,
matches no TLS certificate name, and stops being this corpus's front door the day the host
is renumbered. `127.1` and `127.000.000.001` are refused as well — every resolver in the
path reads them as 127.0.0.1, and `ipaddress.ip_address` parses neither (strict dotted
quads, and no leading zeros since CVE-2021-29921), so the check consults `socket.inet_aton`
after it.

**corpus-template still validates at exit 0**, and its exemption is not widened: while
`corpus.id` is unfilled *and* the repo holds no documents, a **missing** front door and the
**placeholder the template ships** are warnings. Those are the two states an unedited
template is legitimately in. An address literal is not one of them — the template does not
ship one — so it is an error there too.

**The RFC 2606 rule is untouched, and the two stay two.** `localhost` still fails as a
reserved *name*, not as a loopback address: the citations answer different questions and a
message that blurs them is wrong about the value it is quoted at. `corpus_overview` picked
the new rule up with no change of its own — that is what moving the predicate in #140 first
bought. No live corpus is affected; all nine declare a public https host.

### Fixed — `corpus_overview` names a front door that cannot answer (corpus-toolkit#140)

**Nothing to change; one new sentence may appear in one tool's response.** `corpus_overview`
attached its `config_warning` on exactly one condition — `corpus.authoritative_source`
missing. A corpus serving `https://REPLACE-ME.invalid/where-the-official-text-lives`, the
value `corpus-template` ships, is truthy, so no warning fired and every object-shaped
response carried that URL as if it were an answer while the one tool an agent is told to
call first said nothing was wrong. An omission had a voice; the same defect with a URL in
front of it had silence.

`corpus_overview` now warns whenever there is **anything** wrong with the declared front
door, not when it is missing. The declared value **still ships** in the envelope: `null` is
the documented "this corpus declares none", and emitting it here would collapse a corpus
configured wrongly into an unconfigured one and delete the one fact an operator needs —
which placeholder is in the file.

**Still not a repo gate at runtime** (corpus-toolkit#141). `config.load()` keeps
`authoritative_source: str | None` and a server still starts on any value, because a pin
bump must not take down a corpus that was legal when it deployed. What changed is that the
runtime may now *say* something. A warning is not a refusal.

The rule itself moved: `validate/frontmatter._reserved_name` and the wording of every
finding about this field are now `config.front_door_fault`, which the validator and the MCP
framework both read. This is the `issuing_body_registry_fault` arrangement
(corpus-toolkit#136) applied to the field next door — the two readers of one field can no
longer answer differently, which is the whole of #140. Zero live corpora are affected; all
nine declare a real https front door.

### Added — a drift run may file one group drift finding (corpus-toolkit#132, ADR 0010)

**On a capped run this costs you tickets: one slot per finding.** `MAX_ISSUES_PER_RUN` is
still 25 and a capped run still exits 1, but a run may now also file **one** issue per group
in which **every compared source changed**, titled `Group drifted: <group>` — and each of
those comes out of the same 25. A run that files two findings reports two fewer changed
sources, taken off the tail of the largest group. Under the cap nothing changes: every
source that drifted still gets its own `Source changed:` ticket, and no finding ever
suppresses one.

It reports **correlation, not cause**: that those sources changed *together*, and nothing
about why. The tool observes bytes. Of the three whole-group events on record one was a
footer version bump, one was a set of URLs that stopped serving, and one — oregon-counties'
3,447 of 3,447 (corpus-toolkit#68) — was no change at all, an inert run whose baselines were
all empty. So the finding **accompanies** the individual tickets and never suppresses them:
a genuinely independent change inside a bulk-drifting group keeps its own ticket.

What it buys, reconstructed against the shape of ERF run 31022774644 — `oar` 484/484, a DEQ
group 52/52, five genuine changes across three agency groups, 813 sources in scope, no
unseeded baselines:

```
               previous release      this release
oar 484/484     0 tickets            1 finding, 0 tickets
deq  52/52     20 tickets            1 finding, 18 tickets
wrd, dhs, odot  5 genuine tickets    5 genuine tickets
                                     ── 25 issues either way; exit 1 either way
```

**It does not fix the duplicate tickets.** `deq` still describes one broken-URL fault
eighteen times, and it paid two of its twenty for the two findings. What changes is that
`oar` — 89% of the drift, one template-level cause, and no ticket at all under the cap —
stops being silent.

Run separately, an `oregon-counties`-shaped manifest (every baseline empty, so every source
reads as changed) files **no** finding at all: nothing was compared, so there is no drift to
report.

The trigger is an observation, not a judgement:

* **100% of the sources that were COMPARED**, and more than one of them. ">80%" was
  rejected: the sources that did not change are evidence against the pattern, and one
  source cannot corroborate itself.
* **An uncompared source is not a changed source.** Unseeded baselines and failed fetches
  are excluded from both sides of the rule, so a group that "changed" because nothing was
  ever compared to it — the oregon-counties shape — files **nothing**.

A finding **consumes a slot from `MAX_ISSUES_PER_RUN`** because a cap some issues are exempt
from is not a cap: a corpus with 27 bulk-drifting groups would otherwise file 27 issues past
a limit of 25. Findings are filed **before** the individual tickets — corpus-toolkit#69
spends the ticket budget smallest-drifting-group-first and so reaches the largest group last,
where a finding queued behind the tickets would never file — and the remaining budget then
spends smallest-first exactly as #69 decided. Among themselves the findings go largest group
first; the ADR does not settle that order, and it is only observable when the findings alone
exhaust the budget, in which case no per-source ticket files at all. Both counts are printed
on stdout, and any finding the budget did not reach is **named** on stderr.

The title carries **no counts**: `_open_issue` prevents re-filing by searching for its own
title, and `Group drifted: oar (484 of 484)` would file a second issue for the same
unresolved condition the day the count read 480. The counts, a sample of the ids and the
run link are in the body.

### Changed — `--check-relationships` now checks the corpus configuration too (corpus-toolkit#139)

**This can turn a `check-links` run red, and that is the point.**
`corpus-validate-frontmatter --check-relationships` returned before `_check_config` was
ever reached, so the path `check-links.yml` runs gated **no** corpus-level fact: not the
front door, not whether the issuing-body registry can be read, not registry rows with no
slug, not a declared `plugins.issuing_body_name_fields` no entry carries, not
`plugins.extra_schema_checks`. It ran the relationship graph and the joins and reported
`OK`.

**Nothing turns red today**, because `validate-frontmatter.yml` runs the full command on
every PR for every corpus, so these findings already ran somewhere. That is a property of
one workflow file rather than of this tool: the moment a corpus's CI is trimmed to the
link check, or someone reaches for this flag as the cheap local validate, a green run had
checked nothing about the corpus's configuration — and since #141 a missing front door is
a hard error, so what was skipped is now load-bearing.

**The choice, recorded at the flag** (`main()` in `validate/frontmatter.py`): the flag
narrows **which documents** are checked, not **whether the corpus is configured**. None of
the config findings is per-document and none gets cheaper by looking at fewer files, and
the join gate went the same way for the same reason (#3 — "leaving it out of that path
would mean the gate exists in a command no corpus's CI actually invokes"). The alternative
considered and rejected was printing "no config was checked": honest, and it leaves a
trimmed CI with no gate at all.

**The summary line changed** on this path, and says what it checked: `OK: relationship
graph consistent across N content file(s), and corpus configuration checked.` A `--changed`
run with no changed content files checks the config too — a corpus-level fact does not
depend on which files a PR touched, and the full command already checked it on that same
no-op run.

**Unchanged: the full command.** Same checks, same order, same output. Both entry points
now call one `_check_corpus_config`, so they cannot drift apart again.


### Fixed — a registry this corpus cannot read is an answer, not a traceback (corpus-toolkit#136)

**No corpus needs to do anything, and one class of tool crash stops happening.**
`CorpusConfig.issuing_body_slugs` answered `None` — the documented "could not check" that
`documents_by_agency`'s `slug_in_registry: null` and `search_corpus`'s
`registry_checked: false` both rest on — only when the declared registry path was **not a
file**. A registry that WAS a file and did not parse raised `yaml.ParserError` out of
whatever asked, including a live MCP tool call. One mistyped YAML line therefore took out
every body-shaped tool on a server, and the index build with them, instead of degrading
them.

**Missing, unopenable, unparseable and wrongly shaped are now one condition** — *this
corpus declares a registry it cannot read* — reported the way the missing file already
was, with the reason carried alongside so every caller can name the file and say what went
wrong. `search_corpus`'s `issuing_body_filter.note`, `documents_by_agency`'s
`attribution.note` and `issuing_body_profile`'s `error` all say it; the last of those used
to raise. A registry **row** with no `slug` no longer raises `KeyError` out of
`issuing_body_profile` either — it is skipped, and the bodies that have a slug are served.

**Three findings stay three findings.** "Could not read the registry", "the registry is
empty" and "that body is not in the registry" have different causes and different fixes,
and the first is never served as either of the others (CONTEXT.md; response convention 5).

**The operator is told once, at startup.** A per-call note reaches the agent, not the
person who can fix the file, so a server whose declared registry cannot be read prints a
WARNING on stderr naming the file and the reason. It still starts: a broken registry costs
one class of question, and refusing to start would cost every other one too.

**A row that is not an entry at all is now counted.** A bare string or a number under
`entries:` was filtered out before anything counted it, so the registry read clean, the
validator reported nothing, and every document naming that body was reported as
unregistered — a check that passed without checking. It is now reported alongside a row
that carries no `slug`: both are rows nothing can be attributed to, and both fail
`corpus-validate-frontmatter`. **No live corpus has one** (measured across the four
registries the nine corpora declare).

**One reader, in `config`.** `RegistryRead` moved from `validate/frontmatter.py` to
`corpus_toolkit.config`, which both `mcp` and `validate` already import, and it is the one
reader the runtime, the load-time sentinel check and the validator all go through. The
validator grew this shape first (#129) while the runtime parsed the same file separately
and raised where the validator reported — one fact declared twice, which is the shape of
five separate defects in this project. The wording of "this registry is broken" is
likewise declared once, as `CorpusConfig.issuing_body_registry_fault`, so the validator's
finding, the three tool responses and the startup warning cannot drift into naming
different halves of it.

**Nothing importable was removed.** `validate.frontmatter.RegistryRead` is now a binding
to the class in `config`, `validate.frontmatter._read_registry(config)` delegates, and
`config._parse_registry_slugs(path, key)` is kept as a name over the one reader — it
returns the slugs as it always did, and raises a `ValueError` naming the file and the
problem where it used to raise whatever the file raised. Nothing in the toolkit calls it;
a corpus repo might, and absence of a local caller is not evidence (AGENTS.md).


### Changed — a corpus without a front door no longer validates (corpus-toolkit#11)

**This can turn your CI red on the next pin bump, and that is the point.**
`corpus-validate-frontmatter` now FAILS a corpus that declares no
`corpus.authoritative_source`, where it used to warn. Every object-shaped MCP response
carries that field and every response tells an agent this copy is non-authoritative and to
verify at source; without the field the agent is never told where. #6 added the key and
asked for exactly this promotion "so new corpora cannot ship without one"; it waited
because the corpora had not adopted it yet.

**Nothing turns red today.** All nine live corpora declare one — measured, not assumed:
`executive-regulatory-frameworks`, `federal-reference`, `oregon-audits`, `oregon-budget`,
`oregon-collective-bargaining`, `oregon-counties`, `oregon-kpm`, `oregon-legislature`,
`oregon-records-retention`. (#11's own title said "all four corpora must declare one —
today zero do", which was wrong in both halves; the three that were still missing landed
before this change so that no corpus meets it as a surprise.)

**A placeholder is refused too, and that is the half that would otherwise have leaked.**
`corpus-template` ships
`authoritative_source: "https://REPLACE-ME.invalid/where-the-official-text-lives"` — it is
URL-shaped on purpose, because a bare `{{...}}` is not a URL and has been an error since
v1.10.0. An omission-only check passes it, so a corpus that forked the template and never
edited the line would have shipped green while every one of its responses pointed an agent
at a host that cannot exist. The rule is the **reserved names of RFC 2606** — the `.test`,
`.example`, `.invalid` and `.localhost` TLDs, plus `example.com`/`.net`/`.org` — rather
than a string match on `REPLACE-ME`, because a corpus that edits the path and leaves the
host is shipping the same dead pointer. The check reads the URL's HOST, so a real front
door with `example` in its path is untouched. A host still carrying the template's
`REPLACE-ME` marker is refused too — the reverse edge, where the reserved name is edited
away and the marker is not — and so are two values that used to slip past the URL check
that precedes all of this: `https:///schedules`, which names no host, and
`https://[oops`, on which `urllib.parse.urlsplit` RAISES, ending the whole run in a
traceback that named neither the file nor the key.

**The template still validates itself**, or every corpus would start life from a template
that fails. While `corpus.id` is still the unfilled `{{CORPUS_ID}}` **and** the repo holds
no documents, both findings are reported as warnings, with a third warning naming that
state — so it is never silent. Both halves are load-bearing: filling in the id is step 1 of
the replication guide, adding a document is what makes a repo a corpus, and either one
turns the warnings back into errors. The exemption is corpus-wide, not `--changed`-scoped,
so a PR that touches no content file cannot borrow it.

**Unchanged:** the loader still types the field `str | None` and a server still starts
without one, still emitting the documented `authoritative_source: null` plus
`corpus_overview`'s `config_warning`. This is a repo gate, never a runtime one — a corpus
that was legal when it deployed must not be taken down by a pin bump. A value that is not a
URL at all remains the error it has been since v1.10.0.

**Whether this warrants a major bump is a release decision, not this entry's.** AGENTS.md
says breaking changes bump the major version, and a corpus that has not adopted the key
goes from green to red on a pin bump. The precedent in this file runs the other way — the
v1.10.0 non-URL error and #3's dangling-`document_id` promotion both shipped as minors, and
no major bump exists here — so the call belongs to whoever cuts the tag.

**If this fails your corpus:** add one line under `corpus:` in `_meta/corpus.yml` naming
the one page a reader opens to reach your official text. One URL is enough for a corpus
spanning several publishers — `get_document` answers per document from that document's own
`source_url`.

Also: the release gate's own scratch corpus was carrying the template's `.invalid`
placeholder, unnoticed, since the template stopped using a `{{AUTHORITATIVE_SOURCE_URL}}`
placeholder. `contract_smoke.py` now fills in a real front door the way a human
instantiating the template would, and fails loudly if the template stops carrying exactly
one `authoritative_source:` line to fill.


### Fixed — `search_corpus(issuing_body=...)` takes a registry slug too, and says which it matched

**One response-shape change, stated first because the rest of this entry is additive.** A
body-filtered search that matches NOTHING used to return `[]` and now returns a one-element
list holding a `no_hits` record (below) — so a client that counts `len()` on a search it
filtered by issuing body sees 1 where it saw 0. That is the whole of the behaviour change:
a frontmatter search that MATCHES is unchanged hit for hit, an unfiltered search is
byte-identical in both directions, and no other tool moves. **Whether that warrants a major
bump is a release decision, not this entry's**: the shape changed on one path of one tool,
the contract's Versioning rule reads "additive tools/fields stay v1; changed semantics bump
v2", and the call belongs to whoever cuts the tag.

The filter was an exact match on the free-text `issuing_body`
**frontmatter** field and nothing else. Every other tool that takes a body takes a
**registry slug** — `issuing_body_profile(slug)` resolves one, `documents_by_agency(slug)`
requires one — so a caller holding a slug passed it here and got `[]`, which is
indistinguishable from "this corpus holds nothing for that body". The contract did not say
which of the two the parameter wanted, so neither reading was wrong on its face.

It is worse for an agent than for a person: an agent that has just resolved a slug has every
reason to reuse it, no signal that this one parameter wants a different kind of string, and
an empty result that reads as a finding.

**Both are accepted, and resolution is by IDENTITY, never by hit count.** A value naming an
entry in the corpus's issuing-body registry filters on the resolved slug
(`docs.issuing_body_slug`, the column `documents_by_agency` already answers from); anything
else filters on the frontmatter field exactly as before. Deciding by "did it return
anything" would make the same call mean different things on different days, and would
collapse the distinction this fixes: a slug naming a real body that holds nothing here would
fall through and be reported as a string that matched nothing.

**A body-filtered search with no matches no longer answers `[]`.** `search_corpus` is the
one tool with no envelope to carry a note (response convention 1's exemption), so an empty
list was the whole answer — and an empty list cannot say which of two columns it looked in.
It now returns exactly one record that is not a hit (`no_hits: true`, no `id`/`path`/
`snippet`) carrying the query, the filter block and a note naming every filter applied. It
says what was searched for; it never says the corpus holds nothing for that body. An
unfiltered search that matches nothing still returns `[]`.

**Every hit gains `issuing_body_filter`** — `{value, matched, registry_checked, note?}` —
and only when the parameter is used. `registry_checked` is separate from `matched` because
`matched: "issuing_body"` means two different things: *checked, and it names no body* when a
registry was read, and *never asked* when the corpus declares none or declares one that
could not be read (the note says which — a broken path is a fault, no registry is a choice).
Reporting the second as the first would tell a caller its slug is wrong on every corpus with
no registry to be wrong against.

**A registry NAME is filtered as frontmatter text, not resolved to its slug.** "Not a slug"
is never reported as "not a body": `issuing_body_profile` also takes a name, so a caller can
hold one, and a registry name overlaps a document's free-text `issuing_body` routinely —
resolving names would hijack the reading that already works for the callers who were always
right. The value is also **stripped once** before either match, as `documents_by_agency`
already strips its slug, so a padded value stops missing a row the corpus does hold.

**A value that is both a slug and some document's frontmatter string resolves to the slug**,
and the hit says so. The slug is the identity every other tool takes, so a caller holding one
got it from a slug-shaped tool; there is no parameter to force the other reading, because a
frontmatter descriptor is prose and a slug is lower-hyphen-case.

**Custom backends keep working and are never misreported.** `RetrievalBackend.search` MAY now
accept a keyword-only `issuing_body_slug`; the framework passes it only to a `search` whose
signature NAMES it, so an adapter written before this keeps answering, and its frontmatter
answer is labelled a frontmatter answer with a note naming the backend rather than relabelled
a slug answer. `**kwargs` deliberately does not count: a backend that swallows the keyword
returns an *unfiltered* result, and an unfiltered result labelled "filtered by slug" is a
wrong answer rather than a missing one. `FileBackend` implements it, so a file-backed corpus
does nothing, while an `api` or `hybrid` corpus — which cannot use `FileBackend` at all and
therefore supplies `plugins.retrieval_module` — keeps the behaviour it has today until it
names the parameter. The slug filter holds on the semantic branch as well as the keyword one — a
filter only one ranker honours stops filtering the moment a corpus configures semantic
search.

No index rebuild: `docs.issuing_body_slug` has been in the schema since v1.26.0.
Contract v1 (`docs/mcp-interface-contract.md`, corpus-toolkit#131).

### Added — the validator reports a name field the registry does not carry

**Reported, not fatal: a corpus mid-migration keeps loading and keeps serving.** New
`corpus-validate-frontmatter` warning when a field listed in
`plugins.issuing_body_name_fields` reaches no name in the issuing-body registry it names
columns of.

The declaration is checked at load for SHAPE — empty list, bare string, non-string entry,
no registry to name columns of — and was not checked against the registry itself, so
`oar_nmae` loaded clean, served clean, and made every free-text `issuing_body_profile`
query against that field match nothing. Matching nothing is exactly what a body the corpus
does not hold looks like.

It stays out of the loader deliberately: ERF declared `oar_name` between ERF#166 and
ERF#168, while the column was still being populated, and refusing that load would break a
config that is correct and merely early. So it surfaces where corpus-level config findings
already surface — the same function that reports a missing `corpus.authoritative_source`,
in the command every corpus runs on every PR:

```
warning _meta/corpus.yml: plugins.issuing_body_name_fields: no entry in
_meta/agency-registry.yml carries a name in 'oar_nmae' — checked 189 entries, ...
```

Not `corpus_overview`'s `config_warning`: that channel reaches an AGENT holding an answer,
and a registry column an agent cannot fix would be noise on every conversation.

**Four conditions, kept apart, because three of them otherwise read as "that body is not
here".** A field carried by *some* entries is a partly-populated column and is not
reported. A field whose every cell is null or numeric IS reported, because `name_values` —
now shared by the matcher and the validator — skips cells that are not strings, so a check
for the key alone would pass while every query still matched nothing. A registry that could
not be read is never reported as a registry lacking a field: that is an **error** naming
the read failure and saying the fields went unchecked. And a registry holding **no entries
at all** is reported as an empty registry rather than as a misspelled field — a column
claim about a registry with no rows accuses an author of a typo they did not make.

A corpus that declares nothing gets the same finding worded for the state it is in:
`issuing_body_name_fields defaults to ['name'], and this corpus declares no override`.

**Also fixed: a broken registry no longer ends the validator in a traceback.** A
`plugins.issuing_body_registry` naming a missing file raised `FileNotFoundError` out of the
registry load before any finding was printed, and an entry with no `slug` raised
`KeyError`. Both are now named errors against the registry path — the run still fails, with
a message naming the file and, for a slug-less row, how many rows are affected — and the
per-document slug checks skip rather than report every document's slug as unregistered.
(corpus-toolkit#129)

### Fixed — `register_scheme` accepts a compiled pattern, flags and all

**No action required; every existing (string) call is unchanged. A corpus whose citation
patterns carry flags should now pass the compiled object rather than its `.pattern`.**

`register_scheme(name, pattern, ...)` typed and documented `pattern` as `str`, so a corpus
that keeps its citation patterns compiled — the natural shape, since it matches with them
itself — had exactly one call available: `register_scheme("eo", EO_C.pattern)`.
`re.compile()` over a pattern's source text keeps **none** of the flags the original was
compiled with, and the loss is silent: the scheme registers, the server starts, and
citations stop matching in whatever way the flag governed.

`executive-regulatory-frameworks` registers six schemes and lost `re.I` on five of them
that way (`ORS_C`, `OAR_RULE_C`, `OAR_DIV_C`, `EO_C`, `NUMS_C`); only `OR_CONST_C` matched
case-insensitively, because an inline `(?i)` had been added to it by hand when this was
first hit. So `resolve_citation("executive order 23-04")` came back `unresolved` while
`"EO 23-04"` resolved, and nothing in the response said the difference was case rather
than content.

```python
EO_C = re.compile(r"(?:Executive\s+Order|EO)\s+(?P<num>\d+-\d+)", re.I)

register_scheme("eo", EO_C)            # flags survive by construction
register_scheme("eo", EO_C.pattern)    # case-sensitive, as it always was
```

The parameter is now `str | re.Pattern`: a string is compiled exactly as before (no flags,
inline `(?i)` honoured), and a compiled pattern is used **as itself**. Precisely: passing a
compiled pattern already worked at runtime, because `re.compile()` returns one unchanged —
but nothing said so. The annotation said `str`, the docstring said `str`, and no test held
the behaviour, so a corpus had no reason to write that call and one obvious tidy-up
(`re.compile(pattern.pattern)`) would have dropped every flag again. This release makes it
the contract rather than an accident: declared type, explicit branch, and a guard that runs
through the served resolver. A compiled *bytes*
pattern is refused at registration with a `TypeError` naming the scheme — it can only ever
raise `TypeError` on a citation str, and it would have done so on every resolve inside a
live server. The guard runs through the served resolver, not the local pattern object.
(corpus-toolkit#134)


### Fixed — the drift issue budget is no longer spent in manifest order

**No action required, and the cap does not move.** `MAX_ISSUES_PER_RUN` is still 25 and a
capped run still exits 1. What changed is *which* 25 sources get an issue: they are now
taken smallest-drifting-group first instead of in manifest iteration order.

The budget used to go to whichever group the loop reached first. ERF run 31022774644 is the
case: 544 changed, 25 opened, 519 dropped, and the whole budget went to a 52-source DEQ
group that happened to sort first. Five apparently genuine changes across three other
agencies got no ticket, and neither did `oar` — 484 of the 544 changed sources. Reconstructed
against this release, the same manifest files `wrd 1/1, dhs 2/2, odot 2/2` and spends the
remaining 20 on DEQ: every small genuine finding is reported, and what is dropped is the tail
of the largest groups rather than an arbitrary prefix of the manifest.

Ordering is deterministic — group drift count ascending, then group name, then the
manifest's own order within a group — so a re-run over the same drift files the same set.

A capped run now prints, per group, **issues opened/attempted of sources changed** —
`wrd (1/1 of 1), dhs (2/2 of 2), odot (2/2 of 2), deq (20/20 of 52), oar (0/0 of 484)` — and
separates the two ways a group can end up with no ticket: *not reached by the budget* (this
allocation working) and *every issue creation failed* (#53 happening, which the run-wide
alarm cannot see when a larger group's filings succeeded). Both are named, because from the
breakdown alone "a group that drifted has no issue" looks the same either way.

`changed-sources.tsv` is unaffected: still every changed source, still in manifest order,
still the same four columns — now pinned by a test, which it never had.

**This does nothing for the everything-is-broken shape.** oregon-counties run 31400877762 —
3,391 of 3,447 changed because every manifest entry carried `sha256: ''` — files exactly what
it filed before, because when every group drifts at ~100% every allocation is equally
meaningless. That shape is #68's (seed the baselines); the per-group breakdown from #67 is
what tells the two apart. (corpus-toolkit#69)


### Added — a corpus declares which registry fields carry a name

**No action required. Which bodies a corpus matches does not change unless it declares
something; the candidate payload changes for everyone.** New config key
`plugins.issuing_body_name_fields`, defaulting to `["name"]` — exactly the one field
`issuing_body_profile`'s free-text fallback matched before, so a pin bump never widens a
corpus's matcher on its behalf. What *every* corpus gains is two additive keys on each
candidate (below) and one fixed crash.

`issuing_body_profile` takes a registry slug or free text, and the free-text half matched
`name` alone. That is right only while `name` holds the name readers know.
`executive-regulatory-frameworks` is migrating under its ADR 0003: `name` holds the OAR
chapter title, that title has been copied to `oar_name`, and ERF#168 makes `name` the
**statutory** name. Those differ in practice — "Business Development Department, Oregon
(DBA: Business Oregon)" is one string in the state's financial register, another in the
rules index, and a third in statute. Measured against ERF's committed 189-row registry with
that promotion simulated, matching `name` alone leaves **189 of 189** bodies unfindable by
the name printed on every OAR citation; `name` + `oar_name` + `aliases` leaves **0**
(corpus-toolkit#128).

```yaml
plugins:
  issuing_body_registry: _meta/agency-registry.yml
  issuing_body_name_fields: ["name", "oar_name", "aliases"]
```

A declared field's value may be a **string or a list of strings**, matched element-wise, so
a curated alias list needs no key of its own. Uniqueness stays **per body, not per name** —
a query hitting a body's name, its `oar_name` and two aliases is one hit, not four.
Widening is safe here in a way widening a *join* would not be: this is a disambiguation
surface, so a wider net produces a question, never a silent misattribution.

**Candidates now carry the name that matched**: `{slug, name, matched_field, matched_name}`.
`name` is unchanged; the two new keys are always present (for a corpus declaring nothing
they read `name` and the entry's name), so a caller that renders candidates never branches
on what the corpus declared. A reader who searched by an OAR name is no longer handed a list
of statutory names they may never have seen.

**Also fixed, for every corpus: a malformed registry cell no longer takes the tool down.**
A registry entry whose `name` is null, numeric, or a list made the free-text fallback raise
`AttributeError` on `None.lower()` — every free-text query against that registry, not just
one naming the bad entry. Such a cell is now skipped rather than coerced (`str(None)`
matching the query "none" is a match nobody wrote), and a list is matched element-wise. A
corpus whose registry holds a **list-valued `name`** therefore finds bodies through it that
v1.28.0 crashed on; that is the one respect in which a corpus declaring nothing is not
byte-identical, and the previous behaviour was an exception rather than an answer.

The declaration is checked at load: an empty list, a key with no value, a bare string, a
non-string entry, or name fields declared with no `issuing_body_registry` all fail loudly.
Each of those otherwise degrades into "matches nothing", which is indistinguishable from a
body that is not there — the very symptom this change fixes.

## v1.28.0 — 2026-08-20

### Fixed — two silent wrong-writes in `--record-baseline`

**Can affect any corpus that runs `corpus-detect-changes --record-baseline`.** Both wrote or
skipped the wrong thing and reported success; neither raised, and the two verification
guards that exist to catch exactly this passed both.

**A `sha256:` written above `id:` got a duplicate key inserted (corpus-toolkit#119).** The
rewrite planner associates a `sha256:` with its entry by scanning forward from `id:`, so one
above it was never claimed and a second was inserted below:

```yaml
sources:
  - sha256: ""                        # stale, and now shadowed
    id: "a"
    sha256: "9239087f81db…"           # inserted
```

Both guards accept it: PyYAML resolves duplicate keys last-wins, so the re-parse check reads
back the *inserted* value and matches, and the line diff sees one added line carrying a
wanted value — the shape it is designed to allow. The run reported `1 baseline(s) recorded`,
exited 0, and left a stale key in a file a human reviews. On the next run the manifest parses
to the new value, so the source reads as current and nothing ever surfaces it.

The planner now also scans backwards from `id:` to the entry's start, **at the entry's own
key column** — the same rule the forward scan uses, so an `attachments:` list carrying
per-file digests above the entry's `id:` is not claimed.

**Duplicate ids across two group files sharing a `group:` name were not detected
(corpus-toolkit#120).** `occurrences` was built per file while `fetched`/`in_scope` are keyed
`(group, id)`, so two files declaring the same group collided in the hash map while looking
unique to the duplicate guard. One entry's hash was written into the other, no
`REFUSED to record` line, exit 0 — the wrong-entry write the planner refuses by name,
arriving one level up where the guard did not look.

`occurrences` is now built across all files on the same key. Two files under *different*
groups may still share an id — directory mode defaults `group` to the file stem — and are
untouched. The refusal names **every** file involved: an operator told "duplicate id in this
group file" about a cross-file collision searches the wrong one and finds a single entry that
looks fine.

No manifest on the platform is affected today; every live entry writes `id:` first and no two
group files share a `group:`. Nothing enforced either.
### Fixed — `issuing_body_profile("")` served a profile nobody asked for

**Affects any corpus whose issuing-body registry holds one entry.** The tool takes a slug
**or** a free-text name fragment, and the fallback is a case-insensitive substring match —
where `"" in name` is true for every entry. On a one-entry registry that is exactly one hit,
the uniqueness test passes, and the tool answers with registry identity, curated notes and
holdings for an agency nobody named (corpus-toolkit#122).

**The failure is inverted with corpus size.** On a multi-entry registry every entry matches,
so `len(hits) != 1` and the error path already fires. It was silent precisely where one match
looks like a deliberate answer.

An empty or whitespace-only query is now refused by name — it is a missing argument, not a
wildcard and not a name fragment — matching the shape corpus-toolkit#123 gave
`documents_by_agency`.

The query is also **stripped once and the stripped value used throughout**. `"  slug  "`
previously missed the exact-match branch, fell into the substring fallback, matched nothing,
and was reported as a slug the registry does not contain — about one it does.
### Added — the release gate now covers the template's `CMD` and its requirements extras

**No action required.** A gate-only change plus one new public function,
`corpus_toolkit.mcp.server.build_arg_parser()`.

corpus-toolkit#100 made the gate run the template's Dockerfile `RUN` commands. Two more
pieces of consumed surface in the same file were still uncovered, and both fail the same way:
unit tests green, `entrypoints` green, the gate green, **every corpus broken**
(corpus-toolkit#116).

**The `CMD` is how the container actually starts.** The gate asserted
`corpus-mcp-serve --help`, which argparse answers with exit 0 regardless of which options
exist. Rename an option in the toolkit and: the unit suite stays green (`test_mount_path.py`
builds the app through `_sdk.http_kwargs` and never touches the parser), the `entrypoints`
job stays green (it asserts `hasattr(module, "main")`), `--help` still exits 0, #100's
build-command step still passes — and every corpus container crash-loops on
`unrecognized arguments`. That `CMD` is identical across all seven live corpora.

The gate now extracts the `CMD` argv from the Dockerfile and parses it through the parser
`corpus-mcp-serve` itself runs. That needed the parser out of `main()`, so
**`build_arg_parser()` is now importable**; `main()` calls it, because two parsers would
drift and the gate would be validating an argv `main` no longer accepts.

Shell-form `CMD` is **refused**, not skipped — a `CMD` the gate cannot read is a `CMD`
nothing validates.

**The extras are names a corpus depends on.** `pip install -r requirements.txt` is classified
container-only and skipped, so `corpus-toolkit[mcp,semantic]` was never checked against
`pyproject.toml`. pip only *warns* on an unknown extra: delete or rename `semantic` and the
image builds, the gate is green, and every corpus loses numpy — `semantic.available()`
returns `False` and the corpus serves keyword-only **while reporting healthy**. That is the
`federal-reference` incident the extra's own comment in `pyproject.toml` records.

Both checks verified by mutation: renaming a parser option and undeclaring an extra each fail
the gate at step 5.

The extras check reads `pyproject.toml`, so it needs a TOML parser. `tomllib` is 3.11+ and
this project supports 3.10, so the `test` extra now carries `tomli` there — the same parser
under its pre-stdlib name. With neither available the gate says so by name rather than
failing the extras check for a reason that has nothing to do with extras.


### Added — `documents_by_agency(slug)`: a corpus answers for one agency registry slug

**Additive.** A new tool, registered on any corpus whose retrieval backend implements
`documents_for_slug(slug, limit, offset)` — which `FileBackend` now does, so every
file-backed corpus serves it on the pin bump with no config change.

```
documents_by_agency("department-of-geology-and-mineral-industries")
→ {slug, slug_in_registry, documents: [...], total, returned, limit, offset, attribution}
```

It exists so `corpus-gateway` can assemble `agency_profile(slug)` by **asking** each corpus
instead of duplicating each corpus's agency crosswalk. The crosswalks are per-consumer by
design — *"the table lives in the consumer, correctness belongs to the registry"* — so a
gateway that copied them would re-centralise what was deliberately distributed and go stale
silently whenever one changed. No crosswalk loader was added to the toolkit: the mapping is
applied at ingest by the corpus that owns it (`oregon-kpm` 785/785 documents, `oregon-audits`
223/242, measured 2026-08-19) and the toolkit reads the resolved slug it already indexes.

**Four answers that must not collapse into each other**, because conflating any pair is the
defect this platform files bugs about:

| `documents` | `attribution.complete` | means |
|---|---|---|
| non-empty | `true` | the whole answer |
| non-empty | `false` | a **floor** — documents here are attributed to nobody |
| empty | `true` | this corpus genuinely holds nothing for that slug |
| empty | `null` | nobody measured. **Not** the same as none |

`slug_in_registry` is `null`, never `false`, where the slug was not checked: "not checked
here" is not "no such agency". A registry that is *declared but unreadable* is reported as
the fault it is, not as "this corpus declares no registry".

A refusal carries `error` and omits `attribution` — a refusal is not an answer, and a
completeness claim attached to one invites reading it as one; branch on `error` first.

A declared no-body sentinel is refused by name rather than answered — those documents belong
to no body by the corpus's own assertion, so they are not any agency's holdings, and serving
them under one would rebuild the conflation corpus-toolkit#94 closed. An empty slug is
refused too: it matched the `''` written for every unattributed document, so one response
returned them as an agency's *and* counted them as belonging to none.

`limit` is clamped to 200 and `offset` to ≥ 0, and the response echoes the values actually
served — SQLite reads a negative LIMIT as unbounded, so `limit=-1` returned every match in
one response while the response still said `limit: -1`.

**Not gated on a registry**, unlike `issuing_body_profile`. That tool reports registry
identity and needs one; this reports which documents carry a slug and does not. The
difference is load-bearing — `oregon-kpm` has its registry commented out and `oregon-audits`
declares none, so mirroring that gate would leave the tool unregistered on two of the three
corpora a cross-corpus agency profile has to ask.

`holdings_for` now also reports `unattributed` and `declared_no_body` for a corpus with no
registry. Only `in_registry`/`no_registry_entry` need one to tell apart, and omitting all
four discarded the fact that decides whether a per-slug answer is a floor. `complete` is
`false` or `null` there, never `true`: documents carrying no slug prove a floor without a
registry, but a mistyped slug is invisible without one, so completeness is unknown rather
than yes.

That path is selected on the **corpus's config**, not on which keys a backend happened to
send. Selecting on the report shape alone — the first version — fired for a corpus that
*does* have a registry whose backend reported a partial measurement: the half-measurement
was served as a measurement, the diagnostic naming what was missing disappeared, and the
note asserted a config fact the code had never looked at. `issuing_body_profile` reaches
`_holdings` through the same door, so that did change existing answers. It no longer does.

A backend reporting registry buckets for a corpus that declares no readable registry is a
**disagreement**, reported as unknown and named as such, rather than resolved in the
backend's favour.

Closes corpus-toolkit#46's toolkit slice.


### Added — a JSON source can declare which paths it watches

**Opt-in; nothing changes unless a source adds `watch`.** Verified across the platform: 1,116
sources in 8 manifests, 3 of them `format: json`, none declaring `watch` — so no committed
`sha256` moves.

`content_hash` normalised only the html/xml branch; `json` fell through to a raw-byte hash of
the whole document. For a Socrata-backed corpus that is a permanent false-positive generator:
the manifest watches a metadata document to avoid row-level noise, and gets counter-level
noise instead. `oregon-budget`'s three JSON sources produced six distinct hashes across two
consecutive weekly runs in a week nothing upstream changed.

```yaml
    format: json
    watch: [rowsUpdatedAt, "columns[].name", "columns[].dataTypeName"]
```

The hash covers only those paths, canonicalised, so upstream re-serialising is not a change.
An **allowlist** rather than a list of keys to ignore: a new vendor counter is inert by
construction, where a blocklist makes each one a fresh false positive until somebody extends
it.

A declared path the document does not contain is an **error** (`WATCH PATH MISSING`), not an
empty value and not a fetch failure — two documents both lacking it would otherwise hash
equal and read as unchanged, which is the corpus reporting stability exactly when upstream
removed the field. It is reported on stderr with a run annotation, counted separately from
fetch failures, kept out of the `SYSTEMIC` access threshold, and **exits non-zero** whether
or not `--strict` is set: the bytes arrived, so this is not upstream being briefly
unreachable, and the source stays uncompared on every run until somebody looks.

The per-group breakdown now marks a group where sources were not compared —
`blocked 0/2 [2 not compared]`, which used to render as `blocked 0/2` and read exactly like
a group compared in full and found stable. **This covers failed fetches too**, so it is
visible on runs that have nothing to do with `watch`.

A body that will not parse as json is `WATCH BODY UNREADABLE`, distinct again: a 200 carrying
an error page is a fact about the response, not about the `watch` list.

A `watch` list is checked before the first request — after the `--group` filter, so a typo
in one group does not abort another group's cron. A `watch` source must be json — `format: json`/`geojson`, or a
url ending `.json` when no format is declared — checked there too. Anything else is refused
by name: the body would not parse, and the run would report that as an unreadable response
rather than as the declaration it is. A bare string
(`watch: rowsUpdatedAt`) is iterated character by character, so an authoring typo used to
surface as `watched path 'r' is not present` — an upstream schema change that never
happened. A valueless `watch:` and an empty `watch: []` are refused for the same reason:
each reverts the source to a hash that reports what it was declared not to. So are
`columns[]name` (a dot short of a projection), `columns[ ].name`, and any segment that is
only `[]` — each was otherwise reported as a path the document does not contain, a typo read
as an upstream schema change. Whitespace around a path or around a segment is trimmed rather
than refused, so `columns[] . name` works. One grammar, checked before the crawl and again at the hash by the same
parser.

`not compared` means one thing on every line that says it — the totals line, the per-group
breakdown and the `--record-baseline` tally all count a source that was in scope and never
compared to a baseline, whatever the reason, with the reasons broken out on the totals line.

A document that is a top-level JSON array — Socrata's `/resource/{id}.json`, the sibling of
the endpoint this feature is for — reports that a watch path addresses keys and points at
`url`, rather than reporting a schema change.

Bodies are decoded `utf-8-sig`: a BOM is routine from IIS/.NET-backed endpoints and must not
make a source permanently uncomparable.

**`--record-baseline` no longer breaks when a source key holds a block sequence above
`sha256:`.** The rewrite planner treated any nested list item as the start of a new source,
so the `sha256:` line was orphaned, a second one was inserted, the re-parse check failed and
the entire group file was refused — nothing written, including sources that verified.

This is **pre-existing, not new with `watch`**: `oregon-records-retention` ships
`references_out:` as a block sequence in 76 of its sources today, and is saved only by
writing `sha256:` above it. Reordering those two keys was enough to hit it. `watch` would
have made it routine.

See MIGRATION.md — adopting it re-baselines that source, so land it on its own PR.

Closes corpus-toolkit#72.


### Fixed — a `tools_module` tool colliding with a built-in refuses to start

**Can break you only if your `tools_module` registers a tool named for a built-in** — and if
it does, that tool has never run. No corpus does: the five live extension-tool registrations across the
platform are of three names — `list_datasets` and `query_dataset` in `oregon-legislature`,
and `join_lookup`, `list_datasets` and `query_dataset` in `oregon-budget`.

Both SDK majors keep the tool registered FIRST, so a corpus tool named `corpus_overview` was
discarded and the built-in answered in its place. Nothing said so — the startup summary
infers what was added by set difference, and a shadowed name was already present before the
hook ran, so it could never appear in the difference. The line read `+1 corpus tool(s):
join_lookup` and an operator read that as success.

A corpus author shipped a tool, it never ran, and the failure was indistinguishable from the
tool working, because a built-in of the same name answered.

The server now records what the module ATTEMPTS to register — wrapping `add_tool`, the
choke point every registration passes through, so a corpus calling it directly cannot walk
past the check — and refuses to start, naming the tools. Three shapes are refused: a name
already registered, a name **reserved by the contract even when this corpus does not serve
it** (`authority_chain` and `issuing_body_profile` are conditional, so keying on what is
present let a corpus claim one today and turn fatal later), and a name the module registers
twice. That is the policy the surrounding code already applied to a
module that fails to load: a server that starts anyway "looks healthy, answers every built-in
call correctly, and is silently missing the tools the corpus was built to provide".

The degenerate case is fixed with it: when every registration collided, the difference was
empty and the pre-existing guard raised "registered no tools" — blaming the corpus for the
opposite mistake. The two errors are now distinct.

Closes corpus-toolkit#111.


### Fixed — the release gate runs corpus-template's own build commands

**Nothing required of a corpus.** This changes what the toolkit's own CI asserts, not what a
corpus does.

`release-gate.yml` checked `corpus-template` out and ran `contract_smoke.py` against it — a
Python-level check that never executed the template's **Dockerfile**. That `RUN` is the one
artifact in the org describing how a corpus actually starts, and no CI anywhere ran it.

corpus-toolkit#75 deleted `CorpusFramework.ensure_index` after searching `corpus_toolkit/`
and `tests/` and finding no caller. The template's Dockerfile calls it at image build. The
gate went green, v1.25.0 and v1.26.0 both shipped, and every corpus image build failed until
v1.26.1 — while a pull-based reconcile loop retried the failing build every ten minutes and
contributed to the deploy host reaching 100% disk.

The gate now **extracts** the toolkit-facing commands from the template's `RUN` instructions
and runs them against the candidate toolkit. Extracted rather than copied: a duplicate in CI
drifts from the Dockerfile and then asserts nothing, which is the same species of bug. It
**refuses a step it does not recognise** and reports what it skipped, because an extractor
that quietly matches nothing rebuilds the green this exists to remove.

Verified the only way that matters: deleting `ensure_index` again turns the gate red with the
same `AttributeError` that shipped.

`CONTEXT.md` gains **consumed surface** — what a corpus reaches into the toolkit for that is
not an MCP tool, including the `CMD` argv and the extras a corpus's `requirements.txt` names
— and `AGENTS.md` the rule that would have prevented the deletion outright: anything
reachable from a corpus repo is public, whether or not this repo calls it. That rule says
plainly what the gate does and does not yet cover, rather than implying it covers all of it:
the `CMD` argv and the requirements extras are still uncovered, tracked as
corpus-toolkit#116.

Closes corpus-toolkit#100.


### Fixed — release-note guidance to pass `--rebuild-image` is corrected

Docs only; no code change. Five places across this file and `MIGRATION.md` told a maintainer
with a baked-image corpus to run `deploy.sh <corpus> <ref> --rebuild-image` after an FTS
schema bump. The flag is guarded on a corpus being **mounted**, `platform-deploy` mounts
none, and an ordinary deploy builds the image anyway — so the index is re-baked without it.
Verified on the v1.27.0 pin wave: ERF's image was rebuilt by the ordinary deploy, no flag
passed.

The rebuild itself is real and still required; only the flag was unnecessary. The old
guidance is annotated rather than deleted, so anyone who followed it and saw a "did nothing"
notice can find out why. It becomes correct again the day a corpus is mounted.

Closes corpus-toolkit#114.

## v1.27.0 — 2026-08-19

### Fixed — a graph relation name can no longer displace a response key

**Can affect you only if your `_meta/graph.json` declares a relation named `corpus`,
`archetype`, `authoritative_source`, `id` or `title`.** None does today — the relation types
in use across the platform are `references_external`, `related`, `supersedes`, `implements`
and `implemented_by` — so this is protective rather than a migration.

If one ever did, **`graph_neighbors` stops answering for that corpus** and returns an error
naming the relation, the reserved set and the graph file. Only that tool:
`corpus_overview`, `resolve_citation` and `authority_chain` share the graph loader but
cannot have a key displaced by a relation name, so they keep working. **The failure is
lazy** — the graph is parsed on the first graph-tool call, not at boot — so a collision is
first observed in production, and no CI gate catches it. MIGRATION.md carries a one-line
check to run before bumping.

`graph_neighbors` writes one response key per edge-relation type, after the envelope, and
nothing constrained those names. A relation named `corpus` overwrote that envelope field
with a list of neighbour records — a hard `ValidationError` since the envelope types it
`str`, so the tool stopped answering for that document. `id` and `title` were worse:
overwritten with **no error at all**, because the envelope model constrains only its own
three fields, so a caller received a list where it expected a document id.

This is the third and last site of the class the two entries below close. `authority_chain`
was audited and is safe — it prefixes every configured relation as `up_{name}`/`down_{name}`,
so a colliding name cannot reach the response.

**The remedy differs from the other two deliberately.** Those merged a *backend's* mapping
over a response and were fixed by re-asserting the framework's keys last: the backend had no
business setting them, so ignoring it costs nothing. A graph relation is the corpus's **own
declared edge**, and silently dropping it would be data loss rather than enforcement — the
author would never learn their relationship had stopped being served.

Detection runs where the graph is parsed, so it costs once per corpus (measured at 0.2s for
ERF's 75,905-node graph); only the reporting lives in the tool. An earlier draft raised from
the loader instead, which took down `corpus_overview` — the tool the server's own
instructions say to call first — along with `resolve_citation` and `authority_chain`, and
reported a condition other than the one that occurred, which convention 5 forbids.

Closes corpus-toolkit#105.

### Fixed — a backend can no longer displace the response envelope

**Can break you only if your corpus supplies `plugins.retrieval_module` AND its `get()` or
`overview()` deliberately sets `corpus`, `archetype` or `authoritative_source`.** Those
values are now ignored rather than obeyed. If you were relying on a backend to set them —
which nothing documented and the envelope exists to prevent — the response will now carry
the config's values instead. `FileBackend` corpora are unaffected.

`CorpusFramework` merges a backend-supplied mapping into a response at exactly two sites,
and at both the mapping won over the envelope: `get_document`'s **not-found** branch merged
the backend's error record over it, and `corpus_overview` merged `overview()` over it. A
wrong string was served silently — misattributing which corpus said "no such document", and
misreporting the corpus's own identity on the tool a client calls first — and since #103 a
non-string was a hard `ValidationError` at serialization. `corpus_overview` also stopped a
backend replacing `disclaimer`, which had let an upstream's terms of use displace the
NON-AUTHORITATIVE warning that response convention 4 names that tool as carrying.

`get_document`'s **success** branch is not touched by this change: a record's
`authoritative_source` still wins, because a document's own `source_url` is the more precise
answer. It is changed by the next entry. See MIGRATION.md — the check to keep on your
backend is narrower than before, not gone.

Closes corpus-toolkit#102 and #104. A third site of the same class, where the mapping comes
from graph data rather than a backend, is corpus-toolkit#105 and is not fixed here.

### Added — a corpus's own tools can satisfy response convention 1

**Nothing breaks and nothing is required.** Extension tools registered through
`plugins.tools_module` keep working unchanged; this adds the means to close a gap, and the
fix is a follow-up in each corpus repo.

Every extension tool on the platform is annotated bare `-> dict`, which makes the SDK emit
**no output schema and no structured content at all**. The answer is in the JSON text block,
which is why nobody has noticed — but a client reading structured content sees a hybrid
corpus as having half a tool surface, with no error anywhere, while every built-in returns a
parsed object. Those responses also carry none of convention 1's three fields, and the two
facts were one problem: the toolkit offered extension tools no supported way to satisfy the
convention.

`CorpusFramework.with_envelope(payload)` is the supported accessor — the same single
assembly point the built-ins use, merged in the same direction they merge it:

```python
@mcp.tool()
def list_datasets() -> ResponseEnvelope:                  # was: -> dict
    return framework.with_envelope({"datasets": [...]})
```

It merges the envelope **over** the payload, so a corpus's own key can never displace the
three fields — the rule the entry above enforces for backends, applied to the tools corpora
write.

**Both lines or neither.** The three fields are required with no defaults, so annotating the
return type while leaving the payload alone is a hard `ToolError` — the tool stops answering
rather than answering weakly. None of the five live extension tools emits any of the three
today, so an annotation-only sweep would take out both hybrid corpora. See MIGRATION.md.

A list-shaped extension tool needs no change: `-> list[dict]` is exempt for the same reason
`search_corpus` is, and the exemption is about shape rather than which module registered the
tool.

Closes corpus-toolkit#96 (the toolkit half). The five annotation changes in
`oregon-legislature` and `oregon-budget` are follow-ups after this release is pinned.

### Added — a corpus can declare which slug values mean "no issuing body"

**Every corpus rebuilds its FTS index once on this bump** (`SCHEMA_VERSION` 3 → 4). A corpus
declaring no sentinels indexes identically to before and pays only the rebuild. **A custom
backend implementing `holdings_for` needs a fourth coverage bucket, `declared_no_body`, only
if its corpus declares sentinels** — without it that backend has counted every sentinel
document as `no_registry_entry`, so it degrades to `complete: null` rather than reporting a
wrong answer. Three-bucket backends serving corpora with no sentinels are unaffected. Note
the coverage key `declared_no_body` is what a backend emits; the response field callers read
is `documents_declared_no_issuing_body`.

`plugins.issuing_body_slug_field` let a corpus name the frontmatter key carrying its registry
slug, but nothing checked the values and nothing let a corpus say which non-registry values
were deliberate. So a misspelling attributed a document to a body that does not exist and
reached no per-agency count silently, while ERF's 37,991 `agency: statewide` documents — 
correct, and carrying no agency by design — were indistinguishable from misspellings. That
made `attribution.complete` report `false` permanently, for a reason that was 99.997%
legitimate, which is the fastest way to teach callers to ignore the field.

```yaml
plugins:
  issuing_body_slug_field: "agency"
  issuing_body_slug_sentinels: ["statewide"]   # values meaning "attributed to no body"
```

Sentinels get their **own** coverage bucket (`documents_declared_no_issuing_body`) and are
never folded into the registry-matched count: "counted for a registry body" and "deliberately
counted for no body" are different answers, and `CONTEXT.md` forbids collapsing two distinct
answers. A corpus where every document either names a registry entry or carries a declared
sentinel now reports `complete: true`.

The declaration is only safe because the values are now **validated**:
`corpus-validate-frontmatter` errors when a declared slug is neither a registry entry nor a
declared sentinel — the check the path-derived half of the same join has always had. Without
it, the sentinel list would be a way to silence the coverage warning rather than answer it.

A sentinel also stops falling through to the path-derived slug. It is the corpus positively
asserting "no body", so re-attributing such a document by its directory contradicts the
corpus about its own document — that is the value change behind the `SCHEMA_VERSION` bump.
The fallback for a genuine **typo** is unchanged: an unchecked value still never displaces
the CI-validated path slug.

Closes corpus-toolkit#94. No corpus declares `issuing_body_slug_field` yet, so nothing
changes on the platform until one adopts both keys.

### Fixed — `corpus.*` string fields are type-checked at load

**Can break you if your `corpus.yml` has one of these wrong** — and if it does, it is
already broken at runtime. `id`, `name`, `jurisdiction` and `authoritative_source` must now
be strings, and a bad one is a `ValueError` naming the field instead of a failure later.
All ten corpus configs on the platform load unchanged; this was verified against each.

`authoritative_source` was stripped without a type check, so a non-string raised
`AttributeError: 'list' object has no attribute 'strip'` — naming neither the file nor the
key, and pre-empting the URL validator downstream whose whole job is to say something useful
about this field.

`id`, `name` and `jurisdiction` had no check at all, so a non-string was accepted in
silence. `id: 90210` loaded as an int; unquoted `id: no` loaded as boolean `False`, because
PyYAML resolves `no`/`off`/`false` and `yes`/`on`/`true` — in any capitalisation — as
booleans. Since the `ResponseEnvelope` entry above types `corpus` as `str` and `config.id`
fills that slot on all six object-shaped tools, that made a single unquoted `id: no` a
`ValidationError` on **every tool call** — at runtime, on a corpus whose config had loaded
cleanly. The error names the trap and tells you to quote **the word you already wrote**:
`corpus.id` is also the MCP server name and how siblings cross-reference this corpus, so
advice that changed the value would quietly rename it.

The `corpus:` block itself is checked too. Present-but-not-a-mapping — an empty block, or
one mis-indented so its fields land elsewhere — used to raise `AttributeError: 'NoneType'
object has no attribute 'get'`, the same shape as the reported bug and a far more common
authoring mistake. An absent `corpus:` key keeps its existing default.

Closes corpus-toolkit#89.

### Fixed — `get_document` cites the document, not the corpus front door, for every backend

**Can change what your responses say only if your corpus supplies
`plugins.retrieval_module`.** If your backend's `get()` returns a `source_url` and no
`authoritative_source`, that slot changes from the corpus front door to the document's own
URL. That is the fix. Nothing breaks, but a response's `authoritative_source` may now differ
from what the same call returned before, so a downstream asserting on it should re-check.
`FileBackend` corpora are unaffected — provably, because both keys come from one column.

The fallback tested the ASSEMBLED RESPONSE's slot rather than the record's `source_url`, and
`_envelope()` has already put the front door there. So for any corpus declaring a front door
the test could never be true and the fallback could never fire. A backend honouring the
documented `get()` contract — "Record metadata + body", which nowhere requires
`authoritative_source` — had the front door stamped over a per-document URL sitting in the
same payload: a wrong answer rather than a missing one, with nothing erroring. It bit hardest
on the `api` and `hybrid` archetypes, the ones that ship a `retrieval_module`.

Resolution is now by precedence, read from the record: its own `authoritative_source`, then
its `source_url` **if that is a string**, then the corpus front door (which may be `null`).
The type check is why a non-string `source_url` — a list of mirrors, say, which the protocol
has never forbidden — stays a harmless extra key instead of becoming a `ValidationError`.

`RetrievalBackend.get()`'s contract is unchanged and `authoritative_source` stays optional on
a record. But `source_url` is now load-bearing on the success path, and the protocol
docstring says so: it should be where a reader verifies the official text, not the endpoint
the record was fetched from.

Closes corpus-toolkit#90.

### Added — object-shaped tools declare response convention 1, openly

The six object-shaped tools are annotated `-> ResponseEnvelope` (new,
`corpus_toolkit/mcp/responses.py`) instead of `-> dict[str, Any]`. Their emitted output
schema goes from this, on both SDK majors:

```
get_document  {"additionalProperties": true, "title": "get_documentDictOutput", "type": "object"}
```

to this:

```
get_document  {"additionalProperties": true, "title": "ResponseEnvelope", "type": "object",
               "required": ["corpus", "archetype", "authoritative_source"],
               "properties": {"corpus": {"type": "string"},
                              "archetype": {"type": "string"},
                              "authoritative_source": {"anyOf": [{"type": "string"},
                                                                 {"type": "null"}]}}}
```

`corpus`, `archetype` and `authoritative_source` were in every response body and named by
no declaration, so a conformance harness, a validating client or a release gate could
assert nothing about the convention beyond string-matching prose (corpus-toolkit#15).
`search_corpus` is untouched — it returns a list and is exempt from the convention.

**Response bodies do not change.** The tools still return the same plain dicts; only the
declared type moved. Verified by `tests/test_result_marshalling.py`, which round-trips
every registered tool's real answer through the SDK's own conversion and asserts
whole-payload equality in both halves, on both majors: 314 passed, 10 subtests on
`mcp[cli]>=1.28,<2` (1.28.1) and `>=2,<3` (2.0.0), up from 312 with the two new tests.

**Why this is not v1.24.0 again.** That release declared a TypedDict, which the SDK turns
into a CLOSED pydantic model: it rejected the documented `authoritative_source: null` and
dropped every undeclared key, so `get_document` returned three envelope fields and no
document body while still reporting success (corpus-toolkit#61). The distinction is
closedness, not declaration — a `-> dict[str, Any]` annotation already builds
`RootModel[dict[str, Any]]` and dumps every response through it, so a pydantic model has
been serializing object responses all along. `ResponseEnvelope` sets `extra="allow"`, and
its output was measured against that RootModel's on both majors — same keys, same values —
for keys shadowing `BaseModel` methods and attributes, leading-underscore and dunder keys,
the empty-string key, non-ASCII keys, non-JSON values, falsy values and deep nesting.

**Key order in structured content changes for one tool.** `model_dump` emits declared
fields before extras, so `resolve_citation` — which merges `**self._envelope()` last — goes
from `['citation','matches','unresolved','corpus',…]` to
`['corpus','archetype','authoritative_source','citation',…]`. JSON objects are unordered,
the content blocks are built from the raw return value and do not move, and every
round-trip test compares mappings — so nothing can observe it. Recorded because the first
draft of this entry called the output byte-identical, which was a stronger claim than the
measurement supported.

Both v1.24.0 failure modes are re-tested directly and pass: a payload carrying
`authoritative_source: null` round-trips as null through every object tool, and
`get_document`'s body survives in both the structured content and the content blocks. The
gate was also re-armed adversarially — re-applying `daff198`'s `ObjectResponse` TypedDict
on top of this change still turns `tests/test_result_marshalling.py` red with
`get_document: keys dropped at serialization: ['body', 'citation', ...]` on both majors.

**One behaviour change, and it can only fire on a non-conforming response.** The three
fields are declared required (and `authoritative_source` nullable with no default), so a
response that omits one is now a `ValidationError` rather than a quietly non-conforming
answer. Every built-in path builds the envelope in `CorpusFramework._envelope()` and
cannot hit this; a corpus supplying its own `plugins.retrieval_module` can — see
MIGRATION.md.

`.github/scripts/contract_smoke.py` gained the matching assertion at step 8: any tool
whose declared schema describes properties at all must name the three. Extension tools
annotated bare `-> dict` declare no schema and are out of scope there, which is
corpus-toolkit#96 and a separate fix.

## v1.26.1 — 2026-08-19

### Fixed — **v1.25.0 and v1.26.0 cannot build a corpus image; take this one**

**If you are pinned to v1.25.0 or v1.26.0, your corpus image build is failing right now.**
Bump the pin. There is no config workaround, and rolling back to v1.24.1 also clears it.

v1.25.0 deleted `CorpusFramework.ensure_index` (corpus-toolkit#75). `corpus-template`'s
Dockerfile — and therefore every corpus built from it — bakes its FTS index at image build by
calling exactly that:

```dockerfile
RUN python3 -c "... CorpusFramework(config_mod.load('_meta/corpus.yml')).ensure_index()" && ...
```

So step 7 of 9 fails with `AttributeError: 'CorpusFramework' object has no attribute
'ensure_index'`, the image never builds, and a pull-based deploy loop re-detects the same drift
forever. Measured on the deploy host: six consecutive ERF deploy attempts in one hour with
`deployed=` never advancing, each rebuilding a 1 GB context, starving every other corpus behind
it and contributing materially to the host reaching 100% disk.

The method is restored as a real method delegating to the backend, not a deprecation — a corpus
is entitled to ask its framework to build the index, and deprecating it would only move the same
breakage to a later release. A backend with no FTS index (the API archetype) still raises, but
with a message naming which backend and why.

**How it passed every gate.** A search of `corpus_toolkit/` and `tests/` found no caller, and
that was the whole of the evidence — the callers live in the eight repositories that pin this
one. The release gate checks out `corpus-template` and runs `contract_smoke.py` against it, but
**never runs its Dockerfile**, so the one artifact representing how a corpus actually starts was
sitting in the job's working directory unexecuted. Tracked as corpus-toolkit#100.

Worse, #75 added `assert not hasattr(f, "ensure_index")` — a test pinning the deletion, which
made the regression read as deliberate to anyone reviewing the suite. That assertion is replaced
by one exercising the call a corpus makes.


## v1.26.0 — 2026-08-19

### Every corpus rebuilds its FTS index on this bump — plan the rollout

`SCHEMA_VERSION` goes 2 to 3, so the cached index is discarded and rebuilt. **This is not
the usual pin bump.** What it costs depends on how your corpus ships:

| | |
|---|---|
| baked image (e.g. ERF) | the rebuild happens at **image build** — `deploy.sh <corpus> main --rebuild-image`, ~70s on 76k documents |
| mounted corpus | a stop-warm-start, **~8 minutes** |
| local checkout / CLI | rebuilt silently on the next command |

A pin bump alone is **inert** for a baked corpus: `requirements.txt` is baked into the
image, so merging the bump changes nothing until the image is rebuilt. `deploy.sh`'s own
help has said `--rebuild-image` is "needed after any toolkit release that changes the FTS
cache schema" — this is such a release, and until now that flag appeared nowhere in the
toolkit's docs.

> **CORRECTION (corpus-toolkit#114).** `--rebuild-image` is guarded on a corpus being
> MOUNTED, and none is — `deploy.sh` declares an empty mounted set and prints a notice if
> the flag is passed anyway. An ordinary `deploy.sh <corpus> <ref>` builds the image every
> time, so a baked corpus's index is re-baked without it. Verified on the v1.27.0 wave: ERF
> was rebuilt by the ordinary deploy, no flag. The table row above is right that the rebuild
> happens at image build; only the flag is unnecessary. It becomes necessary again the day a
> corpus is mounted.

Rebuilding under live traffic is unlocked and uses a fixed temp filename, so a concurrent
warm and a live rebuild collide (`disk I/O error`). Rebuild deliberately rather than
letting the first request do it.

### One REQUIRED action, for any corpus whose manifest has empty `sha256` values

`corpus-detect-changes` now exits **1** rather than 0 on a run that recorded no baseline or
checked nothing. A corpus that has never seeded its baselines goes red on its next
scheduled run. That is the point — it was reporting 100% drift as a clean result — and the
remedy is one command, `corpus-detect-changes --record-baseline`, reviewed as a PR. See
MIGRATION.md.

### Changed — an outbound User-Agent string

The sibling-index fetcher identifies itself as `corpus-toolkit/<installed version>` instead
of the literal `corpus-toolkit/1.1`, which had been frozen since v1.1 and wrong for
twenty-four releases (corpus-toolkit#82).

**This is externally visible.** It is the only thing a remote host learns about us on a
sibling-index fetch. A publisher who has allow-listed, rate-limited or logged on the exact
string `corpus-toolkit/1.1` stops matching. Nothing on this platform is known to do so, but
it is the kind of thing an upstream does without telling you, and the contact URL and
`sibling-index-fetch` purpose token are unchanged so anything matching on those still works.

`sources/changes.py`'s `corpus-toolkit-change-detector` — the agent that fetches sources
during change detection — is **unchanged**. It is the token matched against robots.txt
directives, so a host's `Disallow` naming it keeps matching exactly as before.

### Documentation — `authoritative_source` is the corpus's front door

**Nothing mechanical changes and no bump is required for this.** The type stays
`str | None`, no response shape moves, and no validation is added or tightened. What
changes is what the field *means*, which had never been written down.

Response convention 1 in `docs/mcp-interface-contract.md` now states it: the corpus-level
`authoritative_source` names where a reader starts for **this corpus's** official text —
one URL, per corpus — and is not a citation for whatever the response carrying it happens
to describe. Per-answer precision already exists and comes from `get_document`, which
returns the document's own `source_url` in that slot and falls back to the corpus URL only
for a document carrying none.

**What this asks of a corpus**: one spanning several publishers declares its best single
entry point rather than leaving the field unset, and that is correct rather than a
compromise. `executive-regulatory-frameworks` — 1,972 sources across 7 hosts, measured
2026-08-11 — was the one holdout with a *reason*, and this removes it. It is not the last
holdout: `oregon-budget` and `oregon-legislature` are also undeclared, and corpus-toolkit#11
still needs all three before its precondition is met. Neither of those two needed this
settled; each has one dominant host.

The message a corpus sees while the field is unset is reworded to match, in both places it
appears: `corpus-validate-frontmatter`'s warning and `corpus_overview`'s `config_warning`.
Both used to say "set it to the URL where the official text lives", which reads as a
promise that every document sits under that URL — the reading that kept a seven-publisher
corpus from declaring anything at all. A corpus asserting on either string in its own CI
should expect it to have changed. (corpus-toolkit#70)

### Fixed — drift detection could not record a baseline, and a truncated run looked clean

**Read this if your corpus runs `detect-upstream-changes.yml`. Two exit codes change, and
one of them will turn some scheduled runs red on purpose.**

Three defects, one shape: the drift report said things about upstream that were really
facts about the corpus, and said them quietly.

- **`corpus-detect-changes` never wrote the baseline it computed** (#68). The manifest's
  `sha256` was documented as "recorded at last ingest/refresh" and nothing in the toolkit
  ever assigned it, so the only route to one was a per-corpus script reimplementing
  `content_hash` — format inference, volatile normalization, `pdftotext -layout`,
  whitespace normalization, the <200-char raw-byte fallback — where any divergence is
  silent and permanent. oregon-counties (3,447 sources) and oregon-kpm (789) ran their
  whole lifetimes with every `sha256: ''`: everything CHANGED every week, 25 spurious
  issues filed, the rest dropped, run concluded `success`.

  **New: `--record-baseline`.** It writes the freshly computed hash into the manifest group
  files, in the working tree only — the manifest is curated data, so the diff goes through
  review like any other, and nothing is committed or pushed. Bare (`seed`) fills sources
  with **no** recorded baseline and leaves recorded ones alone; `--record-baseline=refresh`
  also replaces recorded baselines, which is you accepting the observed change. A source
  whose fetch failed is never written — a 403 must not overwrite a good baseline. Sources
  are located by id and only their `sha256` value is rewritten; the edit is re-parsed and
  compared before anything is written, and a file that does not verify is left untouched
  and named. Comments, key order, and every other key survive. `--record-baseline` refuses
  to run with `--open-issues`: seeding is not a drift report.

  **Do not seed from frontmatter `source_sha256`.** Different hash, different input. The
  two agree only for image-only scans, where both fall back to raw bytes — so a corpus that
  seeds from frontmatter and spot-checks a scan sees a clean result and gets permanent
  drift on every text-layer PDF, now with a populated "previous" hash that reads as a real
  upstream change.

- **`VOLATILE_PATTERNS` shipped empty with no way for a corpus to add to it** (#66), so
  `normalize_volatile()` was an identity function for every consumer and the guarantee its
  comment describes did not hold. One OARD footer bump (`v2.1.7` → `v2.1.8`) turned all 484
  sources in ERF's `oar` group into drift with zero rule text changed.

  **New: optional `volatile_patterns:` in `_meta/corpus.yml`** — a list of regexes, stripped
  from the raw bytes on the HTML/XML path before hashing. Compiled once at load, and a bad
  one fails there rather than mid-crawl: a bare string, a non-string entry, an empty
  pattern, or an invalid regex is refused by name. **The built-in list stays empty**, so a
  corpus that declares nothing hashes byte-identically to v1.25.0 — shipping "universal"
  defaults would have re-hashed existing sources across the platform in a version bump. A
  declared pattern that matches nothing in a run is reported, because a configured pattern
  doing nothing is the bug this key exists to fix. So is the opposite and worse case: every
  run reports how many bytes each pattern removed and what share of the fetched HTML/XML
  that is, and warns above 10%. A pattern wide enough to swallow the body deletes content
  before hashing — two versions differing only inside it hash identically and can never
  report drift again — and that is measured and stated rather than forbidden, since how
  much of a page is genuinely volatile is a corpus's call to make in a PR.

- **A capped run reported as a clean run, and named a cause it had not checked** (#67). The
  truncation notice went to stderr and the run exited 0; the message asserted an empty
  baseline, which was exactly right for oregon-counties and exactly wrong for ERF, whose
  maintainer checked and found zero. Both runs went green either way.

  Every run now prints a **per-group breakdown** (`oar 484/484, oam 2/173`), capped or not,
  with unseeded counts marked — the one line that separates a template change from a stale
  baseline from real revisions. The capped message describes the shape of the drift and
  reports the **measured** unseeded count instead of guessing, including when it is zero.

**Exit-code changes.** A run now exits 1 when the issue cap truncated the report; when no
in-scope source has a recorded baseline (that run cannot detect drift; `--record-baseline`
is the fix, and a recording run exits 0); when the run's scope came out **empty**, e.g. a
typo'd `--group` that checked 0 sources; and when `--record-baseline` **refused** a rewrite
it could not account for, which in CI was otherwise a green run that recorded nothing.
`--github-output` gains `unseeded=N` and stops reporting `changed=true` on an inert run. Under GitHub Actions both also emit a `::warning`
annotation. An uncapped, seeded run is unchanged: drift is still a signal, not an error, and
isolated fetch failures are still tolerated. `detect-upstream-changes.yml` now runs its
STATUS.md steps with `if: always()`, so a red drift step no longer skips them.

A corpus with a wholly unseeded manifest also stops having issues filed against it — the
first run against a fresh manifest is a seeding operation, and 25 tickets a week whose
"previous sha256" is empty were noise. Seed, review the diff, then let the cron report.

### Fixed — `issuing_body_profile` counted 1% of a corpus and said nothing about the other 99%

**The number moves, a lot. That is the point of this note.** `in_repo` was counted from an
index column populated only for documents under a `scoped: true` content root. Measured on
`executive-regulatory-frameworks` on 2026-08-18: 960 of 75,905 documents, **1.3%**. Its
Department of Environmental Quality reported **53** documents against the **1,929** that
actually carry it — a **97% under-report, ~36×**, and the same order for every large agency,
because an agency's OAR rules are filed under their chapter and no agency directory can
contain them. Nothing about the response said so: the call succeeded and the field was
populated, so a caller comparing agencies got a ranking of *who has a policy directory*.

Two changes, and a corpus needs the first to see the second.

- **A corpus may declare `plugins.issuing_body_slug_field`** — the frontmatter key carrying
  its registry slugs (`agency` on ERF, present on 100% of documents). It wins **where its
  value names a registry entry**; otherwise the path-derived scope slug, which CI already
  validates, keeps the document. That order is deliberate: nothing checks the frontmatter
  field (corpus-toolkit#94), and letting an unchecked value override a checked one means a
  single typo silently REMOVES a correctly-filed document from a count that was previously
  right. **No count can go down because of this release**, and a corpus that declares
  nothing reports exactly the counts it reported before. The path mechanism is not
  deprecated: a corpus genuinely organised by issuing body is served correctly by it.
- **Every success now carries `attribution`**, saying what the count could see — as three
  buckets, not a boolean, because "has a slug" and "is counted for somebody" are different
  questions. `documents_matched_to_a_registry_entry` are the only ones any per-body count
  can include; `documents_naming_no_registry_entry` and `documents_with_no_issuing_body`
  are counted for nobody. `complete: true` means the first bucket is everything; `false`
  means the count is a **lower bound**, with the numbers; `null` means nobody measured — an
  old-shape backend, coverage reported without its counts, or an empty index — which is
  unknown, not none. `in_repo` for a body with nothing held says which nothing it means:
  the old "no documents ingested for this issuing body yet" is now reserved for a corpus
  where everything reaches a count.

**Expect `complete: false` on ERF, and that is the honest answer.** 37,992 of its 75,905
documents (50.05%) carry `agency: statewide` (37,991) or `agency: external` (1) — values the
registry does not contain. From the toolkit those are indistinguishable from a typo, so they
are reported as counted-for-nobody rather than assumed deliberate. corpus-toolkit#94 adds the
sentinel declaration that lets a corpus say which values mean "no issuing body", after which
ERF reports complete.

**Contract stays v1** — additive fields, `in_repo`'s own shape unchanged,
`docs/mcp-interface-contract.md` updated in the same change. **The FTS schema version is
bumped to 3**, so every corpus rebuilds its `_meta/.cache` index once; a baked image needs
`deploy.sh … --rebuild-image` (see MIGRATION), because without the rebuild the old values
keep being served from a cache nothing else would invalidate.

> **CORRECTION (corpus-toolkit#114):** the rebuild is real, but `--rebuild-image` is not
> needed for it — an ordinary deploy builds the image. See the v1.26.0 correction earlier in
> this entry, and the annotations in `MIGRATION.md` under corpus-toolkit#114.

`RetrievalBackend.holdings_for(slug)` now returns `{"counts": ..., "coverage": ...}`. A
corpus-supplied backend still returning v1.25.0's bare `{content_mode: count}` keeps
working unchanged and reports coverage `null`. (corpus-toolkit#71)

Known gap, tracked as corpus-toolkit#94: nothing checks that a declared slug value names a
registry entry. It can no longer shrink a count — an unregistered value never overrides a
validated path — but for a document no directory attributes, a typo still lands in
`documents_naming_no_registry_entry` and is counted for no body. Live on ERF today at one
document (`agency: external`), alongside 37,991 deliberate `statewide`.

### Internal — what a client RECEIVES is now asserted, for every tool

**Nothing about a corpus's behaviour changes and no bump is required for this.** No
response shape moves, no annotation changes, no validation is added or tightened. It is
test and release-gate coverage, plus two functions on the SDK compat seam.

Every assertion this repo made about a tool — in `tests/`, in the release gate, everywhere
— went through `_sdk.call_tool`, which passes `convert_result=False` and therefore sees the
tool's raw Python return value rather than the response a client is sent. That is
deliberate and stays: the gate asserts that an external graph neighbour comes back
`{citation, external: true}`, and asserting that through the SDK's marshalling would test
the SDK. The gap was that nothing asserted the marshalling either — which is how v1.24.0
shipped an output schema that dropped every document body on the way out, reported success
doing it, and passed the `corpus-end-to-end` gate green (corpus-toolkit#61, #63).

Added, without flipping that flag, so behaviour and marshalling stay separately pinned and
a failure says which one broke:

- `tests/test_result_marshalling.py` round-trips EVERY registered tool's real answer, from
  a real corpus on disk, through the SDK's own conversion and asserts whole-payload
  equality in both halves of the response — the content blocks a client renders and the
  structured content it parses. It covers what `tests/test_output_schemas.py` (which pins
  response convention 1 on the six object-shaped tools) structurally cannot: `search_corpus`,
  whose list answer takes a different conversion path entirely — one content block per hit,
  wrapped as `{"result": [...]}` — and the `tools_module` extension tools a hybrid or api
  corpus registers, which nothing reached at all. Its fixtures declare an
  `issuing_body_registry` so `issuing_body_profile` — config-gated, one of the six tools
  v1.24.0 annotated, and previously round-tripped by nothing anywhere — is actually served,
  and its coverage guard fires in both directions so a listed-but-unregistered tool cannot
  read as covered.
- Step 8 of `.github/scripts/contract_smoke.py` does the same against the corpus the gate
  already builds, on the same calls it already makes, including the hybrid extension tool.
  It also pushes `authoritative_source: null` through each object tool's own converter,
  which is the other half of what #61 broke. Both round trips treat "no structured content"
  as legitimate only when the tool DECLARED no output schema; declaring one and serializing
  nothing is reported as the regression it is.
- `_sdk.serialized_result()` returns both halves of a conversion, `_sdk.tools_by_name()`
  returns the registered tool objects, `_sdk.declares_list_result()` answers whether a tool
  declares the SDK's list wrapper (so a caller keys on the declared shape rather than on a
  tool's name), and `structured_result()` is now the narrow form of the first. A third result shape the seam did not know about is handled: on mcp 1.x a tool
  with no declared output schema converts to a bare list of blocks rather than a
  `(blocks, structured)` tuple. Every extension tool on the platform is in that state, which
  is corpus-toolkit#96.

Verified by re-applying v1.24.0's `TypedDict` annotation: the new coverage goes red on both
SDK majors, naming each dropped key and each rejected null, while the existing behaviour
assertions stay green — the exact green that shipped the incident.

## v1.25.0 — 2026-08-11

### One behaviour change on the serve path, then fixes

**Read this if your corpus sets `plugins.semantic_search_module`.** The shared semantic
module now resolves its embeddings artifact from `config.root`, not from the process's
working directory. In the containers those are the same path (WORKDIR is the repo root),
and `CORPUS_SEMANTIC_DIR` still overrides both, so a normal deployment is unaffected — but
it is the code path every semantic query runs, so rebuild deliberately rather than letting
it ride along on an unrelated image build. A corpus that builds its artifact with
`--out` still needs `CORPUS_SEMANTIC_DIR` set at serve time; that was true before and has
not changed.

Nothing else changes for a corpus. No `_meta/corpus.yml` edits, no schema change, no MCP
contract change. The four items below came out of an architecture review of the retrieval
and plugin seams (corpus-toolkit#73, #74, #75).

### Fixed

- **Citation schemes silently vanished on a second `CorpusFramework` over one corpus**
  (#73). `load_module` caches a corpus's citation module, so the second construction re-ran
  none of its top-level `register_scheme` calls and collected nothing — then fell back to a
  process-wide list the collector had deliberately bypassed, which was therefore empty.
  `resolve_citation` answered *"no citation scheme recognized this format"* about a corpus
  that recognizes it perfectly well, reported `schemes_attempted: []`, and skipped sibling
  resolution entirely — so a sibling citation came back `unresolved` with no
  `sibling_unavailable` marker. That is "could not check" served as "not there".

  **No deployed server hit this**: `server.py` builds one framework per process. It was
  reachable from a corpus's own `tools_module`, a CLI, or any multi-corpus process.

- **The semantic seam had no per-corpus state** (#74). The plugin contract passed no
  corpus, so the module read `Path.cwd()` for its artifact path and kept its loaded index in
  a module global — one installed module object shared by every framework in the process.
  A server started outside the repo root served keyword-only while reporting healthy, and
  two corpora in one process shared whichever index loaded first. The builder never had this
  problem (`semantic/build.py` has always written to `cfg.root/_meta/embeddings`), so the two
  halves of one artifact disagreed about where it lives.

- **`corpus_toolkit.semantic.search.selftest()` crashed** and had for some time. Its
  synthetic fixture was a 5-tuple while the loader had grown to 6 when `rank_chunks` added
  `rows`, so two of its four checks had not executed since — including the one guarding the
  degrade path `backends.py` calls with no `try`/`except`. It was written to run without the
  artifact specifically so CI could run it, and CI never called it. It does now, and `numpy`
  joins the `test` extra so the check runs rather than skipping.

### Added

- **`RetrievalBackend.holdings_for(slug)`** (#75) — optional, and the only optional member
  of the protocol. `issuing_body_profile` used to run raw SQL against `FileBackend`'s `docs`
  table through `ensure_index()`, so the tool was unavailable to any other backend **at any
  price**, and three separate guards existed to keep that from surfacing as a crash. A
  corpus-supplied backend can now serve the tool by implementing one documented method; the
  startup message says so when it does not. `FileBackend` implements it, so a
  document-archetype corpus does nothing.

- **`plugins.load_module(..., force=True)`** — re-executes a module already in
  `sys.modules`, for the case where the import *is* the effect. Keyword-only and off by
  default; only the citation-scheme collector passes it.

- **`corpus_toolkit.semantic.search.make(config)`** — the per-corpus factory
  `CorpusFramework` now prefers. A semantic module without it is duck-typed exactly as
  before.

### Internal

- `extract_section` is a module function in `backends.py`. `CorpusFramework._extract_section`
  called it as `FileBackend._extract_section(self, ...)` — an unbound method of an unrelated
  class handed a `CorpusFramework` as `self`, which held only while the body ignored `self`.
  Both classes keep the name.
- `DOC_*` column constants for `_doc_row`, and the existing `KW_*` applied to the
  `_doc_meta_row` readers that were still positional. `tests/test_row_offsets.py` executes
  the real queries and asserts each constant lands on the column it names, so a reordered
  `SELECT` fails there instead of serving a document with its citation in the `title` field.
- `REQUIRED_BACKEND_METHODS` moved next to the protocol it restates.
- First tests for `issuing_body_profile` — `issuing_body_registry` previously appeared
  nowhere in `tests/`.

Suite: 205 tests → 231.

## v1.24.1 — 2026-08-04

### Fixed — **v1.24.0 is broken; take this one**

**If you are pinned to v1.24.0, every object-shaped tool on your corpus is failing right
now.** Bump to v1.24.1 and rebuild the image; there is no config workaround, and rolling
back the pin to v1.23.x also clears it. A pin-bump PR should have been opened against your
corpus automatically — merging it is not enough on its own, the image must rebuild.

v1.24.0 declared a `TypedDict` output schema on the six object-shaped tools
(`get_document`, `resolve_citation`, `graph_neighbors`, `corpus_overview`,
`authority_chain`, `issuing_body_profile`). That made the SDK serialize every response
through a pydantic model, which broke two things at once (corpus-toolkit#61):

- **`authoritative_source: null` was rejected.** It is a documented value for a corpus
  that declares no source, so `corpus_overview`, `resolve_citation` and unknown-id
  `get_document` returned a hard `ValidationError` instead of a response.
- **Document bodies were dropped.** Keys the schema did not declare were discarded on the
  way out, so `get_document` returned its three envelope fields and no content —
  **silently**, with the call still reporting success. This is the dangerous half: an
  agent gets a well-formed answer containing nothing.

`search_corpus` was never affected (it returns a list and was deliberately left alone),
which is also the proof that no corpus content was lost — the failure was entirely in
response serialization.

Object tools now return `dict[str, Any]`: still a real output schema, but one that permits
`null` and strips nothing. Field-level validation of response convention 1 is reopened as
corpus-toolkit#15, and `docs/mcp-interface-contract.md` now records why the obvious
implementation is the one that must not be used.

## v1.24.0 — 2026-08-04

**Rebuild corpus images to pick this up.** The serve path changed: `server.py` now serves
the app it verified rather than letting the SDK build a second one. Behaviour is unchanged
for a server started without `--allowed-origin` — same uvicorn options, and
`forwarded_allow_ips` still defaults from the `FORWARDED_ALLOW_IPS` environment variable —
but it is the code path every corpus runs, so it wants a deliberate rollout rather than
riding along on the next unrelated rebuild.

Nothing here is breaking. No config change is required by any corpus.

### Added

- **CORS** via `--allowed-origin` (repeatable), so a browser MCP client can complete the
  handshake at all. Exposes `mcp-session-id`, without which the preflight passes,
  `initialize` returns 200, and the client dies on `Missing session ID` (#37).
- **`corpus-detect-changes --check-robots`** — report each source host's robots.txt
  position, including hosts that permit our agent while blocking named AI crawlers.
  Reports only; nothing blocks a fetch (#29). Found on its first run:
  `www.yamhillcounty.gov` carries `Content-Signal: ai-train=no` and already supplies five
  documents to oregon-collective-bargaining.
- **Output schemas** on the six object-shaped tools, so response convention 1's three
  fields are visible to schema-driven validation instead of only present in the JSON text
  (#15). Extras are still permitted — a schema that constrained each tool's payload would
  break every corpus.
- **`bump_pins.py`** — move every toolkit pin in a corpus, and `--check` to detect pins
  that disagree. Measured across 10 repos: 126 pin sites, six toolkit versions live at
  once, and one repo running two versions inside one `ci.yml` (#9). A `propagate-pin`
  workflow opens the bump PRs, and needs a `CORPUS_PIN_TOKEN` secret to do anything.
- **`corpus-build-semantic-index`** — the semantic arm was the only CLI without a console
  entry point, which also kept it outside the `entrypoints` CI job (#41).
- **`check-links` gains `exclude-urls`** for hosts quoted inside mirrored third-party text,
  where the link belongs to the source document and cannot be corrected (#51).

### Fixed

- `BIG_DOC_BYTES` was defined twice, 1,200 bytes apart, and `framework.py` shadowed its own
  import of it (#52).
- Drift issue creation discarded every `gh` failure. 618 creations failed silently because
  the `source-change` label did not exist — a hard dependency of `--label` that nothing
  created (#53). Now creates the label, reports failures, and caps a run at 25.
- **`pyproject` version was five releases stale** (1.18.0 against tag v1.23.0), so an
  install reported a version it was not. Now gated: a tag whose version disagrees is
  deleted (#41).

### Documentation

CHANGELOG.md now exists; MIGRATION.md covers v1.9.0–v1.23.0; `docs/semantic.md` documents
~730 LOC that had none; `AGENTS.md` states plainly that nothing enforces robots.txt.

## v1.23.0 — 2026-08-03

`_sdk` spans the **client** side of the mcp 1.x/2.x break, not just the server side.

Six client-side breaks between majors — entry-point name, signature, which httpx it wants,
the arity it yields, and two silently renamed model fields. corpus-gateway crash-looped
four times discovering them one at a time. `open_client_streams`, `tool_input_schema` and
`result_is_error` now hide all six (#49).

## v1.22.0 — 2026-08-02

M4 integrity: `corpus-verify-extraction`, `source_data_file` provenance, fetch-failure
tolerance in `corpus-detect-changes`, and `corpus-verify` — the one tool that writes
`last_verified`/`verified_by`, which until then nothing on the platform could set.

## v1.21.0 — 2026-08-02

**Serve the inside of big documents.** `### ` subsections, chunk paging, chunk-aware search
hits. Before this, `get_document` on a 900 KB body was a glance-or-everything binary.

Corpora with anchored large documents need **at least this version** for those anchors to
be addressable at all — below it, `part=` cannot reach a subsection.

## v1.20.1 — 2026-08-02

`viz` slot guard requires a letter, so a bare `______` is treated as content.

## v1.20.0 — 2026-08-02

`corpus_toolkit.viz`: the shared chart chrome (M5-A).

## v1.19.0 — 2026-08-01

**Possibly breaking.** Archetype is enforced; `toolkit-ref` becomes required on the
reusable workflows. Also: status in index rows, multi-scheme matching, and per-corpus
`schema.doc_types` — a new instrument family no longer costs a toolkit release plus an
org-wide pin bump (#40).

## v1.18.0 — 2026-08-01

Declare `numpy` as the semantic extra, and say why the loader failed instead of degrading
silently.

## v1.17.0 — 2026-08-01

`corpus_toolkit.semantic`: semantic search any corpus can enable.

## v1.16.0 — 2026-08-01

`corpus_toolkit.site`: the shared landing-page shell, replacing eight copies of the same
chrome and the same cross-corpus contracts.

## v1.15.0 — 2026-08-01

Scheme-bug guard: a candidate id that is unresolvable by construction is reported as a
scheme bug rather than as a missing document. The two mean opposite things to a curator.

## v1.14.0 — 2026-08-01

`authority_chain` walks the relations a corpus declares, rather than a hardcoded set.

## v1.13.0 — 2026-07-31

The `performance_report` doc_type.

## v1.12.0 — 2026-07-30

The `federal_instrument` doc_type.

## v1.11.0 — 2026-07-30

Serve corpus-specific frontmatter on `get_document` (`extra_document_fields`).

## v1.10.0 — 2026-07-30

The `audit_report` doc_type.

## v1.9.0 — 2026-07-29

Contentless FTS5. The `fts` table no longer stores text, so reading its columns returns
NULL instead of raising — tests that inspected `fts.body` were asserting on an
implementation detail.

## v1.8.0 and earlier

See `MIGRATION.md`, which covers v1.0.3 through v1.8.0 with full upgrade notes.
