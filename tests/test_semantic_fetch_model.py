"""`corpus-fetch-semantic-model`: fetch a model at a named revision into a directory and verify
every file against a checksum manifest kept in the corpus repo (corpus-toolkit#256).

Seam: `fetch_model.main(argv)` (the console script), observed through its exit code, the
directory it fills, the manifest it writes and what a stub hub saw. The hub is a local HTTP
server speaking the two endpoints the command uses; no test touches the network.
"""
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from corpus_toolkit.semantic import fetch_model

MODEL = "org/model"
SHA = "c" * 40
FILES = {
    "config.json": b'{"a": 1}\n',
    "model.safetensors": bytes(range(256)) * 400,           # 102,400 bytes: spans many reads
    "sub/tokenizer.json": b"{}" * 50,
}


def sha256(b):
    return hashlib.sha256(b).hexdigest()


class Hub:
    """A stub of the two hub endpoints: the revision listing and `resolve`, with the faults
    a real host has."""

    def __init__(self, files=None, sha=SHA, lfs=("model.safetensors",)):
        self.files = dict(FILES if files is None else files)
        self.sha = sha
        self.lfs = set(lfs)
        self.lfs_hash_lies = {}          # name -> a sha256 the listing claims instead
        self.faults = {}                 # name -> [fault, ...], one consumed per request
        self.requests = []               # (path, headers)
        self.served = {}                 # name -> bytes written to clients
        hub = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                path = self.path.split("?")[0]
                hub.requests.append((path, dict(self.headers)))
                if path == f"/api/models/{MODEL}/revision/{hub.sha}" or \
                        path == f"/api/models/{MODEL}/revision/main":
                    return self._json({
                        "sha": hub.sha,
                        "siblings": [
                            {"rfilename": n, "size": len(b),
                             **({"lfs": {"sha256": hub.lfs_hash_lies.get(n, sha256(b)),
                                         "size": len(b)}} if n in hub.lfs else {})}
                            for n, b in sorted(hub.files.items())]})
                prefix = f"/{MODEL}/resolve/{hub.sha}/"
                if path.startswith(prefix) and path[len(prefix):] in hub.files:
                    return self._file(path[len(prefix):])
                self._plain(404, b"not found")

            def _plain(self, code, body=b"", **headers):
                self.send_response(code)
                for k, v in headers.items():
                    self.send_header(k.replace("_", "-"), v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _json(self, obj):
                self._plain(200, json.dumps(obj).encode(), Content_Type="application/json")

            def _file(self, name):
                body = hub.files[name]
                fault = (hub.faults.get(name) or [None]).pop(0) if hub.faults.get(name) else None
                if fault == "404":
                    return self._plain(404, b"gone")
                if fault == "503":
                    return self._plain(503, b"busy")
                if fault == "429":
                    return self._plain(429, b"slow down", Retry_After="7")
                if fault == "416":
                    return self._plain(416, b"unsatisfiable")
                if fault == "403-challenge":
                    return self._plain(403, b"challenge", cf_mitigated="challenge")
                start, code = 0, 200
                rng = self.headers.get("Range")
                if rng and fault != "ignore-range":
                    start = int(rng.split("=")[1].split("-")[0])
                    code = 206
                chunk = body[start:]
                self.send_response(code)
                self.send_header("Content-Length", str(len(chunk)))
                if code == 206:
                    self.send_header("Content-Range",
                                     f"bytes {start}-{len(body) - 1}/{len(body)}")
                self.end_headers()
                if fault == "truncate":
                    chunk = chunk[:len(chunk) // 2]
                if fault == "corrupt":
                    chunk = bytes([chunk[0] ^ 1]) + chunk[1:] if chunk else chunk
                self.wfile.write(chunk)
                hub.served[name] = hub.served.get(name, 0) + len(chunk)

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def fetched(self):
        return [p for p, _ in self.requests if "/resolve/" in p]


@pytest.fixture
def hub():
    h = Hub()
    yield h
    h.close()


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch):
    """Backoff and pacing are real code; their waits are recorded, not slept."""
    waits = []
    monkeypatch.setattr(fetch_model, "_sleep", waits.append)
    monkeypatch.setattr(fetch_model, "MIN_INTERVAL", 0.0)
    monkeypatch.setattr(fetch_model, "BACKOFF", (1.0, 2.0, 4.0))
    return waits


@pytest.fixture
def waits(_no_waiting):
    return _no_waiting


def run(hub, tmp_path, *extra, revision=SHA, manifest=None):
    argv = ["--model", MODEL, "--endpoint", hub.url, "--dest", str(tmp_path / "model"),
            "--manifest", str(manifest or tmp_path / "manifest.json")]
    if revision:
        argv += ["--revision", revision]
    return fetch_model.main([*argv, *extra])


def write_manifest(hub, tmp_path, **kw):
    assert run(hub, tmp_path, "--write-manifest", **kw) == 0
    return json.loads((tmp_path / "manifest.json").read_text())


def tree(d):
    return {p.relative_to(d).as_posix(): p.read_bytes()
            for p in sorted(d.rglob("*")) if p.is_file() and p.name != fetch_model.MODEL_MARKER}


# --------------------------------------------------------------- writing the manifest, once

def test_write_manifest_records_every_files_sha256_and_size_at_the_resolved_commit(
        hub, tmp_path):
    m = write_manifest(hub, tmp_path, revision="main")
    assert m["model"] == MODEL and m["revision"] == SHA, "a ref is resolved to its commit"
    assert m["files"] == {n: {"sha256": sha256(b), "size": len(b)} for n, b in FILES.items()}
    assert tree(tmp_path / "model") == FILES, "and the model is in place"


def test_the_manifest_is_a_stable_text_file(hub, tmp_path):
    write_manifest(hub, tmp_path)
    text = (tmp_path / "manifest.json").read_text()
    assert text.endswith("\n") and text == json.dumps(json.loads(text), indent=1,
                                                      sort_keys=True) + "\n"


def test_write_manifest_never_overwrites_a_manifest(hub, tmp_path, capsys):
    write_manifest(hub, tmp_path)
    before = (tmp_path / "manifest.json").read_bytes()
    n = len(hub.requests)
    assert run(hub, tmp_path, "--write-manifest") == 1
    assert (tmp_path / "manifest.json").read_bytes() == before
    assert len(hub.requests) == n, "refused before asking the hub anything"
    assert "already exists" in capsys.readouterr().err


def test_without_the_flag_a_missing_manifest_is_an_error_and_nothing_is_fetched(
        hub, tmp_path, capsys):
    assert run(hub, tmp_path) == 1
    assert hub.requests == []
    assert not (tmp_path / "manifest.json").exists() and not (tmp_path / "model").exists()
    assert "--write-manifest" in capsys.readouterr().err


def test_write_manifest_refuses_bytes_that_disagree_with_the_hubs_own_checksum(
        hub, tmp_path, capsys):
    hub.lfs_hash_lies["model.safetensors"] = "0" * 64
    assert run(hub, tmp_path, "--write-manifest") == 1
    assert not (tmp_path / "manifest.json").exists(), "no manifest from unverified bytes"
    assert "model.safetensors" in capsys.readouterr().err


def test_a_failed_write_leaves_no_manifest(hub, tmp_path):
    """The hub lists a file and then does not serve it."""
    hub.faults["config.json"] = ["404"]
    assert run(hub, tmp_path, "--write-manifest") == 1
    assert not (tmp_path / "manifest.json").exists()


# ------------------------------------------------------------------- fetching and verifying

def test_a_pinned_fetch_fills_the_directory_with_exactly_the_manifests_files(hub, tmp_path):
    write_manifest(hub, tmp_path)
    import shutil
    shutil.rmtree(tmp_path / "model")
    hub.requests.clear()
    assert run(hub, tmp_path) == 0
    assert tree(tmp_path / "model") == FILES
    assert not any("/api/" in p for p, _ in hub.requests), \
        "a pinned fetch asks the hub for files by commit, not for a listing"
    assert all(f"/resolve/{SHA}/" in p for p in hub.fetched())


def test_a_verified_directory_carries_a_marker_naming_the_model_and_revision(hub, tmp_path):
    write_manifest(hub, tmp_path)
    marker = json.loads((tmp_path / "model" / fetch_model.MODEL_MARKER).read_text())
    assert marker["model"] == MODEL and marker["revision"] == SHA
    assert marker["manifest_sha256"] == sha256((tmp_path / "manifest.json").read_bytes())


def test_the_marker_is_what_the_embedders_read_the_revision_from(hub, tmp_path):
    from corpus_toolkit.semantic.embedders import revision_from_dir
    write_manifest(hub, tmp_path)
    assert revision_from_dir(tmp_path / "model", MODEL) == SHA


def test_a_second_run_over_a_verified_directory_fetches_nothing(hub, tmp_path):
    write_manifest(hub, tmp_path)
    hub.requests.clear()
    assert run(hub, tmp_path) == 0
    assert hub.fetched() == []


def test_a_file_that_does_not_match_its_checksum_fails_the_run_and_is_not_left_in_place(
        hub, tmp_path, capsys):
    write_manifest(hub, tmp_path)
    import shutil
    shutil.rmtree(tmp_path / "model")
    hub.faults["config.json"] = ["corrupt", "corrupt", "corrupt", "corrupt"]
    assert run(hub, tmp_path) == 1
    err = capsys.readouterr().err
    assert "config.json" in err and "sha256" in err
    assert not (tmp_path / "model" / "config.json").exists()


def test_a_corrupt_transfer_is_fetched_again_once_from_scratch(hub, tmp_path):
    write_manifest(hub, tmp_path)
    import shutil
    shutil.rmtree(tmp_path / "model")
    hub.faults["config.json"] = ["corrupt"]
    assert run(hub, tmp_path) == 0
    assert tree(tmp_path / "model") == FILES


def test_an_existing_file_that_does_not_match_is_replaced(hub, tmp_path):
    write_manifest(hub, tmp_path)
    (tmp_path / "model" / "config.json").write_bytes(b"stale")
    assert run(hub, tmp_path) == 0
    assert tree(tmp_path / "model") == FILES


def test_a_file_the_manifest_does_not_list_fails_the_run(hub, tmp_path, capsys):
    write_manifest(hub, tmp_path)
    (tmp_path / "model" / "extra.bin").write_bytes(b"?")
    assert run(hub, tmp_path) == 1
    assert "extra.bin" in capsys.readouterr().err


def test_a_branch_is_refused_when_verifying_because_it_moves(hub, tmp_path, capsys):
    write_manifest(hub, tmp_path)
    hub.requests.clear()
    assert run(hub, tmp_path, revision="main") == 1
    assert hub.requests == []
    assert "commit" in capsys.readouterr().err


def test_a_manifest_for_another_revision_or_model_is_refused(hub, tmp_path, capsys):
    write_manifest(hub, tmp_path)
    assert run(hub, tmp_path, revision="d" * 40) == 1
    assert "manifest" in capsys.readouterr().err
    m = json.loads((tmp_path / "manifest.json").read_text())
    m["model"] = "org/other"
    (tmp_path / "manifest.json").write_text(json.dumps(m))
    assert run(hub, tmp_path) == 1


@pytest.mark.parametrize("name", ["../escape", "/abs", "a/../../b", "a\\b", "", "a//b",
                                  fetch_model.MODEL_MARKER])
def test_a_manifest_naming_a_path_outside_the_directory_is_refused(hub, tmp_path, name, capsys):
    write_manifest(hub, tmp_path)
    m = json.loads((tmp_path / "manifest.json").read_text())
    m["files"][name] = {"sha256": "0" * 64, "size": 1}
    (tmp_path / "manifest.json").write_text(json.dumps(m))
    hub.requests.clear()
    assert run(hub, tmp_path) == 1
    assert hub.requests == []
    assert not (tmp_path / "escape").exists()


def test_model_and_revision_come_from_corpus_yml(hub, tmp_path):
    write_manifest(hub, tmp_path)
    cfgdir = tmp_path / "corpus"
    (cfgdir / "_meta").mkdir(parents=True)
    (cfgdir / "docs").mkdir()
    cfg = cfgdir / "_meta" / "corpus.yml"
    cfg.write_text(f"""\
corpus:
  id: fetch-test
  name: fetch-test
  jurisdiction: test
  archetype: document
content_roots:
  - path: docs
    doc_type: statute
plugins:
  semantic_backend: "model2vec"
  semantic_model: "{MODEL}"
  semantic_model_revision: "{SHA}"
""")
    import shutil
    shutil.rmtree(tmp_path / "model")
    rc = fetch_model.main(["--config", str(cfg), "--endpoint", hub.url,
                           "--dest", str(tmp_path / "model"),
                           "--manifest", str(tmp_path / "manifest.json")])
    assert rc == 0 and tree(tmp_path / "model") == FILES


def test_the_manifest_defaults_to_one_in_the_corpus_meta_directory(hub, tmp_path):
    cfgdir = tmp_path / "corpus"
    (cfgdir / "_meta").mkdir(parents=True)
    (cfgdir / "docs").mkdir()
    cfg = cfgdir / "_meta" / "corpus.yml"
    cfg.write_text("""\
corpus:
  id: fetch-test
  name: fetch-test
  jurisdiction: test
  archetype: document
content_roots:
  - path: docs
    doc_type: statute
""")
    assert fetch_model.main(["--config", str(cfg), "--model", MODEL, "--revision", SHA,
                             "--endpoint", hub.url, "--dest", str(tmp_path / "m"),
                             "--write-manifest"]) == 0
    assert (cfgdir / "_meta" / fetch_model.DEFAULT_MANIFEST_NAME).is_file()


# ------------------------------------------------------------- retries, resuming, refusals

def test_a_busy_host_is_retried_with_backoff_then_succeeds(hub, tmp_path, waits):
    write_manifest(hub, tmp_path)
    import shutil
    shutil.rmtree(tmp_path / "model")
    waits.clear()
    hub.faults["config.json"] = ["503", "503"]
    assert run(hub, tmp_path) == 0
    assert waits == [1.0, 2.0]
    assert tree(tmp_path / "model") == FILES


def test_a_429_waits_what_the_host_says_and_is_not_a_refusal(hub, tmp_path, waits):
    write_manifest(hub, tmp_path)
    import shutil
    shutil.rmtree(tmp_path / "model")
    waits.clear()
    hub.faults["config.json"] = ["429"]
    assert run(hub, tmp_path) == 0
    assert waits == [7.0], "Retry-After wins over the schedule"


def test_a_host_that_stays_down_fails_after_the_last_backoff_with_the_cause(
        hub, tmp_path, waits, capsys):
    write_manifest(hub, tmp_path)
    import shutil
    shutil.rmtree(tmp_path / "model")
    waits.clear()
    hub.faults["config.json"] = ["503"] * 10
    assert run(hub, tmp_path) == 1
    assert waits == [1.0, 2.0, 4.0]
    err = capsys.readouterr().err
    assert "config.json" in err and "503" in err


def test_a_missing_file_is_not_retried(hub, tmp_path, waits, capsys):
    write_manifest(hub, tmp_path)
    import shutil
    shutil.rmtree(tmp_path / "model")
    waits.clear()
    del hub.files["config.json"]
    assert run(hub, tmp_path) == 1
    assert waits == []
    assert "404" in capsys.readouterr().err


def test_a_challenge_is_recorded_as_a_refusal_and_never_worked_around(
        hub, tmp_path, waits, capsys):
    write_manifest(hub, tmp_path)
    import shutil
    shutil.rmtree(tmp_path / "model")
    waits.clear()
    hub.faults["config.json"] = ["403-challenge"] * 5
    hub.requests.clear()
    assert run(hub, tmp_path) == 1
    assert waits == []
    assert len([p for p in hub.fetched() if p.endswith("config.json")]) == 1
    assert "challenge" in capsys.readouterr().err


def test_a_transfer_cut_short_resumes_from_where_it_stopped(hub, tmp_path):
    write_manifest(hub, tmp_path)
    import shutil
    shutil.rmtree(tmp_path / "model")
    hub.requests.clear()
    hub.served.clear()
    hub.faults["model.safetensors"] = ["truncate"]
    assert run(hub, tmp_path) == 0
    assert tree(tmp_path / "model") == FILES
    size = len(FILES["model.safetensors"])
    ranges = [h.get("Range") for p, h in hub.requests if p.endswith("model.safetensors")]
    assert ranges[0] is None and ranges[1] == f"bytes={size // 2}-"
    assert hub.served["model.safetensors"] == size, "no byte was sent twice"


def test_a_partial_file_from_an_earlier_run_is_resumed(hub, tmp_path):
    write_manifest(hub, tmp_path)
    import shutil
    shutil.rmtree(tmp_path / "model")
    (tmp_path / "model").mkdir()
    (tmp_path / "model" / "model.safetensors.part").write_bytes(
        FILES["model.safetensors"][:1000])
    hub.requests.clear()
    assert run(hub, tmp_path) == 0
    assert tree(tmp_path / "model") == FILES
    assert [h.get("Range") for p, h in hub.requests
            if p.endswith("model.safetensors")] == ["bytes=1000-"]


def test_a_host_that_ignores_the_range_restarts_the_file(hub, tmp_path):
    write_manifest(hub, tmp_path)
    import shutil
    shutil.rmtree(tmp_path / "model")
    (tmp_path / "model").mkdir()
    (tmp_path / "model" / "model.safetensors.part").write_bytes(
        FILES["model.safetensors"][:1000])
    hub.faults["model.safetensors"] = ["ignore-range"]
    assert run(hub, tmp_path) == 0
    assert tree(tmp_path / "model") == FILES


def test_a_partial_file_longer_than_the_file_is_discarded(hub, tmp_path):
    write_manifest(hub, tmp_path)
    import shutil
    shutil.rmtree(tmp_path / "model")
    (tmp_path / "model").mkdir()
    (tmp_path / "model" / "config.json.part").write_bytes(b"x" * 500)
    assert run(hub, tmp_path) == 0
    assert tree(tmp_path / "model") == FILES


def test_a_416_for_a_partial_file_restarts_it_from_byte_zero(hub, tmp_path, waits):
    write_manifest(hub, tmp_path)
    import shutil
    shutil.rmtree(tmp_path / "model")
    (tmp_path / "model").mkdir()
    (tmp_path / "model" / "model.safetensors.part").write_bytes(FILES["model.safetensors"][:1000])
    hub.faults["model.safetensors"] = ["416"]
    assert run(hub, tmp_path) == 0
    assert tree(tmp_path / "model") == FILES
    assert not (tmp_path / "model" / "model.safetensors.part").exists()


def test_a_host_that_always_answers_416_ends_the_run_instead_of_looping(
        hub, tmp_path, waits, capsys):
    write_manifest(hub, tmp_path)
    import shutil
    shutil.rmtree(tmp_path / "model")
    (tmp_path / "model").mkdir()
    (tmp_path / "model" / "config.json.part").write_bytes(b"{")
    hub.faults["config.json"] = ["416"] * 50
    assert run(hub, tmp_path) == 1
    assert waits == [1.0, 2.0, 4.0]
    assert "416" in capsys.readouterr().err


def test_requests_carry_the_toolkits_crawler_identity_and_no_credentials(hub, tmp_path):
    write_manifest(hub, tmp_path)
    for _, headers in hub.requests:
        ua = headers["User-Agent"]
        assert ua.startswith("Mozilla/5.0 (compatible; OregonAI-CivicCorpus/")
        assert "+https://github.com/OregonAI/" in ua
        assert "Authorization" not in headers and "Cookie" not in headers


def test_requests_to_the_host_are_paced(hub, tmp_path, monkeypatch, waits):
    monkeypatch.setattr(fetch_model, "MIN_INTERVAL", 2.0)
    clock = [100.0]
    monkeypatch.setattr(fetch_model, "_now", lambda: clock[0])
    monkeypatch.setattr(fetch_model, "_sleep", lambda s: (waits.append(s),
                                                         clock.__setitem__(0, clock[0] + s)))
    write_manifest(hub, tmp_path)
    assert waits and all(0 < w <= 2.0 for w in waits)


# ---------------------------------------------------------------------- the console script

def test_it_is_a_console_script_that_resolves():
    try:
        import tomllib
    except ModuleNotFoundError:               # 3.10
        import tomli as tomllib
    from pathlib import Path
    scripts = tomllib.loads((Path(__file__).resolve().parent.parent / "pyproject.toml")
                            .read_text())["project"]["scripts"]
    target = scripts["corpus-fetch-semantic-model"]
    mod, _, attr = target.partition(":")
    import importlib
    assert callable(getattr(importlib.import_module(mod), attr))


# ------------------------------------------------------------- only the files a model needs

def test_include_limits_the_manifest_and_the_download_to_the_named_files(hub, tmp_path):
    """A model repository carries files no loader reads (a second copy of the weights as
    ONNX, a README). The manifest is the statement of what is needed, so only it is fetched
    afterwards."""
    assert run(hub, tmp_path, "--write-manifest", "--include", "config.json",
               "--include", "sub/*") == 0
    m = json.loads((tmp_path / "manifest.json").read_text())
    assert sorted(m["files"]) == ["config.json", "sub/tokenizer.json"]
    assert sorted(tree(tmp_path / "model")) == ["config.json", "sub/tokenizer.json"]
    assert not any(p.endswith("model.safetensors") for p in hub.fetched())


def test_an_include_that_matches_nothing_is_an_error_and_writes_nothing(hub, tmp_path, capsys):
    assert run(hub, tmp_path, "--write-manifest", "--include", "model.safetensor") == 1
    assert "model.safetensor" in capsys.readouterr().err
    assert not (tmp_path / "manifest.json").exists()
    assert hub.fetched() == []


def test_include_without_write_manifest_is_a_usage_error(hub, tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        run(hub, tmp_path, "--include", "config.json")
    assert e.value.code == 2
