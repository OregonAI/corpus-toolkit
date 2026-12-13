"""What a corpus's seed list says about stubs (corpus-toolkit#252).

A corpus whose rule is "a stub has no document file" records each stub only as a
`stub: true` entry in its seed list (`source_manifest_path`, a file or a directory of group
files). `coverage` counts stub DOCUMENT FILES, so for such a corpus it said 0 stubs however
much of the seed list was stubbed. This module reads the seed list and counts per
jurisdiction, and says so plainly when it could not:

  * `entries`: seed entries that are not watch-only (a watch-only entry is an index page the
    drift run watches: neither a document nor a stub, counted in neither number);
  * `stubs`: those among them with `stub: true`.

`stub_reason` is free text in every corpus read so far, so no reason breakdown is made: a
category invented from prose is a measurement nobody took.

The result is either `{"measured": True, "source": <path>, "by_jurisdiction": {...}}` or
`{"measured": False, "reason": <why>}`. It never answers with a zero it did not count: a missing
manifest, a file that does not parse, or a layout it does not recognise (a group without a
`sources` list, an entry that is not a mapping) makes the WHOLE seed list unmeasured, rather than
a count from the files that happened to be readable.
"""
from __future__ import annotations

from pathlib import Path

import yaml


def _signature(path: Path):
    """What the seed files look like on disk now, cheap enough to take on every call:
    (name, mtime_ns, size) for each group file. None when the path is neither file nor dir."""
    if path.is_dir():
        files = sorted(path.glob("*.yml"))
    elif path.is_file():
        files = [path]
    else:
        return None
    sig = []
    for f in files:
        st = f.stat()
        sig.append((str(f), st.st_mtime_ns, st.st_size))
    return tuple(sig)


def _rel(config, path: Path) -> str:
    try:
        return path.relative_to(config.root).as_posix()
    except ValueError:
        return path.name


def _measure(config) -> dict:
    from .. import config as config_mod     # looked up at call time

    path = config.source_manifest_path
    if path is None:
        return {"measured": False, "reason": "the corpus declares no seed manifest"}
    shown = _rel(config, path)
    try:
        groups = config_mod.load_source_manifest_group_files(config)
    except config_mod.MissingSourceManifest:
        if path.is_dir():
            return {"measured": False,
                    "reason": f"no seed manifest: {shown} holds no *.yml group file, so its "
                              f"stubs were not counted"}
        return {"measured": False,
                "reason": f"no seed manifest: {shown} does not exist, so its stubs were not counted"}
    except (AttributeError, TypeError):
        # The shared loader assumes every group file is a mapping; one that is a list or a
        # scalar makes it raise. That is an unrecognised layout, not a crash of `coverage`.
        bad = _first_not_a_mapping(path)
        return {"measured": False,
                "reason": f"{_rel(config, bad) if bad else shown} is not a mapping with a "
                          f"`sources` list, the only seed layout this toolkit reads, so the "
                          f"seed list's stubs were not counted"}
    except (yaml.YAMLError, OSError, UnicodeDecodeError) as e:
        bad = _first_unreadable(path)
        return {"measured": False,
                "reason": f"{_rel(config, bad) if bad else shown} could not be read as YAML "
                          f"({_first_line(e)}), so the seed list's stubs were not counted"}
    by: dict = {}
    for gfile, group in groups:
        where = _rel(config, gfile)
        entries = group.get("sources") if isinstance(group, dict) else None
        if not isinstance(entries, list):
            return {"measured": False,
                    "reason": f"{where} has no `sources` list, the only seed layout this "
                              f"toolkit reads, so its stubs were not counted"}
        for e in entries:
            if not isinstance(e, dict):
                return {"measured": False,
                        "reason": f"{where} holds a `sources` entry that is not a mapping, so "
                                  f"its stubs were not counted"}
            if e.get("watch_only") is True:
                continue
            jur = str(e.get("jurisdiction") or group.get("jurisdiction")
                      or config.jurisdiction or "")
            row = by.setdefault(jur, {"entries": 0, "stubs": 0})
            row["entries"] += 1
            if e.get("stub") is True:
                row["stubs"] += 1
    return {"measured": True, "source": shown, "by_jurisdiction": by}


def _first_unreadable(path: Path):
    """The loader reads text and loses the file name, so find it by trying each file."""
    for f in ([path] if path.is_file() else sorted(path.glob("*.yml"))):
        try:
            yaml.safe_load(f.read_text())
        except (yaml.YAMLError, OSError, UnicodeDecodeError):
            return f
    return None


def _first_not_a_mapping(path: Path):
    for f in ([path] if path.is_file() else sorted(path.glob("*.yml"))):
        try:
            if not isinstance(yaml.safe_load(f.read_text()) or {}, dict):
                return f
        except (yaml.YAMLError, OSError, UnicodeDecodeError):
            return f
    return None


def _first_line(e: Exception) -> str:
    return (str(e).strip().splitlines() or [type(e).__name__])[0][:120]


class SeedStubs:
    """Per-backend reader with a cache keyed on the seed files' own stat, so a file edited
    on disk is seen on the next call and nothing is re-parsed otherwise (51 CTE seed files
    take about 1.7 s to parse). This follows the working tree, not the git commit the search
    index is keyed on: with uncommitted seed edits `seed` describes the files as they are now
    while `documents` describes the indexed commit. A deployed image has no such difference."""

    def __init__(self, config):
        self.config = config
        self._sig = None
        self._result: dict | None = None

    def read(self) -> dict:
        path = self.config.source_manifest_path
        try:
            sig = _signature(path) if path is not None else None
        except OSError:
            sig = None
        if self._result is not None and sig is not None and sig == self._sig:
            return self._result
        result = _measure(self.config)
        self._sig, self._result = sig, result
        return result


def share(entries: int, stubs: int):
    return (stubs / entries) if entries else None
