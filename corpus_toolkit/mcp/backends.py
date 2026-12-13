"""Retrieval backends — the seam between the MCP tools and where content lives.

WHY THIS EXISTS. Until now `CorpusFramework` called `sqlite3` and `Path.read_text()`
inline, so every tool assumed markdown files on disk. That is correct for the document
archetype and fatal for anything else: an API-backed corpus (Phase 5,
`oregon-legislature`) has no content files at all, and six of the seven tools would
return an EMPTY corpus rather than an error — a silent wrong answer, not a loud one.

The alternative considered and rejected was a parallel `ApiFramework` implementing the
same method names. Two implementations of one surface drift within a release, and then
two corpora disagree about response shape — destroying the single property the whole
franchise depends on: that one client config works against every server.

CONTRACT NOTE. `FileBackend` began as a PURE REFACTOR: its method bodies were moved
verbatim from `CorpusFramework`, not rewritten. That is still the rule for retrieval
semantics — ranking in particular. The FTS schema is load-bearing in ways that are easy
to miss, so it changes only deliberately and with the reason written down (see
CONTENTLESS FTS below).

A backend owns RETRIEVAL only. Citation schemes, the authority graph, the disclaimer and
response assembly stay in `CorpusFramework`: those are corpus-shaped concerns, not
storage-shaped ones, and duplicating them per backend is how the shapes drift.

CONTENTLESS FTS (corpus-toolkit#17). The `fts` table is declared `content=''`, so FTS5
tokenizes each document but does NOT keep a copy of the text. Measured on
executive-regulatory-frameworks: that copy was `fts_content` = 304 MiB of a 437 MiB
index, duplicating text that already exists in the working tree.

Three consequences, all of them silent if you do not know to look for them — the reason
this note is long:

  * READING AN FTS COLUMN RETURNS NULL. `SELECT f.id FROM fts f` yields None, so the old
    `JOIN docs d ON d.id = f.id` matched NOTHING rather than failing. Every join is now on
    `rowid`, which is why the build inserts into `fts` with the rowid `docs` just assigned
    instead of letting FTS5 pick its own.
  * `snippet()` RETURNS NULL, not an error. Excerpts are therefore built in Python from
    the document on disk — see `make_excerpt` — and only for the rows actually returned,
    which is strictly less work than the old query did for the whole candidate pool.
  * `columnsize=0` WOULD save a further 1.1 MiB and is NOT used. It requires an explicit
    rowid (fine, we now have one) but it also drops the per-column token counts that
    `bm25()` normalizes by, which CHANGES RANKING. Verified on sqlite 3.45.1: identical
    corpus, bm25 went from -1.633e-06 to -2.34e-06. 1.1 MiB is not worth moving results.

`bm25()` itself is unaffected by `content=''` — verified byte-identical scores — so
ranking is preserved. Only excerpt TEXT changes.
"""
from __future__ import annotations

import re
import sqlite3
import subprocess
from pathlib import Path
from typing import Protocol, runtime_checkable

from .seedlist import SeedStubs, share as _share
from ..repo import content_files, extract_fulltext, parse_frontmatter, repo_state

# THE one definition. `framework` re-exports it by importing this name; nothing else may
# redefine it (corpus-toolkit#52 — it was defined twice, 1,200 bytes apart, for months).
#
# Corpora that need to agree with the server about what counts as "big" -- to decide which
# documents get `### ` anchors, say -- should import THIS rather than re-declare a literal:
#     from corpus_toolkit.mcp.backends import BIG_DOC_BYTES
BIG_DOC_BYTES = 50 * 1024

# Bumped whenever the shape of the cache db changes. Checked ALONGSIDE the content state
# key, because the two answer different questions: the state key says "is this index built
# from the current corpus", and it is completely blind to "was this index built by code that
# agrees with me about the schema". Without this, upgrading the toolkit under an existing
# cache leaves a valid-looking index whose `docs` table lacks a column the new queries
# select -- an OperationalError on the first request, on every deployed server at once.
# 3: `issuing_body_slug` is now the RESOLVED registry slug (declared frontmatter field
# first, path-derived scope slug as the fallback — config.registry_slug_for), where it used
# to be path-derived only. Same column, different values, so an index built by older code
# is not wrong-shaped but wrong-valued: it would keep serving the 97% under-count of
# corpus-toolkit#71 until something else happened to invalidate it. Bumping forces the
# rebuild that makes the fix take effect.
# 4: same column, different values again (corpus-toolkit#94). A corpus declaring
# `plugins.issuing_body_slug_sentinels` now resolves a sentinel-carrying document to the
# sentinel rather than falling through to its directory's slug, so a document under
# `agencies/<slug>/` declaring `agency: statewide` moves from `<slug>` to `statewide`. An
# index built by older code is not wrong-shaped but wrong-valued, and would keep attributing
# those documents to a body the corpus says they do not belong to. A corpus that declares no
# sentinels indexes identically to 3 — the bump costs it one rebuild and changes nothing.
#
# 5: a new `jurisdiction` column (corpus-toolkit#210), so `corpus_overview` can report the
# jurisdictions the documents actually carry. Purely additive, but a reader of the new column
# against an index without it raises, so the version moves: one rebuild, no changed values.
# The same unreleased version also adds the `doc_tags` table (corpus-toolkit#211): one row per
# (document, tag), so `search_corpus(tags=...)` matches a WHOLE tag rather than a word in the
# FTS `tags` column, where a word match would let `air-quality` satisfy a filter on `air`.
SCHEMA_VERSION = 5

# `content_mode` value of a stub document (corpus-toolkit#213, ADR-0017).
STUB_MODE = "stub"
STUB_NOTE = ("this instrument exists but is not public, or its official source cannot be "
             "fetched; no text is mirrored. This is NOT evidence the instrument says "
             "nothing on a topic -- see stub_reason and the official source.")

# What FTS5's own tokenizer would treat as a word, near enough for locating matches. Kept
# identical to the pattern the query side uses so a term that can MATCH can also be found
# in the text for highlighting.
_WORD = re.compile(r"[\w.\-]+")

# Column offsets into the tuples _fts_rows() returns. Named because the previous positional
# reads (r[1] for the snippet, r[7] for bm25) had to be found and re-counted by hand every
# time the SELECT changed -- and one of them, `snippet(fts, 5, ...)`, addressed a column by
# index too, which the module docstring used to carry a standing warning about.
#
# _doc_meta_row() selects the SAME six columns in the same order, so KW_ID..KW_PATH address
# it as well. It used to be read as mr[0], mr[1], mr[3] ... in the very branch below where
# the fts row beside it was already named -- the hazard these constants exist to remove,
# applied to one of the two readers.
KW_ID, KW_TITLE, KW_CITATION, KW_DOCTYPE, KW_ISSUER, KW_PATH, KW_BM25 = range(7)
# Two more columns that only an `_fts_rows` tuple has: the FTS rowid (to count matched
# terms), and None for a document that holds EVERY query word, or `(matched, total)` for
# one reached by the fallback below. `total` counts the words that are not stop words.
KW_ROWID, KW_MATCH = 7, 8
# Index 6 of a `_doc_meta_row` tuple, which has no bm25 column -- these two share a
# position and NOTHING ELSE. Named separately so a reader of the semantic branch cannot
# mistake one row shape for the other.
META_SLUG = 6
META_JURISDICTION = 7
# How many candidates the semantic ranker is asked for when a jurisdiction or tag filter
# will thin them afterwards (corpus-toolkit#211).
SEMANTIC_FILTER_POOL = 200

# Words the question fallback does not search for (corpus-toolkit, plain-language queries).
# FTS5 has no stop list, so a question's "what is the ... for a" was an AND term every
# document had to hold. Only articles, prepositions, conjunctions, pronouns, auxiliary
# verbs and wh-words are listed. The words that carry legal meaning -- may, shall, must,
# not, no, any, all, except, unless, other, such, only, each -- are NOT: dropping "not"
# turns "may not" into "may", and bm25's IDF already gives a word in most documents a
# near-zero weight, so keeping them costs rows touched, not ranking. The list applies to
# the fallback only; the exact (all words) query is built from every word, as it always was.
_STOP_WORDS = frozenset(
    "a an the and or of to in on at by for from with into about as is are was were be been "
    "being am do does did has have had it its this that these those there their them they "
    "he she we you i me my your our us what which who whom whose when where why how will "
    "would can could if than then so but also".split())

# Column offsets into the tuple _doc_row() returns -- a DIFFERENT and wider projection than
# the one above, in a different order, and the only one `get()` reads. Twelve positional
# indices spread over sixty lines, with r[6] appearing twice under two different meanings
# (source_url, and authoritative_source derived from it) and r[11] deciding the big-document
# branch. Nothing that reads like `r[11] > BIG_DOC_BYTES` should have to be counted out on
# fingers to be reviewed.
(DOC_ID, DOC_PATH, DOC_DOCTYPE, DOC_CITATION, DOC_TITLE, DOC_STATUS, DOC_SOURCE_URL,
 DOC_RETRIEVED, DOC_EFFECTIVE, DOC_CONTENT_MODE, DOC_EXCEPTION, DOC_SIZE) = range(12)


def _stem_match(token: str, term: str) -> bool:
    """Would FTS5's porter tokenizer plausibly have matched these?

    APPROXIMATE, and only ever used to decide what to put brackets around -- never to
    decide what is a hit. FTS5 already decided that; this function's worst failure is an
    excerpt that fails to bracket a word, or brackets one word too many.

    Reimplementing porter here to be exact was the alternative. It is ~200 lines to make
    the highlighting in an excerpt marginally better, and it would then have to track
    whatever tokenizer a corpus configured. Not worth it: accept an approximation and say
    so.

    Known and accepted: it is LOOSE on long words. "information"/"informant" share seven
    of nine characters and are treated as a match though porter keeps them distinct. The
    result is one extra pair of brackets in an excerpt. Tightening the tolerance would
    start missing real matches like "governed"/"governing", which is the worse trade.
    """
    a, b = token.lower(), term.lower()
    if a == b:
        return True
    n = min(len(a), len(b))
    if n < 4:                       # short words: exact or nothing, else "cat" hits "car"
        return False
    common = 0
    for x, y in zip(a, b):
        if x != y:
            break
        common += 1
    # Agree on everything but a suffix or two -- "governing"/"governs" share 6 of 7.
    return common >= 4 and common >= n - 2


def extract_section(body: str, heading: str):
    """The text under a `## <heading>`, up to the next `## `, or None.

    A MODULE FUNCTION, not a method, because it reads nothing off an instance. It was a
    FileBackend method, and `CorpusFramework._extract_section` called it as
    `FileBackend._extract_section(self, body, heading)` — passing a CorpusFramework as
    `self` to an unbound method of an unrelated class. That works only for exactly as long
    as the body ignores `self`, so the first line added here that touches `self.config`
    would break a caller in another module with no static or runtime signal beforehand.
    `make_excerpt` beside it was already a module function for the same reason.
    """
    m = re.search(rf"^## {re.escape(heading)}\s*$(.*?)(?=^## |\Z)", body, re.M | re.S)
    return m.group(1).strip() if m else None


def make_excerpt(text: str, terms: list[str], *, width: int = 24,
                 open_mark: str = "[", close_mark: str = "]",
                 ellipsis: str = " … ") -> str:
    """A search excerpt: the `width`-token window of `text` densest in `terms`.

    Replaces `snippet(fts, 5, '[', ']', ' … ', 24)`, which returns NULL on a contentless
    table. Deliberately NOT byte-identical to it -- SQLite's exact windowing was never the
    contract, and asserting it would freeze an implementation detail of one tokenizer.

    Falls back to the head of the text when nothing matches, which happens legitimately:
    a document can be a hit on its title, citation or tags columns and contain no query
    term in its body at all.
    """
    if not text:
        return ""
    toks = list(_WORD.finditer(text))
    if not toks:
        return text[:200].strip()
    # `_WORD` accepts '.' and '-' so citations tokenize whole ("192.355", "137-090-0000").
    # The cost is that sentence-final punctuation rides along, which both inflates the
    # length comparison in _stem_match ("governed." vs "governing" fails where "governed"
    # passes) and would end up inside the brackets. Strip it once, use the core for both.
    cores = [t.group(0).rstrip(".-") or t.group(0) for t in toks]
    hit = [any(_stem_match(c, q) for q in terms) for c in cores]

    start = 0
    if any(hit):
        # Densest window, earliest on a tie. A rolling count rather than re-summing each
        # window: bodies here run to thousands of tokens.
        run = sum(hit[:width])
        best = run
        for i in range(1, max(1, len(toks) - width + 1)):
            run += hit[i + width - 1] if i + width - 1 < len(toks) else 0
            run -= hit[i - 1]
            if run > best:
                best, start = run, i
    end = min(len(toks), start + width)

    # Slice from the ORIGINAL text between token spans, so punctuation and spacing survive
    # instead of being rebuilt from a word list.
    out, cur = [], toks[start].start()
    for j in range(start, end):
        t = toks[j]
        word = t.group(0)
        out.append(text[cur:t.start()])
        if hit[j]:
            trail = word[len(cores[j]):]
            out.append(f"{open_mark}{cores[j]}{close_mark}{trail}")
        else:
            out.append(word)
        cur = t.end()

    body = " ".join("".join(out).split())
    return (("" if start == 0 else ellipsis) + body
            + ("" if end >= len(toks) else ellipsis))


@runtime_checkable
class RetrievalBackend(Protocol):
    """What a corpus must do for the MCP tools to work.

    Deliberately small: everything here is something an OData proxy can also implement.
    Anything file-specific (an FTS connection, a filesystem path) stays private to
    FileBackend and never reaches this protocol.
    """

    name: str

    def search(self, query: str, *, doc_type: str | None = None,
               issuing_body: str | None = None, limit: int = 10,
               mode: str = "hybrid") -> list[dict]:
        """Ranked hits: {id, title, citation, doc_type, issuing_body, path, snippet}.

        A backend MAY also accept keyword-only `jurisdiction: str | None = None` and
        `tags: list[str] | None = None` (corpus-toolkit#211), under the same rules as
        `issuing_body_slug` below: detected from the signature, `**kwargs` does not count,
        and a backend that does not name them is never asked -- a filtered search against
        it answers with one `no_hits` record carrying `filters_unsupported`. They must hold
        on every ranker the backend fuses, not only the keyword one.

        `issuing_body` filters on the FREE-TEXT frontmatter field, which is what it has
        always meant and what it still means.

        TWO COLUMNS, TWO PARAMETERS (corpus-toolkit#131). A backend MAY additionally
        accept a keyword-only `issuing_body_slug: str | None = None` and filter on the
        RESOLVED registry slug -- `config.registry_slug_for`'s answer, the same identity
        `documents_for_slug` and `issuing_body_profile` take. The two filters are separate
        parameters rather than one overloaded one because they are separate questions: a
        free-text descriptor names a sub-unit ("DAS Enterprise Information Strategy and
        Policy Division"), a slug names a registry entry, and only the caller knows which
        it holds.

        OPTIONAL, AND DETECTED FROM THE SIGNATURE. `CorpusFramework.search_corpus` passes
        the keyword only to a `search` whose signature NAMES it, so an adapter written
        before this existed keeps working untouched, and its frontmatter answer is
        reported as a frontmatter answer rather than relabelled a slug answer. `**kwargs`
        does not count as accepting it: a backend that swallows the keyword returns an
        unfiltered result, and an unfiltered result labelled "filtered by slug" is a wrong
        answer rather than a missing one.
        """
        ...

    def get(self, doc_id: str, *, part: str = "auto") -> dict:
        """Record metadata + body, or {"error": ...}.

        `authoritative_source` is OPTIONAL and `source_url` is LOAD-BEARING. On the success
        path `CorpusFramework.get_document` resolves response convention 1's
        `authoritative_source` by precedence — the record's own `authoritative_source`, then
        its `source_url` if that is a string, then the corpus front door (corpus-toolkit#90).
        The optionality is deliberate and is why the rule lives in the framework: a backend
        that forgets the field still gets a correct response.

        So `source_url` should be **where a reader verifies the official text**, not the
        endpoint this backend fetched the record from. For an `api` or `hybrid` corpus those
        can differ, and an authenticated JSON endpoint sitting in this key is what the
        response will cite. Keep the fetch endpoint under a key of your own.

        A non-string `source_url` is declined rather than promoted, so it cannot break the
        call — it just will not be used.
        """
        ...

    def exists(self, doc_id: str) -> dict | None:
        """Cheap existence probe: {id, title, doc_type} or None.

        Separate from get() because resolve_citation only needs to know a document is
        real. For a file corpus that is one indexed SELECT; for a live API it is the
        difference between a key lookup and fetching a whole record."""
        ...

    def overview(self) -> dict:
        """Backend-shaped facts for corpus_overview: counts, commit/source stamp."""
        ...

    def health(self) -> dict:
        """{reachable: bool, checked_at: str|None, detail: str}.

        In the protocol because a file corpus is trivially reachable and a remote one is
        not — and 'could not check' must never be served as 'not there'."""
        ...

    # ---------- optional ----------

    def holdings_for(self, slug: str, con=None) -> dict:
        """What this corpus holds for one issuing-body slug, AND how much of the corpus
        that answer could see:

            {"counts":   {content_mode: count},   # what is held for this slug
             "coverage": {"documents": int,       # documents in the corpus
                          "in_registry": int,     # ...whose slug names a registry entry
                          "declared_no_body": int,    # ...carrying a declared sentinel
                          "no_registry_entry": int,   # ...whose slug names nothing there
                          "unattributed": int,    # ...carrying no slug at all
                          "basis": str}}          # how attribution was derived

        `coverage` is what makes the count readable. A count taken from a column populated
        for 1.3% of the corpus looks exactly like a count taken from a complete one, which
        is how `issuing_body_profile` served a 97% under-report as a confident number
        (corpus-toolkit#71). Only `in_registry` documents can be counted for a body; the
        other two buckets are counted for NO body, and when either is non-zero every
        per-body count is a lower bound.

        FOUR BUCKETS BECAUSE "HAS A SLUG" IS NOT "IS COUNTED SOMEWHERE", AND "COUNTED FOR
        NOBODY" IS NOT "UNEXPLAINED". On ERF 37,992 documents carry a value the registry
        does not contain: 37,991 deliberate `statewide` and one typo. Reporting those as
        attributed would rebuild the confident wrong number this method exists to stop
        serving; reporting them all as unexplained told a corpus that had done everything
        right that its counts were lower bounds forever. So a corpus declares which values
        mean "attributed to no body" (`plugins.issuing_body_slug_sentinels`) and those land
        in `declared_no_body` — resolved, not a gap (corpus-toolkit#94).

        `declared_no_body` IS REQUIRED ONLY OF A BACKEND WHOSE CORPUS DECLARES SENTINELS.
        A backend that omits it there has classified every sentinel document as
        `no_registry_entry`, so its split is not incomplete but WRONG, and
        `CorpusFramework._holdings` reports coverage as unknown rather than reading it as a
        measurement. Where no sentinels are declared the key may be omitted and is taken as
        zero, so a three-bucket backend keeps working unchanged.

        REPORT ONLY WHAT YOU MEASURED, AND ALL OF IT. A backend that cannot classify
        against a registry omits `in_registry`/`no_registry_entry` — the only two that need
        one — and keeps `documents`, `unattributed` and (where the corpus declares
        sentinels) `declared_no_body`. Those are answerable without a registry, and omitting
        them discarded the fact that decides whether a per-slug answer is a FLOOR
        (corpus-toolkit#46). A backend returning a bare `{content_mode: count}` mapping —
        the shape this method had in v1.25.0 — is still honoured. Both are reported as coverage UNKNOWN rather than complete: unknown and
        none are opposite answers (CONTEXT.md; response convention 5), and a partial
        measurement is not a complete one.

        `con` is an already-open index handle a caller may pass so that two answers describe
        ONE read. It is declared here, not only on FileBackend, because a backend that
        subclasses FileBackend and overrides this with the signature the protocol showed
        inherits `documents_for_slug` -- which passes `con=` -- and dies on every call with
        `unexpected keyword argument 'con'`. An implementation free to ignore it should
        still accept it.

        OPTIONAL; see REQUIRED_BACKEND_METHODS. A CAPABILITY gate, not an ability one, and
        the distinction is the same one corpus-toolkit#158 corrected for
        `documents_for_slug`: registration asks whether the method EXISTS, and `FileBackend`
        defines it, so every file-backed corpus registers `issuing_body_profile` whether or
        not it has anything to attribute. Only a backend that does not define the method at
        all is left without the tool.

        It exists so the question stops being asked BEHIND the seam. `issuing_body_profile`
        used to reach through `ensure_index()` and run raw SQL against `docs`, which is
        FileBackend's private storage — so the tool was unavailable to any other backend at
        any price, and three separate pieces of code existed to compensate: a shim on
        CorpusFramework, a `hasattr(backend, "ensure_index")` gate in server.py, and a
        stderr warning for the tool that gate silently dropped (corpus-toolkit#75).
        Registration is still gated, but now on a capability a backend can CHOOSE to have.
        """
        ...


    def documents_for_slug(self, slug: str, limit: int = 50, offset: int = 0) -> dict:
        """This corpus's documents for one issuing-body slug (corpus-toolkit#46):

            {"documents": [{id, title, citation, doc_type, content_mode, path}, ...],
             "total": int,          # matches for this slug, BEFORE limit/offset
             "coverage": {...}}     # exactly `holdings_for`'s coverage block

        `total` is the match count, not the page size, and `documents` must be ORDERED
        stably -- a caller paginating with `offset` against an unordered scan sees some
        documents twice and never sees others.

        The coverage block is `holdings_for`'s, not a second measure: a list of documents
        and a count of documents are the same claim about the same corpus, and two measures
        would let a caller read one as complete and the other as a floor. Pass the open
        handle (`holdings_for(slug, con=con)`) so both describe one index read.

        OPTIONAL, like `holdings_for`: the registration gate is a genuine capability check,
        `callable(getattr(fw.backend, "documents_for_slug", None))`, so a hypothetical
        backend that omits this method does not get `documents_by_agency` registered. But
        `FileBackend` -- what every corpus on the platform runs -- defines it, so no LIVE
        corpus exercises that narrowing; a backend that implements it with a DIFFERENT shape
        passes the gate and fails on every call instead, so the framework checks the shape
        and names the backend rather than raising KeyError or TypeError (corpus-toolkit#158,
        ADR-0011).

        Unlike `issuing_body_profile`, the tool over this does NOT additionally require a
        registry: "which of my documents carry this slug" needs none. It exists so an
        aggregating client can assemble a per-agency profile by ASKING each corpus rather
        than duplicating each corpus's per-consumer agency crosswalk.
        """
        ...


# What `CorpusFramework._load_backend` requires of a backend at STARTUP. Restated here
# rather than read off the Protocol because Python exposes no portable way to enumerate a
# Protocol's members across 3.10-3.13 (`__protocol_attrs__` is 3.12+, `_get_protocol_attrs`
# is private). KEEP IT BESIDE THE PROTOCOL so the two are edited together — it used to be a
# literal tuple inside framework.py, one module away from the definition it restates.
#
# `holdings_for` is deliberately NOT here: adding a required method would break every
# corpus-supplied backend already in service on the next pin bump, for a tool most of them
# do not serve. It is a capability, checked where it is used.


REQUIRED_BACKEND_METHODS = ("search", "get", "exists", "overview", "health")


class FileBackend:
    """Markdown files on disk + an FTS5 cache. Historical behaviour, unchanged."""

    name = "file"

    def __init__(self, config, semantic=None):
        self.config = config
        self._semantic = semantic
        self._seed = SeedStubs(config)

    # ---------- FTS index ----------

    @property
    def _cache_dir(self) -> Path:
        return self.config.root / "_meta" / ".cache"

    @property
    def _db_path(self) -> Path:
        return self._cache_dir / "fts.db"

    # Kept as a name on the class because corpora and tests reach for it; the
    # implementation is the module function, which is what everything should call.
    _extract_section = staticmethod(extract_section)

    @staticmethod
    def _subheadings(body: str) -> list[str]:
        """`### ` headings — the sub-document units big instruments carry (2 CFR 200's
        199 sections; the anchored federal statutes). Serving them is what makes a
        900 KB document navigable instead of a glance-or-everything binary."""
        return re.findall(r"^### (.+)$", body, re.M)

    def _extract_subsection(self, body: str, part: str) -> tuple[str | None, str | None]:
        """(section_text, matched_heading) for a `###` heading; prefix-matched
        case-insensitively so part='SEC. 188.' finds '### SEC. 188. NONDISCRIMINATION.'.
        Ambiguity is an answer, not a guess: multiple prefix matches return None and
        the caller lists them. Span runs to the next heading of the same or higher
        level — the slicing-plugin rule."""
        subs = self._subheadings(body)
        exact = [h for h in subs if h.lower() == part.lower()]
        pref = exact or [h for h in subs if h.lower().startswith(part.lower())]
        if len(pref) != 1:
            return None, None
        h = pref[0]
        m = re.search(rf"^### {re.escape(h)}\s*$(.*?)(?=^### |^## |\Z)",
                      body, re.M | re.S)
        return (m.group(1).strip() if m else None), h

    def _chunk_part(self, path, fm_id: str, part: str):
        """part='chunk:N' — the Nth embeddable chunk of this document, recomputed by
        the SAME deterministic chunker the semantic index was built with (no offsets
        stored anywhere, so nothing can drift; meta.json's params are the build's).
        This is the retrieval half of search's chunk hits: search names the ordinal,
        this fetches it."""
        m = re.match(r"chunk:(\d+)$", part)
        if not m:
            return None
        want = int(m.group(1))
        from corpus_toolkit.semantic.build import iter_chunks
        bh = (self.config.raw.get("plugins") or {}).get("semantic_body_headings")
        for doc_id, heading, ordinal, _title, text in iter_chunks([path], bh):
            if ordinal == want:
                return {"section": f"chunk:{want}", "chunk_heading": heading,
                        "body": text}
        return {"error": f"no chunk {want} for {fm_id!r} — ordinals are 0-based and "
                         f"per-document; search hits carry the right one"}

    def index_status(self, state: str | None = None) -> tuple[bool, str]:
        """Would ensure_index() reuse the cache as-is? -> (current, reason).

        `state` lets a caller that has already computed the content key pass it in and
        skip even the memo lookup. repo_state() shells out to git twice and costs ~114 ms
        on a 75k-file corpus on a cold recompute, but it is memoized per root for
        DEFAULT_REPO_STATE_TTL_SECONDS (corpus-toolkit#207), so most calls via
        ensure_index -- which runs on every tool call -- answer from memory instead.
        Passing `state` still avoids that memo lookup and, on a cold call, the recompute.

        Exists so a deploy script can ask this question WITHOUT reimplementing it. The
        answer depends on two independent keys (see ensure_index), and platform-deploy was
        comparing only one of them -- which meant a toolkit upgrade looked "current" to the
        deployer while the server would rebuild under live traffic on the first request.
        That rebuild is unlocked and uses a fixed temp filename, so a concurrent warm and
        a live rebuild collide on it (`disk I/O error`). One implementation, one answer.

        Never raises: every failure is a reason to rebuild, and a checker that throws is a
        checker whose caller learns nothing.
        """
        if not self._db_path.exists():
            return False, "no index on disk"
        try:
            live = state if state is not None else repo_state(self.config.root)
            if live.startswith(":"):
                # repo_state() swallows git failures and returns sha256(b"")[:16] with an
                # empty sha. Indistinguishable from a real key to everything downstream,
                # so name it here rather than let it be compared as if it were valid.
                return False, f"git is not working: key would be the constant {live}"
            con = sqlite3.connect(f"file:{self._db_path}?mode=ro", uri=True)
            try:
                got = dict(con.execute(
                    "SELECT k, v FROM meta WHERE k IN ('state','schema')"))
            finally:
                con.close()
        except Exception as e:                       # noqa: BLE001
            return False, f"{type(e).__name__}: {e}"
        if got.get("schema") != str(SCHEMA_VERSION):
            return False, (f"built by schema {got.get('schema') or 'unknown'}, "
                           f"this toolkit is {SCHEMA_VERSION}")
        if got.get("state") != live:
            return False, f"content changed (stored {got.get('state')!r} != live {live!r})"
        return True, "current"

    def ensure_index(self) -> sqlite3.Connection:
        """Open the FTS cache, rebuilding it if the corpus has changed. Builds into a
        fresh temp file and atomically renames it into place, so a concurrent reader
        (e.g. a long-lived MCP server racing a CLI rebuild) never sees a half-written
        file."""
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        state = repo_state(self.config.root)
        # BOTH the content key and the schema version must match; index_status() owns that
        # rule so the deploy tooling can ask the same question and get the same answer.
        if self.index_status(state)[0]:
            return sqlite3.connect(self._db_path)

        tmp_path = self._db_path.with_suffix(".db.tmp")
        tmp_path.unlink(missing_ok=True)
        con = sqlite3.connect(tmp_path)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
        # body_chars: length of the text that went into fts.body. Exists because the
        # health() check for "indexed but unsearchable" documents used to read `f.body = ''`
        # off the FTS table, and on a contentless table that column reads NULL -- so the
        # comparison is never true and the check silently stops finding anything. Storing
        # the length here keeps the check working and makes it a plain integer scan.
        con.execute("""CREATE TABLE docs (
            id TEXT PRIMARY KEY, path TEXT, doc_type TEXT, issuing_body TEXT,
            issuing_body_slug TEXT, citation TEXT, title TEXT, status TEXT,
            source_url TEXT, retrieved TEXT, effective_date TEXT, content_mode TEXT,
            content_exception TEXT, size INTEGER, body_chars INTEGER,
            jurisdiction TEXT)""")
        con.execute("CREATE TABLE doc_tags (doc_rowid INTEGER, tag TEXT)")
        con.execute("CREATE INDEX doc_tags_tag ON doc_tags (tag, doc_rowid)")
        # content='': tokenize but do not store the text. See CONTENTLESS FTS in the module
        # docstring -- in particular, columnsize=0 is omitted deliberately.
        con.execute("""CREATE VIRTUAL TABLE fts USING fts5(
            id, citation, title, tags, glance, body,
            tokenize='porter unicode61', content='')""")
        con.execute("BEGIN")
        for p in content_files(self.config):
            fm, body = parse_frontmatter(p)
            glance = self._extract_section(body, "At a glance") or ""
            ft = self._searchable_body(body, fm.get("doc_type", ""))
            rel = p.relative_to(self.config.root)
            cur = con.execute("INSERT INTO docs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                fm["id"], str(rel), fm["doc_type"],
                # The RESOLVED registry slug: the corpus's declared frontmatter field
                # where it has one, else the path-derived scope slug. Empty means this
                # document is attributed to no issuing body at all, and `holdings_for`
                # counts those so a caller can tell a partial answer from a complete one.
                fm.get("issuing_body", ""),
                self.config.registry_slug_for(fm, rel.parts) or "",
                fm.get("citation", ""), fm["title"],
                fm.get("status", ""), fm.get("source_url", ""), str(fm.get("retrieved", "")),
                str(fm.get("effective_date") or ""), fm.get("content_mode", ""),
                fm.get("content_exception") or "", p.stat().st_size, len(ft),
                # The document's own value, else the corpus's declared one, else "" (not
                # stated anywhere). A non-string is stringified rather than dropped.
                str(fm.get("jurisdiction") or self.config.jurisdiction or "")))
            # EXPLICIT rowid, matching the row just written to `docs`. Every query joins
            # these two tables on rowid, because a contentless fts cannot be read back to
            # join on `id`. Letting FTS5 assign its own would happen to line up today and
            # break the first time an insert is skipped or reordered.
            con.executemany("INSERT INTO doc_tags VALUES (?, ?)", [
                (cur.lastrowid, t) for t in self._tag_list(fm.get("tags"))])
            con.execute("INSERT INTO fts(rowid, id, citation, title, tags, glance, body) "
                        "VALUES (?,?,?,?,?,?,?)", (
                            cur.lastrowid, fm["id"], fm.get("citation", ""), fm["title"],
                            " ".join(fm.get("tags") or []), glance, ft))
        con.execute("INSERT INTO meta VALUES ('state', ?)", (state,))
        con.execute("INSERT INTO meta VALUES ('schema', ?)", (str(SCHEMA_VERSION),))
        con.commit()
        con.close()
        con = sqlite3.connect(tmp_path)
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.execute("PRAGMA journal_mode=DELETE")
        con.close()
        tmp_path.replace(self._db_path)
        for stray in (self._db_path.with_name(self._db_path.name + "-wal"),
                      self._db_path.with_name(self._db_path.name + "-shm")):
            stray.unlink(missing_ok=True)
        return sqlite3.connect(self._db_path)

    @staticmethod
    def _tag_list(value) -> list[str]:
        """A document's tags as clean strings. Frontmatter `tags` is a list; anything else
        (a bare string, a null) is tolerated rather than raised on, as the FTS column was."""
        if isinstance(value, str):
            value = [value]
        return sorted({str(t).strip() for t in (value or []) if str(t).strip()})

    def _searchable_body(self, body: str, doc_type: str) -> str:
        """Text that feeds the FTS `body` column.

        A doc_type listed in config.index_headings gets exactly the sections named there,
        concatenated in order. Anything NOT listed keeps the historical rule verbatim --
        '## Full text', else '## Key provisions', first match wins -- so a corpus that
        does not set the key indexes byte-identically to before this existed.

        Why per-doc_type rather than 'index every section': mirrored records and entity
        docs need different sections indexed than statutes do, and widening the rule for
        everyone would silently change what an existing corpus matches on.
        """
        headings = (getattr(self.config, "index_headings", None) or {}).get(doc_type)
        if not headings:
            return extract_fulltext(body) or self._extract_section(body, "Key provisions") or ""
        parts = []
        for h in headings:
            sec = extract_fulltext(body) if h == "Full text" else self._extract_section(body, h)
            if sec:
                parts.append(sec)
        return "\n\n".join(parts)

    # ---------- retrieval ----------

    @staticmethod
    def _terms(query: str) -> list[str]:
        return _WORD.findall(query)

    @staticmethod
    def _clean_tags(tags) -> list[str]:
        if isinstance(tags, str):
            tags = [tags]
        return [t for t in (str(x).strip() for x in (tags or [])) if t]

    @staticmethod
    def _content_terms(terms: list[str]) -> list[str]:
        """The words a question is ABOUT: lower-cased, de-duplicated, without stop words
        and without tokens that hold no letter or digit. Never empty when `terms` is not:
        a query made only of stop words keeps them."""
        seen = dict.fromkeys(t.lower() for t in terms if re.search(r"\w", t))
        kept = [t for t in seen if t not in _STOP_WORDS]
        return kept or list(seen)

    @staticmethod
    def _quote(terms) -> str:
        # Every term double-quoted, so FTS5 operators and punctuation in user text are
        # inert. A double quote cannot occur: _WORD does not match one.
        return " ".join(f'"{t}"' for t in terms)

    def _fts_rows(self, con, query, doc_type, issuing_body, limit, issuing_body_slug=None,
                  jurisdiction=None, tags=None, want=None):
        """Keyword candidates, best first, at most `limit` (capped at 40).

        `want` is how many hits the CALLER will show (default `limit`). Under hybrid the
        pool `limit` is larger than `want`; the partial tiers run only when the exact
        tiers found fewer than `want`, so a pool never admits a partial hit that RRF could
        lift past a document holding every word.

        THREE TIERS, each run only if the one before left room under `want`:

          1. every word of the query (the exact query this method always ran);
          2. every non-stop word (when that differs from 1): a question whose stop words
             are not all in the text;
          3. ANY of the non-stop words, ranked by bm25 (the question fallback). A natural
             question holds a dozen words and almost no document holds them all.

        Earlier tiers keep their own bm25 order and always rank above later ones, so a
        query whose exact result already fills the limit is returned as before, and a
        citation or identifier still puts the documents holding all of it first.
        """
        terms = self._terms(query)
        if not terms:
            return {}, []
        cap = max(1, min(int(limit), 40))
        need = max(1, min(int(want if want is not None else limit), cap))
        # d.* not f.*: reading a column off a contentless fts table returns NULL. Joining
        # on rowid for the same reason -- `f.id` is NULL too, so the old `d.id = f.id`
        # join would match zero rows and report an empty corpus.
        # A STUB IS NEVER A PASSAGE (corpus-toolkit#213, ADR-0017). Its title, citation and
        # tags are indexed so the row exists, but it holds no text: a hit on it would put
        # "this exists" in the slot an agent reads as "this says". It is reached through
        # get_document and resolve_citation, and counted by coverage.
        where = f"WHERE fts MATCH ? AND d.content_mode != '{STUB_MODE}'"
        args = []
        if doc_type:
            where += " AND d.doc_type = ?"; args.append(doc_type)
        if issuing_body:
            where += " AND d.issuing_body = ?"; args.append(issuing_body)
        if issuing_body_slug:
            where += " AND d.issuing_body_slug = ?"; args.append(issuing_body_slug)
        if jurisdiction:
            where += " AND d.jurisdiction = ?"; args.append(jurisdiction)
        for tag in tags or ():
            where += " AND d.rowid IN (SELECT doc_rowid FROM doc_tags WHERE tag = ?)"
            args.append(tag)

        def run(match, n):
            sql = ("SELECT d.id, d.title, d.citation, d.doc_type, d.issuing_body, d.path, "
                   "bm25(fts), d.rowid FROM fts f "
                   f"JOIN docs d ON d.rowid = f.rowid {where} "
                   "ORDER BY bm25(fts) LIMIT ?")
            return con.execute(sql, [match, *args, n]).fetchall()

        rows: dict = {}
        order: list = []

        def take(found, match_of):
            for r in found:
                if r[KW_ID] not in rows and len(order) < cap:
                    rows[r[KW_ID]] = (*r, match_of(r))
                    order.append(r[KW_ID])

        take(run(self._quote(terms), cap), lambda r: None)
        content = self._content_terms(terms)
        if len(order) < need and content != [t.lower() for t in terms]:
            take(run(self._quote(content), cap), lambda r: (len(content), len(content)))
        if len(order) < need and len(content) > 1:
            found = run(" OR ".join(self._quote([t]) for t in content), cap + len(order))
            counts = self._matched_counts(con, content, [r[KW_ROWID] for r in found])
            take(found, lambda r: (counts.get(r[KW_ROWID], 1), len(content)))
        return rows, order

    @staticmethod
    def _matched_counts(con, content, rowids) -> dict:
        """How many of `content` each of these FTS rows holds: one probe per word,
        restricted to the rows already chosen, so the cost is words x at most 80 rows."""
        counts: dict = {}
        if not rowids:
            return counts
        marks = ",".join("?" * len(rowids))
        for t in content:
            for (rid,) in con.execute(
                    f"SELECT rowid FROM fts WHERE fts MATCH ? AND rowid IN ({marks})",
                    [FileBackend._quote([t]), *rowids]):
                counts[rid] = counts.get(rid, 0) + 1
        return counts

    def _excerpt(self, rel_path: str, doc_type: str, terms: list[str]) -> str:
        """Build a search excerpt from the document on disk.

        Excerpts come from `_searchable_body`, NOT the raw file, so what is shown is the
        text that was actually indexed. Showing a passage the query could never have
        matched is worse than showing none.

        Called only for rows being returned -- at most `limit` of them, where the candidate
        pool can be 40 -- so this does less work than the old SQL did, not more.
        """
        p = self.config.root / rel_path
        try:
            _fm, body = parse_frontmatter(p)
        except (OSError, ValueError) as e:
            # A contentless index depends on the tree still being there at query time.
            # Say so instead of returning "" and looking like a document with no body.
            return f"(excerpt unavailable: {type(e).__name__})"
        return make_excerpt(self._searchable_body(body, doc_type), terms)

    def _semantic_available(self) -> bool:
        if self._semantic is None:
            return False
        avail = getattr(self._semantic, "available", None)
        return bool(avail()) if avail else True

    def _semantic_failed(self) -> bool:
        """Whether the semantic ranker that just returned nothing FAILED, rather than found
        nothing. The shipped module says so directly (`last_query_failed()`), which does not
        depend on whether a retry happens to be due. A legacy module is asked available()
        again, the only signal it has."""
        flag = getattr(self._semantic, "last_query_failed", None)
        if callable(flag):
            return bool(flag())
        return not self._semantic_available()

    def _doc_meta_row(self, con, doc_id):
        """One document's hit-shaped metadata, PLUS its resolved slug at META_SLUG.

        The slug is appended rather than woven in so every existing KW_* index into this
        row keeps addressing the same column. It is read by the semantic branch of
        `search`, which re-checks each candidate against the active filters -- a filter
        the keyword SQL applies and this loop does not is a filter that stops filtering
        the moment a corpus configures semantic search.
        """
        return con.execute(
            "SELECT id, title, citation, doc_type, issuing_body, path, issuing_body_slug, "
            "jurisdiction FROM docs WHERE id = ?", (doc_id,)).fetchone()

    @staticmethod
    def _has_tags(con, doc_id, tags) -> bool:
        if not tags:
            return True
        have = {r[0] for r in con.execute(
            "SELECT t.tag FROM doc_tags t JOIN docs d ON d.rowid = t.doc_rowid "
            "WHERE d.id = ?", (doc_id,))}
        return all(t in have for t in tags)

    def _doc_row(self, doc_id: str):
        con = self.ensure_index()
        return con.execute(
            "SELECT id, path, doc_type, citation, title, status, source_url, "
            "retrieved, effective_date, content_mode, content_exception, size "
            "FROM docs WHERE id = ?", (doc_id,)).fetchone()

    @staticmethod
    def _rrf(rankings: list[list[str]], k: int = 60) -> list[str]:
        """Reciprocal-rank fusion of several ranked id lists."""
        score: dict[str, float] = {}
        for ranking in rankings:
            for rank, did in enumerate(ranking):
                score[did] = score.get(did, 0.0) + 1.0 / (k + rank + 1)
        return sorted(score, key=lambda d: -score[d])

    def search(self, query: str, *, doc_type: str | None = None,
               issuing_body: str | None = None, limit: int = 10,
               mode: str = "hybrid", issuing_body_slug: str | None = None,
               jurisdiction: str | None = None,
               tags: list[str] | None = None) -> list[dict]:
        """Ranked hits. `issuing_body` filters the free-text frontmatter column;
        `issuing_body_slug` filters `docs.issuing_body_slug`, the RESOLVED registry slug
        (corpus-toolkit#131). Both are exact matches, and the framework passes at most one
        -- deciding which is a corpus-level question, because only the registry says what
        a slug is.

        `jurisdiction` (exact match on the document's own jurisdiction, else the corpus's
        declared one) and `tags` (every listed tag must be on the document, matched whole)
        are corpus-toolkit#211. They are applied to the keyword SQL and to each semantic
        candidate, so they hold in every mode and when the semantic artifact is absent."""
        con = self.ensure_index()
        tags = self._clean_tags(tags)
        jurisdiction = jurisdiction or None
        n = max(1, min(int(limit), 40))
        use_sem = mode in ("hybrid", "semantic") and self._semantic_available()
        pool = max(n * 4, 40) if use_sem else n
        if use_sem and (jurisdiction or tags):
            # A selective filter applied AFTER the semantic ranker answers can empty the
            # list when the ranker's top slice is all another jurisdiction's, and no fixed
            # pool is safe: 257 documents of one jurisdiction outranked the single
            # document of another. Ask for every candidate; the semantic module scores
            # every chunk anyway, so the larger cut costs only the sort.
            total = con.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
            pool = max(pool, SEMANTIC_FILTER_POOL, total)
        rows, kw_order = self._fts_rows(con, query, doc_type, issuing_body, pool,
                                        issuing_body_slug, jurisdiction, tags, want=n)
        sem_chunks: dict = {}

        if not use_sem:
            final = kw_order[:n]
        else:
            # Prefer the chunk-aware ranking when the module provides it: the hit then
            # carries WHERE in the document the match lives (heading/ordinal/preview),
            # and the ordinal plugs straight into get_document(part="chunk:N"). Falls
            # back to bare ids for custom semantic modules that predate rank_chunks.
            rank_chunks = getattr(self._semantic, "rank_chunks", None)
            sem_chunks = {h["doc_id"]: h for h in (rank_chunks(query, pool) or [])} \
                if callable(rank_chunks) else {}
            if sem_chunks:
                sem_order = list(sem_chunks)
            elif callable(rank_chunks) and self._semantic_failed():
                # Do not ask rank() to encode the same query again after it just failed.
                sem_order = []
            else:
                sem_order = list(self._semantic.rank(query, pool) or [])
            if not sem_order and self._semantic_failed():
                # The encoder failed DURING this search (corpus-toolkit#226): the module
                # said available() a moment ago, then had nothing to rank with. Serve the
                # keyword ranking exactly as if it had been unavailable up front --
                # mode="semantic" must not answer [] for words that are in the corpus.
                use_sem = False
            # The semantic artifact is built without stubs, but one built before a stub was
            # added (or by a custom module) can still name one. Never a passage.
            stubs = {r[0] for r in con.execute(
                "SELECT id FROM docs WHERE content_mode = ?", (STUB_MODE,))}
            if stubs:
                sem_order = [d for d in sem_order if d not in stubs]
            if doc_type or issuing_body or issuing_body_slug or jurisdiction or tags:
                keep = []
                for d in sem_order:
                    mr = self._doc_meta_row(con, d)
                    if mr and (not doc_type or mr[KW_DOCTYPE] == doc_type) and \
                            (not issuing_body or mr[KW_ISSUER] == issuing_body) and \
                            (not issuing_body_slug
                             or mr[META_SLUG] == issuing_body_slug) and \
                            (not jurisdiction or mr[META_JURISDICTION] == jurisdiction) and \
                            self._has_tags(con, d, tags):
                        keep.append(d)
                sem_order = keep
            final = (kw_order[:n] if not use_sem
                     else sem_order[:n] if mode == "semantic"
                     else self._rrf([kw_order, sem_order])[:n])

        terms = self._terms(query)
        content = self._content_terms(terms) if terms else []
        out = []
        for i in final:
            r = rows.get(i)
            if r:
                m = r[KW_MATCH]
                hit = {"id": r[KW_ID], "title": r[KW_TITLE], "citation": r[KW_CITATION],
                       "doc_type": r[KW_DOCTYPE], "issuing_body": r[KW_ISSUER],
                       "path": r[KW_PATH],
                       "snippet": self._excerpt(r[KW_PATH], r[KW_DOCTYPE],
                                                terms if m is None else content)[:400]}
                if m and m[0] < m[1]:
                    # A partial hit says so; a hit holding every word carries nothing new.
                    hit["terms_matched"], hit["terms_total"] = m
                if use_sem and i in sem_chunks:
                    c = sem_chunks[i]
                    hit["chunk"] = {"ordinal": c["ordinal"], "heading": c["heading"],
                                    "preview": (c["preview"] or "")[:200],
                                    "fetch": f"get_document(part='chunk:{c['ordinal']}')"}
                out.append(hit)
            else:
                mr = self._doc_meta_row(con, i)
                if mr:
                    hit = {"id": mr[KW_ID], "title": mr[KW_TITLE],
                           "citation": mr[KW_CITATION], "doc_type": mr[KW_DOCTYPE],
                           "issuing_body": mr[KW_ISSUER], "path": mr[KW_PATH],
                           "snippet": "(semantic match — no keyword overlap)"}
                    if i in sem_chunks:
                        c = sem_chunks[i]
                        hit["chunk"] = {"ordinal": c["ordinal"], "heading": c["heading"],
                                        "preview": (c["preview"] or "")[:200],
                                        "fetch": f"get_document(part='chunk:{c['ordinal']}')"}
                    out.append(hit)
        return out

    def is_stub(self, doc_id: str) -> bool:
        con = self.ensure_index()
        r = con.execute("SELECT content_mode FROM docs WHERE id = ?", (doc_id,)).fetchone()
        return bool(r) and r[0] == STUB_MODE

    def coverage(self, jurisdiction: str | None = None) -> dict:
        """What is held per jurisdiction and tag, stubs counted apart (corpus-toolkit#213).

        `documents` is every document that is NOT a stub, `stubs` the ones with
        content_mode: stub. A document with no jurisdiction anywhere is reported under
        `unspecified` rather than filed under "" or an invented name, as `overview` does.
        With `jurisdiction`, only that one is reported, and one the corpus does not carry
        is a zero entry with `in_corpus: false` -- the answer coverage exists to give.

        When the corpus declares a seed manifest, each jurisdiction also carries `seed`:
        `entries` (seed entries that are not watch-only), `stubs` (those marked `stub: true`)
        and `stub_share`, a separate measure from `documents`/`stubs`, never added to them
        (corpus-toolkit#252). `seed_list` says whether the seed list could be measured, and why
        not if it could not."""
        con = self.ensure_index()

        def tally(where: str, args: tuple) -> dict:
            n_doc, n_stub = con.execute(
                "SELECT COALESCE(SUM(content_mode != ?), 0), "
                "COALESCE(SUM(content_mode = ?), 0) FROM docs WHERE " + where,
                (STUB_MODE, STUB_MODE) + args).fetchone()
            tags: dict = {}
            for tag, is_stub, n in con.execute(
                    "SELECT t.tag, d.content_mode = ?, COUNT(*) FROM doc_tags t "
                    "JOIN docs d ON d.rowid = t.doc_rowid WHERE " + where.replace(
                        "jurisdiction", "d.jurisdiction") + " GROUP BY t.tag, 2 ORDER BY t.tag",
                    (STUB_MODE,) + args):
                tags.setdefault(tag, {"documents": 0, "stubs": 0})[
                    "stubs" if is_stub else "documents"] = n
            total = n_doc + n_stub
            return {"documents": n_doc, "stubs": n_stub, "total": total,
                    "stub_share": (n_stub / total) if total else None, "tags": tags}

        seed = self._seed.read()
        by_seed = seed.get("by_jurisdiction") or {}

        def seed_block(j: str) -> dict:
            row = by_seed.get(j) or {"entries": 0, "stubs": 0}
            return {**row, "stub_share": _share(row["entries"], row["stubs"])}

        def add_seed(entry: dict, j: str) -> dict:
            if seed["measured"]:
                entry["seed"] = seed_block(j)
            return entry

        if jurisdiction:
            entry = add_seed(tally("jurisdiction = ?", (jurisdiction,)), jurisdiction)
            entry["in_corpus"] = entry["total"] > 0
            out = {"jurisdictions": {jurisdiction: entry}}
            held = {jurisdiction}
        else:
            jurs = [r[0] for r in con.execute(
                "SELECT jurisdiction FROM docs WHERE jurisdiction != '' "
                "GROUP BY jurisdiction ORDER BY COUNT(*) DESC, 1")]
            out = {"jurisdictions": {j: {**add_seed(tally("jurisdiction = ?", (j,)), j),
                                         "in_corpus": True} for j in jurs}}
            held = set(jurs)
            if con.execute("SELECT 1 FROM docs WHERE jurisdiction = '' LIMIT 1").fetchone():
                out["unspecified"] = add_seed(tally("jurisdiction = ?", ("",)), "")
                held.add("")
        out["seed_list"] = ({"measured": True, "source": seed["source"]} if seed["measured"]
                            else {"measured": False, "reason": seed["reason"]})
        if seed["measured"] and not jurisdiction:
            # Seed entries for a jurisdiction that has no document at all: the case that most
            # needs reporting (all stubs), and which `jurisdictions` (built from documents)
            # cannot carry without inventing in_corpus entries.
            only = {j: seed_block(j) for j in sorted(by_seed) if j not in held and j}
            if only:
                out["seed_only"] = only
            # Entries that name no jurisdiction, with none from their group or the corpus,
            # are reported as `unspecified` is: never filed under a blank name. (When some
            # document is also unspecified, they ride on that entry's `seed`.)
            if "" in by_seed and "" not in held:
                out["seed_unspecified"] = seed_block("")
        return out

    def exists(self, doc_id: str) -> dict | None:
        con = self.ensure_index()
        r = self._doc_meta_row(con, doc_id)
        return ({"id": r[KW_ID], "title": r[KW_TITLE], "doc_type": r[KW_DOCTYPE]}
                if r else None)

    def get(self, doc_id: str, *, part: str = "auto") -> dict:
        """Metadata + body for one document.

        Returns backend-level fields only. CorpusFramework adds `corpus`, `archetype`
        and `disclaimer`, and builds the not-found `did_you_mean` suggestions, so those
        stay identical across every backend instead of being re-derived per storage
        type."""
        r = self._doc_row(doc_id)
        if not r:
            return {"error": f"no document with id {doc_id!r}"}
        path = self.config.root / r[DOC_PATH]
        fm, body = parse_frontmatter(path)
        meta = {"id": r[DOC_ID], "title": r[DOC_TITLE], "citation": r[DOC_CITATION],
                "doc_type": r[DOC_DOCTYPE], "status": r[DOC_STATUS],
                "source_url": r[DOC_SOURCE_URL], "retrieved": r[DOC_RETRIEVED],
                "effective_date": r[DOC_EFFECTIVE] or None,
                "content_mode": r[DOC_CONTENT_MODE], "path": r[DOC_PATH],
                "relationships": {k: v for k, v in (fm.get("relationships") or {}).items() if v},
                # The document's OWN source_url is the authoritative source for it —
                # more precise than the corpus-level URL, which CorpusFramework only
                # falls back to when this is empty.
                "authoritative_source": r[DOC_SOURCE_URL]}
        if r[DOC_EXCEPTION]:
            meta["content_exception"] = r[DOC_EXCEPTION]
        if r[DOC_CONTENT_MODE] == STUB_MODE:
            # Additive, and only on a stub: "exists, not public" must be unmistakable on the
            # one response an agent would otherwise read as an empty document.
            meta["stub"] = True
            meta["stub_reason"] = fm.get("stub_reason", "")
            meta["note"] = STUB_NOTE
        # Corpus-specific frontmatter this corpus has declared it serves.
        #
        # Without this the fixed key set above is all an agent ever sees, and a field can
        # be REQUIRED by a corpus's own schema checks and still be unreachable — which is
        # not a gap so much as a trap, because the field validates and then vanishes.
        # oregon-audits hit it with `audited_period_start`: the value that stops a 2019
        # finding being read as current was invisible to every caller.
        #
        # Allow-listed rather than "return everything": the response shape is an interface
        # contract, and a corpus adding a frontmatter key should not silently change what
        # its server emits. Missing keys are skipped, so declaring a field a document does
        # not carry is harmless.
        for key in self.config.mcp_extra_document_fields:
            if key in fm:
                meta[key] = fm[key]
        headings = re.findall(r"^## (.+)$", body, re.M)
        subs = self._subheadings(body)
        if part == "auto" and r[DOC_SIZE] > BIG_DOC_BYTES:
            glance = self._extract_section(body, "At a glance")
            hint = (f" — or one of its {len(subs)} subsections" if subs else "")
            resp = {**meta, "note": (f"document body is {r[DOC_SIZE] // 1024} KB — pass "
                                     f"part='full text' (or another heading below{hint}) "
                                     "to page in the content you need"),
                    "at_a_glance": glance, "sections": headings}
            if subs:
                resp["subsections"] = subs
            return resp
        if part in ("auto", "full"):
            return {**meta, "body": body}
        chunk = self._chunk_part(path, r[DOC_ID], part)
        if chunk is not None:
            return {**meta, **chunk}
        sec = self._extract_section(body, part) or next(
            (self._extract_section(body, h) for h in headings if h.lower() == part.lower()), None)
        if sec is not None:
            return {**meta, "section": part, "body": sec}
        sub, matched = self._extract_subsection(body, part)
        if sub is not None:
            return {**meta, "section": matched, "body": sub}
        err = {**meta, "error": f"no section {part!r}", "sections": headings}
        if subs:
            near = [h for h in subs if part.lower() in h.lower()][:8]
            err["subsections_matching"] = near or f"{len(subs)} subsections; none contain {part!r}"
        return err

    def overview(self) -> dict:
        con = self.ensure_index()
        by_type = dict(con.execute(
            "SELECT doc_type, COUNT(*) FROM docs GROUP BY doc_type ORDER BY 2 DESC"))
        by_mode = dict(con.execute(
            "SELECT content_mode, COUNT(*) FROM docs GROUP BY content_mode ORDER BY 2 DESC"))
        # WHAT THE DOCUMENTS CARRY, NOT WHAT corpus.yml DECLARES (corpus-toolkit#210). The
        # declared `jurisdiction` is still reported by the framework, untouched. Documents
        # with no jurisdiction anywhere are counted apart rather than filed under "" or an
        # invented name: not stated is not a jurisdiction.
        by_jur = dict(con.execute(
            "SELECT jurisdiction, COUNT(*) FROM docs WHERE jurisdiction != '' "
            "GROUP BY jurisdiction ORDER BY 2 DESC, 1"))
        unspecified = con.execute(
            "SELECT COUNT(*) FROM docs WHERE jurisdiction = ''").fetchone()[0]
        head = subprocess.run(["git", "log", "-1", "--format=%h %cs"], cwd=self.config.root,
                              capture_output=True, text=True).stdout.strip()
        out = {"documents_by_type": by_type, "content_mode": by_mode, "commit": head,
               "jurisdictions": by_jur}
        if unspecified:
            out["jurisdiction_unspecified"] = unspecified
        return out

    def holdings_for(self, slug: str, con=None) -> dict:
        """Counts for one slug, plus how much of the corpus this count could see.

        `con` lets a caller that already opened the index share it. `ensure_index()` returns
        a FRESH connection each call after re-checking `repo_state`, so `documents_for_slug`
        calling this without it read its documents and their coverage through two
        independent index reads -- and a rebuild landing between them would attach coverage
        measured against one corpus to documents listed from another. Optional and
        keyword-defaulted, so a backend implementing the protocol without it is unaffected.

        `issuing_body_slug` is the RESOLVED slug — the corpus's declared
        `plugins.issuing_body_slug_field` where its value names a registry entry, else the
        path-derived scope slug, else the declared value even though the registry does not
        contain it (config.registry_slug_for owns that precedence and the reasoning). It
        used to be path-derived only, which is why this query answered 53 documents for
        ERF's Department of Environmental Quality against the 1,929 that exist: the missing
        1,876 are OAR rules, filed under a chapter-organised root because a rule belongs to
        its chapter, not to an agency folder (corpus-toolkit#71).

        COVERAGE IS FOUR BUCKETS, NOT A BOOLEAN. "Has a non-empty slug" is not the same
        question as "is counted for some body in the registry", and answering the first as
        though it were the second reproduces #71 one level up: on ERF, 37,992 documents
        (50.05%) carry a value the registry does not contain — 37,991 deliberate
        `statewide` plus one `external` — and a two-bucket measure would call that corpus
        fully attributed. But collapsing the deliberate ones into "unexplained" is the
        opposite error, and told a correct corpus its counts were floors forever. So:

            in_registry        the value names a registry entry; counted for that body
            declared_no_body   the value is one this corpus declared in
                               `plugins.issuing_body_slug_sentinels`: attributed to no body
                               ON PURPOSE. RESOLVED, not a gap (corpus-toolkit#94)
            no_registry_entry  it names something else, undeclared — a typo, or a
                               deliberate value nobody has declared yet. Counted for NO body
            unattributed       no value at all. Counted for no body

        The LAST TWO are why a per-body count can be a lower bound, and the tool says so.
        With no registry to read, `in_registry` and `no_registry_entry` are unanswerable and
        are OMITTED rather than guessed; `documents`, `unattributed` and `declared_no_body`
        are still reported, because they are still measured. `complete` is then False or
        None, never True: documents carrying no slug prove a floor without a registry, but a
        mistyped slug is invisible without one (corpus-toolkit#46).
        """
        con = con or self.ensure_index()
        counts = dict(con.execute(
            "SELECT content_mode, COUNT(*) FROM docs WHERE issuing_body_slug = ? "
            "GROUP BY content_mode", (slug,)).fetchall())
        field = self.config.issuing_body_slug_field
        # SERVED VERBATIM TO CALLERS as "how attribution was derived", so it has to match
        # what `config.registry_slug_for` actually does. It claimed "else path-derived scope
        # slug" unconditionally, which is wrong for a sentinel: those never fall back to the
        # directory, and on ERF that would misdescribe 37,991 documents — telling a caller
        # an `agency: statewide` document under `agencies/water-department/` was attributed
        # by its directory, which is the re-attribution the sentinel rule exists to prevent.
        sentinels = self.config.issuing_body_slug_sentinels
        if not field:
            basis = ("path-derived scope slug only (no plugins.issuing_body_slug_field "
                     "declared)")
        elif sentinels:
            basis = (f"frontmatter `{field}`: a declared sentinel "
                     f"({', '.join(sorted(sentinels))}) means no issuing body and is taken "
                     f"as-is; otherwise the value where it names a registry entry, else the "
                     f"path-derived scope slug")
        else:
            basis = (f"frontmatter `{field}` where it names a registry entry, else "
                     "path-derived scope slug")
        # One grouped scan, classified in Python: a corpus has O(hundreds) of distinct
        # slugs, and the registry is a Python set rather than a table to join against.
        rows = con.execute(
            "SELECT issuing_body_slug, COUNT(*) FROM docs GROUP BY issuing_body_slug"
        ).fetchall()
        total = sum(n for _, n in rows)
        known = self.config.issuing_body_slugs
        sentinels = self.config.issuing_body_slug_sentinels
        if known is None:
            # REPORT WHAT WAS MEASURED, AND THIS MEASURED MORE THAN IT SAID. Only
            # `in_registry` and `no_registry_entry` need a registry to tell apart; whether
            # a document carries a slug AT ALL, and whether that slug is a declared
            # sentinel, are answerable from the index and the config alone. Omitting all
            # four dropped a fact this method held, and the caller then had to treat "some
            # of my documents are attributed to nobody" -- the thing that makes a per-slug
            # answer a floor -- as unknown.
            #
            # It matters on exactly the corpora `agency_profile` needs: oregon-kpm and
            # oregon-audits declare no registry, so without this every `documents_by_agency`
            # answer there is coverage-unknown and a caller can conclude nothing from it
            # (corpus-toolkit#46).
            unattributed = sum(n for value, n in rows if not value)
            declared = sum(n for value, n in rows if value and value in sentinels)
            return {"counts": counts,
                    "coverage": {"documents": total, "basis": basis,
                                 "unattributed": unattributed,
                                 "declared_no_body": declared}}
        buckets = {"in_registry": 0, "declared_no_body": 0,
                   "no_registry_entry": 0, "unattributed": 0}
        for value, n in rows:
            key = ("unattributed" if not value
                   else "declared_no_body" if value in sentinels
                   else "in_registry" if value in known else "no_registry_entry")
            buckets[key] += n
        return {"counts": counts,
                "coverage": {"documents": total, "basis": basis, **buckets}}

    def documents_for_slug(self, slug: str, limit: int = 50, offset: int = 0) -> dict:
        """This corpus's documents for one registry slug (corpus-toolkit#46).

            {"documents": [{id, title, citation, doc_type, content_mode, path}, ...],
             "total": int,                  # matches for this slug, before limit/offset
             "coverage": {...}}             # exactly `holdings_for`'s coverage block

        THE SAME COVERAGE BLOCK, deliberately. A list of documents and a count of documents
        are the same claim about the same corpus, so answering them with two different
        measures would let a caller read one as complete and the other as a floor. It is
        `holdings_for`'s, delegated rather than re-derived.

        `issuing_body_slug` is the RESOLVED slug, which is what makes this answerable at
        all: the crosswalk that maps a corpus's local agency identity onto the registry is
        owned by that corpus and applied at ingest -- oregon-kpm materialises it into
        frontmatter as `agency_registry_slug` on 785 of 785 documents, oregon-audits on 223
        of 242 (measured 2026-08-19). The toolkit reads a resolved slug; it never learns to
        read a crosswalk, and `corpus-gateway` never has to duplicate one.

        ORDERED BY id, and that is a contract, not an accident: a caller paginating with
        `offset` against an unordered scan silently sees documents twice and misses others.

        OPTIONAL, like `holdings_for` -- but on THIS backend it is not actually optional,
        since `FileBackend` is what every corpus on the platform runs and this method is
        right here. The gate is a genuine capability check
        (`callable(getattr(fw.backend, "documents_for_slug", None))`), not a narrowing any
        corpus currently exercises: it exists for a corpus that supplies its OWN
        `retrieval_module` and omits this method, which then does not get
        `documents_by_agency` registered rather than getting one that raises on every call.
        Every file-backed corpus satisfies it (corpus-toolkit#158, ADR-0011) -- registration
        does not turn on whether a corpus attributes any document to any issuing body; that
        is `attribution.can_answer`'s question, answered inside the response, not by
        withholding the tool. Unlike `issuing_body_profile` it does NOT additionally require
        a registry: this question is "which of my documents carry this slug", which needs
        no registry to answer. Whether
        the slug names a real agency is a separate question, and a corpus with no registry
        reports it as UNKNOWN rather than guessing -- the two corpora `agency_profile` needs
        (oregon-kpm, oregon-audits) declare no registry, so requiring one would leave this
        tool unregistered on exactly the corpora it exists to serve.
        """
        con = self.ensure_index()
        total = con.execute("SELECT COUNT(*) FROM docs WHERE issuing_body_slug = ?",
                            (slug,)).fetchone()[0]
        rows = con.execute(
            "SELECT id, title, citation, doc_type, content_mode, path FROM docs "
            "WHERE issuing_body_slug = ? ORDER BY id LIMIT ? OFFSET ?",
            (slug, limit, offset)).fetchall()
        cols = ("id", "title", "citation", "doc_type", "content_mode", "path")
        return {"documents": [dict(zip(cols, r)) for r in rows],
                "total": total,
                # SAME CONNECTION as the two queries above, so the documents and the
                # coverage attached to them describe one index read rather than two.
                #
                # DEGRADES RATHER THAN DEMANDS. `con` is new, and every custom backend
                # already in service was written against `holdings_for(self, slug)`; one
                # that subclasses this and overrides with that signature inherits this
                # method and would die on every call with `unexpected keyword argument`.
                # Sharing the handle is an optimisation and a race fix -- worth having, not
                # worth breaking a live corpus over.
                "coverage": self._coverage_for(slug, con)}

    def _coverage_for(self, slug: str, con) -> dict:
        """`holdings_for`'s coverage block, sharing `con` where the implementation takes it.

        Narrow on purpose: only the one signature mismatch this parameter can produce is
        caught, so a TypeError raised INSIDE an override still surfaces as itself rather
        than being retried into a second, differently-broken call.
        """
        try:
            return self.holdings_for(slug, con=con)["coverage"]
        except TypeError as e:
            if "con" not in str(e):
                raise
            return self.holdings_for(slug)["coverage"]

    def health(self) -> dict:
        """A file corpus is reachable iff its index holds anything.

        Reporting an EMPTY index as unreachable is the point of this method: the old
        behaviour answered 'nothing found' for a misconfigured corpus, which a caller
        cannot distinguish from a genuine no-match."""
        try:
            con = self.ensure_index()
            n = con.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
            # Documents present in the index but with NO searchable body. Config
            # validation catches a malformed index_headings; it cannot catch a
            # well-formed one naming a heading no document actually uses
            # (["Full Text"] for "## Full text"). That mistake leaves rows in `docs`
            # while `fts.body` is empty, so a row count alone reports a healthy corpus
            # that returns nothing for every keyword query.
            #
            # Reads docs.body_chars, NOT fts.body. On a contentless fts table `f.body`
            # reads NULL, so `f.body = ''` is never true and this check would report a
            # clean bill of health for every corpus, forever. body_chars is written from
            # the same string that goes into the index.
            empty = dict(con.execute(
                "SELECT doc_type, COUNT(*) FROM docs WHERE body_chars = 0 "
                "AND content_mode != ? GROUP BY doc_type", (STUB_MODE,)))
        except Exception as e:                       # noqa: BLE001
            return {"reachable": False, "checked_at": None,
                    "detail": f"{type(e).__name__}: {e}"}
        if not n:
            return {"reachable": False, "checked_at": None,
                    "detail": "index is EMPTY — content_roots may be misconfigured"}
        detail = f"{n} document(s) indexed"
        problems = {}
        for dt, cnt in empty.items():
            # Stubs are bodiless by definition, so they neither count as empty nor
            # dilute the total: a doc_type of stubs plus real documents is judged on the
            # real ones (corpus-toolkit#213).
            total = con.execute("SELECT COUNT(*) FROM docs WHERE doc_type = ? "
                                "AND content_mode != ?", (dt, STUB_MODE)).fetchone()[0]
            # Some documents legitimately have no body (a stub, a metadata-only record).
            # A doc_type where ALL of them are empty is a configuration fault.
            if total and cnt == total:
                problems[dt] = cnt
        # Only warn for doc_types someone CONFIGURED index_headings for. An
        # unconfigured doc_type with no body is the corpus's own authoring choice --
        # `external_reference` is summary-by-policy and deliberately has no
        # "## Full text", and it stays findable through the title/citation/tags
        # columns. Warning on that trains an operator to ignore the message, which
        # costs more than the case it catches.
        configured = set(getattr(self.config, "index_headings", None) or {})
        problems = {dt: c for dt, c in problems.items() if dt in configured}
        if problems:
            detail += (f" — WARNING: index_headings is configured for doc_type "
                       f"{sorted(problems)}, but EVERY one of those "
                       f"{sum(problems.values())} document(s) indexed with empty "
                       f"searchable text. The configured headings almost certainly do "
                       f"not match the '## ' headings these documents actually use.")
        return {"reachable": True, "checked_at": None, "detail": detail,
                "empty_body_by_doc_type": problems}
